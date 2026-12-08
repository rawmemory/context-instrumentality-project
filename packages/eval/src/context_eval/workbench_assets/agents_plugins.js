// ==================== Connect Agents Studio (4-Layer Setup: Compact MCP + Always-On Rule + Skills + SessionStart Hook) ====================
async function loadAgents() {
  try {
    STATE.agents = await fetch("/api/agents/status").then(r => r.json());
    renderAgents();
    if (STATE.tab === "today" && typeof renderToday === "function") renderToday();
    renderSidebar();
  } catch (err) {
    console.error(err);
  }
}

async function installAgentClient(clientId, name) {
  try {
    const res = await fetch("/api/agents/install", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        client_id: clientId,
        profile: "compact",
        install_rule: true,
        install_skills: true,
        install_hook: true,
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "接入失败");
    await loadAgents();
    const layers = (data.installed_layers || ["mcp"]).join(" + ");
    showToast(`已为 ${name} 写入接入层：${layers}（原文件已自动备份）`);
  } catch (err) {
    showToast("接入失败：" + String(err.message || err));
  }
}

async function uninstallAgentClient(clientId, name) {
  try {
    const res = await fetch("/api/agents/uninstall", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ client_id: clientId }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "断开失败");
    await loadAgents();
    showToast(`已从 ${name} 清理 Raw Memory MCP、规则、Skills 与启动 Hook`);
  } catch (err) {
    showToast("断开失败：" + String(err.message || err));
  }
}

async function runAgentDreamReindex() {
  try {
    const res = await fetch("/api/agents/dream/reindex", { method: "POST" });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "重建失败");
    await loadAgents();
    const lines = (data.dream_status && data.dream_status.memory_index_lines) || 0;
    showToast(`已重建快速记忆目录（当前 ${lines} / 200 行）`);
  } catch (err) {
    showToast("重建失败：" + String(err.message || err));
  }
}

async function runAgentHandshakeTest() {
  const inp = document.getElementById("agentPreviewQuery");
  if (inp) STATE.agentsPreviewQuery = inp.value;
  STATE.agentsTesting = true;
  renderAgents();
  try {
    const res = await fetch("/api/agents/test", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        query: STATE.agentsPreviewQuery || "",
        project: STATE.project || null,
        include_pack: true,
        profile: "compact",
      }),
    });
    STATE.agentsTest = await res.json();
    if (STATE.agentsTest && STATE.agentsTest.ok) {
      showToast(`MCP 握手成功 · ${STATE.agentsTest.handshake.tool_count || 0} 个精简工具就绪`);
    } else {
      showToast("MCP 握手异常，请查看下方错误详情");
    }
  } catch (err) {
    showToast("测试失败：" + String(err.message || err));
  } finally {
    STATE.agentsTesting = false;
    renderAgents();
    if (STATE.tab === "today" && typeof renderToday === "function") renderToday();
  }
}

async function copyAgentSnippet(kind) {
  const ag = STATE.agents || {};
  const map = {
    json: ag.universal_json || "",
    toml: ag.codex_toml || "",
    rule: ag.always_on_rule || "",
    dream: ag.dream_prompt || "",
    prompt: ag.curator_prompt || "",
  };
  const labelMap = {
    json: "已复制精简 MCP JSON 配置",
    toml: "已复制 Codex TOML 配置",
    rule: "已复制静态常驻规则（Always-On Rule）",
    dream: "已复制记忆整理指令，可直接粘贴给 AI 执行",
    prompt: "已复制记忆策展 Prompt",
  };
  const text = map[kind] || "";
  if (!text) return;
  try {
    await navigator.clipboard.writeText(text);
    showToast(labelMap[kind] || "已复制到剪贴板");
  } catch (_) {
    showToast("浏览器限制剪贴板权限，请手动选中上方内容复制");
  }
}

function _humanizeDreamReasons(reasons, newPending) {
  const out = [];
  for (const raw of Array.isArray(reasons) ? reasons : []) {
    let txt = String(raw || "").trim();
    if (!txt) continue;
    if (/巩固阈值|待整理情景/.test(txt)) {
      txt = newPending > 0 ? `有 ${fmtNum(newPending)} 段新对话待整理` : "有新对话待整理";
    } else {
      txt = txt
        .replace(/MEMORY\.md/gi, "快速记忆目录")
        .replace(new RegExp("auto" + "dream", "gi"), "自动整理");
    }
    if (txt && !out.includes(txt)) out.push(txt);
  }
  return out;
}

function _renderClientDetailBlock(c) {
  const layers = c.layers || {};
  const items = [];
  if (c.connected) {
    items.push(c.up_to_date === false
      ? `<span class="chip amber">记忆连接 · 可更新</span>`
      : `<span class="chip ok">记忆连接 · 正常</span>`);
  }
  if (layers.rule && layers.rule.supported) {
    items.push(layers.rule.installed
      ? (layers.rule.up_to_date === false ? `<span class="chip amber">常驻规则 · 可更新</span>` : `<span class="chip ok">常驻规则</span>`)
      : `<span class="chip">未启用规则</span>`);
  }
  if (layers.skills && layers.skills.supported) {
    const installedNames = Array.isArray(layers.skills.installed_names) ? layers.skills.installed_names : [];
    const expectedCnt = Number(layers.skills.expected_count || installedNames.length || 3);
    const isUpToDate = layers.skills.installed && layers.skills.up_to_date !== false;
    if (isUpToDate) {
      items.push(`<span class="chip ok">快捷技能 (${installedNames.length || expectedCnt})</span>`);
    } else if (installedNames.length > 0) {
      items.push(`<span class="chip amber">快捷技能 ${installedNames.length}/${expectedCnt}</span>`);
    } else {
      items.push(`<span class="chip">未启用快捷技能</span>`);
    }
  }
  if (layers.hook && layers.hook.supported) {
    items.push(layers.hook.installed
      ? (layers.hook.up_to_date === false ? `<span class="chip amber">开场摘要 · 可更新</span>` : `<span class="chip ok">开场摘要</span>`)
      : `<span class="chip">未启用开场摘要</span>`);
  }
  const pathHtml = c.config_path
    ? `<div class="ag-client-path mono" title="${esc(c.config_path)}">${esc(c.config_path)}</div>`
    : "";
  return `
    <div class="ag-client-detail">
      ${items.length ? `<div class="ag-client-chips">${items.join("")}</div>` : ""}
      ${pathHtml}
    </div>
  `;
}

function _needsClientUpgrade(c) {
  if (!c.connected) return false;
  if (!c.up_to_date) return true;
  const l = c.layers || {};
  if (l.rule && l.rule.supported && !l.rule.up_to_date) return true;
  if (l.skills && l.skills.supported && (!l.skills.installed || l.skills.up_to_date === false)) return true;
  if (l.hook && l.hook.supported && !l.hook.up_to_date) return true;
  return false;
}

const _AG_HOW_STORAGE_KEY = "rm_agents_how_collapsed";

function _isAgentsHowCollapsed(connectedCount) {
  if (typeof STATE.agentsHowCollapsed === "boolean") return STATE.agentsHowCollapsed;
  try {
    const stored = localStorage.getItem(_AG_HOW_STORAGE_KEY);
    if (stored === "1") {
      STATE.agentsHowCollapsed = true;
      return true;
    }
    if (stored === "0") {
      STATE.agentsHowCollapsed = false;
      return false;
    }
  } catch (_) {}
  return Number(connectedCount || 0) > 0;
}

function _setAgentsHowCollapsed(collapsed) {
  STATE.agentsHowCollapsed = Boolean(collapsed);
  try {
    localStorage.setItem(_AG_HOW_STORAGE_KEY, STATE.agentsHowCollapsed ? "1" : "0");
  } catch (_) {}
}

function _bindAgentsEvents(host) {
  if (!host || host.dataset.agBound === "1") return;
  host.dataset.agBound = "1";
  host.addEventListener("click", (ev) => {
    const btn = ev.target instanceof Element ? ev.target.closest("[data-ag-action]") : null;
    if (!btn || !host.contains(btn)) return;
    const act = btn.dataset.agAction;
    if (act === "toggle-how") {
      const connCnt = Number((STATE.agents && STATE.agents.connected_count) || 0);
      _setAgentsHowCollapsed(!_isAgentsHowCollapsed(connCnt));
      renderAgents();
    } else if (act === "toggle-client-detail") {
      const cid = btn.dataset.clientId || "";
      if (!cid) return;
      if (!STATE.agentsClientDetailOpen) STATE.agentsClientDetailOpen = {};
      STATE.agentsClientDetailOpen[cid] = !STATE.agentsClientDetailOpen[cid];
      renderAgents();
    } else if (act === "run-handshake") {
      runAgentHandshakeTest();
    } else if (act === "report-handshake") {
      const errMsg = (STATE.agentsTest && STATE.agentsTest.handshake && STATE.agentsTest.handshake.error) || "未知错误";
      openFeedbackModal({ category: "bug", prefill: "MCP 握手测试失败：" + errMsg });
    } else if (act === "dream-reindex") {
      runAgentDreamReindex();
    } else if (act === "copy-snippet") {
      copyAgentSnippet(btn.dataset.kind || "json");
    } else if (act === "set-snippet-tab") {
      STATE.agentsSnippetTab = btn.dataset.tab || "json";
      renderAgents();
    } else if (act === "install-client") {
      installAgentClient(btn.dataset.clientId || "", btn.dataset.clientName || "");
    } else if (act === "uninstall-client") {
      uninstallAgentClient(btn.dataset.clientId || "", btn.dataset.clientName || "");
    }
  });
  host.addEventListener("keydown", (ev) => {
    const t = ev.target;
    if (t instanceof Element && t.id === "agentPreviewQuery" && ev.key === "Enter") {
      ev.preventDefault();
      runAgentHandshakeTest();
    }
  });
}

