// ==================== View 3: Memory & Decisions Studio (2-Column User Workspace) ====================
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

async function loadMemoryLibrary() {
  try {
    const params = new URLSearchParams({ range: "all", kind: "artifacts", limit: "500" });
    if (STATE.project) params.set("project", STATE.project);
    if (STATE.memIncludeDismissed) params.set("include_dismissed", "true");
    STATE.memLibrary = await fetch("/api/timeline/memory?" + params.toString()).then(r => r.json());
    renderMemory();
    renderSidebar();
  } catch (err) {
    console.error(err);
  }
}

function _resolveMemoryScopeType(item) {
  const sc = (item && item.effective_scope) || {};
  const raw = String(sc.scope_type || sc.scope || "").trim().toLowerCase();
  if (raw === "ephemeral" || sc.expires_at) return "ephemeral";
  if (raw === "project") return "project";
  if (raw === "global") return "global";
  return (item && (item.project || sc.project)) ? "project" : "global";
}

function _captureMemoryComposeDraft() {
  const t = document.getElementById("ms_new_title");
  if (!t) return;
  STATE.memComposeDraft = {
    title: t.value || "",
    body: document.getElementById("ms_new_body")?.value || "",
    scope: document.getElementById("ms_new_scope")?.value || "global",
    project: document.getElementById("ms_new_proj")?.value ?? (STATE.project || ""),
    privacy_tier: document.getElementById("ms_new_priv")?.value || "shareable",
    tags: document.getElementById("ms_new_tags")?.value || "",
  };
}

function setMemoryComposeType(nextType) {
  _captureMemoryComposeDraft();
  STATE.memComposeType = nextType;
  renderMemory();
}

