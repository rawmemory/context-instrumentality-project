// ==================== First-Run 2-Step Quick Start Card ====================
const QUICKSTART_DISMISS_KEY = "rawmemory_quickstart_dismissed_v1";
const QUICKSTART_SAMPLE_PROMPT = "请帮我记住：以后回复尽量简洁直接，优先使用我当前项目已有的技术栈。";

function isQuickStartDismissed() {
  try {
    return localStorage.getItem(QUICKSTART_DISMISS_KEY) === "1";
  } catch (_) {
    return false;
  }
}

function dismissQuickStart() {
  try {
    localStorage.setItem(QUICKSTART_DISMISS_KEY, "1");
  } catch (_) {}
  STATE.quickStartJustConnected = false;
  renderToday();
}

async function quickStartInstallAgent(clientId, name) {
  if (STATE.quickStartBusyId) return;
  STATE.quickStartBusyId = clientId;
  renderToday();
  try {
    await installAgentClient(clientId, name);
    STATE.quickStartJustConnected = true;
  } finally {
    STATE.quickStartBusyId = null;
    renderToday();
  }
}

async function copyQuickStartPrompt() {
  try {
    await navigator.clipboard.writeText(QUICKSTART_SAMPLE_PROMPT);
    showToast("已复制测试句 · 直接粘贴到你的 AI 对话里试试看");
  } catch (_) {
    showToast("请手动选中下方测试句复制");
  }
}

function _isQuickStartVisible() {
  if (isQuickStartDismissed()) return false;
  const ag = STATE.agents;
  const connectPaused = Boolean(
    (ag && ag.paused)
    || (typeof CONNECT_HUB_STATE !== "undefined" && CONNECT_HUB_STATE && CONNECT_HUB_STATE.overview && CONNECT_HUB_STATE.overview.local && CONNECT_HUB_STATE.overview.local.paused)
    || (STATE.connectOverview && STATE.connectOverview.local && STATE.connectOverview.local.paused)
  );
  if (connectPaused) return false;
  const connectedCount = (ag && ag.connected_count) || 0;
  const justConnected = Boolean(STATE.quickStartJustConnected && connectedCount > 0);
  if (!ag || (connectedCount > 0 && !justConnected)) return false;
  return true;
}

function renderQuickStartCard() {
  if (!_isQuickStartVisible()) return "";
  const ag = STATE.agents;
  const connectedCount = (ag && ag.connected_count) || 0;

  const allClients = (ag && Array.isArray(ag.clients)) ? ag.clients : [];
  const installedClients = allClients.filter(c => c.installed || c.connected);
  const displayClients = (installedClients.length ? installedClients : allClients.slice(0, 4)).slice(0, 6);
  const hs = (STATE.agentsTest && STATE.agentsTest.handshake) || null;

  const clientsHtml = !ag
    ? `<div style="font-size:12px;color:var(--muted);">正在扫描本机已安装的 AI 客户端…</div>`
    : (displayClients.length
      ? `<div class="qs-clients">
          ${displayClients.map(c => {
            const busy = STATE.quickStartBusyId === c.id;
            const metaText = c.connected
              ? "已接入 · 重启客户端即可使用"
              : (c.installed ? "本机已检测到" : "支持一键写入配置");
            const actionBtn = c.connected
              ? `<span class="chip ok">✓ 已接入</span>`
              : `<button type="button" class="md-btn md-btn--tonal md-btn--compact" ${busy ? "disabled" : ""} data-tl-action="qs-install" data-client-id="${esc(c.id)}" data-client-name="${esc(c.name)}">${busy ? "接入中…" : "一键接入"}</button>`;
            return `
              <div class="qs-client-row ${c.connected ? "connected" : ""}">
                <div>
                  <div class="qs-client-name">${esc(c.name || c.id)}</div>
                  <div class="qs-client-meta">${metaText}</div>
                </div>
                ${actionBtn}
              </div>
            `;
          }).join("")}
        </div>`
      : `<div style="font-size:12px;color:var(--muted);">未自动扫描到常用客户端，可点击下方查看通用 MCP JSON 配置。</div>`);

  const handshakeBanner = hs
    ? `<div class="mem-fb-note ${hs.ok ? "ok" : "bad"}" style="margin-top:0;">
         <strong>${hs.ok ? "✓ MCP 握手通过" : "✕ MCP 握手异常"}</strong>
         ${hs.ok
           ? `<span>· ${fmtNum(hs.tool_count || 0)} 个工具就绪 · ${hs.latency_ms} ms</span>`
           : `<span>· ${esc(hs.error || "")}</span> <button type="button" class="md-btn md-btn--outlined md-btn--compact" style="margin-left:auto;" data-tl-action="qs-report">一键上报</button>`}
       </div>`
    : "";

  const promptBoxHtml = connectedCount > 0
    ? `<div class="qs-prompt-box">
         <span><strong>试试看：</strong>在刚接入的 AI 里发送「<code>${esc(QUICKSTART_SAMPLE_PROMPT)}</code>」</span>
         <div style="display:flex;gap:6px;flex-wrap:wrap;">
           <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-tl-action="qs-copy-prompt">复制测试句</button>
           <button type="button" class="md-btn md-btn--tonal md-btn--compact" ${STATE.agentsTesting ? "disabled" : ""} data-tl-action="qs-test-handshake">${STATE.agentsTesting ? "测试中…" : "⚡ 测试握手"}</button>
         </div>
       </div>`
    : "";

  return `
    <section class="qs-card ${connectedCount > 0 ? "qs-done" : ""}" id="quickStartCard">
      <div class="qs-head">
        <div>
          <div class="qs-eyebrow">
            <span class="dot ok"></span>
            <span>本地引擎运行中 · 所有数据仅保存在你的电脑</span>
          </div>
          <div class="qs-title">${connectedCount > 0 ? "🎉 已连上你的 AI！现在已经可以开始用了" : "欢迎使用 Raw Memory · 只需要做 1 步即可生效"}</div>
          <div class="qs-sub">${connectedCount > 0
            ? "之后正常和 AI 对话即可自动调用本地记忆；下面的扩展数据源都是选配，随时按需开启。"
            : "你已经安装成功了，不需要配置复杂参数。点一下你常用的 AI 客户端完成「一键接入」，其余扩展全部是可选的。"}</div>
        </div>
        <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-tl-action="qs-dismiss">${connectedCount > 0 ? "完成，进入工作台" : "稍后再说"}</button>
      </div>

      <div class="qs-step qs-step-primary">
        <div class="qs-step-head">
          <span class="qs-num ${connectedCount > 0 ? "ok" : ""}">${connectedCount > 0 ? "✓" : "1"}</span>
          <span class="qs-step-title">连上你常用的 AI 客户端</span>
          <span class="qs-badge-req">${connectedCount > 0 ? `已连 ${connectedCount} 个` : "唯一必做 · 10 秒"}</span>
          <button type="button" class="md-btn md-btn--text md-btn--compact" style="margin-left:auto;" data-tl-action="qs-open-agents">手动配置 / 查看详情 →</button>
        </div>
        ${clientsHtml}
        ${promptBoxHtml}
        ${handshakeBanner}
      </div>

      <div class="qs-step qs-step-opt">
        <div class="qs-step-head">
          <span class="qs-num muted">2</span>
          <span class="qs-step-title">按需开启更多本地上下文来源</span>
          <span class="qs-badge-opt">全部选配 · 现在可跳过</span>
        </div>
        <div class="qs-opt-grid">
          <button type="button" class="qs-opt-item" data-tl-action="qs-open-channel" data-channel="browser">
            <div>
              <div class="qs-opt-title">浏览器阅读插件</div>
              <div class="qs-opt-desc">自动沉淀读过的网页重点</div>
            </div>
            <span style="color:var(--muted);font-size:12px;">→</span>
          </button>
          <button type="button" class="qs-opt-item" data-tl-action="qs-open-channel" data-channel="clipboard">
            <div>
              <div class="qs-opt-title">剪贴板伴侣 (⌘⇧C)</div>
              <div class="qs-opt-desc">Clip for Agent 本地归档</div>
            </div>
            <span style="color:var(--muted);font-size:12px;">→</span>
          </button>
          <button type="button" class="qs-opt-item" data-tl-action="qs-open-market">
            <div>
              <div class="qs-opt-title">连接器市场</div>
              <div class="qs-opt-desc">笔记 / 日历 / 代码 / 社区连接器</div>
            </div>
            <span style="color:var(--muted);font-size:12px;">→</span>
          </button>
        </div>
      </div>
    </section>
  `;
}

// ==================== Main Feed Periodic Memory Diff Card (Opt-out · REC-117) ====================
const FEED_DIFF_STATE = {
  loaded: false,
  loading: false,
  batches: [],
  acknowledgedThroughMs: 0,
  acknowledgedIds: [],
  unreadCount: 0,
  hasReviewMeta: false,
  expandedEvidence: {},
  editingNote: {},
  collapsedBatches: {},
  busyIds: {},
};

async function loadFeedMemoryDiffs(force) {
  if (FEED_DIFF_STATE.loading) return;
  if (FEED_DIFF_STATE.loaded && !force) return;
  FEED_DIFF_STATE.loading = true;
  try {
    const res = await fetch("/api/v1/feed/memory-diffs?limit_batches=5&include_reverted=false");
    if (!res.ok) return;
    const data = await res.json();
    FEED_DIFF_STATE.batches = Array.isArray(data.batches) ? data.batches : [];
    FEED_DIFF_STATE.acknowledgedThroughMs = Number(data.acknowledged_through_ms || 0);
    FEED_DIFF_STATE.acknowledgedIds = Array.isArray(data.acknowledged_ids) ? data.acknowledged_ids.map(String) : [];
    FEED_DIFF_STATE.hasReviewMeta = (
      typeof data.unread_count === "number"
      || typeof data.acknowledged_through_ms === "number"
      || Array.isArray(data.acknowledged_ids)
    );
    FEED_DIFF_STATE.unreadCount = typeof data.unread_count === "number" ? Number(data.unread_count) : -1;
    FEED_DIFF_STATE.loaded = true;
    renderFeedDiffSlot();
  } catch (_) {
    // Non-blocking: main feed stays usable even if periodic diff list is unavailable.
  } finally {
    FEED_DIFF_STATE.loading = false;
  }
}

async function submitFeedDiffAnnotation(diffId) {
  if (!diffId || FEED_DIFF_STATE.busyIds[diffId]) return;
  const domKey = safeDomId(diffId);
  const input = document.getElementById("fd_note_" + domKey);
  const note = input ? input.value.trim() : "";
  if (!note) {
    showToast("请输入一句自然语言批注");
    return;
  }
  FEED_DIFF_STATE.busyIds[diffId] = "annotate";
  renderFeedDiffSlot();
  try {
    const res = await fetch(`/api/v1/feed/memory-diffs/${encodeURIComponent(diffId)}/annotate`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ annotation: note }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "批注保存失败");
    FEED_DIFF_STATE.editingNote[diffId] = false;
    showToast("已保存批注");
    await loadFeedMemoryDiffs(true);
  } catch (err) {
    showToast("批注失败：" + String(err.message || err));
  } finally {
    delete FEED_DIFF_STATE.busyIds[diffId];
    renderFeedDiffSlot();
  }
}

async function revertFeedDiff(diffId) {
  if (!diffId || FEED_DIFF_STATE.busyIds[diffId]) return;
  FEED_DIFF_STATE.busyIds[diffId] = "revert";
  renderFeedDiffSlot();
  try {
    const res = await fetch(`/api/v1/feed/memory-diffs/${encodeURIComponent(diffId)}/revert`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "撤销失败");
    const toastMap = {
      restored_decayed_memory: "已恢复该记忆",
      restored_expired_memory: "已恢复该到期记忆",
      demoted_procedural_memory: "已取消常驻，恢复为普通记忆",
    };
    showToast(toastMap[data.action_taken] || "已撤销该变更");
    await Promise.all([
      loadFeedMemoryDiffs(true),
      typeof loadTodayPulse === "function" ? loadTodayPulse(true) : Promise.resolve(),
      refreshTimelineAndOverview(),
    ]);
  } catch (err) {
    showToast("撤销失败：" + String(err.message || err));
  } finally {
    delete FEED_DIFF_STATE.busyIds[diffId];
    renderFeedDiffSlot();
  }
}

