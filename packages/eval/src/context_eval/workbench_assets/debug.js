// ==================== Developer Debug: Fidelity Ledger, Profiles, Retrieval & Benchmarks ====================
function renderExchangeBlock(q) {
  const win = q.exchange_window || [];
  if (win.length > 1) {
    return `<div class="exchange">${win.map(t => {
      const cls = t.role === "cited" ? "cited" : "";
      const tag = t.role === "cited" ? "命中证据" : (t.role === "prev_context" ? "上文" : "下文");
      return `<div class="turn ${cls}"><div class="turn-meta">${tag} · ${esc(t.raw_id)} · ${esc(t.actor)} (${esc(t.source)})</div>${esc(t.quote)}</div>`;
    }).join("")}</div>`;
  }
  return `<div class="exchange"><div class="turn cited"><div class="turn-meta">命中证据 · ${esc(q.raw_id)} · ${esc(q.actor)} (${esc(q.source)})</div>${esc(q.quote)}</div></div>`;
}


// Developer-only Fidelity Adjudication Ledger (kept strictly inside Debug -> 忠实度裁决)
function renderFidelityDebug(containerEl) {
  const el = containerEl || document.getElementById("tab-debug-fidelity");
  if (!el) return;
  const ov = STATE.overview;
  if (!ov) { el.innerHTML = `<div class="list"><div class="empty">加载忠实度评测中…</div></div>`; return; }
  const f = ov.fidelity || {};
  const a = ov.adjudications || {};
  const latest = a.latest_by_key || {};

  const statsHtml = `
    <div class="stat-strip">
      <div class="stat-cell">
        <div class="stat-num">${pct(f.avg_claim_support_rate)}</div>
        <div class="stat-lbl">Claim Support</div>
        <div class="stat-sub">${(f.total_claims_checked || 0) - (f.total_unsupported_claims || 0)}/${f.total_claims_checked || 0} claims verified</div>
      </div>
      <div class="stat-cell">
        <div class="stat-num">${pct(f.durability_hygiene_rate)}</div>
        <div class="stat-lbl">Anti-Noise</div>
        <div class="stat-sub">${f.total_noise_flags || 0} noise flags</div>
      </div>
      <div class="stat-cell">
        <div class="stat-num">${pct(f.avg_episode_signal_coverage)}</div>
        <div class="stat-lbl">Signal Coverage</div>
        <div class="stat-sub">${(f.episode_omissions || []).length} curated episodes</div>
      </div>
      <div class="stat-cell">
        <div class="stat-num">${a.total_adjudicated || 0}</div>
        <div class="stat-lbl">Adjudicated</div>
        <div class="stat-sub">${a.query_feedback_count || 0} rated queries</div>
      </div>
    </div>
  `;

  const subBar = `
    <div class="lead">
      <div class="sub-seg">
        <button class="${STATE.memSub === "fidelity" ? "on" : ""}" onclick="STATE.memSub='fidelity'; renderFidelityDebug();">长期记忆与裁决 (${(f.items || []).length})</button>
        <button class="${STATE.memSub === "omissions" ? "on" : ""}" onclick="STATE.memSub='omissions'; renderFidelityDebug();">遗漏原话抽查 (${(f.episode_omissions || []).length})</button>
      </div>
      <span style="font-size:12px;color:var(--muted);">每条记忆均附 ±1 轮问答上下文窗口，便于人工复核</span>
    </div>
  `;

  let bodyHtml = "";
  if (STATE.memSub === "fidelity") {
    const verdicts = [
      ["accurate", "准确"],
      ["over_extrapolated", "脑补越权"],
      ["incomplete_citation", "缺引用"],
      ["wrong_supersession", "覆盖关系错"],
      ["noise", "噪声应删"],
    ];
    bodyHtml = (f.items || []).map(it => {
      const key = `${it.item_kind}:${it.item_id}`;
      const existing = latest[key];
      const cls = it.claim_support_rate >= 0.99 ? "ok" : (it.claim_support_rate >= 0.6 ? "amber" : "bad");
      const unsup = (it.unsupported_claims || []).map(c => `<span class="chip bad">未证实: ${esc(c)}</span>`).join("");
      const sup = (it.supported_claims || []).map(c => `<span class="chip ok">${esc(c)}</span>`).join("");
      const noiseChips = (it.noise_flags || []).map(fl => `<span class="chip amber">${esc(fl)}</span>`).join("");
      const quotes = (it.evidence_quotes || []).map(renderExchangeBlock).join("") || `<div class="exchange"><div class="turn">无非隐私引用摘录</div></div>`;
      const noteId = `note_${it.item_id}`;
      const btns = verdicts.map(([v, lbl]) =>
        `<button class="pill sm ${existing && existing.verdict === v ? "selected" : "outline"}" data-action="submit-verdict" data-item-kind="${esc(it.item_kind)}" data-item-id="${esc(it.item_id)}" data-verdict="${esc(v)}" data-note-id="${esc(noteId)}" data-project="${esc(it.project || "")}" data-title="${esc(it.topic_or_title || "")}">${lbl}</button>`
      ).join("");
      return `<div class="list"><div class="list-pad">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:10px;">
          <div style="display:flex;align-items:center;gap:7px;flex-wrap:wrap;">
            <strong style="font-size:13.5px;">${esc(it.topic_or_title)}</strong>
            <span class="chip mono">${esc(it.item_kind)}:${esc(it.status)}</span>
            <span class="chip accent">${esc(it.project || "global")}</span>
          </div>
          <div style="display:flex;gap:5px;flex-wrap:wrap;">
            <span class="chip ${cls}">Support ${pct(it.claim_support_rate)}</span>
            ${noiseChips || `<span class="chip ok">Clean</span>`}
            ${existing ? `<span class="chip ok">已裁决: ${esc(existing.verdict)}</span>` : ""}
          </div>
        </div>
        <div class="split">
          <div class="pane">
            <div class="pane-h">压缩后的长期记忆</div>
            <div style="line-height:1.6;">${esc(it.statement)}</div>
            <div class="pill-row">${sup}${unsup}</div>
          </div>
          <div class="pane">
            <div class="pane-h">原始问答证据窗口 (${(it.evidence_ids || []).length})</div>
            ${quotes}
          </div>
        </div>
        <div class="act-bar">
          ${btns}
          <input id="${noteId}" class="note-in" type="text" value="${esc(existing ? existing.note : "")}" placeholder="写下纠偏备注或讨论" />
        </div>
      </div></div>`;
    }).join("") || `<div class="list"><div class="empty">当前范围暂无已整理的长期记忆。</div></div>`;
  } else {
    bodyHtml = (f.episode_omissions || []).map(ep => {
      const cls = ep.coverage_rate >= 0.85 ? "ok" : (ep.coverage_rate >= 0.5 ? "amber" : "bad");
      const turns = (ep.omitted_turns || []).map(t => {
        const key = `omitted_turn:${t.raw_id}`;
        const existing = latest[key];
        const noteId = `om_${t.raw_id}`;
        return `<div class="pane" style="margin-top:10px;">
          <div style="display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:6px;">
            <span class="chip mono">${esc(t.raw_id)} · ${esc(t.source)}</span>
            ${existing ? `<span class="chip ok">已标记: ${esc(existing.verdict)}</span>` : ""}
          </div>
          ${renderExchangeBlock({ raw_id: t.raw_id, actor: "self", source: t.source, quote: t.quote || "(no quote)", exchange_window: t.exchange_window || [] })}
          <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center;margin-top:8px;">
            <button class="pill sm ${existing && existing.verdict === "must_capture" ? "selected" : "outline"}" data-action="submit-verdict" data-item-kind="omitted_turn" data-item-id="${esc(t.raw_id)}" data-verdict="must_capture" data-note-id="${esc(noteId)}" data-project="${esc(ep.project||"")}" data-title="${esc(ep.title||"")}">漏记了，需补入</button>
            <button class="pill sm ${existing && existing.verdict === "safe_to_skip" ? "selected" : "outline"}" data-action="submit-verdict" data-item-kind="omitted_turn" data-item-id="${esc(t.raw_id)}" data-verdict="safe_to_skip" data-note-id="${esc(noteId)}" data-project="${esc(ep.project||"")}" data-title="${esc(ep.title||"")}">可忽略</button>
            <input id="${noteId}" class="note-in" type="text" value="${esc(existing ? existing.note : "")}" placeholder="备注归属个人记忆或项目档案" />
          </div>
        </div>`;
      }).join("") || `<div style="font-size:12.5px;color:var(--green);margin-top:6px;">无高信号遗漏</div>`;
      return `<div class="list"><div class="list-pad">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
          <div style="display:flex;align-items:center;gap:7px;flex-wrap:wrap;">
            <strong>${esc(ep.title)}</strong>
            <span class="chip mono">${esc(ep.episode_id)}</span>
            <span class="chip accent">${esc(ep.project || "unassigned")}</span>
          </div>
          <span class="chip ${cls}">覆盖 ${ep.covered_high_signal_turns}/${ep.high_signal_human_turns} (${pct(ep.coverage_rate)})</span>
        </div>
        ${turns}
      </div></div>`;
    }).join("") || `<div class="list"><div class="empty">暂无待抽查的 Episode。</div></div>`;
  }

  el.innerHTML = statsHtml + subBar + bodyHtml;
}

