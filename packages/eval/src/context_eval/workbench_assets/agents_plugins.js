// ==================== Connect Agents Studio (1-Click MCP Setup & Handshake Test) ====================
async function loadAgents() {
  try {
    STATE.agents = await fetch("/api/agents/status").then(r => r.json());
    renderAgents();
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
      body: JSON.stringify({ client_id: clientId }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "接入失败");
    await loadAgents();
    showToast(`已写入 ${name} 的 MCP 配置（原文件已自动备份）`);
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
    showToast(`已从 ${name} 移除 Raw Memory MCP`);
  } catch (err) {
    showToast("断开失败：" + String(err.message || err));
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
      }),
    });
    STATE.agentsTest = await res.json();
    if (STATE.agentsTest && STATE.agentsTest.ok) {
      showToast(`MCP 握手成功 · ${STATE.agentsTest.handshake.tool_count || 0} 个工具就绪`);
    } else {
      showToast("MCP 握手异常，请查看下方错误详情");
    }
  } catch (err) {
    showToast("测试失败：" + String(err.message || err));
  } finally {
    STATE.agentsTesting = false;
    renderAgents();
  }
}

async function copyAgentSnippet(kind) {
  const ag = STATE.agents || {};
  const text = kind === "toml"
    ? (ag.codex_toml || "")
    : (kind === "prompt" ? (ag.curator_prompt || "") : (ag.universal_json || ""));
  if (!text) return;
  try {
    await navigator.clipboard.writeText(text);
    showToast(kind === "prompt" ? "已复制记忆策展提示词" : "已复制 MCP 配置到剪贴板");
  } catch (_) {
    showToast("浏览器限制剪贴板权限，请手动选中上方配置复制");
  }
}