function renderFeedMemoryDiffsHtml() {
  const batches = FEED_DIFF_STATE.batches || [];
  if (!batches.length) return "";

  const typeMeta = {
    added: { label: "新增", cls: "fd-tag-add" },
    updated: { label: "更新", cls: "fd-tag-upd" },
    decayed: { label: "久未用已收纳", cls: "fd-tag-dec" },
    expired: { label: "到期已归档", cls: "fd-tag-dec" },
    procedural_promoted: { label: "设为常驻", cls: "fd-tag-add" },
    retracted: { label: "已撤回", cls: "fd-tag-ret" },
  };

  return batches.slice(0, 3).map((batch) => {
    const rk = String(batch.dream_run_key || "");
    const collapsed = !!FEED_DIFF_STATE.collapsedBatches[rk];
    const tsLabel = batch.created_at ? new Date(batch.created_at).toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" }) : "";
    const rowsHtml = (batch.items || []).map((it) => {
      const domKey = safeDomId(it.id);
      const tm = typeMeta[it.change_type] || { label: it.change_type || "变更", cls: "fd-tag-upd" };
      const showEv = !!FEED_DIFF_STATE.expandedEvidence[it.id];
      const isEditing = !!FEED_DIFF_STATE.editingNote[it.id];
      const previews = Array.isArray(it.evidence_previews) ? it.evidence_previews : [];
      const revertLabel =
        it.change_type === "decayed" || it.change_type === "expired"
          ? "恢复"
          : (it.change_type === "procedural_promoted" ? "取消常驻" : "撤销");
      const busyMode = FEED_DIFF_STATE.busyIds[it.id] || "";
      const annotatedBanner = it.user_annotation && !isEditing
        ? `<div class="fd-annotated">批注：${esc(it.user_annotation)}</div>`
        : "";
      const evHtml = showEv && previews.length
        ? `<div class="fd-ev-box">${previews.map((p) => `<div class="fd-ev-row"><span class="fd-ev-src">${esc(p.source || "")}</span><span>${esc(p.snippet || "")}</span></div>`).join("")}</div>`
        : "";
      const noteRowHtml = isEditing
        ? `<div class="fd-act-row">
            <input id="fd_note_${domKey}" class="fd-note-input" type="text" data-fd-input="${esc(it.id)}" value="${esc(it.user_annotation || "")}" ${busyMode ? "disabled" : ""} placeholder="输入批注（如：仅限某个项目 / 改一下口径…）" />
            <button type="button" class="md-btn md-btn--tonal md-btn--compact" data-fd-action="annotate" data-diff-id="${esc(it.id)}" ${busyMode ? "disabled" : ""}>${busyMode === "annotate" ? "保存中…" : "保存"}</button>
            <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-fd-action="toggle-note" data-diff-id="${esc(it.id)}" ${busyMode ? "disabled" : ""}>取消</button>
          </div>`
        : "";
      const isRestore = revertLabel === "恢复";
      const revertBtnCls = isRestore
        ? "md-btn md-btn--tonal md-btn--compact fd-act-sep"
        : "md-btn md-btn--danger md-btn--compact fd-act-danger";
      return `
        <div class="fd-item" data-diff-id="${esc(it.id)}">
          <div class="fd-item-top">
            <span class="fd-tag ${tm.cls}">${tm.label}</span>
            <strong class="fd-item-title">${esc(it.title || "")}</strong>
            <div class="fd-item-acts">
              ${previews.length ? `<button type="button" class="md-btn md-btn--outlined md-btn--compact" data-fd-action="toggle-ev" data-diff-id="${esc(it.id)}">${showEv ? "收起证据" : `证据 (${previews.length})`}</button>` : ""}
              <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-fd-action="toggle-note" data-diff-id="${esc(it.id)}" ${busyMode ? "disabled" : ""}>${isEditing ? "收起" : (it.user_annotation ? "改批注" : "批注")}</button>
              <button type="button" class="${revertBtnCls}" data-fd-action="revert" data-diff-id="${esc(it.id)}" ${busyMode ? "disabled" : ""}>${busyMode === "revert" ? "处理中…" : revertLabel}</button>
            </div>
          </div>
          ${it.summary ? `<div class="fd-item-sum">${esc(it.summary)}</div>` : ""}
          ${annotatedBanner}
          ${evHtml}
          ${noteRowHtml}
        </div>
      `;
    }).join("");

    return `
      <section class="feed-diff-card">
        <div class="fd-head">
          <div>
            <div class="fd-title">周期记忆更新 · ${(batch.items || []).length} 条变化${tsLabel ? ` <span class="fd-ts">${esc(tsLabel)}</span>` : ""}</div>
            <div class="fd-sub">已自动生效，有误可批注或撤销</div>
          </div>
          <button type="button" class="md-btn md-btn--text md-btn--compact" data-fd-action="toggle-batch" data-batch-key="${esc(rk)}">${collapsed ? "展开" : "收起"}</button>
        </div>
        ${collapsed ? "" : `<div class="fd-list">${rowsHtml}</div>`}
      </section>
    `;
  }).join("");
}

function bindFeedDiffEvents(host) {
  if (!host || host.dataset.fdBound === "1") return;
  host.dataset.fdBound = "1";
  host.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-fd-action]");
    if (!btn) return;
    const action = btn.getAttribute("data-fd-action");
    const diffId = btn.getAttribute("data-diff-id") || "";
    if (action === "annotate" && diffId) {
      submitFeedDiffAnnotation(diffId);
    } else if (action === "revert" && diffId) {
      revertFeedDiff(diffId);
    } else if (action === "toggle-ev" && diffId) {
      FEED_DIFF_STATE.expandedEvidence[diffId] = !FEED_DIFF_STATE.expandedEvidence[diffId];
      renderFeedDiffSlot();
    } else if (action === "toggle-note" && diffId) {
      FEED_DIFF_STATE.editingNote[diffId] = !FEED_DIFF_STATE.editingNote[diffId];
      renderFeedDiffSlot();
      if (FEED_DIFF_STATE.editingNote[diffId]) {
        const inp = document.getElementById("fd_note_" + safeDomId(diffId));
        if (inp) inp.focus();
      }
    } else if (action === "toggle-batch") {
      const rk = btn.getAttribute("data-batch-key") || "";
      FEED_DIFF_STATE.collapsedBatches[rk] = !FEED_DIFF_STATE.collapsedBatches[rk];
      renderFeedDiffSlot();
    }
  });
  host.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && e.target && e.target.hasAttribute("data-fd-input")) {
      e.preventDefault();
      submitFeedDiffAnnotation(e.target.getAttribute("data-fd-input") || "");
    } else if (e.key === "Escape" && e.target && e.target.hasAttribute("data-fd-input")) {
      e.preventDefault();
      const id = e.target.getAttribute("data-fd-input") || "";
      if (id) {
        FEED_DIFF_STATE.editingNote[id] = false;
        renderFeedDiffSlot();
      }
    }
  });
}

function renderFeedDiffSlot() {
  if (typeof renderHomeLearnedSlot === "function") {
    renderHomeLearnedSlot();
    return;
  }
  const host = document.getElementById("feed-diff-host");
  if (!host) return;
  host.innerHTML = renderFeedMemoryDiffsHtml();
  bindFeedDiffEvents(host);
}

// ==================== Scheduled Daily Consolidation Status Bar & Drawer (REC-122 / REC-123 / REC-179) ====================
const DREAM_CTRL_STATE = {
  loaded: false,
  loading: false,
  data: null,
  runs: [],
  showSettings: false,
  saving: false,
  triggering: false,
  pollTimer: null,
  lifecycle: null,
  lifecycleLoading: false,
  showLifecycle: false,
  lifecycleBusyId: "",
};

async function loadDreamLifecycle(force) {
  if (DREAM_CTRL_STATE.lifecycleLoading) return;
  if (DREAM_CTRL_STATE.lifecycle && !force) return;
  DREAM_CTRL_STATE.lifecycleLoading = true;
  try {
    const res = await fetch("/api/v1/dream/lifecycle");
    if (res.ok) {
      DREAM_CTRL_STATE.lifecycle = await res.json();
      renderDreamStatusSlot();
    }
  } catch (_) {
    // Non-blocking: lifecycle drawer degrades quietly if unavailable.
  } finally {
    DREAM_CTRL_STATE.lifecycleLoading = false;
  }
}

async function extendDreamLifecycleMemory(memoryId, opts) {
  if (!memoryId || DREAM_CTRL_STATE.lifecycleBusyId) return;
  DREAM_CTRL_STATE.lifecycleBusyId = memoryId;
  renderDreamStatusSlot();
  try {
    const res = await fetch("/api/v1/dream/lifecycle/extend", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        memory_id: memoryId,
        extend_days: opts.extend_days || null,
        clear_ttl: Boolean(opts.clear_ttl),
        restore: opts.restore !== false,
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "更新有效期失败");
    if (data.lifecycle) DREAM_CTRL_STATE.lifecycle = data.lifecycle;
    showToast(opts.clear_ttl ? "已转为长期记忆" : (opts.extend_days ? `已顺延 ${opts.extend_days} 天` : "已恢复该记忆"));
    await Promise.all([
      loadFeedMemoryDiffs(true),
      typeof loadTodayPulse === "function" ? loadTodayPulse(true) : Promise.resolve(),
      refreshTimelineAndOverview(),
    ]);
  } catch (err) {
    showToast("操作失败：" + String(err.message || err));
  } finally {
    DREAM_CTRL_STATE.lifecycleBusyId = "";
    renderDreamStatusSlot();
  }
}

async function promoteDreamLifecycleMemory(memoryId, promote) {
  if (!memoryId || DREAM_CTRL_STATE.lifecycleBusyId) return;
  DREAM_CTRL_STATE.lifecycleBusyId = memoryId;
  renderDreamStatusSlot();
  try {
    const res = await fetch("/api/v1/dream/lifecycle/promote", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ memory_id: memoryId, promote: Boolean(promote), dry_run: false }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "操作失败");
    if (data.lifecycle) DREAM_CTRL_STATE.lifecycle = data.lifecycle;
    showToast(promote ? "已设为常驻记忆，新对话将自动优先带给 AI" : "已取消常驻，保留为普通记忆按需检索");
    await Promise.all([
      loadFeedMemoryDiffs(true),
      typeof loadTodayPulse === "function" ? loadTodayPulse(true) : Promise.resolve(),
      refreshTimelineAndOverview(),
    ]);
  } catch (err) {
    showToast("操作失败：" + String(err.message || err));
  } finally {
    DREAM_CTRL_STATE.lifecycleBusyId = "";
    renderDreamStatusSlot();
  }
}

function _stopDreamPoll() {
  if (DREAM_CTRL_STATE.pollTimer) {
    clearInterval(DREAM_CTRL_STATE.pollTimer);
    DREAM_CTRL_STATE.pollTimer = null;
  }
}

function _startDreamPoll() {
  if (DREAM_CTRL_STATE.pollTimer) return;
  DREAM_CTRL_STATE.pollTimer = setInterval(async () => {
    try {
      const res = await fetch("/api/v1/dream/config");
      if (!res.ok) return;
      const d = await res.json();
      DREAM_CTRL_STATE.data = d;
      if (!d.running_now) {
        _stopDreamPoll();
        DREAM_CTRL_STATE.triggering = false;
        const last = d.last_manual_result || d.latest_run || {};
        if (last.status === "succeeded") {
          showToast("记忆整理完成，已同步最新变化");
        } else if (last.status === "skipped_empty") {
          showToast("本次无新增高信号待沉淀片段");
        } else if (last.message || last.error_message) {
          showToast("整理结束：" + String(last.message || last.error_message));
        }
        await Promise.all([
          loadDreamControlStatus(true),
          loadDreamLifecycle(true),
          loadFeedMemoryDiffs(true),
          typeof loadTodayPulse === "function" ? loadTodayPulse(true) : Promise.resolve(),
          refreshTimelineAndOverview(),
        ]);
      } else {
        renderDreamStatusSlot();
      }
    } catch (_) {}
  }, 3000);
}

async function loadDreamControlStatus(force) {
  if (force && typeof loadTodayPulse === "function") {
    loadTodayPulse(true);
  }
  if (force && typeof loadDreamLifecycle === "function") {
    loadDreamLifecycle(true);
  }
  if (DREAM_CTRL_STATE.loading) return;
  if (DREAM_CTRL_STATE.loaded && !force) return;
  DREAM_CTRL_STATE.loading = true;
  try {
    const [cfgRes, runsRes] = await Promise.all([
      fetch("/api/v1/dream/config"),
      fetch("/api/v1/dream/runs?limit=6"),
    ]);
    if (cfgRes.ok) {
      DREAM_CTRL_STATE.data = await cfgRes.json();
      DREAM_CTRL_STATE.loaded = true;
      if (DREAM_CTRL_STATE.data && DREAM_CTRL_STATE.data.running_now) {
        _startDreamPoll();
      }
    }
    if (runsRes.ok) {
      const rj = await runsRes.json();
      DREAM_CTRL_STATE.runs = Array.isArray(rj.runs) ? rj.runs : [];
    }
    renderDreamStatusSlot();
  } catch (_) {
    // Non-blocking: feed stays responsive even if dream control endpoint is unavailable.
  } finally {
    DREAM_CTRL_STATE.loading = false;
  }
}

async function triggerDreamRunNow() {
  if (DREAM_CTRL_STATE.triggering) return;
  DREAM_CTRL_STATE.triggering = true;
  renderDreamStatusSlot();
  try {
    const res = await fetch("/api/v1/dream/run-now", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ force: true, dry_run: false }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "启动整理失败");
    showToast(data.message || "已启动后台记忆整理…");
    if (DREAM_CTRL_STATE.data) DREAM_CTRL_STATE.data.running_now = true;
    _startDreamPoll();
    renderDreamStatusSlot();
  } catch (err) {
    DREAM_CTRL_STATE.triggering = false;
    showToast("触发失败：" + String(err.message || err));
    renderDreamStatusSlot();
  }
}