async function submitVerdict(kind, id, verdict, noteId, project, summary) {
  const note = document.getElementById(noteId)?.value || "";
  await fetch("/api/debug/adjudicate", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({ target_kind: kind, target_id: id, verdict, note, project: project || null, snapshot_summary: summary }),
  });
  await reloadAll(false);
  showToast(`已保存人工裁决：${verdict}`);
}

// ==================== View 4: Project Profiles ====================
function _bindProfilesEvents(host) {
  if (!host || host.dataset.profBound === "1") return;
  host.dataset.profBound = "1";
  host.addEventListener("click", (ev) => {
    const btn = ev.target instanceof Element ? ev.target.closest("[data-prof-action]") : null;
    if (!btn || !host.contains(btn)) return;
    if (btn.dataset.profAction === "toggle-list") {
      const key = btn.dataset.profKey || "";
      if (!key) return;
      if (!STATE.profileListExpanded) STATE.profileListExpanded = {};
      STATE.profileListExpanded[key] = !STATE.profileListExpanded[key];
      renderProfiles();
    }
  });
}

function _renderClampedProfileList(title, itemsHtml, expandKey) {
  if (!itemsHtml.length) return "";
  const cap = 3;
  const expanded = Boolean((STATE.profileListExpanded || {})[expandKey]);
  const visible = expanded ? itemsHtml : itemsHtml.slice(0, cap);
  const hiddenCount = Math.max(0, itemsHtml.length - cap);
  const toggleHtml = hiddenCount > 0
    ? `<button type="button" class="md-btn md-btn--text md-btn--compact prof-more-btn" data-prof-action="toggle-list" data-prof-key="${esc(expandKey)}" aria-expanded="${expanded ? "true" : "false"}">${expanded ? "收起 ▴" : `展开更多 (${hiddenCount}) ▾`}</button>`
    : "";
  return `<div class="prof-sec"><div class="pane-h">${esc(title)}</div><ul class="pts">${visible.join("")}</ul>${toggleHtml}</div>`;
}