function renderAgents() {
  const el = document.getElementById("tab-agents");
  if (!el) return;
  _bindAgentsEvents(el);
  const ag = STATE.agents;
  if (!ag) {
    el.innerHTML = `<div class="empty md-surface-card">正在扫描本机 AI Agent 客户端与四层记忆接入状态…</div>`;
    return;
  }
  const vis = ag.visibility || {};
  const dream = ag.dream_status || {};
  const clients = ag.clients || [];
  const tools = ag.tools || [];
  const readTools = tools.filter(t => t.group === "read");
  const curateTools = tools.filter(t => t.group === "curate");
  const testRes = STATE.agentsTest;
  const hs = (testRes && testRes.handshake) || null;
  const packPrev = (testRes && testRes.pack_preview) || null;
  const pack = (packPrev && packPrev.pack) || null;
  const hotPreview = (packPrev && packPrev.hot_index_preview) || "";

  const snippetTab = STATE.agentsSnippetTab || "json";
  const snippetMap = {
    json: ag.universal_json || "",
    toml: ag.codex_toml || "",
    rule: ag.always_on_rule || "",
    dream: ag.dream_prompt || "",
    prompt: ag.curator_prompt || "",
  };
  const snippetText = snippetMap[snippetTab] || "";

  const dreamReasons = dream.reasons || [];
  const dupCount = (dream.duplicate_memory_candidates || []).length;
  const relCount = (dream.stale_relative_time_memories || []).length;
  const mdLines = dream.memory_index_lines || 0;
  const mdMax = dream.memory_index_max_lines || 200;
  const hasLastDream = Boolean(dream.last_consolidated_at_ms);
  const newPending = dream.new_pending_episodes !== undefined
    ? Number(dream.new_pending_episodes || 0)
    : Number(dream.pending_episodes || 0);
  const histPending = dream.historical_pending_episodes !== undefined
    ? Number(dream.historical_pending_episodes || 0)
    : Math.max(0, Number(dream.pending_episodes || 0) - newPending);
  const hoursSinceDream = dream.hours_since_last_consolidation;
  let lastDreamLabel = "";
  if (hasLastDream && typeof hoursSinceDream === "number" && Number.isFinite(hoursSinceDream)) {
    if (hoursSinceDream < 0.1) lastDreamLabel = "刚刚";
    else if (hoursSinceDream < 1) lastDreamLabel = `${Math.max(1, Math.round(hoursSinceDream * 60))} 分钟前`;
    else if (hoursSinceDream < 48) lastDreamLabel = `${hoursSinceDream.toFixed(1).replace(/\.0$/, "")} 小时前`;
    else lastDreamLabel = `${Math.floor(hoursSinceDream / 24)} 天前`;
  }

  const testResultHtml = hs ? `
    <div style="margin-top:12px;display:flex;flex-direction:column;gap:10px;">
      <div class="mem-fb-note ${hs.ok ? "ok" : "bad"}" style="margin-top:0;">
        <strong>${hs.ok ? "✓ MCP 协议握手通过" : "✕ MCP 握手失败"}</strong>
        <span>· ${esc(hs.server_name || "Raw Memory")} (${esc(hs.profile || "compact")})</span>
        ${hs.ok
          ? `<span>· ${fmtNum(hs.tool_count || 0)} 个工具 · ${fmtNum(hs.resource_count || 0)} 个资源 · ${hs.latency_ms} ms</span>`
          : `<span>· ${esc(hs.error || "")}</span> <button type="button" class="md-btn md-btn--outlined md-btn--compact" style="margin-left:auto;" data-ag-action="report-handshake">一键上报此错误</button>`}
      </div>
      ${pack ? `
        <div class="ap-sub-block">
          <div style="font-size:12px;font-weight:650;margin-bottom:6px;display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap;">
            <span>Agent 实时收到的上下文包（≤1000 tokens · 已自动过滤仅本机内容）</span>
            <span class="mono" style="font-size:11px;color:var(--muted);">决策 ${(pack.active_decisions || []).length} · 记忆 ${(pack.memories || []).length} · 情景 ${(pack.episodes || []).length}</span>
          </div>
          ${(pack.active_decisions || []).slice(0, 3).map(d => `
            <div style="font-size:12px;padding:5px 0;border-top:1px solid var(--md-sys-color-outline-variant);">
              <span class="kind-pill indigo" style="margin-right:6px;">决策</span><strong>${esc(d.topic || "")}</strong>：${esc((d.statement || "").slice(0, 140))}
            </div>
          `).join("")}
          ${(pack.memories || []).slice(0, 4).map(m => `
            <div style="font-size:12px;padding:5px 0;border-top:1px solid var(--md-sys-color-outline-variant);">
              <span class="kind-pill amber" style="margin-right:6px;">${esc(m.kind || "记忆")}</span><strong>${esc(m.title || "")}</strong>：${esc((m.body || "").slice(0, 140))}
            </div>
          `).join("")}
          ${!(pack.active_decisions || []).length && !(pack.memories || []).length ? `<div style="font-size:12px;color:var(--muted);">当前时间窗口内暂无放行的活跃决策或记忆，可在「今天」时间流点击放行或录入。</div>` : ""}
        </div>
      ` : ""}
      ${hotPreview ? `
        <div class="ap-sub-block">
          <div style="font-size:12px;font-weight:650;margin-bottom:6px;display:flex;justify-content:space-between;gap:8px;">
            <span>快速记忆目录预览</span>
            <span class="mono" style="font-size:11px;color:var(--muted);">${fmtNum(packPrev.hot_index_lines || 0)} / 200 行</span>
          </div>
          <pre class="code-pre" style="max-height:180px;overflow:auto;">${esc(hotPreview)}</pre>
        </div>
      ` : ""}
    </div>
  ` : "";

  const connectedCount = Number(ag.connected_count || 0);
  const howCollapsed = _isAgentsHowCollapsed(connectedCount);
  const dreamReasonLabels = _humanizeDreamReasons(dreamReasons, newPending);
  const detailOpenMap = STATE.agentsClientDetailOpen || {};
  const howCardHtml = `
    <section class="md-surface-card ap-card ag-how-card ${howCollapsed ? "is-collapsed" : ""}" aria-label="AI 如何按需使用你的记忆">
      <div class="ag-how-head">
        <div class="ag-how-title-wrap">
          <span class="ag-how-title">AI 如何按需使用你的记忆</span>
          <span class="ag-how-sub">不塞爆上下文，仅按需读取并严守私密边界</span>
        </div>
        <button type="button" class="ag-how-toggle" data-ag-action="toggle-how" aria-expanded="${howCollapsed ? "false" : "true"}">
          ${howCollapsed ? "展开 ▾" : "收起 ▴"}
        </button>
      </div>
      ${howCollapsed ? "" : `
        <div class="ag-how-grid">
          <div class="ag-how-step">
            <div class="ag-how-step-head">
              <span class="ag-how-num" aria-hidden="true">1</span>
              <span class="ag-how-step-title">开场先带轻量目录</span>
            </div>
            <div class="ag-how-step-desc">新开对话时只自动带上常驻原则和近期摘要目录，不会把十几万条原始记录全塞给 AI。</div>
          </div>
          <div class="ag-how-step">
            <div class="ag-how-step-head">
              <span class="ag-how-num" aria-hidden="true">2</span>
              <span class="ag-how-step-title">聊到相关再按需深查</span>
            </div>
            <div class="ag-how-step-desc">提到过去的项目、偏好或原话时，AI 会自动检索对应记忆，需要精确措辞时再调出原始出处。</div>
          </div>
          <div class="ag-how-step">
            <div class="ag-how-step-head">
              <span class="ag-how-num" aria-hidden="true">3</span>
              <span class="ag-how-step-title">边聊边记，严守私密边界</span>
            </div>
            <div class="ag-how-step-desc">对话里说一句「记住这个」即可即时沉淀；标为「仅本机」的内容绝不传给 AI，敏感凭据仅在授权后盲用。</div>
          </div>
        </div>
      `}
    </section>
  `;

  el.innerHTML = `
    <div class="tl-head">
      <div>
        <h1 class="tl-title">接入 Agent</h1>
        <div class="tl-sub">把本地记忆和资料库接到常用 AI 客户端，私密数据始终留在你的电脑。</div>
      </div>
      <div class="tl-head-actions">
        <button type="button" class="md-btn md-btn--filled md-btn--compact" ${STATE.agentsTesting ? "disabled" : ""} data-ag-action="run-handshake">
          ${STATE.agentsTesting ? "测试中…" : "测试连接"}
        </button>
      </div>
    </div>

    ${howCardHtml}

    <div class="agent-stat-grid">
      <div class="agent-stat">
        <div class="agent-stat-num">${fmtNum(vis.decisions_shareable || 0)}</div>
        <div class="agent-stat-lbl">生效决策</div>
      </div>
      <div class="agent-stat">
        <div class="agent-stat-num">${fmtNum(vis.memories_shareable || 0)}</div>
        <div class="agent-stat-lbl">生效记忆</div>
      </div>
      <div class="agent-stat">
        <div class="agent-stat-num">${fmtNum(vis.raw_shareable || 0)}</div>
        <div class="agent-stat-lbl">共享记录</div>
      </div>
      <div class="agent-stat">
        <div class="agent-stat-num">${fmtNum(vis.raw_local_only || 0)}</div>
        <div class="agent-stat-lbl">仅本机私密</div>
      </div>
    </div>

    <section class="md-surface-card ap-card">
      <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;">
        <div>
          <div style="font-size:13.5px;font-weight:650;display:flex;align-items:center;gap:8px;">
            <span>记忆整理状态</span>
            <span class="chip ${dream.due ? "amber" : "ok"}">${dream.due ? "建议整理" : "✓ 正常"}</span>
          </div>
          <div style="font-size:11.5px;color:var(--muted);margin-top:3px;">
            快速记忆目录 <strong>${fmtNum(mdLines)} / ${fmtNum(mdMax)}</strong> 行 · ${hasLastDream ? "新增待整理" : "待整理"} <strong>${fmtNum(newPending)}</strong> 条${histPending ? ` · 历史未整理 <strong>${fmtNum(histPending)}</strong> 条` : ""}${lastDreamLabel ? ` · 上次整理 ${esc(lastDreamLabel)}` : ""}${dupCount ? ` · 重复候选 <strong>${fmtNum(dupCount)}</strong>` : ""}${relCount ? ` · 相对时间 <strong>${fmtNum(relCount)}</strong>` : ""}
          </div>
          ${dreamReasonLabels.length ? `<div style="font-size:11.5px;color:var(--amber);margin-top:4px;">${dreamReasonLabels.map(r => esc(r)).join(" · ")}</div>` : ""}
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;">
          <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-ag-action="dream-reindex">刷新目录</button>
          <button type="button" class="md-btn md-btn--tonal md-btn--compact" data-ag-action="copy-snippet" data-kind="dream">复制整理指令</button>
        </div>
      </div>
    </section>

    <div class="tl-group-lbl">本机 AI 客户端（已接入 ${ag.connected_count || 0} / ${ag.installed_count || 0}）</div>
    <div class="agent-grid">
      ${clients.map(c => {
        const needsUp = _needsClientUpgrade(c);
        const isDetailOpen = Boolean(detailOpenMap[c.id]);
        const stPill = c.connected
          ? (!needsUp ? `<span class="chip ok">已接入</span>` : `<span class="chip amber">可升级</span>`)
          : `<span class="chip"${c.installed ? "" : ' style="opacity:.68;"'}>未接入</span>`;
        const btnHtml = c.connected
          ? `
            ${needsUp ? `<button type="button" class="md-btn md-btn--tonal md-btn--compact" data-ag-action="install-client" data-client-id="${esc(c.id)}" data-client-name="${esc(c.name)}">升级配置</button>` : ""}
            <button type="button" class="md-btn md-btn--danger md-btn--compact" data-ag-action="uninstall-client" data-client-id="${esc(c.id)}" data-client-name="${esc(c.name)}">断开</button>
          `
          : `<button type="button" class="md-btn ${c.installed ? "md-btn--tonal" : "md-btn--outlined"} md-btn--compact" data-ag-action="install-client" data-client-id="${esc(c.id)}" data-client-name="${esc(c.name)}">一键接入</button>`;
        const hasDetail = Boolean(c.connected || c.config_path);
        return `
          <article class="agent-card ${c.connected ? "connected" : ""}">
            <div>
              <div class="ag-client-head">
                <div class="ag-client-title">
                  <strong style="font-size:14px;">${esc(c.name)}</strong>
                  <span style="font-size:11px;color:var(--muted);">${esc(c.vendor)}</span>
                </div>
                ${stPill}
              </div>
              <div class="ag-client-desc">${esc(c.desc || "")}</div>
              ${c.parse_error ? `<div style="font-size:11px;color:var(--red);margin-top:5px;">配置解析提示：${esc(c.parse_error)}</div>` : ""}
              ${isDetailOpen ? _renderClientDetailBlock(c) : ""}
            </div>
            <div class="ag-client-foot">
              <div class="ag-client-foot-meta">
                <span>${esc(c.restart_hint || "")}</span>
                ${hasDetail ? `<button type="button" class="ag-detail-toggle" data-ag-action="toggle-client-detail" data-client-id="${esc(c.id)}" aria-expanded="${isDetailOpen ? "true" : "false"}">${isDetailOpen ? "收起详情 ▴" : "查看详情 ▾"}</button>` : ""}
              </div>
              <div style="display:flex;gap:6px;flex:none;">${btnHtml}</div>
            </div>
          </article>
        `;
      }).join("")}
    </div>

    <div class="tl-group-lbl">连接测试与上下文预览</div>
    <section class="md-surface-card ap-card">
      <div style="font-size:11.5px;color:var(--muted);margin-bottom:8px;">验证本地 MCP 服务响应，并预览 Agent 实际收到的记忆内容</div>
      <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
        <input id="agentPreviewQuery" type="text" style="flex:1;min-width:220px;" value="${esc(STATE.agentsPreviewQuery || "")}" placeholder="可选：输入模拟提问，或留空预览近期上下文…" />
        <button type="button" class="md-btn md-btn--tonal md-btn--compact" ${STATE.agentsTesting ? "disabled" : ""} data-ag-action="run-handshake">${STATE.agentsTesting ? "测试中…" : "运行测试"}</button>
      </div>
      ${testResultHtml}
    </section>

    <div class="tl-group-lbl">手动配置片段</div>
    <section class="md-surface-card ap-card">
      <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;margin-bottom:10px;">
        <div class="md-seg" role="tablist" aria-label="配置格式">
          <button type="button" class="md-seg-btn ${snippetTab === "json" ? "on" : ""}" data-ag-action="set-snippet-tab" data-tab="json">MCP JSON</button>
          <button type="button" class="md-seg-btn ${snippetTab === "toml" ? "on" : ""}" data-ag-action="set-snippet-tab" data-tab="toml">Codex TOML</button>
          <button type="button" class="md-seg-btn ${snippetTab === "rule" ? "on" : ""}" data-ag-action="set-snippet-tab" data-tab="rule">常驻规则</button>
          <button type="button" class="md-seg-btn ${snippetTab === "dream" ? "on" : ""}" data-ag-action="set-snippet-tab" data-tab="dream">整理指令</button>
          <button type="button" class="md-seg-btn ${snippetTab === "prompt" ? "on" : ""}" data-ag-action="set-snippet-tab" data-tab="prompt">策展提示</button>
        </div>
        <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-ag-action="copy-snippet" data-kind="${esc(snippetTab)}">复制</button>
      </div>
      <pre class="code-pre">${esc(snippetText)}</pre>
    </section>

    <div class="tl-group-lbl">开放给 Agent 的工具（共 ${tools.length} 项）</div>
    <section class="md-surface-card ap-card">
      <div style="font-size:11px;font-weight:600;color:var(--muted);margin-bottom:6px;">按需读取（自动过滤仅本机数据）</div>
      <div class="tool-grid" style="margin-bottom:14px;">
        ${readTools.map(t => `<div class="tool-card"><div class="mono" style="font-size:11.5px;font-weight:600;color:var(--fg);">${esc(t.name)}</div><div style="font-size:11.5px;color:var(--fg-2);margin-top:2px;">${esc(t.desc)}</div></div>`).join("")}
      </div>
      <div style="font-size:11px;font-weight:600;color:var(--muted);margin-bottom:6px;">写入与整理</div>
      <div class="tool-grid">
        ${curateTools.map(t => `<div class="tool-card"><div class="mono" style="font-size:11.5px;font-weight:600;color:var(--fg);">${esc(t.name)}</div><div style="font-size:11.5px;color:var(--fg-2);margin-top:2px;">${esc(t.desc)}</div></div>`).join("")}
      </div>
    </section>
  `;
}

