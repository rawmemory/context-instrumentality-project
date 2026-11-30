// ==================== View 1: Channels (Plan B 3-Column Native Reader) ====================
const CHANNEL_LABELS = {
  browser: "浏览器",
  ai_chat: "AI 对话",
  clipboard: "剪贴板",
  window: "窗口焦点",
  voice: "语音记录",
  vault: "加密资料库",
  "notes.obsidian": "Obsidian 笔记",
  "calendar.local": "日历日程",
  "email.local": "邮件",
  location: "位置轨迹",
};

const CHANNEL_ORDER = ["browser", "ai_chat", "clipboard", "window", "voice", "vault"];

function channelDisplayName(c) {
  if (c && c.is_plugin) return c.product_name || c.source;
  return CHANNEL_LABELS[c.source] || c.product_name || c.source;
}

document.addEventListener("click", (ev) => {
  if (STATE.showChatImportMenu && !ev.target.closest(".pop-wrap")) {
    STATE.showChatImportMenu = false;
    renderChannels();
  }
});

async function loadChannels() {
  STATE.channels = await fetch("/api/channels/status").then(r => r.json());
  renderSidebar();
  renderChannels();
  const selCh = ((STATE.channels || {}).channels || []).find(c => c.source === STATE.selectedChannel);
  if (selCh && selCh.is_plugin) autoSelectFirstPluginSession(selCh.source);
}

function selectChannel(source) {
  switchTab("channels", source);
}

function sessionsForSource(source) {
  const all = ((STATE.channels || {}).im_sessions || []);
  return source ? all.filter(s => s.source === source) : all;
}

function autoSelectFirstPluginSession(source) {
  const sessions = sessionsForSource(source);
  if (!sessions.length) return;
  if (!STATE.previewSessionId || !sessions.some(s => s.session_id === STATE.previewSessionId)) {
    openPluginSession(sessions[0].session_id);
  }
}

async function openPluginSession(sessionId) {
  if (!sessionId) return;
  STATE.previewSessionId = sessionId;
  STATE.showChatConfig = false;
  STATE.showChatPaste = false;
  STATE.showChatDistill = false;
  if (STATE.mergeSessionId && STATE.mergeSessionId !== sessionId) STATE.mergeSessionId = null;
  STATE.previewLoading = true;
  renderChannels();
  try {
    const res = await fetch(`/api/channels/chat/session/${encodeURIComponent(sessionId)}/messages?limit=40`).then(r => r.json());
    if (STATE.previewSessionId === sessionId) {
      STATE.previewMessages = res.items || [];
    }
  } finally {
    if (STATE.previewSessionId === sessionId) {
      STATE.previewLoading = false;
      renderChannels();
    }
  }
}

function copySessionContext(sessionName) {
  const msgs = STATE.previewMessages || [];
  if (!msgs.length) { showToast("当前对话暂无可复制的消息"); return; }
  const lines = msgs.slice(-20).map(m => `${m.actor === "self" ? "我" : (m.actor || "对方")}: ${m.text}`);
  copyTextVal(`会话「${sessionName}」（最近 ${lines.length} 条）\n\n` + lines.join("\n"), "已复制最近对话上下文到剪贴板");
}

function setSessionFilter(f) {
  STATE.sessionFilter = f;
  renderChannels();
}

function buildConnectorFeedListHtml(pluginCh) {
  const wxFeeds = STATE.wxFeeds || { counts: {}, articles: [], items: [] };
  const surf = STATE.wxSurface || "chat";
  const lbls = (pluginCh && pluginCh.surface_labels) || {};
  const q = (STATE.sessionQuery || "").trim().toLowerCase();
  const rawFeedList = surf === "articles"
    ? (wxFeeds.articles || [])
    : (wxFeeds.items || []).filter(it => surf === "moments" ? it.surface === "moments" : it.surface !== "moments");
  const filteredFeeds = rawFeedList.filter(it => {
    if (STATE.sessionFilter === "shareable" && it.privacy_tier === "local_only") return false;
    if (STATE.sessionFilter === "local_only" && it.privacy_tier !== "local_only") return false;
    if (!q) return true;
    return `${it.title || ""} ${it.author || ""} ${it.account_name || ""} ${it.text || ""}`.toLowerCase().includes(q);
  });
  const selFeed = filteredFeeds.find(x => x.id === STATE.wxSelectedFeedId) || filteredFeeds[0] || null;
  const surfLabel = surf === "moments" ? (lbls.moments || "动态流") : (surf === "articles" ? (lbls.articles || "文章阅读") : (lbls.other || "收藏与其他"));
  if (!filteredFeeds.length) {
    return `<div class="empty"><strong>暂无${esc(surfLabel)}记录</strong>由已安装的社区连接器推送至本地总线后，将自动归档在此分区。</div>`;
  }
  return filteredFeeds.map(it => {
    const on = selFeed && selFeed.id === it.id;
    const isAllow = it.privacy_tier !== "local_only";
    const metaLine = surf === "articles"
      ? `${it.account_name || surfLabel} · ${fmtNum(it.char_count || 0)} 字${(it.chunk_count || 1) > 1 ? `（拼合 ${it.chunk_count} 屏）` : ""}`
      : `${it.author || it.surface_label || surfLabel}${it.time_hint ? ` · ${it.time_hint}` : ""}`;
    return `<button class="mid-item ${on ? "on" : ""}" style="flex-direction:column;align-items:flex-start;gap:4px;" onclick="STATE.wxSelectedFeedId='${esc(it.id)}'; STATE.showChatConfig=false; STATE.showChatPaste=false; renderChannels();">
      <div style="width:100%;display:flex;align-items:center;justify-content:space-between;gap:6px;">
        <span style="font-size:12.5px;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(it.title || it.author || "内容记录")}</span>
        <span class="dot ${isAllow ? "ok" : "amber"}" title="${isAllow ? "已放行 Agent" : "仅本机私密"}"></span>
      </div>
      <div style="font-size:11.5px;color:var(--fg-2);display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;">${esc((it.text || "").slice(0, 110))}</div>
      <div style="font-size:10.5px;color:var(--muted);width:100%;display:flex;justify-content:space-between;gap:6px;">
        <span>${esc(metaLine)}</span>
        <span class="mono">${esc(fmtTimeShort(it.last_t_start || it.t_start))}</span>
      </div>
    </button>`;
  }).join("");
}

function setSessionQuery(q) {
  STATE.sessionQuery = String(q || "");
  const listEl = document.getElementById("wxMidList");
  const activeCh = ((STATE.channels || {}).channels || []).find(c => c.source === STATE.selectedChannel);
  if (listEl && STATE.channels) {
    listEl.innerHTML = (STATE.wxSurface || "chat") === "chat"
      ? buildConnectorMidListHtml(STATE.channels, activeCh ? activeCh.source : null)
      : buildConnectorFeedListHtml(activeCh);
  } else {
    renderChannels();
  }
}

function sessionAvatarLabel(s) {
  if (s.is_group) {
    return `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M23 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/></svg>`;
  }
  const ch = Array.from(String(s.session_name || "聊").trim())[0] || "聊";
  return esc(ch.toUpperCase());
}