async function saveDreamSettingsForm() {
  if (DREAM_CTRL_STATE.saving) return;
  const enabledEl = document.getElementById("dc_enabled");
  const modeEl = document.getElementById("dc_runner_mode");
  const timeEl = document.getElementById("dc_time");
  const triageEl = document.getElementById("dc_auto_triage");
  const baseUrlEl = document.getElementById("dc_oai_url");
  const modelEl = document.getElementById("dc_oai_model");
  const keyEnvEl = document.getElementById("dc_oai_env");

  const timeVal = (timeEl && timeEl.value ? timeEl.value : "23:30").split(":");
  const hour = Math.max(0, Math.min(23, Number(timeVal[0] || 23)));
  const minute = Math.max(0, Math.min(59, Number(timeVal[1] || 30)));
  const payload = {
    enabled: enabledEl ? Boolean(enabledEl.checked) : true,
    runner_mode: modeEl ? modeEl.value : "auto",
    schedule_hour: hour,
    schedule_minute: minute,
    auto_triage_noise: triageEl ? Boolean(triageEl.checked) : true,
  };
  if (baseUrlEl || modelEl || keyEnvEl) {
    payload.openai_compat = {
      base_url: baseUrlEl ? baseUrlEl.value.trim() : "",
      model: modelEl ? modelEl.value.trim() : "",
      api_key_env: keyEnvEl ? keyEnvEl.value.trim() : "",
    };
  }

  DREAM_CTRL_STATE.saving = true;
  renderDreamStatusSlot();
  try {
    const res = await fetch("/api/v1/dream/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "保存失败");
    DREAM_CTRL_STATE.data = { ...(DREAM_CTRL_STATE.data || {}), ...data };
    showToast("已保存每日自动整理设置");
    await loadDreamControlStatus(true);
  } catch (err) {
    showToast("保存失败：" + String(err.message || err));
  } finally {
    DREAM_CTRL_STATE.saving = false;
    renderDreamStatusSlot();
  }
}

function _fmtDreamTs(ms) {
  if (!ms) return "";
  try {
    return new Date(ms).toLocaleString("zh-CN", {
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
    });
  } catch (_) {
    return "";
  }
}

function renderDreamLifecycleSectionHtml() {
  const lc = DREAM_CTRL_STATE.lifecycle;
  const counts = (lc && lc.counts) || {};
  const expSoon = (lc && lc.expiring_soon) || [];
  const expRecent = (lc && lc.expired_recent) || [];
  const conflicts = (lc && lc.conflict_candidates) || [];
  const procCands = (lc && lc.procedural_candidates) || [];
  const procActive = (lc && lc.procedural_active) || [];

  const summaryParts = [];
  if (counts.expiring_soon) summaryParts.push(`即将到期 ${counts.expiring_soon}`);
  if (counts.expired_recent) summaryParts.push(`已归档 ${counts.expired_recent}`);
  if (counts.conflict_candidates) summaryParts.push(`冲突 ${counts.conflict_candidates}`);
  if (counts.procedural_candidates) summaryParts.push(`建议常驻 ${counts.procedural_candidates}`);
  if (counts.procedural_active) summaryParts.push(`常驻记忆 ${counts.procedural_active}`);
  const summaryTxt = DREAM_CTRL_STATE.lifecycleLoading && !lc
    ? "加载中…"
    : (summaryParts.length ? summaryParts.join(" · ") : "状态良好");

  let bodyHtml = "";
  if (DREAM_CTRL_STATE.showLifecycle) {
    const sections = [];
    const busyId = DREAM_CTRL_STATE.lifecycleBusyId;

    if (expSoon.length) {
      sections.push(`
        <div class="dc-lc-group">
          <div class="dc-lc-group-title">即将到期（7 天内）</div>
          ${expSoon.slice(0, 6).map((m) => `
            <div class="dc-lc-row">
              <div class="dc-lc-main">
                <span class="dc-lc-name">${esc(m.title || "")}</span>
                <span class="dc-lc-meta">剩余 ${Number(m.days_remaining || 0)} 天${m.project ? ` · ${esc(m.project)}` : ""}</span>
              </div>
              <div class="dc-lc-acts">
                <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-dc-action="lc-extend" data-mem-id="${esc(m.id)}" ${busyId === m.id ? "disabled" : ""}>延 7 天</button>
                <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-dc-action="lc-clear-ttl" data-mem-id="${esc(m.id)}" ${busyId === m.id ? "disabled" : ""}>转长期</button>
              </div>
            </div>`).join("")}
        </div>`);
    }

    if (expRecent.length) {
      sections.push(`
        <div class="dc-lc-group">
          <div class="dc-lc-group-title">已过期 / 久未用到</div>
          ${expRecent.slice(0, 6).map((m) => `
            <div class="dc-lc-row">
              <div class="dc-lc-main">
                <span class="dc-lc-name">${esc(m.title || "")}</span>
                <span class="dc-lc-meta">${m.decay_reason === "ttl_expired" ? "已到期" : "久未用"}${m.project ? ` · ${esc(m.project)}` : ""}</span>
              </div>
              <div class="dc-lc-acts">
                <button type="button" class="md-btn md-btn--tonal md-btn--compact" data-dc-action="lc-restore" data-mem-id="${esc(m.id)}" ${busyId === m.id ? "disabled" : ""}>恢复生效</button>
              </div>
            </div>`).join("")}
        </div>`);
    }

    if (conflicts.length) {
      sections.push(`
        <div class="dc-lc-group">
          <div class="dc-lc-group-title">待确认冲突</div>
          ${conflicts.slice(0, 5).map((c) => `
            <div class="dc-lc-row">
              <div class="dc-lc-main">
                <span class="dc-lc-name">${esc((c.item_a && c.item_a.title) || "")} ↔ ${esc((c.item_b && c.item_b.title) || "")}</span>
                <span class="dc-lc-meta">${esc(c.reason || "")}${c.project ? ` · ${esc(c.project)}` : ""}</span>
              </div>
            </div>`).join("")}
        </div>`);
    }

    if (procCands.length) {
      sections.push(`
        <div class="dc-lc-group">
          <div class="dc-lc-group-title">建议设为常驻记忆</div>
          <div class="dc-lc-hint">多天被反复提及，开启后每次新开 AI 对话都会自动带上</div>
          ${procCands.slice(0, 5).map((c) => `
            <div class="dc-lc-row">
              <div class="dc-lc-main">
                <span class="dc-lc-name">${esc(c.title || "")}</span>
                <span class="dc-lc-meta">跨 ${Number(c.distinct_days || 0)} 天出现 · 关联 ${Number(c.distinct_evidence_count || 0)} 条原文</span>
              </div>
              <div class="dc-lc-acts">
                <button type="button" class="md-btn md-btn--tonal md-btn--compact" data-dc-action="lc-promote" data-mem-id="${esc(c.memory_id)}" ${busyId === c.memory_id ? "disabled" : ""}>设为常驻</button>
              </div>
            </div>`).join("")}
        </div>`);
    }

    if (procActive.length) {
      sections.push(`
        <div class="dc-lc-group">
          <div class="dc-lc-group-title">已常驻的记忆（每次新对话自动带给 AI）</div>
          ${procActive.slice(0, 6).map((p) => `
            <div class="dc-lc-row">
              <div class="dc-lc-main">
                <span class="dc-lc-name">${esc(p.title || "")}</span>
                <span class="dc-lc-meta">${p.project ? esc(p.project) : "全局"}</span>
              </div>
              <div class="dc-lc-acts">
                <button type="button" class="md-btn md-btn--danger md-btn--compact" data-dc-action="lc-demote" data-mem-id="${esc(p.memory_id || p.id)}" ${busyId === (p.memory_id || p.id) ? "disabled" : ""}>取消常驻</button>
              </div>
            </div>`).join("")}
        </div>`);
    }

    bodyHtml = `<div class="dc-lc-body">${sections.length ? sections.join("") : '<div class="dc-lc-empty">所有记忆状态良好，暂无待处理建议。</div>'}</div>`;
  }

  const lcChevSvg = DREAM_CTRL_STATE.showLifecycle
    ? `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" style="vertical-align:-1.5px;margin-left:2px;"><polyline points="6 9 12 15 18 9"/></svg>`
    : `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" style="vertical-align:-1.5px;margin-left:2px;"><polyline points="9 18 15 12 9 6"/></svg>`;
  return `
    <div class="dc-lifecycle">
      <button type="button" class="dc-lc-toggle" data-dc-action="toggle-lifecycle">
        <span>记忆维护建议</span>
        <span class="dc-lc-summary">${esc(summaryTxt)} ${lcChevSvg}</span>
      </button>
      ${bodyHtml}
    </div>`;
}

function renderDreamHeaderPillHtml() {
  const d = DREAM_CTRL_STATE.data;
  const cfg = (d && d.config) || { enabled: true, schedule_hour: 23, schedule_minute: 30 };
  const sched = (d && d.scheduler) || {};
  const runnersInfo = (d && d.runners) || {};
  const latest = (d && d.latest_run) || null;
  const isRunning = Boolean((d && d.running_now) || DREAM_CTRL_STATE.triggering);
  const hasAuto = d ? Boolean(runnersInfo.has_automated_runner) : true;
  const timeVal = sched.schedule_label || `${String(cfg.schedule_hour ?? 23).padStart(2, "0")}:${String(cfg.schedule_minute ?? 30).padStart(2, "0")}`;
  const hasErr = Boolean(!isRunning && latest && ["failed", "timeout", "auth_required", "rate_limited", "runner_missing"].includes(latest.status));

  let dotCls = cfg.enabled && hasAuto && !sched.privacy_paused && !hasErr ? "ok" : "amber";
  let label = `${timeVal} 自动整理`;
  if (isRunning) {
    dotCls = "accent";
    label = "整理中…";
  } else if (sched.privacy_paused) {
    label = "自动整理已顺延";
  } else if (!cfg.enabled) {
    label = "自动整理已暂停";
  }

  return `
    <button
      type="button"
      class="hb-sched-pill"
      data-dc-action="toggle-settings"
      aria-expanded="${DREAM_CTRL_STATE.showSettings ? "true" : "false"}"
      title="自动整理与维护设置"
    >
      <span class="hb-dot ${dotCls}"></span>
      <span class="tnum">${esc(label)}</span>
      <svg class="hb-gear-ic" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <circle cx="12" cy="12" r="3"></circle>
        <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"></path>
      </svg>
    </button>
  `;
}

function _humanizeDreamRunnerLabel(raw) {
  const s = String(raw || "").trim();
  if (!s) return "本地 AI 工具";
  const lower = s.toLowerCase();
  if (lower === "manual") return "手动触发";
  if (lower === "openai_compat") return "自定义模型";
  if (lower === "claude" || lower === "claude_cli" || lower === "claude-cli") return "Claude";
  if (lower === "claude_code" || lower === "claude-code") return "Claude Code";
  if (lower === "codex" || lower === "codex_cli" || lower === "codex-cli") return "Codex";
  if (lower === "gemini" || lower === "gemini_cli" || lower === "gemini-cli") return "Gemini";
  if (lower === "cursor") return "Cursor";
  if (lower === "opencode") return "OpenCode";
  if (lower === "ollama") return "Ollama";
  if (lower === "agy" || lower === "antigravity" || lower === "local-runner" || lower === "local_runner" || lower === "local-ai") {
    return "本地 AI 工具";
  }
  if (/runner/i.test(s)) {
    const cleaned = s.replace(/\bcli\s*runner\b|\brunner\b/gi, "").replace(/[-_\s]+$/g, "").trim();
    if (!cleaned) return "本地 AI 工具";
    if (!/\s/.test(cleaned)) return _humanizeDreamRunnerLabel(cleaned);
    return cleaned.replace(/\bagy\b/gi, "本地 AI");
  }
  return s;
}

function _sanitizeDreamRunText(raw) {
  const s = String(raw || "").trim();
  if (!s) return "";
  if (!/\s/.test(s)) {
    const direct = _humanizeDreamRunnerLabel(s);
    if (direct !== s) return direct;
  }
  return s
    .replace(/\bCLI\s*Runner\b/gi, "本地 AI 工具")
    .replace(/\bRunner\b/gi, "本地 AI 工具")
    .replace(/\bagy\b/gi, "本地 AI")
    .replace(/\bclaude_code\b/gi, "Claude Code")
    .replace(/\bclaude\b/g, "Claude")
    .replace(/\bcodex\b/g, "Codex")
    .replace(/本地 AI\s+本地 AI 工具/g, "本地 AI 工具");
}

function renderDreamStatusHtml() {
  if (!DREAM_CTRL_STATE.showSettings) return "";
  const d = DREAM_CTRL_STATE.data;
  if (!d || !d.config) {
    return `<section class="dream-strip hb-settings-card"><div class="dc-drawer"><div style="font-size:12.5px;color:var(--muted);">正在加载整理设置…</div></div></section>`;
  }
  const cfg = d.config;
  const sched = d.scheduler || {};
  const runnersInfo = d.runners || {};
  const runners = Array.isArray(runnersInfo.runners) ? runnersInfo.runners : [];
  const latest = d.latest_run || null;
  const latestOk = d.latest_succeeded_run || null;
  const isRunning = Boolean(d.running_now || DREAM_CTRL_STATE.triggering);
  const activeRunnerLabel = _humanizeDreamRunnerLabel(runnersInfo.active_runner || "manual");
  const recommendedRunnerLabel = _humanizeDreamRunnerLabel(runnersInfo.recommended_runner || "manual");
  const hasAuto = Boolean(runnersInfo.has_automated_runner);

  let dotCls = cfg.enabled && hasAuto ? "ok" : "amber";
  let statusLine = "";
  if (isRunning) {
    dotCls = "accent";
    statusLine = `正在整理记忆（${esc(activeRunnerLabel)}）…`;
  } else if (sched.privacy_paused) {
    dotCls = "amber";
    statusLine = "采集处于隐私暂停态，自动整理已顺延";
  } else if (!cfg.enabled) {
    dotCls = "amber";
    statusLine = "每日自动整理已暂停";
  } else if (!hasAuto) {
    dotCls = "amber";
    statusLine = "未检测到可用的本机 AI 工具";
  } else {
    const lastPart = latestOk
      ? `上次整理 ${_fmtDreamTs(latestOk.finished_at || latestOk.started_at)}`
      : "尚未运行自动整理";
    const nextPart = `每日 ${esc(sched.schedule_label || "23:30")} 自动整理`;
    statusLine = `${lastPart} · ${nextPart}`;
  }

  const errHint =
    !isRunning && latest && ["failed", "timeout", "auth_required", "rate_limited", "runner_missing"].includes(latest.status)
      ? `<div class="dc-err-banner">最近一次整理异常：${esc(_sanitizeDreamRunText(latest.error_message) || "请检查 AI 工具登录状态")}</div>`
      : "";

  const timeVal = `${String(cfg.schedule_hour ?? 23).padStart(2, "0")}:${String(cfg.schedule_minute ?? 30).padStart(2, "0")}`;
  const oai = cfg.openai_compat || {};
  const showOai = cfg.runner_mode === "openai_compat";

  const runsHtml = (DREAM_CTRL_STATE.runs || []).length
    ? `<div class="dc-runs">
         <div class="dc-runs-title">近期运行记录</div>
         ${DREAM_CTRL_STATE.runs.slice(0, 5).map((r) => {
           const stMap = {
             succeeded: "完成",
             skipped_empty: "无新增",
             running: "运行中",
             failed: "失败",
             timeout: "超时",
             auth_required: "需登录",
             runner_missing: "未找到 AI",
             rate_limited: "限流",
           };
           const stLbl = stMap[r.status] || r.status;
           const delta =
             r.status === "succeeded"
               ? `+${r.memories_added || 0} 记忆 / +${r.decisions_added || 0} 决策`
               : _sanitizeDreamRunText(r.error_message || r.summary || "");
           const runnerLbl = _humanizeDreamRunnerLabel(r.runner_kind || "");
           return `<div class="dc-run-row">
             <span class="mono">${esc(_fmtDreamTs(r.started_at))}</span>
             <span class="dc-run-tag ${r.status === "succeeded" ? "ok" : (r.status === "skipped_empty" ? "" : "warn")}">${esc(stLbl)}</span>
             <span class="dc-run-runner">${esc(runnerLbl)}</span>
             <span class="dc-run-desc">${esc(delta)}</span>
           </div>`;
         }).join("")}
       </div>`
    : "";

  const drawerHtml = `<div class="dc-drawer">
       <div class="dc-form-grid">
         <label class="dc-chk-row">
           <input id="dc_enabled" type="checkbox" ${cfg.enabled ? "checked" : ""} />
           <span>开启每日定时整理（电脑休眠错过时，唤醒后自动补跑）</span>
         </label>
         <label class="dc-chk-row">
           <input id="dc_auto_triage" type="checkbox" ${cfg.auto_triage_noise ? "checked" : ""} />
           <span>自动忽略无意义切屏与随手浏览（原始记录仍保留可搜）</span>
         </label>
         <div class="dc-field">
           <label for="dc_time">每日运行时间</label>
           <input id="dc_time" type="time" value="${esc(timeVal)}" />
         </div>
         <div class="dc-field">
           <label for="dc_runner_mode">整理使用的 AI 工具</label>
           <select id="dc_runner_mode" data-dc-select="runner">
             <option value="auto" ${cfg.runner_mode === "auto" ? "selected" : ""}>自动选择本机已登录的 AI（当前：${esc(recommendedRunnerLabel)}）</option>
             ${runners.map((r) => `<option value="${esc(r.kind)}" ${cfg.runner_mode === r.kind ? "selected" : ""}>${esc(_sanitizeDreamRunText(r.label || _humanizeDreamRunnerLabel(r.kind)))}${r.ready ? " ✓" : "（未就绪）"}</option>`).join("")}
           </select>
         </div>
         <div class="dc-field dc-oai-row" style="${showOai ? "" : "display:none;"}">
           <label for="dc_oai_url">自定义模型接口地址（兼容 OpenAI）</label>
           <input id="dc_oai_url" type="text" value="${esc(oai.base_url || "")}" placeholder="如 http://127.0.0.1:11434/v1（Ollama）" />
         </div>
         <div class="dc-field dc-oai-row" style="${showOai ? "" : "display:none;"}">
           <label for="dc_oai_model">模型名称与环境变量 Key（不保存明文密钥）</label>
           <div style="display:flex;gap:6px;">
             <input id="dc_oai_model" type="text" style="flex:1;" value="${esc(oai.model || "")}" placeholder="如 qwen2.5:14b" />
             <input id="dc_oai_env" type="text" style="flex:1;min-width:190px;" value="${esc(oai.api_key_env || "")}" placeholder="API 密钥环境变量名（本机模型可留空）" />
           </div>
         </div>
       </div>
       <div class="dc-drawer-foot">
         <span class="dc-sched-note">${sched.launchagent_installed && cfg.enabled
           ? "✓ 每日后台定时已生效"
           : (!cfg.enabled
             ? "每日定时整理已暂停（勾选上方开关并保存即可启用）"
             : (sched.engine_host_mode === "app-owned"
               ? "点击「保存设置」立即启用后台每日定时"
               : "点击「保存设置」启用 macOS 后台每日定时"))}</span>
         <div style="display:flex;gap:6px;">
           <button type="button" class="md-btn md-btn--tonal md-btn--compact" data-dc-action="save-settings" ${DREAM_CTRL_STATE.saving ? "disabled" : ""}>${DREAM_CTRL_STATE.saving ? "保存中…" : "保存设置"}</button>
         </div>
       </div>
       ${renderDreamLifecycleSectionHtml()}
       ${runsHtml}
     </div>`;

  return `
    <section class="dream-strip hb-settings-card">
      <div class="dc-top">
        <div class="dc-status">
          <span class="dot ${dotCls}"></span>
          <span class="dc-status-txt">${statusLine}</span>
          ${hasAuto ? `<span class="dc-runner-pill">${esc(activeRunnerLabel)}</span>` : ""}
        </div>
        <div class="dc-actions">
          <button type="button" class="md-btn md-btn--tonal md-btn--compact" data-dc-action="run-now" ${isRunning || !hasAuto ? "disabled" : ""}>${isRunning ? "整理中…" : "立即整理"}</button>
        </div>
      </div>
      ${errHint}
      ${drawerHtml}
    </section>
  `;
}

function bindDreamStatusEvents(host) {
  if (!host || host.dataset.dcBound === "1") return;
  host.dataset.dcBound = "1";
  host.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-dc-action]");
    if (!btn) return;
    const act = btn.getAttribute("data-dc-action");
    if (act === "run-now") {
      triggerDreamRunNow();
    } else if (act === "toggle-settings") {
      DREAM_CTRL_STATE.showSettings = !DREAM_CTRL_STATE.showSettings;
      if (DREAM_CTRL_STATE.showSettings) loadDreamLifecycle(false);
      renderDreamStatusSlot();
    } else if (act === "save-settings") {
      saveDreamSettingsForm();
    } else if (act === "toggle-lifecycle") {
      DREAM_CTRL_STATE.showLifecycle = !DREAM_CTRL_STATE.showLifecycle;
      if (DREAM_CTRL_STATE.showLifecycle) loadDreamLifecycle(true);
      renderDreamStatusSlot();
    } else if (act === "lc-extend") {
      extendDreamLifecycleMemory(btn.getAttribute("data-mem-id") || "", { extend_days: 7, restore: true });
    } else if (act === "lc-clear-ttl") {
      extendDreamLifecycleMemory(btn.getAttribute("data-mem-id") || "", { clear_ttl: true, restore: true });
    } else if (act === "lc-restore") {
      extendDreamLifecycleMemory(btn.getAttribute("data-mem-id") || "", { restore: true });
    } else if (act === "lc-promote") {
      promoteDreamLifecycleMemory(btn.getAttribute("data-mem-id") || "", true);
    } else if (act === "lc-demote") {
      promoteDreamLifecycleMemory(btn.getAttribute("data-mem-id") || "", false);
    }
  });
  host.addEventListener("change", (e) => {
    if (e.target && e.target.getAttribute("data-dc-select") === "runner") {
      const show = e.target.value === "openai_compat";
      host.querySelectorAll(".dc-oai-row").forEach((n) => {
        n.style.display = show ? "" : "none";
      });
    }
  });
}