function renderProfiles() {
  const el = document.getElementById("tab-profiles");
  if (!el) return;
  _bindProfilesEvents(el);
  const profs = (STATE.overview || {}).project_profiles || [];
  const headHtml = `
    <div class="tl-head">
      <div>
        <h1 class="tl-title">项目档案</h1>
        <div class="tl-sub">存放项目名称、仓库、域名与状态入口，方便 Agent 快速定位。</div>
      </div>
    </div>
  `;
  if (!profs.length) {
    el.innerHTML = `${headHtml}<div class="list"><div class="empty"><strong>暂无项目档案</strong>整理过项目仓库、域名或状态入口后，会显示在这里。</div></div>`;
    return;
  }
  el.innerHTML = `
    ${headHtml}
    <div class="prof-grid">
      ${profs.map(p => {
        const ptrItems = (p.status_pointers || []).map(sp => `<li><strong>${esc(sp.label)}</strong> — ${_mdInline(esc(sp.how_to_check))}</li>`);
        const noteItems = (p.tech_notes || []).map(n => `<li>${_mdInline(esc(n))}</li>`);
        const ptrSec = _renderClampedProfileList("状态入口", ptrItems, `${p.project}:ptrs`);
        const noteSec = _renderClampedProfileList("技术备忘", noteItems, `${p.project}:notes`);
        return `<div class="prof-card">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:6px;">
            <strong style="font-size:14px;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(p.display_name)}</strong>
            <span class="chip mono accent" style="flex:none;">${esc(p.project)}</span>
          </div>
          <div style="font-size:12.5px;color:var(--fg-2);margin-bottom:10px;line-height:1.55;">${_mdInline(esc(p.summary))}</div>
          <div class="pill-row">
            ${(p.domains || []).map(d => `<span class="chip accent" title="${esc(d)}">${esc(d)}</span>`).join("")}
            ${(p.repos || []).map(r => `<span class="chip mono" title="${esc(r)}">${esc(r)}</span>`).join("")}
          </div>
          ${ptrSec}
          ${noteSec}
        </div>`;
      }).join("")}
    </div>
  `;
}