function buildConnectorMidListHtml(data, sourceFilter) {
  const alCfg = data.chat_allowlist || {};
  const allowSet = new Set((alCfg.allow_sessions || []).map(x => String(x)));
  const pmap = alCfg.project_map || {};
  const allSessions = sourceFilter ? (data.im_sessions || []).filter(s => s.source === sourceFilter) : (data.im_sessions || []);
  const q = STATE.sessionQuery.trim().toLowerCase();

  const filtered = allSessions.filter(s => {
    const allowed = allowSet.has(s.session_id) || s.privacy_tier !== "local_only";
    if (STATE.sessionFilter === "local_only" && allowed) return false;
    if (STATE.sessionFilter === "shareable" && !allowed) return false;
    if (q) {
      const hay = `${s.session_name || ""} ${pmap[s.session_id] || s.project || ""}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  if (!filtered.length) {
    return `<div class="empty" style="padding:36px 16px;"><strong>${allSessions.length ? "无匹配会话" : "暂无收录会话"}</strong>${allSessions.length ? "试试切换筛选条件" : "启动连接器采集进程或导入本地导出文件即可查看"}</div>`;
  }

  return filtered.map(s => {
    const allowed = allowSet.has(s.session_id) || s.privacy_tier !== "local_only";
    const isSel = STATE.batchMode
      ? Boolean((STATE.batchSelectedIds || {})[s.session_id])
      : (STATE.previewSessionId === s.session_id && !STATE.showChatConfig && !STATE.showChatPaste && !STATE.showChatDistill);
    const projVal = pmap[s.session_id] || s.project || "";
    const clickAttr = STATE.batchMode
      ? `toggleBatchSession('${esc(s.session_id)}')`
      : `openPluginSession('${esc(s.session_id)}')`;
    return `
      <button class="mid-item ${isSel ? "on" : ""}" onclick="${clickAttr}">
        ${STATE.batchMode
          ? `<input type="checkbox" ${isSel ? "checked" : ""} onclick="event.stopPropagation(); toggleBatchSession('${esc(s.session_id)}');" style="width:15px;height:15px;flex:none;cursor:pointer;" />`
          : `<div class="sess-av ${allowed ? "ok" : "amber"}" style="width:32px;height:32px;border-radius:9px;font-size:12px;">${sessionAvatarLabel(s)}</div>`}
        <div class="row-who">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:6px;">
            <span style="font-size:13px;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(s.session_name)}</span>
            <span class="mono" style="font-size:11px;color:var(--muted);flex:none;">${fmtNum(s.message_count)}</span>
          </div>
          <div style="display:flex;align-items:center;gap:6px;margin-top:2px;font-size:11.5px;color:var(--muted);">
            <span class="dot ${allowed ? "ok" : "amber"}"></span>
            <span>${allowed ? "已放行" : "仅本机"}</span>
            ${s.is_group ? `<span>· 群聊</span>` : ""}
            ${projVal ? `<span style="color:var(--accent);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">· ${esc(projVal)}</span>` : ""}
          </div>
        </div>
      </button>`;
  }).join("");
}

function renderConnectorDistillDrawer(pluginCh, curSession) {
  const data = STATE.distillData || { items: [], scanned_messages: 0, pending_episodes: 0, by_kind: {} };
  const items = data.items || [];
  const checkedMap = STATE.distillChecked || {};
  const selectedCount = items.filter(it => Boolean(checkedMap[it.raw_id])).length;
  const scopeIsAll = STATE.distillScope === "all" || !curSession;
  const scopeTitle = scopeIsAll ? `${pluginCh.product_name} · 全部会话` : curSession.session_name;
  const kindOpts = [
    ["decision", "决策"],
    ["commitment", "承诺 / 待办"],
    ["workflow", "工作流"],
    ["preference", "偏好"],
    ["fact", "事实"],
    ["person", "人物关系"],
    ["episode_note", "情景摘要"],
  ];

  const cardsHtml = STATE.distillLoading
    ? `<div class="empty">正在本地扫描高信号对话…</div>`
    : (items.length
        ? `<div style="max-width:740px;margin:0 auto;display:flex;flex-direction:column;gap:12px;">
            ${items.map((it, idx) => {
              const isCk = Boolean(checkedMap[it.raw_id]);
              const cid = `dst_${idx}`;
              const tone = it.target_type === "decision" ? "accent" : (it.target_type === "commitment" ? "amber" : (it.target_type === "workflow" ? "violet" : "sky"));
              return `
                <div class="list" style="${isCk ? "border-color:var(--accent);box-shadow:0 0 0 1px color-mix(in srgb, var(--accent) 26%, transparent);" : ""}">
                  <div class="list-pad" style="display:flex;flex-direction:column;gap:8px;">
                    <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
                      <label style="display:inline-flex;align-items:center;gap:7px;cursor:pointer;font-size:12px;font-weight:600;">
                        <input type="checkbox" ${isCk ? "checked" : ""} onchange="toggleDistillItem('${esc(it.raw_id)}')" />
                        <span class="kind-pill ${tone}">${esc(it.signal_reason || it.kind_label)}</span>
                        <span style="color:var(--fg-2);">${esc(it.session_name || "")}</span>
                        <span style="color:var(--muted);font-weight:400;">· ${esc(it.actor || "")} · ${esc(fmtTimeShort(it.t_start))}</span>
                      </label>
                      <select id="${cid}_kind" style="height:26px;font-size:11.5px;">
                        ${kindOpts.map(([k, lbl]) => `<option value="${k}" ${it.target_type === k ? "selected" : ""}>${lbl}</option>`).join("")}
                      </select>
                    </div>
                    <input id="${cid}_title" type="text" style="width:100%;font-size:13px;font-weight:600;" value="${esc(it.title)}" placeholder="记忆标题…" />
                    <textarea id="${cid}_body" rows="2" style="width:100%;font-size:12.5px;line-height:1.5;">${esc(it.body)}</textarea>
                    <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
                      <input id="${cid}_proj" type="text" style="width:140px;height:26px;font-size:11.5px;" value="${esc(it.project || "")}" placeholder="归属项目（可选）" />
                      <select id="${cid}_scope" style="height:26px;font-size:11.5px;">
                        <option value="project" ${it.scope === "project" ? "selected" : ""}>项目内生效</option>
                        <option value="global" ${it.scope === "global" ? "selected" : ""}>全局生效</option>
                        <option value="ephemeral" ${it.scope === "ephemeral" ? "selected" : ""}>短期 7 天</option>
                      </select>
                      <select id="${cid}_priv" style="height:26px;font-size:11.5px;">
                        <option value="shareable" selected>Agent 可见（放行）</option>
                        <option value="local_only">仅本机私密</option>
                      </select>
                      <span class="mono" style="font-size:10.5px;color:var(--faint);margin-left:auto;" title="严格绑定原始消息证据 ID">证据 ${esc(it.raw_id)}</span>
                    </div>
                  </div>
                </div>`;
            }).join("")}
          </div>`
        : `<div class="empty" style="max-width:520px;margin:28px auto;">
            <strong>近 ${STATE.distillDays || 14} 天暂无待沉淀的高信号候选</strong>
            已沉淀过的消息会自动跳过。你可以扩大扫描范围，或一键复制对话交给 Claude / Cursor 做深度总结。
            <div style="margin-top:12px;display:flex;justify-content:center;gap:8px;flex-wrap:wrap;">
              ${!scopeIsAll ? `<button class="pill sm outline" onclick="openConnectorDistill('${esc(pluginCh.source)}', 'all', 30)">扫描全部会话（近 30 天）</button>` : ""}
              <button class="pill sm primary" onclick="copyDistillPromptForAgent('${esc(pluginCh.product_name)}', '${esc(curSession ? curSession.session_name : "")}')">复制给 Agent 深度整理</button>
            </div>
          </div>`);

  return `
    <div class="detail-head">
      <div style="min-width:0;">
        <div style="font-size:15px;font-weight:650;display:flex;align-items:center;gap:7px;flex-wrap:wrap;">
          <span>✦ 高信号记忆提炼</span>
          <span class="chip accent">${esc(scopeTitle)}</span>
        </div>
        <div style="font-size:11.5px;color:var(--muted);margin-top:2px;">
          零外部大模型 · 已扫描 ${fmtNum(data.scanned_messages || 0)} 条消息，筛出 ${fmtNum(items.length)} 条候选（待沉淀情景 ${fmtNum(data.pending_episodes || 0)} 个）
        </div>
      </div>
      <div style="display:flex;align-items:center;gap:7px;flex-wrap:wrap;">
        <button class="pill sm outline" onclick="STATE.showChatDistill=false; renderChannels();">← 返回对话</button>
        <button class="pill sm outline" onclick="copyDistillPromptForAgent('${esc(pluginCh.product_name)}', '${esc(curSession ? curSession.session_name : "")}')">复制给 Agent</button>
        <button class="pill sm primary" ${selectedCount ? "" : "disabled"} onclick="commitDistilledMemories('${esc(pluginCh.source)}')">确认沉淀 (${selectedCount})</button>
      </div>
    </div>
    <div style="padding:9px 22px;background:var(--card-2);border-bottom:1px solid var(--line);display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;flex:none;">
      <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
        <div class="sub-seg">
          ${curSession ? `<button class="${!scopeIsAll ? "on" : ""}" onclick="openConnectorDistill('${esc(pluginCh.source)}', 'session', ${STATE.distillDays || 14})">当前会话</button>` : ""}
          <button class="${scopeIsAll ? "on" : ""}" onclick="openConnectorDistill('${esc(pluginCh.source)}', 'all', ${STATE.distillDays || 14})">全部会话</button>
        </div>
        <div class="sub-seg">
          <button class="${(STATE.distillDays || 14) === 7 ? "on" : ""}" onclick="openConnectorDistill('${esc(pluginCh.source)}', '${scopeIsAll ? "all" : "session"}', 7)">近 7 天</button>
          <button class="${(STATE.distillDays || 14) === 14 ? "on" : ""}" onclick="openConnectorDistill('${esc(pluginCh.source)}', '${scopeIsAll ? "all" : "session"}', 14)">近 14 天</button>
          <button class="${(STATE.distillDays || 14) === 30 ? "on" : ""}" onclick="openConnectorDistill('${esc(pluginCh.source)}', '${scopeIsAll ? "all" : "session"}', 30)">近 30 天</button>
        </div>
      </div>
      <div style="display:flex;align-items:center;gap:6px;">
        <button class="pill sm outline" onclick="distillSelectAll(true)">全选</button>
        <button class="pill sm outline" onclick="distillSelectAll(false)">清空</button>
        <button class="pill sm outline" onclick="loadConnectorDistillCandidates('${esc(pluginCh.source)}')">重新扫描</button>
      </div>
    </div>
    <div class="detail-scroll">${cardsHtml}</div>
  `;
}

function renderPluginSettingsDrawer(pluginCh) {
  const schema = pluginCh.settings_schema || [];
  const cfg = pluginCh.config || {};
  const ds = pluginCh.daemon_status || {};
  const acts = pluginCh.actions || [];
  const fullPlugin = ((STATE.plugins || {}).plugins || []).find(p => p.id === pluginCh.plugin_id) || {};
  const groups = {};
  schema.forEach(f => {
    const g = f.group || "插件设置";
    if (!groups[g]) groups[g] = [];
    groups[g].push(f);
  });

  const renderField = (f) => {
    const fid = `plcfg_${safeDomId(f.key)}`;
    const curVal = cfg[f.key] !== undefined ? cfg[f.key] : f.default;
    if (f.type === "boolean") {
      return `<div class="cfg-row">
        <div>
          <div style="font-size:13px;font-weight:580;">${esc(f.label)}</div>
          ${f.description ? `<div style="font-size:11.5px;color:var(--muted);margin-top:2px;">${esc(f.description)}</div>` : ""}
        </div>
        <input id="${fid}" data-plkey="${esc(f.key)}" data-pltype="boolean" type="checkbox" ${curVal ? "checked" : ""} />
      </div>`;
    }
    if (f.type === "string_list") {
      const txt = Array.isArray(curVal) ? curVal.join(", ") : String(curVal || "");
      return `<div class="list-pad" style="border-top:1px solid var(--line-2);">
        <div style="font-size:12px;font-weight:600;margin-bottom:4px;">${esc(f.label)}</div>
        ${f.description ? `<div style="font-size:11px;color:var(--muted);margin-bottom:5px;">${esc(f.description)}</div>` : ""}
        <input id="${fid}" data-plkey="${esc(f.key)}" data-pltype="string_list" type="text" style="width:100%;" value="${esc(txt)}" />
      </div>`;
    }
    if (f.type === "text") {
      const txt = Array.isArray(curVal) ? curVal.join("\n") : String(curVal || "");
      return `<div class="list-pad" style="border-top:1px solid var(--line-2);">
        <div style="font-size:12px;font-weight:600;margin-bottom:4px;">${esc(f.label)}</div>
        ${f.description ? `<div style="font-size:11px;color:var(--muted);margin-bottom:5px;">${esc(f.description)}</div>` : ""}
        <textarea id="${fid}" data-plkey="${esc(f.key)}" data-pltype="text" rows="2" style="width:100%;">${esc(txt)}</textarea>
      </div>`;
    }
    return `<div class="list-pad" style="border-top:1px solid var(--line-2);">
      <div style="font-size:12px;font-weight:600;margin-bottom:4px;">${esc(f.label)}</div>
      ${f.description ? `<div style="font-size:11px;color:var(--muted);margin-bottom:5px;">${esc(f.description)}</div>` : ""}
      <input id="${fid}" data-plkey="${esc(f.key)}" data-pltype="string" type="text" style="width:100%;" value="${esc(String(curVal ?? ""))}" />
    </div>`;
  };

  return `
    <div class="detail-head">
      <div>
        <div style="font-size:15px;font-weight:650;">${esc(pluginCh.product_name)} · 连接器设置</div>
        <div style="font-size:12px;color:var(--muted);margin-top:2px;">社区插件 <code>${esc(pluginCh.plugin_id)}</code> · 独立进程运行，与主引擎物理隔离</div>
      </div>
      <div style="display:flex;gap:8px;">
        <button class="pill sm outline" onclick="STATE.showChatConfig=false; renderChannels();">← 返回视图</button>
        <button class="pill sm primary" onclick="savePluginDynamicConfig('${esc(pluginCh.plugin_id)}')">保存配置</button>
      </div>
    </div>
    <div class="detail-scroll" id="pluginDynCfgForm">
      <div style="max-width:680px;margin:0 auto;display:flex;flex-direction:column;gap:14px;">
        ${pluginCh.disclaimer ? `<div class="mem-fb-note warn" style="margin-top:0;"><strong>社区连接器免责声明</strong><span>· ${esc(pluginCh.disclaimer)}</span></div>` : ""}
        ${ds.configured ? `
          <div class="list">
            <div class="cfg-row">
              <div>
                <div style="font-size:13px;font-weight:600;">独立后台采集进程</div>
                <div style="font-size:11.5px;color:var(--muted);margin-top:2px;">${ds.running ? `正在运行（PID ${ds.pid}），通过本地总线推送事件` : "当前已停止；点击右侧启动由插件自行采集"}${ds.permissions_hint ? ` · ${esc(ds.permissions_hint)}` : ""}</div>
              </div>
              ${ds.running
                ? `<button class="pill sm danger" onclick="togglePluginDaemon('${esc(pluginCh.plugin_id)}', false)">停止进程</button>`
                : `<button class="pill sm primary" onclick="togglePluginDaemon('${esc(pluginCh.plugin_id)}', true)">启动进程</button>`}
            </div>
            ${fullPlugin.log_tail ? `<div class="list-pad" style="border-top:1px solid var(--line-2);"><div style="font-size:11px;font-weight:600;color:var(--muted);margin-bottom:5px;">最近运行日志</div><pre class="code-pre" style="max-height:130px;">${esc(fullPlugin.log_tail)}</pre></div>` : ""}
          </div>
        ` : ""}

        ${Object.entries(groups).map(([gName, fields]) => `
          <div class="list">
            <div style="padding:9px 14px;font-size:11.5px;font-weight:650;color:var(--muted);background:var(--card-2);border-bottom:1px solid var(--line-2);">${esc(gName)}</div>
            ${fields.map(renderField).join("")}
          </div>
        `).join("")}

        ${acts.length ? `
          <div class="list">
            <div class="list-pad" style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
              <span style="font-size:12.5px;font-weight:600;">连接器快捷操作</span>
              <div style="display:flex;gap:7px;flex-wrap:wrap;">
                ${acts.map(a => `<button class="pill sm outline" onclick="runPluginAction('${esc(pluginCh.plugin_id)}', '${esc(a.id)}', '${esc(a.label)}')">${esc(a.label)}</button>`).join("")}
              </div>
            </div>
          </div>
        ` : ""}
      </div>
    </div>
  `;
}

function renderChannels() {
  const el = document.getElementById("tab-channels");
  if (!el) return;
  const data = STATE.channels;
  if (!data) { el.innerHTML = `<div class="canvas-pad"><div class="list"><div class="empty">加载来源状态中…</div></div></div>`; return; }

  const all = data.channels || [];
  const isReserved = c => c.category === "reserved" || c.category === "planned";
  const alCfg = data.chat_allowlist || {};
  const allowSet = new Set((alCfg.allow_sessions || []).map(x => String(x)));
  const pmap = alCfg.project_map || {};
  const browserDoc = (data.doctors || {}).browser || {};
  const bCfg = data.browser_config || {};
  const bBreak = data.browser_breakdown || {};
  const bKinds = bBreak.by_kind || {};
  const extPath = data.browser_ext_dist_path || "";
  const profiles = browserDoc.profiles || [];

  const activeCh = all.find(c => c.source === STATE.selectedChannel) || all.find(c => c.source === "browser") || all[0];
  const selSrc = activeCh ? activeCh.source : "browser";

  // Generic Manifest-Driven Workspace for ANY installed Community Connector Plugin!
  if (activeCh && activeCh.is_plugin) {
    const views = activeCh.ui_views || ["raw_stream"];
    if (!views.includes("im_threads")) {
      el.innerHTML = renderRawStreamPluginWorkspace(activeCh);
      return;
    }
    const sessions = (data.im_sessions || []).filter(s => s.source === activeCh.source);
    const allowedCount = sessions.filter(s => allowSet.has(s.session_id) || s.privacy_tier !== "local_only").length;
    const localCount = sessions.length - allowedCount;
    const cur = sessions.find(s => s.session_id === STATE.previewSessionId) || sessions[0] || null;
    const curAllowed = cur ? (allowSet.has(cur.session_id) || cur.privacy_tier !== "local_only") : false;
    const curProj = cur ? (pmap[cur.session_id] || cur.project || "") : "";
    const curPid = cur ? `improj_${cur.session_id.replace(/[^a-zA-Z0-9_-]/g, "_")}` : "";
    const curMid = cur ? `immerge_${cur.session_id.replace(/[^a-zA-Z0-9_-]/g, "_")}` : "";
    const curMname = cur ? `immergename_${cur.session_id.replace(/[^a-zA-Z0-9_-]/g, "_")}` : "";
    const others = cur ? sessions.filter(o => o.session_id !== cur.session_id) : [];

    const caps = new Set(activeCh.capabilities || []);
    const lbls = activeCh.surface_labels || {};
    const acts = activeCh.actions || [];
    const ds = activeCh.daemon_status || {};

    const importMenuHtml = STATE.showChatImportMenu ? `
      <div class="pop-menu">
        ${acts.map(a => `<button class="pop-item" onclick="STATE.showChatImportMenu=false; runPluginAction('${esc(activeCh.plugin_id)}', '${esc(a.id)}', '${esc(a.label)}');"><span>${esc(a.label)}</span><span class="pop-item-sub">插件</span></button>`).join("")}
        <button class="pop-item" onclick="STATE.showChatImportMenu=false; openConnectorDistill('${esc(activeCh.source)}', 'all', 14);"><span>✦ 提炼全部会话高信号记忆</span><span class="pop-item-sub">沉淀</span></button>
        <button class="pop-item" onclick="STATE.showChatImportMenu=false; runConnectorDedupe('${esc(activeCh.source)}');"><span>去重清理（折叠重复回声）</span><span class="pop-item-sub">维护</span></button>
        ${caps.has("paste_import") ? `<button class="pop-item" onclick="STATE.showChatImportMenu=false; STATE.showChatPaste=true; STATE.showChatConfig=false; STATE.showChatDistill=false; renderChannels();"><span>粘贴聊天文本</span><span class="pop-item-sub">文本</span></button>` : ""}
        ${caps.has("archive_import") ? `<button class="pop-item" onclick="STATE.showChatImportMenu=false; document.getElementById('chatFileInput')?.click();"><span>导入导出文件 / ZIP</span><span class="pop-item-sub">JSON · CSV</span></button>` : ""}
        <div class="pop-sep"></div>
        <button class="pop-item" onclick="STATE.showChatImportMenu=false; switchTab('plugins');"><span>管理社区插件</span><span class="pop-item-sub">连接器</span></button>
      </div>` : "";

    let rightHtml = "";
    if (STATE.showChatConfig) {
      rightHtml = renderPluginSettingsDrawer(activeCh);
    } else if (STATE.showChatDistill) {
      rightHtml = renderConnectorDistillDrawer(activeCh, cur);
    } else if (STATE.showChatPaste) {
      rightHtml = `
        <div class="detail-head">
          <div>
            <div style="font-size:15px;font-weight:650;">粘贴对话记录</div>
            <div style="font-size:12px;color:var(--muted);margin-top:2px;">导入本地复制或导出的纯文本对话，默认仅本机私密</div>
          </div>
          <button class="pill sm outline" onclick="STATE.showChatPaste=false; renderChannels();">← 返回视图</button>
        </div>
        <div class="detail-scroll">
          <div style="max-width:680px;margin:0 auto;">
            <div class="list">
              <div class="list-pad">
                <div class="grid-2" style="margin-bottom:10px;">
                  <input id="wxPasteName" type="text" placeholder="会话或群名称（选填）" />
                  <input id="wxPasteProj" type="text" placeholder="归属项目（选填，如 raw-memory）" />
                </div>
                <textarea id="wxPasteText" rows="9" style="width:100%;" placeholder="粘贴多条带时间行的对话文本…"></textarea>
                <div style="display:flex;justify-content:space-between;align-items:center;margin-top:12px;gap:8px;flex-wrap:wrap;">
                  <label style="font-size:12px;color:var(--muted);display:flex;align-items:center;gap:6px;"><input id="wxPasteAllow" type="checkbox" /> 导入后立即放行给 Agent</label>
                  <button class="pill sm primary" onclick="submitConnectorPaste()">解析并导入</button>
                </div>
              </div>
            </div>
          </div>
        </div>
      `;
    } else if (cur) {
      const isMerging = STATE.mergeSessionId === cur.session_id;
      const msgs = STATE.previewSessionId === cur.session_id ? (STATE.previewMessages || []) : [];
      rightHtml = `
        <div class="detail-head">
          <div style="min-width:0;">
            <div style="font-size:15px;font-weight:650;display:flex;align-items:center;gap:7px;flex-wrap:wrap;">
              <span>${esc(cur.session_name)}</span>
              ${cur.is_group ? `<span class="chip">群聊</span>` : ""}
              ${curProj ? `<span class="chip accent">${esc(curProj)}</span>` : ""}
            </div>
            <div style="font-size:11.5px;color:var(--muted);margin-top:2px;">共 ${fmtNum(cur.message_count)} 条本机消息 · ${curAllowed ? "已对 Agent 生效" : "仅本机私密隔离"}</div>
          </div>
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
            <button class="pill sm outline" onclick="openConnectorDistill('${esc(activeCh.source)}', 'session', 14)">✦ 提炼记忆</button>
            ${others.length ? `<button class="pill sm outline ${isMerging ? "selected" : ""}" onclick="toggleMergeChatSession('${esc(cur.session_id)}')">${isMerging ? "取消合并" : "合并会话"}</button>` : ""}
            <div style="display:inline-flex;align-items:center;gap:8px;padding:3px 6px 3px 10px;border-radius:999px;background:var(--pill);border:1px solid var(--line);">
              <span style="font-size:11.5px;font-weight:500;">${curAllowed ? "已放行 Agent" : "仅本机私密"}</span>
              <button class="switch ${curAllowed ? "on" : ""}" role="switch" aria-checked="${curAllowed}" onclick="toggleChatAllow('${esc(cur.session_id)}', ${!curAllowed}, '${curPid}')"></button>
            </div>
            <button class="pill sm danger" onclick="deleteChatSession('${esc(cur.session_id)}', '${esc(cur.session_name)}')">删除</button>
          </div>
        </div>

        ${isMerging ? `
          <div style="padding:10px 22px;background:var(--card-2);border-bottom:1px solid var(--line);display:flex;align-items:center;gap:8px;flex-wrap:wrap;flex:none;">
            <span style="font-size:12px;color:var(--fg-2);">将「<strong>${esc(cur.session_name)}</strong>」永久合并到：</span>
            <select id="${curMid}" style="height:28px;font-size:12px;max-width:240px;">
              ${others.map(o => `<option value="${esc(o.session_id)}">${esc(o.session_name)}（${fmtNum(o.message_count)} 条）</option>`).join("")}
            </select>
            <input id="${curMname}" type="text" style="width:170px;height:28px;font-size:12px;" placeholder="合并后显示名（可选）" />
            <button class="pill sm primary" onclick="confirmMergeChatSession('${esc(cur.session_id)}', '${curMid}', '${curMname}')">确认合并</button>
          </div>` : ""}

        <div class="detail-scroll">
          ${STATE.previewLoading
            ? `<div class="empty">加载对话内容中…</div>`
            : (msgs.length
                ? `<div style="max-width:720px;margin:0 auto;display:flex;flex-direction:column;gap:9px;">
                    ${msgs.map(m => {
                      const isSelf = String(m.actor || "").toLowerCase() === "self" || m.actor === "我";
                      return `<div class="msg-item ${isSelf ? "self" : ""}">
                        <div class="msg-who">${esc(isSelf ? "我" : (m.actor || "对方"))} ${m.t_start ? `· ${esc(fmtTimeShort(m.t_start))}` : ""}</div>
                        <div style="white-space:pre-wrap;word-break:break-word;">${esc(m.text)}</div>
                      </div>`;
                    }).join("")}
                  </div>`
                : `<div class="empty"><strong>点击左侧会话查看最近消息</strong>或者等待社区连接器推送新消息。</div>`)}
        </div>

        <div class="detail-foot">
          <div style="display:flex;align-items:center;gap:7px;flex-wrap:wrap;">
            <span style="font-size:11.5px;color:var(--muted);">归属项目</span>
            <input id="${curPid}" type="text" style="width:138px;height:26px;font-size:12px;" value="${esc(curProj)}" placeholder="如 raw-memory" />
            <button class="pill sm" onclick="toggleChatAllow('${esc(cur.session_id)}', ${curAllowed}, '${curPid}')">保存</button>
            <span class="mono" style="font-size:10.5px;color:var(--faint);margin-left:6px;">${esc(cur.session_id)}</span>
          </div>
          <button class="pill sm outline" onclick="copySessionContext('${esc(cur.session_name)}')">复制这段对话给 Agent</button>
        </div>
      `;
    } else {
      rightHtml = `<div class="detail-scroll"><div class="empty"><strong>${esc(activeCh.product_name)} 已就绪</strong>点右上角「设置」启动插件后台进程或点「+ 操作」导入历史记录。</div></div>`;
    }

    const wxFeeds = STATE.wxFeeds || { counts: {}, articles: [], items: [] };
    const wfCnt = wxFeeds.counts || {};
    const otherCnt = (wfCnt.favorites || 0) + (wfCnt.channels || 0) + (wfCnt.miniprogram || 0);
    const hasMultiSurface = views.includes("social_feed") || views.includes("article_reader") || views.includes("other_feeds");
    const surf = hasMultiSurface ? (STATE.wxSurface || "chat") : "chat";
    let midListHtml = buildConnectorMidListHtml(data, activeCh.source);

    if (surf !== "chat") {
      midListHtml = buildConnectorFeedListHtml(activeCh);
      const q = (STATE.sessionQuery || "").trim().toLowerCase();
      const rawFeedList = surf === "articles"
        ? (wxFeeds.articles || [])
        : (wxFeeds.items || []).filter(it => surf === "moments" ? it.surface === "moments" : it.surface !== "moments");
      const filteredFeeds = rawFeedList.filter(it => {
        if (STATE.sessionFilter === "shareable" && it.privacy_tier === "local_only") return false;
        if (STATE.sessionFilter === "local_only" && it.privacy_tier !== "local_only") return false;
        if (!q) return true;
        return `${it.title || ""} ${it.author || ""} ${it.account_name || ""} ${it.text || ""}`.toLowerCase().includes(q);
      });
      const selFeed = filteredFeeds.find(x => x.id === STATE.wxSelectedFeedId) || filteredFeeds[0] || null;
      if (selFeed && STATE.wxSelectedFeedId !== selFeed.id) STATE.wxSelectedFeedId = selFeed.id;

      if (!STATE.showChatConfig && !STATE.showChatPaste && !STATE.showChatDistill) {
        if (selFeed) {
          const isAllow = selFeed.privacy_tier !== "local_only";
          const nextTier = isAllow ? "local_only" : "shareable";
          const fSurf = selFeed.surface || (surf === "articles" ? "articles" : "moments");
          const sLbl = surf === "articles" ? (lbls.articles || "文章阅读") : (surf === "moments" ? (lbls.moments || "动态流") : (selFeed.surface_label || lbls.other || "收藏"));
          rightHtml = `
            <div class="detail-head">
              <div style="min-width:0;">
                <div style="font-size:15px;font-weight:650;display:flex;align-items:center;gap:7px;flex-wrap:wrap;">
                  <span class="kind-pill ${surf === "articles" ? "sky" : (surf === "moments" ? "amber" : "violet")}">${esc(sLbl)}</span>
                  <span>${esc(selFeed.title || selFeed.author || "内容详情")}</span>
                </div>
                <div style="font-size:11.5px;color:var(--muted);margin-top:3px;">
                  ${surf === "articles"
                    ? `${esc(selFeed.account_name || sLbl)} · 共 ${fmtNum(selFeed.char_count || 0)} 字（自动拼合 ${selFeed.chunk_count || 1} 屏） · ${isAllow ? "已对 Agent 生效" : "仅本机私密"}`
                    : `${esc(selFeed.author || "作者")}${selFeed.time_hint ? ` · ${esc(selFeed.time_hint)}` : ""} · ${esc(fmtTimeShort(selFeed.t_start))} · ${isAllow ? "已对 Agent 生效" : "仅本机私密"}`}
                </div>
              </div>
              <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
                <button class="pill sm outline" onclick="promoteSelectedConnectorFeed('${esc(selFeed.id)}', '${esc(fSurf)}')">✦ 沉淀为记忆</button>
                <div style="display:inline-flex;align-items:center;gap:8px;padding:3px 6px 3px 10px;border-radius:999px;background:var(--pill);border:1px solid var(--line);">
                  <span style="font-size:11.5px;font-weight:500;">${isAllow ? "已放行 Agent" : "仅本机私密"}</span>
                  <button class="switch ${isAllow ? "on" : ""}" role="switch" aria-checked="${isAllow}" onclick="toggleConnectorFeedPrivacy('${esc(selFeed.id)}', '${esc(fSurf)}', '${nextTier}')"></button>
                </div>
                <button class="pill sm danger" onclick="deleteConnectorFeed('${esc(selFeed.id)}')">删除</button>
              </div>
            </div>
            <div class="detail-scroll">
              <div class="wx-article-body">${esc(selFeed.text || "（暂无正文文本）")}</div>
              ${selFeed.url ? `<div style="max-width:720px;margin:10px auto 0;font-size:12px;"><a href="${esc(selFeed.url)}" target="_blank" rel="noopener">${esc(selFeed.url)}</a></div>` : ""}
            </div>
          `;
        } else {
          rightHtml = `<div class="detail-scroll"><div class="empty"><strong>该分区暂无内容</strong>启动连接器后台采集进程后，浏览产生的新内容会自动推送归档到这里。</div></div>`;
        }
      }
    }

    el.innerHTML = `
      <div class="split-pane">
        <div class="mid-col">
          <div class="mid-head">
            <div class="mid-head-top">
              <div style="display:flex;align-items:center;gap:7px;min-width:0;">
                <span class="mid-title" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(activeCh.product_name)}</span>
                <span class="dot ${ds.running ? "ok" : "amber"}" title="${ds.running ? "插件进程运行中" : "插件进程未启动"}"></span>
              </div>
              <div style="display:flex;align-items:center;gap:5px;flex:none;">
                <button class="pill sm outline ${STATE.showChatConfig ? "selected" : ""}" onclick="STATE.showChatConfig=!STATE.showChatConfig; STATE.showChatPaste=false; STATE.showChatDistill=false; STATE.showChatImportMenu=false; renderChannels();">设置</button>
                <div class="pop-wrap">
                  <button class="pill sm primary" onclick="STATE.showChatImportMenu=!STATE.showChatImportMenu; renderChannels();">+ 操作 ▾</button>
                  ${importMenuHtml}
                </div>
                <input id="chatFileInput" type="file" accept=".json,.jsonl,.csv,.txt,.md,.html,.htm,.zip" style="display:none;" onchange="uploadChatExport(this)" />
              </div>
            </div>
            ${hasMultiSurface ? `
              <div class="sub-seg" style="width:100%;display:grid;grid-template-columns:repeat(4,1fr);">
                <button class="${surf === "chat" ? "on" : ""}" onclick="setConnectorSurface('chat')">${esc(lbls.chat || "会话")} ${sessions.length}</button>
                <button class="${surf === "moments" ? "on" : ""}" onclick="setConnectorSurface('moments')">${esc(lbls.moments || "动态")}${wfCnt.moments ? ` ${wfCnt.moments}` : ""}</button>
                <button class="${surf === "articles" ? "on" : ""}" onclick="setConnectorSurface('articles')">${esc(lbls.articles || "文章")}${wfCnt.articles ? ` ${wfCnt.articles}` : ""}</button>
                <button class="${surf === "other" ? "on" : ""}" onclick="setConnectorSurface('other')">${esc(lbls.other || "其他")}${otherCnt ? ` ${otherCnt}` : ""}</button>
              </div>
            ` : ""}
            <input type="text" style="width:100%;height:29px;font-size:12px;" value="${esc(STATE.sessionQuery)}" oninput="setSessionQuery(this.value)" placeholder="搜索会话、标题或正文…" />
            <div class="sub-seg" style="width:100%;display:grid;grid-template-columns:repeat(3,1fr);">
              <button class="${STATE.sessionFilter === "all" ? "on" : ""}" onclick="setSessionFilter('all')">全部${surf === "chat" ? ` ${sessions.length}` : ""}</button>
              <button class="${STATE.sessionFilter === "local_only" ? "on" : ""}" onclick="setSessionFilter('local_only')">仅本机${surf === "chat" ? ` ${localCount}` : ""}</button>
              <button class="${STATE.sessionFilter === "shareable" ? "on" : ""}" onclick="setSessionFilter('shareable')">已放行${surf === "chat" ? ` ${allowedCount}` : ""}</button>
            </div>
            ${surf === "chat" ? `
              <div style="display:flex;align-items:center;justify-content:space-between;gap:5px;">
                <button class="pill sm outline ${STATE.batchMode ? "selected" : ""}" style="flex:1;" onclick="toggleBatchMode()">${STATE.batchMode ? "退出批量" : "批量管理"}</button>
                <button class="pill sm outline" style="flex:1;" onclick="runConnectorDedupe('${esc(activeCh.source)}')">去重清理</button>
                <button class="pill sm outline ${STATE.showChatDistill ? "selected" : ""}" style="flex:1;" onclick="openConnectorDistill('${esc(activeCh.source)}', 'all', 14)">✦ 提炼</button>
              </div>
              ${STATE.batchMode ? (() => {
                const selCount = Object.values(STATE.batchSelectedIds || {}).filter(Boolean).length;
                return `
                  <div style="padding:8px 9px;border-radius:10px;background:var(--card-2);border:1px solid var(--line);display:flex;flex-direction:column;gap:6px;">
                    <div style="display:flex;align-items:center;justify-content:space-between;gap:4px;font-size:11px;color:var(--muted);">
                      <span>已选 <strong>${selCount}</strong> 个会话</span>
                      <div style="display:flex;gap:6px;">
                        <button style="font-size:11px;color:var(--accent);" onclick="batchSelectPreset('${esc(activeCh.source)}', 'visible')">全选当前</button>
                        <button style="font-size:11px;color:var(--accent);" onclick="batchSelectPreset('${esc(activeCh.source)}', 'groups')">仅选群聊</button>
                        <button style="font-size:11px;color:var(--muted);" onclick="batchSelectPreset('${esc(activeCh.source)}', 'none')">清空</button>
                      </div>
                    </div>
                    <input id="batchProjectInput" type="text" style="width:100%;height:26px;font-size:11.5px;" value="${esc(STATE.batchProject || "")}" oninput="STATE.batchProject=this.value" placeholder="批量绑定项目（可选，留空保持不变）" />
                    <div style="display:flex;gap:5px;">
                      <button class="pill sm primary" style="flex:1;" ${selCount ? "" : "disabled"} onclick="applyBatchChatAllow(true)">放行给 Agent</button>
                      <button class="pill sm outline" style="flex:1;" ${selCount ? "" : "disabled"} onclick="applyBatchChatAllow(false)">锁回仅本机</button>
                    </div>
                  </div>`;
              })() : ""}
            ` : ""}
          </div>
          <div class="mid-scroll" id="wxMidList">${midListHtml}</div>
        </div>
        <div class="detail-col">${rightHtml}</div>
      </div>
    `;
  } else if (selSrc === "browser") {
    const recent = STATE.browserRecent || [];
    const selItem = recent.find(x => x.id === STATE.selectedBrowserId) || recent[0] || null;
    const browserProfileRows = profiles.map(p => `
      <div class="row" style="min-height:48px;">
        <div class="row-ic ${p.readable ? "ok" : "amber"}">${channelIconSvg("browser")}</div>
        <div class="row-who">
          <div class="row-title">${esc(p.browser)} <span class="chip mono">${esc(p.profile)}</span> ${p.bookmarks_available ? `<span class="chip">书签</span>` : ""}</div>
          <div class="row-sub" title="${esc(p.path)}"><span class="sub-txt">${esc(p.readable ? p.path : (p.error || p.path))}</span></div>
        </div>
        <div class="row-right"><span class="chip ${p.readable ? "ok" : "amber"}">${p.readable ? "自动同步中" : "需磁盘权限"}</span></div>
      </div>`).join("");

    el.innerHTML = `
      <div class="split-pane">
        <div class="mid-col">
          <div class="mid-head">
            <div class="mid-head-top">
              <span class="mid-title">浏览器阅读</span>
              <div style="display:flex;gap:5px;">
                <button class="pill sm outline" onclick="loadBrowserRecent()">刷新</button>
                <button class="pill sm primary" onclick="triggerChannelSync('browser', this)">同步</button>
              </div>
            </div>
            <div style="font-size:11.5px;color:var(--muted);">${browserDoc.readable_profiles || 0} 个档案可读 · ${bBreak.mv3_connected ? "MV3 扩展已连入" : "历史无锁同步中"}</div>
          </div>
          <div class="mid-scroll">
            ${recent.length ? recent.map(it => {
              const on = selItem && selItem.id === it.id;
              return `<button class="mid-item ${on ? "on" : ""}" style="flex-direction:column;align-items:flex-start;gap:3px;" onclick="STATE.selectedBrowserId='${esc(it.id)}'; renderChannels();">
                <div style="font-size:12.5px;font-weight:600;line-height:1.35;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;">${esc(it.title || it.url)}</div>
                <div style="font-size:11px;color:var(--muted);width:100%;display:flex;justify-content:space-between;gap:6px;">
                  <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(it.domain || it.browser || it.kind)}</span>
                  <span class="mono" style="flex:none;">${esc(it.kind)}</span>
                </div>
              </button>`;
            }).join("") : `<div class="empty" style="padding:36px 16px;"><strong>正在加载最近浏览</strong>或点击上方「刷新」查看。</div>`}
          </div>
        </div>

        <div class="detail-col">
          <div class="detail-head">
            <div>
              <div style="font-size:15px;font-weight:650;">Read for Agent · 浏览器通道</div>
              <div style="font-size:12px;color:var(--muted);margin-top:2px;">无锁同步多浏览器历史、书签与搜索意图；加载扩展可追加正文与划词</div>
            </div>
            <button class="pill sm outline ${STATE.showBrowserPanel ? "selected" : ""}" onclick="STATE.showBrowserPanel=!STATE.showBrowserPanel; renderChannels();">${STATE.showBrowserPanel ? "收起规则" : "过滤规则"}</button>
          </div>
          <div class="detail-scroll">
            <div style="max-width:740px;margin:0 auto;display:flex;flex-direction:column;gap:14px;">
              <div class="mini-stats">
                <div class="mini-stat"><div class="mini-stat-n">${fmtNum(bKinds.page_visit || 0)}</div><div class="mini-stat-l">浏览访问</div></div>
                <div class="mini-stat"><div class="mini-stat-n">${fmtNum((bKinds.page_read || 0) + (bKinds.page_pin || 0) + (bKinds.excerpt || 0))}</div><div class="mini-stat-l">正文与摘录</div></div>
                <div class="mini-stat"><div class="mini-stat-n">${fmtNum(bKinds.bookmark || 0)}</div><div class="mini-stat-l">书签</div></div>
                <div class="mini-stat"><div class="mini-stat-n">${fmtNum(bKinds.search_query || 0)}</div><div class="mini-stat-l">搜索词</div></div>
              </div>

              ${selItem ? `
                <div class="list">
                  <div class="list-pad">
                    <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:6px;">
                      <span class="chip">${esc(selItem.browser || selItem.kind)} · ${esc(privacyLabel(selItem.privacy_tier))}</span>
                      ${selItem.url ? `<a href="${esc(selItem.url)}" target="_blank" class="pill sm outline" style="text-decoration:none;">打开原网页 ↗</a>` : ""}
                    </div>
                    <div style="font-size:14.5px;font-weight:650;">${esc(selItem.title || selItem.url)}</div>
                    <div class="mono" style="font-size:11.5px;color:var(--muted);margin-top:3px;word-break:break-all;">${esc(selItem.url || "")}</div>
                    ${selItem.snippet ? `<div style="margin-top:10px;padding:10px 12px;border-radius:9px;background:var(--card-2);font-size:12.5px;line-height:1.6;color:var(--fg-2);">${esc(selItem.snippet)}</div>` : ""}
                  </div>
                </div>` : ""}

              ${STATE.showBrowserPanel ? `
                <div class="list">
                  <div class="list-pad">
                    <div style="font-size:13px;font-weight:600;margin-bottom:10px;">域名隐私与过滤规则</div>
                    <div class="grid-2" style="margin-bottom:10px;">
                      <div>
                        <div style="font-size:11.5px;color:var(--muted);margin-bottom:4px;">屏蔽域名（永不采集）</div>
                        <input id="brBlocked" type="text" style="width:100%;" value="${esc((bCfg.blocked_domains || []).join(", "))}" placeholder="example.com, internal.corp" />
                      </div>
                      <div>
                        <div style="font-size:11.5px;color:var(--muted);margin-bottom:4px;">仅本机域名（local_only）</div>
                        <input id="brLocalOnly" type="text" style="width:100%;" value="${esc((bCfg.local_only_domains || []).join(", "))}" placeholder="mail.company.com" />
                      </div>
                    </div>
                    <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;">
                      <div style="display:flex;align-items:center;gap:14px;font-size:12.5px;">
                        <label style="display:flex;align-items:center;gap:5px;"><input id="brSyncBm" type="checkbox" ${bCfg.sync_bookmarks !== false ? "checked" : ""} /> 同步书签</label>
                        <label style="display:flex;align-items:center;gap:5px;"><input id="brSyncSearch" type="checkbox" ${bCfg.sync_search_queries !== false ? "checked" : ""} /> 抽取搜索词</label>
                      </div>
                      <button class="pill sm primary" onclick="saveBrowserConfig()">保存规则</button>
                    </div>
                  </div>
                </div>` : ""}

              ${extPath && !bBreak.mv3_connected ? `
                <div class="list">
                  <div class="list-pad" style="display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;">
                    <div>
                      <div style="font-size:13px;font-weight:600;">加载 MV3 扩展以捕获网页正文</div>
                      <div style="font-size:12px;color:var(--muted);margin-top:2px;">在浏览器打开 <code>chrome://extensions</code> → 开发者模式 → 加载已解压扩展</div>
                    </div>
                    <button class="pill sm" onclick="copyTextVal(${esc(JSON.stringify(extPath))}, '已复制扩展目录路径')">复制扩展路径</button>
                  </div>
                </div>` : ""}

              <div class="list">${browserProfileRows || `<div class="empty">未发现本地浏览器档案</div>`}</div>
            </div>
          </div>
        </div>
      </div>
    `;
  } else if (activeCh) {
    const cnt = activeCh.counts || { total: 0, shareable: 0, local_only: 0 };
    const canSync = activeCh.collector_name && ["clipcontext", "window"].includes(activeCh.collector_name);
    el.innerHTML = `
      <div style="flex:1;overflow-y:auto;">
        <div class="canvas-pad" style="display:flex;flex-direction:column;gap:14px;">
          <div class="hero-card">
            <div>
              <div class="hero-title">
                <span>${esc(channelDisplayName(activeCh))}</span>
                <span class="chip ${cnt.total > 0 ? "ok" : ""}">${cnt.total > 0 ? "运行中" : (isReserved(activeCh) ? "已预留" : "待接入")}</span>
              </div>
              <div class="hero-desc">${esc(activeCh.description)}</div>
            </div>
            <div class="hero-actions">
              ${canSync ? `<button class="pill primary" onclick="triggerChannelSync('${esc(activeCh.collector_name)}', this)">立即同步</button>` : `<span class="chip">${isReserved(activeCh) ? "预留通道" : "自动维护"}</span>`}
            </div>
          </div>

          <div class="mini-stats" style="grid-template-columns:repeat(3,minmax(0,1fr));">
            <div class="mini-stat"><div class="mini-stat-n">${fmtNum(cnt.total)}</div><div class="mini-stat-l">累计事件</div></div>
            <div class="mini-stat"><div class="mini-stat-n">${fmtNum(cnt.shareable)}</div><div class="mini-stat-l">已授权 Agent</div></div>
            <div class="mini-stat"><div class="mini-stat-n">${fmtNum(cnt.local_only)}</div><div class="mini-stat-l">仅本机私密</div></div>
          </div>

          <div class="list">
            <div class="cfg-row">
              <div>
                <div style="font-size:13px;font-weight:560;">默认隐私边界</div>
                <div style="font-size:11.5px;color:var(--muted);margin-top:2px;">该来源新采入的事件默认按此策略存放</div>
              </div>
              <span class="chip ${activeCh.default_privacy === "local_only" ? "amber" : "ok"}">${esc(privacyLabel(activeCh.default_privacy))}</span>
            </div>
            <div class="cfg-row">
              <div>
                <div style="font-size:13px;font-weight:560;">来源标识</div>
                <div style="font-size:11.5px;color:var(--muted);margin-top:2px;">供命令行与 MCP 检索按 source 精确过滤</div>
              </div>
              <span class="chip mono">${esc(activeCh.source)}</span>
            </div>
          </div>
        </div>
      </div>
    `;
  }
}

function togglePlannedChannels() {
  STATE.showPlannedChannels = !STATE.showPlannedChannels;
  renderSidebar();
}

async function toggleBrowserPanel() {
  STATE.showBrowserPanel = !STATE.showBrowserPanel;
  renderChannels();
  if (STATE.showBrowserPanel) await loadBrowserRecent();
}

async function loadBrowserRecent() {
  try {
    const res = await fetch("/api/channels/browser/recent?limit=12").then(r => r.json());
    STATE.browserRecent = res.items || [];
    renderChannels();
  } catch (e) {
    showToast(`加载浏览器记录失败: ${e}`);
  }
}

async function saveBrowserConfig() {
  const splitCsv = v => String(v || "").split(/[,，\n]/).map(x => x.trim()).filter(Boolean);
  const body = {
    blocked_domains: splitCsv(document.getElementById("brBlocked")?.value),
    local_only_domains: splitCsv(document.getElementById("brLocalOnly")?.value),
    disabled_browsers: ((STATE.channels || {}).browser_config || {}).disabled_browsers || [],
    sync_bookmarks: Boolean(document.getElementById("brSyncBm")?.checked),
    sync_search_queries: Boolean(document.getElementById("brSyncSearch")?.checked),
    min_dwell_ms: Number(((STATE.channels || {}).browser_config || {}).min_dwell_ms || 5000),
  };
  const r = await fetch("/api/channels/browser/config", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify(body),
  });
  if (!r.ok) { showToast("保存失败"); return; }
  await loadChannels();
  showToast("浏览器采集与隐私规则已保存");
}

function copyTextVal(val, msg) {
  navigator.clipboard.writeText(String(val || "")).then(() => showToast(msg || "已复制")).catch(() => showToast("复制失败"));
}

async function triggerChannelSync(collector, btnEl) {
  if (btnEl) { btnEl.disabled = true; btnEl.textContent = "同步中…"; }
  try {
    const res = await fetch("/api/channels/sync", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({ collector, since_days: 14.0 }),
    }).then(r => r.json());
    const rep = res.report || {};
    await loadChannels();
    showToast(`${collector} 同步完成 · 新增 ${rep.created || 0} 条，已有 ${rep.existing || 0} 条`);
  } catch (e) {
    showToast(`同步失败: ${e}`);
    if (btnEl) { btnEl.disabled = false; btnEl.textContent = "立即同步"; }
  }
}

async function uploadChatExport(input) {
  if (!input || !input.files || !input.files.length) return;
  const file = input.files[0];
  showToast(`正在导入 ${file.name}…`);
  try {
    let payload = { filename: file.name };
    if (file.name.toLowerCase().endsWith(".zip")) {
      const dataUrl = await new Promise((resolve, reject) => {
        const fr = new FileReader();
        fr.onload = () => resolve(String(fr.result || ""));
        fr.onerror = () => reject(fr.error || new Error("读取文件失败"));
        fr.readAsDataURL(file);
      });
      payload.content_b64 = dataUrl.includes(",") ? dataUrl.split(",", 2)[1] : "";
    } else {
      payload.content = await file.text();
    }
    const r = await fetch("/api/channels/chat/upload", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(payload),
    });
    const res = await r.json().catch(() => ({}));
    if (!r.ok) { showToast(`导入失败: ${res.detail || r.status}`); return; }
    const rep = res.report || {};
    await loadChannels();
    showToast(`导入完成 · 新增 ${rep.created || 0} 条（默认 local_only）`);
  } finally {
    input.value = "";
  }
}

async function submitConnectorPaste() {
  const text = document.getElementById("wxPasteText")?.value || "";
  const session_name = document.getElementById("wxPasteName")?.value?.trim() || null;
  const project = document.getElementById("wxPasteProj")?.value?.trim() || null;
  const allow_immediately = Boolean(document.getElementById("wxPasteAllow")?.checked);
  if (!text.trim()) { showToast("请先粘贴聊天记录文本"); return; }
  const r = await fetch("/api/channels/chat/paste", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({ text, session_name, project, allow_immediately }),
  });
  const res = await r.json().catch(() => ({}));
  if (!r.ok) { showToast(res.detail || "解析失败"); return; }
  STATE.showChatPaste = false;
  await loadChannels();
  showToast(`已导入「${res.session_name}」· 新增 ${res.created || 0} 条（${privacyLabel(res.privacy_tier)}）`);
}

async function savePluginDynamicConfig(pluginId) {
  const form = document.getElementById("pluginDynCfgForm");
  if (!form) return;
  const config = {};
  form.querySelectorAll("[data-plkey]").forEach(inp => {
    const key = inp.getAttribute("data-plkey");
    const typ = inp.getAttribute("data-pltype");
    if (!key) return;
    if (typ === "boolean") {
      config[key] = Boolean(inp.checked);
    } else if (typ === "string_list") {
      config[key] = String(inp.value || "").split(/[,，\n]/).map(x => x.trim()).filter(Boolean);
    } else if (typ === "text") {
      config[key] = String(inp.value || "").split("\n").map(x => x.trim()).filter(Boolean);
    } else {
      config[key] = String(inp.value || "").trim();
    }
  });
  const r = await fetch(`/api/plugins/${encodeURIComponent(pluginId)}/config`, {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({ config }),
  });
  if (!r.ok) { showToast("保存插件配置失败"); return; }
  STATE.showChatConfig = false;
  await reloadAll(false);
  showToast("连接器配置已保存（实时生效）");
}

async function previewChatSession(sessionId) {
  if (STATE.previewSessionId === sessionId) {
    STATE.previewSessionId = null;
    STATE.previewMessages = [];
    if (STATE.mergeSessionId === sessionId) STATE.mergeSessionId = null;
    renderChannels();
    return;
  }
  if (STATE.mergeSessionId && STATE.mergeSessionId !== sessionId) {
    STATE.mergeSessionId = null;
  }
  const res = await fetch(`/api/channels/chat/session/${encodeURIComponent(sessionId)}/messages?limit=25`).then(r => r.json());
  STATE.previewSessionId = sessionId;
  STATE.previewMessages = res.items || [];
  renderChannels();
}

async function deleteChatSession(sessionId, sessionName) {
  if (!confirm(`确定删除会话「${sessionName}」的所有已导入消息并撤回放行？`)) return;
  const res = await fetch(`/api/channels/chat/session/${encodeURIComponent(sessionId)}`, { method: "DELETE" }).then(r => r.json());
  if (STATE.previewSessionId === sessionId) {
    STATE.previewSessionId = null;
    STATE.previewMessages = [];
  }
  await loadChannels();
  showToast(`已删除「${sessionName}」共 ${res.deleted_messages || 0} 条消息`);
}

function toggleMergeChatSession(sessionId) {
  STATE.mergeSessionId = (!sessionId || STATE.mergeSessionId === sessionId) ? null : sessionId;
  renderChannels();
}

async function confirmMergeChatSession(sourceSessionId, selectId, displayInputId) {
  const targetSessionId = document.getElementById(selectId)?.value;
  const displayName = document.getElementById(displayInputId)?.value?.trim() || null;
  if (!targetSessionId || targetSessionId === sourceSessionId) return;
  const res = await fetch("/api/channels/chat/merge", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({
      source_session_id: sourceSessionId,
      target_session_id: targetSessionId,
      display_name: displayName,
    }),
  }).then(r => r.json());
  STATE.mergeSessionId = null;
  if (STATE.previewSessionId === sourceSessionId) {
    STATE.previewSessionId = null;
    STATE.previewMessages = [];
  }
  await loadChannels();
  showToast(`已合并 ${res.moved_messages || 0} 条消息（去重 ${res.deduped_messages || 0} 条），后续将自动归入「${res.display_name || targetSessionId}」`);
}

async function toggleChatAllow(sessionId, allow, projInputId) {
  const inputEl = document.getElementById(projInputId);
  const existingProj = (((STATE.channels || {}).chat_allowlist || {}).project_map || {})[sessionId] || null;
  const project = inputEl ? (inputEl.value.trim() || null) : existingProj;
  await fetch("/api/channels/chat/allowlist", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({ session_id: sessionId, allow, project, tier: "shareable" }),
  });
  await loadChannels();
  showToast(allow ? "已放行该会话给 Agent（同步刷新 Episode 权限）" : "已切回仅本机私密");
}

function toggleBatchMode() {
  STATE.batchMode = !STATE.batchMode;
  if (!STATE.batchMode) STATE.batchSelectedIds = {};
  renderChannels();
}

function toggleBatchSession(sessionId) {
  if (!STATE.batchSelectedIds) STATE.batchSelectedIds = {};
  STATE.batchSelectedIds[sessionId] = !STATE.batchSelectedIds[sessionId];
  renderChannels();
}

function batchSelectPreset(source, preset) {
  const data = STATE.channels || {};
  const alCfg = data.chat_allowlist || {};
  const allowSet = new Set((alCfg.allow_sessions || []).map(x => String(x)));
  const pmap = alCfg.project_map || {};
  const q = (STATE.sessionQuery || "").trim().toLowerCase();
  const list = (data.im_sessions || []).filter(s => (!source || s.source === source)).filter(s => {
    const allowed = allowSet.has(s.session_id) || s.privacy_tier !== "local_only";
    if (STATE.sessionFilter === "local_only" && allowed) return false;
    if (STATE.sessionFilter === "shareable" && !allowed) return false;
    if (q) {
      const hay = `${s.session_name || ""} ${pmap[s.session_id] || s.project || ""}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
  const next = {};
  if (preset === "visible") {
    list.forEach(s => { next[s.session_id] = true; });
  } else if (preset === "groups") {
    list.filter(s => s.is_group).forEach(s => { next[s.session_id] = true; });
  }
  STATE.batchSelectedIds = next;
  renderChannels();
}

async function applyBatchChatAllow(allow) {
  const ids = Object.entries(STATE.batchSelectedIds || {}).filter(([, v]) => Boolean(v)).map(([k]) => k);
  if (!ids.length) { showToast("请先勾选至少一个会话"); return; }
  const proj = String(document.getElementById("batchProjectInput")?.value ?? STATE.batchProject ?? "").trim() || null;
  const r = await fetch("/api/channels/chat/batch-allow", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({
      session_ids: ids,
      allow,
      tier: allow ? "shareable" : "local_only",
      project: proj,
    }),
  });
  const res = await r.json().catch(() => ({}));
  if (!r.ok) { showToast(res.detail || "批量更新失败"); return; }
  STATE.batchSelectedIds = {};
  STATE.batchMode = false;
  await loadChannels();
  showToast(`${allow ? "已批量放行" : "已批量锁回本机"} ${res.updated_sessions || ids.length} 个会话（同步更新 ${fmtNum(res.updated_messages || 0)} 条消息）`);
}

async function runConnectorDedupe(source) {
  showToast("正在扫描并折叠跨通道重复消息…");
  const r = await fetch("/api/channels/chat/dedupe", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({ source: source || null, window_minutes: 60, dry_run: false }),
  });
  const res = await r.json().catch(() => ({}));
  if (!r.ok) { showToast(res.detail || "去重清理失败"); return; }
  await loadChannels();
  if (STATE.previewSessionId) openPluginSession(STATE.previewSessionId);
  if ((res.deleted || 0) > 0) {
    showToast(`去重完成 · 折叠 ${fmtNum(res.deleted)} 条重复消息（涉及 ${res.sessions_cleaned || 0} 个会话）`);
  } else {
    showToast(`已扫描 ${fmtNum(res.scanned || 0)} 条消息，未发现重复回声`);
  }
}

