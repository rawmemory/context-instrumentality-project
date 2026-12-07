// ==================== View 3: Memory Atlas (Multi-Level Tree & Deep Provenance Drawer · REC-149) ====================

const ATLAS_KIND_CATALOG = [
  { key: "decision", label: "决策", desc: "带取代链与明确结论的拍板" },
  { key: "preference", label: "偏好", desc: "个人习惯、审美与长期约束" },
  { key: "fact", label: "事实", desc: "项目、环境与稳定背景知识" },
  { key: "workflow", label: "工作流", desc: "常用步骤、SOP 与操作惯例" },
  { key: "procedure", label: "常驻原则", desc: "长期固定生效的工作原则与步骤" },
  { key: "commitment", label: "承诺", desc: "约定、待办与带期限的事项" },
  { key: "person", label: "人物", desc: "联系人、角色与协作关系" },
  { key: "episode_note", label: "情景要点", desc: "单次讨论或调研的浓缩要点" },
  { key: "manual", label: "手动备忘", desc: "手工写下的硬规则或备忘" },
];

const ATLAS_KIND_MAP = Object.fromEntries(ATLAS_KIND_CATALOG.map((k) => [k.key, k]));
const MA_GROUP_BATCH_SIZE = 50;
const MA_WINDOWING_TOTAL_THRESHOLD = 200;

function _maStateInit() {
  if (!STATE.maGroupBy) STATE.maGroupBy = "project";
  if (!STATE.maPrivacy) STATE.maPrivacy = "all";
  if (typeof STATE.maRedactPreview !== "boolean") STATE.maRedactPreview = false;
  if (typeof STATE.maIncludeInactive !== "boolean") STATE.maIncludeInactive = false;
  if (!STATE.maKind) STATE.maKind = "all";
  if (typeof STATE.maQuery !== "string") STATE.maQuery = "";
  if (typeof STATE.maProfileOpen !== "boolean") STATE.maProfileOpen = false;
  STATE.maProfileCollapsed = !STATE.maProfileOpen;
  if (typeof STATE.maFilterPopoverOpen !== "boolean") STATE.maFilterPopoverOpen = false;
  if (typeof STATE.maMoreMenuOpen !== "boolean") STATE.maMoreMenuOpen = false;
  if (!STATE.maCollapsedGroups || typeof STATE.maCollapsedGroups !== "object") STATE.maCollapsedGroups = {};
  if (!STATE.maGroupVisibleLimits || typeof STATE.maGroupVisibleLimits !== "object") STATE.maGroupVisibleLimits = {};
  if (typeof STATE.maLoadingMore !== "boolean") STATE.maLoadingMore = false;
  if (!STATE.maProvenanceCache || typeof STATE.maProvenanceCache !== "object") STATE.maProvenanceCache = {};
  if (!STATE.maExpandedWindows || typeof STATE.maExpandedWindows !== "object") STATE.maExpandedWindows = {};
  if (!STATE.maExpandedExcerpts || typeof STATE.maExpandedExcerpts !== "object") STATE.maExpandedExcerpts = {};
  if (!STATE.maShowAllEvidence || typeof STATE.maShowAllEvidence !== "object") STATE.maShowAllEvidence = {};
  if (!STATE.maFullTextCache || typeof STATE.maFullTextCache !== "object") STATE.maFullTextCache = {};
  if (!STATE.maFullTextLoading || typeof STATE.maFullTextLoading !== "object") STATE.maFullTextLoading = {};
  if (typeof STATE.maExplicitSelection !== "boolean") STATE.maExplicitSelection = false;
  if (!Array.isArray(STATE.maHistory)) STATE.maHistory = [];
  if (!STATE.maComposeType) STATE.maComposeType = "preference";
  if (!STATE.maViewMode) STATE.maViewMode = "tree";
  if (!STATE.maGraphMode) STATE.maGraphMode = "ego";
  if (STATE.maGraphFocusId === undefined) STATE.maGraphFocusId = null;
  if (typeof STATE.maGraphPinnedGlobal !== "boolean") STATE.maGraphPinnedGlobal = false;
  if (typeof STATE.maGraphEdgePopOpen !== "boolean") STATE.maGraphEdgePopOpen = false;
  if (!Array.isArray(STATE.maGraphBreadcrumbs)) STATE.maGraphBreadcrumbs = [];
  if (typeof STATE.maGraphEntities !== "boolean") STATE.maGraphEntities = false;
  if (typeof STATE.maGraphL1Links !== "boolean") STATE.maGraphL1Links = false;
  if (typeof STATE.maGraphLoading !== "boolean") STATE.maGraphLoading = false;
  if (typeof STATE.maGraphError !== "string") STATE.maGraphError = "";
  if (typeof STATE.maGraphZoomPct !== "number") STATE.maGraphZoomPct = 100;
  if (STATE.maSelectedEpisodeNode === undefined) STATE.maSelectedEpisodeNode = null;
}

function _maKindIconSvg(kind) {
  const icons = {
    decision: `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><circle cx="6" cy="6" r="3"/><circle cx="18" cy="6" r="3"/><circle cx="12" cy="18" r="3"/><path d="M8.5 7.5 12 15l3.5-7.5"/></svg>`,
    preference: `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><line x1="4" y1="7" x2="20" y2="7"/><circle cx="9" cy="7" r="2.2"/><line x1="4" y1="17" x2="20" y2="17"/><circle cx="15" cy="17" r="2.2"/></svg>`,
    fact: `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M4 5.5A2.5 2.5 0 0 1 6.5 3H20v16H6.5A2.5 2.5 0 0 0 4 21.5z"/><line x1="8.5" y1="8" x2="16" y2="8"/><line x1="8.5" y1="12" x2="14" y2="12"/></svg>`,
    workflow: `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="6" height="6" rx="1.5"/><rect x="15" y="14" width="6" height="6" rx="1.5"/><path d="M9 7h4a2 2 0 0 1 2 2v5"/></svg>`,
    procedure: `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><polyline points="9 11 12 14 22 4"/><path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11"/></svg>`,
    commitment: `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M4 15s1-1 4-1 5 2 8 2 4-1 4-1V4s-1 1-4 1-5-2-8-2-4 1-4 1z"/><line x1="4" y1="22" x2="4" y2="15"/></svg>`,
    person: `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="8" r="4"/><path d="M5 20a7 7 0 0 1 14 0"/></svg>`,
    episode_note: `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M19 21l-7-5-7 5V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2z"/></svg>`,
    manual: `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M12 20h9"/><path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4z"/></svg>`,
  };
  return icons[kind] || icons.fact;
}

function _maSourceLabel(src) {
  const s = String(src || "").trim();
  if (!s || s === "manual") return "手动记录";
  const srvLabels = STATE.memAtlas && STATE.memAtlas.source_labels;
  if (srvLabels && srvLabels[s]) return String(srvLabels[s]);
  if (typeof CHANNEL_LABELS !== "undefined" && CHANNEL_LABELS[s]) return CHANNEL_LABELS[s];
  if (s.startsWith("dev.")) return `开发 · ${s.slice(4)}`;
  if (s.startsWith("notes.")) return `笔记 · ${s.slice(6)}`;
  if (s.startsWith("im.")) return `连接器 · ${s.slice(3)}`;
  return s;
}

function _maFmtDateRange(startMs, endMs) {
  const a = startMs ? fmtTimeShort(startMs) : "";
  const b = endMs ? fmtTimeShort(endMs) : "";
  if (a && b && Math.abs(Number(endMs) - Number(startMs)) > 120000) return `${a} – ${b}`;
  return b || a;
}

function _maExpiryLabel(expiresAt) {
  if (!expiresAt) return "";
  const remDays = (Number(expiresAt) - Date.now()) / 86400000;
  if (remDays <= 0) return "已到期";
  if (remDays < 1) return "24h 内到期";
  return `剩 ${Math.ceil(remDays)} 天`;
}

const MA_VISIBLE_EVIDENCE_CAP = 3;

function _maReadableTitle(rawTitle, body) {
  const s = String(rawTitle || "").trim();
  if (typeof formatReadableTitle === "function") {
    return formatReadableTitle(s, body);
  }
  return s;
}