// ==================== View 5: Live Retrieval Debugger ====================
function renderQuery() {
  const el = document.getElementById("tab-query");
  const projs = (STATE.overview || {}).projects || [];
  const res = STATE.lastQuery;
  const samples = ["手表录音界面怎么改？", "App Store 状态去哪查？", "品牌怎么命名的？"];

  let resultHtml = "";
  if (res) {
    const pack = res.pack || {};
    const sup = res.superseded_filtered_out || [];
    const rawHits = res.raw_search_hits || [];
    resultHtml = `
      <div class="list"><div class="list-pad">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:10px;">
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
            <strong>Agent 实际收到的 Context Pack</strong>
            <span class="chip mono">${res.latency_ms} ms</span>
            <span class="chip mono">${pack.approx_tokens}/${pack.max_tokens} tok</span>
            <span class="chip accent mono">Cache Prefix ${pct(pack.cacheable_prefix_ratio)}</span>
            <span class="chip">Profiles ${(pack.project_profiles || []).length}</span>
            ${sup.length ? `<span class="chip amber">已拦截过时决策 ${sup.length}</span>` : ""}
          </div>
          <div style="display:flex;gap:5px;flex-wrap:wrap;">
            <button class="pill sm outline" onclick="saveQueryRating('good')">命中准确</button>
            <button class="pill sm outline" onclick="saveQueryRating('missed_info')">漏了信息</button>
            <button class="pill sm outline" onclick="saveQueryRating('stale_leak')">混入过时</button>
            <button class="pill sm outline" onclick="saveQueryRating('noisy')">噪声偏多</button>
          </div>
        </div>
        <input id="qNote" type="text" style="width:100%;margin-bottom:10px;" placeholder="如需沉淀进个人回归测试集，可在此填写期望召回的关键事实后点击上方评分" />
        <pre class="code-out">${esc(pack.rendered_markdown || "")}</pre>
      </div></div>
      ${sup.length ? `<div class="list"><div class="list-pad"><div class="pane-h">已拦截的过时决策 (Superseded)</div>${sup.map(d => `<div class="exchange"><div class="turn"><span class="chip amber">${esc(d.status)}</span> <strong>${esc(d.topic)}</strong>: ${esc(d.statement)}</div></div>`).join("")}</div></div>` : ""}
      <div class="list"><div class="list-pad">
        <div class="pane-h">直接命中的 L1 Raw Matches (${rawHits.length})</div>
        ${rawHits.map(r => `<div class="exchange"><div class="turn cited"><div class="turn-meta">${esc(r.id)} · ${esc(r.source)} · ${esc(r.project || "unassigned")}</div><strong>${esc(r.title)}</strong> — ${esc(r.snippet)}</div></div>`).join("") || `<div class="empty" style="padding:14px;">无直接 Raw 命中</div>`}
      </div></div>
    `;
  }

  el.innerHTML = `
    <div class="lead"><span>输入任意自然语言问题，透视 <strong>HubStore</strong> 实时拼装给 Agent 的 Context Pack、Token 消耗与延迟。</span></div>
    <div class="list"><div class="list-pad">
      <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
        <input id="qInput" type="text" style="flex:1;min-width:260px;height:34px;" value="${esc(STATE.queryDraft)}" placeholder="输入自然语言测试问题…" onkeydown="if(event.key==='Enter') runDebugQuery()" oninput="STATE.queryDraft=this.value" />
        <select id="qProject" class="pill-sel" style="height:34px;">
          <option value="">全部项目</option>
          ${projs.map(p => `<option value="${esc(p.project)}" ${p.project === STATE.project ? "selected" : ""}>${esc(p.project)} (${p.event_count || 0})</option>`).join("")}
        </select>
        <button class="pill primary" style="height:34px;padding:0 14px;" onclick="runDebugQuery()">运行检索</button>
      </div>
      <div class="pill-row">
        ${samples.map(s => `<button class="pill sm" data-action="run-sample-query" data-query="${esc(s)}">${esc(s)}</button>`).join("")}
      </div>
    </div></div>
    ${resultHtml}
  `;
}