async function openConnectorDistill(source, scope, days) {
  STATE.showChatDistill = true;
  STATE.showChatConfig = false;
  STATE.showChatPaste = false;
  STATE.distillScope = scope || "session";
  STATE.distillDays = Number(days || 14);
  renderChannels();
  await loadConnectorDistillCandidates(source);
}

async function loadConnectorDistillCandidates(source) {
  STATE.distillLoading = true;
  renderChannels();
  try {
    const params = new URLSearchParams({ days: String(STATE.distillDays || 14), limit: "35" });
    if (source) params.set("source", source);
    if (STATE.distillScope !== "all" && STATE.previewSessionId) {
      params.set("session_id", STATE.previewSessionId);
    }
    const res = await fetch("/api/channels/chat/candidates?" + params.toString()).then(r => r.json());
    STATE.distillData = res;
    const checked = {};
    (res.items || []).slice(0, 6).forEach(it => { checked[it.raw_id] = true; });
    STATE.distillChecked = checked;
  } catch (e) {
    showToast(`扫描高信号候选失败: ${e}`);
  } finally {
    STATE.distillLoading = false;
    renderChannels();
  }
}

function toggleDistillItem(rawId) {
  if (!STATE.distillChecked) STATE.distillChecked = {};
  STATE.distillChecked[rawId] = !STATE.distillChecked[rawId];
  renderChannels();
}