// ==================== Connector Hub & Community Marketplace (Obsidian / Magpie Style) ====================
async function loadPlugins() {
  try {
    STATE.plugins = await fetch("/api/plugins").then(r => r.json());
    renderPlugins();
    renderSidebar();
    await prefetchSubscribedRegistries(false);
  } catch (err) {
    console.error(err);
  }
}

async function prefetchSubscribedRegistries(forceRefresh) {
  const regs = ((STATE.plugins || {}).registries || []);
  if (!regs.length) return;
  if (!STATE.pluginRegistryErrors) STATE.pluginRegistryErrors = {};
  const targets = regs.filter(r => forceRefresh || !STATE.pluginRegistryCatalogs[r.url]);
  if (!targets.length) return;
  STATE.pluginCatalogLoading = true;
  if (STATE.tab === "plugins") renderPlugins();
  await Promise.allSettled(
    targets.map(async r => {
      try {
        const qs = "url=" + encodeURIComponent(r.url) + (forceRefresh ? "&refresh=true" : "");
        const res = await fetch("/api/plugins/registries/catalog?" + qs);
        const data = await res.json().catch(() => ({}));
        if (res.ok && data) {
          STATE.pluginRegistryCatalogs[r.url] = data;
          delete STATE.pluginRegistryErrors[r.url];
        } else {
          STATE.pluginRegistryErrors[r.url] = String((data && data.detail) || `HTTP ${res.status}`);
        }
      } catch (err) {
        STATE.pluginRegistryErrors[r.url] = String((err && err.message) || err || "无法连接目录源");
      }
    })
  );
  STATE.pluginCatalogLoading = false;
  if (STATE.tab === "plugins") renderPlugins();
}

function _cmpSemver(a, b) {
  const pa = String(a || "0").replace(/^v/, "").split(".").map(x => parseInt(x, 10) || 0);
  const pb = String(b || "0").replace(/^v/, "").split(".").map(x => parseInt(x, 10) || 0);
  for (let i = 0; i < Math.max(pa.length, pb.length, 3); i++) {
    const da = pa[i] || 0;
    const db = pb[i] || 0;
    if (da !== db) return da > db ? 1 : -1;
  }
  return 0;
}

function _marketCategoryFor(cp) {
  const ns = String(cp.source_namespace || "").toLowerCase();
  const ic = String(cp.icon || "").toLowerCase();
  if (["browser", "clipboard", "window", "voice", "ai_chat"].includes(ns)) return "system";
  if (ns.startsWith("notes.") || ic === "doc") return "notes";
  if (ns.startsWith("dev.") || ns.startsWith("tasks.") || ic === "code" || ic === "tasks") return "dev";
  if (ns.startsWith("calendar.") || ns.startsWith("email.") || ic === "calendar" || ic === "mail") return "schedule";
  if (ns.startsWith("im.") || ic === "chat" || (cp.ui_views || []).includes("im_threads")) return "im";
  return "other";
}

function _collectMarketplaceItems() {
  const regs = ((STATE.plugins || {}).registries || []);
  const byId = {};
  regs.forEach(r => {
    const cat = STATE.pluginRegistryCatalogs[r.url];
    if (!cat || !Array.isArray(cat.plugins)) return;
    cat.plugins.forEach(cp => {
      if (!cp || !cp.id) return;
      const existing = byId[cp.id];
      if (!existing || _cmpSemver(cp.version, existing.version) > 0) {
        byId[cp.id] = { ...cp, _registry_name: r.name || cat.name || r.url, _registry_url: r.url };
      }
    });
  });
  return Object.values(byId);
}

const _OFFICIAL_DESC_ZH = {
  browser: "无锁同步多浏览器历史、书签与搜索词（Chrome / Arc / Ego Lite / Edge / Safari / Firefox），配合 MV3 扩展可捕获网页正文与划词摘录。",
  ai_chat: "增量采集本机多款 AI 编程与对话客户端历史会话（Antigravity / Codex / Claude / Cursor 等），自动过滤回声噪点。",
  clipboard: "实时同步本机剪贴板文本、代码片段、链接与图片元信息，内置密码管理器与敏感剪贴板防火墙。",
  window: "原生 macOS 前台窗口焦点与停留时长感知，自动合并连续聚焦片段并屏蔽密码框与无痕窗口。",
  voice: "同步 Apple Watch / iPhone 伴随录音库与本地音频收件箱，支持 SenseVoice-Small 离线转写与逐句时间轴。",
};