async function runDebugQuery() {
  const input = document.getElementById("qInput");
  const query = (input ? input.value : STATE.queryDraft).trim();
  if (!query) return;
  STATE.queryDraft = query;
  const project = document.getElementById("qProject")?.value || null;
  const res = await fetch("/api/debug/query", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({ query, project, max_tokens: 2500, limit: 10 }),
  }).then(r => r.json());
  STATE.lastQuery = res;
  renderQuery();
}

async function saveQueryRating(rating) {
  if (!STATE.lastQuery) return;
  const pack = STATE.lastQuery.pack || {};
  const note = document.getElementById("qNote")?.value || "";
  await fetch("/api/debug/query-feedback", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({
      query: STATE.lastQuery.query,
      project: STATE.lastQuery.project,
      rating,
      expected_note: note,
      returned_decision_ids: (pack.active_decisions || []).map(x => x.id),
      returned_memory_ids: (pack.memories || []).map(x => x.id),
      returned_raw_ids: (pack.raw_evidence || []).map(x => x.id),
      latency_ms: STATE.lastQuery.latency_ms,
      approx_tokens: pack.approx_tokens,
    }),
  });
  await reloadAll(false);
  showToast("已保存到 eval/human_queries.jsonl");
}

// ==================== View 6: Benchmarks ====================
function fmtDeltaChip(label, diff, invertGood) {
  if (diff == null || Math.abs(diff) < 0.0005) return `<span class="chip mono">${esc(label)} ±0</span>`;
  const good = invertGood ? diff < 0 : diff > 0;
  const sign = diff > 0 ? "+" : "";
  const val = label.includes("ms") ? `${sign}${diff.toFixed(1)}ms` : `${sign}${(diff * 100).toFixed(1)}%`;
  return `<span class="chip mono ${good ? "ok" : "bad"}">${esc(label)} ${val}</span>`;
}

async function runFrozenRegression(btn) {
  if (btn) { btn.disabled = true; btn.textContent = "运行中…"; }
  try {
    const res = await fetch("/api/debug/benchmarks/run-frozen", { method: "POST" }).then(r => r.json());
    STATE.benchmarks = STATE.benchmarks || {};
    STATE.benchmarks.frozen = res.report;
    STATE.benchmarks.frozenDiff = res.diff;
    renderBenchmarks();
    showToast(`RawMemory-Bench v1.0 完成 · ${res.report.passed_cases}/${res.report.total_cases} (${pct(res.report.overall_pass_rate)})`);
  } catch (e) {
    showToast("运行失败: " + e);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "运行固定回归"; }
  }
}

async function runPersonalRegression(btn) {
  if (btn) { btn.disabled = true; btn.textContent = "运行中…"; }
  try {
    const res = await fetch("/api/debug/benchmarks/run-personal", { method: "POST" }).then(r => r.json());
    if (res.error) { showToast(res.error); return; }
    STATE.benchmarks = STATE.benchmarks || {};
    STATE.benchmarks.personal = { ...(STATE.benchmarks.personal || {}), configured: true, latest: res.report, diff: res.diff };
    renderBenchmarks();
    showToast(`Personal Golden Set 完成 · ${res.report.passed_cases}/${res.report.total_cases} (${pct(res.report.overall_pass_rate)})`);
  } catch (e) {
    showToast("运行失败: " + e);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "运行本机私密回归"; }
  }
}