function distillSelectAll(on) {
  const next = {};
  if (on) {
    ((STATE.distillData || {}).items || []).forEach(it => { next[it.raw_id] = true; });
  }
  STATE.distillChecked = next;
  renderChannels();
}

async function commitDistilledMemories(source) {
  const items = (STATE.distillData || {}).items || [];
  const checked = STATE.distillChecked || {};
  const payloadItems = [];
  items.forEach((it, idx) => {
    if (!checked[it.raw_id]) return;
    const cid = `dst_${idx}`;
    const title = (document.getElementById(`${cid}_title`)?.value || it.title || "").trim();
    const body = (document.getElementById(`${cid}_body`)?.value || it.body || "").trim();
    const target_type = document.getElementById(`${cid}_kind`)?.value || it.target_type || "fact";
    const project = (document.getElementById(`${cid}_proj`)?.value || "").trim() || null;
    const scope = document.getElementById(`${cid}_scope`)?.value || (project ? "project" : "global");
    const privacy_tier = document.getElementById(`${cid}_priv`)?.value || "shareable";
    if (!title || !body) return;
    payloadItems.push({
      target_type,
      title,
      body,
      evidence_ids: it.evidence_ids || [it.raw_id],
      scope,
      project,
      privacy_tier,
      tags: ["chat-distilled"],
    });
  });
  if (!payloadItems.length) { showToast("请先勾选至少一条候选记忆"); return; }
  const r = await fetch("/api/channels/chat/distill", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({ items: payloadItems, mark_episodes_curated: true }),
  });
  const res = await r.json().catch(() => ({}));
  if (!r.ok) { showToast(res.detail || "沉淀失败"); return; }
  showToast(`已沉淀 ${res.created_count || 0} 条记忆并归档 ${res.curated_episodes || 0} 个情景（已同步至今天时间流与 MCP）`);
  await loadTimeline();
  await loadConnectorDistillCandidates(source);
}