function renderDreamStatusSlot() {
  const pillHost = document.getElementById("hb-header-sched-host");
  if (pillHost) {
    pillHost.innerHTML = renderDreamHeaderPillHtml();
  }
  const host = document.getElementById("dream-status-host");
  if (host) {
    host.innerHTML = renderDreamStatusHtml();
  }
  const tab = document.getElementById("tab-today");
  if (tab) {
    bindDreamStatusEvents(tab);
  } else if (host) {
    bindDreamStatusEvents(host);
  }
}

function formatCalendarDayHeading(dayKey, todayKey) {
  if (!dayKey) return "更早";
  const parts = dayKey.split("-");
  const md = parts.length === 3 ? `${Number(parts[1])}月${Number(parts[2])}日` : dayKey;
  if (todayKey && dayKey === todayKey) return `今天 · ${md}`;
  if (todayKey) {
    try {
      const dToday = new Date(todayKey + "T00:00:00");
      const dItem = new Date(dayKey + "T00:00:00");
      const diffDays = Math.round((dToday.getTime() - dItem.getTime()) / 86400000);
      if (diffDays === 1) return `昨天 · ${md}`;
      if (diffDays === 2) return `前天 · ${md}`;
    } catch (_) {}
  }
  return md;
}

// ==================== Default View: Today Memory Artifact Timeline ====================
const MEMORY_TYPE_CATALOG = [
  { key: "decision", label: "决策", tone: "indigo", color: "var(--accent)", desc: "带取代链与明确结论的拍板" },
  { key: "preference", label: "偏好", tone: "amber", color: "var(--amber)", desc: "个人习惯、审美与长期约束" },
  { key: "fact", label: "事实", tone: "sky", color: "var(--sky)", desc: "项目、环境与稳定背景知识" },
  { key: "commitment", label: "承诺", tone: "rose", color: "var(--rose)", desc: "约定、待办与带期限的事项" },
  { key: "workflow", label: "工作流", tone: "violet", color: "var(--violet)", desc: "常用步骤、SOP 与操作惯例" },
  { key: "person", label: "人物", tone: "teal", color: "var(--teal)", desc: "联系人、角色与协作关系" },
  { key: "episode_note", label: "情景要点", tone: "emerald", color: "var(--green)", desc: "单次讨论或调研的浓缩要点" },
  { key: "manual", label: "手动备忘", tone: "slate", color: "var(--ctl-fg)", desc: "手工写下的硬规则或备忘" },
];

function safeDomId(id) {
  return String(id || "").replace(/[^a-zA-Z0-9_-]/g, "_");
}

function findTimelineItem(id) {
  const list = (STATE.timeline && STATE.timeline.items) || [];
  return list.find(x => x.id === id) || null;
}

function setTimelineRange(r) {
  STATE.timelineRange = r;
  loadTimeline();
}

function setTimelineKind(k) {
  STATE.timelineKind = k;
  loadTimeline();
}

function setTimelinePrivacy(p) {
  STATE.timelinePrivacy = p;
  renderToday();
}

function toggleTimelineIncludeDismissed() {
  STATE.timelineIncludeDismissed = !STATE.timelineIncludeDismissed;
  loadTimeline();
}

function toggleTimelineCard(id) {
  STATE.expandedTimelineIds[id] = !STATE.expandedTimelineIds[id];
  renderToday();
}

function toggleCardPanel(id, panel) {
  if (STATE.timelineCardPanel[id] === panel) {
    delete STATE.timelineCardPanel[id];
  } else {
    STATE.timelineCardPanel[id] = panel;
    if (panel === "feedback" && !STATE.timelineFeedbackChoice[id]) {
      const it = findTimelineItem(id);
      STATE.timelineFeedbackChoice[id] = (it && it.artifact_type === "episode") ? "annotated" : "over_extrapolated";
    }
  }
  renderToday();
}

function selectFeedbackChoice(id, verdict) {
  STATE.timelineFeedbackChoice[id] = verdict;
  renderToday();
}

async function submitTimelineFeedback(id, artifactType, verdict, noteOverride, openEditAfter) {
  const domKey = safeDomId(id);
  const noteEl = document.getElementById("tl_fb_note_" + domKey);
  const note = noteOverride !== undefined ? noteOverride : (noteEl ? noteEl.value.trim() : "");
  try {
    const res = await fetch("/api/timeline/memory/feedback", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        artifact_type: artifactType,
        target_id: id,
        verdict,
        note,
        apply_action: true,
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "反馈提交失败");
    if (openEditAfter && (artifactType === "memory" || artifactType === "decision")) {
      STATE.timelineCardPanel[id] = "edit";
    } else {
      delete STATE.timelineCardPanel[id];
    }
    const toastMap = {
      accurate: "已确认准确 · 已升级为本人核验",
      over_extrapolated: openEditAfter ? "已记录反馈 · 请直接修订内容" : "已标为不准确 · 暂停向 Agent 注入",
      stale: "已标为过时 · 已退出 Agent 生效范围",
      noise: "已标为噪点并从时间流隐藏（可在隐藏项恢复）",
      wrong_scope: openEditAfter ? "已记录反馈 · 请调整类型或生效范围" : "已记录范围/归类反馈",
      must_capture: "已标记为重点必留",
      safe_to_skip: "已跳过该片段（可在隐藏项恢复）",
      annotated: "已保存人工批注",
    };
    showToast(toastMap[verdict] || "已保存反馈");
    await refreshTimelineAndOverview();
  } catch (err) {
    showToast("提交失败：" + String(err.message || err));
  }
}

async function quickTogglePrivacy(id, artifactType, currentTier) {
  const nextTier = currentTier === "shareable" ? "local_only" : "shareable";
  try {
    const res = await fetch("/api/timeline/memory/annotate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        artifact_type: artifactType,
        target_id: id,
        privacy_tier: nextTier,
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "切换失败");
    showToast(nextTier === "shareable" ? "已放行给 Agent 生效" : "已切为仅本机私密");
    await refreshTimelineAndOverview();
  } catch (err) {
    showToast("切换边界失败：" + String(err.message || err));
  }
}