function _collectUnifiedConnectors() {
  const allChannels = ((STATE.channels || {}).channels || []);
  const installedPlugins = ((STATE.plugins || {}).plugins || []);
  const installedById = {};
  installedPlugins.forEach(p => { installedById[p.id] = p; });
  const marketById = {};
  _collectMarketplaceItems().forEach(cp => { marketById[cp.id] = cp; });

  const out = [];

  // 1. Official built-in first-party connectors
  allChannels
    .filter(c => !c.is_plugin && c.source !== "vault" && c.category !== "reserved" && c.category !== "planned")
    .sort((a, b) => {
      const ia = CHANNEL_ORDER.indexOf(a.source);
      const ib = CHANNEL_ORDER.indexOf(b.source);
      return (ia === -1 ? 99 : ia) - (ib === -1 ? 99 : ib);
    })
    .forEach(ch => {
      out.push({
        id: `official:${ch.source}`,
        origin: "official",
        name: channelDisplayName(ch),
        version: "内置",
        author: "Raw Memory 官方",
        description: _OFFICIAL_DESC_ZH[ch.source] || ch.description || "",
        disclaimer: "",
        source_namespace: ch.source,
        icon: ch.source,
        default_privacy: ch.default_privacy || "shareable",
        installed: true,
        enabled: true,
        counts_total: (ch.counts || {}).total || 0,
        collector_name: ch.collector_name || null,
        has_update: false,
        latest_version: null,
        download_url: "",
        repository: "",
        sha256: "",
        daemon_status: {},
        actions: [],
      });
    });

  // 2. Community connectors (merged view of installed + subscribed marketplace catalogs)
  const communityIds = Array.from(new Set([...Object.keys(installedById), ...Object.keys(marketById)]));
  communityIds.forEach(pid => {
    const inst = installedById[pid] || null;
    const mkt = marketById[pid] || null;
    const base = inst || mkt;
    if (!base) return;
    const hasUpdate = Boolean(inst && mkt && _cmpSemver(mkt.version, inst.version) > 0);
    const instSha = String((inst && inst.sha256) || "").trim().toLowerCase();
    const mktSha = String((mkt && mkt.sha256) || "").trim().toLowerCase();
    const shaVerified = Boolean(inst && instSha && (!mktSha || instSha === mktSha));
    out.push({
      id: pid,
      origin: "community",
      name: (inst && inst.name) || (mkt && mkt.name) || pid,
      version: (inst && inst.version) || (mkt && mkt.version) || "0.1.0",
      latest_version: mkt ? mkt.version : null,
      author: (inst && inst.author) || (mkt && mkt.author) || "Community",
      description: (inst && inst.description) || (mkt && mkt.description) || "",
      disclaimer: (inst && inst.disclaimer) || (mkt && mkt.disclaimer) || "",
      source_namespace: (inst && inst.source_namespace) || (mkt && mkt.source_namespace) || "",
      icon: (inst && inst.icon) || (mkt && mkt.icon) || "plug",
      default_privacy: (inst && inst.default_privacy) || (mkt && mkt.default_privacy) || "local_only",
      ui_views: (inst && inst.ui_views) || (mkt && mkt.ui_views) || ["raw_stream"],
      installed: Boolean(inst),
      enabled: Boolean(inst && inst.enabled),
      counts_total: inst ? ((inst.counts || {}).total || 0) : 0,
      collector_name: null,
      has_update: hasUpdate,
      download_url: (mkt && mkt.download_url) || "",
      repository: (mkt && mkt.repository) || (inst && inst.repository) || "",
      sha256: mktSha || instSha,
      market_sha256: mktSha,
      installed_sha256: instSha,
      sha256_verified: shaVerified,
      last_run: (inst && inst.last_run && typeof inst.last_run === "object") ? inst.last_run : null,
      log_tail: (inst && inst.log_tail) || "",
      daemon_status: (inst && inst.daemon_status) || {},
      actions: (inst && inst.actions) || [],
    });
  });

  return out;
}

async function verifyPluginDirUi() {
  const dir_path = (document.getElementById("plugAuthorDir")?.value || "").trim();
  if (!dir_path) { showToast("请输入本地插件目录路径"); return; }
  showToast("正在运行静态安全扫描与临时本地 Hub 双轮幂等检验…");
  try {
    const res = await fetch("/api/plugins/verify", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ dir_path }),
    }).then(r => r.json());
    STATE.pluginVerifyResult = res;
    renderPlugins();
    showToast(res.ok ? "✓ Conformance 检验全部通过" : "检验未通过，请查看下方门禁详情");
  } catch (err) {
    showToast("检验失败：" + String(err.message || err));
  }
}

async function uploadPluginPackage(input) {
  if (!input || !input.files || !input.files.length) return;
  const file = input.files[0];
  showToast(`正在校验并安装插件包 ${file.name}…`);
  try {
    const dataUrl = await new Promise((resolve, reject) => {
      const fr = new FileReader();
      fr.onload = () => resolve(String(fr.result || ""));
      fr.onerror = () => reject(fr.error || new Error("读取文件失败"));
      fr.readAsDataURL(file);
    });
    const content_b64 = dataUrl.includes(",") ? dataUrl.split(",", 2)[1] : "";
    const res = await fetch("/api/plugins/install/upload", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ filename: file.name, content_b64 }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "安装失败");
    STATE.pluginsSub = "market";
    await reloadAll(false);
    showToast(`已安装连接器「${(data.plugin || {}).name || file.name}」`);
  } catch (err) {
    showToast("插件安装失败：" + String(err.message || err));
  } finally {
    input.value = "";
  }
}

async function installPluginFromUrl(urlOverride, expectedSha256) {
  const inp = document.getElementById("pluginInstallUrl");
  const url = (urlOverride !== undefined ? urlOverride : (inp ? inp.value : "")).trim();
  if (!url) { showToast("请输入 .rmplugin 链接、Git 仓库地址或本地插件目录"); return; }
  const digest = String(expectedSha256 || "").trim();
  const payload = digest ? { url, expected_sha256: digest } : { url };
  showToast("正在获取并校验社区连接器…");
  try {
    const res = await fetch("/api/plugins/install/url", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "安装失败");
    if (inp) inp.value = "";
    STATE.pluginsSub = "market";
    await reloadAll(false);
    showToast(`已安装连接器「${(data.plugin || {}).name || "插件"}」`);
  } catch (err) {
    showToast("安装失败：" + String(err.message || err));
  }
}

async function togglePluginEnabled(pluginId, enabled) {
  try {
    const res = await fetch(`/api/plugins/${encodeURIComponent(pluginId)}/enable`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled }),
    });
    if (!res.ok) throw new Error("更新状态失败");
    await reloadAll(false);
    showToast(enabled ? "已启用该连接器" : "已停用该连接器");
  } catch (err) {
    showToast(String(err.message || err));
  }
}

async function uninstallPlugin(pluginId, name) {
  try {
    const res = await fetch(`/api/plugins/${encodeURIComponent(pluginId)}`, { method: "DELETE" });
    if (!res.ok) throw new Error("卸载失败");
    if (STATE.tab === "channels") STATE.selectedChannel = "browser";
    await reloadAll(false);
    showToast(`已卸载连接器「${name || pluginId}」（历史本地数据已保留）`);
  } catch (err) {
    showToast(String(err.message || err));
  }
}

async function togglePluginDaemon(pluginId, start) {
  try {
    const res = await fetch(`/api/plugins/${encodeURIComponent(pluginId)}/daemon/${start ? "start" : "stop"}`, { method: "POST" });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "操作失败");
    await loadPlugins();
    await loadChannels();
    showToast(start ? `后台采集进程已启动（PID ${data.pid || "-"}）` : "后台采集进程已停止");
  } catch (err) {
    showToast("进程操作失败：" + String(err.message || err));
  }
}

function _pluginRunStatusLabel(status) {
  const s = String(status || "").trim().toLowerCase();
  if (!s || s === "ok" || s === "success") return "正常";
  if (s === "auth_required") return "需登录授权";
  if (s === "cli_missing") return "缺少本地工具";
  if (s === "permission_denied") return "缺少系统权限";
  if (s === "timeout") return "同步超时";
  if (s === "busy") return "同步进行中";
  if (s === "degraded") return "部分异常";
  return "同步异常";
}

function _renderPluginLastRunHtml(lastRun, compact) {
  if (!lastRun || typeof lastRun !== "object") return "";
  const ok = lastRun.ok !== false;
  const ts = lastRun.at_ms ? fmtTimeShort(lastRun.at_ms) : "";
  const statusLbl = _pluginRunStatusLabel(lastRun.status);
  const notes = Array.isArray(lastRun.notes)
    ? lastRun.notes.map(x => String(x || "").trim()).filter(Boolean)
    : [];
  const note = notes[0] || "";
  const created = Number(lastRun.created || 0);
  if (compact) {
    if (ok) {
      return `<div class="pl-run-meta"><span>上次同步 ${esc(ts || "刚刚")} · ${esc(statusLbl)}${created > 0 ? `（+${fmtNum(created)}）` : ""}</span></div>`;
    }
    return `<div class="pl-run-meta is-warn"><span class="chip amber">${esc(statusLbl)}</span>${note ? `<span class="pl-run-note" title="${esc(note)}">${esc(note)}</span>` : (ts ? `<span>${esc(ts)}</span>` : "")}</div>`;
  }
  if (ok) {
    return `<span class="scope-tag">上次同步 ${esc(ts || "刚刚")} · ${esc(statusLbl)}${created > 0 ? `（+${fmtNum(created)} 条）` : ""}</span>`;
  }
  return `<div class="pl-warn-strip" role="status"><strong>上次同步${ts ? `（${esc(ts)}）` : ""}：${esc(statusLbl)}</strong>${note ? `<div style="margin-top:3px;color:var(--fg-2);">${esc(note)}</div>` : ""}</div>`;
}

async function runPluginAction(pluginId, actionId, label) {
  if ((actionId === "sync" || actionId === "sync_now") && typeof hasNativeActionBridge === "function" && hasNativeActionBridge() && typeof syncCalendarViaNativeEventKit === "function") {
    const matchedPl = ((STATE.plugins || {}).plugins || []).find(p => p.id === pluginId);
    if (matchedPl && matchedPl.source_namespace === "calendar.local") {
      await syncCalendarViaNativeEventKit(pluginId, true);
      return;
    }
  }
  const actLabel = label || actionId || "同步";
  showToast(`正在执行：${actLabel}…`);
  try {
    const res = await fetch(`/api/plugins/${encodeURIComponent(pluginId)}/action/${encodeURIComponent(actionId)}`, { method: "POST" });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || data.ok === false) {
      const notes = Array.isArray(data.notes)
        ? data.notes.map(x => String(x || "").trim()).filter(Boolean)
        : [];
      const statusLbl = data.status ? _pluginRunStatusLabel(data.status) : "";
      const detailTxt = notes[0] || String(data.detail || data.stderr || "").trim();
      const reason = statusLbl && detailTxt
        ? `${statusLbl}：${detailTxt.slice(0, 120)}`
        : (detailTxt ? detailTxt.slice(0, 140) : (statusLbl || "请检查连接器设置或权限"));
      await reloadAll(false);
      showToast(`${actLabel}未完成：${reason}`);
      return;
    }
    await reloadAll(false);
    if (data.skipped && data.reason === "busy") {
      showToast(`${actLabel}正在后台进行中`);
      return;
    }
    const created = Number((data.ingest && data.ingest.created) ?? data.created ?? 0);
    showToast(created > 0 ? `${actLabel}完成 · 新增 ${fmtNum(created)} 条` : `${actLabel}完成 · 暂无新记录`);
  } catch (err) {
    showToast(`${actLabel}失败：` + String(err.message || err));
  }
}

async function addPluginRegistry(overrideUrl = "", overrideName = "") {
  const url = String(overrideUrl || (document.getElementById("pluginRegUrl")?.value || "")).trim();
  const name = String(overrideName || (document.getElementById("pluginRegName")?.value || "")).trim();
  if (!url) { showToast("请输入社区插件源 registry.json 地址"); return; }
  try {
    const res = await fetch("/api/plugins/registries", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url, name }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "添加失败");
    if (data.catalog) STATE.pluginRegistryCatalogs[url] = data.catalog;
    await loadPlugins();
    showToast(`已订阅社区目录「${(data.registry || {}).name || url}」`);
  } catch (err) {
    showToast("订阅失败：" + String(err.message || err));
  }
}