function copyDistillPromptForAgent(productName, sessionName) {
  const items = (STATE.distillData || {}).items || [];
  const msgs = STATE.previewMessages || [];
  const lines = items.length
    ? items.slice(0, 20).map(it => `- [${it.kind_label}] (${it.session_name} · ${it.actor} · evidence_id=${it.raw_id}) ${it.raw_text}`)
    : msgs.slice(-25).map(m => `- (${m.actor === "self" ? "我" : (m.actor || "对方")} · evidence_id=${m.id}) ${m.text}`);
  if (!lines.length) { showToast("当前暂无可整理的对话内容"); return; }
  const header = `请帮我整理以下来自「${sessionName || productName}」的本地对话线索，提炼出真正长期有效的决策（decision）、待办承诺（commitment）、工作流（workflow）与关键事实（fact），并通过 Raw Memory MCP 写入记忆库（务必保留对应 evidence_id）：\n\n`;
  copyTextVal(header + lines.join("\n"), "已复制深度整理提示词与原始证据清单到剪贴板");
}

// ==================== Universal Non-IM Plugin Reader (raw_stream) ====================
const _RAW_KIND_LABELS = {
  note: "笔记",
  document: "文档",
  doc: "文档",
  calendar_event: "日程",
  reminder: "提醒",
  task: "待办",
  pull_request: "PR",
  issue: "Issue",
  commit: "提交",
  star: "Star",
  email: "邮件",
  email_thread: "邮件",
  bookmark: "书签",
  item: "条目",
};

