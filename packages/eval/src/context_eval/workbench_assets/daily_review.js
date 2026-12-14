/* Raw Memory — Daily Memory Review & Extraction Optimization Studio */
(function () {
  "use strict";

  const EXTRACTED_VERDICTS = [
    { id: "accurate", key: "1", label: "准确有价值", tone: "ok" },
    { id: "noise", key: "2", label: "噪声·不该提", tone: "error" },
    { id: "over_extrapolated", key: "3", label: "脑补·失真", tone: "error" },
    { id: "incomplete_citation", key: "4", label: "缺上下文引用", tone: "warn" },
    { id: "wrong_scope", key: "5", label: "归属错", tone: "warn" },
    { id: "wrong_supersession", key: "6", label: "重复/覆盖错", tone: "warn" },
    { id: "stale", key: "7", label: "瞬时/过时", tone: "warn" },
  ];

  const RECALL_VERDICTS = [
    { id: "safe_to_skip", key: "1", label: "跳过合理", tone: "ok" },
    { id: "must_capture", key: "2", label: "漏提·应提取", tone: "error" },
  ];

  const NOISE_FLAG_LABELS = {
    volatile_status_snapshot: "瞬时外部状态",
    isolated_short_reply: "缺问答上下文",
    missing_evidence: "无证据引用",
    relative_date_leak: "残留相对日期",
  };

  const state = {
    dates: [],
    currentDate: null,
    activeTab: "precision",
    precisionFilter: "all",
    recallFilter: "all",
    analyticsDays: 30,
    dayPayload: null,
    analytics: null,
    proposal: null,
    focusedIndex: 0,
    evidenceOpenOverride: new Map(),
    draftNotes: new Map(),
    pendingRevertKey: null,
    dayRating: null,
    dayTags: new Set(),
    dayReqSeq: 0,
    optReqSeq: 0,
    optStale: true,
    editorDirty: false,
    applyingProposal: false,
  };

  function esc(val) {
    return String(val == null ? "" : val)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function escAttrSelector(val) {
    if (typeof CSS !== "undefined" && typeof CSS.escape === "function") {
      return CSS.escape(val);
    }
    return String(val).replace(/["\\]/g, "\\$&");
  }

  function pct(rate) {
    if (rate == null || Number.isNaN(Number(rate))) return "—";
    return `${(Number(rate) * 100).toFixed(1)}%`;
  }

  function fmtTime(ms) {
    if (!ms) return "";
    try {
      const d = new Date(Number(ms));
      return d.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" });
    } catch (_) {
      return "";
    }
  }

  function fmtFlag(flag) {
    const s = String(flag || "");
    if (s.startsWith("duplicate_of:")) return `疑似重复(${s.slice("duplicate_of:".length, 24)})`;
    return NOISE_FLAG_LABELS[s] || s;
  }

  function fmtActor(actor) {
    const k = String(actor || "").toLowerCase();
    if (!k || k === "self" || k === "owner" || k === "user" || k === "me") return "我";
    if (k === "assistant" || k === "ai") return "AI";
    return String(actor || "");
  }

  function isRevertedItem(item) {
    if (!item) return false;
    return (
      item.status === "deleted" ||
      item.status === "retracted" ||
      item.diff_status === "reverted" ||
      Boolean(item.review && item.review.live_action && item.review.live_action.mode === "revert" && item.review.live_action.applied)
    );
  }

  let toastTimer = null;
  function showToast(msg) {
    const el = document.getElementById("dr-toast");
    if (!el) return;
    el.textContent = msg;
    el.classList.remove("hidden");
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add("hidden"), 2600);
  }

  async function apiJson(url, options) {
    const resp = await fetch(url, options);
    const raw = await resp.text();
    let data = null;
    if (raw) {
      try {
        data = JSON.parse(raw);
      } catch (_) {
        data = null;
      }
    }
    if (!resp.ok) {
      const detail = (data && (data.detail || data.error)) || raw.slice(0, 180) || `HTTP ${resp.status}`;
      throw new Error(String(detail));
    }
    return data;
  }

  function getUrlDateParam() {
    try {
      const params = new URLSearchParams(window.location.search);
      const d = (params.get("date") || "").trim();
      if (!/^\d{4}-\d{2}-\d{2}$/.test(d)) return null;
      const [y, m, day] = d.split("-").map(Number);
      const dt = new Date(Date.UTC(y, m - 1, day));
      if (dt.getUTCFullYear() !== y || dt.getUTCMonth() + 1 !== m || dt.getUTCDate() !== day) {
        return null;
      }
      return d;
    } catch (_) {
      return null;
    }
  }

  function setUrlDateParam(dateStr) {
    try {
      const url = new URL(window.location.href);
      url.searchParams.set("date", dateStr);
      window.history.replaceState({}, "", url.toString());
    } catch (_) {
      // ignore history errors in sandboxed frames
    }
  }

  function verdictTone(verdict) {
    const all = [...EXTRACTED_VERDICTS, ...RECALL_VERDICTS];
    const found = all.find((x) => x.id === verdict);
    return found ? found.tone : "";
  }

  function verdictLabel(verdict) {
    const all = [...EXTRACTED_VERDICTS, ...RECALL_VERDICTS];
    const found = all.find((x) => x.id === verdict);
    return found ? found.label : String(verdict || "");
  }

  function getFilteredPrecisionItems() {
    const items = (state.dayPayload && state.dayPayload.extracted_items) || [];
    return items.filter((it) => {
      if (state.precisionFilter === "unreviewed") return !it.review;
      if (state.precisionFilter === "alerts") return Boolean(it.has_auto_alert);
      if (state.precisionFilter === "decision") return it.item_kind === "decision";
      if (state.precisionFilter === "memory") return it.item_kind === "memory";
      return true;
    });
  }

  function getFilteredRecallItems() {
    const items = (state.dayPayload && state.dayPayload.recall_candidates) || [];
    return items.filter((it) => {
      if (state.recallFilter === "unreviewed") return !it.review;
      if (state.recallFilter === "skipped_episode") return it.item_kind === "skipped_episode";
      if (state.recallFilter === "omitted_turn") return it.item_kind === "omitted_turn";
      return true;
    });
  }

  function renderDateSelector() {
    const sel = document.getElementById("date-select");
    const prevBtn = document.getElementById("btn-prev-date");
    const nextBtn = document.getElementById("btn-next-date");
    if (!sel) return;

    const list = state.dates || [];
    sel.innerHTML = list
      .map((row) => {
        const mark = row.completed ? " ✓" : row.reviewed_count > 0 ? ` (${row.reviewed_count})` : "";
        return `<option value="${esc(row.date)}"${row.date === state.currentDate ? " selected" : ""}>${esc(row.date)}${esc(mark)}</option>`;
      })
      .join("");

    const idx = list.findIndex((r) => r.date === state.currentDate);
    if (prevBtn) prevBtn.disabled = idx < 0 || idx >= list.length - 1;
    if (nextBtn) nextBtn.disabled = idx <= 0;
  }

  function renderProgressHeader() {
    const payload = state.dayPayload;
    if (!payload) return;
    const prog = payload.progress || {};
    const fill = document.getElementById("progress-fill");
    const text = document.getElementById("progress-text");
    const badgeP = document.getElementById("badge-precision");
    const badgeR = document.getElementById("badge-recall");

    if (badgeP) badgeP.textContent = `${prog.extracted_reviewed || 0}/${prog.extracted_total || 0}`;
    if (badgeR) badgeR.textContent = `${prog.recall_reviewed || 0}/${prog.recall_total || 0}`;

    const totalItems = Number(prog.total_items || 0);
    const pctVal = totalItems > 0 ? Math.round((Number(prog.completion_rate) || 0) * 100) : 0;
    if (fill) fill.style.width = `${pctVal}%`;
    if (text) {
      const parts = [`已评 ${prog.total_reviewed || 0}/${totalItems}`];
      if (prog.precision_rate != null) parts.push(`精确率 ${pct(prog.precision_rate)}`);
      if (prog.recall_miss_rate != null) parts.push(`漏提率 ${pct(prog.recall_miss_rate)}`);
      text.textContent = parts.join(" · ");
    }

    const banner = document.getElementById("banner-status");
    if (banner) {
      const dr = payload.dream_run;
      const dayRev = payload.day_review || {};
      const warnings = [];
      if (dayRev.corrupt_recovered) {
        warnings.push("检测到该日期的评阅记录文件曾损坏，系统已自动备份为 .corrupt-* 并安全重置为空状态。");
      }
      if (dr && dr.status && dr.status !== "succeeded") {
        warnings.push(
          `${payload.date} 的每日整理状态为 ${dr.status}${dr.error_message ? `（${dr.error_message}）` : ""}，以下展示当日已落库的记忆与候选片段。`
        );
      }
      if (warnings.length) {
        banner.textContent = `提示：${warnings.join(" ")}`;
        banner.className = "dr-banner dr-banner--warn";
      } else {
        banner.className = "dr-banner hidden";
      }
    }
  }

  function isEvidenceOpen(item) {
    if (state.evidenceOpenOverride.has(item.item_key)) {
      return Boolean(state.evidenceOpenOverride.get(item.item_key));
    }
    return !item.review;
  }

  function renderEvidenceQuotes(item) {
    const quotes = item.evidence_quotes || [];
    if (!quotes.length) {
      return `<div class="dr-evidence-box"><span class="dr-muted">无关联原始依据（请检查是否缺少引用）</span></div>`;
    }
    const isOpen = isEvidenceOpen(item);
    const bodyHtml = isOpen
      ? `<div class="dr-evidence-list">${quotes
          .map((q) => {
            const win = q.exchange_window || [];
            const winHtml = win.length
              ? `<div class="dr-exchange-window">${win
                  .map(
                    (t) =>
                      `<div class="dr-turn-row ${t.role === "cited" ? "is-cited" : ""}"><strong>${esc(fmtActor(t.actor))}</strong>：${esc(t.quote)}</div>`
                  )
                  .join("")}</div>`
              : `<div class="dr-quote-text">${esc(q.quote)}</div>`;
            return `<div class="dr-quote-item">
              <div class="dr-quote-head">
                <span class="dr-pill">${esc(q.source)}</span>
                <span>${esc(fmtActor(q.actor))}</span>
                <span>${esc(fmtTime(q.t_start))}</span>
                ${q.masked ? '<span class="dr-pill dr-pill--warn">local_only 已脱敏</span>' : ""}
                <code class="dr-muted">${esc(q.raw_id)}</code>
              </div>
              ${winHtml}
            </div>`;
          })
          .join("")}</div>`
      : "";

    return `<div class="dr-evidence-box">
      <button class="dr-evidence-toggle" data-action="toggle-evidence" data-key="${esc(item.item_key)}" type="button">
        ${isOpen ? "▾" : "▸"} 原始依据（${quotes.length} 条 · 点击${isOpen ? "收起" : "展开"}）
      </button>
      ${bodyHtml}
    </div>`;
  }

  function getDisplayedNoteValue(item) {
    if (state.draftNotes.has(item.item_key)) {
      return state.draftNotes.get(item.item_key);
    }
    return (item.review && item.review.note) || "";
  }

  function updateFocusRingInPlace() {
    const listId = state.activeTab === "precision" ? "#precision-list" : "#recall-list";
    document.querySelectorAll(`${listId} .dr-review-card`).forEach((card) => {
      const idx = Number(card.getAttribute("data-index"));
      card.classList.toggle("focused", idx === state.focusedIndex);
    });
  }

  function renderPrecisionList() {
    const container = document.getElementById("precision-list");
    if (!container) return;
    const items = getFilteredPrecisionItems();
    if (!items.length) {
      container.innerHTML = `<div class="dr-empty">当前筛选条件下没有需要评阅的新提取记忆。<br/>你可以切换到「全部」或前往「召回抽查」检查有没有漏提。</div>`;
      return;
    }

    if (state.focusedIndex >= items.length) state.focusedIndex = Math.max(0, items.length - 1);

    container.innerHTML = items
      .map((item, idx) => {
        const rev = item.review || null;
        const revTone = rev ? verdictTone(rev.verdict) : "";
        const cardCls = [
          "dr-card dr-review-card",
          state.activeTab === "precision" && idx === state.focusedIndex ? "focused" : "",
          revTone ? `reviewed-${revTone}` : "",
        ]
          .filter(Boolean)
          .join(" ");

        const kindLabel = item.item_kind === "decision" ? "决策" : "记忆";
        const kindTone = item.item_kind === "decision" ? "dr-pill--accent" : "";
        const supportRaw = item.claim_support_rate == null ? 1 : Number(item.claim_support_rate);
        const supportPct = Math.round(supportRaw * 100);
        const supportTone = supportPct >= 95 ? "dr-pill--ok" : supportPct >= 70 ? "dr-pill--warn" : "dr-pill--error";
        const sourcesHtml = (item.source_channels || [])
          .map((s) => `<span class="dr-pill">${esc(s)}</span>`)
          .join("");

        const alerts = [];
        if (item.unsupported_claims && item.unsupported_claims.length) {
          alerts.push(`未在原文查证的声明：${item.unsupported_claims.join("、")}`);
        }
        if (item.noise_flags && item.noise_flags.length) {
          alerts.push(`规则告警：${item.noise_flags.map(fmtFlag).join(" · ")}`);
        }
        if (item.relative_date_flags && item.relative_date_flags.length) {
          alerts.push(`相对时间词：${item.relative_date_flags.join("、")}`);
        }

        const verdictButtons = EXTRACTED_VERDICTS.map((v) => {
          const selected = rev && rev.verdict === v.id ? `selected-${v.tone}` : "";
          return `<button class="dr-verdict-btn ${selected}" data-action="rate" data-kind="${esc(item.item_kind)}" data-id="${esc(item.target_id)}" data-verdict="${esc(v.id)}" data-key="${esc(item.item_key)}" type="button">
            <kbd>${esc(v.key)}</kbd>${esc(v.label)}
          </button>`;
        }).join("");

        const noteVal = getDisplayedNoteValue(item);
        const liveAction = rev && rev.live_action && rev.live_action.applied ? rev.live_action : null;
        const reverted = isRevertedItem(item);
        const isConfirmRevert = !reverted && state.pendingRevertKey === item.item_key;

        return `<article class="${cardCls}" data-index="${idx}" data-key="${esc(item.item_key)}">
          <div class="dr-card-meta">
            <div class="dr-pill-row">
              <span class="dr-pill ${kindTone}">${kindLabel} · ${esc(item.subkind)}</span>
              ${item.project ? `<span class="dr-pill">${esc(item.project)}</span>` : '<span class="dr-pill">global</span>'}
              ${sourcesHtml}
              <span class="dr-pill ${supportTone}">证据支持 ${esc(supportPct)}%</span>
              ${item.status && item.status !== "active" ? `<span class="dr-pill dr-pill--warn">${esc(item.status)}</span>` : ""}
            </div>
            <div class="dr-pill-row">
              ${rev ? `<span class="dr-pill dr-pill--${revTone}">${esc(verdictLabel(rev.verdict))}</span>` : '<span class="dr-pill">待评阅</span>'}
              <span class="dr-muted">${esc(fmtTime(item.created_at))}</span>
            </div>
          </div>

          <h3 class="dr-card-title">${esc(item.title || "(无标题)")}</h3>
          <div class="dr-card-body">${esc(item.body)}</div>

          ${alerts.length ? `<div class="dr-alert-strip">⚠ ${esc(alerts.join(" ｜ "))}</div>` : ""}

          ${renderEvidenceQuotes(item)}

          <div class="dr-verdict-row">${verdictButtons}</div>

          <div class="dr-note-row">
            <input class="dr-input" type="text" data-note-for="${esc(item.item_key)}" value="${esc(noteVal)}" placeholder="可选：写一句原因或理想提取方式（用于生成提取规则优化建议）…" />
            <button class="dr-btn dr-btn--tonal dr-btn--compact" data-action="save-note" data-kind="${esc(item.item_kind)}" data-id="${esc(item.target_id)}" data-key="${esc(item.item_key)}" type="button">保存批注</button>
          </div>

          <div class="dr-live-sync-row">
            <span>${
              liveAction
                ? `线上同步状态：${esc(liveAction.detail)}`
                : reverted
                  ? "线上同步状态：该条记忆已撤销/删除"
                  : "默认仅记录评测数据，不修改线上记忆库；如需立即纠偏可点右侧按钮："
            }</span>
            <div class="dr-actions-row">
              ${
                item.diff_id && !reverted
                  ? `<button class="dr-btn dr-btn--outlined dr-btn--compact" data-action="sync-annotate" data-kind="${esc(item.item_kind)}" data-id="${esc(item.target_id)}" data-key="${esc(item.item_key)}" type="button">同步批注给今晚每日整理</button>`
                  : ""
              }
              ${
                reverted
                  ? `<span class="dr-pill dr-pill--warn">已从线上撤销</span>`
                  : isConfirmRevert
                    ? `<button class="dr-btn dr-btn--danger dr-btn--compact" data-action="confirm-revert" data-kind="${esc(item.item_kind)}" data-id="${esc(item.target_id)}" data-key="${esc(item.item_key)}" type="button">确认撤销线上记忆</button>
                       <button class="dr-btn dr-btn--tonal dr-btn--compact" data-action="cancel-revert" type="button">取消</button>`
                    : `<button class="dr-btn dr-btn--outlined dr-btn--compact" data-action="ask-revert" data-key="${esc(item.item_key)}" type="button">撤销/删掉线上记忆</button>`
              }
            </div>
          </div>
        </article>`;
      })
      .join("");
  }

  function renderRecallList() {
    const container = document.getElementById("recall-list");
    if (!container) return;
    const items = getFilteredRecallItems();
    if (!items.length) {
      container.innerHTML = `<div class="dr-empty">当前日期没有待抽查的跳过片段或未引用高信号原话。</div>`;
      return;
    }

    if (state.focusedIndex >= items.length) state.focusedIndex = Math.max(0, items.length - 1);

    container.innerHTML = items
      .map((item, idx) => {
        const rev = item.review || null;
        const revTone = rev ? verdictTone(rev.verdict) : "";
        const cardCls = [
          "dr-card dr-review-card",
          state.activeTab === "recall" && idx === state.focusedIndex ? "focused" : "",
          revTone ? `reviewed-${revTone}` : "",
        ]
          .filter(Boolean)
          .join(" ");

        const typeLabel = item.item_kind === "skipped_episode" ? "被跳过片段" : "未引用高信号原话";
        const typeTone = item.item_kind === "skipped_episode" ? "" : "dr-pill--warn";

        const win = item.exchange_window || [];
        const winHtml = win.length
          ? `<div class="dr-evidence-box"><div class="dr-exchange-window">${win
              .map(
                (t) =>
                  `<div class="dr-turn-row ${t.role === "cited" ? "is-cited" : ""}"><strong>${esc(fmtActor(t.actor))}</strong>：${esc(t.quote)}</div>`
              )
              .join("")}</div></div>`
          : "";

        const verdictButtons = RECALL_VERDICTS.map((v) => {
          const selected = rev && rev.verdict === v.id ? `selected-${v.tone}` : "";
          return `<button class="dr-verdict-btn ${selected}" data-action="rate" data-kind="${esc(item.item_kind)}" data-id="${esc(item.target_id)}" data-verdict="${esc(v.id)}" data-key="${esc(item.item_key)}" type="button">
            <kbd>${esc(v.key)}</kbd>${esc(v.label)}
          </button>`;
        }).join("");

        const noteVal = getDisplayedNoteValue(item);

        return `<article class="${cardCls}" data-index="${idx}" data-key="${esc(item.item_key)}">
          <div class="dr-card-meta">
            <div class="dr-pill-row">
              <span class="dr-pill ${typeTone}">${typeLabel}</span>
              <span class="dr-pill">${esc(item.source || "unknown")}</span>
              ${item.project ? `<span class="dr-pill">${esc(item.project)}</span>` : ""}
              ${item.chars ? `<span class="dr-pill">${esc(Number(item.chars) || 0)} 字</span>` : ""}
              ${item.time_span ? `<span class="dr-muted">${esc(item.time_span)}</span>` : ""}
            </div>
            <div class="dr-pill-row">
              ${rev ? `<span class="dr-pill dr-pill--${revTone}">${esc(verdictLabel(rev.verdict))}</span>` : '<span class="dr-pill">待抽查</span>'}
            </div>
          </div>

          <h3 class="dr-card-title">${esc(item.title || "(无标题片段)")}</h3>
          <div class="dr-alert-strip">跳过/未引用原因：${esc(item.reason || "低信号分流")}${item.focus_lens ? ` · 视角：${esc(item.focus_lens)}` : ""}</div>
          <div class="dr-card-body">${esc(item.preview || "(无预览文本)")}</div>
          ${winHtml}

          <div class="dr-verdict-row">${verdictButtons}</div>
          <div class="dr-note-row">
            <input class="dr-input" type="text" data-note-for="${esc(item.item_key)}" value="${esc(noteVal)}" placeholder="若标记「漏提」，写下本来应该提炼出的决策或长期记忆…" />
            <button class="dr-btn dr-btn--tonal dr-btn--compact" data-action="save-note" data-kind="${esc(item.item_kind)}" data-id="${esc(item.target_id)}" data-key="${esc(item.item_key)}" type="button">保存备注</button>
          </div>
        </article>`;
      })
      .join("");
  }

  function renderPlanAndSummary() {
    const payload = state.dayPayload;
    if (!payload) return;
    const box = document.getElementById("plan-telemetry-body");
    const dr = payload.dream_run;
    const plan = payload.extraction_plan || {};

    if (box) {
      const counts = plan.counts || {};
      const srcEntries = Object.entries(plan.source_distribution || {}).sort((a, b) => Number(b[1]) - Number(a[1]));
      const maxSrc = srcEntries.length ? Math.max(...srcEntries.map((x) => Number(x[1]) || 0), 1) : 1;

      const srcBars = srcEntries.length
        ? `<table class="dr-table"><thead><tr><th>数据源</th><th>片段/样本</th><th>占比</th></tr></thead><tbody>${srcEntries
            .map(([src, cnt]) => {
              const w = Math.round(((Number(cnt) || 0) / maxSrc) * 100);
              return `<tr><td><code>${esc(src)}</code></td><td>${esc(cnt)}</td><td><div class="dr-bar-track"><div class="dr-bar-fill" style="width:${w}%"></div></div></td></tr>`;
            })
            .join("")}</tbody></table>`
        : `<p class="dr-muted">无数据源分布记录。</p>`;

      const instrHtml = (plan.custom_extraction_instructions || []).length
        ? `<ul>${plan.custom_extraction_instructions.map((s) => `<li>${esc(s)}</li>`).join("")}</ul>`
        : `<p class="dr-muted">无额外指令。</p>`;

      box.innerHTML = `
        <div class="dr-pill-row" style="margin-bottom:12px;">
          <span class="dr-pill ${dr && dr.status === "succeeded" ? "dr-pill--ok" : "dr-pill--warn"}">状态：${esc((dr && dr.status) || "无运行")}</span>
          <span class="dr-pill">模型：${esc((dr && dr.model_used) || "N/A")}</span>
          <span class="dr-pill">策略：${esc(plan.execution_strategy || "N/A")}</span>
          ${dr ? `<span class="dr-pill">扫描 ${esc(Number(dr.episodes_scanned) || 0)} · 跳过噪音 ${esc(Number(dr.episodes_triaged_noise) || 0)} · 整理 ${esc(Number(dr.episodes_curated) || 0)}</span>` : ""}
          ${dr && (dr.input_tokens || dr.output_tokens) ? `<span class="dr-pill">Tokens: ${esc(Number(dr.input_tokens) || 0)} in / ${esc(Number(dr.output_tokens) || 0)} out</span>` : ""}
        </div>
        ${
          plan.goal_interpretation
            ? `<div class="dr-field"><div class="dr-label">本轮目标解读（Extraction Plan）</div><div class="dr-card-body" style="margin-bottom:0;">${esc(plan.goal_interpretation)}</div></div>`
            : ""
        }
        ${
          Object.keys(counts).length
            ? `<div class="dr-field"><div class="dr-label">规划分流统计</div><div class="dr-pill-row">
                <span class="dr-pill dr-pill--accent">深度提炼 extract_deep: ${esc(counts.extract_deep || 0)}</span>
                <span class="dr-pill">轻量归档 summarize_light: ${esc(counts.summarize_light || 0)}</span>
                <span class="dr-pill dr-pill--warn">噪音跳过 skip_noise: ${esc(counts.skip_noise || 0)}</span>
              </div></div>`
            : ""
        }
        <div class="dr-field"><div class="dr-label">本轮动态提取指令</div>${instrHtml}</div>
        <div class="dr-field"><div class="dr-label">当日来源分布</div>${srcBars}</div>
      `;
    }

    const dayRev = payload.day_review || {};
    state.dayRating = dayRev.day_rating || null;
    state.dayTags = new Set(dayRev.day_tags || []);

    document.querySelectorAll("#day-rating-group .dr-star-btn").forEach((btn) => {
      const r = Number(btn.getAttribute("data-rating"));
      btn.classList.toggle("active", r === state.dayRating);
    });

    const tagsWrap = document.getElementById("day-tags-group");
    if (tagsWrap) {
      const opts = payload.day_tag_options || [];
      tagsWrap.innerHTML = opts
        .map(
          (opt) =>
            `<button class="dr-chip ${state.dayTags.has(opt.id) ? "active" : ""}" data-day-tag="${esc(opt.id)}" type="button">${esc(opt.label)}</button>`
        )
        .join("");
    }

    const noteEl = document.getElementById("day-note-input");
    if (noteEl && document.activeElement !== noteEl) {
      noteEl.value = dayRev.day_note || "";
    }

    const doneBadge = document.getElementById("day-completed-badge");
    if (doneBadge) {
      doneBadge.classList.toggle("hidden", !dayRev.completed_at_ms);
    }
  }

  function renderTrendSvg(trend) {
    if (!trend || !trend.length) {
      return `<div class="dr-muted" style="padding:24px 0;">完成至少 1 天的评阅后，这里会显示每日精确率与漏提率趋势图。</div>`;
    }
    const recent = trend.slice(-14);
    const w = 480;
    const h = 150;
    const padL = 28;
    const padR = 14;
    const padT = 16;
    const padB = 26;
    const innerW = w - padL - padR;
    const innerH = h - padT - padB;
    const step = recent.length > 1 ? innerW / (recent.length - 1) : innerW / 2;

    const precPts = [];
    const missPts = [];
    const labels = [];
    recent.forEach((row, i) => {
      const x = recent.length > 1 ? padL + i * step : padL + innerW / 2;
      if (row.precision_rate != null) {
        const y = padT + (1 - Number(row.precision_rate)) * innerH;
        precPts.push({ x, y, v: row.precision_rate, d: row.date });
      }
      if (row.recall_miss_rate != null) {
        const y = padT + (1 - Number(row.recall_miss_rate)) * innerH;
        missPts.push({ x, y, v: row.recall_miss_rate, d: row.date });
      }
      if (recent.length <= 7 || i % 2 === 0 || i === recent.length - 1) {
        labels.push(`<text x="${x.toFixed(1)}" y="${h - 6}" text-anchor="middle" font-size="10" fill="currentColor" opacity="0.6">${esc(String(row.date || "").slice(5))}</text>`);
      }
    });

    const toPath = (pts) =>
      pts.map((p, i) => `${i === 0 ? "M" : "L"}${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ");

    return `<svg viewBox="0 0 ${w} ${h}" width="100%" height="155" role="img" aria-label="精确率与漏提率趋势图">
      <line x1="${padL}" y1="${padT}" x2="${w - padR}" y2="${padT}" stroke="currentColor" stroke-opacity="0.12" />
      <line x1="${padL}" y1="${padT + innerH / 2}" x2="${w - padR}" y2="${padT + innerH / 2}" stroke="currentColor" stroke-opacity="0.1" stroke-dasharray="3 3" />
      <line x1="${padL}" y1="${padT + innerH}" x2="${w - padR}" y2="${padT + innerH}" stroke="currentColor" stroke-opacity="0.15" />
      <text x="4" y="${padT + 4}" font-size="9" fill="currentColor" opacity="0.55">100%</text>
      <text x="8" y="${padT + innerH / 2 + 3}" font-size="9" fill="currentColor" opacity="0.55">50%</text>
      <text x="14" y="${padT + innerH + 3}" font-size="9" fill="currentColor" opacity="0.55">0%</text>
      ${precPts.length > 1 ? `<path d="${toPath(precPts)}" fill="none" stroke="var(--ok)" stroke-width="2" />` : ""}
      ${missPts.length > 1 ? `<path d="${toPath(missPts)}" fill="none" stroke="var(--error)" stroke-width="2" stroke-dasharray="4 3" />` : ""}
      ${precPts.map((p) => `<circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="3.5" fill="var(--ok)"><title>${esc(p.d)} 精确率 ${pct(p.v)}</title></circle>`).join("")}
      ${missPts.map((p) => `<circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="3.5" fill="var(--error)"><title>${esc(p.d)} 漏提率 ${pct(p.v)}</title></circle>`).join("")}
      ${labels.join("")}
    </svg>
    <div class="dr-pill-row" style="margin-top:6px;">
      <span class="dr-pill dr-pill--ok">● 提取精确率（越高越好）</span>
      <span class="dr-pill dr-pill--error">● 召回漏提率（越低越好）</span>
    </div>`;
  }

  function renderColoredDiff(diffText) {
    if (!diffText) return "";
    return diffText
      .split("\n")
      .map((line) => {
        if (line.startsWith("+") && !line.startsWith("+++")) {
          return `<span class="dr-diff-add">${esc(line)}</span>`;
        }
        if (line.startsWith("-") && !line.startsWith("---")) {
          return `<span class="dr-diff-del">${esc(line)}</span>`;
        }
        if (line.startsWith("@@")) {
          return `<span class="dr-diff-hunk">${esc(line)}</span>`;
        }
        return esc(line);
      })
      .join("\n");
  }

  function renderOptimizationTab() {
    const a = state.analytics;
    const p = state.proposal;
    if (!a || !p) return;

    const kpis = document.getElementById("analytics-kpis");
    if (kpis) {
      const cards = [
        { label: "累计评阅条数", value: String(a.total_reviewed || 0), sub: `覆盖 ${a.days_reviewed || 0} 天` },
        { label: "提取精确率", value: pct(a.precision_rate), sub: `已评新提取 ${a.total_extracted_reviewed || 0} 条` },
        { label: "噪声占比", value: pct(a.noise_rate), sub: `瞬时/过时 ${pct(a.stale_rate)}` },
        { label: "脑补失真率", value: pct(a.over_extrapolated_rate), sub: `缺引用 ${pct(a.incomplete_citation_rate)}` },
        { label: "召回漏提率", value: pct(a.recall_miss_rate), sub: `已抽查 ${a.total_recall_reviewed || 0} 条` },
        { label: "日评均分", value: a.avg_day_rating != null ? `${a.avg_day_rating} / 5` : "—", sub: "主观体感评分" },
      ];
      kpis.innerHTML = cards
        .map(
          (c) => `<div class="dr-kpi-card">
            <div class="dr-kpi-label">${esc(c.label)}</div>
            <div class="dr-kpi-value">${esc(c.value)}</div>
            <div class="dr-kpi-sub">${esc(c.sub)}</div>
          </div>`
        )
        .join("");
    }

    const trendEl = document.getElementById("analytics-trend-chart");
    if (trendEl) trendEl.innerHTML = renderTrendSvg(a.daily_trend || []);

    const failEl = document.getElementById("analytics-failures");
    if (failEl) {
      const list = a.failure_ranking || [];
      if (!list.length) {
        failEl.innerHTML = `<p class="dr-muted">暂无错误/漏提样本。继续每日评阅后将自动聚类高频根因。</p>`;
      } else {
        failEl.innerHTML = `<table class="dr-table"><thead><tr><th>错误类型</th><th>次数</th><th>占比</th></tr></thead><tbody>${list
          .map(
            (r) => `<tr><td>${esc(r.label)}</td><td>${esc(r.count)}</td><td>${esc(pct(r.rate))}</td></tr>`
          )
          .join("")}</tbody></table>`;
      }
    }

    const srcEl = document.getElementById("analytics-sources");
    if (srcEl) {
      const list = a.source_breakdown || [];
      if (!list.length) {
        srcEl.innerHTML = `<p class="dr-muted">暂无数据源维度的评阅统计。</p>`;
      } else {
        srcEl.innerHTML = `<table class="dr-table"><thead><tr><th>数据源</th><th>新提取精确率</th><th>召回漏提率</th><th>样本</th></tr></thead><tbody>${list
          .map(
            (r) => `<tr><td><code>${esc(r.source)}</code></td><td>${esc(pct(r.precision_rate))}</td><td>${esc(pct(r.recall_miss_rate))}</td><td>${esc((Number(r.extracted) || 0) + (Number(r.recall_checked) || 0))}</td></tr>`
          )
          .join("")}</tbody></table>`;
      }
    }

    const mdlEl = document.getElementById("analytics-models");
    if (mdlEl) {
      const list = a.model_breakdown || [];
      if (!list.length) {
        mdlEl.innerHTML = `<p class="dr-muted">暂无模型维度的评阅统计。</p>`;
      } else {
        mdlEl.innerHTML = `<table class="dr-table"><thead><tr><th>模型</th><th>精确率</th><th>漏提率</th><th>样本</th></tr></thead><tbody>${list
          .map(
            (r) => `<tr><td><code>${esc(r.model)}</code></td><td>${esc(pct(r.precision_rate))}</td><td>${esc(pct(r.recall_miss_rate))}</td><td>${esc((Number(r.extracted) || 0) + (Number(r.recall_checked) || 0))}</td></tr>`
          )
          .join("")}</tbody></table>`;
      }
    }

    const confEl = document.getElementById("proposal-confidence");
    const optBadge = document.getElementById("badge-opt");
    if (confEl) {
      const labels = { none: "待积累样本", low: "低置信度（样本较少）", medium: "中置信度", high: "高置信度" };
      confEl.textContent = labels[p.confidence] || String(p.confidence || "");
      confEl.className = `dr-pill ${p.confidence === "high" ? "dr-pill--ok" : p.ready ? "dr-pill--accent" : ""}`;
    }
    if (optBadge) {
      optBadge.classList.toggle("hidden", !p.has_changes);
    }

    const recsEl = document.getElementById("proposal-recommendations");
    if (recsEl) {
      const recs = p.recommendations || [];
      if (!recs.length) {
        recsEl.innerHTML = `<div class="dr-empty">当前时间窗口内尚未发现需要修订提取规则的负面/漏提模式。<br/>当你标记噪声、脑补或漏提后，这里会自动汇总定向规则建议与 Diff 预览。</div>`;
      } else {
        recsEl.innerHTML = recs
          .map((r) => {
            const prio = String(r.priority || "medium").toUpperCase();
            return `<div class="dr-rec-item">
              <div class="dr-rec-title">
                <span class="dr-pill ${r.priority === "high" ? "dr-pill--error" : "dr-pill--warn"}">${esc(prio)}</span>
                <span>${esc(r.title)}</span>
              </div>
              <div class="dr-hint" style="margin-bottom:4px;">${esc(r.evidence_summary)}</div>
              <div style="font-size:13px;">${esc(r.rule_bullet)}</div>
            </div>`;
          })
          .join("");
      }
    }

    const diffSec = document.getElementById("proposal-diff-section");
    const diffPre = document.getElementById("proposal-diff-pre");
    const editor = document.getElementById("proposal-skill-editor");
    const chk = document.getElementById("proposal-confirm-check");
    const applyBtn = document.getElementById("btn-apply-proposal");
    if (diffSec && diffPre && editor) {
      diffSec.classList.toggle("hidden", !p.has_changes);
      if (p.has_changes) {
        diffPre.innerHTML = renderColoredDiff(p.unified_diff || "");
        if (!state.editorDirty && document.activeElement !== editor) {
          editor.value = p.proposed_markdown || "";
          if (chk) chk.checked = false;
          if (applyBtn) applyBtn.disabled = true;
        }
      }
    }
  }

  function applyDayPayload(payload) {
    state.currentDate = payload.date;
    state.dayPayload = payload;
    state.focusedIndex = 0;
    state.pendingRevertKey = null;
    state.draftNotes.clear();
    setUrlDateParam(payload.date);
    renderDateSelector();
    renderProgressHeader();
    renderPrecisionList();
    renderRecallList();
    renderPlanAndSummary();
  }

  async function loadDatesAndInitialDay() {
    const res = await apiJson("/api/v1/daily-review/dates?limit=30");
    state.dates = (res.dates || []).slice().sort((a, b) => String(b.date).localeCompare(String(a.date)));
    const requested = getUrlDateParam();
    const target = requested || res.default_date || (state.dates[0] && state.dates[0].date);
    if (requested && !state.dates.some((d) => d.date === requested)) {
      state.dates.push({ date: requested, reviewed_count: 0, completed: false });
      state.dates.sort((a, b) => String(b.date).localeCompare(String(a.date)));
    }
    if (target) {
      await loadDay(target);
    }
    loadOptimizationData(false).catch(() => {});
  }

  async function loadDay(dateStr) {
    const reqId = ++state.dayReqSeq;
    const payload = await apiJson(`/api/v1/daily-review/day/${encodeURIComponent(dateStr)}`);
    if (reqId !== state.dayReqSeq) return;
    applyDayPayload(payload);
  }

  async function refreshCurrentDaySnapshot() {
    if (!state.currentDate) return;
    const reqId = ++state.dayReqSeq;
    const res = await apiJson("/api/v1/daily-review/prepare", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ date: state.currentDate, force_refresh: true }),
    });
    if (reqId !== state.dayReqSeq) return;
    if (res && res.payload) {
      applyDayPayload(res.payload);
    }
  }

  async function loadOptimizationData(forceResetEditor) {
    const reqId = ++state.optReqSeq;
    const days = state.analyticsDays;
    const [analytics, proposal] = await Promise.all([
      apiJson(`/api/v1/daily-review/analytics?days=${days}`),
      apiJson(`/api/v1/daily-review/optimization-proposal?days=${days}`),
    ]);
    if (reqId !== state.optReqSeq) return;
    if (forceResetEditor) state.editorDirty = false;
    state.analytics = analytics;
    state.proposal = proposal;
    state.optStale = false;
    renderOptimizationTab();
  }

  function findItemByKey(itemKey) {
    if (!state.dayPayload) return null;
    const all = [
      ...(state.dayPayload.extracted_items || []),
      ...(state.dayPayload.recall_candidates || []),
    ];
    return all.find((x) => x.item_key === itemKey) || null;
  }

  function getNoteValue(itemKey) {
    if (state.draftNotes.has(itemKey)) {
      return String(state.draftNotes.get(itemKey) || "").trim();
    }
    const input = document.querySelector(`[data-note-for="${escAttrSelector(itemKey)}"]`);
    return input ? input.value.trim() : "";
  }

  async function submitItemRating(kind, targetId, verdict, itemKey, syncLive) {
    if (!state.currentDate) return;
    const targetDate = state.currentDate;
    const note = getNoteValue(itemKey);
    const res = await apiJson("/api/v1/daily-review/rate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        date: targetDate,
        item_kind: kind,
        target_id: targetId,
        verdict,
        note,
        sync_live: syncLive || "none",
      }),
    });

    if (state.currentDate !== targetDate) return;
    const item = findItemByKey(itemKey);
    if (item) {
      item.review = res.saved;
      if (res.item_status) item.status = res.item_status;
      if (res.diff_status) item.diff_status = res.diff_status;
    }
    state.draftNotes.delete(itemKey);
    if (state.dayPayload && res.progress) {
      state.dayPayload.progress = res.progress;
    }
    state.pendingRevertKey = null;
    state.optStale = true;
    renderProgressHeader();
    renderPrecisionList();
    renderRecallList();

    const dateRow = state.dates.find((d) => d.date === targetDate);
    if (dateRow && res.progress) {
      dateRow.reviewed_count = res.progress.total_reviewed;
      renderDateSelector();
    }

    if (syncLive && syncLive !== "none" && res.live_action) {
      showToast(res.live_action.detail || "已同步操作");
    } else {
      showToast(`已标记：${verdictLabel(verdict)}`);
    }
    if (state.activeTab === "optimize") {
      loadOptimizationData(false).catch(() => {});
    }
  }

  async function submitDaySummary(markCompleted) {
    if (!state.currentDate) return;
    const targetDate = state.currentDate;
    const noteEl = document.getElementById("day-note-input");
    const res = await apiJson("/api/v1/daily-review/day-summary", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        date: targetDate,
        day_rating: state.dayRating,
        day_tags: Array.from(state.dayTags),
        day_note: noteEl ? noteEl.value.trim() : "",
        mark_completed: Boolean(markCompleted),
      }),
    });
    if (state.currentDate !== targetDate) return;
    if (state.dayPayload) {
      state.dayPayload.day_review = res.day_review;
    }
    const dateRow = state.dates.find((d) => d.date === targetDate);
    if (dateRow && markCompleted) {
      dateRow.completed = true;
      renderDateSelector();
    }
    state.optStale = true;
    renderPlanAndSummary();
    showToast(markCompleted ? "已完成今日评阅，评价已入库" : "已保存复盘笔记");
  }

  function switchTab(tabName) {
    state.activeTab = tabName;
    state.focusedIndex = 0;
    document.querySelectorAll(".dr-tab").forEach((btn) => {
      const active = btn.getAttribute("data-tab") === tabName;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });
    ["precision", "recall", "plan", "optimize"].forEach((t) => {
      const panel = document.getElementById(`panel-${t}`);
      if (panel) panel.classList.toggle("hidden", t !== tabName);
    });
    if (tabName === "precision" || tabName === "recall") {
      updateFocusRingInPlace();
    }
    if (tabName === "optimize" && (state.optStale || !state.analytics)) {
      loadOptimizationData(false).catch((err) => showToast(`加载统计失败：${err.message}`));
    }
  }

  function scrollFocusedCardIntoView() {
    const sel = state.activeTab === "precision" ? "#precision-list" : "#recall-list";
    const card = document.querySelector(`${sel} .dr-review-card.focused`);
    if (card && typeof card.scrollIntoView === "function") {
      card.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  }

  function bindEvents() {
    document.querySelectorAll(".dr-tab").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.getAttribute("data-tab")));
    });

    const dateSel = document.getElementById("date-select");
    if (dateSel) {
      dateSel.addEventListener("change", () => {
        loadDay(dateSel.value).catch((err) => showToast(`切换日期失败：${err.message}`));
      });
    }

    const prevBtn = document.getElementById("btn-prev-date");
    if (prevBtn) {
      prevBtn.addEventListener("click", () => {
        const idx = state.dates.findIndex((r) => r.date === state.currentDate);
        if (idx >= 0 && idx < state.dates.length - 1) {
          loadDay(state.dates[idx + 1].date).catch((err) => showToast(err.message));
        }
      });
    }

    const nextBtn = document.getElementById("btn-next-date");
    if (nextBtn) {
      nextBtn.addEventListener("click", () => {
        const idx = state.dates.findIndex((r) => r.date === state.currentDate);
        if (idx > 0) {
          loadDay(state.dates[idx - 1].date).catch((err) => showToast(err.message));
        }
      });
    }

    const refreshBtn = document.getElementById("btn-refresh");
    if (refreshBtn) {
      refreshBtn.addEventListener("click", () => {
        refreshCurrentDaySnapshot()
          .then(() => showToast("已重新构建当日快照"))
          .catch((err) => showToast(`刷新失败：${err.message}`));
      });
    }

    document.getElementById("precision-filters")?.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-filter]");
      if (!btn) return;
      state.precisionFilter = btn.getAttribute("data-filter");
      state.focusedIndex = 0;
      document.querySelectorAll("#precision-filters .dr-chip").forEach((c) => {
        c.classList.toggle("active", c === btn);
      });
      renderPrecisionList();
    });

    document.getElementById("recall-filters")?.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-filter]");
      if (!btn) return;
      state.recallFilter = btn.getAttribute("data-filter");
      state.focusedIndex = 0;
      document.querySelectorAll("#recall-filters .dr-chip").forEach((c) => {
        c.classList.toggle("active", c === btn);
      });
      renderRecallList();
    });

    document.getElementById("analytics-window-group")?.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-days]");
      if (!btn) return;
      state.analyticsDays = Number(btn.getAttribute("data-days"));
      document.querySelectorAll("#analytics-window-group .dr-chip").forEach((c) => {
        c.classList.toggle("active", c === btn);
      });
      loadOptimizationData(true).catch((err) => showToast(err.message));
    });

    // Preserve draft notes across re-renders (H5)
    const handleDraftInput = (e) => {
      const inp = e.target.closest("[data-note-for]");
      if (!inp) return;
      const key = inp.getAttribute("data-note-for");
      if (key) state.draftNotes.set(key, inp.value);
    };
    document.getElementById("precision-list")?.addEventListener("input", handleDraftInput);
    document.getElementById("recall-list")?.addEventListener("input", handleDraftInput);

    const handleCardClick = (e) => {
      const card = e.target.closest(".dr-review-card");
      if (card) {
        const idx = Number(card.getAttribute("data-index"));
        if (!Number.isNaN(idx) && idx !== state.focusedIndex) {
          state.focusedIndex = idx;
          updateFocusRingInPlace();
        }
      }

      const btn = e.target.closest("[data-action]");
      if (!btn) return;
      const action = btn.getAttribute("data-action");
      const key = btn.getAttribute("data-key") || "";
      const kind = btn.getAttribute("data-kind") || "";
      const id = btn.getAttribute("data-id") || "";

      if (action === "toggle-evidence") {
        const target = findItemByKey(key);
        if (target) {
          state.evidenceOpenOverride.set(key, !isEvidenceOpen(target));
        }
        renderPrecisionList();
        return;
      }
      if (action === "rate") {
        const verdict = btn.getAttribute("data-verdict") || "";
        submitItemRating(kind, id, verdict, key, "none").catch((err) => showToast(`保存失败：${err.message}`));
        return;
      }
      if (action === "save-note") {
        const item = findItemByKey(key);
        const existingVerdict = item && item.review && item.review.verdict;
        if (!existingVerdict) {
          showToast("请先点击上方的判定标签，再保存批注");
          return;
        }
        submitItemRating(kind, id, existingVerdict, key, "none").catch((err) => showToast(`保存失败：${err.message}`));
        return;
      }
      if (action === "sync-annotate") {
        const item = findItemByKey(key);
        const existingVerdict = item && item.review && item.review.verdict;
        if (!existingVerdict) {
          showToast("请先选择判定标签，再同步批注给今晚每日整理");
          return;
        }
        submitItemRating(kind, id, existingVerdict, key, "annotate").catch((err) => showToast(`同步失败：${err.message}`));
        return;
      }
      if (action === "ask-revert") {
        state.pendingRevertKey = key;
        renderPrecisionList();
        return;
      }
      if (action === "cancel-revert") {
        state.pendingRevertKey = null;
        renderPrecisionList();
        return;
      }
      if (action === "confirm-revert") {
        const item = findItemByKey(key);
        const v = (item && item.review && item.review.verdict) || "noise";
        submitItemRating(kind, id, v, key, "revert").catch((err) => showToast(`撤销失败：${err.message}`));
      }
    };

    document.getElementById("precision-list")?.addEventListener("click", handleCardClick);
    document.getElementById("recall-list")?.addEventListener("click", handleCardClick);

    document.getElementById("day-rating-group")?.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-rating]");
      if (!btn) return;
      state.dayRating = Number(btn.getAttribute("data-rating"));
      document.querySelectorAll("#day-rating-group .dr-star-btn").forEach((b) => {
        b.classList.toggle("active", b === btn);
      });
    });

    document.getElementById("day-tags-group")?.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-day-tag]");
      if (!btn) return;
      const tag = btn.getAttribute("data-day-tag");
      if (state.dayTags.has(tag)) state.dayTags.delete(tag);
      else state.dayTags.add(tag);
      btn.classList.toggle("active", state.dayTags.has(tag));
    });

    document.getElementById("btn-save-summary")?.addEventListener("click", () => {
      submitDaySummary(false).catch((err) => showToast(`保存失败：${err.message}`));
    });
    document.getElementById("btn-complete-day")?.addEventListener("click", () => {
      submitDaySummary(true).catch((err) => showToast(`提交失败：${err.message}`));
    });

    document.getElementById("btn-export-golden")?.addEventListener("click", () => {
      window.location.href = `/api/v1/daily-review/golden-set?days=${state.analyticsDays}&download=true`;
      showToast("正在导出黄金评测集 JSON…");
    });

    document.getElementById("btn-copy-agent-prompt")?.addEventListener("click", async () => {
      const text = (state.proposal && state.proposal.agent_optimization_prompt) || "";
      if (!text) return;
      try {
        await navigator.clipboard.writeText(text);
        showToast("已复制深度优化 Prompt，可直接粘贴给 Agent");
      } catch (_) {
        showToast("无法访问剪贴板，请手动复制");
      }
    });

    const editorEl = document.getElementById("proposal-skill-editor");
    if (editorEl) {
      editorEl.addEventListener("input", () => {
        state.editorDirty = true;
      });
    }

    const confirmChk = document.getElementById("proposal-confirm-check");
    const applyBtn = document.getElementById("btn-apply-proposal");
    if (confirmChk && applyBtn) {
      confirmChk.addEventListener("change", () => {
        applyBtn.disabled = !confirmChk.checked || state.applyingProposal;
      });
      applyBtn.addEventListener("click", async () => {
        if (!confirmChk.checked || state.applyingProposal) return;
        const markdown = editorEl ? editorEl.value : "";
        state.applyingProposal = true;
        applyBtn.disabled = true;
        try {
          await apiJson("/api/v1/daily-review/optimization-proposal/apply", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              markdown,
              confirm: true,
              note: `Applied from daily review UI (${state.currentDate || ""})`,
            }),
          });
          state.editorDirty = false;
          confirmChk.checked = false;
          showToast("已应用到本机 context-curator/SKILL.md，下一轮整理生效");
          await loadOptimizationData(true);
        } catch (err) {
          showToast(`应用失败：${err.message}`);
          applyBtn.disabled = !confirmChk.checked;
        } finally {
          state.applyingProposal = false;
        }
      });
    }

    // Keyboard shortcuts (disabled while typing inside inputs/textareas/selects)
    document.addEventListener("keydown", (e) => {
      const tag = (e.target && e.target.tagName) || "";
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || e.metaKey || e.ctrlKey || e.altKey) {
        return;
      }
      if (state.activeTab !== "precision" && state.activeTab !== "recall") return;
      const items = state.activeTab === "precision" ? getFilteredPrecisionItems() : getFilteredRecallItems();
      if (!items.length) return;

      const key = e.key.toLowerCase();
      if (key === "j") {
        e.preventDefault();
        state.focusedIndex = Math.min(items.length - 1, state.focusedIndex + 1);
        updateFocusRingInPlace();
        scrollFocusedCardIntoView();
        return;
      }
      if (key === "k") {
        e.preventDefault();
        state.focusedIndex = Math.max(0, state.focusedIndex - 1);
        updateFocusRingInPlace();
        scrollFocusedCardIntoView();
        return;
      }
      const current = items[state.focusedIndex];
      if (!current) return;

      if (key === "e" && state.activeTab === "precision") {
        e.preventDefault();
        state.evidenceOpenOverride.set(current.item_key, !isEvidenceOpen(current));
        renderPrecisionList();
        return;
      }
      if (key === "n") {
        e.preventDefault();
        const input = document.querySelector(`[data-note-for="${escAttrSelector(current.item_key)}"]`);
        if (input) input.focus();
        return;
      }
      const list = state.activeTab === "precision" ? EXTRACTED_VERDICTS : RECALL_VERDICTS;
      const matched = list.find((v) => v.key === key);
      if (matched) {
        e.preventDefault();
        submitItemRating(current.item_kind, current.target_id, matched.id, current.item_key, "none").catch((err) =>
          showToast(`保存失败：${err.message}`)
        );
      }
    });
  }

  document.addEventListener("DOMContentLoaded", () => {
    bindEvents();
    loadDatesAndInitialDay().catch((err) => {
      const list = document.getElementById("precision-list");
      if (list) list.innerHTML = `<div class="dr-empty">加载评阅数据失败：${esc(err.message)}</div>`;
    });
  });
})();