async function fetchPluginRegistryCatalog(url) {
  if (!STATE.pluginRegistryErrors) STATE.pluginRegistryErrors = {};
  try {
    const res = await fetch("/api/plugins/registries/catalog?url=" + encodeURIComponent(url) + "&refresh=true");
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "拉取失败");
    STATE.pluginRegistryCatalogs[url] = data;
    delete STATE.pluginRegistryErrors[url];
    renderPlugins();
  } catch (err) {
    STATE.pluginRegistryErrors[url] = String(err.message || err);
    renderPlugins();
    showToast("拉取目录失败：" + String(err.message || err));
  }
}

async function removePluginRegistry(url) {
  await fetch("/api/plugins/registries?url=" + encodeURIComponent(url), { method: "DELETE" });
  delete STATE.pluginRegistryCatalogs[url];
  if (STATE.pluginRegistryErrors) delete STATE.pluginRegistryErrors[url];
  await loadPlugins();
  showToast("已移除该社区目录源");
}

async function validatePluginDirUi() {
  const dir_path = (document.getElementById("plugAuthorDir")?.value || "").trim();
  if (!dir_path) { showToast("请输入本地插件目录路径"); return; }
  const res = await fetch("/api/plugins/validate", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ dir_path }),
  }).then(r => r.json());
  STATE.pluginValResult = res;
  renderPlugins();
  showToast(res.ok ? "manifest.json 校验通过" : "校验发现问题，请查看下方详情");
}

async function packPluginDirUi() {
  const dir_path = (document.getElementById("plugAuthorDir")?.value || "").trim();
  if (!dir_path) { showToast("请输入本地插件目录路径"); return; }
  try {
    const res = await fetch("/api/plugins/pack", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ dir_path }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "打包失败");
    STATE.pluginPackResult = data;
    renderPlugins();
    showToast(`打包成功：${data.package_name}`);
  } catch (err) {
    showToast("打包失败：" + String(err.message || err));
  }
}

async function scaffoldPluginDirUi() {
  const target_dir = (document.getElementById("scafDir")?.value || "").trim();
  const plugin_id = (document.getElementById("scafId")?.value || "").trim();
  const name = (document.getElementById("scafName")?.value || "").trim();
  const source_namespace = (document.getElementById("scafNs")?.value || "").trim();
  const author = (document.getElementById("scafAuthor")?.value || "Community Author").trim();
  if (!target_dir || !plugin_id || !name || !source_namespace) {
    showToast("请填全目标目录、插件 ID、名称和命名空间");
    return;
  }
  try {
    const res = await fetch("/api/plugins/scaffold", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ target_dir, plugin_id, name, source_namespace, author }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "生成失败");
    STATE.pluginScaffoldResult = data;
    const authorInp = document.getElementById("plugAuthorDir");
    if (authorInp) authorInp.value = data.plugin_dir;
    renderPlugins();
    showToast(`脚手架已生成到 ${data.plugin_dir}`);
  } catch (err) {
    showToast("生成失败：" + String(err.message || err));
  }
}

function _bindPluginsEvents(host) {
  if (!host || host.dataset.plBound === "1") return;
  host.dataset.plBound = "1";
  host.addEventListener("click", (ev) => {
    const btn = ev.target instanceof Element ? ev.target.closest("[data-pl-action]") : null;
    if (!btn || !host.contains(btn)) return;
    const act = btn.dataset.plAction;
    if (act === "set-sub") {
      STATE.pluginsSub = btn.dataset.sub === "author" ? "author" : "market";
      if (STATE.pluginsSub === "market") {
        STATE.pluginMarketSelected = null;
        prefetchSubscribedRegistries(false);
      }
      renderPlugins();
    } else if (act === "set-origin") {
      STATE.pluginOriginFilter = btn.dataset.origin || "all";
      renderPlugins();
    } else if (act === "set-category") {
      STATE.pluginMarketCategory = btn.dataset.category || "all";
      renderPlugins();
    } else if (act === "refresh-registries") {
      prefetchSubscribedRegistries(true);
    } else if (act === "toggle-manual") {
      STATE.pluginShowManual = !STATE.pluginShowManual;
      renderPlugins();
    } else if (act === "close-manual") {
      STATE.pluginShowManual = false;
      renderPlugins();
    } else if (act === "add-registry") {
      addPluginRegistry();
    } else if (act === "add-suggested-registry") {
      addPluginRegistry(btn.dataset.url || "", btn.dataset.name || "");
    } else if (act === "pick-zip") {
      document.getElementById("pluginZipUpload")?.click();
    } else if (act === "install-url-input") {
      installPluginFromUrl();
    } else if (act === "install-plugin-url") {
      installPluginFromUrl(btn.dataset.url || "", btn.dataset.sha256 || "");
    } else if (act === "select-detail") {
      STATE.pluginMarketSelected = btn.dataset.pluginId || null;
      renderPlugins();
    } else if (act === "close-detail") {
      STATE.pluginMarketSelected = null;
      renderPlugins();
    } else if (act === "open-channel") {
      const ns = btn.dataset.namespace || "";
      switchTab("channels", ns);
      if (btn.dataset.openConfig === "1") {
        STATE.showChatConfig = true;
        if (typeof renderChannels === "function") renderChannels();
      }
    } else if (act === "sync-first-party") {
      triggerFirstPartyChannelSync(btn.dataset.collector || "", btn.dataset.namespace || "", btn);
    } else if (act === "toggle-enabled") {
      ev.stopPropagation();
      togglePluginEnabled(btn.dataset.pluginId || "", btn.dataset.enabled === "1");
    } else if (act === "toggle-daemon") {
      togglePluginDaemon(btn.dataset.pluginId || "", btn.dataset.start === "1");
    } else if (act === "validate-dir") {
      validatePluginDirUi();
    } else if (act === "verify-dir") {
      verifyPluginDirUi();
    } else if (act === "pack-dir") {
      packPluginDirUi();
    } else if (act === "scaffold-dir") {
      scaffoldPluginDirUi();
    } else if (act === "copy-pack-entry") {
      if (STATE.pluginPackResult && STATE.pluginPackResult.registry_entry) {
        copyTextVal(JSON.stringify(STATE.pluginPackResult.registry_entry, null, 2), "已复制社区目录条目 JSON");
      }
    } else if (act === "copy-sample-bus") {
      copyTextVal(document.getElementById("sampleBusPre")?.textContent || "", "已复制事件协议示例");
    }
  });
  host.addEventListener("input", (ev) => {
    const t = ev.target;
    if (t instanceof Element && t.id === "pluginMarketSearchInput") {
      STATE.pluginMarketQuery = t.value || "";
      renderPlugins();
    }
  });
  host.addEventListener("change", (ev) => {
    const t = ev.target;
    if (t instanceof Element && t.id === "pluginZipUpload") {
      uploadPluginPackage(t);
    }
  });
}

function _cleanPluginDesc(raw) {
  return String(raw || "")
    .replace(/\blocal_only\b/gi, "仅本机")
    .replace(/\bshareable\b/gi, "Agent 可用")
    .replace(/\bredacted\b/gi, "脱敏共享")
    .trim();
}