function _rawKindLabel(k) {
  return _RAW_KIND_LABELS[String(k || "")] || String(k || "记录");
}

async function loadSourceRawStream(source) {
  if (!source) return;
  if (STATE.rawStreamSource !== source) {
    STATE.rawStreamSource = source;
    STATE.rawStreamSelectedId = null;
    STATE.rawStreamKind = "all";
    STATE.rawStreamPrivacy = "all";
    STATE.rawStreamQuery = "";
  }
  STATE.rawStreamLoading = true;
  renderChannels();
  try {
    const params = new URLSearchParams({ limit: "100" });
    if (STATE.rawStreamKind && STATE.rawStreamKind !== "all") params.set("kind", STATE.rawStreamKind);
    if (STATE.rawStreamPrivacy && STATE.rawStreamPrivacy !== "all") params.set("privacy", STATE.rawStreamPrivacy);
    if (STATE.rawStreamQuery && STATE.rawStreamQuery.trim()) params.set("q", STATE.rawStreamQuery.trim());
    const res = await fetch(`/api/channels/source/${encodeURIComponent(source)}/events?` + params.toString()).then(r => r.json());
    if (STATE.rawStreamSource === source) {
      STATE.rawStreamData = res;
      const items = res.items || [];
      if (!STATE.rawStreamSelectedId || !items.some(x => x.id === STATE.rawStreamSelectedId)) {
        STATE.rawStreamSelectedId = items.length ? items[0].id : null;
      }
    }
  } finally {
    if (STATE.rawStreamSource === source) {
      STATE.rawStreamLoading = false;
      renderChannels();
    }
  }
}