function renderAgents() {
  const el = document.getElementById("tab-agents");
  if (!el) return;
  const ag = STATE.agents;
  if (!ag) {
    el.innerHTML = `<div class="list"><div class="empty">正在扫描本机 AI Agent 客户端与 MCP 状态…</div></div>`;
    return;
  }
  const vis = ag.visibility || {};
  const clients = ag.clients || [];
  const tools = ag.tools || [];
  const readTools = tools.filter(t => t.group === "read");
  const curateTools = tools.filter(t => t.group === "curate");
  const testRes = STATE.agentsTest;
  const hs = (testRes && testRes.handshake) || null;
  const pack = (testRes && testRes.pack_preview && testRes.pack_preview.pack) || null;

  const snippetTab = STATE.agentsSnippetTab || "json";
  const snippetText = snippetTab === "toml"
    ? (ag.codex_toml || "")
    : (snippetTab === "prompt" ? (ag.curator_prompt || "") : (ag.universal_json || ""));

  const testResultHtml = hs ? `
    <div style="margin-top:12px;display:flex;flex-direction:column;gap:10px;">
      <div class="mem-fb-note ${hs.ok ? "ok" : "bad"}" style="margin-top:0;">
        <strong>${hs.ok ? "✓ MCP 协议握手通过" : "✕ MCP 握手失败"}</strong>
        <span>· ${esc(hs.server_name || "Raw Memory")}</span>
        ${hs.ok ? `<span>· ${fmtNum(hs.tool_count || 0)} 个工具 · ${fmtNum(hs.resource_count || 0)} 个资源 · ${hs.latency_ms} ms</span>` : `<span>· ${esc(hs.error || "")}</span>`}
      </div>
      ${pack ? `
        <div style="border:1px solid var(--line);border-radius:10px;padding:11px 13px;background:var(--card-2);">
          <div style="font-size:12px;font-weight:650;margin-bottom:6px;display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap;">
            <span>Agent 实时收到的上下文包（严格过滤 local_only）</span>
            <span class="mono" style="font-size:11px;color:var(--muted);">决策 ${(pack.active_decisions || []).length} · 记忆 ${(pack.memories || []).length} · 情景 ${(pack.episodes || []).length}</span>
          </div>
          ${(pack.active_decisions || []).slice(0, 3).map(d => `
            <div style="font-size:12px;padding:5px 0;border-top:1px solid var(--line-2);">
              <span class="kind-pill indigo" style="margin-right:6px;">决策</span><strong>${esc(d.topic || "")}</strong>：${esc((d.statement || "").slice(0, 140))}
            </div>
          `).join("")}
          ${(pack.memories || []).slice(0, 4).map(m => `
            <div style="font-size:12px;padding:5px 0;border-top:1px solid var(--line-2);">
              <span class="kind-pill amber" style="margin-right:6px;">${esc(m.kind || "记忆")}</span><strong>${esc(m.title || "")}</strong>：${esc((m.body || "").slice(0, 140))}
            </div>
          `).join("")}
          ${!(pack.active_decisions || []).length && !(pack.memories || []).length ? `<div style="font-size:12px;color:var(--muted);">当前时间窗口内暂无放行的活跃决策或记忆，可在「今天」时间流点击放行或录入。</div>` : ""}
        </div>
      ` : ""}
    </div>
  ` : "";

  el.innerHTML = `
    <div class="tl-head">
      <div>
        <div class="tl-date">Local MCP Server · 100% 本地 stdio 通信 · 严格遵守隐私边界</div>
        <h1 class="tl-title">接入 Agent</h1>
        <div class="tl-sub">一键把 Raw Memory 接到你常用的 AI 客户端。接入后 Agent 只能读取 <strong>已放行</strong> 的记忆与上下文，<code>local_only</code> 永远严格隔离在本机。</div>
      </div>
      <div class="tl-head-actions">
        <button class="pill sm solid" ${STATE.agentsTesting ? "disabled" : ""} onclick="runAgentHandshakeTest()">
          ${STATE.agentsTesting ? "正在握手测试…" : "⚡ 测试 MCP 握手"}
        </button>
      </div>
    </div>

    <div class="agent-stat-grid">
      <div class="agent-stat">
        <div class="agent-stat-num" style="color:var(--accent);">${fmtNum(vis.decisions_shareable || 0)}</div>
        <div class="agent-stat-lbl">对 Agent 生效的决策</div>
      </div>
      <div class="agent-stat">
        <div class="agent-stat-num" style="color:var(--green);">${fmtNum(vis.memories_shareable || 0)}</div>
        <div class="agent-stat-lbl">对 Agent 生效的记忆</div>
      </div>
      <div class="agent-stat">
        <div class="agent-stat-num">${fmtNum(vis.raw_shareable || 0)}</div>
        <div class="agent-stat-lbl">已放行原始证据</div>
      </div>
      <div class="agent-stat">
        <div class="agent-stat-num" style="color:var(--amber);">${fmtNum(vis.raw_local_only || 0)}</div>
        <div class="agent-stat-lbl">🔒 严格隔离私密记录</div>
      </div>
    </div>

    <div class="tl-group-lbl" style="margin-left:0;">已探测到的本机 AI 客户端（已接入 ${ag.connected_count || 0} / ${ag.installed_count || 0}）</div>
    <div class="agent-grid">
      ${clients.map(c => {
        const stPill = c.connected
          ? (c.up_to_date ? `<span class="chip ok">✓ 已接入</span>` : `<span class="chip amber">需更新路径</span>`)
          : (c.installed ? `<span class="chip">已安装 · 未接入</span>` : `<span class="chip" style="opacity:.6;">未检测到</span>`);
        const btnHtml = c.connected
          ? `
            ${!c.up_to_date ? `<button class="pill sm primary" onclick="installAgentClient('${esc(c.id)}', '${esc(c.name)}')">更新配置</button>` : ""}
            <button class="pill sm danger" onclick="uninstallAgentClient('${esc(c.id)}', '${esc(c.name)}')">断开</button>
          `
          : `<button class="pill sm ${c.installed ? "primary" : "outline"}" onclick="installAgentClient('${esc(c.id)}', '${esc(c.name)}')">一键接入</button>`;
        return `
          <div class="agent-card ${c.connected ? "connected" : ""}">
            <div>
              <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
                <div style="display:flex;align-items:center;gap:7px;">
                  <strong style="font-size:14px;">${esc(c.name)}</strong>
                  <span style="font-size:11px;color:var(--muted);">${esc(c.vendor)}</span>
                </div>
                ${stPill}
              </div>
              <div style="font-size:12px;color:var(--fg-2);margin-top:5px;">${esc(c.desc)}</div>
              <div class="mono" style="font-size:10.5px;color:var(--muted);margin-top:6px;word-break:break-all;">${esc(c.config_path)}</div>
              ${c.parse_error ? `<div style="font-size:11px;color:var(--red);margin-top:4px;">配置解析提示：${esc(c.parse_error)}</div>` : ""}
            </div>
            <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding-top:8px;border-top:1px solid var(--line-2);">
              <span style="font-size:11px;color:var(--muted);">${esc(c.restart_hint)}</span>
              <div style="display:flex;gap:6px;flex:none;">${btnHtml}</div>
            </div>
          </div>
        `;
      }).join("")}
    </div>

    <div class="list" style="margin-bottom:16px;">
      <div class="list-pad">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;margin-bottom:8px;">
          <div>
            <div style="font-size:13.5px;font-weight:650;">测试 MCP 连接 & 预览 Agent 视角</div>
            <div style="font-size:11.5px;color:var(--muted);">真实拉起 <code>${esc(ag.command || "raw-memory")} mcp</code> 执行协议握手，并预览 Agent 实际拿到的上下文包</div>
          </div>
        </div>
        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
          <input id="agentPreviewQuery" type="text" style="flex:1;min-width:220px;" value="${esc(STATE.agentsPreviewQuery || "")}" placeholder="可选：输入模拟提问（如：最近 UI 做了什么决策？）或留空预览近期上下文…" onkeydown="if(event.key==='Enter') runAgentHandshakeTest()" />
          <button class="pill sm solid" ${STATE.agentsTesting ? "disabled" : ""} onclick="runAgentHandshakeTest()">${STATE.agentsTesting ? "测试中…" : "测试握手并预览"}</button>
        </div>
        ${testResultHtml}
      </div>
    </div>

    <div class="list" style="margin-bottom:16px;">
      <div class="list-pad">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;margin-bottom:10px;">
          <div class="sub-seg">
            <button class="${snippetTab === "json" ? "on" : ""}" onclick="STATE.agentsSnippetTab='json'; renderAgents();">通用 MCP JSON</button>
            <button class="${snippetTab === "toml" ? "on" : ""}" onclick="STATE.agentsSnippetTab='toml'; renderAgents();">Codex TOML</button>
            <button class="${snippetTab === "prompt" ? "on" : ""}" onclick="STATE.agentsSnippetTab='prompt'; renderAgents();">自动策展 Prompt</button>
          </div>
          <button class="pill sm outline" onclick="copyAgentSnippet('${snippetTab}')">一键复制</button>
        </div>
        <pre class="code-pre">${esc(snippetText)}</pre>
      </div>
    </div>

    <div class="list">
      <div class="list-pad">
        <div style="font-size:13.5px;font-weight:650;margin-bottom:10px;">接入后开放给 Agent 的核心工具（共 ${tools.length} 项）</div>
        <div style="font-size:11px;font-weight:600;color:var(--muted);margin-bottom:6px;">读取与证据下钻（只读，强制隐私过滤）</div>
        <div class="tool-grid" style="margin-bottom:12px;">
          ${readTools.map(t => `<div class="tool-card"><div class="mono" style="font-size:11.5px;font-weight:600;color:var(--accent);">${esc(t.name)}</div><div style="font-size:11.5px;color:var(--fg-2);margin-top:2px;">${esc(t.desc)}</div></div>`).join("")}
        </div>
        <div style="font-size:11px;font-weight:600;color:var(--muted);margin-bottom:6px;">记忆沉淀与修订（Agent-as-Curator 闭环）</div>
        <div class="tool-grid">
          ${curateTools.map(t => `<div class="tool-card"><div class="mono" style="font-size:11.5px;font-weight:600;color:var(--green);">${esc(t.name)}</div><div style="font-size:11.5px;color:var(--fg-2);margin-top:2px;">${esc(t.desc)}</div></div>`).join("")}
        </div>
      </div>
    </div>
  `;
}