function renderPlugins() {
  const el = document.getElementById("tab-plugins");
  if (!el) return;
  _bindPluginsEvents(el);
  const data = STATE.plugins;
  if (!data) {
    el.innerHTML = `<div class="empty md-surface-card">正在加载连接器目录…</div>`;
    return;
  }
  const regs = data.registries || [];
  const sub = STATE.pluginsSub === "author" ? "author" : "market";
  const ingestEp = data.ingest_endpoint || "http://127.0.0.1:8765/api/v2/events/batch";
  const unified = _collectUnifiedConnectors();
  const cntAll = unified.length;
  const cntOfficial = unified.filter(x => x.origin === "official").length;
  const cntCommunity = unified.filter(x => x.origin === "community").length;
  const cntEnabled = unified.filter(x => x.enabled).length;

  let bodyHtml = "";
  if (sub === "market") {
    const originFlt = STATE.pluginOriginFilter || "all";
    const mq = (STATE.pluginMarketQuery || "").trim().toLowerCase();
    const mcat = STATE.pluginMarketCategory || "all";
    const originTabs = [
      { key: "all", label: `全部 (${cntAll})` },
      { key: "official", label: `官方 (${cntOfficial})` },
      { key: "community", label: `社区 (${cntCommunity})` },
      { key: "enabled", label: `已启用 (${cntEnabled})` },
    ];
    const cats = [
      { key: "all", label: "全部分类" },
      { key: "system", label: "系统与浏览" },
      { key: "notes", label: "笔记文档" },
      { key: "dev", label: "研发与任务" },
      { key: "schedule", label: "日程与邮件" },
      { key: "im", label: "即时通讯" },
    ];
    const filtered = unified.filter(item => {
      if (originFlt === "official" && item.origin !== "official") return false;
      if (originFlt === "community" && item.origin !== "community") return false;
      if (originFlt === "enabled" && !item.enabled) return false;
      if (mcat !== "all" && _marketCategoryFor(item) !== mcat) return false;
      if (!mq) return true;
      return `${item.name || ""} ${item.id || ""} ${item.description || ""} ${item.source_namespace || ""} ${item.author || ""}`.toLowerCase().includes(mq);
    });

    const detailItem = STATE.pluginMarketSelected ? unified.find(x => x.id === STATE.pluginMarketSelected) : null;
    const brokenPlugins = Array.isArray(data.broken_plugins) ? data.broken_plugins : [];
    const regErrors = Object.entries(STATE.pluginRegistryErrors || {}).filter(([, msg]) => Boolean(msg));
    const alertsHtml = (brokenPlugins.length || regErrors.length) ? `
      <section class="md-surface-card ap-card pl-alert-card" role="status">
        ${brokenPlugins.length ? `
          <div class="pl-alert-head">
            <strong style="font-size:13px;">发现 ${brokenPlugins.length} 个损坏或配置无效的本地连接器</strong>
            <span class="chip amber">已跳过加载</span>
          </div>
          ${brokenPlugins.map(bp => `
            <div class="pl-alert-row">
              <span class="mono" style="font-weight:600;color:var(--fg);">${esc(bp.id || "未知插件")}</span>
              <span style="color:var(--fg-2);flex:1;min-width:180px;">${esc(bp.error || "manifest.json 解析失败")}</span>
            </div>
          `).join("")}
        ` : ""}
        ${regErrors.length ? `
          <div class="pl-alert-head" ${brokenPlugins.length ? 'style="padding-top:8px;border-top:1px solid var(--md-sys-color-outline-variant);"' : ""}>
            <strong style="font-size:13px;">社区目录刷新异常（${regErrors.length}）</strong>
            <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-pl-action="refresh-registries">重试刷新</button>
          </div>
          ${regErrors.map(([rUrl, rErr]) => `
            <div class="pl-alert-row">
              <span class="mono" style="font-size:11.5px;color:var(--fg);overflow-wrap:anywhere;word-break:normal;">${esc(rUrl)}</span>
              <span style="color:var(--fg-2);">${esc(rErr)}</span>
            </div>
          `).join("")}
        ` : ""}
      </section>
    ` : "";

    const suggestedRegs = Array.isArray(data.suggested_registries) ? data.suggested_registries : [];
    const suggestedBtnsHtml = (!regs.length && suggestedRegs.length)
      ? `<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-top:8px;">
           ${suggestedRegs.map(sr => `
             <button type="button" class="md-btn md-btn--tonal md-btn--compact" data-pl-action="add-suggested-registry" data-url="${esc(sr.url)}" data-name="${esc(sr.name || "")}">+ 订阅${esc(sr.name || "官方社区目录")}</button>
             <span class="mono" style="font-size:11px;color:var(--muted);">${esc(sr.url)}</span>
           `).join("")}
         </div>`
      : "";
    const manualDrawerHtml = STATE.pluginShowManual ? `
      <section class="md-surface-card ap-card pl-manual-drawer">
        <div class="pl-manual-head">
          <strong style="font-size:13.5px;">管理社区目录源与手动安装</strong>
          <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-pl-action="close-manual">收起</button>
        </div>
        <div class="pl-manual-sec">
          <div class="pl-manual-lbl">已订阅的社区目录源（<code>registry.json</code>）</div>
          <div class="pl-manual-form-row">
            <input id="pluginRegUrl" type="text" style="flex:2;min-width:220px;" placeholder="粘贴社区 registry.json 地址（HTTPS 或本地路径）" />
            <input id="pluginRegName" type="text" style="flex:1;min-width:130px;" placeholder="目录名称（选填）" />
            <button type="button" class="md-btn md-btn--tonal md-btn--compact" data-pl-action="add-registry">订阅目录</button>
          </div>
          ${regs.length ? `<div class="pl-reg-list">${regs.map(r => `
            <div class="pl-reg-row">
              <div class="pl-reg-info">
                <strong style="font-size:12.5px;">${esc(r.name || "社区目录")}</strong>
                <div class="pl-reg-url mono">${esc(r.url)}</div>
              </div>
              <div class="pl-reg-acts">
                <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-action="fetch-registry" data-url="${esc(r.url)}">刷新</button>
                <button type="button" class="md-btn md-btn--danger md-btn--compact" data-action="remove-registry" data-url="${esc(r.url)}">移除</button>
              </div>
            </div>
          `).join("")}</div>` : `<div style="font-size:12px;color:var(--muted);">当前还没有订阅社区源。添加后社区连接器会自动合并进上方目录。${suggestedBtnsHtml}</div>`}
        </div>
        <div class="pl-manual-sec grid-2">
          <div>
            <div class="pl-manual-lbl">安装离线 <code>.rmplugin</code> / <code>.zip</code> 包</div>
            <input id="pluginZipUpload" type="file" accept=".rmplugin,.zip" style="display:none;" />
            <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-pl-action="pick-zip">选择本地插件包…</button>
          </div>
          <div>
            <div class="pl-manual-lbl">从 URL / Git 仓库 / 本地目录直接安装</div>
            <div style="display:flex;gap:8px;align-items:center;">
              <input id="pluginInstallUrl" type="text" style="flex:1;" placeholder="https://.../xxx.rmplugin 或本地路径" />
              <button type="button" class="md-btn md-btn--tonal md-btn--compact" data-pl-action="install-url-input">安装</button>
            </div>
          </div>
        </div>
      </section>
    ` : "";

    if (detailItem) {
      const isOff = detailItem.origin === "official";
      const ds = detailItem.daemon_status || {};
      const syncAct = (detailItem.actions || []).find(a => a.id === "sync" || a.id === "sync_now") || (detailItem.actions || [])[0] || null;
      bodyHtml = `
        ${manualDrawerHtml}
        <section class="md-surface-card ap-card" style="display:flex;flex-direction:column;gap:14px;">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;">
            <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-pl-action="close-detail">← 返回连接器列表</button>
            <div style="display:flex;gap:7px;flex-wrap:wrap;align-items:center;">
              ${isOff ? `
                <button type="button" class="md-btn md-btn--filled md-btn--compact" data-pl-action="open-channel" data-namespace="${esc(detailItem.source_namespace)}">打开视图 →</button>
                <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-pl-action="open-channel" data-namespace="${esc(detailItem.source_namespace)}" data-open-config="1">设置与向导</button>
                ${detailItem.collector_name ? `<button type="button" class="md-btn md-btn--outlined md-btn--compact" data-pl-action="sync-first-party" data-collector="${esc(detailItem.collector_name)}" data-namespace="${esc(detailItem.source_namespace)}">立即同步</button>` : ""}
              ` : (detailItem.installed ? `
                ${detailItem.has_update ? `<button type="button" class="md-btn md-btn--tonal md-btn--compact" data-pl-action="install-plugin-url" data-url="${esc(detailItem.download_url || detailItem.repository || "")}" data-sha256="${esc(detailItem.market_sha256 || "")}">升级至 v${esc(detailItem.latest_version)} ↑</button>` : ""}
                ${detailItem.enabled ? `<button type="button" class="md-btn md-btn--filled md-btn--compact" data-pl-action="open-channel" data-namespace="${esc(detailItem.source_namespace)}">打开视图 →</button>` : ""}
                ${detailItem.enabled ? `<button type="button" class="md-btn md-btn--outlined md-btn--compact" data-pl-action="open-channel" data-namespace="${esc(detailItem.source_namespace)}" data-open-config="1">设置</button>` : ""}
                ${detailItem.enabled && syncAct ? `<button type="button" class="md-btn md-btn--outlined md-btn--compact" data-action="plugin-action" data-plugin-id="${esc(detailItem.id)}" data-action-id="${esc(syncAct.id)}" data-label="${esc(syncAct.label)}">同步</button>` : ""}
                ${ds.configured ? (ds.running
                  ? `<button type="button" class="md-btn md-btn--outlined md-btn--compact" data-pl-action="toggle-daemon" data-plugin-id="${esc(detailItem.id)}" data-start="0">停止进程</button>`
                  : `<button type="button" class="md-btn md-btn--outlined md-btn--compact" data-pl-action="toggle-daemon" data-plugin-id="${esc(detailItem.id)}" data-start="1">启动进程</button>`) : ""}
                <button type="button" class="md-btn md-btn--danger md-btn--compact" data-action="uninstall-plugin" data-plugin-id="${esc(detailItem.id)}" data-plugin-name="${esc(detailItem.name)}">卸载</button>
              ` : `<button type="button" class="md-btn md-btn--filled md-btn--compact" data-pl-action="install-plugin-url" data-url="${esc(detailItem.download_url || detailItem.repository || "")}" data-sha256="${esc(detailItem.market_sha256 || "")}">一键安装 v${esc(detailItem.version)}</button>`)}
            </div>
          </div>
          <div style="display:flex;align-items:flex-start;gap:12px;">
            <div class="row-ic" style="width:42px;height:42px;border-radius:11px;flex:none;">${channelIconSvg(detailItem.icon || "plug")}</div>
            <div>
              <div style="font-size:17px;font-weight:680;display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
                <span>${esc(detailItem.name)}</span>
                <span class="origin-badge ${isOff ? "first-party" : "community"}">${isOff ? "官方" : "社区"}</span>
                <span class="chip mono">${isOff ? "内置" : `v${esc(detailItem.version)}`}</span>
                <span class="chip">${esc(detailItem.author)}</span>
              </div>
              <div style="font-size:13px;color:var(--fg-2);margin-top:6px;line-height:1.6;">${esc(_cleanPluginDesc(detailItem.description || ""))}</div>
            </div>
          </div>
          <div style="display:flex;gap:7px;flex-wrap:wrap;">
            <span class="scope-tag mono">命名空间: ${esc(detailItem.source_namespace)}</span>
            <span class="scope-tag">默认边界: ${privacyLabel(detailItem.default_privacy)}</span>
            ${detailItem.installed ? `<span class="scope-tag">已收录 ${fmtNum(detailItem.counts_total)} 条</span>` : ""}
            ${detailItem.installed && detailItem.last_run && detailItem.last_run.ok !== false ? _renderPluginLastRunHtml(detailItem.last_run, false) : ""}
            ${detailItem.sha256_verified
              ? `<span class="scope-tag mono is-verified">✓ SHA-256 已校验</span>`
              : (detailItem.market_sha256 ? `<span class="scope-tag mono">含 SHA-256 摘要</span>` : "")}
            ${safeExternalUrl(detailItem.repository) ? `<a href="${esc(safeExternalUrl(detailItem.repository))}" target="_blank" rel="noopener noreferrer" class="scope-tag" style="text-decoration:none;color:var(--accent);">查看开源仓库 ↗</a>` : ""}
          </div>
          ${detailItem.installed && detailItem.last_run && detailItem.last_run.ok === false ? _renderPluginLastRunHtml(detailItem.last_run, false) : ""}
          ${detailItem.disclaimer ? `<div class="hint-banner"><div><strong>社区免责与权限说明：</strong>${esc(detailItem.disclaimer)}</div></div>` : ""}
        </section>
      `;
    } else {
      bodyHtml = `
        <div class="market-toolbar">
          <div class="md-seg" role="tablist" aria-label="连接器来源">
            ${originTabs.map(t => `
              <button type="button" class="md-seg-btn ${originFlt === t.key ? "on" : ""}" data-pl-action="set-origin" data-origin="${esc(t.key)}">${t.label}</button>
            `).join("")}
          </div>
          <input id="pluginMarketSearchInput" type="text" style="flex:1;min-width:200px;height:32px;" value="${esc(STATE.pluginMarketQuery || "")}" placeholder="搜索连接器名称、命名空间或说明…" />
          <div style="display:flex;gap:6px;flex-wrap:wrap;">
            <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-pl-action="refresh-registries">${STATE.pluginCatalogLoading ? "同步中…" : "刷新"}</button>
            <button type="button" class="md-btn ${STATE.pluginShowManual ? "md-btn--tonal" : "md-btn--outlined"} md-btn--compact" data-pl-action="toggle-manual">管理源 / 手动安装</button>
          </div>
        </div>

        <div class="kind-ribbon" style="margin-bottom:14px;">
          ${cats.map(c => `
            <button type="button" class="md-chip kind-flt ${mcat === c.key ? "on" : ""}" data-pl-action="set-category" data-category="${esc(c.key)}">
              <span>${c.label}</span>
            </button>
          `).join("")}
        </div>

        ${manualDrawerHtml}
        ${alertsHtml}

        ${filtered.length ? `
          <div class="agent-grid">
            ${filtered.map(item => {
              const isOff = item.origin === "official";
              const isLocalOnly = item.default_privacy === "local_only";
              const ds = item.daemon_status || {};
              return `
                <article class="agent-card market-card ${item.enabled ? "connected" : ""}">
                  <div style="cursor:pointer;" data-pl-action="select-detail" data-plugin-id="${esc(item.id)}">
                    <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
                      <div style="display:flex;align-items:center;gap:7px;min-width:0;">
                        <span class="sb-ic">${channelIconSvg(item.icon || "plug")}</span>
                        <strong style="font-size:14px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(item.name)}</strong>
                        <span class="origin-badge ${isOff ? "first-party" : "community"}">${isOff ? "官方" : "社区"}</span>
                      </div>
                      <div style="display:flex;align-items:center;gap:6px;flex:none;">
                        ${!isOff && item.installed ? `<button type="button" class="md-switch ${item.enabled ? "on" : ""}" role="switch" aria-checked="${item.enabled}" data-pl-action="toggle-enabled" data-plugin-id="${esc(item.id)}" data-enabled="${item.enabled ? "0" : "1"}" title="启用或停用连接器"></button>` : `<span class="chip mono">${isOff ? "内置" : `v${esc(item.version)}`}</span>`}
                      </div>
                    </div>
                    <div style="font-size:11px;color:var(--muted);margin-top:4px;">${esc(item.author)} · <span class="mono">${esc(item.source_namespace)}</span>${item.installed && item.counts_total ? ` · ${fmtNum(item.counts_total)} 条` : ""}${ds.configured ? (ds.running ? ` · 运行中` : ` · 进程已停`) : ""}</div>
                    <div class="pl-card-desc">${esc(_cleanPluginDesc(item.description || ""))}</div>
                    ${item.installed && item.last_run ? _renderPluginLastRunHtml(item.last_run, true) : ""}
                  </div>
                  <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding-top:9px;border-top:1px solid var(--md-sys-color-outline-variant);flex-wrap:wrap;">
                    <span class="chip ${isLocalOnly ? "amber" : "ok"}">${isLocalOnly ? "仅本机" : "Agent 可用"}</span>
                    <div style="display:flex;gap:6px;align-items:center;">
                      ${isOff ? `
                        <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-pl-action="open-channel" data-namespace="${esc(item.source_namespace)}" data-open-config="1">设置</button>
                        <button type="button" class="md-btn md-btn--tonal md-btn--compact" data-pl-action="open-channel" data-namespace="${esc(item.source_namespace)}">打开 →</button>
                      ` : (item.installed ? `
                        ${item.has_update ? `<button type="button" class="md-btn md-btn--tonal md-btn--compact" data-pl-action="install-plugin-url" data-url="${esc(item.download_url || item.repository || "")}" data-sha256="${esc(item.market_sha256 || "")}">升级 ↑</button>` : ""}
                        ${item.enabled ? `<button type="button" class="md-btn md-btn--outlined md-btn--compact" data-pl-action="open-channel" data-namespace="${esc(item.source_namespace)}" data-open-config="1">设置</button><button type="button" class="md-btn md-btn--tonal md-btn--compact" data-pl-action="open-channel" data-namespace="${esc(item.source_namespace)}">打开 →</button>` : `<span class="chip">已停用</span>`}
                      ` : `
                        <button type="button" class="md-btn md-btn--tonal md-btn--compact" data-pl-action="install-plugin-url" data-url="${esc(item.download_url || item.repository || "")}" data-sha256="${esc(item.market_sha256 || "")}">一键安装</button>
                      `)}
                    </div>
                  </div>
                </article>
              `;
            }).join("")}
          </div>
        ` : `<div class="empty md-surface-card"><div>${originFlt === "community" && !regs.length ? "当前尚未订阅社区连接器目录源。" : "没有找到匹配的连接器，试试切换「全部 / 官方 / 社区」筛选或清空关键词。"}</div>${originFlt === "community" && !regs.length && suggestedBtnsHtml ? `<div style="display:flex;justify-content:center;margin-top:8px;">${suggestedBtnsHtml}</div>` : ""}</div>`}
      `;
    }
  } else {
    const valRes = STATE.pluginValResult;
    const verRes = STATE.pluginVerifyResult;
    const packRes = STATE.pluginPackResult;
    const scafRes = STATE.pluginScaffoldResult;
    const sampleBus = JSON.stringify({
      events: [{
        source: "notes.my_connector",
        kind: "note",
        t_start: Date.now(),
        actor: "owner",
        content: { title: "标题", text: "正文内容", tags: ["demo"] },
        context: { path: "demo.md" },
        provenance: { connector: "my-connector-id", source_id: "note:demo.md" },
        privacy: { tier: "local_only" }
      }]
    }, null, 2);

    bodyHtml = `
      <div class="tl-group-lbl">工具一：Conformance 检验 &amp; 打包 .rmplugin</div>
      <section class="md-surface-card ap-card">
        <div style="font-size:12px;color:var(--muted);margin-bottom:8px;">静态安全扫描（manifest 规范、密钥/路径泄漏、语法检查，任一项失败立即终止）+ 临时本地 Hub 双轮幂等校验（<code>pass2_created == 0</code>，非 OS 级进程隔离）。</div>
        <div style="display:flex;gap:7px;flex-wrap:wrap;">
          <input id="plugAuthorDir" type="text" style="flex:1;min-width:240px;" placeholder="/path/to/rawmemory-connector-xxx" value="${esc(scafRes ? scafRes.plugin_dir : "")}" />
          <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-pl-action="validate-dir">快速 Schema 校验</button>
          <button type="button" class="md-btn md-btn--tonal md-btn--compact" data-pl-action="verify-dir">运行 Conformance 检验</button>
          <button type="button" class="md-btn md-btn--filled md-btn--compact" data-pl-action="pack-dir">打包 .rmplugin</button>
        </div>
        ${verRes ? `
          <div style="margin-top:10px;display:flex;flex-direction:column;gap:6px;">
            <div class="mem-fb-note ${verRes.ok ? "ok" : "bad"}" style="margin-top:0;">
              <strong>${verRes.ok ? "✓ Conformance 检验全部通过" : "✕ Conformance 检验未通过"}</strong>
              ${verRes.metrics ? `<span>· pass1=${verRes.metrics.pass1_created ?? "-"} · pass2=${verRes.metrics.pass2_created ?? "-"}</span>` : ""}
            </div>
            ${(verRes.checks || []).map(ck => `
              <div style="font-size:12px;display:flex;align-items:center;gap:8px;padding:4px 8px;border-radius:7px;background:var(--md-sys-color-surface-container);">
                <span class="chip ${ck.ok ? "ok" : "bad"}">${ck.ok ? "PASS" : "FAIL"}</span>
                <strong class="mono" style="font-size:11.5px;">${esc(ck.name)}</strong>
                <span style="color:var(--fg-2);">${esc(ck.detail)}</span>
              </div>
            `).join("")}
          </div>
        ` : ""}
        ${valRes ? `
          <div class="mem-fb-note ${valRes.ok ? "ok" : "bad"}" style="margin-top:10px;">
            <strong>${valRes.ok ? "✓ 协议校验通过" : "✕ 协议校验失败"}</strong>
            ${(valRes.errors || []).length ? `<span>· ${esc(valRes.errors.join("；"))}</span>` : ""}
          </div>
        ` : ""}
        ${packRes ? `
          <div style="margin-top:12px;display:flex;flex-direction:column;gap:8px;">
            <div class="mem-fb-note ok" style="margin-top:0;">
              <strong>✓ 已生成发布包：${esc(packRes.package_name)}</strong>
              <span>· ${fmtNum(packRes.bytes)} B · SHA-256: <code class="mono">${esc((packRes.sha256 || "").slice(0, 16))}…</code></span>
            </div>
            <div class="mono" style="font-size:11px;color:var(--muted);">产物路径：${esc(packRes.package_path)}</div>
            <div style="display:flex;justify-content:space-between;align-items:center;margin-top:4px;">
              <span style="font-size:12px;font-weight:600;">社区目录条目（registry-entry.json）</span>
              <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-pl-action="copy-pack-entry">复制条目</button>
            </div>
            <pre class="code-pre">${esc(JSON.stringify(packRes.registry_entry, null, 2))}</pre>
          </div>
        ` : ""}
      </section>

      <div class="tl-group-lbl">工具二：一键生成新连接器脚手架</div>
      <section class="md-surface-card ap-card">
        <div class="edit-grid" style="margin-bottom:10px;">
          <div class="edit-field full"><label>生成目录路径</label><input id="scafDir" type="text" placeholder="~/Downloads/rawmemory-connector-demo" /></div>
          <div class="edit-field"><label>插件 ID（小写字母/数字/连字符）</label><input id="scafId" type="text" placeholder="rawmemory-connector-demo" /></div>
          <div class="edit-field"><label>显示名称</label><input id="scafName" type="text" placeholder="Demo 数据连接器" /></div>
          <div class="edit-field"><label>数据命名空间 (source_namespace)</label><input id="scafNs" type="text" placeholder="docs.demo" /></div>
          <div class="edit-field"><label>作者</label><input id="scafAuthor" type="text" value="Community Author" /></div>
        </div>
        <div style="display:flex;justify-content:flex-end;">
          <button type="button" class="md-btn md-btn--tonal md-btn--compact" data-pl-action="scaffold-dir">生成脚手架项目</button>
        </div>
        ${scafRes ? `<div class="mem-fb-note ok" style="margin-top:10px;"><strong>✓ 已生成脚手架</strong><span>· ${esc(scafRes.plugin_dir)}</span></div>` : ""}
      </section>

      <div class="tl-group-lbl">开放本地事件总线协议（Connector Protocol v1）</div>
      <section class="md-surface-card ap-card">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;gap:8px;flex-wrap:wrap;">
          <div style="font-size:11.5px;color:var(--muted);">任意语言（Swift / Python / Rust / Node / Go）均可直接 POST 到 <code>${esc(ingestEp)}</code></div>
          <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-pl-action="copy-sample-bus">复制示例</button>
        </div>
        <pre id="sampleBusPre" class="code-pre">${esc(sampleBus)}</pre>
      </section>
    `;
  }

  patchInnerHtmlPreservingState(el, `
    <div class="tl-head">
      <div>
        <h1 class="tl-title">连接器市场</h1>
        <div class="tl-sub">管理官方与社区数据源，按需开启。</div>
      </div>
      <div class="md-seg" role="tablist" aria-label="连接器市场视图">
        <button type="button" class="md-seg-btn ${sub === "market" ? "on" : ""}" data-pl-action="set-sub" data-sub="market">连接器目录 (${cntAll})</button>
        <button type="button" class="md-seg-btn ${sub === "author" ? "on" : ""}" data-pl-action="set-sub" data-sub="author">开发者工具</button>
      </div>
    </div>
    ${bodyHtml}
  `);
}