function setRawStreamPrivacy(source, p) {
  STATE.rawStreamPrivacy = p;
  loadSourceRawStream(source);
}

function setRawStreamKind(source, k) {
  STATE.rawStreamKind = k;
  loadSourceRawStream(source);
}

let _rawQTimer = null;
function setRawStreamQuery(source, val) {
  STATE.rawStreamQuery = String(val || "");
  clearTimeout(_rawQTimer);
  _rawQTimer = setTimeout(() => loadSourceRawStream(source), 180);
}

async function triggerRawPluginSync(pluginId, actionId, actionLabel, source) {
  await runPluginAction(pluginId, actionId, actionLabel);
  await loadChannels();
  await loadSourceRawStream(source);
}

async function toggleRawEventPrivacy(eventId, nextTier, source) {
  const r = await fetch("/api/channels/source/event/privacy", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({ event_id: eventId, tier: nextTier }),
  });
  if (!r.ok) { showToast("切换可见边界失败"); return; }
  showToast(nextTier === "local_only" ? "已切回仅本机私密" : "已放行该条记录给 Agent");
  await loadChannels();
  await loadSourceRawStream(source);
}

async function deleteRawStreamEvent(eventId, source) {
  if (!confirm("确定从本地索引移除这条记录？")) return;
  const r = await fetch(`/api/channels/source/event/${encodeURIComponent(eventId)}`, { method: "DELETE" });
  if (!r.ok) { showToast("删除失败"); return; }
  showToast("已移除该记录");
  await loadChannels();
  await loadSourceRawStream(source);
}