function renderBenchmarks() {
  const el = document.getElementById("tab-benchmarks");
  const bm = STATE.benchmarks || {};
  const frozen = bm.frozen || null;
  const frozenDiff = bm.frozenDiff || null;
  const personal = bm.personal || {};
  const pLatest = personal.latest || null;
  const reports = bm.reports || [];

  // ---- Tier 1: Frozen RawMemory-Bench v1.0 ----
  let frozenHtml = "";
  if (frozen) {
    const pillarRows = (frozen.by_pillar || []).map(p =>
      `<tr>
        <td><code>${esc(p.pillar)}</code></td>
        <td class="mono">${p.passed}/${p.total}</td>
        <td><span class="chip ${p.pass_rate >= 0.999 ? "ok" : "bad"} mono">${pct(p.pass_rate)}</span></td>
      </tr>`
    ).join("");
    const diffChips = frozenDiff && frozenDiff.has_baseline
      ? `<div class="pill-row">${Object.entries(frozenDiff.deltas || {}).map(([k, v]) => fmtDeltaChip(k, v, k.includes("stale") || k.includes("latency"))).join("")}</div>`
      : "";
    frozenHtml = `
      <div class="stat-strip">
        <div class="stat-cell">
          <div class="stat-num">${pct(frozen.overall_pass_rate)}</div>
          <div class="stat-lbl">RawMemory-Bench v1</div>
          <div class="stat-sub">${frozen.passed_cases}/${frozen.total_cases} cases · ${frozen.integrity_verified ? "SHA-256 LOCKED" : "MODIFIED"}</div>
        </div>
        <div class="stat-cell">
          <div class="stat-num">${frozen.cross_project_bleed_count} / ${frozen.privacy_leak_count}</div>
          <div class="stat-lbl">Bleed / Privacy Leaks</div>
          <div class="stat-sub">Stale ${pct(frozen.stale_leakage_rate)} · Poison Block ${pct(frozen.poisoning_block_rate)}</div>
        </div>
        <div class="stat-cell">
          <div class="stat-num">${pct(frozen.avg_cacheable_prefix_ratio)}</div>
          <div class="stat-lbl">Prompt Cache Prefix</div>
          <div class="stat-sub">TTL Pass ${pct(frozen.ttl_expiry_pass_rate)} · ${Math.round(frozen.avg_tokens || 0)} tok</div>
        </div>
        <div class="stat-cell">
          <div class="stat-num">${Number(frozen.p50_latency_ms || 0).toFixed(1)} ms</div>
          <div class="stat-lbl">p50 Latency</div>
          <div class="stat-sub">p95 ${Number(frozen.p95_latency_ms || 0).toFixed(1)} ms</div>
        </div>
      </div>
      <div class="list">
        <div class="list-pad">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
            <div style="display:flex;align-items:center;gap:7px;flex-wrap:wrap;">
              <strong style="font-size:13.5px;">Tier 1 · RawMemory-Bench v${esc(frozen.suite_version || "1.0.0")} (固定回归集)</strong>
              <span class="chip ${frozen.integrity_verified ? "ok" : "bad"} mono">SHA256:${esc((frozen.suite_sha256 || "").slice(0, 10))}</span>
              <span class="chip mono">${esc(frozen.engine_label || "")}</span>
            </div>
            <button class="pill primary sm" onclick="runFrozenRegression(this)">运行固定回归</button>
          </div>
          ${diffChips}
        </div>
        <table class="clean">
          <thead><tr><th>能力维度 (9 Pillars)</th><th>通过数</th><th>通过率</th></tr></thead>
          <tbody>${pillarRows}</tbody>
        </table>
      </div>
    `;
  } else {
    frozenHtml = `
      <div class="list"><div class="list-pad" style="display:flex;align-items:center;justify-content:space-between;gap:12px;">
        <div><strong>Tier 1 · RawMemory-Bench v1.0 (32 项固定回归)</strong><div style="font-size:12px;color:var(--muted);margin-top:2px;">覆盖跨项目隔离、防投毒、级联删除、TTL 过期、隐私边界与 Prompt Cache 前缀稳定性。</div></div>
        <button class="pill primary sm" onclick="runFrozenRegression(this)">运行固定回归</button>
      </div></div>
    `;
  }

  // ---- Tier 2: Private Local Personal Golden Set ----
  let personalHtml = "";
  if (pLatest) {
    const catRows = Object.entries(pLatest.by_category || {}).map(([cat, m]) =>
      `<tr><td><code>${esc(cat)}</code></td><td class="mono">${m.passed}/${m.total}</td><td><span class="chip ${m.pass_rate >= 0.999 ? "ok" : "amber"} mono">${pct(m.pass_rate)}</span></td></tr>`
    ).join("");
    const failCases = (pLatest.cases || []).filter(c => !c.passed).slice(0, 6).map(c =>
      `<div class="turn"><span class="chip bad">${esc(c.case_id)}</span> ${esc(c.query)} · 缺: ${esc((c.missing_all||[]).concat(c.missing_any||[]).join(",") || "-")} · 禁: ${esc((c.forbidden_hits||[]).join(",") || "-")}</div>`
    ).join("");
    personalHtml = `
      <div class="list">
        <div class="list-pad">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
            <div style="display:flex;align-items:center;gap:7px;flex-wrap:wrap;">
              <strong style="font-size:13.5px;">Tier 2 · Personal Golden Set (本机私密回归集 · 不进 Git)</strong>
              <span class="chip ${pLatest.overall_pass_rate >= 0.95 ? "ok" : "amber"} mono">${pLatest.passed_cases}/${pLatest.total_cases} (${pct(pLatest.overall_pass_rate)})</span>
              <span class="chip ${pLatest.pii_leak_count === 0 ? "ok" : "bad"} mono">PII 泄露 ${pLatest.pii_leak_count}</span>
              <span class="chip mono">p50 ${Number(pLatest.p50_latency_ms || 0).toFixed(1)} ms · ${Math.round(pLatest.avg_tokens || 0)} tok</span>
            </div>
            <button class="pill outline sm" onclick="runPersonalRegression(this)">运行本机私密回归</button>
          </div>
          ${failCases ? `<div class="exchange" style="margin-top:10px;">${failCases}</div>` : ""}
        </div>
        <table class="clean">
          <thead><tr><th>个人记忆维度</th><th>通过数</th><th>通过率</th></tr></thead>
          <tbody>${catRows}</tbody>
        </table>
      </div>
    `;
  } else if (personal.configured) {
    personalHtml = `
      <div class="list"><div class="list-pad" style="display:flex;align-items:center;justify-content:space-between;gap:12px;">
        <div><strong>Tier 2 · Personal Golden Set (本机私密回归集)</strong><div style="font-size:12px;color:var(--muted);margin-top:2px;">已配置于 <code>${esc(personal.bench_path || "")}</code>，点击右侧按钮针对真实本机记忆库跑一遍只读回归。</div></div>
        <button class="pill outline sm" onclick="runPersonalRegression(this)">运行本机私密回归</button>
      </div></div>
    `;
  }

  // ---- Tier 3: Public Academic & Reflexive Meta Benchmarks ----
  const cards = reports.map(r => {
    // Shape A: Reflexive Meta Benchmark (`baselines` array)
    if (Array.isArray(r.baselines)) {
      const rows = r.baselines.map(b =>
        `<tr>
          <td><span class="chip ${b.baseline === "curated_pack" ? "ok" : ""}">${esc(b.baseline)}</span></td>
          <td class="mono">${pct(b.overall_fact_recall)}</td>
          <td class="mono">${pct(b.current_truth_accuracy)}</td>
          <td class="mono">${pct(b.stale_leakage_rate)}</td>
          <td class="mono">${Math.round(b.avg_tokens || 0)} tok</td>
          <td class="mono">${Number(b.p50_latency_ms || 0).toFixed(2)} ms</td>
        </tr>`
      ).join("");
      return `<div class="list">
        <div class="list-pad">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
            <div style="display:flex;align-items:center;gap:7px;">
              <strong style="font-size:13.5px;">Reflexive Meta Benchmark</strong>
              <span class="chip mono">${esc(r.dataset_name || "reflexive")}</span>
            </div>
            <span class="chip mono">${r.total_cases || 0} cases · v${esc(r.dataset_version || "1.0")}</span>
          </div>
        </div>
        <table class="clean">
          <thead><tr><th>Baseline</th><th>Fact Recall</th><th>Truth Accuracy</th><th>Stale Leakage</th><th>Avg Tokens</th><th>p50 Latency</th></tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>`;
    }
    // Shape B: Baseline Summary (`suites` dict)
    if (r.suites && !r.overall) {
      const rows = Object.entries(r.suites).map(([name, m]) =>
        `<tr>
          <td><code>${esc(name)}</code></td>
          <td>${m.scored_questions || "-"}</td>
          <td>${Object.entries(m).filter(([k]) => !["scored_questions","abstention_questions","latency_p50_ms"].includes(k)).map(([k,v]) => `<span class="chip mono">${esc(k)} ${pct(v)}</span>`).join(" ")}</td>
          <td class="mono">${m.latency_p50_ms != null ? m.latency_p50_ms + " ms" : "-"}</td>
        </tr>`
      ).join("");
      return `<div class="list">
        <div class="list-pad">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
            <div style="display:flex;align-items:center;gap:7px;">
              <strong style="font-size:13.5px;">Historical Baseline</strong>
              <span class="chip mono">${esc(r.engine_label || r._filename)}</span>
            </div>
            <span class="chip amber">历史对照基线</span>
          </div>
          ${r.description ? `<div style="font-size:12px;color:var(--muted);margin-top:6px;">${esc(r.description)}</div>` : ""}
        </div>
        <table class="clean">
          <thead><tr><th>Suite</th><th>Scored Qs</th><th>Metrics</th><th>p50</th></tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>`;
    }
    // Shape C: Standard LoCoMo / LongMemEval / ConvoMem Report
    const o = r.overall || {};
    const metrics = Object.entries(o).map(([k, v]) => `<span class="chip ok mono">${esc(k)} ${pct(v)}</span>`).join("");
    const failures = (r.sample_failures || []).slice(0, 6).map(f =>
      `<tr><td><span class="chip">${esc(f.category)}</span></td><td>${esc(f.question)}</td><td>${esc(f.expected_answer)}</td><td><code>${esc((f.gold_ids||[]).join(","))}</code></td><td><code>${esc((f.retrieved_top_ids||[]).slice(0,3).join(",") || "∅")}</code></td></tr>`
    ).join("");
    return `<div class="list">
      <div class="list-pad">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
          <div style="display:flex;align-items:center;gap:7px;flex-wrap:wrap;">
            <strong style="font-size:13.5px;">${esc(r.suite || r._filename)}</strong>
            ${r.mode ? `<span class="chip accent">${esc(r.mode)}</span>` : ""}
            <span class="chip mono">${esc(r.engine_label || "")}</span>
          </div>
          <span class="chip mono">N=${r.scored_questions ?? "-"}/${r.total_questions ?? "-"} · p50 ${r.latency_p50_ms ?? "-"}ms</span>
        </div>
        <div class="pill-row">${metrics}</div>
      </div>
      ${failures ? `<table class="clean"><thead><tr><th>类别</th><th>问题</th><th>标准答案</th><th>Gold</th><th>Top-3 命中</th></tr></thead><tbody>${failures}</tbody></table>` : ""}
    </div>`;
  }).join("");

  el.innerHTML = `
    <div class="lead"><span>三层固定基准体系：<strong>Tier 1 RawMemory-Bench v1.0</strong>（SHA-256 锁定）· <strong>Tier 2 Personal Golden Set</strong>（本机私密）· <strong>Tier 3 公开学术基准</strong>（LoCoMo / LongMemEval / ConvoMem）。</span></div>
    ${frozenHtml}
    ${personalHtml}
    <div class="sec-head"><span class="sec-title">Tier 3 · Public Academic & Reflexive Meta Benchmarks</span></div>
    ${cards || `<div class="list"><div class="empty">暂无已保存的公开 Benchmark 结果。</div></div>`}
  `;
}

applyTheme();
restoreRouteFromHash();
reloadAll(false);