async function saveMemoryStudioEdit(id, artifactType) {
  const title = (document.getElementById("ms_ed_title")?.value || "").trim();
  const body = (document.getElementById("ms_ed_body")?.value || "").trim();
  const scope = document.getElementById("ms_ed_scope")?.value || "global";
  const project = (document.getElementById("ms_ed_proj")?.value || "").trim();
  const privacy_tier = document.getElementById("ms_ed_priv")?.value || "shareable";
  const kind = document.getElementById("ms_ed_kind")?.value;
  const tagsRaw = document.getElementById("ms_ed_tags")?.value || "";
  if (!title || !body) { showToast("标题和正文不能为空"); return; }

  const allItems = ((STATE.memLibrary || STATE.timeline || {}).items || []);
  const orig = allItems.find(x => x.id === id) || null;
  const origScope = orig ? _resolveMemoryScopeType(orig) : null;
  const origProj = orig ? String(orig.project || (orig.effective_scope || {}).project || "").trim() : "";

  const payload = {
    artifact_type: artifactType,
    target_id: id,
    title,
    body,
    privacy_tier,
    trust_level: "user_direct",
    needs_review: false,
  };
  if (!orig || scope !== origScope) {
    payload.scope = scope;
  }
  if (!orig || project !== origProj || scope !== origScope) {
    payload.project = scope === "global" ? "" : project;
  }
  if (artifactType === "memory") {
    if (kind) payload.kind = kind;
    payload.tags = tagsRaw.split(/[,，\s]+/).map(s => s.replace(/^#/, "").trim()).filter(Boolean);
  }
  const r = await fetch("/api/timeline/memory/annotate", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify(payload),
  });
  const d = await r.json().catch(() => ({}));
  if (!r.ok) { showToast(d.detail || "保存失败"); return; }
  STATE.memEditingId = null;
  showToast(d.superseded_from ? "已保存新版决策并保留取代链" : "已保存修改并同步至 Agent 记忆");
  await loadMemoryLibrary();
  await loadTimeline();
}

async function createMemoryStudioItem() {
  const title = (document.getElementById("ms_new_title")?.value || "").trim();
  const body = (document.getElementById("ms_new_body")?.value || "").trim();
  const scope = document.getElementById("ms_new_scope")?.value || "global";
  const project = (document.getElementById("ms_new_proj")?.value || "").trim();
  const privacy_tier = document.getElementById("ms_new_priv")?.value || "shareable";
  const tagsRaw = document.getElementById("ms_new_tags")?.value || "";
  if (!title || !body) { showToast("请填写标题和详细内容"); return; }
  const r = await fetch("/api/timeline/memory/create", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({
      target_type: STATE.memComposeType || "preference",
      title,
      body,
      scope,
      project: project || null,
      privacy_tier,
      tags: tagsRaw.split(/[,，\s]+/).map(s => s.replace(/^#/, "").trim()).filter(Boolean),
    }),
  });
  const d = await r.json().catch(() => ({}));
  if (!r.ok) { showToast(d.detail || "创建失败"); return; }
  STATE.memShowCompose = false;
  STATE.memComposeDraft = null;
  if (d.id) STATE.memSelectedId = d.id;
  showToast("已写入长期记忆并即时生效");
  await loadMemoryLibrary();
  await loadTimeline();
}

async function toggleMemoryStudioPrivacy(id, artifactType, currentTier) {
  const nextTier = currentTier === "shareable" ? "local_only" : "shareable";
  const r = await fetch("/api/timeline/memory/annotate", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({ artifact_type: artifactType, target_id: id, privacy_tier: nextTier }),
  });
  if (!r.ok) { showToast("切换失败"); return; }
  showToast(nextTier === "shareable" ? "已放行给 Agent 生效" : "已切为仅本机私密");
  await loadMemoryLibrary();
  await loadTimeline();
}

async function runMemoryStudioFeedback(id, artifactType, verdict) {
  const note = (document.getElementById("ms_fb_note")?.value || "").trim();
  const r = await fetch("/api/timeline/memory/feedback", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({ artifact_type: artifactType, target_id: id, verdict, note, apply_action: true }),
  });
  if (!r.ok) { showToast("提交反馈失败"); return; }
  const labels = {
    accurate: "已核验准确 · 标记为本人核验",
    over_extrapolated: "已标记不准确 · 暂停向 Agent 注入",
    stale: "已标记过时 · 已退出生效范围",
    noise: "已归档为噪点",
  };
  showToast(labels[verdict] || "已保存反馈");
  await loadMemoryLibrary();
  await loadTimeline();
}

async function restoreMemoryStudioItem(id, artifactType) {
  const r = await fetch("/api/timeline/memory/restore", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({ artifact_type: artifactType, target_id: id }),
  });
  if (!r.ok) { showToast("恢复失败"); return; }
  showToast("已恢复生效");
  await loadMemoryLibrary();
  await loadTimeline();
}