async function promoteRawStreamEvent(eventId, source) {
  const items = ((STATE.rawStreamData || {}).items || []);
  const it = items.find(x => x.id === eventId);
  if (!it) return;
  const targetType = (it.kind === "task" || it.kind === "reminder" || it.kind === "calendar_event") ? "commitment" : "fact";
  const r = await fetch("/api/channels/source/event/promote", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({
      event_id: it.id,
      target_type: targetType,
      title: String(it.title || "").slice(0, 120) || "记忆记录",
      body: String(it.body_text || it.title || "").slice(0, 4000),
      scope: it.project ? "project" : "global",
      project: it.project || null,
      privacy_tier: "shareable",
      tags: Array.isArray(it.tags) ? it.tags.slice(0, 6) : [],
    }),
  });
  const res = await r.json().catch(() => ({}));
  if (!r.ok) { showToast(res.detail || "沉淀失败"); return; }
  showToast("已绑定原始证据沉淀为 L3 记忆（同步至今天时间流与 MCP）");
  await loadTimeline();
}

function copyRawStreamEventForAgent(eventId) {
  const items = ((STATE.rawStreamData || {}).items || []);
  const it = items.find(x => x.id === eventId);
  if (!it) return;
  const parts = [
    `[${_rawKindLabel(it.kind)}] ${it.title}`,
    it.actor ? `作者/来源: ${it.actor}` : "",
    it.project ? `项目: ${it.project}` : "",
    it.url ? `链接: ${it.url}` : "",
    `evidence_id: ${it.id}`,
    "",
    it.body_text || "",
  ].filter(Boolean);
  copyTextVal(parts.join("\n"), "已复制该条上下文与证据 ID 到剪贴板");
}

function renderRawStreamPluginWorkspace(pluginCh) {
  const acts = pluginCh.actions || [];
  const ds = pluginCh.daemon_status || {};
  const primaryAct = acts.find(a => a.id === "sync" || a.id === "sync_now") || acts[0] || null;
  const sameSource = STATE.rawStreamSource === pluginCh.source;
  const data = sameSource && STATE.rawStreamData ? STATE.rawStreamData : { total: (pluginCh.counts || {}).total || 0, shareable: (pluginCh.counts || {}).shareable || 0, local_only: (pluginCh.counts || {}).local_only || 0, by_kind: {}, items: [] };
  const items = data.items || [];
  const byKind = data.by_kind || {};
  const kindKeys = Object.keys(byKind);
  const cur = items.find(x => x.id === STATE.rawStreamSelectedId) || items[0] || null;

  let rightHtml = "";
  if (STATE.showChatConfig) {
    rightHtml = renderPluginSettingsDrawer(pluginCh);
  } else if (cur) {
    const isAllow = cur.privacy_tier !== "local_only";
    const nextTier = isAllow ? "local_only" : "shareable";
    const tags = Array.isArray(cur.tags) ? cur.tags : [];
    rightHtml = `
      <div class="detail-head">
        <div style="min-width:0;">
          <div style="font-size:15px;font-weight:650;display:flex;align-items:center;gap:7px;flex-wrap:wrap;">
            <span class="kind-pill sky">${esc(_rawKindLabel(cur.kind))}</span>
            <span>${esc(cur.title)}</span>
            ${cur.project ? `<span class="chip accent">${esc(cur.project)}</span>` : ""}
          </div>
          <div style="font-size:11.5px;color:var(--muted);margin-top:3px;">
            ${cur.actor ? `${esc(cur.actor)} · ` : ""}${cur.t_start ? `${esc(fmtTimeShort(cur.t_start))} · ` : ""}${isAllow ? "已对 Agent 生效" : "仅本机私密隔离"}
          </div>
        </div>
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
          <button class="pill sm outline" onclick="promoteRawStreamEvent('${esc(cur.id)}', '${esc(pluginCh.source)}')">✦ 沉淀为记忆</button>
          <div style="display:inline-flex;align-items:center;gap:8px;padding:3px 6px 3px 10px;border-radius:999px;background:var(--pill);border:1px solid var(--line);">
            <span style="font-size:11.5px;font-weight:500;">${isAllow ? "已放行 Agent" : "仅本机私密"}</span>
            <button class="switch ${isAllow ? "on" : ""}" role="switch" aria-checked="${isAllow}" onclick="toggleRawEventPrivacy('${esc(cur.id)}', '${nextTier}', '${esc(pluginCh.source)}')"></button>
          </div>
          <button class="pill sm danger" onclick="deleteRawStreamEvent('${esc(cur.id)}', '${esc(pluginCh.source)}')">删除</button>
        </div>
      </div>
      <div class="detail-scroll">
        <div style="max-width:740px;margin:0 auto;display:flex;flex-direction:column;gap:12px;">
          ${tags.length ? `<div style="display:flex;gap:6px;flex-wrap:wrap;">${tags.map(t => `<span class="chip">#${esc(t)}</span>`).join("")}</div>` : ""}
          <div class="wx-article-body">${esc(cur.body_text || "（暂无正文内容）")}</div>
          ${cur.url ? `<div style="font-size:12px;word-break:break-all;"><a href="${esc(cur.url)}" target="_blank" rel="noopener">${esc(cur.url)}</a></div>` : ""}
        </div>
      </div>
      <div class="detail-foot">
        <span class="mono" style="font-size:10.5px;color:var(--faint);">evidence_id: ${esc(cur.id)} · source: ${esc(cur.source)}</span>
        <button class="pill sm outline" onclick="copyRawStreamEventForAgent('${esc(cur.id)}')">复制给 Agent</button>
      </div>
    `;
  } else {
    rightHtml = `
      <div class="detail-scroll">
        <div class="empty" style="max-width:520px;margin:32px auto;">
          <strong>${esc(pluginCh.product_name)} 已就绪</strong>
          ${esc(pluginCh.description || "点击下方按钮立即拉取本地数据，或点击左上角「设置」自定义采集范围。")}
          <div style="margin-top:14px;display:flex;justify-content:center;gap:8px;flex-wrap:wrap;">
            ${primaryAct ? `<button class="pill sm primary" onclick="triggerRawPluginSync('${esc(pluginCh.plugin_id)}', '${esc(primaryAct.id)}', '${esc(primaryAct.label)}', '${esc(pluginCh.source)}')">${esc(primaryAct.label)}</button>` : ""}
            <button class="pill sm outline" onclick="STATE.showChatConfig=true; renderChannels();">打开插件设置</button>
          </div>
        </div>
      </div>
    `;
  }

  const listHtml = STATE.rawStreamLoading && !items.length
    ? `<div class="empty" style="padding:36px 16px;">加载记录中…</div>`
    : (items.length
        ? items.map(it => {
            const on = cur && cur.id === it.id && !STATE.showChatConfig;
            const isAllow = it.privacy_tier !== "local_only";
            return `
              <button class="mid-item ${on ? "on" : ""}" style="flex-direction:column;align-items:flex-start;gap:4px;" onclick="STATE.rawStreamSelectedId='${esc(it.id)}'; STATE.showChatConfig=false; renderChannels();">
                <div style="width:100%;display:flex;align-items:center;justify-content:space-between;gap:6px;">
                  <span style="font-size:12.5px;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(it.title)}</span>
                  <span class="dot ${isAllow ? "ok" : "amber"}" title="${isAllow ? "已放行 Agent" : "仅本机私密"}"></span>
                </div>
                <div style="font-size:11.5px;color:var(--fg-2);display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;">${esc((it.body_text || "").slice(0, 120))}</div>
                <div style="font-size:10.5px;color:var(--muted);width:100%;display:flex;justify-content:space-between;gap:6px;">
                  <span>${esc(_rawKindLabel(it.kind))}${it.project ? ` · ${esc(it.project)}` : (it.actor ? ` · ${esc(it.actor)}` : "")}</span>
                  <span class="mono">${esc(fmtTimeShort(it.t_start))}</span>
                </div>
              </button>`;
          }).join("")
        : `<div class="empty" style="padding:36px 16px;"><strong>暂无匹配记录</strong>点击上方「同步」拉取或切换筛选条件。</div>`);

  return `
    <div class="split-pane">
      <div class="mid-col">
        <div class="mid-head">
          <div class="mid-head-top">
            <div style="display:flex;align-items:center;gap:7px;min-width:0;">
              <span class="mid-title" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(pluginCh.product_name)}</span>
              ${ds.configured ? `<span class="dot ${ds.running ? "ok" : "amber"}" title="${ds.running ? "守护进程运行中" : "守护进程未启动"}"></span>` : ""}
            </div>
            <div style="display:flex;align-items:center;gap:5px;flex:none;">
              <button class="pill sm outline ${STATE.showChatConfig ? "selected" : ""}" onclick="STATE.showChatConfig=!STATE.showChatConfig; renderChannels();">设置</button>
              ${primaryAct ? `<button class="pill sm primary" onclick="triggerRawPluginSync('${esc(pluginCh.plugin_id)}', '${esc(primaryAct.id)}', '${esc(primaryAct.label)}', '${esc(pluginCh.source)}')">同步</button>` : ""}
            </div>
          </div>
          <input type="text" style="width:100%;height:29px;font-size:12px;" value="${esc(STATE.rawStreamQuery || "")}" oninput="setRawStreamQuery('${esc(pluginCh.source)}', this.value)" placeholder="搜索标题、正文、项目或作者…" />
          <div class="sub-seg" style="width:100%;display:grid;grid-template-columns:repeat(3,1fr);">
            <button class="${STATE.rawStreamPrivacy === "all" ? "on" : ""}" onclick="setRawStreamPrivacy('${esc(pluginCh.source)}', 'all')">全部 ${fmtNum(data.total || 0)}</button>
            <button class="${STATE.rawStreamPrivacy === "local_only" ? "on" : ""}" onclick="setRawStreamPrivacy('${esc(pluginCh.source)}', 'local_only')">仅本机 ${fmtNum(data.local_only || 0)}</button>
            <button class="${STATE.rawStreamPrivacy === "shareable" ? "on" : ""}" onclick="setRawStreamPrivacy('${esc(pluginCh.source)}', 'shareable')">已放行 ${fmtNum(data.shareable || 0)}</button>
          </div>
          ${kindKeys.length > 1 ? `
            <div style="display:flex;gap:5px;flex-wrap:wrap;">
              <button class="chip ${STATE.rawStreamKind === "all" ? "accent" : ""}" style="cursor:pointer;" onclick="setRawStreamKind('${esc(pluginCh.source)}', 'all')">全类型</button>
              ${kindKeys.map(k => `<button class="chip ${STATE.rawStreamKind === k ? "accent" : ""}" style="cursor:pointer;" onclick="setRawStreamKind('${esc(pluginCh.source)}', '${esc(k)}')">${esc(_rawKindLabel(k))} ${fmtNum(byKind[k])}</button>`).join("")}
            </div>
          ` : ""}
        </div>
        <div class="mid-scroll">${listHtml}</div>
      </div>
      <div class="detail-col">${rightHtml}</div>
    </div>
  `;
}