// ==================== Generic Connector Multi-Surface Feeds (Social Feed / Stitched Articles / Favorites) ====================
async function loadConnectorFeeds(sourceFilter) {
  try {
    const qs = sourceFilter ? `&source=${encodeURIComponent(sourceFilter)}` : "";
    STATE.wxFeeds = await fetch("/api/channels/chat/feeds?surface=all&limit=100" + qs).then(r => r.json());
    if (STATE.tab === "channels") {
      renderChannels();
    }
  } catch (err) {
    console.error(err);
  }
}

function setConnectorSurface(surf) {
  STATE.wxSurface = surf;
  STATE.showChatConfig = false;
  STATE.showChatPaste = false;
  STATE.wxSelectedFeedId = null;
  if (surf !== "chat") {
    loadConnectorFeeds(STATE.selectedChannel);
  }
  renderChannels();
}

async function toggleConnectorFeedPrivacy(targetId, surface, nextTier) {
  try {
    const res = await fetch("/api/channels/chat/feed/privacy", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ target_id: targetId, surface, tier: nextTier }),
    });
    if (!res.ok) throw new Error("切换隐私状态失败");
    showToast(nextTier === "shareable" ? "已放行给 Agent 可见" : "已切回仅本机私密");
    await loadConnectorFeeds(STATE.selectedChannel);
  } catch (err) {
    showToast(String(err.message || err));
  }
}