function _maCleanMarkdownPlain(text) {
  return String(text || "")
    .replace(/\r\n?/g, "\n")
    .replace(/^#{1,6}\s+/gm, "")
    .replace(/\s+(?:-{3,}|\*{3,})\s+(?:#{1,6}\s+)?/g, " · ")
    .replace(/(?:^|\s)#{1,6}\s+/g, " ")
    .replace(/^\s*(?:-{3,}|\*{3,}|_{3,})\s*$/gm, "")
    .replace(/^\s*>\s?/gm, "")
    .replace(/\*\*(.+?)\*\*/g, "$1")
    .replace(/__(.+?)__/g, "$1")
    .replace(/`([^`]+)`/g, "$1")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
}

function _maCleanMarkdownHtml(text) {
  const escaped = esc(String(text || "").replace(/\r\n?/g, "\n"));
  return escaped
    .replace(/^#{1,6}\s+/gm, "")
    .replace(/\s+(?:-{3,}|\*{3,})\s+(?:#{1,6}\s+)?/g, " · ")
    .replace(/(?:^|\s)#{1,6}\s+/g, " ")
    .replace(/^\s*(?:-{3,}|\*{3,}|_{3,})\s*$/gm, "")
    .replace(/^\s*&gt;\s?/gm, "")
    .replace(/\*\*([^*\n]+?)\*\*/g, "<strong>$1</strong>")
    .replace(/__([^_\n]+?)__/g, "<strong>$1</strong>")
    .replace(/`([^`\n]+?)`/g, "<code>$1</code>")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
}

function _maIsDuplicateTitleBody(title, body) {
  const norm = (s) => _maCleanMarkdownPlain(String(s || "").replace(/^\[[^\]]{1,24}\]\s*/, ""))
    .replace(/\s+/g, " ")
    .trim()
    .toLowerCase();
  const nt = norm(title);
  const nb = norm(body);
  if (!nt) return true;
  if (!nb) return false;
  if (nb === nt || nb.startsWith(nt)) return true;
  if (nt.length >= 8 && nb.slice(0, nt.length + 24).includes(nt)) return true;
  const prefix = nt.slice(0, 24);
  return prefix.length >= 12 && nb.startsWith(prefix);
}

function _maNormalizeArtifact(raw, artifactType) {
  const isDec = artifactType === "decision" || raw.artifact_type === "decision" || raw.target_kind === "decision";
  const type = isDec ? "decision" : "memory";
  const kind = isDec ? "decision" : String(raw.kind || raw.memory_kind || "fact");
  const project = String(raw.project || (raw.effective_scope && raw.effective_scope.project) || "").trim();
  const cleanProj = project && project !== "unassigned" ? project : "";
  const scopeRaw = String(raw.scope || (raw.effective_scope && raw.effective_scope.scope_type) || "").trim().toLowerCase();
  const expiresAt = raw.expires_at ?? (raw.effective_scope && raw.effective_scope.expires_at) ?? null;
  let scopeType = scopeRaw;
  if (!scopeType) {
    if (expiresAt) scopeType = "ephemeral";
    else scopeType = cleanProj ? "project" : "global";
  }
  const privacyTier = String(raw.privacy_tier || (raw.effective_scope && raw.effective_scope.privacy_tier) || "shareable");
  const status = String(
    raw.status || (raw.effective_scope && raw.effective_scope.status) || (raw.deleted ? "deleted" : "active"),
  );
  const isExpired = Boolean(raw.expired || (expiresAt && Number(expiresAt) <= Date.now()));
  const isInactive = Boolean(
    raw.active === false
    || raw.deleted
    || raw.dismissed
    || raw.decayed
    || isExpired
    || status === "superseded"
    || status === "retracted"
    || status === "deleted",
  );
  const sourcesRaw = Array.isArray(raw.evidence_sources)
    ? raw.evidence_sources
    : (Array.isArray(raw.sources) ? raw.sources : []);
  const evidenceSources = sourcesRaw
    .map((s) => (typeof s === "string" ? s : String((s && s.source) || "")))
    .filter(Boolean);
  const uniqSources = Array.from(new Set(evidenceSources));
  const tags = Array.isArray(raw.tags) ? raw.tags.map((t) => String(t).trim()).filter(Boolean) : [];
  const episodeIds = Array.isArray(raw.episode_ids) ? raw.episode_ids.map(String) : [];
  const rawTitle = String(isDec ? (raw.topic || raw.title || "决策记录") : (raw.title || "记忆条目"));
  const bodyStr = String(isDec ? (raw.statement || raw.body || "") : (raw.body || ""));

  return {
    key: `${type}:${raw.id}`,
    id: String(raw.id || ""),
    artifact_type: type,
    kind,
    kind_label: String((ATLAS_KIND_MAP[kind] && ATLAS_KIND_MAP[kind].label) || raw.kind_label || kind),
    raw_title: rawTitle,
    title: _maReadableTitle(rawTitle, bodyStr),
    body: bodyStr,
    project: cleanProj,
    scope: scopeType,
    privacy_tier: privacyTier,
    trust_level: String(raw.trust_level || (raw.effective_scope && raw.effective_scope.trust_level) || ""),
    status,
    status_label: String(raw.status_label || ""),
    authority: String(raw.authority || ""),
    confidence: raw.confidence != null ? Number(raw.confidence) : null,
    superseded_by: raw.superseded_by || null,
    valid_at: raw.valid_at || null,
    invalid_at: raw.invalid_at || null,
    expires_at: expiresAt,
    is_expired: isExpired,
    usage_count: Number(raw.usage_count || 0),
    last_used_at: raw.last_used_at || null,
    decayed: Boolean(raw.decayed),
    decay_reason: String(raw.decay_reason || ""),
    procedural: Boolean(raw.procedural || kind === "procedure"),
    needs_review: Boolean(raw.needs_review),
    manual_edited: Boolean(raw.manual_edited),
    deleted: Boolean(raw.deleted),
    inactive: isInactive,
    redacted: Boolean(raw.redacted),
    tags,
    evidence_count: Number(raw.evidence_count || 0),
    evidence_sources: uniqSources,
    shared_evidence_count: Number(raw.shared_evidence_count || 0),
    shared_artifact_count: Number(raw.shared_artifact_count || 0),
    episode_ids: episodeIds,
    created_at: raw.created_at || raw.valid_at || raw.t_ms || 0,
    updated_at: raw.updated_at || raw.created_at || raw.valid_at || raw.t_ms || 0,
    feedback: raw.feedback || null,
    dismiss_reason: String(raw.dismiss_reason || ""),
  };
}

function _maNormalizeProjectProfiles(rawProfiles) {
  const out = {};
  if (!rawProfiles) return out;
  if (Array.isArray(rawProfiles)) {
    rawProfiles.forEach((p) => {
      if (p && p.project) out[String(p.project)] = p;
    });
    return out;
  }
  if (typeof rawProfiles === "object") {
    Object.entries(rawProfiles).forEach(([slug, val]) => {
      if (val && typeof val === "object") out[String(val.project || slug)] = val;
    });
  }
  return out;
}

function _maAllItemsFromAtlas(atlas) {
  if (!atlas || typeof atlas !== "object") return [];
  const mems = Array.isArray(atlas.memories) ? atlas.memories.map((m) => _maNormalizeArtifact(m, "memory")) : [];
  const decs = Array.isArray(atlas.decisions) ? atlas.decisions.map((d) => _maNormalizeArtifact(d, "decision")) : [];
  // Fallback compatibility if a test payload still passes combined `items`
  if (!mems.length && !decs.length && Array.isArray(atlas.items)) {
    return atlas.items
      .filter((x) => x && (x.artifact_type === "memory" || x.artifact_type === "decision"))
      .map((x) => _maNormalizeArtifact(x, x.artifact_type));
  }
  return [...decs, ...mems].sort((a, b) => Number(b.updated_at || 0) - Number(a.updated_at || 0));
}

function _maScopeLabel(item) {
  if (item.scope === "ephemeral" || item.expires_at) {
    const exp = _maExpiryLabel(item.expires_at);
    const base = item.project ? `短期 · ${item.project}` : "短期生效";
    return exp ? `${base}（${exp}）` : base;
  }
  if (item.scope === "global" || !item.project) {
    return item.project ? `全局（${item.project}）` : "全局生效";
  }
  return `项目 · ${item.project}`;
}

function _maPrivacyMeta(tier) {
  if (tier === "local_only") return { label: "仅本机", dotCls: "amber", chipCls: "amber" };
  if (tier === "redacted") return { label: "脱敏指针", dotCls: "accent", chipCls: "accent" };
  return { label: "Agent 可用", dotCls: "ok", chipCls: "ok" };
}

function _maProvCacheKey(targetKind, targetId) {
  return `${targetKind}:${targetId}:${STATE.maPrivacy || "all"}:${STATE.maRedactPreview ? "1" : "0"}`;
}

let _maSearchTimer = null;
let _maAtlasReqSeq = 0;
let _maProvReqSeq = 0;
let _maGraphReqSeq = 0;
let _maGraphController = null;
let _maGraphMountKey = "";
let _maGraphSavedTransform = null;
let _maPendingFocusHashId = null;
let _maInitialFocusConsumed = false;
let _maSkipNextLibraryFocusRefresh = null;

function _maInferKindFromId(id) {
  const s = String(id || "");
  if (s.startsWith("dec_")) return "decision";
  if (s.startsWith("ev_")) return "raw";
  if (s.startsWith("ep_")) return "episode";
  if (s.startsWith("src:") || s.startsWith("src_")) return "source";
  return "memory";
}

function _maParseFocusHash(rawHash) {
  try {
    const cleaned = String(rawHash || "").replace(/^#\/?/, "").trim();
    const pathPart = cleaned.split("?")[0];
    const parts = pathPart.split("/");
    if (decodeURIComponent(parts[0] || "") !== "memory") return null;
    if (decodeURIComponent(parts[1] || "") !== "focus") return null;
    const focusId = decodeURIComponent(parts.slice(2).join("/") || "").trim();
    return focusId || null;
  } catch (_) {
    return null;
  }
}

function _maSyncFocusHash() {
  try {
    if (STATE.tab !== "memory") return;
    if (STATE.maViewMode === "graph" && STATE.maGraphMode === "ego" && STATE.maGraphFocusId) {
      const targetHash = `#memory/focus/${encodeURIComponent(STATE.maGraphFocusId)}`;
      if (location.hash !== targetHash) history.replaceState(null, "", targetHash);
    } else if (location.hash && location.hash.startsWith("#memory/focus/")) {
      history.replaceState(null, "", "#memory");
    }
  } catch (_) {}
}

function _maResolveActiveFocusTarget() {
  if (STATE.maReverseRawId) {
    const rid = String(STATE.maReverseRawId);
    const cached = STATE.maProvenanceCache[_maProvCacheKey("raw", rid)];
    const title = (cached && cached.target && cached.target.title) || rid;
    return { id: rid, kind: "raw", label: String(title) };
  }
  if (STATE.maSelectedEpisodeNode && STATE.maSelectedEpisodeNode.id) {
    const ep = STATE.maSelectedEpisodeNode;
    const isSynthetic = ep.node_kind === "source" || Boolean(ep.meta && ep.meta.synthetic);
    if (!isSynthetic) {
      return { id: String(ep.id), kind: String(ep.node_kind || "episode"), label: String(ep.label || ep.id) };
    }
  }
  const allItems = _maAllItemsFromAtlas(STATE.memAtlas);
  const visible = _maFilterItems(allItems);
  const selected = _maResolveSelectedItem(allItems, visible);
  if (selected && selected.id) {
    return { id: String(selected.id), kind: String(selected.artifact_type || "memory"), label: String(selected.title || selected.id) };
  }
  if (STATE.memSelectedId) {
    const sid = String(STATE.memSelectedId);
    const hit = allItems.find((x) => x.id === sid);
    if (hit) {
      return { id: hit.id, kind: String(hit.artifact_type || "memory"), label: String(hit.title || hit.id) };
    }
    return { id: sid, kind: _maInferKindFromId(sid), label: sid };
  }
  const first = visible[0] || allItems[0] || null;
  if (first && first.id) {
    return { id: String(first.id), kind: String(first.artifact_type || "memory"), label: String(first.title || first.id) };
  }
  return null;
}

function _maApplyPreferredGraphFocus(opts) {
  _maStateInit();
  if (STATE.maGraphPinnedGlobal === true) {
    STATE.maGraphMode = "flow";
    STATE.maGraphFocusId = null;
    return false;
  }
  const target = _maResolveActiveFocusTarget();
  if (!target || !target.id) {
    STATE.maGraphMode = "flow";
    STATE.maGraphFocusId = null;
    STATE.maGraphBreadcrumbs = [];
    return false;
  }
  const changed = STATE.maGraphMode !== "ego" || String(STATE.maGraphFocusId || "") !== String(target.id);
  STATE.maGraphMode = "ego";
  STATE.maGraphFocusId = String(target.id);
  const preserveCrumbs = Boolean(opts && opts.preserveBreadcrumbs);
  if (!preserveCrumbs || !STATE.maGraphBreadcrumbs.length || STATE.maGraphBreadcrumbs[STATE.maGraphBreadcrumbs.length - 1].id !== target.id) {
    STATE.maGraphBreadcrumbs = [target];
  }
  if (changed) {
    _maGraphSavedTransform = null;
    _maGraphMountKey = "";
  }
  return true;
}

function _maRenderCenterActionBtn(kind, id, label) {
  const isAlreadyCenter = Boolean(
    STATE.maViewMode === "graph"
    && STATE.maGraphMode === "ego"
    && STATE.maGraphFocusId
    && String(STATE.maGraphFocusId) === String(id),
  );
  if (isAlreadyCenter) {
    return `<span class="ma-center-tag" aria-current="true">当前中心</span>`;
  }
  return `<button type="button" class="md-btn md-btn--tonal md-btn--compact" data-ma-action="open-graph-ego" data-kind="${esc(kind)}" data-id="${esc(id)}" data-label="${esc(label)}">${STATE.maViewMode === "graph" ? "设为中心" : "关系图"}</button>`;
}

function _maOpenGraphEgo(focusId, nodeKind, label, opts) {
  _maStateInit();
  if (!focusId) return;
  const kind = nodeKind || _maInferKindFromId(focusId);
  const keepCrumbs = Boolean(opts && opts.fromBreadcrumb);
  STATE.maViewMode = "graph";
  STATE.maGraphPinnedGlobal = false;
  STATE.maGraphMode = "ego";
  STATE.maGraphFocusId = String(focusId);
  STATE.maGraphEdgePopOpen = false;
  STATE.maShowCompose = false;
  STATE.maEditingId = null;

  if (!keepCrumbs) {
    const entry = { id: String(focusId), kind, label: String(label || focusId) };
    const existingIdx = STATE.maGraphBreadcrumbs.findIndex((b) => b.id === entry.id);
    if (existingIdx >= 0) {
      STATE.maGraphBreadcrumbs = STATE.maGraphBreadcrumbs.slice(0, existingIdx + 1);
      if (label) STATE.maGraphBreadcrumbs[existingIdx].label = String(label);
    } else {
      STATE.maGraphBreadcrumbs = [...STATE.maGraphBreadcrumbs, entry].slice(-8);
    }
  }

  _maSyncSelectionForGraphNode({ id: String(focusId), node_kind: kind, label: String(label || focusId) }, { silentRender: true });
  _maSyncFocusHash();
  _maGraphSavedTransform = null;
  _maGraphMountKey = "";
  renderMemory();
  loadMemoryGraph();
}

function _maSyncSelectionForGraphNode(node, opts) {
  if (!node || !node.id) return;
  const nid = String(node.id);
  const nk = String(node.node_kind || _maInferKindFromId(nid));
  const silent = Boolean(opts && opts.silentRender);
  STATE.maShowCompose = false;
  STATE.maEditingId = null;
  if (nk === "raw") {
    STATE.maSelectedEpisodeNode = null;
    STATE.maReverseRawId = nid;
    if (!silent) renderMemory();
    loadMemoryProvenance("raw", nid);
  } else if (nk === "episode" || nk === "source") {
    STATE.maReverseRawId = null;
    STATE.maSelectedEpisodeNode = node;
    if (!silent) renderMemory();
  } else {
    const artKind = nk === "decision" ? "decision" : "memory";
    STATE.maSelectedEpisodeNode = null;
    STATE.maReverseRawId = null;
    STATE.maSelectedKey = `${artKind}:${nid}`;
    STATE.memSelectedId = nid;
    STATE.maExplicitSelection = true;
    const ck = _maProvCacheKey(artKind, nid);
    if (!STATE.maProvenanceCache[ck]) STATE.maProvenanceLoading = true;
    if (!silent) renderMemory();
    loadMemoryProvenance(artKind, nid);
  }
}

async function loadMemoryGraph(opts) {
  _maStateInit();
  const seq = ++_maGraphReqSeq;
  const silent = Boolean(opts && opts.silent);
  if (!silent) STATE.maGraphLoading = true;
  STATE.maGraphError = "";
  if (STATE.tab === "memory" && STATE.maViewMode === "graph") renderMemory();
  try {
    const mode = STATE.maGraphMode === "ego" && STATE.maGraphFocusId ? "ego" : "flow";
    const params = new URLSearchParams({
      mode,
      privacy: STATE.maPrivacy || "all",
      include_superseded: "true",
      include_dismissed: STATE.maIncludeInactive ? "true" : "false",
      include_entities: STATE.maGraphEntities ? "true" : "false",
      include_l1_links: STATE.maGraphL1Links ? "true" : "false",
      max_nodes: "80",
    });
    if (mode === "ego" && STATE.maGraphFocusId) {
      params.set("focus_id", STATE.maGraphFocusId);
    }
    if (STATE.project) params.set("project", STATE.project);
    if (STATE.maKind && STATE.maKind !== "all") params.set("kind", STATE.maKind);
    if (STATE.maRedactPreview) params.set("redact_preview", "true");
    if (STATE.maQuery && STATE.maQuery.trim()) params.set("q", STATE.maQuery.trim());

    const res = await fetch("/api/memory/graph?" + params.toString());
    if (!res.ok) {
      if (res.status === 404 && mode === "ego") {
        throw new Error("当前隐私或筛选条件下该聚焦节点不可见，可切换为全局流查看");
      }
      throw new Error(`HTTP ${res.status}`);
    }
    const data = await res.json();
    if (seq !== _maGraphReqSeq) return;
    if (data && Array.isArray(data.nodes)) {
      const atlasById = new Map(_maAllItemsFromAtlas(STATE.memAtlas).map((x) => [x.id, x]));
      data.nodes.forEach((n) => {
        if (!n || !n.id) return;
        const art = atlasById.get(String(n.id));
        if (art && art.title) {
          n.label = art.title;
        } else if (n.label) {
          n.label = _maReadableTitle(n.label, n.sublabel || (n.meta && n.meta.summary) || "");
        }
      });
    }
    STATE.maGraphData = data;
    STATE.maGraphLoading = false;
    STATE.maGraphError = "";
    _maGraphSavedTransform = null;
    _maGraphMountKey = "";

    // Update breadcrumb label from resolved focus node if available
    if (data && data.focus_id && Array.isArray(data.nodes)) {
      const fNode = data.nodes.find((n) => String(n.id) === String(data.focus_id));
      if (fNode) {
        const idx = STATE.maGraphBreadcrumbs.findIndex((b) => b.id === String(data.focus_id));
        if (idx >= 0) {
          STATE.maGraphBreadcrumbs[idx].label = String(fNode.label || fNode.id);
          STATE.maGraphBreadcrumbs[idx].kind = String(fNode.node_kind || STATE.maGraphBreadcrumbs[idx].kind);
        }
        if ((fNode.node_kind === "episode" || fNode.node_kind === "source") && STATE.maSelectedEpisodeNode && STATE.maSelectedEpisodeNode.id === fNode.id) {
          STATE.maSelectedEpisodeNode = fNode;
        }
      }
    }
    if (STATE.tab === "memory" && STATE.maViewMode === "graph") {
      renderMemory();
    }
  } catch (err) {
    if (seq !== _maGraphReqSeq) return;
    STATE.maGraphLoading = false;
    STATE.maGraphData = null;
    _maGraphSavedTransform = null;
    _maGraphMountKey = "";
    STATE.maGraphError = String((err && err.message) || err || "加载溯源图失败");
    if (STATE.tab === "memory" && STATE.maViewMode === "graph") renderMemory();
  }
}

function _maMountGraphCanvas() {
  if (STATE.maViewMode !== "graph") {
    if (_maGraphController) {
      _maGraphController.destroy();
      _maGraphController = null;
    }
    return;
  }
  const host = document.getElementById("maGraphCanvas");
  const gData = STATE.maGraphData;
  if (!host || !gData || !Array.isArray(gData.nodes) || !gData.nodes.length) {
    if (_maGraphController) {
      _maGraphController.destroy();
      _maGraphController = null;
    }
    return;
  }
  if (typeof window === "undefined" || !window.RawMemoryGraph) return;

  const newKey = JSON.stringify([
    gData.mode,
    gData.focus_id,
    gData.nodes.length,
    (gData.edges || []).length,
    gData.nodes.map((n) => n.id).join(","),
  ]);
  const reuseTf = newKey === _maGraphMountKey ? _maGraphSavedTransform : null;

  if (_maGraphController) {
    _maGraphController.destroy();
    _maGraphController = null;
  }

  const currentSelId = STATE.maReverseRawId
    || (STATE.maSelectedEpisodeNode && STATE.maSelectedEpisodeNode.id)
    || (STATE.maSelectedKey ? STATE.maSelectedKey.slice(STATE.maSelectedKey.indexOf(":") + 1) : "")
    || gData.focus_id
    || "";

  _maGraphController = window.RawMemoryGraph.mount(host, gData, {
    selectedId: currentSelId,
    initialTransform: reuseTf,
    onZoomChange(pct) {
      STATE.maGraphZoomPct = pct;
      if (_maGraphController && typeof _maGraphController.getTransform === "function") {
        _maGraphSavedTransform = _maGraphController.getTransform();
      }
      const badge = document.getElementById("maGraphZoomReadout");
      if (badge) badge.textContent = `${pct}%`;
    },
    onSelectNode(node) {
      if (_maGraphController && typeof _maGraphController.getTransform === "function") {
        _maGraphSavedTransform = _maGraphController.getTransform();
      }
      _maSyncSelectionForGraphNode(node);
    },
    onFocusNode(node) {
      if (node.node_kind === "source" || (node.meta && node.meta.synthetic)) {
        _maSyncSelectionForGraphNode(node);
        return;
      }
      _maOpenGraphEgo(node.id, node.node_kind, node.label);
    },
  });
  _maGraphMountKey = newKey;
  if (_maGraphController && typeof _maGraphController.getTransform === "function") {
    _maGraphSavedTransform = _maGraphController.getTransform();
  }
}

function navigateToMemoryFocus(focusId, nodeKind, label) {
  _maStateInit();
  const fid = String(focusId || "").trim();
  if (!fid) return;
  const kind = String(nodeKind || _maInferKindFromId(fid));
  const title = String(label || fid);

  _maPendingFocusHashId = null;
  STATE.maViewMode = "graph";
  STATE.maGraphPinnedGlobal = false;
  STATE.maGraphMode = "ego";
  STATE.maGraphFocusId = fid;
  STATE.maGraphEdgePopOpen = false;
  STATE.maShowCompose = false;
  STATE.maEditingId = null;
  STATE.maGraphData = null;
  STATE.maGraphError = "";
  _maGraphSavedTransform = null;
  _maGraphMountKey = "";

  const entry = { id: fid, kind, label: title };
  const existingIdx = STATE.maGraphBreadcrumbs.findIndex((b) => b.id === entry.id);
  if (existingIdx >= 0) {
    STATE.maGraphBreadcrumbs = STATE.maGraphBreadcrumbs.slice(0, existingIdx + 1);
    if (label) STATE.maGraphBreadcrumbs[existingIdx].label = title;
  } else {
    STATE.maGraphBreadcrumbs = [...STATE.maGraphBreadcrumbs, entry].slice(-8);
  }

  _maSyncSelectionForGraphNode({ id: fid, node_kind: kind, label: title }, { silentRender: true });

  if (STATE.tab !== "memory" && typeof switchTab === "function") {
    _maSkipNextLibraryFocusRefresh = fid;
    switchTab("memory");
  } else if (!STATE.memAtlas && !STATE.maLoading) {
    _maSkipNextLibraryFocusRefresh = fid;
    loadMemoryLibrary();
  }

  _maSyncFocusHash();
  renderMemory();
  loadMemoryGraph();
}

if (typeof window !== "undefined") {
  window.navigateToMemoryFocus = navigateToMemoryFocus;
}

if (typeof window !== "undefined" && !window.__rmAtlasFocusHashBound) {
  window.__rmAtlasFocusHashBound = true;
  window.addEventListener("hashchange", (ev) => {
    const rawNew = (ev && ev.newURL && ev.newURL.includes("#"))
      ? ev.newURL.slice(ev.newURL.indexOf("#"))
      : (typeof location !== "undefined" ? location.hash : "");
    const fid = _maParseFocusHash(rawNew);
    if (!fid) return;
    _maPendingFocusHashId = fid;
    if (STATE.tab === "memory") {
      _maPendingFocusHashId = null;
      _maOpenGraphEgo(fid, _maInferKindFromId(fid), fid);
    }
  }, true);
}

function _maBuildAtlasQueryParams(opts) {
  const params = new URLSearchParams({
    privacy: STATE.maPrivacy || "all",
    limit: String((opts && opts.limit) || 500),
  });
  if (opts && opts.offset != null && Number(opts.offset) > 0) {
    params.set("offset", String(Number(opts.offset)));
  }
  if (STATE.maRedactPreview) params.set("redact_preview", "true");
  if (STATE.maIncludeInactive) params.set("include_inactive", "true");
  if (STATE.project) params.set("project", STATE.project);
  if (STATE.maQuery && STATE.maQuery.trim()) params.set("q", STATE.maQuery.trim());
  return params;
}

function _maMergeAtlasPage(prevAtlas, nextPage) {
  if (!prevAtlas || typeof prevAtlas !== "object") return nextPage;
  const dedupeById = (baseList, addList) => {
    const seen = new Set();
    const out = [];
    (baseList || []).forEach((x) => {
      if (x && x.id && !seen.has(String(x.id))) {
        seen.add(String(x.id));
        out.push(x);
      }
    });
    (addList || []).forEach((x) => {
      if (x && x.id && !seen.has(String(x.id))) {
        seen.add(String(x.id));
        out.push(x);
      }
    });
    return out;
  };
  const mergedMems = dedupeById(prevAtlas.memories, nextPage.memories);
  const mergedDecs = dedupeById(prevAtlas.decisions, nextPage.decisions);
  const mergedProj = (!Array.isArray(prevAtlas.project_profiles) && !Array.isArray(nextPage.project_profiles))
    ? { ...(prevAtlas.project_profiles || {}), ...(nextPage.project_profiles || {}) }
    : (nextPage.project_profiles || prevAtlas.project_profiles);
  return {
    ...prevAtlas,
    ...nextPage,
    user_profile: nextPage.user_profile || prevAtlas.user_profile,
    project_profiles: mergedProj,
    source_labels: { ...(prevAtlas.source_labels || {}), ...(nextPage.source_labels || {}) },
    evidence_index: (prevAtlas.evidence_index || nextPage.evidence_index)
      ? { ...(prevAtlas.evidence_index || {}), ...(nextPage.evidence_index || {}) }
      : undefined,
    episodes_index: (prevAtlas.episodes_index || nextPage.episodes_index)
      ? { ...(prevAtlas.episodes_index || {}), ...(nextPage.episodes_index || {}) }
      : undefined,
    memories: mergedMems,
    decisions: mergedDecs,
    summary: {
      ...(prevAtlas.summary || {}),
      ...(nextPage.summary || {}),
      total_memories: mergedMems.length,
      total_decisions: mergedDecs.length,
      total_artifacts: mergedMems.length + mergedDecs.length,
    },
    pagination: nextPage.pagination || prevAtlas.pagination || null,
  };
}

async function loadMoreMemoryAtlas() {
  _maStateInit();
  const atlas = STATE.memAtlas;
  if (!atlas || STATE.maLoadingMore || STATE.maLoading) return;
  const pag = atlas.pagination || null;
  if (!pag || !pag.has_more) return;

  const seq = _maAtlasReqSeq;
  const loadedCount = (Array.isArray(atlas.memories) ? atlas.memories.length : 0)
    + (Array.isArray(atlas.decisions) ? atlas.decisions.length : 0);
  const pageLimit = Math.max(1, Number(pag.limit || 100));
  const nextOffset = (pag.offset != null && pag.limit != null)
    ? (Number(pag.offset) + Number(pag.limit))
    : loadedCount;

  STATE.maLoadingMore = true;
  renderMemory();
  try {
    const params = _maBuildAtlasQueryParams({ limit: pageLimit, offset: nextOffset });
    const res = await fetch("/api/memory/atlas?" + params.toString());
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const pageData = await res.json();
    if (seq !== _maAtlasReqSeq) return;
    STATE.memAtlas = _maMergeAtlasPage(STATE.memAtlas, pageData);
    STATE.memLibrary = STATE.memAtlas;
  } catch (err) {
    console.error("loadMoreMemoryAtlas failed:", err);
    if (typeof showToast === "function") showToast("加载更多记忆失败");
  } finally {
    if (seq === _maAtlasReqSeq) {
      STATE.maLoadingMore = false;
      if (STATE.tab === "memory") renderMemory();
    }
  }
}

async function loadMemoryLibrary(opts) {
  _maStateInit();
  if (!_maInitialFocusConsumed && typeof location !== "undefined") {
    const initFid = _maParseFocusHash(location.hash);
    if (initFid) {
      _maPendingFocusHashId = initFid;
    }
    _maInitialFocusConsumed = true;
  }
  const seq = ++_maAtlasReqSeq;
  const silent = Boolean(opts && opts.silent);
  STATE.maLoadingMore = false;
  STATE.maGroupVisibleLimits = {};
  if (!silent) STATE.maLoading = true;
  if (STATE.tab === "memory" && !STATE.memAtlas) renderMemory();
  try {
    const params = _maBuildAtlasQueryParams({ limit: 500 });
    const res = await fetch("/api/memory/atlas?" + params.toString());
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    if (seq !== _maAtlasReqSeq) return;
    STATE.memAtlas = data;
    STATE.memLibrary = data;
    STATE.maLoading = false;

    const skipFocusId = _maSkipNextLibraryFocusRefresh;
    _maSkipNextLibraryFocusRefresh = null;

    if (STATE.tab === "memory" && _maPendingFocusHashId) {
      const fid = _maPendingFocusHashId;
      _maPendingFocusHashId = null;
      const allItemsForHash = _maAllItemsFromAtlas(data);
      const foundArt = allItemsForHash.find((x) => x.id === fid);
      _maOpenGraphEgo(
        fid,
        foundArt ? foundArt.artifact_type : _maInferKindFromId(fid),
        foundArt ? foundArt.title : fid,
      );
      if (typeof scheduleSidebarRender === "function") scheduleSidebarRender();
      else if (typeof renderSidebar === "function") renderSidebar();
      return;
    }

    const allItems = _maAllItemsFromAtlas(data);
    const visible = _maFilterItems(allItems);
    const keepExplicit = Boolean(
      STATE.maExplicitSelection
      && STATE.maSelectedKey
      && !STATE.maRedactPreview
      && STATE.maPrivacy === "all",
    );
    if (!STATE.maReverseRawId && !STATE.maSelectedEpisodeNode && !keepExplicit && (!STATE.maSelectedKey || !visible.some((x) => x.key === STATE.maSelectedKey))) {
      const first = visible[0] || null;
      STATE.maSelectedKey = first ? first.key : null;
      STATE.memSelectedId = first ? first.id : null;
      STATE.maExplicitSelection = false;
    }

    if (STATE.tab === "memory") {
      const skipDupFocus = Boolean(skipFocusId && STATE.maGraphFocusId === skipFocusId);
      if (STATE.maViewMode === "graph" && !skipDupFocus && !STATE.maGraphPinnedGlobal) {
        const focusStillVisible = STATE.maGraphFocusId && (
          STATE.maReverseRawId === STATE.maGraphFocusId
          || (STATE.maSelectedEpisodeNode && STATE.maSelectedEpisodeNode.id === STATE.maGraphFocusId)
          || visible.some((x) => x.id === STATE.maGraphFocusId)
        );
        if (!focusStillVisible) {
          _maApplyPreferredGraphFocus();
          _maSyncFocusHash();
        }
      }
      renderMemory();
      if (STATE.maViewMode === "graph" && !skipDupFocus) {
        loadMemoryGraph({ silent: Boolean(STATE.maGraphData) });
      }
      if (!skipDupFocus) {
        if (STATE.maReverseRawId) {
          loadMemoryProvenance("raw", STATE.maReverseRawId);
        } else if (!STATE.maSelectedEpisodeNode && STATE.maSelectedKey && !STATE.maShowCompose) {
          const [selKind, selId] = STATE.maSelectedKey.split(":");
          if (selKind && selId) loadMemoryProvenance(selKind, selId);
        }
      }
    }
    if (typeof scheduleSidebarRender === "function") scheduleSidebarRender();
    else if (typeof renderSidebar === "function") renderSidebar();
  } catch (err) {
    if (seq !== _maAtlasReqSeq) return;
    STATE.maLoading = false;
    console.error("loadMemoryLibrary failed:", err);
    if (STATE.tab === "memory") renderMemory();
  }
}

async function loadMemoryProvenance(targetKind, targetId, opts) {
  _maStateInit();
  if (!targetId) return;
  const force = Boolean(opts && opts.force);
  const cacheKey = _maProvCacheKey(targetKind, targetId);
  if (!force && STATE.maProvenanceCache[cacheKey]) {
    STATE.maProvenanceLoading = false;
    STATE.maProvenanceError = "";
    renderMemory();
    return;
  }
  const seq = ++_maProvReqSeq;
  STATE.maProvenanceLoading = true;
  STATE.maProvenanceError = "";
  renderMemory();
  try {
    const params = new URLSearchParams({
      target_kind: targetKind,
      privacy: STATE.maPrivacy || "all",
      context_window: "1",
      evidence_limit: "20",
    });
    if (STATE.maRedactPreview) params.set("redact_preview", "true");
    const res = await fetch(`/api/memory/provenance/${encodeURIComponent(targetId)}?${params.toString()}`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    if (seq !== _maProvReqSeq) return;
    STATE.maProvenanceCache[cacheKey] = data;
    STATE.maProvenanceLoading = false;
    STATE.maProvenanceError = "";
    renderMemory();
  } catch (err) {
    if (seq !== _maProvReqSeq) return;
    STATE.maProvenanceLoading = false;
    STATE.maProvenanceError = String((err && err.message) || err || "加载溯源失败");
    if (STATE.maExplicitSelection && !STATE.maReverseRawId) {
      STATE.maExplicitSelection = false;
    }
    renderMemory();
  }
}

function _maFilterItems(allItems) {
  const q = (STATE.maQuery || "").trim().toLowerCase();
  const agentOnly = STATE.maPrivacy === "agent" || Boolean(STATE.maRedactPreview);
  return allItems.filter((it) => {
    if (!STATE.maIncludeInactive && it.inactive) return false;
    if (STATE.maKind && STATE.maKind !== "all" && it.kind !== STATE.maKind) return false;
    if (agentOnly && (it.privacy_tier === "local_only" || it.needs_review)) return false;
    if (!agentOnly && STATE.maPrivacy === "local_only" && it.privacy_tier !== "local_only") return false;
    if (q) {
      const hay = `${it.title} ${it.body} ${it.project} ${it.tags.join(" ")} ${it.evidence_sources.join(" ")}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}

function _maBuildTreeGroups(items, projectProfiles) {
  const mode = STATE.maGroupBy || "project";
  const groups = [];

  if (mode === "kind") {
    const byKind = new Map();
    items.forEach((it) => {
      if (!byKind.has(it.kind)) byKind.set(it.kind, []);
      byKind.get(it.kind).push(it);
    });
    const orderedKeys = [
      ...ATLAS_KIND_CATALOG.map((k) => k.key).filter((k) => byKind.has(k)),
      ...Array.from(byKind.keys()).filter((k) => !ATLAS_KIND_MAP[k]),
    ];
    orderedKeys.forEach((k) => {
      const meta = ATLAS_KIND_MAP[k] || { label: k, desc: "" };
      groups.push({
        id: `kind:${k}`,
        title: meta.label,
        subtitle: meta.desc,
        iconHtml: _maKindIconSvg(k),
        items: byKind.get(k) || [],
        subgroups: null,
        profile: null,
      });
    });
    return groups;
  }

  if (mode === "source") {
    const bySrc = new Map();
    items.forEach((it) => {
      const srcs = it.evidence_sources.length ? it.evidence_sources : ["manual"];
      srcs.forEach((src) => {
        if (!bySrc.has(src)) bySrc.set(src, []);
        bySrc.get(src).push(it);
      });
    });
    Array.from(bySrc.entries())
      .sort((a, b) => {
        if (a[0] === "manual") return 1;
        if (b[0] === "manual") return -1;
        return b[1].length - a[1].length || a[0].localeCompare(b[0]);
      })
      .forEach(([src, list]) => {
        groups.push({
          id: `source:${src}`,
          title: _maSourceLabel(src),
          subtitle: src === "manual" ? "未绑定底层原文" : src,
          iconHtml: typeof channelIconSvg === "function" ? channelIconSvg(src) : _maKindIconSvg("fact"),
          items: list,
          subgroups: null,
          profile: null,
        });
      });
    return groups;
  }

  // Default: group by Scope & Project (embedding project_profiles inline on Project root nodes!)
  const globalItems = [];
  const byProj = new Map();
  items.forEach((it) => {
    if (!it.project || (it.scope === "global" && !it.project)) {
      globalItems.push(it);
    } else {
      if (!byProj.has(it.project)) byProj.set(it.project, []);
      byProj.get(it.project).push(it);
    }
  });

  const _maybeSubgroups = (parentId, list) => {
    const distinctKinds = new Set(list.map((x) => x.kind));
    if (list.length <= 6 || distinctKinds.size <= 1) return null;
    const byK = new Map();
    list.forEach((it) => {
      if (!byK.has(it.kind)) byK.set(it.kind, []);
      byK.get(it.kind).push(it);
    });
    return ATLAS_KIND_CATALOG.filter((k) => byK.has(k.key)).map((k) => ({
      id: `${parentId}::kind:${k.key}`,
      title: k.label,
      iconHtml: _maKindIconSvg(k.key),
      items: byK.get(k.key) || [],
    }));
  };

  if (globalItems.length) {
    groups.push({
      id: "project:__global__",
      title: "全局记忆与偏好",
      slug: "global",
      subtitle: "",
      iconHtml: `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><line x1="3" y1="12" x2="21" y2="12"/><path d="M12 3a14 14 0 0 1 3.5 9A14 14 0 0 1 12 21a14 14 0 0 1-3.5-9A14 14 0 0 1 12 3z"/></svg>`,
      items: globalItems,
      subgroups: _maybeSubgroups("project:__global__", globalItems),
      profile: null,
    });
  }

  Array.from(byProj.entries())
    .sort((a, b) => b[1].length - a[1].length || a[0].localeCompare(b[0]))
    .forEach(([slug, list]) => {
      const prof = projectProfiles[slug] || null;
      const displayName = (prof && prof.display_name) ? String(prof.display_name) : slug;
      groups.push({
        id: `project:${slug}`,
        title: displayName,
        slug,
        subtitle: "",
        iconHtml: `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/></svg>`,
        items: list,
        subgroups: _maybeSubgroups(`project:${slug}`, list),
        profile: prof,
      });
    });

  return groups;
}

function _maNormalizeEpisodes(provData) {
  if (!provData || typeof provData !== "object") return [];
  const rawList = Array.isArray(provData.evidence_groups)
    ? provData.evidence_groups
    : (Array.isArray(provData.episodes)
        ? provData.episodes
        : (Array.isArray(provData.episode_groups) ? provData.episode_groups : []));

  return rawList.map((ep, idx) => {
    const evsRaw = Array.isArray(ep.events)
      ? ep.events
      : (Array.isArray(ep.evidence) ? ep.evidence : (Array.isArray(ep.items) ? ep.items : []));
    const events = evsRaw.map((ev) => {
      const winRaw = Array.isArray(ev.exchange_window)
        ? ev.exchange_window
        : (Array.isArray(ev.context_window) ? ev.context_window : (Array.isArray(ev.turns) ? ev.turns : []));
      const exchangeWindow = winRaw.map((t) => ({
        id: String(t.raw_id || t.id || ""),
        role: String(t.role || (t.is_cited ? "cited" : "context")),
        actor: String(t.actor || t.turn_role || ""),
        source: String(t.source || ev.source || ""),
        source_label: String(t.source_label || ""),
        t_start: t.t_start || 0,
        text: String(t.quote || t.snippet || t.body_preview || t.body_text || t.text || ""),
      }));
      return {
        id: String(ev.raw_id || ev.id || ""),
        source: String(ev.source || ep.primary_source || ""),
        source_label: String(ev.source_label || ""),
        connector: String(ev.connector || ""),
        title: String(ev.title || ""),
        snippet: String(ev.body_preview || ev.snippet || ev.quote || ev.body_text || ev.text || ""),
        actor: String(ev.actor || ev.turn_role || ""),
        t_start: ev.t_start || 0,
        privacy_tier: String(ev.privacy_tier || "shareable"),
        shared_by_count: Number(ev.shared_by_count || 0),
        body_truncated: Boolean(ev.truncated || ev.has_blob || ev.body_truncated || (ev.body_char_len && ev.body_char_len > 240)),
        exchange_window: exchangeWindow,
      };
    });
    return {
      id: String(ep.episode_id || ep.id || `ep_${idx}`),
      title: String(ep.title || "相关情景片段"),
      summary: String(ep.summary || ""),
      status: String(ep.status || ""),
      status_label: String(ep.status_label || ""),
      project: String(ep.project || ""),
      primary_source: String(ep.primary_source || (events[0] && events[0].source) || ""),
      primary_source_label: String(ep.primary_source_label || ""),
      t_start: ep.t_start || 0,
      t_end: ep.t_end || 0,
      events,
    };
  });
}

function _maNormalizeSharedArtifacts(provData) {
  if (!provData || typeof provData !== "object") return [];
  const raw = Array.isArray(provData.shared_artifacts)
    ? provData.shared_artifacts
    : (Array.isArray(provData.related_artifacts) ? provData.related_artifacts : []);
  return raw.map((it) => {
    const type = (it.artifact_type === "decision" || it.target_kind === "decision" || it.kind === "decision")
      ? "decision"
      : "memory";
    const kind = type === "decision" ? "decision" : String(it.kind || it.memory_kind || "fact");
    const sharedRawCnt = Array.isArray(it.shared_raw_ids)
      ? it.shared_raw_ids.length
      : Number(it.shared_raw_count || it.shared_count || 0);
    const sharedEpCnt = Array.isArray(it.shared_episode_ids)
      ? it.shared_episode_ids.length
      : Number(it.shared_episode_count || 0);
    return {
      id: String(it.id || it.target_id || ""),
      artifact_type: type,
      kind,
      kind_label: String((ATLAS_KIND_MAP[kind] && ATLAS_KIND_MAP[kind].label) || it.kind_label || kind),
      title: _maReadableTitle(it.title || it.topic || "关联记忆", it.body || it.statement || ""),
      project: String(it.project || ""),
      privacy_tier: String(it.privacy_tier || "shareable"),
      match_type: String(it.match_type || ""),
      shared_raw_count: sharedRawCnt,
      shared_episode_count: sharedEpCnt,
      reason: String(it.reason || ""),
    };
  }).filter((x) => x.id);
}

function _maNormalizeSupersessionChain(provData, currentId) {
  if (!provData || typeof provData !== "object" || !Array.isArray(provData.supersession_chain)) return [];
  return provData.supersession_chain.map((d) => ({
    id: String(d.id || ""),
    title: _maReadableTitle(d.topic || d.title || "决策版本", d.statement || d.body || ""),
    body: String(d.statement || d.body || ""),
    status: String(d.status || "active"),
    status_label: String(d.status_label || ""),
    valid_at: d.valid_at || d.created_at || 0,
    superseded_by: d.superseded_by || null,
    relation: String(d.relation || ""),
    is_current: Boolean(d.is_current || d.relation === "current" || (currentId && d.id === currentId)),
  })).filter((x) => x.id);
}

function _maRenderUserProfileStrip(userProfile) {
  if (!userProfile || typeof userProfile !== "object") return "";
  const traits = Array.isArray(userProfile.static_traits) ? userProfile.static_traits.filter(Boolean) : [];
  const focus = Array.isArray(userProfile.dynamic_focus) ? userProfile.dynamic_focus.filter((f) => f && f.text) : [];
  if (!traits.length && !focus.length) return "";
  const open = Boolean(STATE.maProfileOpen);
  const summaryParts = [];
  if (traits.length) summaryParts.push(`${traits.length} 项特征`);
  if (focus.length) summaryParts.push(`${focus.length} 项当前焦点`);

  return `
    <section class="ma-profile-strip ${open ? "is-open" : "is-collapsed"}" aria-label="个人长期画像">
      <button type="button" class="ma-profile-head" data-ma-action="toggle-profile" aria-expanded="${open ? "true" : "false"}">
        <span class="ma-profile-head-left">
          <span class="ma-profile-ic" aria-hidden="true">${_maKindIconSvg("person")}</span>
          <span class="ma-profile-title">个人长期画像</span>
          <span class="ma-profile-summary">· ${esc(summaryParts.join(" · "))}</span>
        </span>
        <span class="ma-chev">${open ? "收起 ▾" : "展开 ▸"}</span>
      </button>
      ${open ? `
        <div class="ma-profile-body">
          ${traits.length ? `
            <div class="ma-profile-section">
              <div class="ma-profile-lbl">长期特征</div>
              <div class="ma-profile-list">
                ${traits.map((t) => `<div class="ma-profile-item">${esc(t)}</div>`).join("")}
              </div>
            </div>
          ` : ""}
          ${focus.length ? `
            <div class="ma-profile-section">
              <div class="ma-profile-lbl">当前焦点</div>
              <div class="ma-profile-list">
                ${focus.map((f) => {
                  const exp = _maExpiryLabel(f.expires_at);
                  return `
                    <div class="ma-profile-item ma-focus-row">
                      ${f.project ? `<span class="ma-focus-proj mono">${esc(f.project)}</span>` : ""}
                      <span class="ma-focus-txt">${esc(f.text)}</span>
                      ${exp ? `<span class="ma-focus-exp">${esc(exp)}</span>` : ""}
                    </div>
                  `;
                }).join("")}
              </div>
            </div>
          ` : ""}
        </div>
      ` : ""}
    </section>
  `;
}

function _maRenderLeaf(it, isSelected) {
  const srcCount = it.evidence_count;
  const isPrivate = it.privacy_tier === "local_only";
  const nonDefaultDot = isPrivate
    ? `<span class="dot amber" title="仅本机私密"></span>`
    : (it.needs_review
        ? `<span class="dot amber" title="待复核"></span>`
        : (it.inactive ? `<span class="dot" title="已停用或已取代"></span>` : ""));
  const statusNote = it.status === "superseded"
    ? "已取代"
    : (it.status === "retracted"
        ? "已撤回"
        : (it.needs_review ? "待复核" : ""));
  const leftMeta = [
    srcCount > 0 ? `${fmtNum(srcCount)} 条原文` : "手动记录",
    fmtTimeShort(it.updated_at),
  ].filter(Boolean).join(" · ");
  const cleanPreview = _maCleanMarkdownPlain(it.body).replace(/\s+/g, " ").slice(0, 120);

  return `
    <div
      class="ma-leaf ${isSelected ? "on is-selected" : ""} ${it.inactive ? "is-dim" : ""}"
      role="treeitem"
      tabindex="0"
      aria-selected="${isSelected ? "true" : "false"}"
      data-ma-action="select-item"
      data-from-tree="1"
      data-kind="${esc(it.artifact_type)}"
      data-id="${esc(it.id)}"
    >
      <div class="ma-leaf-top">
        <span class="ma-leaf-title">${esc(it.title)}</span>
        <span class="ma-leaf-kind">${esc(it.kind_label)}</span>
        ${nonDefaultDot}
      </div>
      ${cleanPreview ? `<div class="ma-leaf-preview">${esc(cleanPreview)}</div>` : ""}
      <div class="ma-leaf-meta">
        <span class="ma-leaf-foot-left">${esc(leftMeta)}</span>
        ${isPrivate ? `<span class="ma-ev-priv-amber">仅本机</span>` : ""}
        ${statusNote ? `<span class="ma-leaf-status">${esc(statusNote)}</span>` : ""}
      </div>
    </div>
  `;
}

function _maRenderBatchedLeafList(bucketId, items, selectedKey, totalFilteredCount) {
  const list = Array.isArray(items) ? items : [];
  const shouldWindow = totalFilteredCount > MA_WINDOWING_TOTAL_THRESHOLD || list.length > MA_GROUP_BATCH_SIZE;
  const visibleLimit = shouldWindow
    ? Math.max(MA_GROUP_BATCH_SIZE, Number((STATE.maGroupVisibleLimits || {})[bucketId] || MA_GROUP_BATCH_SIZE))
    : list.length;
  const slice = list.length > visibleLimit ? list.slice(0, visibleLimit) : list;
  const remaining = Math.max(0, list.length - slice.length);

  return `
    <div class="ma-leaf-list ma-leaf-stack">
      ${slice.map((it) => _maRenderLeaf(it, !STATE.maShowCompose && !STATE.maReverseRawId && it.key === selectedKey)).join("")}
      ${remaining > 0 ? `
        <button
          type="button"
          class="md-btn md-btn--outlined md-btn--compact ma-show-more-btn"
          data-ma-action="show-more-group"
          data-bucket-id="${esc(bucketId)}"
          data-total="${list.length}"
        >显示更多 (剩余 ${fmtNum(remaining)} 条)</button>
      ` : ""}
    </div>
  `;
}

function _maRenderTree(groups, selectedKey, totalFilteredCount) {
  if (!groups.length) {
    return `
      <div class="ma-empty-tree">
        <strong>暂无匹配记忆</strong>
        <p>可调整上方筛选条件，或点击右上角「+ 新建」手工录入一条记忆。</p>
      </div>
    `;
  }
  const totalCnt = Number(totalFilteredCount || 0);

  return `
    <div class="ma-tree" role="tree" aria-label="记忆全景目录树">
      ${groups.map((grp) => {
        const isCollapsed = Boolean(STATE.maCollapsedGroups[grp.id]);
        const prof = grp.profile;
        const repos = prof && Array.isArray(prof.repos) ? prof.repos.slice(0, 2) : [];
        const domains = prof && Array.isArray(prof.domains) ? prof.domains.slice(0, 2) : [];

        const childrenHtml = isCollapsed
          ? ""
          : (grp.subgroups
              ? grp.subgroups.map((sub) => {
                  const subCollapsed = Boolean(STATE.maCollapsedGroups[sub.id]);
                  return `
                    <div class="ma-subbranch" role="group">
                      <button
                        type="button"
                        class="ma-subhead"
                        data-ma-action="toggle-group"
                        data-group="${esc(sub.id)}"
                        aria-expanded="${!subCollapsed}"
                      >
                        <span class="ma-branch-chev">${subCollapsed ? "▸" : "▾"}</span>
                        <span class="ma-kind-ic" aria-hidden="true">${sub.iconHtml}</span>
                        <span class="ma-subhead-title">${esc(sub.title)}</span>
                        <span class="ma-branch-cnt">${sub.items.length}</span>
                      </button>
                      ${subCollapsed ? "" : _maRenderBatchedLeafList(sub.id, sub.items, selectedKey, totalCnt)}
                    </div>
                  `;
                }).join("")
              : _maRenderBatchedLeafList(grp.id, grp.items, selectedKey, totalCnt));

        return `
          <div class="ma-branch" role="treeitem" aria-expanded="${!isCollapsed}">
            <div class="ma-branch-head-wrap">
              <div class="ma-branch-head-row">
                <button
                  type="button"
                  class="ma-branch-head"
                  data-ma-action="toggle-group"
                  data-group="${esc(grp.id)}"
                >
                  <span class="ma-branch-chev">${isCollapsed ? "▸" : "▾"}</span>
                  <span class="ma-branch-ic" aria-hidden="true">${grp.iconHtml}</span>
                  <span class="ma-branch-title">${esc(grp.title)}</span>
                  <span class="ma-branch-cnt">${grp.items.length}</span>
                </button>
                ${prof ? `<button type="button" class="ma-link-subtle ma-branch-prof-link" data-ma-action="open-profiles">档案 →</button>` : ""}
              </div>
            </div>
            ${childrenHtml}
          </div>
        `;
      }).join("")}
    </div>
  `;
}

function _maRenderComposeDrawer() {
  const activeMeta = ATLAS_KIND_MAP[STATE.maComposeType] || ATLAS_KIND_CATALOG[1];
  const dr = STATE.maComposeDraft || {
    title: "",
    body: "",
    scope: "global",
    project: STATE.project || "",
    privacy_tier: "shareable",
    tags: "",
  };
  return `
    <div class="detail-head ma-sheet-head">
      <div class="ma-sheet-bar-left">
        <span class="ma-detail-title">新建记忆或决策</span>
      </div>
    </div>
    <div class="detail-scroll ma-detail-scroll">
      <div class="ma-detail-inner ma-sheet ma-form-sheet">
        <div class="ma-form-block">
          <div class="ma-field-lbl">类型</div>
          <div class="fb-chip-row">
            ${ATLAS_KIND_CATALOG.map((t) => `
              <button type="button" class="md-chip fb-chip ${STATE.maComposeType === t.key ? "on" : ""}" data-ma-action="set-compose-type" data-value="${esc(t.key)}">
                ${esc(t.label)}
              </button>
            `).join("")}
          </div>
          <div class="ma-hint-sm">${esc(activeMeta.desc)}</div>
        </div>
        <div class="edit-grid ma-form-grid">
          <div class="edit-field full"><label for="ma_new_title">标题</label><input id="ma_new_title" type="text" data-ma-draft="title" value="${esc(dr.title)}" placeholder="用一句话概括这条记忆或决策…" /></div>
          <div class="edit-field full"><label for="ma_new_body">详细说明</label><textarea id="ma_new_body" style="min-height:112px;" data-ma-draft="body" placeholder="写明约束条件、理由、偏好细节或操作步骤…">${esc(dr.body)}</textarea></div>
          <div class="edit-field"><label for="ma_new_scope">生效范围</label><select id="ma_new_scope" data-ma-draft="scope"><option value="global" ${dr.scope === "global" ? "selected" : ""}>全局生效</option><option value="project" ${dr.scope === "project" ? "selected" : ""}>仅指定项目</option><option value="ephemeral" ${dr.scope === "ephemeral" ? "selected" : ""}>短期生效（7 天）</option></select></div>
          <div class="edit-field"><label for="ma_new_proj">归属项目</label><input id="ma_new_proj" type="text" data-ma-draft="project" value="${esc(dr.project)}" placeholder="留空则全局" /></div>
          <div class="edit-field"><label for="ma_new_priv">可见性</label><select id="ma_new_priv" data-ma-draft="privacy_tier"><option value="shareable" ${dr.privacy_tier !== "local_only" ? "selected" : ""}>Agent 可用</option><option value="local_only" ${dr.privacy_tier === "local_only" ? "selected" : ""}>仅本机私密</option></select></div>
          <div class="edit-field"><label for="ma_new_tags">标签</label><input id="ma_new_tags" type="text" data-ma-draft="tags" value="${esc(dr.tags)}" placeholder="空格或逗号分隔" /></div>
        </div>
        <div class="ma-row-end ma-form-actions">
          <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-ma-action="close-compose">取消</button>
          <button type="button" class="md-btn md-btn--filled md-btn--compact" data-ma-action="create-submit" ${STATE.maBusyAction ? "disabled" : ""}>${STATE.maBusyAction === "create" ? "保存中…" : "保存并生效"}</button>
        </div>
      </div>
    </div>
  `;
}

function _maRenderReverseRawDrawer(rawId) {
  const cacheKey = _maProvCacheKey("raw", rawId);
  const prov = STATE.maProvenanceCache[cacheKey] || null;
  const target = (prov && (prov.target || prov.raw_event || prov.item)) || null;
  const derivedRaw = (prov && (prov.derived_artifacts || prov.derived || prov.shared_artifacts)) || [];
  const derivedMems = (prov && Array.isArray(prov.derived_memories)) ? prov.derived_memories : [];
  const derivedDecs = (prov && Array.isArray(prov.derived_decisions)) ? prov.derived_decisions : [];
  const derived = (derivedMems.length || derivedDecs.length)
    ? [
        ...derivedDecs.map((d) => ({ ...d, artifact_type: "decision" })),
        ...derivedMems.map((m) => ({ ...m, artifact_type: "memory" })),
      ]
    : derivedRaw;
  const parentEp = (prov && (prov.episode || (Array.isArray(prov.episodes) && prov.episodes[0]))) || null;
  const rawWin = (prov && Array.isArray(prov.exchange_window)) ? prov.exchange_window : [];
  const l1Links = (prov && Array.isArray(prov.l1_links)) ? prov.l1_links : [];
  const rawSrc = String((target && target.source) || "");
  const rawSrcLabel = String((target && target.source_label) || _maSourceLabel(rawSrc));
  const rawTruncated = Boolean(target && (target.truncated || target.has_blob));
  const rawFullTxt = STATE.maRedactPreview ? null : STATE.maFullTextCache[rawId];
  const priv = _maPrivacyMeta(String((target && target.privacy_tier) || "shareable"));

  return `
    <div class="detail-head ma-sheet-head">
      <div class="ma-sheet-bar-left">
        <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-ma-action="nav-back">← 返回</button>
        <span class="ma-sheet-kind">原文反查</span>
        <span class="chip ${priv.chipCls}">${esc(priv.label)}</span>
      </div>
      <div class="ma-detail-actions">
        ${_maRenderCenterActionBtn("raw", rawId, (target && target.title) || rawId)}
        ${!STATE.maRedactPreview && rawTruncated && !rawFullTxt ? `<button type="button" class="md-btn md-btn--outlined md-btn--compact" data-ma-action="load-raw-full" data-raw-id="${esc(rawId)}" ${STATE.maFullTextLoading[rawId] ? "disabled" : ""}>${STATE.maFullTextLoading[rawId] ? "读取中…" : "展开全文"}</button>` : ""}
        ${rawSrc ? `<button type="button" class="md-btn md-btn--outlined md-btn--compact" data-action="jump-source" data-source="${esc(rawSrc)}" data-event-id="${esc(rawId)}">打开来源 →</button>` : ""}
      </div>
    </div>
    <div class="detail-scroll ma-detail-scroll">
      <div class="ma-detail-inner ma-sheet">
        <div class="ma-sheet-hero">
          <h2 class="ma-sheet-title">${esc((target && target.title) || rawId)}</h2>
          <div class="ma-sheet-meta">
            ${rawSrc ? `<span>${esc(rawSrcLabel)}</span>` : ""}
            ${target && target.t_start ? `<span class="mono">${esc(fmtTimeShort(target.t_start))}</span>` : ""}
            ${parentEp ? `<span>所属情景：${esc(parentEp.title || parentEp.episode_id || parentEp.id || "")}</span>` : ""}
          </div>
        </div>
        ${STATE.maProvenanceLoading && !prov ? `<div class="ma-hint-sm">正在反查该原文衍生的记忆与决策…</div>` : ""}
        ${STATE.maProvenanceError ? `<div class="ma-err-box">反查失败：${esc(STATE.maProvenanceError)}</div>` : ""}
        ${target ? `
          <section class="ma-sheet-section">
            <div class="ma-sec-title">原始记录内容</div>
            <div class="ma-ev-quote">
              ${rawWin.length > 1 ? `
                <div class="ma-exchange">
                  ${rawWin.map((t) => {
                    const isCited = t.role === "cited" || String(t.raw_id || "") === rawId;
                    const roleLbl = isCited ? "当前原文" : (t.role === "prev_context" ? "上文" : "下文");
                    return `
                      <div class="ma-turn ${isCited ? "is-cited" : ""}">
                        <div class="ma-turn-meta">
                          <span class="ma-turn-role">${esc(roleLbl)}</span>
                          ${t.actor ? `<span>· ${esc(t.actor)}</span>` : ""}
                          ${t.t_start ? `<span class="mono">· ${esc(fmtTimeShort(t.t_start))}</span>` : ""}
                        </div>
                        <div class="ma-turn-body">${_maCleanMarkdownHtml(isCited && rawFullTxt ? rawFullTxt : (t.quote || ""))}</div>
                      </div>
                    `;
                  }).join("")}
                </div>
              ` : `<div class="ma-ev-body">${_maCleanMarkdownHtml(rawFullTxt || target.body_preview || target.body_text || target.snippet || target.text || "（无正文摘录）")}</div>`}
            </div>
          </section>
        ` : ""}
        <section class="ma-sheet-section">
          <div class="ma-sec-title">由此原文衍生出的记忆与决策（${derived.length}）</div>
          ${derived.length ? `
            <div class="ma-related-list ma-flat-rows">
              ${derived.map((d) => {
                const dk = (d.artifact_type === "decision" || d.target_kind === "decision" || d.kind === "decision") ? "decision" : "memory";
                const kName = dk === "decision" ? "decision" : String(d.kind || "fact");
                const kLbl = String((ATLAS_KIND_MAP[kName] && ATLAS_KIND_MAP[kName].label) || d.kind_label || kName);
                return `
                  <button type="button" class="ma-related-row" data-ma-action="select-item" data-kind="${esc(dk)}" data-id="${esc(d.id || d.target_id || "")}">
                    <span class="ma-leaf-kind">${esc(kLbl)}</span>
                    <span class="ma-related-title">${esc(_maReadableTitle(d.title || d.topic || d.id, d.body || d.statement || ""))}</span>
                    ${d.project ? `<span class="ma-ev-time mono">${esc(d.project)}</span>` : ""}
                    <span class="ma-chev">→</span>
                  </button>
                `;
              }).join("")}
            </div>
          ` : `<div class="ma-hint-sm">当前隐私视角下暂无由此原文衍生的其它记忆。</div>`}
        </section>
        ${l1Links.length ? `
          <section class="ma-sheet-section">
            <div class="ma-sec-title">相邻原始关联（${l1Links.length}）</div>
            <div class="ma-related-list ma-flat-rows">
              ${l1Links.map((lk) => `
                <button type="button" class="ma-related-row" data-ma-action="inspect-raw" data-raw-id="${esc(lk.peer_raw_id || "")}">
                  <span class="ma-leaf-kind">${esc(lk.peer_source_label || _maSourceLabel(lk.peer_source))}</span>
                  <span class="ma-related-title">${esc(lk.peer_title || lk.peer_snippet || lk.peer_raw_id || "")}</span>
                  <span class="ma-chev">→</span>
                </button>
              `).join("")}
            </div>
          </section>
        ` : ""}
      </div>
    </div>
  `;
}

function _maRenderProvenanceSection(cur, prov) {
  if (STATE.maProvenanceLoading && !prov) {
    return `<section class="ma-sheet-section" aria-label="原文溯源"><div class="ma-hint-sm">正在加载原文出处…</div></section>`;
  }
  if (STATE.maProvenanceError && !prov) {
    return `<section class="ma-sheet-section" aria-label="原文溯源"><div class="ma-err-box">加载原文出处失败：${esc(STATE.maProvenanceError)}</div></section>`;
  }
  const episodes = _maNormalizeEpisodes(prov);
  const allEventCount = episodes.reduce((acc, ep) => acc + ep.events.length, 0);
  const totalEv = allEventCount || cur.evidence_count;
  const showAllEv = Boolean(STATE.maShowAllEvidence && STATE.maShowAllEvidence[cur.id]);
  const hiddenEvCount = !showAllEv && allEventCount > MA_VISIBLE_EVIDENCE_CAP
    ? (allEventCount - MA_VISIBLE_EVIDENCE_CAP)
    : 0;

  let remainingQuota = showAllEv ? Infinity : MA_VISIBLE_EVIDENCE_CAP;
  const visibleEpisodes = [];
  for (const ep of episodes) {
    if (remainingQuota <= 0) break;
    if (!ep.events.length) continue;
    const take = ep.events.slice(0, remainingQuota);
    remainingQuota -= take.length;
    visibleEpisodes.push({ ...ep, events: take });
  }

  return `
    <section class="ma-sheet-section" aria-label="原文溯源">
      <div class="ma-sec-head">
        <div class="ma-sec-title">原文出处（${fmtNum(totalEv)} 条）</div>
        ${STATE.maRedactPreview ? `<span class="chip accent">已启用脱敏预览</span>` : ""}
      </div>
      ${visibleEpisodes.length ? `
        <div class="ma-ep-stack">
          ${visibleEpisodes.map((ep) => {
            const epRange = _maFmtDateRange(ep.t_start, ep.t_end);
            const epMeta = [
              ep.primary_source_label || _maSourceLabel(ep.primary_source),
              epRange,
            ].filter(Boolean).join(" · ");
            const epSummaryClean = _maCleanMarkdownPlain(ep.summary);
            const showEpSummary = epSummaryClean && !_maIsDuplicateTitleBody(ep.title, epSummaryClean);
            return `
              <div class="ma-ep-block">
                <div class="ma-ep-head">
                  <strong class="ma-ep-title">${esc(ep.title)}</strong>
                  ${epMeta ? `<span class="ma-ep-time">${esc(epMeta)}</span>` : ""}
                </div>
                ${showEpSummary ? `<div class="ma-ep-summary">${esc(epSummaryClean)}</div>` : ""}
                <div class="ma-ev-list">
                  ${ep.events.map((ev) => {
                    const hasWin = ev.exchange_window.length > 1;
                    const winOpen = Boolean(STATE.maExpandedWindows[ev.id]);
                    const fullTxt = STATE.maRedactPreview ? null : STATE.maFullTextCache[ev.id];
                    const fullBusy = Boolean(STATE.maFullTextLoading[ev.id]);
                    const rawBody = fullTxt || ev.snippet || "（无正文摘录）";
                    const cleanPlain = _maCleanMarkdownPlain(rawBody);
                    const showTitle = Boolean(ev.title && !_maIsDuplicateTitleBody(ev.title, rawBody));
                    const isExpanded = Boolean(STATE.maExpandedExcerpts && STATE.maExpandedExcerpts[ev.id]);
                    const isLong = cleanPlain.length > 110 || cleanPlain.split("\n").length > 3;
                    const canFetchFull = !STATE.maRedactPreview && ev.body_truncated && !fullTxt;
                    const evMeta = [
                      ev.actor,
                      ev.t_start ? fmtTimeShort(ev.t_start) : "",
                    ].filter(Boolean).join(" · ");
                    return `
                      <div class="ma-ev-quote">
                        ${showTitle ? `<div class="ma-ev-title">${esc(_maCleanMarkdownPlain(ev.title))}</div>` : ""}
                        ${winOpen && hasWin ? `
                          <div class="ma-exchange">
                            ${ev.exchange_window.map((t) => {
                              const isCited = t.role === "cited" || t.id === ev.id;
                              const roleLbl = isCited ? "命中" : (t.role === "prev_context" || t.role === "prev" ? "上文" : "下文");
                              const turnRaw = isCited && fullTxt ? fullTxt : t.text;
                              return `
                                <div class="ma-turn ${isCited ? "is-cited" : ""}">
                                  <div class="ma-turn-meta">
                                    <span class="ma-turn-role">${esc(roleLbl)}</span>
                                    ${t.actor ? `<span>· ${esc(t.actor)}</span>` : ""}
                                    ${t.t_start ? `<span class="mono">· ${esc(fmtTimeShort(t.t_start))}</span>` : ""}
                                  </div>
                                  <div class="ma-turn-body ${isCited ? "" : "is-ctx-clamped"}">${_maCleanMarkdownHtml(turnRaw)}</div>
                                </div>
                              `;
                            }).join("")}
                          </div>
                        ` : `
                          <div class="ma-ev-body ${isExpanded ? "" : "is-clamped"}">${_maCleanMarkdownHtml(rawBody)}</div>
                        `}
                        <div class="ma-ev-foot">
                          <div class="ma-ev-meta">
                            ${evMeta ? `<span class="ma-ev-time">${esc(evMeta)}</span>` : ""}
                            ${ev.privacy_tier === "local_only" ? `<span class="ma-ev-priv-amber">仅本机</span>` : (ev.privacy_tier === "redacted" ? `<span class="ma-ev-time">脱敏指针</span>` : "")}
                          </div>
                          <div class="ma-ev-acts">
                            ${canFetchFull ? `
                              <button type="button" class="ma-link-subtle" data-ma-action="load-raw-full" data-raw-id="${esc(ev.id)}" ${fullBusy ? "disabled" : ""}>${fullBusy ? "读取中…" : "展开全文 ▾"}</button>
                            ` : ((!winOpen && (isLong || isExpanded)) ? `
                              <button type="button" class="ma-link-subtle" data-ma-action="toggle-excerpt" data-raw-id="${esc(ev.id)}">${isExpanded ? "收起 ▴" : "展开全文 ▾"}</button>
                            ` : "")}
                            ${hasWin ? `
                              <button type="button" class="ma-link-subtle" data-ma-action="toggle-window" data-raw-id="${esc(ev.id)}">
                                ${winOpen ? "收起上下文 ▴" : "展开上下文 ▾"}
                              </button>
                            ` : ""}
                            <button type="button" class="ma-link-subtle" data-ma-action="inspect-raw" data-raw-id="${esc(ev.id)}" title="查看由这条原文衍生出的所有记忆与决策">${ev.shared_by_count > 0 ? `查看关联 (${fmtNum(ev.shared_by_count)})` : "反查衍生"}</button>
                            ${ev.source ? `<button type="button" class="ma-link-subtle" data-action="jump-source" data-source="${esc(ev.source)}" data-event-id="${esc(ev.id)}">打开来源 →</button>` : ""}
                          </div>
                        </div>
                      </div>
                    `;
                  }).join("")}
                </div>
              </div>
            `;
          }).join("")}
          ${(hiddenEvCount > 0 || (showAllEv && allEventCount > MA_VISIBLE_EVIDENCE_CAP)) ? `
            <div class="ma-ev-more-wrap">
              <button type="button" class="ma-link-subtle" data-ma-action="toggle-all-evidence" data-item-id="${esc(cur.id)}">
                ${showAllEv ? "收起多余出处 ▴" : `查看其余 ${fmtNum(hiddenEvCount)} 条出处 ▾`}
              </button>
            </div>
          ` : ""}
        </div>
      ` : (totalEv > 0
          ? `<div class="ma-hint-sm">已绑定 ${fmtNum(totalEv)} 条底层原文（当前可见范围下暂不可见，切换为「全部」可查看本机私密原文）。</div>`
          : `<div class="ma-hint-sm">该条目由你手动记录，暂无关联原始对话或文档。</div>`)}
    </section>
  `;
}

function _maRenderSupersessionSection(cur, prov) {
  if (cur.artifact_type !== "decision") return "";
  const chain = _maNormalizeSupersessionChain(prov, cur.id);
  if (chain.length <= 1 && !cur.superseded_by) return "";
  return `
    <section class="ma-sheet-section" aria-label="决策演进链">
      <div class="ma-sec-title">决策演进链（${chain.length || 2} 个版本）</div>
      <div class="ma-chain ma-flat-rows">
        ${chain.map((step, idx) => `
          <button
            type="button"
            class="ma-chain-step ${step.is_current ? "on" : ""}"
            data-ma-action="select-item"
            data-kind="decision"
            data-id="${esc(step.id)}"
          >
            <span class="ma-chain-idx">${idx + 1}</span>
            <span class="ma-chain-body">
              <span class="ma-chain-top">
                <strong>${esc(step.title)}</strong>
                <span class="ma-leaf-kind">${step.is_current ? "当前查看" : (step.status === "active" ? "生效中" : (step.status === "superseded" ? "已被取代" : esc(step.status)))}</span>
                ${step.valid_at ? `<span class="mono ma-ev-time">${esc(fmtTimeShort(step.valid_at))}</span>` : ""}
              </span>
              ${step.body ? `<span class="ma-chain-excerpt">${esc(step.body.slice(0, 140))}</span>` : ""}
            </span>
          </button>
        `).join("")}
      </div>
    </section>
  `;
}

function _maRenderSharedArtifactsSection(prov) {
  const shared = _maNormalizeSharedArtifacts(prov);
  if (!shared.length) return "";
  return `
    <section class="ma-sheet-section" aria-label="共享同一原文的记忆">
      <div class="ma-sec-title">共享同一原文的记忆（${shared.length}）</div>
      <div class="ma-related-list ma-flat-rows">
        ${shared.map((it) => {
          const reasonTxt = it.shared_raw_count > 0
            ? `共享 ${it.shared_raw_count} 条原文`
            : (it.shared_episode_count > 0 ? `同属 ${it.shared_episode_count} 个情景` : (it.reason || "同源关联"));
          return `
            <button
              type="button"
              class="ma-related-row"
              data-ma-action="select-item"
              data-kind="${esc(it.artifact_type)}"
              data-id="${esc(it.id)}"
            >
              <span class="ma-leaf-kind">${esc(it.kind_label)}</span>
              <span class="ma-related-title">${esc(it.title)}</span>
              <span class="ma-ev-time">${esc(reasonTxt)}</span>
              <span class="ma-chev">→</span>
            </button>
          `;
        }).join("")}
      </div>
    </section>
  `;
}

function _maRenderArtifactDrawer(cur) {
  const priv = _maPrivacyMeta(cur.privacy_tier);
  const isAllow = cur.privacy_tier !== "local_only";
  const isEditing = STATE.maEditingId === cur.id;
  const isVerified = cur.trust_level === "user_direct" || (cur.feedback && cur.feedback.verdict === "accurate");
  const cacheKey = _maProvCacheKey(cur.artifact_type, cur.id);
  const prov = STATE.maProvenanceCache[cacheKey] || null;
  const canBack = STATE.maHistory.length > 0;
  const moreOpen = Boolean(STATE.maMoreMenuOpen);

  return `
    <div class="detail-head ma-sheet-head">
      <div class="ma-sheet-bar-left">
        ${canBack ? `<button type="button" class="md-btn md-btn--outlined md-btn--compact" data-ma-action="nav-back" title="返回上一查看项">← 返回</button>` : ""}
        <span class="ma-sheet-kind">${esc(cur.kind_label)}</span>
        ${isVerified ? `<span class="chip ok">✓ 已核验</span>` : ""}
        ${cur.procedural ? `<span class="chip accent">常驻记忆</span>` : ""}
        ${cur.needs_review ? `<span class="chip amber">⚠ 待复核</span>` : ""}
        ${cur.status === "superseded" ? `<span class="ma-leaf-kind">已被新版取代</span>` : ""}
      </div>
      <div class="ma-detail-actions">
        ${isEditing ? "" : `
          ${_maRenderCenterActionBtn(cur.artifact_type, cur.id, cur.title)}
          <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-ma-action="toggle-edit" data-id="${esc(cur.id)}">编辑</button>
        `}
        <label class="md-switch-wrap ma-priv-switch-wrap">
          <span class="ma-priv-switch-lbl">${esc(priv.label)}</span>
          <button
            type="button"
            class="md-switch ${isAllow ? "on" : ""}"
            role="switch"
            aria-checked="${isAllow ? "true" : "false"}"
            aria-label="切换 Agent 可见性"
            data-ma-action="toggle-privacy"
            data-kind="${esc(cur.artifact_type)}"
            data-id="${esc(cur.id)}"
            data-tier="${esc(cur.privacy_tier)}"
          ></button>
        </label>
        <div class="pop-wrap">
          <button
            type="button"
            class="md-icon-btn ma-more-btn"
            data-ma-action="toggle-more-menu"
            aria-haspopup="menu"
            aria-expanded="${moreOpen ? "true" : "false"}"
            aria-label="更多操作"
            title="更多操作"
          >⋯</button>
          ${moreOpen ? `
            <div class="pop-menu ma-more-pop" role="menu">
              ${!isVerified && !cur.inactive ? `<button type="button" class="pop-item" role="menuitem" data-ma-action="verify-accurate" data-kind="${esc(cur.artifact_type)}" data-id="${esc(cur.id)}">✓ 确认准确</button>` : ""}
              <button type="button" class="pop-item" role="menuitem" data-ma-action="copy-artifact" data-kind="${esc(cur.artifact_type)}" data-id="${esc(cur.id)}">复制给 Agent</button>
              <div class="pop-sep"></div>
              <div class="ma-pop-danger-wrap">
                ${cur.inactive
                  ? `<button type="button" class="md-btn md-btn--tonal md-btn--compact ma-pop-full-btn" data-ma-action="restore-item" data-kind="${esc(cur.artifact_type)}" data-id="${esc(cur.id)}">恢复生效</button>`
                  : `<button type="button" class="md-btn md-btn--danger md-btn--compact ma-pop-full-btn" data-ma-action="archive-item" data-kind="${esc(cur.artifact_type)}" data-id="${esc(cur.id)}">归档</button>`}
              </div>
            </div>
          ` : ""}
        </div>
      </div>
    </div>

    <div class="detail-scroll ma-detail-scroll">
      <div class="ma-detail-inner ma-sheet">
        ${isEditing ? `
          <div class="ma-edit-panel ma-form-sheet">
            <div class="ma-sec-title">编辑${cur.artifact_type === "decision" ? "决策" : "记忆"}</div>
            <div class="edit-grid ma-form-grid">
              <div class="edit-field full"><label for="ma_ed_title">标题</label><input id="ma_ed_title" type="text" value="${esc(cur.raw_title || cur.title)}" /></div>
              <div class="edit-field full"><label for="ma_ed_body">正文</label><textarea id="ma_ed_body" style="min-height:120px;">${esc(cur.body)}</textarea></div>
              ${cur.artifact_type === "memory" ? `
                <div class="edit-field"><label for="ma_ed_kind">记忆类型</label><select id="ma_ed_kind">${ATLAS_KIND_CATALOG.filter((t) => t.key !== "decision").map((t) => `<option value="${esc(t.key)}" ${cur.kind === t.key ? "selected" : ""}>${esc(t.label)}</option>`).join("")}</select></div>
                <div class="edit-field"><label for="ma_ed_tags">标签</label><input id="ma_ed_tags" type="text" value="${esc(cur.tags.join(", "))}" /></div>
              ` : ""}
              <div class="edit-field"><label for="ma_ed_scope">范围</label><select id="ma_ed_scope"><option value="global" ${cur.scope === "global" ? "selected" : ""}>全局</option><option value="project" ${cur.scope === "project" ? "selected" : ""}>指定项目</option><option value="ephemeral" ${cur.scope === "ephemeral" ? "selected" : ""}>短期</option></select></div>
              <div class="edit-field"><label for="ma_ed_proj">归属项目</label><input id="ma_ed_proj" type="text" value="${esc(cur.project)}" placeholder="留空则全局" /></div>
              <div class="edit-field ${cur.artifact_type === "decision" ? "full" : ""}"><label for="ma_ed_priv">可见性</label><select id="ma_ed_priv"><option value="shareable" ${isAllow ? "selected" : ""}>Agent 可用</option><option value="local_only" ${!isAllow ? "selected" : ""}>仅本机</option></select></div>
            </div>
            <div class="ma-row-end ma-form-actions">
              <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-ma-action="cancel-edit">取消</button>
              <button type="button" class="md-btn md-btn--tonal md-btn--compact" data-ma-action="save-edit" data-kind="${esc(cur.artifact_type)}" data-id="${esc(cur.id)}" ${STATE.maBusyAction ? "disabled" : ""}>${STATE.maBusyAction === "save" ? "保存中…" : "保存修改"}</button>
            </div>
          </div>
        ` : `
          <article class="ma-sheet-hero">
            <h2 class="ma-sheet-title">${esc(cur.title)}</h2>
            <div class="ma-sheet-meta">
              <span>${esc(_maScopeLabel(cur))}</span>
              ${cur.inactive ? `<span>· ${esc(cur.dismiss_reason || (cur.status === "superseded" ? "已取代" : "已停用"))}</span>` : ""}
              ${cur.updated_at ? `<span>· ${esc(fmtTimeShort(cur.updated_at))}</span>` : ""}
              ${cur.evidence_sources.map((src) => `<span>·</span><button type="button" class="ma-link-subtle" data-action="jump-source" data-source="${esc(src)}" title="前往该原始数据源">${esc(_maSourceLabel(src))} ↗</button>`).join("")}
              ${cur.tags.map((t) => `<span class="ma-sheet-tag">#${esc(t)}</span>`).join("")}
            </div>
            <div class="ma-sheet-body md-prose">${typeof renderSafeMarkdown === "function" ? renderSafeMarkdown(cur.body || "（暂无详细正文）") : esc(cur.body || "（暂无详细正文）")}</div>
          </article>
        `}

        ${_maRenderSupersessionSection(cur, prov)}
        ${_maRenderProvenanceSection(cur, prov)}
        ${_maRenderSharedArtifactsSection(prov)}

        <details class="ma-sheet-section ma-sheet-details">
          <summary class="ma-sheet-details-sum">
            <span>批注与纠偏</span>
            <span class="ma-chev">展开 ▾</span>
          </summary>
          <div class="ma-sheet-details-body">
            <input id="ma_fb_note" type="text" class="ma-fb-input" placeholder="写下纠偏说明（如：已经过时、表述越权、应限定项目范围…）" />
            <div class="ma-fb-acts">
              <div class="ma-fb-btns">
                <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-ma-action="feedback-submit" data-kind="${esc(cur.artifact_type)}" data-id="${esc(cur.id)}" data-verdict="over_extrapolated">不准确 / 暂停注入</button>
                <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-ma-action="feedback-submit" data-kind="${esc(cur.artifact_type)}" data-id="${esc(cur.id)}" data-verdict="stale">标记过时</button>
              </div>
              <button type="button" class="md-btn md-btn--text md-btn--compact" data-ma-action="open-debug-fidelity">打开开发者忠实度账本 →</button>
            </div>
          </div>
        </details>
      </div>
    </div>
  `;
}

function _maRenderEpisodeDrawer(epNode) {
  const gData = STATE.maGraphData || { nodes: [], edges: [] };
  const nodeMap = new Map((gData.nodes || []).map((n) => [String(n.id), n]));
  const rawPeers = [];
  const artPeers = [];
  const rawSet = new Set();
  const artSet = new Set();

  (gData.edges || []).forEach((e) => {
    if (String(e.src) === String(epNode.id) || String(e.dst) === String(epNode.id)) {
      const peerId = String(e.src) === String(epNode.id) ? String(e.dst) : String(e.src);
      const pn = nodeMap.get(peerId);
      if (pn && pn.node_kind === "raw" && !rawSet.has(peerId)) {
        rawSet.add(peerId);
        rawPeers.push(pn);
      } else if (pn && (pn.node_kind === "memory" || pn.node_kind === "decision") && !artSet.has(peerId)) {
        artSet.add(peerId);
        artPeers.push(pn);
      }
    }
  });
  // Also gather memories/decisions grounded by the episode's raw events
  (gData.edges || []).forEach((e) => {
    const s = String(e.src);
    const d = String(e.dst);
    if (rawSet.has(s) && nodeMap.has(d)) {
      const pn = nodeMap.get(d);
      if ((pn.node_kind === "memory" || pn.node_kind === "decision") && !artSet.has(d)) {
        artSet.add(d);
        artPeers.push(pn);
      }
    } else if (rawSet.has(d) && nodeMap.has(s)) {
      const pn = nodeMap.get(s);
      if ((pn.node_kind === "memory" || pn.node_kind === "decision") && !artSet.has(s)) {
        artSet.add(s);
        artPeers.push(pn);
      }
    }
  });

  const meta = epNode.meta || {};
  const isSourceCluster = epNode.node_kind === "source" || Boolean(meta.synthetic);
  const priv = _maPrivacyMeta(String(epNode.privacy_tier || "shareable"));
  const rangeTxt = _maFmtDateRange(meta.t_start, meta.t_end);

  return `
    <div class="detail-head ma-sheet-head">
      <div class="ma-sheet-bar-left">
        <span class="ma-sheet-kind">${isSourceCluster ? "来源聚类" : "情景节点"}</span>
        <span class="chip ${priv.chipCls}">${esc(priv.label)}</span>
      </div>
      <div class="ma-detail-actions">
        ${isSourceCluster ? "" : _maRenderCenterActionBtn("episode", epNode.id, epNode.label || epNode.id)}
      </div>
    </div>
    <div class="detail-scroll ma-detail-scroll">
      <div class="ma-detail-inner ma-sheet">
        <div class="ma-sheet-hero">
          <h2 class="ma-sheet-title">${esc(epNode.label || epNode.id)}</h2>
          <div class="ma-sheet-meta">
            ${epNode.project ? `<span class="mono">${esc(epNode.project)}</span>` : ""}
            ${rangeTxt ? `<span class="mono">${esc(rangeTxt)}</span>` : ""}
          </div>
          ${meta.summary || epNode.sublabel ? `<div class="ma-sheet-body">${esc(meta.summary || epNode.sublabel || "")}</div>` : ""}
        </div>
        <section class="ma-sheet-section">
          <div class="ma-sec-title">该情景衍生的记忆与决策（${artPeers.length}）</div>
          ${artPeers.length ? `
            <div class="ma-related-list ma-flat-rows">
              ${artPeers.map((a) => `
                <button type="button" class="ma-related-row" data-ma-action="select-item" data-kind="${esc(a.node_kind === "decision" ? "decision" : "memory")}" data-id="${esc(a.id)}">
                  <span class="ma-leaf-kind">${esc((ATLAS_KIND_MAP[a.kind] && ATLAS_KIND_MAP[a.kind].label) || (a.node_kind === "decision" ? "决策" : "记忆"))}</span>
                  <span class="ma-related-title">${esc(a.label)}</span>
                  <span class="ma-chev">→</span>
                </button>
              `).join("")}
            </div>
          ` : `<div class="ma-hint-sm">当前图视图下暂无关联记忆。</div>`}
        </section>
        <section class="ma-sheet-section">
          <div class="ma-sec-title">关联原始记录（${rawPeers.length}）</div>
          ${rawPeers.length ? `
            <div class="ma-related-list ma-flat-rows">
              ${rawPeers.map((r) => `
                <button type="button" class="ma-related-row" data-ma-action="inspect-raw" data-raw-id="${esc(r.id)}">
                  <span class="ma-leaf-kind">${esc((r.meta && r.meta.source_label) || _maSourceLabel(r.kind))}</span>
                  <span class="ma-related-title">${esc(r.label)}</span>
                  <span class="ma-chev">→</span>
                </button>
              `).join("")}
            </div>
          ` : `<div class="ma-hint-sm">当前图视图下暂无原始记录节点。</div>`}
        </section>
      </div>
    </div>
  `;
}

function _maRenderGraphPane() {
  const gData = STATE.maGraphData;
  const isEgo = STATE.maGraphMode === "ego" && Boolean(STATE.maGraphFocusId);
  const stats = (gData && gData.stats) || {};
  const nodes = (gData && Array.isArray(gData.nodes)) ? gData.nodes : [];
  const edges = (gData && Array.isArray(gData.edges)) ? gData.edges : [];
  const crumbs = STATE.maGraphBreadcrumbs || [];
  const edgePopOpen = Boolean(STATE.maGraphEdgePopOpen);
  const extraEdgeCount = (STATE.maGraphEntities ? 1 : 0) + (STATE.maGraphL1Links ? 1 : 0);

  const nodeCount = Number(stats.total_nodes || nodes.length || 0);
  const edgeCount = Number(stats.total_edges || edges.length || 0);
  const statLabel = (nodeCount || edgeCount) ? `${fmtNum(nodeCount)} 节点 · ${fmtNum(edgeCount)} 连线` : "";

  let stageHtml = "";
  if (STATE.maGraphLoading && !nodes.length) {
    stageHtml = `<div class="mg-stage-empty"><div class="ma-loading-box">正在构建记忆与原文溯源图…</div></div>`;
  } else if (STATE.maGraphError) {
    stageHtml = `
      <div class="mg-stage-empty">
        <div class="ma-err-box">${esc(STATE.maGraphError)}</div>
        <div class="ma-empty-acts">
          ${isEgo ? `<button type="button" class="md-btn md-btn--tonal md-btn--compact" data-ma-action="graph-flow">切换全局</button>` : ""}
          <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-ma-action="set-view-mode" data-value="tree">返回目录树</button>
        </div>
      </div>
    `;
  } else if (!nodes.length) {
    stageHtml = `
      <div class="mg-stage-empty">
        <div class="empty">
          <strong>当前筛选下暂无可展示的关系节点</strong>
          可放宽项目、类型或隐私筛选，或切回目录树新建记忆。
          <div class="ma-empty-acts">
            <button type="button" class="md-btn md-btn--tonal md-btn--compact" data-ma-action="graph-reset-filters">重置筛选</button>
            <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-ma-action="set-view-mode" data-value="tree">返回目录树</button>
          </div>
        </div>
      </div>
    `;
  } else {
    stageHtml = `<div id="maGraphCanvas" class="mg-canvas" aria-label="交互式溯源图画布"></div>`;
  }

  return `
    <div class="ma-graph-col">
      <div class="mg-toolbar">
        <div class="mg-toolbar-left">
          <div class="md-seg mg-mode-seg" role="tablist" aria-label="关系图模式">
            <button type="button" class="md-seg-btn ${isEgo ? "on" : ""}" role="tab" aria-selected="${isEgo ? "true" : "false"}" data-ma-action="graph-focus-ego">聚焦</button>
            <button type="button" class="md-seg-btn ${!isEgo ? "on" : ""}" role="tab" aria-selected="${!isEgo ? "true" : "false"}" data-ma-action="graph-flow">全局</button>
          </div>
          ${isEgo && crumbs.length > 1 ? `<button type="button" class="md-btn md-btn--outlined md-btn--compact mg-back-btn" data-ma-action="graph-back" title="返回上一个聚焦节点">← 返回</button>` : ""}
          ${statLabel ? `<span class="mg-stat-txt tnum">${esc(statLabel)}</span>` : ""}
        </div>
        <div class="mg-toolbar-right">
          <div class="pop-wrap mg-edge-pop-wrap">
            <button
              type="button"
              class="md-btn ${extraEdgeCount ? "md-btn--tonal" : "md-btn--outlined"} md-btn--compact mg-edge-pop-btn"
              data-ma-action="toggle-graph-edge-pop"
              aria-haspopup="menu"
              aria-expanded="${edgePopOpen ? "true" : "false"}"
              title="切换扩展关联连线"
            >连线${extraEdgeCount ? ` (${extraEdgeCount})` : ""} ▾</button>
            ${edgePopOpen ? `
              <div class="pop-menu mg-edge-pop" role="menu" aria-label="扩展连线选项">
                <button type="button" class="pop-item mg-edge-opt ${STATE.maGraphEntities ? "on" : ""}" role="menuitemcheckbox" aria-checked="${STATE.maGraphEntities ? "true" : "false"}" data-ma-action="toggle-graph-entities">
                  <span>共享实体</span>
                  <span class="mg-opt-chk">${STATE.maGraphEntities ? "✓" : ""}</span>
                </button>
                <button type="button" class="pop-item mg-edge-opt ${STATE.maGraphL1Links ? "on" : ""}" role="menuitemcheckbox" aria-checked="${STATE.maGraphL1Links ? "true" : "false"}" data-ma-action="toggle-graph-l1">
                  <span>原文锚点</span>
                  <span class="mg-opt-chk">${STATE.maGraphL1Links ? "✓" : ""}</span>
                </button>
              </div>
            ` : ""}
          </div>
          <div class="mg-zoom-group" aria-label="画布缩放控制">
            <button type="button" class="md-btn md-btn--outlined md-btn--compact mg-zoom-btn" data-ma-action="graph-zoom-out" title="缩小">−</button>
            <span id="maGraphZoomReadout" class="mg-zoom-pct mono">${STATE.maGraphZoomPct || 100}%</span>
            <button type="button" class="md-btn md-btn--outlined md-btn--compact mg-zoom-btn" data-ma-action="graph-zoom-in" title="放大">+</button>
            <button type="button" class="md-btn md-btn--outlined md-btn--compact mg-fit-btn" data-ma-action="graph-fit" title="适应画布">适应</button>
          </div>
        </div>
      </div>
      <div class="mg-stage">${stageHtml}</div>
      <div class="mg-legend" aria-label="连线图例">
        <span class="mg-leg-item"><span class="mg-leg-line is-grounded"></span>原文支撑</span>
        <span class="mg-leg-item"><span class="mg-leg-line is-episode"></span>归属情景</span>
        <span class="mg-leg-item"><span class="mg-leg-line is-supersedes"></span>决策取代</span>
        <span class="mg-leg-item"><span class="mg-leg-line is-shared"></span>共享原文</span>
        ${STATE.maGraphEntities ? `<span class="mg-leg-item"><span class="mg-leg-line is-entity"></span>共享实体</span>` : ""}
        ${STATE.maGraphL1Links ? `<span class="mg-leg-item"><span class="mg-leg-line is-l1"></span>原文锚点</span>` : ""}
      </div>
    </div>
  `;
}

function _maResolveSelectedItem(allItems, filtered) {
  if (!STATE.maSelectedKey) return null;
  const fromFiltered = filtered.find((x) => x.key === STATE.maSelectedKey);
  if (fromFiltered) return fromFiltered;
  const fromAll = allItems.find((x) => x.key === STATE.maSelectedKey);
  if (fromAll) return fromAll;
  const colonIdx = STATE.maSelectedKey.indexOf(":");
  if (colonIdx > 0) {
    const selKind = STATE.maSelectedKey.slice(0, colonIdx);
    const selId = STATE.maSelectedKey.slice(colonIdx + 1);
    const cached = STATE.maProvenanceCache[_maProvCacheKey(selKind, selId)];
    if (cached && cached.target) {
      return _maNormalizeArtifact(cached.target, selKind);
    }
  }
  return null;
}

function renderMemory() {
  _maStateInit();
  const el = document.getElementById("tab-memory");
  if (!el) return;
  const atlas = STATE.memAtlas;
  if (!atlas) {
    el.innerHTML = `<div class="ma-loading-center"><div class="empty">${STATE.maLoading ? "正在加载记忆全景…" : "正在准备记忆全景…"}</div></div>`;
    return;
  }

  const allItems = _maAllItemsFromAtlas(atlas);
  const projectProfiles = _maNormalizeProjectProfiles(atlas.project_profiles);
  const filtered = _maFilterItems(allItems);

  const byKind = {};
  let cntAgent = 0;
  let cntLocal = 0;
  allItems.forEach((it) => {
    if (!STATE.maIncludeInactive && it.inactive) return;
    byKind[it.kind] = (byKind[it.kind] || 0) + 1;
    if (it.privacy_tier === "local_only") cntLocal += 1;
    else cntAgent += 1;
  });

  let cur = STATE.maReverseRawId ? null : _maResolveSelectedItem(allItems, filtered);
  const waitingExplicitTarget = Boolean(
    !STATE.maReverseRawId
    && !cur
    && STATE.maExplicitSelection
    && STATE.maSelectedKey
    && STATE.maProvenanceLoading,
  );
  if (!STATE.maReverseRawId && !cur && !waitingExplicitTarget) {
    const first = filtered[0] || null;
    STATE.maSelectedKey = first ? first.key : null;
    STATE.memSelectedId = first ? first.id : null;
    STATE.maExplicitSelection = false;
    cur = first;
  }
  const groups = _maBuildTreeGroups(filtered, projectProfiles);
  const activeKinds = ATLAS_KIND_CATALOG.filter((k) => byKind[k.key] > 0 || STATE.maKind === k.key);

  const summary = atlas.summary || {};
  const memCnt = summary.active_memories != null
    ? Number(summary.active_memories)
    : (summary.memories_active != null
        ? Number(summary.memories_active)
        : allItems.filter((x) => x.artifact_type === "memory" && !x.inactive).length);
  const decCnt = summary.active_decisions != null
    ? Number(summary.active_decisions)
    : (summary.decisions_active != null
        ? Number(summary.decisions_active)
        : allItems.filter((x) => x.artifact_type === "decision" && !x.inactive).length);

  let rightHtml = "";
  if (STATE.maShowCompose) {
    rightHtml = _maRenderComposeDrawer();
  } else if (STATE.maReverseRawId) {
    rightHtml = _maRenderReverseRawDrawer(STATE.maReverseRawId);
  } else if (STATE.maSelectedEpisodeNode) {
    rightHtml = _maRenderEpisodeDrawer(STATE.maSelectedEpisodeNode);
  } else if (cur) {
    rightHtml = _maRenderArtifactDrawer(cur);
  } else if (waitingExplicitTarget) {
    rightHtml = `
      <div class="detail-head">
        <div class="ma-detail-head-main">
          <div class="ma-detail-title-row">
            ${STATE.maHistory.length ? `<button type="button" class="md-btn md-btn--outlined md-btn--compact" data-ma-action="nav-back">← 返回</button>` : ""}
            <span class="ma-detail-title">正在加载关联条目…</span>
          </div>
        </div>
      </div>
      <div class="detail-scroll ma-detail-scroll">
        <div class="ma-detail-inner"><div class="ma-loading-box">正在加载该条目的详情与原文溯源…</div></div>
      </div>
    `;
  } else {
    rightHtml = `
      <div class="detail-scroll ma-detail-scroll">
        <div class="empty md-surface-card ma-empty-detail">
          <strong>记忆全景 · 所有长期记忆与原文关系</strong>
          在「今天」或连接器中沉淀的记忆会自动汇聚在这里，点击左侧任意条目即可追溯其完整情景与 ±1 问答原文。
          <div class="ma-empty-acts">
            <button type="button" class="md-btn md-btn--tonal md-btn--compact" data-ma-action="open-compose">+ 新建记忆</button>
            <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-ma-action="goto-today">返回今天 →</button>
          </div>
        </div>
      </div>
    `;
  }

  const activeTotal = memCnt + decCnt;
  const activeFilterTags = [];
  if (STATE.maKind && STATE.maKind !== "all") {
    const km = ATLAS_KIND_MAP[STATE.maKind];
    activeFilterTags.push({ key: "kind", label: (km && km.label) || STATE.maKind });
  }
  if (STATE.maPrivacy === "agent") {
    activeFilterTags.push({ key: "privacy", label: "Agent 可见" });
  } else if (STATE.maPrivacy === "local_only") {
    activeFilterTags.push({ key: "privacy", label: "仅本机" });
  }
  if (STATE.maRedactPreview) {
    activeFilterTags.push({ key: "redact", label: "Agent 脱敏视角" });
  }
  if (STATE.maIncludeInactive) {
    activeFilterTags.push({ key: "inactive", label: "含已停用/已取代" });
  }
  const activeFilterCount = activeFilterTags.length;
  const filterOpen = Boolean(STATE.maFilterPopoverOpen);

  const html = `
    <div class="ma-shell">
      <header class="ma-topbar">
        <div class="ma-topbar-row">
          <div class="ma-title-group">
            <h1 class="ma-page-title">记忆全景</h1>
            <span class="ma-title-count">· ${fmtNum(activeTotal)} 条生效</span>
          </div>
          <div class="ma-topbar-right">
            <div class="md-seg" role="tablist" aria-label="视图模式">
              <button type="button" class="md-seg-btn ${STATE.maViewMode !== "graph" ? "on" : ""}" role="tab" aria-selected="${STATE.maViewMode !== "graph" ? "true" : "false"}" data-ma-action="set-view-mode" data-value="tree">目录树</button>
              <button type="button" class="md-seg-btn ${STATE.maViewMode === "graph" ? "on" : ""}" role="tab" aria-selected="${STATE.maViewMode === "graph" ? "true" : "false"}" data-ma-action="set-view-mode" data-value="graph">溯源图</button>
            </div>
            <button type="button" class="md-btn ${STATE.maShowCompose ? "md-btn--tonal" : "md-btn--filled"} md-btn--compact" data-ma-action="toggle-compose" aria-pressed="${STATE.maShowCompose ? "true" : "false"}">+ 新建</button>
          </div>
        </div>

        <div class="ma-toolbar-row">
          <input id="maSearchInput" class="ma-search-input" type="search" value="${esc(STATE.maQuery || "")}" placeholder="搜索记忆、项目或标签…" aria-label="搜索记忆" />

          ${STATE.maViewMode !== "graph" ? `
            <div class="md-seg" aria-label="分组维度">
              <button type="button" class="md-seg-btn ${STATE.maGroupBy === "project" ? "on" : ""}" data-ma-action="set-groupby" data-value="project">按项目</button>
              <button type="button" class="md-seg-btn ${STATE.maGroupBy === "kind" ? "on" : ""}" data-ma-action="set-groupby" data-value="kind">按类型</button>
              <button type="button" class="md-seg-btn ${STATE.maGroupBy === "source" ? "on" : ""}" data-ma-action="set-groupby" data-value="source">按来源</button>
            </div>
          ` : ""}

          ${activeFilterCount ? `
            <div class="ma-active-filters" aria-label="已启用筛选">
              ${activeFilterTags.map((ft) => `
                <button type="button" class="ma-active-chip" data-ma-action="clear-filter" data-filter="${esc(ft.key)}" title="移除该筛选">
                  <span>${esc(ft.label)}</span>
                  <span aria-hidden="true">×</span>
                </button>
              `).join("")}
            </div>
          ` : ""}

          <div class="pop-wrap ma-filter-wrap">
            <button
              type="button"
              class="md-btn ${activeFilterCount || filterOpen ? "md-btn--tonal" : "md-btn--outlined"} md-btn--compact ma-filter-btn"
              data-ma-action="toggle-filter-popover"
              aria-haspopup="dialog"
              aria-expanded="${filterOpen ? "true" : "false"}"
            >筛选${activeFilterCount ? ` · ${activeFilterCount}` : ""} ▾</button>
            ${filterOpen ? `
              <div class="pop-menu ma-filter-pop" role="dialog" aria-label="筛选与显示选项">
                ${activeKinds.length ? `
                  <div class="ma-pop-sec">
                    <div class="ma-pop-lbl">类型</div>
                    <div class="md-chip-row">
                      <button type="button" class="md-chip ma-filter-pill ${STATE.maKind === "all" ? "on" : ""}" data-ma-action="set-kind" data-value="all">全部类型</button>
                      ${activeKinds.map((t) => `
                        <button type="button" class="md-chip ma-filter-pill ${STATE.maKind === t.key ? "on" : ""}" data-ma-action="set-kind" data-value="${esc(t.key)}">
                          <span>${esc(t.label)}</span>
                          <span class="ma-filter-cnt">${byKind[t.key] || 0}</span>
                        </button>
                      `).join("")}
                    </div>
                  </div>
                ` : ""}
                <div class="ma-pop-sec">
                  <div class="ma-pop-lbl">可见范围</div>
                  <div class="md-seg ma-pop-seg" aria-label="隐私边界">
                    <button type="button" class="md-seg-btn ${STATE.maPrivacy === "all" ? "on" : ""}" data-ma-action="set-privacy" data-value="all">全部 ${cntAgent + cntLocal}</button>
                    <button type="button" class="md-seg-btn ${STATE.maPrivacy === "agent" ? "on" : ""}" data-ma-action="set-privacy" data-value="agent">Agent 可见 ${cntAgent}</button>
                    <button type="button" class="md-seg-btn ${STATE.maPrivacy === "local_only" ? "on" : ""}" data-ma-action="set-privacy" data-value="local_only">仅本机 ${cntLocal}</button>
                  </div>
                </div>
                <div class="ma-pop-sec">
                  <div class="ma-pop-lbl">视角与状态</div>
                  <div class="ma-pop-row">
                    <span>Agent 脱敏视角</span>
                    <button type="button" class="md-switch ${STATE.maRedactPreview ? "on" : ""}" role="switch" aria-checked="${STATE.maRedactPreview ? "true" : "false"}" aria-label="Agent 脱敏视角" data-ma-action="toggle-redact"></button>
                  </div>
                  <div class="ma-pop-row">
                    <button type="button" class="md-chip ${STATE.maIncludeInactive ? "on" : ""}" data-ma-action="toggle-inactive" aria-pressed="${STATE.maIncludeInactive ? "true" : "false"}">
                      ${STATE.maIncludeInactive ? "✓ 含已停用/已取代" : "含已停用/已取代"}
                    </button>
                  </div>
                </div>
                <div class="ma-pop-foot">
                  <div class="ma-pop-foot-left">
                    ${STATE.maViewMode !== "graph" ? `
                      <button type="button" class="md-btn md-btn--text md-btn--compact" data-ma-action="expand-all">展开全部</button>
                      <button type="button" class="md-btn md-btn--text md-btn--compact" data-ma-action="collapse-all">全部折叠</button>
                    ` : ""}
                  </div>
                  ${activeFilterCount ? `<button type="button" class="md-btn md-btn--text md-btn--compact" data-ma-action="reset-filters">重置筛选</button>` : ""}
                </div>
              </div>
            ` : ""}
          </div>
        </div>
      </header>

      ${STATE.maViewMode === "graph" ? "" : _maRenderUserProfileStrip(atlas.user_profile)}

      <div class="ma-body ${STATE.maViewMode === "graph" ? "is-graph" : ""}">
        ${STATE.maViewMode === "graph"
          ? _maRenderGraphPane()
          : `<div class="ma-tree-col"><div class="ma-tree-scroll">
               ${_maRenderTree(groups, STATE.maSelectedKey, filtered.length)}
               ${atlas.pagination && atlas.pagination.has_more ? `
                 <div class="ma-load-more-bar">
                   <span class="ma-load-more-meta">已加载 ${fmtNum(allItems.length)} / ${fmtNum(atlas.pagination.total || allItems.length)} 条记忆与决策</span>
                   <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-ma-action="load-more-atlas" ${STATE.maLoadingMore ? "disabled" : ""}>
                     ${STATE.maLoadingMore ? "加载中…" : "加载更多记忆"}
                   </button>
                 </div>
               ` : ""}
             </div></div>`}
        <div class="detail-col ma-detail-col">${rightHtml}</div>
      </div>
    </div>
  `;

  if (typeof patchInnerHtmlPreservingState === "function") {
    patchInnerHtmlPreservingState(el, html);
  } else {
    el.innerHTML = html;
  }
  _maBindEvents(el);
  _maMountGraphCanvas();
}

function _maCaptureComposeDraft() {
  const titleEl = document.getElementById("ma_new_title");
  if (!titleEl) return;
  STATE.maComposeDraft = {
    title: titleEl.value || "",
    body: document.getElementById("ma_new_body")?.value || "",
    scope: document.getElementById("ma_new_scope")?.value || "global",
    project: document.getElementById("ma_new_proj")?.value ?? (STATE.project || ""),
    privacy_tier: document.getElementById("ma_new_priv")?.value || "shareable",
    tags: document.getElementById("ma_new_tags")?.value || "",
  };
}

function _maSelectItem(kind, id, opts) {
  if (!id) return;
  const fromTree = Boolean(opts && opts.fromTree);
  const pushHist = !(opts && opts.skipHistory) && !fromTree;
  if (fromTree) {
    STATE.maHistory = [];
  } else if (pushHist) {
    if (STATE.maReverseRawId) {
      STATE.maHistory.push({ kind: "raw", id: STATE.maReverseRawId });
    } else if (STATE.maSelectedKey) {
      const [prevK, prevId] = STATE.maSelectedKey.split(":");
      if (prevId && (prevK !== kind || prevId !== id)) {
        STATE.maHistory.push({ kind: prevK, id: prevId });
      }
    }
    if (STATE.maHistory.length > 20) STATE.maHistory.shift();
  }
  STATE.maReverseRawId = null;
  STATE.maSelectedEpisodeNode = null;
  STATE.maShowCompose = false;
  STATE.maEditingId = null;
  STATE.maMoreMenuOpen = false;
  STATE.maSelectedKey = `${kind}:${id}`;
  STATE.memSelectedId = id;
  STATE.maExplicitSelection = true;
  const cacheKey = _maProvCacheKey(kind, id);
  if (!STATE.maProvenanceCache[cacheKey]) {
    STATE.maProvenanceLoading = true;
  }
  renderMemory();
  loadMemoryProvenance(kind, id);
}

async function _maSaveStudioEdit(id, artifactType) {
  const title = (document.getElementById("ma_ed_title")?.value || "").trim();
  const body = (document.getElementById("ma_ed_body")?.value || "").trim();
  const scope = document.getElementById("ma_ed_scope")?.value || "global";
  const project = (document.getElementById("ma_ed_proj")?.value || "").trim();
  const privacyTier = document.getElementById("ma_ed_priv")?.value || "shareable";
  const kind = document.getElementById("ma_ed_kind")?.value;
  const tagsRaw = document.getElementById("ma_ed_tags")?.value || "";
  if (!title || !body) {
    showToast("标题和正文不能为空");
    return;
  }

  // Strictly preserve REC-100 partial-update semantics: only send scope/project if actually changed
  const allItems = _maAllItemsFromAtlas(STATE.memAtlas);
  const orig = allItems.find((x) => x.id === id && x.artifact_type === artifactType) || null;
  const origScope = orig ? orig.scope : null;
  const origProj = orig ? orig.project : "";

  const payload = {
    artifact_type: artifactType,
    target_id: id,
    title,
    body,
    privacy_tier: privacyTier,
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
    payload.tags = tagsRaw.split(/[,，\s]+/).map((s) => s.replace(/^#/, "").trim()).filter(Boolean);
  }

  STATE.maBusyAction = "save";
  renderMemory();
  try {
    const res = await fetch("/api/timeline/memory/annotate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const d = await res.json().catch(() => ({}));
    if (!res.ok) {
      showToast(d.detail || "保存失败");
      return;
    }
    STATE.maEditingId = null;
    STATE.maProvenanceCache = {};
    if (d.id && d.id !== id && artifactType === "decision") {
      STATE.maSelectedKey = `decision:${d.id}`;
      STATE.memSelectedId = d.id;
    }
    showToast(d.superseded_from ? "已保存新版决策并保留取代链" : "已保存修改并同步至 Agent 记忆");
    await loadMemoryLibrary({ silent: true });
    if (typeof loadTimeline === "function") loadTimeline();
  } finally {
    STATE.maBusyAction = "";
    renderMemory();
  }
}

async function _maCreateStudioItem() {
  const title = (document.getElementById("ma_new_title")?.value || "").trim();
  const body = (document.getElementById("ma_new_body")?.value || "").trim();
  const scope = document.getElementById("ma_new_scope")?.value || "global";
  const project = (document.getElementById("ma_new_proj")?.value || "").trim();
  const privacyTier = document.getElementById("ma_new_priv")?.value || "shareable";
  const tagsRaw = document.getElementById("ma_new_tags")?.value || "";
  if (!title || !body) {
    showToast("请填写标题和详细内容");
    return;
  }
  const targetType = STATE.maComposeType || "preference";
  STATE.maBusyAction = "create";
  renderMemory();
  try {
    const res = await fetch("/api/timeline/memory/create", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        target_type: targetType,
        title,
        body,
        scope,
        project: scope === "global" ? null : (project || null),
        privacy_tier: privacyTier,
        tags: tagsRaw.split(/[,，\s]+/).map((s) => s.replace(/^#/, "").trim()).filter(Boolean),
      }),
    });
    const d = await res.json().catch(() => ({}));
    if (!res.ok) {
      showToast(d.detail || "创建失败");
      return;
    }
    STATE.maShowCompose = false;
    STATE.maComposeDraft = null;
    STATE.maProvenanceCache = {};
    if (d.id) {
      const createdKind = targetType === "decision" ? "decision" : "memory";
      STATE.maSelectedKey = `${createdKind}:${d.id}`;
      STATE.memSelectedId = d.id;
    }
    showToast("已写入长期记忆并即时生效");
    await loadMemoryLibrary({ silent: true });
    if (typeof loadTimeline === "function") loadTimeline();
  } finally {
    STATE.maBusyAction = "";
    renderMemory();
  }
}

async function _maTogglePrivacy(id, artifactType, currentTier) {
  const nextTier = currentTier === "shareable" ? "local_only" : "shareable";
  const res = await fetch("/api/timeline/memory/annotate", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ artifact_type: artifactType, target_id: id, privacy_tier: nextTier }),
  });
  if (!res.ok) {
    showToast("切换隐私边界失败");
    return;
  }
  STATE.maProvenanceCache = {};
  showToast(nextTier === "shareable" ? "已放行给 Agent 生效" : "已切为仅本机私密");
  await loadMemoryLibrary({ silent: true });
  if (typeof loadTimeline === "function") loadTimeline();
}

async function _maSubmitFeedback(id, artifactType, verdict, note) {
  const res = await fetch("/api/timeline/memory/feedback", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      artifact_type: artifactType,
      target_id: id,
      verdict,
      note: note || "",
      apply_action: true,
    }),
  });
  if (!res.ok) {
    showToast("提交反馈失败");
    return;
  }
  STATE.maProvenanceCache = {};
  const labels = {
    accurate: "已核验准确 · 标记为本人核验",
    over_extrapolated: "已标记不准确 · 暂停向 Agent 注入",
    stale: "已标记过时 · 已退出生效范围",
    noise: "已归档为噪点",
  };
  showToast(labels[verdict] || "已保存反馈");
  await loadMemoryLibrary({ silent: true });
  if (typeof loadTimeline === "function") loadTimeline();
}

async function _maRestoreItem(id, artifactType) {
  const res = await fetch("/api/timeline/memory/restore", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ artifact_type: artifactType, target_id: id }),
  });
  if (!res.ok) {
    showToast("恢复失败");
    return;
  }
  STATE.maProvenanceCache = {};
  showToast("已恢复生效");
  await loadMemoryLibrary({ silent: true });
  if (typeof loadTimeline === "function") loadTimeline();
}

async function _maLoadRawFullText(rawId) {
  if (!rawId || STATE.maRedactPreview || STATE.maFullTextLoading[rawId]) return;
  STATE.maFullTextLoading[rawId] = true;
  renderMemory();
  try {
    const res = await fetch(`/api/channels/source/event/${encodeURIComponent(rawId)}/full`);
    const data = await res.json().catch(() => ({}));
    if (STATE.maRedactPreview) return;
    if (res.ok && data && typeof data.text === "string") {
      STATE.maFullTextCache[rawId] = data.text;
      if (!STATE.maExpandedExcerpts) STATE.maExpandedExcerpts = {};
      STATE.maExpandedExcerpts[rawId] = true;
    } else {
      showToast("未能读取完整原文");
    }
  } catch (_) {
    showToast("读取完整原文失败");
  } finally {
    delete STATE.maFullTextLoading[rawId];
    renderMemory();
  }
}

function _maBindEvents(host) {
  if (!host || host.dataset.maBound === "1") return;
  host.dataset.maBound = "1";

  host.addEventListener("click", (ev) => {
    const btn = ev.target && ev.target.closest ? ev.target.closest("[data-ma-action]") : null;
    if (!btn) {
      if ((STATE.maFilterPopoverOpen || STATE.maMoreMenuOpen || STATE.maGraphEdgePopOpen) && !(ev.target && ev.target.closest && ev.target.closest(".pop-wrap"))) {
        STATE.maFilterPopoverOpen = false;
        STATE.maMoreMenuOpen = false;
        STATE.maGraphEdgePopOpen = false;
        renderMemory();
      }
      return;
    }
    const act = btn.dataset.maAction || "";

    if (act === "toggle-profile") {
      STATE.maProfileOpen = !STATE.maProfileOpen;
      STATE.maProfileCollapsed = !STATE.maProfileOpen;
      renderMemory();
    } else if (act === "toggle-filter-popover") {
      STATE.maFilterPopoverOpen = !STATE.maFilterPopoverOpen;
      STATE.maMoreMenuOpen = false;
      STATE.maGraphEdgePopOpen = false;
      renderMemory();
    } else if (act === "toggle-more-menu") {
      STATE.maMoreMenuOpen = !STATE.maMoreMenuOpen;
      STATE.maFilterPopoverOpen = false;
      STATE.maGraphEdgePopOpen = false;
      renderMemory();
    } else if (act === "toggle-graph-edge-pop") {
      STATE.maGraphEdgePopOpen = !STATE.maGraphEdgePopOpen;
      STATE.maFilterPopoverOpen = false;
      STATE.maMoreMenuOpen = false;
      renderMemory();
    } else if (act === "clear-filter") {
      const fk = btn.dataset.filter || "";
      if (fk === "kind") {
        STATE.maKind = "all";
        STATE.maGroupVisibleLimits = {};
        renderMemory();
        if (STATE.maViewMode === "graph") loadMemoryGraph();
      } else if (fk === "privacy") {
        STATE.maPrivacy = "all";
        STATE.maProvenanceCache = {};
        STATE.maGraphData = null;
        loadMemoryLibrary({ silent: true });
      } else if (fk === "redact") {
        STATE.maRedactPreview = false;
        STATE.maProvenanceCache = {};
        STATE.maFullTextCache = {};
        STATE.maGraphData = null;
        loadMemoryLibrary({ silent: true });
      } else if (fk === "inactive") {
        STATE.maIncludeInactive = false;
        STATE.maProvenanceCache = {};
        loadMemoryLibrary({ silent: true });
      }
    } else if (act === "reset-filters") {
      STATE.maKind = "all";
      STATE.maPrivacy = "all";
      STATE.maRedactPreview = false;
      STATE.maIncludeInactive = false;
      STATE.maFilterPopoverOpen = false;
      STATE.maProvenanceCache = {};
      STATE.maFullTextCache = {};
      STATE.maGraphData = null;
      loadMemoryLibrary({ silent: true });
    } else if (act === "set-view-mode") {
      const nextMode = btn.dataset.value === "graph" ? "graph" : "tree";
      if (STATE.maViewMode !== nextMode) {
        STATE.maViewMode = nextMode;
        STATE.maFilterPopoverOpen = false;
        STATE.maMoreMenuOpen = false;
        STATE.maGraphEdgePopOpen = false;
        if (nextMode === "tree") {
          STATE.maSelectedEpisodeNode = null;
        } else {
          _maApplyPreferredGraphFocus();
        }
        _maSyncFocusHash();
        renderMemory();
        if (nextMode === "graph") {
          loadMemoryGraph();
        }
      }
    } else if (act === "open-graph-ego") {
      ev.stopPropagation();
      STATE.maFilterPopoverOpen = false;
      STATE.maMoreMenuOpen = false;
      STATE.maGraphEdgePopOpen = false;
      _maOpenGraphEgo(btn.dataset.id || "", btn.dataset.kind || "", btn.dataset.label || "");
    } else if (act === "graph-focus-ego") {
      STATE.maViewMode = "graph";
      STATE.maGraphPinnedGlobal = false;
      STATE.maGraphEdgePopOpen = false;
      const focused = _maApplyPreferredGraphFocus();
      _maSyncFocusHash();
      renderMemory();
      if (focused) {
        loadMemoryGraph();
      } else if (typeof showToast === "function") {
        showToast("暂无可聚焦的记忆节点");
      }
    } else if (act === "graph-flow") {
      STATE.maViewMode = "graph";
      STATE.maGraphPinnedGlobal = true;
      STATE.maGraphMode = "flow";
      STATE.maGraphFocusId = null;
      STATE.maGraphBreadcrumbs = [];
      STATE.maGraphEdgePopOpen = false;
      STATE.maSelectedEpisodeNode = null;
      _maGraphSavedTransform = null;
      _maGraphMountKey = "";
      _maSyncFocusHash();
      renderMemory();
      loadMemoryGraph();
    } else if (act === "graph-back") {
      if (STATE.maGraphBreadcrumbs.length > 1) {
        STATE.maGraphBreadcrumbs = STATE.maGraphBreadcrumbs.slice(0, -1);
        const prev = STATE.maGraphBreadcrumbs[STATE.maGraphBreadcrumbs.length - 1];
        _maOpenGraphEgo(prev.id, prev.kind, prev.label, { fromBreadcrumb: true });
      }
    } else if (act === "graph-crumb") {
      const idx = Number(btn.dataset.index);
      if (Number.isInteger(idx) && idx >= 0 && idx < STATE.maGraphBreadcrumbs.length) {
        STATE.maGraphBreadcrumbs = STATE.maGraphBreadcrumbs.slice(0, idx + 1);
        const target = STATE.maGraphBreadcrumbs[idx];
        _maOpenGraphEgo(target.id, target.kind, target.label, { fromBreadcrumb: true });
      }
    } else if (act === "toggle-graph-entities") {
      STATE.maGraphEntities = !STATE.maGraphEntities;
      renderMemory();
      loadMemoryGraph();
    } else if (act === "toggle-graph-l1") {
      STATE.maGraphL1Links = !STATE.maGraphL1Links;
      renderMemory();
      loadMemoryGraph();
    } else if (act === "graph-zoom-in") {
      if (_maGraphController) _maGraphController.zoomBy(1.18);
    } else if (act === "graph-zoom-out") {
      if (_maGraphController) _maGraphController.zoomBy(0.84);
    } else if (act === "graph-fit") {
      if (_maGraphController) _maGraphController.fitToView();
    } else if (act === "graph-reset-filters") {
      STATE.maKind = "all";
      STATE.maQuery = "";
      STATE.maPrivacy = "all";
      STATE.maRedactPreview = false;
      STATE.maGraphPinnedGlobal = false;
      STATE.maGraphMode = "ego";
      STATE.maGraphFocusId = null;
      STATE.maGraphBreadcrumbs = [];
      STATE.maGraphEdgePopOpen = false;
      STATE.maSelectedEpisodeNode = null;
      _maSyncFocusHash();
      loadMemoryLibrary({ silent: true });
    } else if (act === "set-groupby") {
      STATE.maGroupBy = btn.dataset.value || "project";
      STATE.maCollapsedGroups = {};
      STATE.maGroupVisibleLimits = {};
      renderMemory();
    } else if (act === "show-more-group") {
      const bid = btn.dataset.bucketId || "";
      if (bid) {
        const curLim = Number((STATE.maGroupVisibleLimits || {})[bid] || MA_GROUP_BATCH_SIZE);
        STATE.maGroupVisibleLimits = {
          ...(STATE.maGroupVisibleLimits || {}),
          [bid]: curLim + MA_GROUP_BATCH_SIZE,
        };
        renderMemory();
      }
    } else if (act === "load-more-atlas") {
      loadMoreMemoryAtlas();
    } else if (act === "set-privacy") {
      STATE.maPrivacy = btn.dataset.value || "all";
      STATE.maExplicitSelection = false;
      STATE.maSelectedEpisodeNode = null;
      STATE.maProvenanceCache = {};
      STATE.maFullTextCache = {};
      STATE.maFullTextLoading = {};
      STATE.maGraphData = null;
      STATE.maGraphError = "";
      _maGraphSavedTransform = null;
      _maGraphMountKey = "";
      if (STATE.maViewMode === "graph") {
        STATE.maGraphLoading = true;
        renderMemory();
      }
      loadMemoryLibrary({ silent: true });
    } else if (act === "toggle-redact") {
      STATE.maRedactPreview = !STATE.maRedactPreview;
      if (STATE.maRedactPreview && STATE.maPrivacy === "local_only") {
        STATE.maPrivacy = "agent";
      }
      STATE.maExplicitSelection = false;
      STATE.maSelectedEpisodeNode = null;
      STATE.maProvenanceCache = {};
      STATE.maFullTextCache = {};
      STATE.maFullTextLoading = {};
      STATE.maGraphData = null;
      STATE.maGraphError = "";
      _maGraphSavedTransform = null;
      _maGraphMountKey = "";
      if (STATE.maViewMode === "graph") {
        STATE.maGraphLoading = true;
        renderMemory();
      }
      loadMemoryLibrary({ silent: true });
    } else if (act === "toggle-inactive") {
      STATE.maIncludeInactive = !STATE.maIncludeInactive;
      STATE.maProvenanceCache = {};
      loadMemoryLibrary({ silent: true });
    } else if (act === "set-kind") {
      STATE.maKind = btn.dataset.value || "all";
      STATE.maGroupVisibleLimits = {};
      if (STATE.maViewMode === "graph" && !STATE.maGraphPinnedGlobal) {
        const vis = _maFilterItems(_maAllItemsFromAtlas(STATE.memAtlas));
        if (!STATE.maGraphFocusId || !vis.some((x) => x.id === STATE.maGraphFocusId)) {
          _maApplyPreferredGraphFocus();
          _maSyncFocusHash();
        }
      }
      renderMemory();
      if (STATE.maViewMode === "graph") loadMemoryGraph();
    } else if (act === "expand-all") {
      STATE.maCollapsedGroups = {};
      renderMemory();
    } else if (act === "collapse-all") {
      const allItems = _maFilterItems(_maAllItemsFromAtlas(STATE.memAtlas));
      const profiles = _maNormalizeProjectProfiles((STATE.memAtlas || {}).project_profiles);
      const groups = _maBuildTreeGroups(allItems, profiles);
      const next = {};
      groups.forEach((g) => { next[g.id] = true; });
      STATE.maCollapsedGroups = next;
      renderMemory();
    } else if (act === "toggle-group") {
      const gid = btn.dataset.group || "";
      if (gid) {
        STATE.maCollapsedGroups[gid] = !STATE.maCollapsedGroups[gid];
        renderMemory();
      }
    } else if (act === "select-item") {
      _maSelectItem(btn.dataset.kind || "memory", btn.dataset.id || "", { fromTree: btn.dataset.fromTree === "1" });
    } else if (act === "inspect-raw") {
      const rid = btn.dataset.rawId || "";
      if (rid) {
        if (STATE.maSelectedKey) {
          const [pk, pid] = STATE.maSelectedKey.split(":");
          if (pid) STATE.maHistory.push({ kind: pk, id: pid });
        }
        STATE.maSelectedEpisodeNode = null;
        STATE.maReverseRawId = rid;
        STATE.maShowCompose = false;
        STATE.maEditingId = null;
        renderMemory();
        loadMemoryProvenance("raw", rid);
      }
    } else if (act === "nav-back") {
      STATE.maSelectedEpisodeNode = null;
      const prev = STATE.maHistory.pop();
      if (prev && prev.kind === "raw") {
        STATE.maReverseRawId = prev.id;
        renderMemory();
        loadMemoryProvenance("raw", prev.id);
      } else if (prev && prev.id) {
        _maSelectItem(prev.kind || "memory", prev.id, { skipHistory: true });
      } else {
        STATE.maReverseRawId = null;
        renderMemory();
      }
    } else if (act === "toggle-window") {
      const rid = btn.dataset.rawId || "";
      if (rid) {
        STATE.maExpandedWindows[rid] = !STATE.maExpandedWindows[rid];
        renderMemory();
      }
    } else if (act === "toggle-excerpt") {
      const rid = btn.dataset.rawId || "";
      if (rid) {
        if (!STATE.maExpandedExcerpts) STATE.maExpandedExcerpts = {};
        STATE.maExpandedExcerpts[rid] = !STATE.maExpandedExcerpts[rid];
        renderMemory();
      }
    } else if (act === "toggle-all-evidence") {
      const iid = btn.dataset.itemId || "";
      if (iid) {
        if (!STATE.maShowAllEvidence) STATE.maShowAllEvidence = {};
        STATE.maShowAllEvidence[iid] = !STATE.maShowAllEvidence[iid];
        renderMemory();
      }
    } else if (act === "load-raw-full") {
      _maLoadRawFullText(btn.dataset.rawId || "");
    } else if (act === "toggle-compose") {
      STATE.maShowCompose = !STATE.maShowCompose;
      STATE.maEditingId = null;
      STATE.maReverseRawId = null;
      STATE.maSelectedEpisodeNode = null;
      if (!STATE.maShowCompose) STATE.maComposeDraft = null;
      renderMemory();
    } else if (act === "open-compose") {
      STATE.maShowCompose = true;
      STATE.maEditingId = null;
      STATE.maReverseRawId = null;
      STATE.maSelectedEpisodeNode = null;
      renderMemory();
    } else if (act === "close-compose") {
      STATE.maShowCompose = false;
      STATE.maComposeDraft = null;
      renderMemory();
    } else if (act === "set-compose-type") {
      _maCaptureComposeDraft();
      STATE.maComposeType = btn.dataset.value || "preference";
      renderMemory();
    } else if (act === "create-submit") {
      _maCreateStudioItem();
    } else if (act === "toggle-edit") {
      const id = btn.dataset.id || "";
      STATE.maMoreMenuOpen = false;
      STATE.maEditingId = STATE.maEditingId === id ? null : id;
      renderMemory();
    } else if (act === "cancel-edit") {
      STATE.maEditingId = null;
      renderMemory();
    } else if (act === "save-edit") {
      _maSaveStudioEdit(btn.dataset.id || "", btn.dataset.kind || "memory");
    } else if (act === "toggle-privacy") {
      _maTogglePrivacy(btn.dataset.id || "", btn.dataset.kind || "memory", btn.dataset.tier || "local_only");
    } else if (act === "verify-accurate") {
      STATE.maMoreMenuOpen = false;
      _maSubmitFeedback(btn.dataset.id || "", btn.dataset.kind || "memory", "accurate", "");
    } else if (act === "archive-item") {
      STATE.maMoreMenuOpen = false;
      _maSubmitFeedback(btn.dataset.id || "", btn.dataset.kind || "memory", "noise", "");
    } else if (act === "restore-item") {
      STATE.maMoreMenuOpen = false;
      _maRestoreItem(btn.dataset.id || "", btn.dataset.kind || "memory");
    } else if (act === "feedback-submit") {
      const note = (document.getElementById("ma_fb_note")?.value || "").trim();
      _maSubmitFeedback(btn.dataset.id || "", btn.dataset.kind || "memory", btn.dataset.verdict || "annotated", note);
    } else if (act === "copy-artifact") {
      STATE.maMoreMenuOpen = false;
      renderMemory();
      const id = btn.dataset.id || "";
      const kind = btn.dataset.kind || "memory";
      const allItems = _maAllItemsFromAtlas(STATE.memAtlas);
      let cur = allItems.find((x) => x.id === id && x.artifact_type === kind);
      if (!cur) {
        const cached = STATE.maProvenanceCache[_maProvCacheKey(kind, id)];
        if (cached && cached.target) cur = _maNormalizeArtifact(cached.target, kind);
      }
      if (cur && typeof copyTextVal === "function") {
        copyTextVal(`[${cur.kind_label}] ${cur.title}\n\n${cur.body || ""}`, "已复制记忆内容到剪贴板");
      }
    } else if (act === "open-profiles") {
      if (typeof switchTab === "function") switchTab("profiles");
    } else if (act === "goto-today") {
      if (typeof switchTab === "function") switchTab("today");
    } else if (act === "open-debug-fidelity") {
      if (typeof switchTab === "function") {
        switchTab("debug");
        if (typeof setDebugSub === "function") setDebugSub("memory");
      }
    }
  });

  host.addEventListener("input", (ev) => {
    const t = ev.target;
    if (!t) return;
    if (t.id === "maSearchInput") {
      STATE.maQuery = t.value || "";
      STATE.maGroupVisibleLimits = {};
      renderMemory();
      clearTimeout(_maSearchTimer);
      _maSearchTimer = setTimeout(() => {
        loadMemoryLibrary({ silent: true });
      }, 220);
    } else if (t.dataset && t.dataset.maDraft) {
      _maCaptureComposeDraft();
    }
  });

  host.addEventListener("change", (ev) => {
    const t = ev.target;
    if (!t) return;
    if (t.dataset && t.dataset.maChange === "toggle-inactive") {
      STATE.maIncludeInactive = Boolean(t.checked);
      STATE.maProvenanceCache = {};
      loadMemoryLibrary({ silent: true });
    } else if (t.dataset && t.dataset.maDraft) {
      _maCaptureComposeDraft();
    }
  });

  host.addEventListener("keydown", (ev) => {
    const leaf = ev.target && ev.target.closest ? ev.target.closest(".ma-leaf[role='treeitem']") : null;
    if (!leaf) return;
    if (ev.key === "Enter" || ev.key === " ") {
      ev.preventDefault();
      _maSelectItem(leaf.dataset.kind || "memory", leaf.dataset.id || "");
    } else if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
      ev.preventDefault();
      const leaves = Array.from(host.querySelectorAll(".ma-leaf[role='treeitem']"));
      const idx = leaves.indexOf(leaf);
      const next = leaves[ev.key === "ArrowDown" ? idx + 1 : idx - 1];
      if (next) next.focus();
    }
  });
}

if (typeof document !== "undefined" && !document.__rmAtlasPopCloseBound) {
  document.__rmAtlasPopCloseBound = true;
  document.addEventListener("keydown", (ev) => {
    if (ev.key !== "Escape") return;
    if (typeof STATE === "undefined" || STATE.tab !== "memory") return;
    if (STATE.maFilterPopoverOpen || STATE.maMoreMenuOpen || STATE.maGraphEdgePopOpen) {
      ev.preventDefault();
      STATE.maFilterPopoverOpen = false;
      STATE.maMoreMenuOpen = false;
      STATE.maGraphEdgePopOpen = false;
      renderMemory();
    }
  });
  document.addEventListener("click", (ev) => {
    if (typeof STATE === "undefined" || STATE.tab !== "memory") return;
    if (!(STATE.maFilterPopoverOpen || STATE.maMoreMenuOpen || STATE.maGraphEdgePopOpen)) return;
    const t = ev.target;
    if (t && typeof t.closest === "function" && t.closest(".pop-wrap")) return;
    STATE.maFilterPopoverOpen = false;
    STATE.maMoreMenuOpen = false;
    STATE.maGraphEdgePopOpen = false;
    renderMemory();
  });
}

const loadMemoryAtlas = loadMemoryLibrary;
const renderMemoryAtlas = renderMemory;