// ==================== Community Connector Plugins Studio (Install / Manage / Author & Upload) ====================
async function loadPlugins() {
  try {
    STATE.plugins = await fetch("/api/plugins").then(r => r.json());
    renderPlugins();
    renderSidebar();
  } catch (err) {
    console.error(err);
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
    STATE.pluginsSub = "installed";
    await reloadAll(false);
    showToast(`已安装连接器「${(data.plugin || {}).name || file.name}」`);
  } catch (err) {
    showToast("插件安装失败：" + String(err.message || err));
  } finally {
    input.value = "";
  }
}

async function installPluginFromUrl(urlOverride) {
  const inp = document.getElementById("pluginInstallUrl");
  const url = (urlOverride !== undefined ? urlOverride : (inp ? inp.value : "")).trim();
  if (!url) { showToast("请输入 .rmplugin 链接、Git 仓库地址或本地插件目录"); return; }
  showToast("正在获取并校验社区连接器…");
  try {
    const res = await fetch("/api/plugins/install/url", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "安装失败");
    if (inp) inp.value = "";
    STATE.pluginsSub = "installed";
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

async function runPluginAction(pluginId, actionId, label) {
  showToast(`正在执行：${label || actionId}…`);
  try {
    const res = await fetch(`/api/plugins/${encodeURIComponent(pluginId)}/action/${encodeURIComponent(actionId)}`, { method: "POST" });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.ok) throw new Error(data.stderr || data.detail || "执行失败");
    await reloadAll(false);
    showToast(`${label || actionId} 执行完成`);
  } catch (err) {
    showToast("执行失败：" + String(err.message || err));
  }
}

async function addPluginRegistry() {
  const url = (document.getElementById("pluginRegUrl")?.value || "").trim();
  const name = (document.getElementById("pluginRegName")?.value || "").trim();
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
  try {
    const res = await fetch("/api/plugins/registries/catalog?url=" + encodeURIComponent(url));
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "拉取失败");
    STATE.pluginRegistryCatalogs[url] = data;
    renderPlugins();
  } catch (err) {
    showToast("拉取目录失败：" + String(err.message || err));
  }
}