async function saveCardAnnotation(id, artifactType) {
  const k = safeDomId(id);
  const val = (prefix) => {
    const node = document.getElementById(prefix + k);
    return node ? node.value : undefined;
  };
  const title = (val("tl_ed_title_") || "").trim();
  const body = (val("tl_ed_body_") || "").trim();
  const scope = val("tl_ed_scope_");
  const project = (val("tl_ed_proj_") || "").trim();
  const privacy_tier = val("tl_ed_priv_");
  const note = (val("tl_ed_note_") || "").trim();

  const payload = {
    artifact_type: artifactType,
    target_id: id,
    title: title || undefined,
    body: body || undefined,
    scope: scope || undefined,
    project: scope === "global" ? "" : project,
    privacy_tier: privacy_tier || undefined,
    trust_level: "user_direct",
    needs_review: false,
    note: note || undefined,
  };
  if (artifactType === "memory") {
    payload.kind = val("tl_ed_kind_") || undefined;
    const expRaw = val("tl_ed_exp_");
    if (expRaw !== undefined && expRaw !== "") {
      payload.expires_in_days = Number(expRaw);
    }
    const tagsRaw = val("tl_ed_tags_") || "";
    payload.tags = tagsRaw.split(/[,，\s]+/).map(s => s.replace(/^#/, "").trim()).filter(Boolean);
  }

  try {
    const res = await fetch("/api/timeline/memory/annotate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "保存失败");
    delete STATE.timelineCardPanel[id];
    showToast(data.superseded_from ? "已保存新版决策并保留取代链" : "已保存标注并同步至 Agent 记忆");
    await refreshTimelineAndOverview();
  } catch (err) {
    showToast("保存失败：" + String(err.message || err));
  }
}

async function promoteEpisodeSubmit(epId) {
  const k = safeDomId(epId);
  const val = (prefix) => {
    const node = document.getElementById(prefix + k);
    return node ? node.value : "";
  };
  const title = val("tl_pr_title_").trim();
  const body = val("tl_pr_body_").trim();
  const target_type = val("tl_pr_kind_") || "fact";
  const scope = val("tl_pr_scope_") || "global";
  const project = val("tl_pr_proj_").trim();
  const privacy_tier = val("tl_pr_priv_") || "shareable";
  const expRaw = val("tl_pr_exp_");
  const tags = val("tl_pr_tags_").split(/[,，\s]+/).map(s => s.replace(/^#/, "").trim()).filter(Boolean);
  if (!title || !body) {
    showToast("请填写记忆标题与内容");
    return;
  }
  try {
    const res = await fetch("/api/timeline/memory/create", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        target_type,
        title,
        body,
        scope,
        project: scope === "global" ? null : (project || null),
        privacy_tier,
        expires_in_days: expRaw ? Number(expRaw) : null,
        tags,
        source_episode_id: epId,
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "沉淀失败");
    delete STATE.timelineCardPanel[epId];
    showToast("已沉淀为长期记忆并自动关联原始证据");
    await refreshTimelineAndOverview();
  } catch (err) {
    showToast("沉淀失败：" + String(err.message || err));
  }
}

async function createQuickMemory() {
  const val = (id) => {
    const n = document.getElementById(id);
    return n ? n.value : "";
  };
  const title = val("qm_title").trim();
  const body = val("qm_body").trim();
  const target_type = STATE.quickMemoryType || "preference";
  const scope = val("qm_scope") || "global";
  const project = val("qm_proj").trim();
  const privacy_tier = val("qm_priv") || "shareable";
  const expRaw = val("qm_exp");
  const tags = val("qm_tags").split(/[,，\s]+/).map(s => s.replace(/^#/, "").trim()).filter(Boolean);
  if (!title || !body) {
    showToast("请填写记忆标题与内容");
    return;
  }
  try {
    const res = await fetch("/api/timeline/memory/create", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        target_type,
        title,
        body,
        scope,
        project: scope === "global" ? null : (project || null),
        privacy_tier,
        expires_in_days: expRaw ? Number(expRaw) : null,
        tags,
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "保存失败");
    STATE.showQuickMemoryForm = false;
    showToast("已写入时间流并同步至本地记忆库");
    await refreshTimelineAndOverview();
  } catch (err) {
    showToast("写入失败：" + String(err.message || err));
  }
}

async function restoreTimelineItem(id, artifactType) {
  try {
    const res = await fetch("/api/timeline/memory/restore", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ artifact_type: artifactType, target_id: id }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "恢复失败");
    showToast("已恢复生效");
    await refreshTimelineAndOverview();
  } catch (err) {
    showToast("恢复失败：" + String(err.message || err));
  }
}

// ==================== Homepage Plan B v2: 记忆复利 · 轻便当 (REC-192) ====================
const TODAY_PULSE_STATE = {
  loaded: false,
  loading: false,
  data: null,
  echoIdx: 0,
  omniText: "",
  submittingOmni: false,
  expandedRowKey: "",
  editingRowKey: "",
  editDraft: "",
  busyRowKey: "",
  showReviewedPeek: false,
  lastAckUndo: null,
  ackingAll: false,
};

const _HOME_KIND_LABELS = {
  preference: "偏好",
  decision: "决策",
  fact: "事实",
  commitment: "承诺",
  workflow: "工作流",
  procedure: "常驻原则",
  procedural: "常驻原则",
  person: "人物",
  episode_note: "要点",
  manual: "备忘",
};

function _homeGreeting() {
  const h = new Date().getHours();
  if (h < 5) return "凌晨好";
  if (h < 12) return "早上好";
  if (h < 18) return "下午好";
  return "晚上好";
}

function _homeShortDate() {
  const d = new Date();
  const weekdays = ["星期日", "星期一", "星期二", "星期三", "星期四", "星期五", "星期六"];
  return `${d.getMonth() + 1} 月 ${d.getDate()} 日 · ${weekdays[d.getDay()]}`;
}

function _homeRelTime(tsMs) {
  const n = Number(tsMs || 0);
  if (!n) return "已记住";
  const diff = Math.max(0, Date.now() - n);
  const mins = Math.floor(diff / 60000);
  if (mins < 5) return "刚刚用过";
  if (mins < 60) return `${mins} 分钟前用过`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 24) return `${hrs} 小时前用过`;
  const days = Math.floor(hrs / 24);
  if (days === 1) return "昨天用过";
  if (days < 30) return `${days} 天前用过`;
  const dt = new Date(n);
  return `${dt.getMonth() + 1} 月 ${dt.getDate()} 日用过`;
}

function _homeRowTime(tsMs) {
  const n = Number(tsMs || 0);
  if (!n) return "";
  const dt = new Date(n);
  const now = new Date();
  const pad = (x) => String(x).padStart(2, "0");
  const hhmm = `${pad(dt.getHours())}:${pad(dt.getMinutes())}`;
  const todayStart = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const itemDayStart = new Date(dt.getFullYear(), dt.getMonth(), dt.getDate()).getTime();
  const dayDiff = Math.round((todayStart - itemDayStart) / 86400000);
  if (dayDiff === 0) return hhmm;
  if (dayDiff === 1) return dt.getHours() >= 18 ? `昨晚 ${hhmm}` : `昨天 ${hhmm}`;
  return `${pad(dt.getMonth() + 1)}/${pad(dt.getDate())}`;
}

function _homeKindLabel(kind, changeType) {
  const k = String(kind || "").toLowerCase();
  if (_HOME_KIND_LABELS[k]) return _HOME_KIND_LABELS[k];
  if (changeType === "promoted") return "常驻原则";
  if (changeType === "decayed") return "降权";
  return "记忆";
}

function _defaultSevenDays() {
  const wk = ["日", "一", "二", "三", "四", "五", "六"];
  const now = new Date();
  const out = [];
  for (let offset = 6; offset >= 0; offset--) {
    const d = new Date(now.getFullYear(), now.getMonth(), now.getDate() - offset);
    const pad = (x) => String(x).padStart(2, "0");
    out.push({
      day_key: `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`,
      label: offset === 0 ? "今" : wk[d.getDay()],
      count: 0,
      level: 0,
      is_today: offset === 0,
    });
  }
  return out;
}

async function loadTodayPulse(force) {
  if (TODAY_PULSE_STATE.loading) return;
  if (TODAY_PULSE_STATE.loaded && !force) return;
  TODAY_PULSE_STATE.loading = true;
  try {
    const res = await fetch("/api/v1/today/pulse");
    if (res.ok) {
      TODAY_PULSE_STATE.data = await res.json();
      TODAY_PULSE_STATE.loaded = true;
      renderHomeBentoSlot();
      renderHomeLearnedSlot();
      renderConnectTopologyStripSlot();
    }
  } catch (_) {
    // Non-blocking: homepage cards stay graceful if pulse is unavailable.
  } finally {
    TODAY_PULSE_STATE.loading = false;
  }
}

function _homeHumanTitle(rawTitle, body) {
  const s = String(rawTitle || "").trim();
  if (typeof formatReadableTitle === "function") {
    return formatReadableTitle(s, body) || "未命名记忆";
  }
  return s || "未命名记忆";
}

function _collectHomeInboxState() {
  const unreadRows = [];
  const reviewedRows = [];
  const seenMem = new Set();
  const seenTitles = new Set();
  const ackThrough = Number(FEED_DIFF_STATE.acknowledgedThroughMs || 0);
  const ackIds = new Set(Array.isArray(FEED_DIFF_STATE.acknowledgedIds) ? FEED_DIFF_STATE.acknowledgedIds.map(String) : []);

  const batches = Array.isArray(FEED_DIFF_STATE.batches) ? FEED_DIFF_STATE.batches : [];
  for (const batch of batches) {
    const items = Array.isArray(batch && batch.items) ? batch.items : [];
    for (const it of items) {
      if (!it || it.reverted) continue;
      if (it.change_type === "decayed") continue;
      const diffId = String(it.id || "");
      const memId = String(it.memory_id || it.target_id || "");
      const body = String(it.summary || it.body || "").trim();
      const title = _homeHumanTitle(it.title, body);
      if (memId && seenMem.has(memId)) continue;
      if (seenTitles.has(title)) continue;
      if (memId) seenMem.add(memId);
      seenTitles.add(title);

      const tsMs = Number(it.created_at || (batch && batch.created_at) || 0);
      const isReviewed = Boolean(
        it.reviewed === true
        || (diffId && ackIds.has(diffId))
        || (ackThrough > 0 && tsMs > 0 && tsMs <= ackThrough),
      );
      const row = {
        rowKey: `diff:${diffId}`,
        source: "diff",
        diffId,
        memoryId: memId,
        artifactType: it.artifact_type || "memory",
        kindLabel: _homeKindLabel(it.memory_kind || it.kind || ((it.target_type === "decision" || it.artifact_type === "decision") ? "decision" : ""), it.change_type),
        title,
        body,
        note: String(it.user_annotation || "").trim(),
        tsMs,
        evidenceCount: Number(it.evidence_count || (Array.isArray(it.evidence_previews) ? it.evidence_previews.length : 0) || 0),
        usageCount: Number(it.usage_count || 0),
        reviewed: isReviewed,
      };
      if (isReviewed) {
        if (reviewedRows.length < 3) reviewedRows.push(row);
      } else if (unreadRows.length < 10) {
        unreadRows.push(row);
      }
    }
  }

  const pulseRecent = Array.isArray(TODAY_PULSE_STATE.data && TODAY_PULSE_STATE.data.recent_memories)
    ? TODAY_PULSE_STATE.data.recent_memories
    : [];
  const justRemSet = TODAY_PULSE_STATE.justRememberedIds instanceof Set
    ? TODAY_PULSE_STATE.justRememberedIds
    : new Set();
  const nowEpochMs = Date.now();
  for (const m of pulseRecent) {
    if (!m || !m.id) continue;
    const memId = String(m.id);
    const body = String(m.body || "").trim();
    const title = _homeHumanTitle(m.title, body);
    if (seenMem.has(memId) || seenTitles.has(title)) continue;
    seenMem.add(memId);
    seenTitles.add(title);
    const tsMs = Number(m.created_at || m.updated_at || 0);
    const isManualOnly = Boolean(m.is_manual_only);
    const isRecentManualUnread = (
      (justRemSet.has(memId) || (isManualOnly && tsMs > 0 && (nowEpochMs - tsMs) < 24 * 3600 * 1000))
      && !ackIds.has(memId)
      && !(ackThrough > 0 && tsMs > 0 && tsMs <= ackThrough)
    );
    const row = {
      rowKey: `mem:${memId}`,
      source: "memory",
      diffId: "",
      memoryId: memId,
      artifactType: "memory",
      kindLabel: _homeKindLabel(m.kind, ""),
      title,
      body,
      note: "",
      tsMs,
      evidenceCount: Number(m.evidence_count || 0),
      isManualOnly,
      usageCount: Number(m.usage_count || 0),
      reviewed: !isRecentManualUnread,
    };
    if (isRecentManualUnread && unreadRows.length < 10) {
      unreadRows.push(row);
    } else if (reviewedRows.length < 3) {
      reviewedRows.push(row);
    }
  }

  const tlItems = Array.isArray(STATE.timeline && STATE.timeline.items) ? STATE.timeline.items : [];
  for (const it of tlItems) {
    if (reviewedRows.length >= 3) break;
    if (!it || it.dismissed) continue;
    if (it.artifact_type !== "memory" && it.artifact_type !== "decision") continue;
    const memId = String(it.id || "");
    const body = String(it.body || "").trim();
    const title = _homeHumanTitle(it.title, body);
    if (!memId || seenMem.has(memId) || seenTitles.has(title)) continue;
    seenMem.add(memId);
    seenTitles.add(title);
    reviewedRows.push({
      rowKey: `mem:${memId}`,
      source: "memory",
      diffId: "",
      memoryId: memId,
      artifactType: it.artifact_type,
      kindLabel: it.kind_label || _homeKindLabel(it.memory_kind, ""),
      title,
      body,
      note: String((it.feedback && it.feedback.note) || "").trim(),
      tsMs: Number(it.t_end_ms || it.t_ms || 0),
      evidenceCount: Number(it.evidence_count || 0),
      usageCount: Number(it.usage_count || 0),
      reviewed: true,
    });
  }

  return { unreadRows, reviewedRows };
}

function _collectHomeRecentRows() {
  const { unreadRows, reviewedRows } = _collectHomeInboxState();
  return [...unreadRows, ...reviewedRows];
}

function renderHomeBentoHtml() {
  const pulse = TODAY_PULSE_STATE.data || {};
  const rec = pulse.recall || {};
  const rhy = pulse.rhythm || {};
  const echoes = Array.isArray(pulse.echoes) ? pulse.echoes : [];

  const totalRecalls = Number(rec.total_recalls || 0);
  const usedWeek = Number(rec.used_this_week_memories ?? rec.used_this_week ?? 0);
  const activeMemories = Number(rec.active_memories || 0);
  const topMem = rec.top_memory && rec.top_memory.id ? rec.top_memory : null;

  const days = Array.isArray(rhy.days) && rhy.days.length === 7 ? rhy.days : _defaultSevenDays();
  const streakDays = Number(rhy.streak_days || 0);
  const linksTotal = Number(rhy.links_total || 0);
  const activeSources = Number(rhy.active_sources_count || 0);

  const safeEchoIdx = echoes.length ? ((TODAY_PULSE_STATE.echoIdx % echoes.length) + echoes.length) % echoes.length : 0;
  const echo = echoes.length ? echoes[safeEchoIdx] : null;
  const echoQuote = echo ? String(echo.body || echo.title || "").trim() : "";

  const dotColsHtml = days.map((d) => {
    const lv = Math.max(0, Math.min(5, Number(d.level || 0)));
    const isToday = Boolean(d.is_today);
    const tip = `${d.day_key || ""} · ${fmtNum(d.count || 0)} 条`;
    const dots = [];
    for (let row = 5; row >= 1; row--) {
      const active = row <= lv;
      const isCrest = isToday && active && row === lv;
      let cls = "hb-dot-p";
      if (isCrest) {
        cls += " is-now";
      } else if (active) {
        cls += ` is-on lv-${lv}`;
      }
      dots.push(`<span class="${cls}"></span>`);
    }
    return `
      <div class="hb-dot-col ${isToday ? "is-today" : ""}" title="${esc(tip)}" aria-label="${esc(tip)}">
        ${dots.join("")}
        <span class="hb-dot-lbl">${esc(d.label || "")}</span>
      </div>
    `;
  }).join("");

  const topMemTitle = topMem ? _homeHumanTitle(topMem.title, topMem.body) : "";
  const card1Footer = topMem
    ? `<button type="button" class="hb-top-link" data-home-action="open-memory" data-id="${esc(topMem.id)}" data-kind="${esc(topMem.kind || "memory")}" data-title="${esc(topMemTitle)}" title="${esc(topMemTitle)}">
         <span class="hb-foot-trunc">最常想起 · <span class="hb-foot-em">${esc(topMemTitle)}</span></span>
         ${topMem.usage_count > 0 ? `<span class="hb-top-cnt tnum">${fmtNum(topMem.usage_count)} 次</span>` : ""}
       </button>`
    : `<span class="hb-foot-muted">尚无调用记录</span>`;

  const card3Body = echo
    ? `<div class="hb-echo-ctx">${esc(_homeRelTime(echo.last_used_at))}</div>
       <button type="button" class="hb-echo-quote" data-home-action="open-memory" data-id="${esc(echo.id)}" data-kind="${esc(echo.kind || "memory")}" data-title="${esc(echo.title || "")}" title="${esc(echoQuote)}">${esc(echoQuote)}</button>`
    : `<div class="hb-echo-ctx">等待第一条记忆</div>
       <div class="hb-echo-empty">在上方记一条偏好或结论，AI 会在下次对话自动想起。</div>`;

  const card3FootLeft = echo
    ? (echo.usage_count > 0
      ? `<span class="tnum">用过 ${fmtNum(echo.usage_count)} 次</span>`
      : (echo.is_manual_only
        ? `<span>手动记录</span>`
        : (echo.evidence_count > 0 ? `<span class="tnum">${fmtNum(echo.evidence_count)} 条对话</span>` : `<span>已生效</span>`)))
    : `<span>尚无记忆</span>`;

  return `
    <div class="hb-bento">
      <article class="hb-card hb-card--recall">
        <div class="hb-card-head">
          <span class="hb-eyebrow">AI 自动想起你</span>
          ${usedWeek > 0 ? `<span class="hb-delta-pill tnum">本周 ${fmtNum(usedWeek)} 条</span>` : ""}
        </div>
        <div class="hb-recall-body">
          <div class="hb-hero-metric">
            <span class="hb-hero-num tnum">${fmtNum(totalRecalls)}</span>
            <span class="hb-hero-unit">次</span>
          </div>
          <div class="hb-hero-sub tnum">${fmtNum(activeMemories)} 条生效记忆</div>
        </div>
        <div class="hb-card-foot">${card1Footer}</div>
      </article>

      <article class="hb-card hb-card--rhythm">
        <div class="hb-card-head">
          <span class="hb-eyebrow">7 日节律</span>
          <span class="hb-meta-r tnum">连续 ${fmtNum(streakDays)} 天</span>
        </div>
        <div class="hb-rhythm-body">
          <div class="hb-dot-matrix" role="img" aria-label="近 7 日活跃节律">${dotColsHtml}</div>
        </div>
        <div class="hb-card-foot">
          <span class="tnum">${fmtNum(linksTotal)} 条关联</span>
          <span class="tnum">${fmtNum(activeSources)} 个来源</span>
        </div>
      </article>

      <article class="hb-card hb-card--echo">
        <div class="hb-card-head">
          <span class="hb-eyebrow"><span class="hb-spark" aria-hidden="true">✦</span>记忆回响</span>
          <button type="button" class="hb-inline-act" data-home-action="next-echo" ${echoes.length <= 1 ? "disabled" : ""}>换一条 ↻</button>
        </div>
        <div class="hb-echo-body">${card3Body}</div>
        <div class="hb-card-foot">
          ${card3FootLeft}
          ${echo ? `<button type="button" class="hb-inline-act" data-home-action="copy-echo">复制 ↗</button>` : ""}
        </div>
      </article>
    </div>
  `;
}

function renderHomeBentoSlot() {
  const host = document.getElementById("hb-bento-host");
  if (!host) return;
  host.innerHTML = renderHomeBentoHtml();
}

function _renderHomeInboxRow(row, opts) {
  const inlineActions = Boolean(opts && opts.inlineActions);
  const isOpen = TODAY_PULSE_STATE.expandedRowKey === row.rowKey;
  const isEditing = TODAY_PULSE_STATE.editingRowKey === row.rowKey;
  const isBusy = TODAY_PULSE_STATE.busyRowKey === row.rowKey;
  const timeText = _homeRowTime(row.tsMs);
  const metaParts = [];
  if (row.isManualOnly) metaParts.push("手动记录");
  else if (row.evidenceCount > 0) metaParts.push(`${fmtNum(row.evidenceCount)} 条对话`);
  if (row.usageCount > 0) metaParts.push(`用过 ${fmtNum(row.usageCount)} 次`);
  if (timeText) metaParts.push(timeText);
  const metaLine = metaParts.join(" · ");
  const showBody = row.body && row.body !== row.title;

  const expandHtml = isOpen
    ? `<div class="hb-row-expand">
         ${showBody ? `<div class="hb-row-body">${esc(row.body)}</div>` : ""}
         ${row.note ? `<div class="hb-row-note">批注 · ${esc(row.note)}</div>` : ""}
         ${isEditing
           ? `<div class="hb-edit-row">
                <input
                  class="hb-edit-input"
                  type="text"
                  data-home-edit-key="${esc(row.rowKey)}"
                  value="${esc(TODAY_PULSE_STATE.editDraft)}"
                  placeholder="写一句补充或纠正，回车保存…"
                  aria-label="批注内容"
                />
                <button type="button" class="md-btn md-btn--tonal md-btn--compact" data-home-action="save-edit" data-row-key="${esc(row.rowKey)}" ${isBusy ? "disabled" : ""}>${isBusy ? "保存中…" : "保存"}</button>
                <button type="button" class="md-btn md-btn--text md-btn--compact" data-home-action="cancel-edit">取消</button>
              </div>`
           : `<div class="hb-row-foot">
                <span class="hb-row-meta tnum">${esc(metaLine)}</span>
                <div class="hb-row-acts">
                  <button type="button" class="md-btn md-btn--text md-btn--compact" data-home-action="start-edit" data-row-key="${esc(row.rowKey)}" ${isBusy ? "disabled" : ""}>改一句</button>
                  <button type="button" class="md-btn md-btn--danger md-btn--compact" data-home-action="forget-row" data-row-key="${esc(row.rowKey)}" ${isBusy ? "disabled" : ""}>${isBusy ? "处理中…" : "忘掉"}</button>
                </div>
              </div>`}
       </div>`
    : "";

  if (inlineActions) {
    return `
      <div class="hb-row hb-inbox-row ${isOpen ? "is-open" : ""}" data-row-key="${esc(row.rowKey)}">
        <div class="hb-inbox-top">
          <button type="button" class="hb-row-head hb-inbox-main" data-home-action="toggle-row" data-row-key="${esc(row.rowKey)}" aria-expanded="${isOpen ? "true" : "false"}">
            <span class="hb-row-l">
              <span class="hb-kind-tag">${esc(row.kindLabel)}</span>
              <span class="hb-row-title">${esc(row.title)}</span>
            </span>
          </button>
          <div class="hb-inbox-acts">
            <button type="button" class="md-btn md-btn--text md-btn--compact" data-home-action="start-edit" data-row-key="${esc(row.rowKey)}" ${isBusy ? "disabled" : ""}>改一句</button>
            <button type="button" class="md-btn md-btn--text md-btn--compact hb-inbox-forget" data-home-action="forget-row" data-row-key="${esc(row.rowKey)}" ${isBusy ? "disabled" : ""}>${isBusy ? "处理中…" : "忘掉"}</button>
          </div>
        </div>
        ${expandHtml}
      </div>
    `;
  }

  return `
    <div class="hb-row hb-reviewed-row ${isOpen ? "is-open" : ""}" data-row-key="${esc(row.rowKey)}">
      <button type="button" class="hb-row-head" data-home-action="toggle-row" data-row-key="${esc(row.rowKey)}" aria-expanded="${isOpen ? "true" : "false"}">
        <span class="hb-row-l">
          <span class="hb-kind-tag">${esc(row.kindLabel)}</span>
          <span class="hb-row-title">${esc(row.title)}</span>
        </span>
        <span class="hb-row-r">
          ${timeText ? `<span class="tnum">${esc(timeText)}</span>` : ""}
          <span class="hb-chev" aria-hidden="true">
            <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 12 15 18 9"/></svg>
          </span>
        </span>
      </button>
      ${expandHtml}
    </div>
  `;
}

function renderHomeLearnedHtml() {
  const { unreadRows, reviewedRows } = _collectHomeInboxState();
  const unreadCnt = unreadRows.length;
  const checkSvg = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="20 6 9 17 4 12"/></svg>`;

  let bodyHtml = "";
  if (unreadCnt > 0) {
    bodyHtml = `
      <div class="hb-list">
        ${unreadRows.map((row) => _renderHomeInboxRow(row, { inlineActions: true })).join("")}
      </div>
    `;
  } else if (reviewedRows.length === 0 && !TODAY_PULSE_STATE.lastAckUndo) {
    bodyHtml = `<div class="hb-list hb-list--empty">在上方记一条偏好或决定，或等今晚自动整理后，新记住的内容会出现在这里。</div>`;
  } else {
    bodyHtml = `
      <div class="hb-list">
        <div class="hb-inbox-zero" data-inbox-state="zero">
          <div class="hb-inbox-zero-l">
            <span class="hb-zero-check">${checkSvg}</span>
            <span>近期新记忆都看过啦</span>
          </div>
          <div class="hb-inbox-zero-acts">
            ${TODAY_PULSE_STATE.lastAckUndo ? `<button type="button" class="md-btn md-btn--text md-btn--compact" data-home-action="undo-ack-diffs" ${TODAY_PULSE_STATE.ackingAll ? "disabled" : ""}>撤销</button>` : ""}
            ${reviewedRows.length > 0 ? `<button type="button" class="md-btn md-btn--text md-btn--compact" data-home-action="toggle-reviewed-peek" aria-expanded="${TODAY_PULSE_STATE.showReviewedPeek ? "true" : "false"}">${TODAY_PULSE_STATE.showReviewedPeek ? `收起已看 <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" style="vertical-align:-1.5px;"><polyline points="18 15 12 9 6 15"/></svg>` : `查看最近已看 <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" style="vertical-align:-1.5px;"><polyline points="6 9 12 15 18 9"/></svg>`}</button>` : ""}
          </div>
        </div>
        ${TODAY_PULSE_STATE.showReviewedPeek && reviewedRows.length > 0 ? `
          <div class="hb-reviewed-peek">
            ${reviewedRows.map((row) => _renderHomeInboxRow(row, { inlineActions: false })).join("")}
          </div>
        ` : ""}
      </div>
    `;
  }

  return `
    <section class="hb-learned" aria-label="每日新记住">
      <div class="hb-sec-head">
        <div class="hb-sec-head-l">
          <h2 class="hb-sec-title">新记住</h2>
          ${unreadCnt > 0 ? `<span class="hb-unread-pill tnum">${fmtNum(unreadCnt)} 条未看</span>` : ""}
        </div>
        <div class="hb-sec-head-r">
          ${unreadCnt > 0 ? `<button type="button" class="md-btn md-btn--tonal md-btn--compact" data-home-action="ack-all-diffs" ${TODAY_PULSE_STATE.ackingAll ? "disabled" : ""}>${TODAY_PULSE_STATE.ackingAll ? "处理中…" : "全部没问题 ✓"}</button>` : ""}
          <button type="button" class="hb-sec-more" data-home-action="open-all-memories">全部 →</button>
        </div>
      </div>
      ${bodyHtml}
    </section>
  `;
}

async function ackAllHomeDiffs() {
  if (TODAY_PULSE_STATE.ackingAll) return;
  const { unreadRows } = _collectHomeInboxState();
  const maxTs = Math.max(unreadRows.reduce((m, r) => Math.max(m, Number(r.tsMs || 0)), 0), Date.now());
  const prevThrough = Number(FEED_DIFF_STATE.acknowledgedThroughMs || 0);
  const prevIds = Array.isArray(FEED_DIFF_STATE.acknowledgedIds) ? FEED_DIFF_STATE.acknowledgedIds.slice() : [];

  TODAY_PULSE_STATE.ackingAll = true;
  renderHomeLearnedSlot();
  try {
    const res = await fetch("/api/v1/feed/memory-diffs/ack", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ through_ms: maxTs }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "确认失败");
    TODAY_PULSE_STATE.lastAckUndo = {
      previous_through_ms: typeof data.previous_through_ms === "number" ? data.previous_through_ms : prevThrough,
      previous_ids: Array.isArray(data.previous_ids) ? data.previous_ids : prevIds,
    };
    FEED_DIFF_STATE.acknowledgedThroughMs = typeof data.acknowledged_through_ms === "number" ? data.acknowledged_through_ms : maxTs;
    if (Array.isArray(data.acknowledged_ids)) {
      FEED_DIFF_STATE.acknowledgedIds = data.acknowledged_ids.map(String);
    }
    if (TODAY_PULSE_STATE.justRememberedIds instanceof Set) {
      TODAY_PULSE_STATE.justRememberedIds.clear();
    }
    TODAY_PULSE_STATE.expandedRowKey = "";
    TODAY_PULSE_STATE.editingRowKey = "";
    TODAY_PULSE_STATE.editDraft = "";
    showToast("近期新记忆都已确认");
    await loadFeedMemoryDiffs(true);
  } catch (err) {
    showToast("操作失败：" + String((err && err.message) || err));
  } finally {
    TODAY_PULSE_STATE.ackingAll = false;
    renderHomeLearnedSlot();
  }
}

async function undoAckHomeDiffs() {
  const undo = TODAY_PULSE_STATE.lastAckUndo;
  if (!undo || TODAY_PULSE_STATE.ackingAll) return;
  TODAY_PULSE_STATE.ackingAll = true;
  renderHomeLearnedSlot();
  try {
    const res = await fetch("/api/v1/feed/memory-diffs/ack", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        reset: true,
        previous_through_ms: Number(undo.previous_through_ms || 0),
        previous_ids: Array.isArray(undo.previous_ids) ? undo.previous_ids : [],
      }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "撤销失败");
    FEED_DIFF_STATE.acknowledgedThroughMs = typeof data.acknowledged_through_ms === "number"
      ? data.acknowledged_through_ms
      : Number(undo.previous_through_ms || 0);
    FEED_DIFF_STATE.acknowledgedIds = Array.isArray(data.acknowledged_ids)
      ? data.acknowledged_ids.map(String)
      : (Array.isArray(undo.previous_ids) ? undo.previous_ids.slice() : []);
    TODAY_PULSE_STATE.lastAckUndo = null;
    showToast("已撤销，恢复未看列表");
    await loadFeedMemoryDiffs(true);
  } catch (err) {
    showToast("撤销失败：" + String((err && err.message) || err));
  } finally {
    TODAY_PULSE_STATE.ackingAll = false;
    renderHomeLearnedSlot();
  }
}

function renderHomeLearnedSlot() {
  const host = document.getElementById("hb-learned-host");
  if (!host) return;
  host.innerHTML = renderHomeLearnedHtml();
}

async function submitHomeOmniCapture() {
  const inputEl = document.getElementById("hbOmniInput");
  const raw = inputEl ? inputEl.value : TODAY_PULSE_STATE.omniText;
  const text = String(raw || "").trim();
  if (!text) {
    if (inputEl) inputEl.focus();
    return;
  }
  if (TODAY_PULSE_STATE.submittingOmni) return;
  TODAY_PULSE_STATE.submittingOmni = true;
  TODAY_PULSE_STATE.omniText = text;
  const btn = document.querySelector("#tab-today [data-home-action='omni-submit']");
  if (btn) {
    btn.disabled = true;
    btn.textContent = "记住中…";
  }
  const firstLine = text.split(/\r?\n/)[0].trim();
  const title = firstLine.length > 42 ? firstLine.slice(0, 42) + "…" : firstLine;
  try {
    const res = await fetch("/api/timeline/memory/create", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        target_type: "fact",
        title,
        body: text,
        scope: STATE.project ? "project" : "global",
        project: STATE.project || null,
        privacy_tier: "shareable",
        tags: [],
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "保存失败");
    if (data && data.id) {
      if (!(TODAY_PULSE_STATE.justRememberedIds instanceof Set)) {
        TODAY_PULSE_STATE.justRememberedIds = new Set();
      }
      TODAY_PULSE_STATE.justRememberedIds.add(String(data.id));
    }
    TODAY_PULSE_STATE.omniText = "";
    if (inputEl) inputEl.value = "";
    showToast("已记住");
    await Promise.all([
      loadTodayPulse(true),
      loadFeedMemoryDiffs(true),
      typeof loadMemoryLibrary === "function" ? loadMemoryLibrary({ silent: true }) : Promise.resolve(),
    ]);
    if (typeof renderSidebar === "function") renderSidebar();
  } catch (err) {
    showToast("保存失败：" + String(err.message || err));
  } finally {
    TODAY_PULSE_STATE.submittingOmni = false;
    const submitBtn = document.querySelector("#tab-today [data-home-action='omni-submit']");
    if (submitBtn) {
      submitBtn.disabled = false;
      submitBtn.textContent = "记住";
    }
  }
}

async function submitHomeRowAnnotation(rowKey) {
  const rows = _collectHomeRecentRows();
  const row = rows.find((r) => r.rowKey === rowKey);
  if (!row || TODAY_PULSE_STATE.busyRowKey) return;
  const tabEl = document.getElementById("tab-today");
  const editInputs = tabEl ? Array.from(tabEl.querySelectorAll("[data-home-edit-key]")) : [];
  const inputEl = editInputs.find((n) => n.getAttribute("data-home-edit-key") === rowKey) || null;
  const note = String(inputEl ? inputEl.value : TODAY_PULSE_STATE.editDraft).trim();
  if (!note) {
    showToast("请输入批注内容");
    if (inputEl) inputEl.focus();
    return;
  }
  TODAY_PULSE_STATE.busyRowKey = rowKey;
  renderHomeLearnedSlot();
  try {
    if (row.source === "diff") {
      const res = await fetch(`/api/v1/feed/memory-diffs/${encodeURIComponent(row.diffId)}/annotate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ annotation: note }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "保存失败");
    } else {
      const mergedBody = row.body ? `${row.body}\n\n[批注] ${note}` : note;
      const res = await fetch("/api/timeline/memory/annotate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          artifact_type: row.artifactType || "memory",
          target_id: row.memoryId,
          body: mergedBody,
          note,
          trust_level: "user_direct",
          needs_review: false,
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "保存失败");
    }
    TODAY_PULSE_STATE.editingRowKey = "";
    TODAY_PULSE_STATE.editDraft = "";
    showToast("已保存批注");
    await Promise.all([loadFeedMemoryDiffs(true), loadTodayPulse(true)]);
  } catch (err) {
    showToast("保存失败：" + String(err.message || err));
  } finally {
    TODAY_PULSE_STATE.busyRowKey = "";
    renderHomeLearnedSlot();
  }
}

async function forgetHomeRow(rowKey) {
  const rows = _collectHomeRecentRows();
  const row = rows.find((r) => r.rowKey === rowKey);
  if (!row || TODAY_PULSE_STATE.busyRowKey) return;
  TODAY_PULSE_STATE.busyRowKey = rowKey;
  renderHomeLearnedSlot();
  try {
    if (row.source === "diff") {
      const res = await fetch(`/api/v1/feed/memory-diffs/${encodeURIComponent(row.diffId)}/revert`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "操作失败");
    } else {
      const res = await fetch("/api/timeline/memory/feedback", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          artifact_type: row.artifactType || "memory",
          target_id: row.memoryId,
          verdict: "noise",
          note: "",
          apply_action: true,
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "操作失败");
    }
    if (TODAY_PULSE_STATE.expandedRowKey === rowKey) TODAY_PULSE_STATE.expandedRowKey = "";
    if (TODAY_PULSE_STATE.editingRowKey === rowKey) {
      TODAY_PULSE_STATE.editingRowKey = "";
      TODAY_PULSE_STATE.editDraft = "";
    }
    showToast("已忘掉");
    await Promise.all([
      loadFeedMemoryDiffs(true),
      loadTodayPulse(true),
      typeof loadMemoryLibrary === "function" ? loadMemoryLibrary({ silent: true }) : Promise.resolve(),
    ]);
    if (typeof renderSidebar === "function") renderSidebar();
  } catch (err) {
    showToast("操作失败：" + String(err.message || err));
  } finally {
    TODAY_PULSE_STATE.busyRowKey = "";
    renderHomeLearnedSlot();
  }
}

// ==================== Context ↔ Agent Connect Hub Shared State & Today Topology Strip (REC-213) ====================
const CONNECT_HUB_STATE = {
  loaded: false,
  loading: false,
  overview: null,
  tab: "local",
  installingAll: false,
  remoteBusy: false,
  tunnelMode: "cloudflared",
  tunnelModeDirty: false,
  customPublicUrl: "",
  customTokenLabel: "",
  customTokenScopes: {
    "memories:read": true,
    "knowledge:read": true,
    "memories:write": false,
  },
  mintingPresetId: "",
  revokingGrantId: "",
  lastMintedToken: null,
  briefTarget: "instinct",
  briefPreset: "compact",
  briefProject: "",
  briefLoading: false,
  briefResult: null,
};

async function loadConnectOverview(force) {
  if (CONNECT_HUB_STATE.loading) return CONNECT_HUB_STATE.overview;
  if (CONNECT_HUB_STATE.loaded && !force) return CONNECT_HUB_STATE.overview;
  CONNECT_HUB_STATE.loading = true;
  try {
    const res = await fetch("/api/v1/connect/overview");
    if (!res || !res.ok) return CONNECT_HUB_STATE.overview;
    const data = await res.json().catch(() => null);
    if (data && (data.ok === true || data.sources || data.local || data.remote)) {
      CONNECT_HUB_STATE.overview = data;
      CONNECT_HUB_STATE.loaded = true;
      const rem = data.remote || null;
      if (rem && !CONNECT_HUB_STATE.tunnelModeDirty) {
        if (rem.tunnel_mode && ["cloudflared", "tailscale", "custom", "none"].includes(rem.tunnel_mode)) {
          CONNECT_HUB_STATE.tunnelMode = rem.tunnel_mode;
        } else if (rem.cloudflared_available) {
          CONNECT_HUB_STATE.tunnelMode = "cloudflared";
        } else if (rem.tailscale_available) {
          CONNECT_HUB_STATE.tunnelMode = "tailscale";
        } else {
          CONNECT_HUB_STATE.tunnelMode = "none";
        }
        if (rem.tunnel_mode === "custom" && rem.public_url && !CONNECT_HUB_STATE.customPublicUrl) {
          CONNECT_HUB_STATE.customPublicUrl = String(rem.public_url);
        }
      }
      renderConnectTopologyStripSlot();
      if (data.local && data.local.paused && typeof STATE !== "undefined" && STATE.tab === "today" && document.getElementById("quickStartCard")) {
        renderToday();
      }
      if (typeof STATE !== "undefined" && STATE.tab === "agents" && typeof renderAgents === "function") {
        renderAgents();
      }
    }
  } catch (_) {
    // Non-blocking: legacy mocks or older backends gracefully fall back to STATE.channels & STATE.agents.
  } finally {
    CONNECT_HUB_STATE.loading = false;
  }
  return CONNECT_HUB_STATE.overview;
}

function _resolveConnectTopologyModel() {
  const ov = CONNECT_HUB_STATE.overview;
  const ovSources = (ov && ov.sources && typeof ov.sources === "object") ? ov.sources : null;
  const ovLocal = (ov && ov.local && typeof ov.local === "object") ? ov.local : null;
  const ovRemote = (ov && ov.remote && typeof ov.remote === "object") ? ov.remote : null;

  let sourceItems = [];
  if (ovSources && Array.isArray(ovSources.items) && ovSources.items.length) {
    sourceItems = ovSources.items.map((it) => ({
      id: String(it.id || ""),
      label: String(it.label || it.id || ""),
      active: Boolean(it.active),
      count: Number(it.count || 0),
    })).filter((it) => it.id && it.label);
  } else {
    const chList = ((typeof STATE !== "undefined" && STATE.channels && Array.isArray(STATE.channels.channels))
      ? STATE.channels.channels
      : []);
    chList
      .filter((c) => c && c.category !== "reserved" && c.category !== "planned" && c.source !== "vault")
      .forEach((c) => {
        const cnt = Number((c.counts && c.counts.total) || 0);
        const lbl = typeof channelDisplayName === "function" ? channelDisplayName(c) : (c.label || c.source);
        sourceItems.push({
          id: String(c.source || ""),
          label: String(lbl || c.source || ""),
          active: cnt > 0,
          count: cnt,
        });
      });
    const knSt = (typeof KN_STATE !== "undefined" && KN_STATE && KN_STATE.status) ? KN_STATE.status : null;
    const knVault = knSt && knSt.vault;
    if (knVault && knVault.configured) {
      sourceItems.push({
        id: "knowledge",
        label: "知识库",
        active: true,
        count: Number(knVault.page_count || 0),
      });
    }
  }

  const activeItems = sourceItems.filter((it) => it.active);
  const pulseSourcesCnt = Number(
    (TODAY_PULSE_STATE.data && TODAY_PULSE_STATE.data.rhythm && TODAY_PULSE_STATE.data.rhythm.active_sources_count) || 0,
  );
  const activeSourceCount = (ovSources && typeof ovSources.active_count === "number")
    ? Number(ovSources.active_count)
    : (activeItems.length || pulseSourcesCnt);

  const orderedPills = (activeItems.length ? activeItems : sourceItems).slice(0, 4);

  let connectedNames = [];
  if (ovLocal && Array.isArray(ovLocal.connected_names) && ovLocal.connected_names.length) {
    connectedNames = ovLocal.connected_names.map((n) => String(n || "").trim()).filter(Boolean);
  } else {
    const agClients = (ovLocal && Array.isArray(ovLocal.clients))
      ? ovLocal.clients
      : ((typeof STATE !== "undefined" && STATE.agents && Array.isArray(STATE.agents.clients)) ? STATE.agents.clients : []);
    connectedNames = agClients
      .filter((c) => c && c.connected)
      .map((c) => String(c.name || c.id || "").trim())
      .filter(Boolean);
  }

  const localConnectedCount = (ovLocal && typeof ovLocal.connected_count === "number")
    ? Number(ovLocal.connected_count)
    : Number((typeof STATE !== "undefined" && STATE.agents && STATE.agents.connected_count) || connectedNames.length || 0);
  const localPaused = Boolean(
    (ovLocal && ovLocal.paused)
    || (typeof STATE !== "undefined" && STATE.agents && STATE.agents.paused),
  );

  const remoteRunning = Boolean(ovRemote && ovRemote.running);
  const remoteActiveGrants = Number((ovRemote && ovRemote.active_grants_count) || 0);

  return {
    activeSourceCount,
    sourcePills: orderedPills,
    localConnectedCount,
    localPaused,
    connectedNames,
    remoteRunning,
    remoteActiveGrants,
  };
}

function renderConnectTopologyStripHtml() {
  if (_isQuickStartVisible()) return "";
  const m = _resolveConnectTopologyModel();
  const extraSources = Math.max(0, m.activeSourceCount - m.sourcePills.length);
  const sourcePillsHtml = m.sourcePills.length
    ? m.sourcePills.map((src) => `
        <button
          type="button"
          class="chub-src-pill ${src.active ? "is-active" : ""}"
          data-home-action="chub-jump-source"
          data-source-id="${esc(src.id)}"
          title="查看 ${esc(src.label)}"
        >${esc(src.label)}</button>
      `).join("") + (extraSources > 0
        ? `<button type="button" class="chub-src-pill" data-home-action="chub-jump-source" data-source-id="__channels__" title="查看全部数据来源">+${fmtNum(extraSources)}</button>`
        : "")
    : `
      <button type="button" class="chub-src-pill" data-home-action="chub-jump-source" data-source-id="__channels__">数据来源</button>
      <button type="button" class="chub-src-pill" data-home-action="chub-jump-source" data-source-id="knowledge">知识库</button>
    `;

  const agentChips = [];
  if (m.localPaused) {
    agentChips.push(
      `<button type="button" class="chub-agent-chip is-paused" data-home-action="chub-open-agents" data-chub-tab="local">已暂停注入</button>`,
    );
  }
  if (m.connectedNames.length) {
    m.connectedNames.slice(0, 3).forEach((name) => {
      agentChips.push(
        `<button type="button" class="chub-agent-chip is-connected" data-home-action="chub-open-agents" data-chub-tab="local">${esc(name)}</button>`,
      );
    });
    const extraLocal = Math.max(0, Math.max(m.localConnectedCount, m.connectedNames.length) - 3);
    if (extraLocal > 0) {
      agentChips.push(
        `<button type="button" class="chub-agent-chip" data-home-action="chub-open-agents" data-chub-tab="local">+${fmtNum(extraLocal)}</button>`,
      );
    }
  } else if (m.localConnectedCount > 0) {
    agentChips.push(
      `<button type="button" class="chub-agent-chip is-connected" data-home-action="chub-open-agents" data-chub-tab="local">本机 ${fmtNum(m.localConnectedCount)} 个</button>`,
    );
  }

  if (m.remoteRunning || m.remoteActiveGrants > 0) {
    const cloudTxt = m.remoteActiveGrants > 0 ? `云端: ${fmtNum(m.remoteActiveGrants)}` : "云端在线";
    agentChips.push(
      `<button type="button" class="chub-agent-chip is-cloud" data-home-action="chub-open-agents" data-chub-tab="remote">${esc(cloudTxt)}</button>`,
    );
  }

  if (!agentChips.length) {
    agentChips.push(`<span class="chub-agent-chip is-empty">尚未接入 Agent</span>`);
  }

  return `
    <section class="chub-strip" aria-label="数据来源与 Agent 连接总览">
      <div class="chub-strip-side chub-strip-sources" style="flex-direction:column;align-items:flex-start;gap:6px;">
        <div class="chub-strip-meta">
          <span class="chub-strip-lbl">全部数据来源</span>
          <span class="chub-strip-cnt tnum">${fmtNum(m.activeSourceCount)} 个活跃来源</span>
        </div>
        <div class="chub-strip-pills" style="flex-wrap:nowrap;">${sourcePillsHtml}</div>
      </div>

      <span class="chub-strip-arrow" aria-hidden="true">→</span>

      <div class="chub-strip-side chub-strip-agents" style="flex-direction:column;align-items:flex-start;gap:6px;">
        <div class="chub-strip-meta">
          <span class="chub-strip-lbl">已连接 Agent</span>
        </div>
        <div class="chub-strip-pills" style="flex-wrap:nowrap;">${agentChips.join("")}</div>
      </div>

      <button type="button" class="md-btn md-btn--outlined md-btn--compact chub-strip-cta" data-home-action="chub-open-agents" data-chub-tab="local">+ 连接 Agent</button>
    </section>
  `;
}

function renderConnectTopologyStripSlot() {
  const host = document.getElementById("hb-connect-strip-host");
  if (!host) return;
  host.innerHTML = renderConnectTopologyStripHtml();
}

function renderToday() {
  const el = document.getElementById("tab-today");
  if (!el) return;

  const prevInput = document.getElementById("hbOmniInput");
  if (prevInput) {
    TODAY_PULSE_STATE.omniText = prevInput.value;
  }

  const html = `
    <div class="hb-shell">
      <header class="hb-head">
        <div class="hb-head-left">
          <div class="hb-date">${esc(_homeShortDate())}</div>
          <h1 class="hb-greeting">${esc(_homeGreeting())}</h1>
        </div>
        <div id="hb-header-sched-host" class="hb-head-right">${renderDreamHeaderPillHtml()}</div>
      </header>

      <div id="dream-status-host">${renderDreamStatusHtml()}</div>

      <div id="hb-pillars-host">${typeof renderMemoryPillarsBarHtml === "function" ? renderMemoryPillarsBarHtml("", { compact: false }) : ""}</div>

      <div id="hb-connect-strip-host">${renderConnectTopologyStripHtml()}</div>

      ${renderQuickStartCard()}

      <div class="hb-omni">
        <svg class="hb-omni-ic" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <path d="M12 20h9"></path>
          <path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z"></path>
        </svg>
        <input
          id="hbOmniInput"
          class="hb-omni-input"
          type="text"
          value="${esc(TODAY_PULSE_STATE.omniText)}"
          placeholder="记一条给 AI，或搜一下…"
          autocomplete="off"
          aria-label="记一条给 AI，或搜一下"
        />
        <button type="button" class="hb-omni-kbd" data-home-action="open-cmdk" title="全局搜索 (⌘K)" aria-label="全局搜索">⌘K</button>
        <button type="button" class="md-btn md-btn--filled md-btn--compact hb-omni-btn" data-home-action="omni-submit" ${TODAY_PULSE_STATE.submittingOmni ? "disabled" : ""}>${TODAY_PULSE_STATE.submittingOmni ? "记住中…" : "记住"}</button>
      </div>

      <div id="hb-bento-host">${renderHomeBentoHtml()}</div>

      <div id="hb-learned-host">${renderHomeLearnedHtml()}</div>
    </div>
  `;

  if (typeof patchInnerHtmlPreservingState === "function") {
    patchInnerHtmlPreservingState(el, html);
  } else {
    el.innerHTML = html;
  }

  _bindTodayActions(el);
  bindDreamStatusEvents(el);
  if (!TODAY_PULSE_STATE.loaded) {
    loadTodayPulse(false);
  }
  if (!DREAM_CTRL_STATE.loaded) {
    loadDreamControlStatus(false);
  }
  if (!DREAM_CTRL_STATE.lifecycle) {
    loadDreamLifecycle(false);
  }
  if (!FEED_DIFF_STATE.loaded) {
    loadFeedMemoryDiffs(false);
  }
  if (!CONNECT_HUB_STATE.loaded) {
    loadConnectOverview(false);
  }
  if (typeof loadKnowledgeStatusBadge === "function" && (!KN_STATE || !KN_STATE.status)) {
    loadKnowledgeStatusBadge();
  }
}

function _bindTodayActions(host) {
  if (!host || host.dataset.tlBound === "1") return;
  host.dataset.tlBound = "1";

  host.addEventListener("input", (ev) => {
    const t = ev.target;
    if (!(t instanceof Element)) return;
    if (t.id === "hbOmniInput") {
      TODAY_PULSE_STATE.omniText = t.value;
    } else if (t.hasAttribute("data-home-edit-key")) {
      TODAY_PULSE_STATE.editDraft = t.value;
    }
  });

  host.addEventListener("keydown", (ev) => {
    const t = ev.target;
    if (!(t instanceof Element)) return;
    if (ev.isComposing || ev.keyCode === 229) return;
    if (t.id === "hbOmniInput" && ev.key === "Enter") {
      ev.preventDefault();
      submitHomeOmniCapture();
    } else if (t.hasAttribute("data-home-edit-key")) {
      const rk = t.getAttribute("data-home-edit-key") || "";
      if (ev.key === "Enter") {
        ev.preventDefault();
        submitHomeRowAnnotation(rk);
      } else if (ev.key === "Escape") {
        ev.preventDefault();
        TODAY_PULSE_STATE.editingRowKey = "";
        TODAY_PULSE_STATE.editDraft = "";
        renderHomeLearnedSlot();
      }
    }
  });

  host.addEventListener("click", (ev) => {
    const pillarBtn = ev.target instanceof Element ? ev.target.closest("[data-pillar-jump]") : null;
    if (pillarBtn && host.contains(pillarBtn)) {
      if (typeof _knOpenPillar === "function") {
        _knOpenPillar(pillarBtn.dataset.pillarJump || "knowledge");
      }
      return;
    }
    const homeBtn = ev.target instanceof Element ? ev.target.closest("[data-home-action]") : null;
    if (homeBtn && host.contains(homeBtn)) {
      const hAct = homeBtn.dataset.homeAction;
      if (hAct === "omni-submit") {
        submitHomeOmniCapture();
      } else if (hAct === "open-cmdk") {
        if (typeof openCmdK === "function") openCmdK();
      } else if (hAct === "open-all-memories") {
        switchTab("memory");
      } else if (hAct === "open-memory") {
        const mid = homeBtn.dataset.id || "";
        const mkind = homeBtn.dataset.kind || "memory";
        const mtitle = homeBtn.dataset.title || "";
        if (mid && typeof navigateToMemoryItem === "function") {
          navigateToMemoryItem(mid, mkind);
        } else if (mid && typeof navigateToMemoryFocus === "function") {
          navigateToMemoryFocus(mid, mkind, mtitle);
        } else {
          switchTab("memory");
        }
      } else if (hAct === "ack-all-diffs") {
        ackAllHomeDiffs();
      } else if (hAct === "undo-ack-diffs") {
        undoAckHomeDiffs();
      } else if (hAct === "toggle-reviewed-peek") {
        TODAY_PULSE_STATE.showReviewedPeek = !TODAY_PULSE_STATE.showReviewedPeek;
        renderHomeLearnedSlot();
      } else if (hAct === "next-echo") {
        const echoes = Array.isArray(TODAY_PULSE_STATE.data && TODAY_PULSE_STATE.data.echoes)
          ? TODAY_PULSE_STATE.data.echoes
          : [];
        if (echoes.length > 1) {
          TODAY_PULSE_STATE.echoIdx = (TODAY_PULSE_STATE.echoIdx + 1) % echoes.length;
          renderHomeBentoSlot();
        }
      } else if (hAct === "copy-echo") {
        const echoes = Array.isArray(TODAY_PULSE_STATE.data && TODAY_PULSE_STATE.data.echoes)
          ? TODAY_PULSE_STATE.data.echoes
          : [];
        const echo = echoes.length ? echoes[TODAY_PULSE_STATE.echoIdx % echoes.length] : null;
        const txt = echo ? String(echo.body || echo.title || "").trim() : "";
        if (txt) {
          if (typeof copyTextVal === "function") {
            copyTextVal(txt, "已复制");
          } else if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
            navigator.clipboard.writeText(txt).then(() => showToast("已复制")).catch(() => {});
          }
        }
      } else if (hAct === "toggle-row") {
        const rk = homeBtn.dataset.rowKey || "";
        if (TODAY_PULSE_STATE.expandedRowKey === rk) {
          TODAY_PULSE_STATE.expandedRowKey = "";
          if (TODAY_PULSE_STATE.editingRowKey === rk) {
            TODAY_PULSE_STATE.editingRowKey = "";
            TODAY_PULSE_STATE.editDraft = "";
          }
        } else {
          TODAY_PULSE_STATE.expandedRowKey = rk;
        }
        renderHomeLearnedSlot();
      } else if (hAct === "start-edit") {
        const rk = homeBtn.dataset.rowKey || "";
        const row = _collectHomeRecentRows().find((r) => r.rowKey === rk);
        TODAY_PULSE_STATE.expandedRowKey = rk;
        TODAY_PULSE_STATE.editingRowKey = rk;
        TODAY_PULSE_STATE.editDraft = (row && row.note) || "";
        renderHomeLearnedSlot();
        const inp = host.querySelector("[data-home-edit-key]");
        if (inp && typeof inp.focus === "function") inp.focus();
      } else if (hAct === "cancel-edit") {
        TODAY_PULSE_STATE.editingRowKey = "";
        TODAY_PULSE_STATE.editDraft = "";
        renderHomeLearnedSlot();
      } else if (hAct === "save-edit") {
        submitHomeRowAnnotation(homeBtn.dataset.rowKey || "");
      } else if (hAct === "forget-row") {
        forgetHomeRow(homeBtn.dataset.rowKey || "");
      } else if (hAct === "chub-jump-source") {
        const srcId = homeBtn.dataset.sourceId || "";
        if (srcId === "knowledge" || srcId === "knowledge_vault") {
          switchTab("knowledge");
        } else if (srcId === "vault" || srcId === "vault_t1") {
          switchTab("vault");
        } else if (srcId === "__channels__" || !srcId) {
          switchTab("channels");
        } else {
          switchTab("channels", srcId);
        }
      } else if (hAct === "chub-open-agents") {
        const targetTab = homeBtn.dataset.chubTab || "";
        if (targetTab && ["local", "remote", "portable"].includes(targetTab)) {
          CONNECT_HUB_STATE.tab = targetTab;
        }
        switchTab("agents");
      }
      return;
    }

    const btn = ev.target instanceof Element ? ev.target.closest("[data-tl-action]") : null;
    if (!btn || !host.contains(btn)) return;
    const act = btn.dataset.tlAction;
    if (act === "qs-install") {
      quickStartInstallAgent(btn.dataset.clientId || "", btn.dataset.clientName || "");
    } else if (act === "qs-report") {
      const errMsg = (STATE.agentsTest && STATE.agentsTest.handshake && STATE.agentsTest.handshake.error) || "未知错误";
      openFeedbackModal({ category: "bug", prefill: "新手引导 MCP 握手异常：" + errMsg });
    } else if (act === "qs-copy-prompt") {
      copyQuickStartPrompt();
    } else if (act === "qs-test-handshake") {
      runAgentHandshakeTest();
    } else if (act === "qs-dismiss") {
      dismissQuickStart();
    } else if (act === "qs-open-agents") {
      switchTab("agents");
    } else if (act === "qs-open-channel") {
      switchTab("channels", btn.dataset.channel || "");
    } else if (act === "qs-open-market") {
      STATE.pluginsSub = "market";
      switchTab("plugins");
      if (typeof renderPlugins === "function") renderPlugins();
    } else if (act === "toggle-quick-form") {
      STATE.showQuickMemoryForm = !STATE.showQuickMemoryForm;
      renderToday();
    } else if (act === "close-quick-form") {
      STATE.showQuickMemoryForm = false;
      renderToday();
    } else if (act === "set-qm-type") {
      STATE.quickMemoryType = btn.dataset.type || "preference";
      renderToday();
    } else if (act === "create-quick-memory") {
      createQuickMemory();
    } else if (act === "set-range") {
      setTimelineRange(btn.dataset.range || "today");
    } else if (act === "set-kind") {
      setTimelineKind(btn.dataset.kind || "all");
    } else if (act === "set-privacy") {
      setTimelinePrivacy(btn.dataset.privacy || "all");
    } else if (act === "toggle-dismissed") {
      toggleTimelineIncludeDismissed();
    } else if (act === "toggle-evergreen") {
      STATE.showEvergreenInToday = !STATE.showEvergreenInToday;
      renderToday();
    } else if (act === "toggle-card") {
      toggleTimelineCard(btn.dataset.id || "");
    } else if (act === "toggle-panel") {
      toggleCardPanel(btn.dataset.id || "", btn.dataset.panel || "");
    } else if (act === "select-fb") {
      selectFeedbackChoice(btn.dataset.id || "", btn.dataset.choice || "");
    } else if (act === "submit-fb") {
      const hasNote = Object.prototype.hasOwnProperty.call(btn.dataset, "note");
      submitTimelineFeedback(
        btn.dataset.id || "",
        btn.dataset.artifactType || "",
        btn.dataset.choice || "",
        hasNote ? btn.dataset.note : undefined,
        btn.dataset.jumpEdit === "1",
      );
    } else if (act === "save-edit") {
      saveCardAnnotation(btn.dataset.id || "", btn.dataset.artifactType || "");
    } else if (act === "promote-submit") {
      promoteEpisodeSubmit(btn.dataset.id || "");
    } else if (act === "restore-item") {
      restoreTimelineItem(btn.dataset.id || "", btn.dataset.artifactType || "");
    } else if (act === "toggle-privacy") {
      quickTogglePrivacy(btn.dataset.id || "", btn.dataset.artifactType || "", btn.dataset.privacy || "local_only");
    } else if (act === "open-channel") {
      switchTab("channels", btn.dataset.channel || "");
    }
  });
}