function renderMemory() {
  const el = document.getElementById("tab-memory");
  if (!el) return;
  const data = STATE.memLibrary || STATE.timeline;
  if (!data) {
    el.innerHTML = `<div style="flex:1;display:flex;align-items:center;justify-content:center;"><div class="empty">正在加载记忆与决策库…</div></div>`;
    return;
  }

  const allArtifacts = (data.items || []).filter(x => x.artifact_type === "decision" || x.artifact_type === "memory");
  const q = (STATE.memQuery || "").trim().toLowerCase();
  const byKind = {};
  let cntShareable = 0;
  let cntLocal = 0;
  allArtifacts.forEach(it => {
    if (it.dismissed && !STATE.memIncludeDismissed) return;
    const k = it.artifact_type === "decision" ? "decision" : (it.memory_kind || "fact");
    byKind[k] = (byKind[k] || 0) + 1;
    const tier = (it.effective_scope || {}).privacy_tier || "local_only";
    if (tier === "local_only") cntLocal += 1;
    else cntShareable += 1;
  });

  const filtered = allArtifacts.filter(it => {
    if (it.dismissed && !STATE.memIncludeDismissed) return false;
    const k = it.artifact_type === "decision" ? "decision" : (it.memory_kind || "fact");
    if (STATE.memKind && STATE.memKind !== "all" && k !== STATE.memKind) return false;
    const tier = (it.effective_scope || {}).privacy_tier || "local_only";
    if (STATE.memPrivacy === "shareable" && tier === "local_only") return false;
    if (STATE.memPrivacy === "local_only" && tier !== "local_only") return false;
    if (q) {
      const hay = `${it.title || ""} ${it.body || ""} ${it.project || ""} ${(it.tags || []).join(" ")}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  if (!STATE.memSelectedId || !filtered.some(x => x.id === STATE.memSelectedId)) {
    STATE.memSelectedId = filtered.length ? filtered[0].id : null;
  }
  const cur = filtered.find(x => x.id === STATE.memSelectedId) || null;
  const typeCatalog = typeof MEMORY_TYPE_CATALOG !== "undefined" ? MEMORY_TYPE_CATALOG : [];

  const listHtml = filtered.length
    ? filtered.map(it => {
        const on = !STATE.memShowCompose && cur && cur.id === it.id;
        const sc = it.effective_scope || {};
        const isAllow = sc.privacy_tier !== "local_only";
        const tone = it.kind_tone || (it.artifact_type === "decision" ? "indigo" : "sky");
        const evCnt = Number(it.evidence_count || (it.evidence_samples || []).length || 0);
        return `
          <button class="mid-item ${on ? "on" : ""} ${it.dismissed ? "is-dim" : ""}" style="flex-direction:column;align-items:flex-start;gap:5px;" onclick="STATE.memSelectedId='${esc(it.id)}'; STATE.memShowCompose=false; STATE.memEditingId=null; renderMemory();">
            <div style="width:100%;display:flex;align-items:center;justify-content:space-between;gap:6px;">
              <div style="display:flex;align-items:center;gap:6px;min-width:0;">
                <span class="kind-pill ${tone}" style="font-size:10px;padding:1px 6px;">${esc(it.kind_label || (it.artifact_type === "decision" ? "决策" : "记忆"))}</span>
                <span style="font-size:12.5px;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(it.title)}</span>
              </div>
              <span class="dot ${isAllow ? "ok" : "amber"}" title="${isAllow ? "已放行 Agent" : "仅本机私密"}"></span>
            </div>
            <div style="font-size:11.5px;color:var(--fg-2);display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;line-height:1.45;">${esc((it.body || "").slice(0, 140))}</div>
            <div style="width:100%;display:flex;align-items:center;justify-content:space-between;gap:6px;font-size:10.5px;color:var(--muted);">
              <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(sc.scope_label || "全局")}${evCnt ? ` · ${evCnt} 条证据` : ""}${it.dismissed ? " · 已撤回" : ""}</span>
              <span class="mono" style="flex:none;">${esc(fmtTimeShort(it.t_start || it.updated_at))}</span>
            </div>
          </button>`;
      }).join("")
    : `<div class="empty" style="padding:36px 16px;"><strong>暂无匹配记忆</strong>可点击上方「+ 新建」手工录入，或在任意数据源中点击「✦ 沉淀为记忆」。</div>`;

  let rightHtml = "";
  if (STATE.memShowCompose) {
    const activeMeta = typeCatalog.find(t => t.key === STATE.memComposeType) || typeCatalog[1] || { label: "偏好", desc: "" };
    const dr = STATE.memComposeDraft || { title: "", body: "", scope: "global", project: STATE.project || "", privacy_tier: "shareable", tags: "" };
    rightHtml = `
      <div class="detail-head">
        <div>
          <div style="font-size:15px;font-weight:650;">+ 新建长期记忆或决策</div>
          <div style="font-size:12px;color:var(--muted);margin-top:2px;">手动记录的条目默认标记为本人核验，即时同步给已接入的 AI Agent</div>
        </div>
        <button class="pill sm outline" onclick="STATE.memShowCompose=false; STATE.memComposeDraft=null; renderMemory();">取消</button>
      </div>
      <div class="detail-scroll">
        <div style="max-width:740px;width:100%;margin:0 auto;display:flex;flex-direction:column;gap:14px;">
          <div class="list"><div class="list-pad" style="display:flex;flex-direction:column;gap:12px;">
            <div>
              <div style="font-size:11.5px;color:var(--muted);margin-bottom:6px;">选择类型</div>
              <div class="fb-chip-row">
                ${typeCatalog.map(t => `
                  <button class="fb-chip ${STATE.memComposeType === t.key ? "on" : ""}" onclick="setMemoryComposeType('${esc(t.key)}')">
                    <span style="display:inline-block;width:6px;height:6px;border-radius:50%;background:${STATE.memComposeType === t.key ? "currentColor" : t.color};margin-right:4px;"></span>${esc(t.label)}
                  </button>
                `).join("")}
              </div>
              <div style="font-size:11.5px;color:var(--muted);margin-top:5px;">${esc(activeMeta.desc)}</div>
            </div>
            <div class="edit-grid">
              <div class="edit-field full"><label>标题</label><input id="ms_new_title" type="text" value="${esc(dr.title)}" oninput="_captureMemoryComposeDraft()" placeholder="用一句清晰的结论概括这条记忆或决策…" /></div>
              <div class="edit-field full"><label>详细说明</label><textarea id="ms_new_body" style="min-height:110px;" oninput="_captureMemoryComposeDraft()" placeholder="写明约束条件、理由、偏好细节或操作步骤…">${esc(dr.body)}</textarea></div>
              <div class="edit-field"><label>生效范围</label><select id="ms_new_scope" onchange="_captureMemoryComposeDraft()"><option value="global" ${dr.scope === "global" ? "selected" : ""}>全局生效（所有 Agent 共享）</option><option value="project" ${dr.scope === "project" ? "selected" : ""}>仅指定项目生效</option><option value="ephemeral" ${dr.scope === "ephemeral" ? "selected" : ""}>短期生效（7 天后退出）</option></select></div>
              <div class="edit-field"><label>归属项目（选指定项目时填写）</label><input id="ms_new_proj" type="text" value="${esc(dr.project)}" oninput="_captureMemoryComposeDraft()" placeholder="留空则全局" /></div>
              <div class="edit-field"><label>可见边界</label><select id="ms_new_priv" onchange="_captureMemoryComposeDraft()"><option value="shareable" ${dr.privacy_tier !== "local_only" ? "selected" : ""}>已对 Agent 生效（放行）</option><option value="local_only" ${dr.privacy_tier === "local_only" ? "selected" : ""}>仅本机私密</option></select></div>
              <div class="edit-field"><label>标签（空格或逗号分隔）</label><input id="ms_new_tags" type="text" value="${esc(dr.tags)}" oninput="_captureMemoryComposeDraft()" placeholder="架构, 偏好, 规范" /></div>
            </div>
            <div style="display:flex;justify-content:flex-end;gap:8px;">
              <button class="pill sm outline" onclick="STATE.memShowCompose=false; STATE.memComposeDraft=null; renderMemory();">取消</button>
              <button class="pill sm solid" onclick="createMemoryStudioItem()">保存并生效</button>
            </div>
          </div></div>
        </div>
      </div>
    `;
  } else if (cur) {
    const sc = cur.effective_scope || {};
    const scType = _resolveMemoryScopeType(cur);
    const curProjVal = String(cur.project || sc.project || "").trim();
    const isAllow = sc.privacy_tier !== "local_only";
    const isEditing = STATE.memEditingId === cur.id;
    const tone = cur.kind_tone || (cur.artifact_type === "decision" ? "indigo" : "sky");
    const isVerified = sc.trust_level === "user_direct" || (cur.feedback && cur.feedback.verdict === "accurate");
    const rawSrcs = Array.isArray(cur.sources) ? cur.sources : [];
    const srcGroups = rawSrcs.map(s => (
      typeof s === "string"
        ? { source: s, label: (typeof CHANNEL_LABELS !== "undefined" && CHANNEL_LABELS[s]) || s, count: 0, samples: [] }
        : {
            source: String(s.source || ""),
            label: String(s.label || (typeof CHANNEL_LABELS !== "undefined" && CHANNEL_LABELS[s.source]) || s.source || "原始来源"),
            count: Number(s.count || 0),
            samples: Array.isArray(s.samples) ? s.samples : [],
          }
    )).filter(g => g.source || g.label);
    const samples = [];
    if (Array.isArray(cur.evidence_samples) && cur.evidence_samples.length) {
      samples.push(...cur.evidence_samples);
    } else {
      srcGroups.forEach(g => {
        (g.samples || []).forEach(sp => {
          samples.push({ ...sp, source: sp.source || g.source, source_label: g.label });
        });
      });
    }
    const evTotal = Number(cur.evidence_count || samples.length || 0);

    rightHtml = `
      <div class="detail-head">
        <div style="min-width:0;">
          <div style="font-size:15px;font-weight:650;display:flex;align-items:center;gap:7px;flex-wrap:wrap;">
            <span class="kind-pill ${tone}">${esc(cur.kind_label || (cur.artifact_type === "decision" ? "决策" : "记忆"))}</span>
            <span style="word-break:break-word;">${esc(cur.title)}</span>
            ${isVerified ? `<span class="chip ok">✓ 本人核验</span>` : ""}
            ${cur.needs_review ? `<span class="chip amber">⚠ 待复核</span>` : ""}
          </div>
          <div style="font-size:11.5px;color:var(--muted);margin-top:4px;display:flex;align-items:center;gap:7px;flex-wrap:wrap;">
            <span>${esc(sc.scope_label || "全局生效")}</span>
            <span>·</span>
            <span>${esc(sc.status_label || "生效中")}</span>
            ${cur.t_start ? `<span>·</span><span class="mono">${esc(fmtTimeShort(cur.t_start))}</span>` : ""}
          </div>
        </div>
        <div style="display:flex;align-items:center;gap:7px;flex-wrap:wrap;flex:none;">
          ${!isVerified && !cur.dismissed ? `<button class="pill sm outline" onclick="runMemoryStudioFeedback('${esc(cur.id)}', '${esc(cur.artifact_type)}', 'accurate')">✓ 确认准确</button>` : ""}
          <button class="pill sm outline ${isEditing ? "selected" : ""}" onclick="STATE.memEditingId=${isEditing ? "null" : `'${esc(cur.id)}'`}; renderMemory();">${isEditing ? "取消编辑" : "编辑"}</button>
          <div style="display:inline-flex;align-items:center;gap:8px;padding:3px 6px 3px 10px;border-radius:999px;background:var(--pill);border:1px solid var(--line);">
            <span style="font-size:11.5px;font-weight:500;">${isAllow ? "Agent 可用" : "仅本机"}</span>
            <button class="switch ${isAllow ? "on" : ""}" role="switch" aria-checked="${isAllow}" onclick="toggleMemoryStudioPrivacy('${esc(cur.id)}', '${esc(cur.artifact_type)}', '${esc(sc.privacy_tier || "local_only")}')"></button>
          </div>
          ${cur.dismissed
            ? `<button class="pill sm primary" onclick="restoreMemoryStudioItem('${esc(cur.id)}', '${esc(cur.artifact_type)}')">恢复</button>`
            : `<button class="pill sm danger" onclick="runMemoryStudioFeedback('${esc(cur.id)}', '${esc(cur.artifact_type)}', 'noise')">归档</button>`}
        </div>
      </div>

      <div class="detail-scroll">
        <div style="max-width:780px;width:100%;margin:0 auto;display:flex;flex-direction:column;gap:14px;">
          ${isEditing ? `
            <div class="list"><div class="list-pad" style="display:flex;flex-direction:column;gap:12px;">
              <div style="font-size:13px;font-weight:650;">编辑这条${cur.artifact_type === "decision" ? "决策（保存将自动生成新版本并保留取代链）" : "记忆"}</div>
              <div class="edit-grid">
                <div class="edit-field full"><label>标题</label><input id="ms_ed_title" type="text" value="${esc(cur.title || "")}" /></div>
                <div class="edit-field full"><label>正文</label><textarea id="ms_ed_body" style="min-height:120px;">${esc(cur.body || "")}</textarea></div>
                ${cur.artifact_type === "memory" ? `
                  <div class="edit-field"><label>记忆类型</label><select id="ms_ed_kind">${typeCatalog.filter(t => t.key !== "decision").map(t => `<option value="${t.key}" ${(cur.memory_kind || "fact") === t.key ? "selected" : ""}>${esc(t.label)}</option>`).join("")}</select></div>
                  <div class="edit-field"><label>标签</label><input id="ms_ed_tags" type="text" value="${esc((cur.tags || []).join(", "))}" /></div>
                ` : ""}
                <div class="edit-field"><label>范围</label><select id="ms_ed_scope"><option value="global" ${scType === "global" ? "selected" : ""}>全局</option><option value="project" ${scType === "project" ? "selected" : ""}>指定项目</option><option value="ephemeral" ${scType === "ephemeral" ? "selected" : ""}>短期${sc.expiry_label ? `（${esc(sc.expiry_label)}）` : ""}</option></select></div>
                <div class="edit-field"><label>所属项目</label><input id="ms_ed_proj" type="text" value="${esc(curProjVal)}" placeholder="留空则全局" /></div>
                <div class="edit-field"><label>可见性</label><select id="ms_ed_priv"><option value="shareable" ${isAllow ? "selected" : ""}>Agent 可用</option><option value="local_only" ${!isAllow ? "selected" : ""}>仅本机</option></select></div>
              </div>
              <div style="display:flex;justify-content:flex-end;gap:8px;">
                <button class="pill sm outline" onclick="STATE.memEditingId=null; renderMemory();">取消</button>
                <button class="pill sm solid" onclick="saveMemoryStudioEdit('${esc(cur.id)}', '${esc(cur.artifact_type)}')">保存修改</button>
              </div>
            </div></div>
          ` : `
            ${(cur.tags || []).length || srcGroups.length ? `
              <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center;">
                ${srcGroups.map(g => `<button class="chip accent" style="cursor:pointer;" data-action="jump-source" data-source="${esc(g.source)}" title="跳转到该原始数据源">来源：${esc(g.label)}${g.count ? ` (${fmtNum(g.count)})` : ""} ↗</button>`).join("")}
                ${(cur.tags || []).map(t => `<span class="chip">#${esc(t)}</span>`).join("")}
              </div>
            ` : ""}
            <div class="md-prose carded">${typeof renderSafeMarkdown === "function" ? renderSafeMarkdown(cur.body || "（暂无详细正文）") : esc(cur.body || "（暂无详细正文）")}</div>
          `}

          <div class="list">
            <div class="list-pad">
              <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px;">
                <strong style="font-size:13px;">原始证据（${fmtNum(evTotal)} 条）</strong>
              </div>
              ${samples.length ? `
                <div style="display:flex;flex-direction:column;gap:8px;">
                  ${samples.map(ev => {
                    const evSrc = String(ev.source || "");
                    const evLabel = ev.source_label || (typeof CHANNEL_LABELS !== "undefined" && CHANNEL_LABELS[evSrc]) || evSrc || "raw";
                    return `
                    <div class="ev-sample">
                      <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:4px;">
                        <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;min-width:0;">
                          <span class="chip">${esc(evLabel)}</span>
                          ${ev.title ? `<strong style="font-size:12px;">${_mdInline(esc(ev.title))}</strong>` : ""}
                          ${ev.privacy_tier === "local_only" ? `<span class="chip amber">仅本机</span>` : ""}
                          ${ev.t_start ? `<span class="mono" style="font-size:10.5px;color:var(--muted);">${esc(fmtTimeShort(ev.t_start))}</span>` : ""}
                        </div>
                        ${evSrc ? `<button style="font-size:11px;color:var(--accent);flex:none;" data-action="jump-source" data-source="${esc(evSrc)}" data-event-id="${esc(ev.id || "")}">打开来源 →</button>` : ""}
                      </div>
                      <div style="font-size:12px;color:var(--fg-2);line-height:1.55;">${_mdInline(esc(ev.snippet || ev.text || ""))}</div>
                    </div>`;
                  }).join("")}
                </div>
              ` : (evTotal > 0
                  ? `<div style="font-size:12px;color:var(--muted);">已绑定 ${fmtNum(evTotal)} 条底层证据（受当前隐私过滤或原始记录已清理影响，暂无法展示正文摘录）。</div>`
                  : `<div style="font-size:12px;color:var(--muted);">该条目由用户手动创建，尚未绑定底层原始记录。</div>`)}
            </div>
          </div>

          <details class="list" style="padding:0;">
            <summary style="padding:11px 16px;font-size:12.5px;font-weight:600;color:var(--muted);cursor:pointer;list-style:none;display:flex;align-items:center;justify-content:space-between;">
              <span>批注与纠偏</span>
              <span style="font-size:11px;">展开 ▾</span>
            </summary>
            <div class="list-pad" style="border-top:1px solid var(--line-2);display:flex;flex-direction:column;gap:9px;">
              <input id="ms_fb_note" type="text" style="width:100%;" placeholder="写下纠偏说明（如：已经过时、表述越权、应限定项目范围…）" />
              <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
                <div style="display:flex;gap:6px;flex-wrap:wrap;">
                  <button class="pill sm outline" onclick="runMemoryStudioFeedback('${esc(cur.id)}', '${esc(cur.artifact_type)}', 'over_extrapolated')">不准确 / 暂停注入</button>
                  <button class="pill sm outline" onclick="runMemoryStudioFeedback('${esc(cur.id)}', '${esc(cur.artifact_type)}', 'stale')">标记过时</button>
                </div>
                <button style="font-size:11.5px;color:var(--muted);" onclick="switchTab('debug'); setDebugSub('memory');">打开开发者忠实度账本 →</button>
              </div>
            </div>
          </details>
        </div>
      </div>

      <div class="detail-foot">
        <span class="mono" style="font-size:10.5px;color:var(--faint);">${esc(cur.artifact_type)} · ${esc(cur.id)}</span>
        <button class="pill sm outline" onclick="copyTextVal(${esc(JSON.stringify(`[${cur.kind_label || cur.artifact_type}] ${cur.title}\n\n${cur.body || ""}`))}, '已复制记忆内容到剪贴板')">复制给 Agent</button>
      </div>
    `;
  } else {
    rightHtml = `
      <div class="detail-scroll">
        <div class="empty" style="max-width:480px;margin:40px auto;">
          <strong>这里存放长期记忆与决策</strong>
          在「今天」或连接器中保存的记忆会自动汇总到这里，开启「Agent 可用」后可被 AI 直接调用。
          <div style="margin-top:14px;display:flex;justify-content:center;gap:8px;">
            <button class="pill sm solid" onclick="STATE.memShowCompose=true; renderMemory();">+ 新建记忆</button>
            <button class="pill sm outline" onclick="switchTab('today')">返回今天 →</button>
          </div>
        </div>
      </div>
    `;
  }

  const activeKinds = typeCatalog.filter(t => byKind[t.key] > 0);
  patchInnerHtmlPreservingState(el, `
    <div class="split-pane">
      <div class="mid-col">
        <div class="mid-head">
          <div class="mid-head-top">
            <span class="mid-title">记忆与决策</span>
            <button class="pill sm solid" onclick="STATE.memShowCompose=!STATE.memShowCompose; STATE.memEditingId=null; renderMemory();">${STATE.memShowCompose ? "取消" : "+ 新建"}</button>
          </div>
          <input id="memSearchInput" type="text" style="width:100%;height:29px;font-size:12px;" value="${esc(STATE.memQuery || "")}" oninput="STATE.memQuery=this.value; renderMemory();" placeholder="搜索标题、内容、项目或标签…" />
          <div class="sub-seg" style="width:100%;display:flex;">
            <button style="flex:1;" class="${STATE.memPrivacy === "all" ? "on" : ""}" onclick="STATE.memPrivacy='all'; renderMemory();">全部 ${cntShareable + cntLocal}</button>
            <button style="flex:1.15;" class="${STATE.memPrivacy === "shareable" ? "on" : ""}" onclick="STATE.memPrivacy='shareable'; renderMemory();">已放行 ${cntShareable}</button>
            <button style="flex:1;" class="${STATE.memPrivacy === "local_only" ? "on" : ""}" onclick="STATE.memPrivacy='local_only'; renderMemory();">仅本机 ${cntLocal}</button>
          </div>
          ${activeKinds.length ? `
            <div style="display:flex;gap:5px;flex-wrap:wrap;align-items:center;">
              <button class="chip ${STATE.memKind === "all" ? "accent" : ""}" style="cursor:pointer;" onclick="STATE.memKind='all'; renderMemory();">全部</button>
              ${activeKinds.map(t => `<button class="chip ${STATE.memKind === t.key ? "accent" : ""}" style="cursor:pointer;" onclick="STATE.memKind='${t.key}'; renderMemory();">${t.label} ${byKind[t.key]}</button>`).join("")}
            </div>
          ` : ""}
          <label style="display:flex;align-items:center;gap:5px;font-size:11px;color:var(--muted);cursor:pointer;">
            <input type="checkbox" ${STATE.memIncludeDismissed ? "checked" : ""} onchange="STATE.memIncludeDismissed=this.checked; loadMemoryLibrary();" />
            <span>显示已忽略条目</span>
          </label>
        </div>
        <div class="mid-scroll">${listHtml}</div>
      </div>
      <div class="detail-col">${rightHtml}</div>
    </div>
  `);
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
function renderProfiles() {
  const el = document.getElementById("tab-profiles");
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
        const ptrs = (p.status_pointers || []).map(sp => `<li><strong>${esc(sp.label)}</strong> — ${_mdInline(esc(sp.how_to_check))}</li>`).join("");
        const notes = (p.tech_notes || []).map(n => `<li>${_mdInline(esc(n))}</li>`).join("");
        return `<div class="prof-card">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:6px;">
            <strong style="font-size:14px;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(p.display_name)}</strong>
            <span class="chip mono accent" style="flex:none;">${esc(p.project)}</span>
          </div>
          <div style="font-size:12.5px;color:var(--fg-2);margin-bottom:10px;">${_mdInline(esc(p.summary))}</div>
          <div class="pill-row">
            ${(p.domains || []).map(d => `<span class="chip accent" title="${esc(d)}">${esc(d)}</span>`).join("")}
            ${(p.repos || []).map(r => `<span class="chip mono" title="${esc(r)}">${esc(r)}</span>`).join("")}
          </div>
          ${ptrs ? `<div style="margin-top:12px;"><div class="pane-h">状态入口</div><ul class="pts">${ptrs}</ul></div>` : ""}
          ${notes ? `<div style="margin-top:12px;"><div class="pane-h">技术备忘</div><ul class="pts">${notes}</ul></div>` : ""}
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