async function deleteConnectorFeed(targetId) {
  try {
    const res = await fetch("/api/channels/chat/feed/" + encodeURIComponent(targetId), { method: "DELETE" });
    if (!res.ok) throw new Error("删除失败");
    STATE.wxSelectedFeedId = null;
    showToast("已删除该条内容记录");
    await loadConnectorFeeds(STATE.selectedChannel);
  } catch (err) {
    showToast(String(err.message || err));
  }
}

async function promoteConnectorFeedToMemory(title, body, targetType, privacyTier) {
  try {
    const res = await fetch("/api/timeline/memory/create", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        target_type: targetType || "fact",
        title: (title || "阅读笔记").slice(0, 180),
        body: (body || "").slice(0, 8000),
        scope: "global",
        privacy_tier: privacyTier || "shareable",
        tags: ["连接器沉淀"],
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "沉淀失败");
    showToast("已沉淀为正式记忆并同步到「今天」时间流");
    await loadTimeline();
  } catch (err) {
    showToast("沉淀失败：" + String(err.message || err));
  }
}

function promoteSelectedConnectorFeed(targetId, surface) {
  const feeds = STATE.wxFeeds || {};
  const list = surface === "articles" ? (feeds.articles || []) : (feeds.items || []);
  const obj = list.find(x => x.id === targetId);
  if (!obj) { showToast("未找到该条记录"); return; }
  const title = obj.title || obj.author || "内容笔记";
  const body = obj.text || "";
  const kind = surface === "articles" ? "episode_note" : "fact";
  promoteConnectorFeedToMemory(title, body, kind, obj.privacy_tier === "shareable" ? "shareable" : "local_only");
}

// ==================== Global ⌘K Floating Command & Memory Palette ====================
let _cmdkTimer = null;
let _cmdkReqSeq = 0;
function openCmdK() {
  STATE.cmdkOpen = true;
  const modal = document.getElementById("cmdkModal");
  if (modal) modal.classList.remove("hidden");
  const inp = document.getElementById("cmdkInput");
  if (inp) { inp.value = STATE.cmdkQuery; setTimeout(() => inp.focus(), 10); }
  fetchCmdK(STATE.cmdkQuery);
}

function closeCmdK() {
  STATE.cmdkOpen = false;
  const modal = document.getElementById("cmdkModal");
  if (modal) modal.classList.add("hidden");
}

function onCmdKInput(val) {
  STATE.cmdkQuery = val;
  clearTimeout(_cmdkTimer);
  _cmdkTimer = setTimeout(() => fetchCmdK(val), 120);
}

async function fetchCmdK(q) {
  const seq = ++_cmdkReqSeq;
  try {
    const res = await fetch("/api/command/search?limit=24&q=" + encodeURIComponent(q || "")).then(r => r.json());
    if (seq !== _cmdkReqSeq) return;
    STATE.cmdkItems = res.items || [];
    STATE.cmdkSelectedIdx = 0;
    renderCmdK();
  } catch (err) {
    console.error(err);
  }
}

function selectCmdK(idx, scrollRow) {
  const items = STATE.cmdkItems || [];
  if (!items.length) return;
  const clamped = Math.max(0, Math.min(idx, items.length - 1));
  STATE.cmdkSelectedIdx = clamped;
  renderCmdK();
  if (scrollRow) {
    const active = document.querySelector("#cmdkBody .cmdk-row.on");
    if (active && typeof active.scrollIntoView === "function") {
      active.scrollIntoView({ block: "nearest" });
    }
  }
}

function jumpCmdK(idx) {
  const it = STATE.cmdkItems[idx];
  if (!it) return;
  closeCmdK();
  const topTabs = new Set(["today", "memory", "vault", "profiles", "agents", "plugins", "debug"]);
  if (it.nav && topTabs.has(it.nav)) {
    switchTab(it.nav);
  } else if (it.nav === "ai_chat") {
    switchTab("channels", "ai_chat");
    if (it.session_id && typeof openAIChatSession === "function") {
      openAIChatSession(it.session_id);
    }
  } else if (it.nav) {
    switchTab("channels", it.nav);
    if (it.session_id && typeof openPluginSession === "function") {
      openPluginSession(it.session_id);
    }
  } else {
    switchTab("today");
  }
}

function copyCmdKForAgent(idx) {
  const it = STATE.cmdkItems[idx];
  if (!it) return;
  const text = `[${it.kind}] ${it.title}\n(${it.subtitle})\n\n${it.body}`;
  copyTextVal(text, it.privacy_tier === "local_only" ? "已复制到剪贴板（注意：该条原属仅本机私密）" : "已复制为 Agent 可用上下文");
}

function _bindCmdKEvents(box) {
  if (!box || box.dataset.cmdkBound === "1") return;
  box.dataset.cmdkBound = "1";
  box.addEventListener("click", (ev) => {
    const el = ev.target instanceof Element ? ev.target.closest("[data-cmdk-action]") : null;
    if (!el || !box.contains(el)) return;
    const act = el.dataset.cmdkAction;
    const idx = Number(el.dataset.idx || 0);
    if (act === "select") selectCmdK(idx);
    else if (act === "jump") jumpCmdK(idx);
    else if (act === "copy") copyCmdKForAgent(idx);
  });
  box.addEventListener("dblclick", (ev) => {
    const el = ev.target instanceof Element ? ev.target.closest('[data-cmdk-action="select"]') : null;
    if (!el || !box.contains(el)) return;
    jumpCmdK(Number(el.dataset.idx || 0));
  });
}

function _cmdkDisplayTitle(it) {
  const raw = String((it && it.title) || "");
  const body = String((it && (it.snippet || it.body)) || "");
  if (typeof formatReadableTitle === "function") {
    return formatReadableTitle(raw, body);
  }
  return raw;
}

function renderCmdK() {
  const box = document.getElementById("cmdkBody");
  if (!box) return;
  _bindCmdKEvents(box);
  const items = STATE.cmdkItems || [];
  if (!items.length) {
    box.innerHTML = `<div style="grid-column:1/-1;padding:42px 20px;text-align:center;color:var(--muted);font-size:12.5px;">没有匹配到记忆或记录，换个关键词试试</div>`;
    return;
  }
  const sel = items[STATE.cmdkSelectedIdx] || items[0];
  box.innerHTML = `
    <div class="cmdk-list">
      ${items.map((it, i) => `
        <button type="button" class="cmdk-row ${i === STATE.cmdkSelectedIdx ? "on" : ""}" data-cmdk-action="select" data-idx="${i}">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
            <span style="font-size:12.5px;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(_cmdkDisplayTitle(it))}</span>
            <span class="chip" style="height:19px;font-size:10.5px;">${esc(it.kind)}</span>
          </div>
          <div style="font-size:11.5px;color:var(--muted);margin-top:2px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(it.subtitle)}</div>
        </button>
      `).join("")}
    </div>
    <div class="cmdk-preview">
      <div>
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px;">
          <span class="chip ${sel.privacy_tier === "shareable" ? "ok" : "amber"}">${esc(sel.group)} · ${esc(privacyLabel(sel.privacy_tier))}</span>
          <span class="mono" style="font-size:11px;color:var(--muted);">${esc(fmtTimeShort(sel.t_ms))}</span>
        </div>
        <div style="font-size:14px;font-weight:650;margin-bottom:8px;">${esc(_cmdkDisplayTitle(sel))}</div>
        <div style="font-size:12.5px;color:var(--fg-2);line-height:1.6;white-space:pre-wrap;word-break:break-word;">${esc(sel.body)}</div>
      </div>
      <div style="display:flex;align-items:center;justify-content:flex-end;gap:8px;margin-top:16px;padding-top:10px;border-top:1px solid var(--md-sys-color-outline-variant);">
        <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-cmdk-action="jump" data-idx="${STATE.cmdkSelectedIdx}">前往查看 ⌘↵</button>
        <button type="button" class="md-btn md-btn--filled md-btn--compact" data-cmdk-action="copy" data-idx="${STATE.cmdkSelectedIdx}">复制给 Agent ↵</button>
      </div>
    </div>
  `;
}

document.addEventListener("keydown", (ev) => {
  if ((ev.metaKey || ev.ctrlKey) && ev.key.toLowerCase() === "k") {
    ev.preventDefault();
    if (STATE.cmdkOpen) closeCmdK(); else openCmdK();
  } else if (!STATE.cmdkOpen) {
    return;
  } else if (ev.key === "Escape") {
    ev.preventDefault();
    closeCmdK();
  } else if (ev.key === "ArrowDown") {
    ev.preventDefault();
    selectCmdK((STATE.cmdkSelectedIdx || 0) + 1, true);
  } else if (ev.key === "ArrowUp") {
    ev.preventDefault();
    selectCmdK((STATE.cmdkSelectedIdx || 0) - 1, true);
  } else if (ev.key === "Enter" && !ev.isComposing) {
    ev.preventDefault();
    if (ev.metaKey || ev.ctrlKey || ev.shiftKey) {
      jumpCmdK(STATE.cmdkSelectedIdx || 0);
    } else {
      copyCmdKForAgent(STATE.cmdkSelectedIdx || 0);
    }
  }
});