async function removePluginRegistry(url) {
  await fetch("/api/plugins/registries?url=" + encodeURIComponent(url), { method: "DELETE" });
  delete STATE.pluginRegistryCatalogs[url];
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

function renderPlugins() {
  const el = document.getElementById("tab-plugins");
  if (!el) return;
  const data = STATE.plugins;
  if (!data) {
    el.innerHTML = `<div class="list"><div class="empty">正在扫描本地连接器插件目录…</div></div>`;
    return;
  }
  const plugins = data.plugins || [];
  const regs = data.registries || [];
  const sub = STATE.pluginsSub || "installed";
  const ingestEp = data.ingest_endpoint || "http://127.0.0.1:8765/api/v2/events/batch";

  let bodyHtml = "";
  if (sub === "installed") {
    bodyHtml = plugins.length ? `
      <div class="agent-grid">
        ${plugins.map(pl => {
          const ds = pl.daemon_status || {};
          const enabled = Boolean(pl.enabled);
          const cnt = (pl.counts || {}).total || 0;
          return `
            <div class="agent-card ${enabled ? "connected" : ""}">
              <div>
                <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
                  <div style="display:flex;align-items:center;gap:7px;">
                    <span class="sb-ic">${channelIconSvg(pl.icon || "plug")}</span>
                    <strong style="font-size:14px;">${esc(pl.name)}</strong>
                    <span class="chip mono">v${esc(pl.version)}</span>
                  </div>
                  <div style="display:flex;align-items:center;gap:6px;">
                    ${ds.configured ? `<span class="chip ${ds.running ? "ok" : ""}">${ds.running ? `运行中 · PID ${ds.pid}` : "进程已停"}</span>` : ""}
                    <button class="switch ${enabled ? "on" : ""}" role="switch" aria-checked="${enabled}" onclick="togglePluginEnabled('${esc(pl.id)}', ${!enabled})" title="启用或停用连接器"></button>
                  </div>
                </div>
                <div style="font-size:12px;color:var(--fg-2);margin-top:6px;">${esc(pl.description || "")}</div>
                <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:7px;">
                  <span class="scope-tag mono">${esc(pl.source_namespace)}</span>
                  <span class="scope-tag">${privacyLabel(pl.default_privacy)}</span>
                  <span class="scope-tag">已收录 ${fmtNum(cnt)} 条</span>
                  <span class="scope-tag">作者：${esc(pl.author || "Community")}</span>
                </div>
                ${pl.disclaimer ? `<div style="font-size:11px;color:var(--muted);margin-top:7px;line-height:1.45;">⚠ ${esc(pl.disclaimer)}</div>` : ""}
              </div>
              <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding-top:9px;border-top:1px solid var(--line-2);flex-wrap:wrap;">
                <div style="display:flex;gap:6px;flex-wrap:wrap;">
                  ${enabled ? `<button class="pill sm primary" onclick="switchTab('channels', '${esc(pl.source_namespace)}')">打开视图 →</button>` : ""}
                  ${ds.configured ? (ds.running
                    ? `<button class="pill sm outline" onclick="togglePluginDaemon('${esc(pl.id)}', false)">停止进程</button>`
                    : `<button class="pill sm outline" onclick="togglePluginDaemon('${esc(pl.id)}', true)">启动进程</button>`) : ""}
                </div>
                <button class="pill sm danger" onclick="uninstallPlugin('${esc(pl.id)}', '${esc(pl.name)}')">卸载</button>
              </div>
            </div>
          `;
        }).join("")}
      </div>
    ` : `
      <div class="list">
        <div class="empty">
          <strong>当前还没有安装任何社区连接器</strong>
          Raw Memory 主程序保持 100% 中立，不包含第三方聊天或社交平台的专用代码。你可以切到「安装插件」导入 <code>.rmplugin</code> 包、粘贴社区 Git 仓库地址，或订阅第三方社区插件市场。
          <div style="margin-top:12px;">
            <button class="pill sm solid" onclick="STATE.pluginsSub='install'; renderPlugins();">前往安装连接器 →</button>
          </div>
        </div>
      </div>
    `;
  } else if (sub === "install") {
    bodyHtml = `
      <div class="list" style="margin-bottom:14px;">
        <div class="list-pad">
          <div style="font-size:13.5px;font-weight:650;margin-bottom:4px;">插件使用方法（3 步零侵入隔离）</div>
          <div style="font-size:12px;color:var(--fg-2);line-height:1.7;">
            <strong>① 安装</strong>：通过下方上传 <code>.rmplugin</code> 压缩包、填写 Git/下载链接，或订阅社区目录一键安装到 <code>${esc(data.plugins_dir || "")}</code>；<br/>
            <strong>② 启停与独立授权</strong>：如插件自带本地后台采集进程，由用户自行点「启动进程」并单独授权给该插件（主应用不绑定第三方平台权限）；<br/>
            <strong>③ 隐私放行</strong>：所有社区插件数据默认遵循其隐私边界（IM/社交默认 <code>local_only</code> 仅本机私密），放行后才进入 Agent 记忆。
          </div>
        </div>
      </div>

      <div class="agent-grid">
        <div class="agent-card">
          <div>
            <strong style="font-size:14px;">方式一：上传 .rmplugin / .zip 插件包</strong>
            <div style="font-size:12px;color:var(--muted);margin-top:4px;">适用于从社区 Release 下载的离线插件包，自动校验 <code>manifest.json</code> 与路径安全。</div>
          </div>
          <div style="display:flex;gap:8px;align-items:center;">
            <input id="pluginZipUpload" type="file" accept=".rmplugin,.zip" style="display:none;" onchange="uploadPluginPackage(this)" />
            <button class="pill sm solid" onclick="document.getElementById('pluginZipUpload')?.click()">选择 .rmplugin / .zip 包并安装</button>
          </div>
        </div>

        <div class="agent-card">
          <div>
            <strong style="font-size:14px;">方式二：Git 仓库 / 下载链接 / 本地目录安装</strong>
            <div style="font-size:12px;color:var(--muted);margin-top:4px;">支持 <code>https://.../xxx.rmplugin</code>、社区 Git 仓库 URL，或本机开发目录路径。</div>
          </div>
          <div style="display:flex;gap:7px;">
            <input id="pluginInstallUrl" type="text" style="flex:1;" placeholder="https://github.com/... 或 /path/to/plugin" />
            <button class="pill sm primary" onclick="installPluginFromUrl()">安装</button>
          </div>
        </div>
      </div>

      <div class="list">
        <div class="list-pad">
          <div style="font-size:13.5px;font-weight:650;margin-bottom:4px;">方式三：订阅第三方社区插件目录（Magpie / Obsidian 模式）</div>
          <div style="font-size:12px;color:var(--muted);margin-bottom:10px;">主产品不内置任何第三方平台源地址；你可以自由添加社区维护的 <code>registry.json</code> 清单地址，拉取后一键安装。</div>
          <div style="display:flex;gap:7px;flex-wrap:wrap;margin-bottom:12px;">
            <input id="pluginRegUrl" type="text" style="flex:2;min-width:220px;" placeholder="社区 registry.json URL 或本地文件路径" />
            <input id="pluginRegName" type="text" style="flex:1;min-width:130px;" placeholder="源名称（选填）" />
            <button class="pill sm primary" onclick="addPluginRegistry()">添加社区源</button>
          </div>
          ${regs.length ? regs.map(r => {
            const cat = STATE.pluginRegistryCatalogs[r.url];
            return `
              <div style="border:1px solid var(--line);border-radius:10px;padding:11px 13px;margin-top:8px;background:var(--card-2);">
                <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
                  <div>
                    <strong style="font-size:13px;">${esc(r.name || r.url)}</strong>
                    <div class="mono" style="font-size:11px;color:var(--muted);">${esc(r.url)}</div>
                  </div>
                  <div style="display:flex;gap:6px;">
                    <button class="pill sm outline" onclick="fetchPluginRegistryCatalog('${esc(r.url)}')">刷新目录</button>
                    <button class="pill sm danger" onclick="removePluginRegistry('${esc(r.url)}')">移除</button>
                  </div>
                </div>
                ${cat && (cat.plugins || []).length ? `
                  <div style="display:flex;flex-direction:column;gap:7px;margin-top:10px;">
                    ${cat.plugins.map(cp => `
                      <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;padding:8px 10px;border-radius:8px;background:var(--card);border:1px solid var(--line-2);">
                        <div>
                          <div style="font-size:12.5px;font-weight:600;">${esc(cp.name)} <span class="chip mono">v${esc(cp.version || "0.1.0")}</span> <span class="chip">${esc(cp.source_namespace || "")}</span></div>
                          <div style="font-size:11.5px;color:var(--fg-2);margin-top:2px;">${esc(cp.description || "")}</div>
                        </div>
                        <button class="pill sm primary" onclick="installPluginFromUrl('${esc(cp.download_url || cp.repository || "")}')">一键安装</button>
                      </div>
                    `).join("")}
                  </div>
                ` : ""}
              </div>
            `;
          }).join("") : `<div style="font-size:12px;color:var(--muted);">尚未订阅社区源。添加后即可在此浏览并一键安装社区连接器。</div>`}
        </div>
      </div>
    `;
  } else {
    const valRes = STATE.pluginValResult;
    const packRes = STATE.pluginPackResult;
    const scafRes = STATE.pluginScaffoldResult;
    const sampleBus = JSON.stringify({
      events: [{
        source: "im.my_connector",
        kind: "message",
        t_start: Date.now(),
        actor: "Alice",
        content: { title: "会话标题", text: "正文内容" },
        context: { session_id: "room_001", session_name: "项目群", is_group: true },
        provenance: { connector: "my-connector-id", source_id: "msg-001" },
        privacy: { tier: "local_only" }
      }]
    }, null, 2);

    bodyHtml = `
      <div class="list" style="margin-bottom:14px;">
        <div class="list-pad">
          <div style="font-size:13.5px;font-weight:650;margin-bottom:6px;">插件上传与社区发布流程（4 步完成）</div>
          <div style="font-size:12px;color:var(--fg-2);line-height:1.75;">
            <strong>第 1 步 · 独立建仓开发</strong>：用下方「脚手架生成器」创建独立插件目录（含 <code>manifest.json</code> 与事件推送脚本），数据统一推送到本地开放总线 <code>POST ${esc(ingestEp)}</code>；<br/>
            <strong>第 2 步 · 校验并打包 <code>.rmplugin</code></strong>：点击下方「一键打包」，自动校验协议、产出 <code>&lt;id&gt;-v&lt;ver&gt;.rmplugin</code>、计算 <code>SHA-256</code> 并生成标准 <code>registry-entry.json</code>；<br/>
            <strong>第 3 步 · 上传 Release 托管</strong>：把插件源码推到你自己的独立 GitHub 仓库（写明社区免责声明），创建 Release 并上传打包好的 <code>.rmplugin</code> 文件；<br/>
            <strong>第 4 步 · 提交到社区目录（或直接分享）</strong>：把生成的 <code>registry-entry.json</code> 通过 PR 提交到任意社区目录仓库的 <code>registry.json</code>，其他用户在「安装插件」页订阅该目录或直接贴入 Release 链接即可一键安装。
          </div>
        </div>
      </div>

      <div class="list" style="margin-bottom:14px;">
        <div class="list-pad">
          <div style="font-size:13.5px;font-weight:650;margin-bottom:8px;">工具一：校验 & 一键打包为可上传的 .rmplugin</div>
          <div style="display:flex;gap:7px;flex-wrap:wrap;">
            <input id="plugAuthorDir" type="text" style="flex:1;min-width:240px;" placeholder="/path/to/my-rawmemory-connector" value="${esc(scafRes ? scafRes.plugin_dir : "")}" />
            <button class="pill sm outline" onclick="validatePluginDirUi()">校验 manifest.json</button>
            <button class="pill sm solid" onclick="packPluginDirUi()">一键打包 .rmplugin</button>
          </div>
          ${valRes ? `
            <div class="mem-fb-note ${valRes.ok ? "ok" : "bad"}" style="margin-top:10px;">
              <strong>${valRes.ok ? "✓ 协议校验通过" : "✕ 协议校验失败"}</strong>
              ${(valRes.errors || []).length ? `<span>· ${esc(valRes.errors.join("；"))}</span>` : ""}
              ${(valRes.warnings || []).length ? `<span>· 提示：${esc(valRes.warnings.join("；"))}</span>` : ""}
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
                <span style="font-size:12px;font-weight:600;">社区目录 PR 条目（registry-entry.json）</span>
                <button class="pill sm outline" onclick="copyTextVal(JSON.stringify(STATE.pluginPackResult.registry_entry, null, 2), '已复制社区目录条目 JSON')">复制条目</button>
              </div>
              <pre class="code-pre">${esc(JSON.stringify(packRes.registry_entry, null, 2))}</pre>
            </div>
          ` : ""}
        </div>
      </div>

      <div class="list" style="margin-bottom:14px;">
        <div class="list-pad">
          <div style="font-size:13.5px;font-weight:650;margin-bottom:8px;">工具二：一键生成新连接器脚手架</div>
          <div class="edit-grid" style="margin-bottom:10px;">
            <div class="edit-field full"><label>生成目录路径</label><input id="scafDir" type="text" placeholder="~/Downloads/rawmemory-connector-demo" /></div>
            <div class="edit-field"><label>插件 ID（小写字母/数字/连字符）</label><input id="scafId" type="text" placeholder="rawmemory-connector-demo" /></div>
            <div class="edit-field"><label>显示名称</label><input id="scafName" type="text" placeholder="Demo IM 连接器" /></div>
            <div class="edit-field"><label>数据命名空间 (source_namespace)</label><input id="scafNs" type="text" placeholder="im.demo" /></div>
            <div class="edit-field"><label>作者</label><input id="scafAuthor" type="text" value="Community Author" /></div>
          </div>
          <div style="display:flex;justify-content:flex-end;">
            <button class="pill sm primary" onclick="scaffoldPluginDirUi()">生成脚手架项目</button>
          </div>
          ${scafRes ? `<div class="mem-fb-note ok" style="margin-top:10px;"><strong>✓ 已生成脚手架</strong><span>· ${esc(scafRes.plugin_dir)}（可直接点击上方「一键打包」或去「安装插件」加载）</span></div>` : ""}
        </div>
      </div>

      <div class="list">
        <div class="list-pad">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;">
            <div>
              <div style="font-size:13.5px;font-weight:650;">开放本地事件总线协议（Connector Protocol v1）</div>
              <div style="font-size:11.5px;color:var(--muted);">任意语言（Swift / Python / Rust / Node / Go）均可直接 POST 到 <code>${esc(ingestEp)}</code></div>
            </div>
            <button class="pill sm outline" onclick="copyTextVal(document.getElementById('sampleBusPre')?.textContent || '', '已复制事件协议示例')">复制示例</button>
          </div>
          <pre id="sampleBusPre" class="code-pre">${esc(sampleBus)}</pre>
        </div>
      </div>
    `;
  }

  el.innerHTML = `
    <div class="tl-head">
      <div>
        <div class="tl-date">Open Connector Plugin Protocol v1 · 主产品与第三方平台物理隔离</div>
        <h1 class="tl-title">连接器与社区插件</h1>
        <div class="tl-sub">主引擎只提供开放数据总线与通用阅读器，所有第三方 IM / 社交 / 笔记接入均以独立社区插件形式按需安装与运行。</div>
      </div>
      <div class="sub-seg">
        <button class="${sub === "installed" ? "on" : ""}" onclick="STATE.pluginsSub='installed'; renderPlugins();">已安装 (${plugins.length})</button>
        <button class="${sub === "install" ? "on" : ""}" onclick="STATE.pluginsSub='install'; renderPlugins();">安装插件（使用方法）</button>
        <button class="${sub === "author" ? "on" : ""}" onclick="STATE.pluginsSub='author'; renderPlugins();">开发与上传插件</button>
      </div>
    </div>
    ${bodyHtml}
  `;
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
  try {
    const res = await fetch("/api/command/search?limit=24&q=" + encodeURIComponent(q || "")).then(r => r.json());
    STATE.cmdkItems = res.items || [];
    STATE.cmdkSelectedIdx = 0;
    renderCmdK();
  } catch (err) {
    console.error(err);
  }
}

function selectCmdK(idx) {
  STATE.cmdkSelectedIdx = idx;
  renderCmdK();
}

function jumpCmdK(idx) {
  const it = STATE.cmdkItems[idx];
  if (!it) return;
  closeCmdK();
  if (it.nav === "browser") {
    switchTab("channels", "browser");
  } else if (it.nav && it.nav !== "today") {
    switchTab("channels", it.nav);
    if (it.session_id) openPluginSession(it.session_id);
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

function renderCmdK() {
  const box = document.getElementById("cmdkBody");
  if (!box) return;
  const items = STATE.cmdkItems || [];
  if (!items.length) {
    box.innerHTML = `<div style="grid-column:1/-1;padding:42px 20px;text-align:center;color:var(--muted);font-size:12.5px;">没有匹配到记忆或记录，换个关键词试试</div>`;
    return;
  }
  const sel = items[STATE.cmdkSelectedIdx] || items[0];
  box.innerHTML = `
    <div class="cmdk-list">
      ${items.map((it, i) => `
        <button class="cmdk-row ${i === STATE.cmdkSelectedIdx ? "on" : ""}" onclick="selectCmdK(${i})" ondblclick="jumpCmdK(${i})">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;">
            <span style="font-size:12.5px;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(it.title)}</span>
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
        <div style="font-size:14px;font-weight:650;margin-bottom:8px;">${esc(sel.title)}</div>
        <div style="font-size:12.5px;color:var(--fg-2);line-height:1.6;white-space:pre-wrap;word-break:break-word;">${esc(sel.body)}</div>
      </div>
      <div style="display:flex;align-items:center;justify-content:flex-end;gap:8px;margin-top:16px;padding-top:10px;border-top:1px solid var(--line-2);">
        <button class="pill sm outline" onclick="jumpCmdK(${STATE.cmdkSelectedIdx})">前往查看</button>
        <button class="pill sm primary" onclick="copyCmdKForAgent(${STATE.cmdkSelectedIdx})">复制给 Agent ↵</button>
      </div>
    </div>
  `;
}

document.addEventListener("keydown", (ev) => {
  if ((ev.metaKey || ev.ctrlKey) && ev.key.toLowerCase() === "k") {
    ev.preventDefault();
    if (STATE.cmdkOpen) closeCmdK(); else openCmdK();
  } else if (ev.key === "Escape" && STATE.cmdkOpen) {
    closeCmdK();
  }
});

