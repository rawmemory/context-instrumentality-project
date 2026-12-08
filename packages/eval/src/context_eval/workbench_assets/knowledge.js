// ==================== Human-Facing Knowledge Visual Cards & Search Back (REC-207 / REC-209) ====================
// Zero inline event handlers, zero hardcoded hex colors, strict XSS escaping, O(1) pure-SVG rendering.

const KN_STATE = {
  loaded: false,
  loading: false,
  status: null,
  listData: null,
  candidates: [],
  privateChannels: [],
  privateChannelsLoaded: false,
  selectedCardId: null,
  cardCache: {},
  egoCache: {},
  evidenceCache: {},
  diagramView: "mindtree", // mindtree | infographic | ego
  statusFilter: "all",     // all | draft | archived
  strengthFilter: "",      // "" | strong | weak
  sourceFilter: "",        // "" | ai_chat | voice | browser | clipboard
  query: "",
  collapsedBranches: {},
  selectedItemId: null,
  selectedPeerId: null,
  inspectorMode: "guide",  // guide | evidence | evolution | markdown
  showCandidates: false,
  showSettings: false,
  confirmClearDrafts: false,
  settingsDraftPrivateEnabled: null,
  settingsDraftAllowlist: null,
  settingsDraftExtraKeywords: "",
  syncToAiDraft: false,
  noteDraft: "",
  busyAction: "",
  // User-owned Wiki Vault & Agent Trigger state
  vaultAvailable: false,
  vaultOverview: null,
  vaultCategory: "all",       // all | concept | map | connection | logs
  vaultQuery: "",
  vaultStagingTab: "vault",   // vault | raw
  vaultSelectedTargets: {},
  vaultExpandedPages: {},
  vaultShowLintDetails: false,
  vaultPathDraft: "",
  vaultTriggerModeDraft: "",
};

let _knSearchTimer = null;

function _knOpenPillar(pillar) {
  if (pillar === "knowledge") {
    if (STATE.tab !== "knowledge" && typeof switchTab === "function") {
      switchTab("knowledge");
    }
    return;
  }
  if (typeof _maStateInit === "function") _maStateInit();
  STATE.maViewMode = "tree";
  STATE.maLensExplicit = true;
  STATE.maLens = pillar === "projects" ? "projects" : "about";
  if (pillar === "about") STATE.project = "";
  if (typeof switchTab === "function") switchTab("memory");
}

function renderMemoryPillarsBarHtml(activePillar, opts) {
  const options = opts || {};
  const st = KN_STATE.status || {};
  const ov = KN_STATE.vaultOverview || null;
  const draftCnt = ov && ov.configured
    ? Number(ov.pending_vault_total || 0)
    : Number(st.draft_count || 0);
  const compact = Boolean(options.compact);
  const knSub = ov && ov.configured
    ? (draftCnt > 0 ? `${draftCnt} 篇待收录` : `${fmtNum((ov.counts && ov.counts.total) || 0)} 篇 Wiki`)
    : (draftCnt > 0 ? `${draftCnt} 待收口` : "Vault 与触发器");
  const items = [
    { key: "about", label: "关于我", sub: "我是谁与偏好" },
    { key: "knowledge", label: "知识", sub: knSub, badge: draftCnt },
    { key: "projects", label: "活跃项目", sub: "推进进度" },
  ];
  return `
    <nav class="rm-pillars-bar ${compact ? "is-compact" : ""}" aria-label="个人记忆三支柱导航">
      ${items.map((it) => `
        <button
          type="button"
          class="rm-pillar-btn ${activePillar === it.key ? "on" : ""}"
          data-pillar-jump="${esc(it.key)}"
          aria-current="${activePillar === it.key ? "page" : "false"}"
        >
          <span class="rm-pillar-title">${esc(it.label)}</span>
          ${compact ? (it.badge > 0 ? `<span class="rm-pillar-dot tnum">${fmtNum(it.badge)}</span>` : "") : `<span class="rm-pillar-sub">${esc(it.sub)}</span>`}
        </button>
      `).join("")}
    </nav>
  `;
}

async function loadKnowledgeStatusBadge() {
  try {
    const res = await fetch("/api/v1/knowledge/status");
    if (!res.ok) return;
    KN_STATE.status = await res.json();
    if (STATE.tab === "today" && typeof renderToday === "function") {
      const slot = document.getElementById("hb-pillars-host");
      if (slot) slot.innerHTML = renderMemoryPillarsBarHtml("", { compact: false });
    }
  } catch (_) {}
}

async function loadKnowledgeVaultOverview(opts) {
  const options = opts || {};
  try {
    const params = new URLSearchParams();
    const cat = KN_STATE.vaultCategory === "logs" ? "all" : (KN_STATE.vaultCategory || "all");
    params.set("category", cat);
    if (KN_STATE.vaultQuery && KN_STATE.vaultQuery.trim()) params.set("q", KN_STATE.vaultQuery.trim());
    const res = await fetch("/api/v1/knowledge/vault/overview?" + params.toString());
    if (!res.ok) return false;
    const data = await res.json();
    if (!data || typeof data.configured !== "boolean") return false;
    KN_STATE.vaultAvailable = true;
    KN_STATE.vaultOverview = data;
    if (KN_STATE.status && data.context_config) KN_STATE.status.config = data.context_config;
    if (!options.skipRender && STATE.tab === "knowledge") renderKnowledge();
    return true;
  } catch (_) {
    return false;
  }
}

async function openVaultInApp(relPath, mode) {
  try {
    const res = await fetch("/api/v1/knowledge/vault/open", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ rel_path: relPath || "", mode: mode || "obsidian" }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "打开失败");
    const lbl = mode === "reveal" ? "已在 Finder 中定位" : (mode === "default" ? "已用默认应用打开原文件" : "已在 Obsidian 打开");
    showToast(lbl);
  } catch (err) {
    showToast("打开失败：" + String((err && err.message) || err));
  }
}

async function bindOrInitVault(pathStr, isInit) {
  const clean = String(pathStr || "").trim();
  if (!clean) {
    showToast("请输入本地 Vault 目录路径（支持 GitHub / iCloud / Obsidian 目录）");
    return;
  }
  KN_STATE.busyAction = isInit ? "vault-init" : "vault-bind";
  renderKnowledge();
  try {
    const endpoint = isInit ? "/api/v1/knowledge/vault/init" : "/api/v1/knowledge/vault/config";
    const body = isInit ? { target_dir: clean } : { vault_path: clean };
    const res = await fetch(endpoint, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "配置失败");
    KN_STATE.vaultPathDraft = "";
    KN_STATE.showSettings = false;
    showToast(isInit ? "已初始化标准 Karpathy Wiki 骨架并绑定" : "已绑定你的本地 Vault 目录");
    await loadKnowledgeVaultOverview();
    loadKnowledgeStatusBadge();
  } catch (err) {
    showToast("操作失败：" + String((err && err.message) || err));
  } finally {
    KN_STATE.busyAction = "";
    renderKnowledge();
  }
}

async function stageRawCandidateToVault(opts) {
  if (KN_STATE.busyAction) return;
  const options = opts || {};
  const payload = { trigger_ingest: Boolean(options.triggerIngest) };
  if (options.voiceClusterId) payload.voice_cluster_id = options.voiceClusterId;
  else if (options.rawId) payload.raw_id = options.rawId;
  else if (options.episodeId) payload.episode_id = options.episodeId;
  else return;
  if (options.allowLocalOnly) payload.allow_local_only = true;

  KN_STATE.busyAction = options.triggerIngest ? "trigger-ingest" : "vault-stage";
  renderKnowledge();
  showToast(options.triggerIngest ? "正在投递素材并触发本机 Agent 收录编译…" : "正在将高信号 Context 投递到 Vault raw/rawmemory/…");
  try {
    const res = await fetch("/api/v1/knowledge/vault/stage", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "投递失败");
    if (options.triggerIngest && data.trigger) {
      const tr = data.trigger;
      const changed = (tr.files_added || []).length + (tr.files_modified || []).length;
      showToast(tr.ok ? `收录编译完成（${tr.runner || "Agent"}，改动 ${fmtNum(changed)} 个文件）` : (tr.summary || "Agent 执行未完成"));
    } else {
      showToast(`已投递至 ${data.staged && data.staged.rel_path ? data.staged.rel_path : "raw/rawmemory/"}`);
    }
    await loadKnowledgeVaultOverview();
  } catch (err) {
    showToast("投递失败：" + String((err && err.message) || err));
  } finally {
    KN_STATE.busyAction = "";
    renderKnowledge();
  }
}

async function runVaultAgentTrigger(action, explicitTargets) {
  if (KN_STATE.busyAction) return;
  const selected = Array.isArray(explicitTargets)
    ? explicitTargets
    : Object.keys(KN_STATE.vaultSelectedTargets || {}).filter((k) => KN_STATE.vaultSelectedTargets[k]);
  KN_STATE.busyAction = `trigger-${action}`;
  renderKnowledge();
  const labelMap = { ingest: "收录编译 (kb-ingest)", compile: "增量编译 (kb-compile)", lint: "只读质量巡检 (kb-lint)" };
  showToast(`正在调用本机 Agent 执行 ${labelMap[action] || action}…`);
  try {
    const res = await fetch("/api/v1/knowledge/vault/trigger", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        action,
        target_paths: action === "ingest" && selected.length ? selected : null,
        trigger_source: "manual",
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "触发失败");
    if (data.skipped) {
      showToast(data.reason === "daily_budget_reached" ? "今日 Agent 触发配额已用完" : "已跳过触发");
    } else if (data.ok) {
      const added = (data.files_added || []).length;
      const mod = (data.files_modified || []).length;
      KN_STATE.vaultSelectedTargets = {};
      showToast(
        action === "lint"
          ? `质量巡检完成：${data.summary || "未发现严重问题"}`
          : `${labelMap[action]} 完成（+${fmtNum(added)} / ~${fmtNum(mod)} 文件）`,
      );
    } else {
      showToast(data.summary || data.error || "本机 CLI 执行未成功");
    }
    await loadKnowledgeVaultOverview();
  } catch (err) {
    showToast("触发失败：" + String((err && err.message) || err));
  } finally {
    KN_STATE.busyAction = "";
    renderKnowledge();
  }
}

async function saveVaultTriggerAndContextSettings() {
  const pathEl = document.getElementById("knVaultCfgPath");
  const modeEl = document.getElementById("knVaultCfgMode");
  const hourEl = document.getElementById("knVaultCfgHour");
  const minEl = document.getElementById("knVaultCfgMin");
  const wkEl = document.getElementById("knVaultCfgWeekday");
  const idleMinEl = document.getElementById("knVaultCfgIdleMin");
  const runnerEl = document.getElementById("knVaultCfgRunner");
  const budgetEl = document.getElementById("knVaultCfgBudget");

  const aiChatEl = document.getElementById("knCfgAiChat");
  const voiceEl = document.getElementById("knCfgVoice");
  const browserEl = document.getElementById("knCfgBrowser");
  const privEl = document.getElementById("knCfgPrivateEnabled");
  const extraEl = document.getElementById("knCfgAllowlistExtra");

  const allowSet = new Set();
  const allowMap = new Map();
  const checkedBoxes = document.querySelectorAll("[data-kn-allowlist-title]");
  if (checkedBoxes.length) {
    checkedBoxes.forEach((box) => {
      if (box instanceof HTMLInputElement && box.checked) {
        const val = String(box.dataset.knAllowlistTitle || "").trim();
        if (val && !allowSet.has(val.toLowerCase())) {
          allowSet.add(val.toLowerCase());
          allowMap.set(val.toLowerCase(), val);
        }
      }
    });
  } else if (Array.isArray(KN_STATE.settingsDraftAllowlist)) {
    KN_STATE.settingsDraftAllowlist.forEach((raw) => {
      const val = String(raw || "").trim();
      if (val && !allowSet.has(val.toLowerCase())) {
        allowSet.add(val.toLowerCase());
        allowMap.set(val.toLowerCase(), val);
      }
    });
  }
  const extraRaw = extraEl ? String(extraEl.value || "") : String(KN_STATE.settingsDraftExtraKeywords || "");
  extraRaw
    .split(/[,，\n]+/)
    .map((s) => s.trim())
    .filter(Boolean)
    .forEach((val) => {
      if (!allowSet.has(val.toLowerCase())) {
        allowSet.add(val.toLowerCase());
        allowMap.set(val.toLowerCase(), val);
      }
    });

  const vaultPatch = {
    trigger_mode: modeEl ? String(modeEl.value || "manual") : "manual",
    schedule_hour: hourEl ? Number(hourEl.value || 23) : 23,
    schedule_minute: minEl ? Number(minEl.value || 30) : 30,
    schedule_weekday: wkEl ? Number(wkEl.value ?? 6) : 6,
    idle_min_items: idleMinEl ? Number(idleMinEl.value || 3) : 3,
    runner_mode: runnerEl ? String(runnerEl.value || "auto") : "auto",
    daily_llm_budget: budgetEl ? Number(budgetEl.value || 3) : 3,
  };
  if (pathEl && pathEl.value.trim()) {
    vaultPatch.vault_path = pathEl.value.trim();
  }
  const ctxPatch = {
    include_ai_chat: aiChatEl ? Boolean(aiChatEl.checked) : false,
    include_voice_clusters: voiceEl ? Boolean(voiceEl.checked) : true,
    include_browser_reads: browserEl ? Boolean(browserEl.checked) : true,
    local_only_channels_enabled: privEl ? Boolean(privEl.checked) : Boolean(KN_STATE.settingsDraftPrivateEnabled),
    local_only_title_allowlist: Array.from(allowMap.values()),
  };

  try {
    const [vRes, cRes] = await Promise.all([
      fetch("/api/v1/knowledge/vault/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(vaultPatch),
      }),
      fetch("/api/v1/knowledge/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(ctxPatch),
      }),
    ]);
    const vData = await vRes.json();
    if (!vRes.ok) throw new Error(vData.detail || "Vault 设置保存失败");
    if (!cRes.ok) throw new Error("Context 渠道设置保存失败");
    KN_STATE.showSettings = false;
    KN_STATE.vaultTriggerModeDraft = "";
    KN_STATE.settingsDraftPrivateEnabled = null;
    KN_STATE.settingsDraftAllowlist = null;
    KN_STATE.settingsDraftExtraKeywords = "";
    showToast("已保存 Vault 存储、定时 Trigger 与采集范围设置");
    await loadKnowledgeVaultOverview();
    loadKnowledgeStatusBadge();
  } catch (err) {
    showToast("保存失败：" + String((err && err.message) || err));
  }
}

async function loadKnowledge(opts) {
  const options = opts || {};
  if (!options.silent) KN_STATE.loading = true;
  if (STATE.tab === "knowledge") renderKnowledge();
  try {
    const [stRes, vaultOk] = await Promise.all([
      fetch("/api/v1/knowledge/status"),
      loadKnowledgeVaultOverview({ skipRender: true }),
    ]);
    if (stRes.ok) KN_STATE.status = await stRes.json();
    if (vaultOk) {
      KN_STATE.loaded = true;
      KN_STATE.loading = false;
      if (STATE.tab === "knowledge") renderKnowledge();
      return;
    }

    const params = new URLSearchParams({
      status: KN_STATE.statusFilter || "all",
      limit: "80",
    });
    if (KN_STATE.query && KN_STATE.query.trim()) params.set("q", KN_STATE.query.trim());
    if (STATE.project) params.set("project", STATE.project);
    if (KN_STATE.sourceFilter) params.set("source", KN_STATE.sourceFilter);
    if (KN_STATE.strengthFilter) params.set("strength", KN_STATE.strengthFilter);

    const listRes = await fetch("/api/v1/knowledge/search?" + params.toString());
    if (listRes.ok) KN_STATE.listData = await listRes.json();
    KN_STATE.loaded = true;
    KN_STATE.loading = false;

    const listItems = (KN_STATE.listData && KN_STATE.listData.items) || [];
    const wanted = options.selectCardId || KN_STATE.selectedCardId;
    if (wanted && listItems.some((x) => x.id === wanted)) {
      KN_STATE.selectedCardId = wanted;
    } else if (!wanted && listItems.length) {
      KN_STATE.selectedCardId = listItems[0].id;
    } else if (wanted && !KN_STATE.cardCache[wanted] && listItems.length) {
      KN_STATE.selectedCardId = listItems[0].id;
    }

    if (KN_STATE.selectedCardId) {
      await loadKnowledgeCardDetail(KN_STATE.selectedCardId, { force: Boolean(options.forceDetail) });
    } else {
      await loadKnowledgeCandidates();
      if (STATE.tab === "knowledge") renderKnowledge();
    }
  } catch (err) {
    KN_STATE.loading = false;
    if (STATE.tab === "knowledge") renderKnowledge();
    showToast("加载知识页失败：" + String((err && err.message) || err));
  }
}

async function loadKnowledgeCandidates() {
  try {
    const res = await fetch("/api/v1/knowledge/candidates?limit=24&include_drafted=false");
    if (!res.ok) return;
    const data = await res.json();
    KN_STATE.candidates = Array.isArray(data.items) ? data.items : [];
  } catch (_) {}
}

async function loadKnowledgePrivateChannels(force) {
  if (KN_STATE.privateChannelsLoaded && !force) return;
  try {
    const res = await fetch("/api/v1/knowledge/private-channels?lookback_days=14&limit=40");
    if (!res.ok) return;
    const data = await res.json();
    KN_STATE.privateChannels = Array.isArray(data.items) ? data.items : [];
    KN_STATE.privateChannelsLoaded = true;
  } catch (_) {}
}

async function loadKnowledgeCardDetail(cardId, opts) {
  if (!cardId) return;
  const options = opts || {};
  if (!options.force && KN_STATE.cardCache[cardId]) {
    KN_STATE.selectedCardId = cardId;
    const cached = KN_STATE.cardCache[cardId];
    KN_STATE.noteDraft = cached.user_note || "";
    if (KN_STATE.diagramView === "ego" && !KN_STATE.egoCache[cardId]) {
      await loadKnowledgeEgo(cardId);
    }
    if (STATE.tab === "knowledge") renderKnowledge();
    return;
  }
  try {
    const res = await fetch(`/api/v1/knowledge/cards/${encodeURIComponent(cardId)}`);
    if (!res.ok) return;
    const data = await res.json();
    if (data && data.card) {
      KN_STATE.cardCache[cardId] = data.card;
      KN_STATE.selectedCardId = cardId;
      KN_STATE.noteDraft = data.card.user_note || "";
      KN_STATE.syncToAiDraft = Boolean(data.card.synced_to_ai);
      if (KN_STATE.diagramView === "ego") {
        await loadKnowledgeEgo(cardId, { force: true });
      }
    }
  } catch (_) {}
  if (STATE.tab === "knowledge") renderKnowledge();
}

async function loadKnowledgeEgo(cardId, opts) {
  if (!cardId) return;
  if (!(opts && opts.force) && KN_STATE.egoCache[cardId]) return;
  try {
    const res = await fetch(`/api/v1/knowledge/cards/${encodeURIComponent(cardId)}/ego?max_per_side=4`);
    if (res.ok) {
      KN_STATE.egoCache[cardId] = await res.json();
    }
  } catch (_) {}
}

async function loadKnowledgeEvidence(cardId, itemId) {
  const key = `${cardId}:${itemId}`;
  KN_STATE.selectedItemId = itemId;
  KN_STATE.inspectorMode = "evidence";
  if (STATE.tab === "knowledge") renderKnowledge();
  if (KN_STATE.evidenceCache[key]) return;
  try {
    const res = await fetch(
      `/api/v1/knowledge/cards/${encodeURIComponent(cardId)}/evidence/${encodeURIComponent(itemId)}`,
    );
    if (res.ok) {
      KN_STATE.evidenceCache[key] = await res.json();
      if (STATE.tab === "knowledge") renderKnowledge();
    }
  } catch (_) {}
}

async function openKnowledgeForSession(sessionId) {
  if (!sessionId) return;
  KN_STATE.busyAction = "generate";
  if (typeof switchTab === "function") switchTab("knowledge");
  try {
    const res = await fetch("/api/v1/knowledge/generate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: sessionId, trigger_reason: "manual", use_runner: true, allow_local_only: true }),
    });
    const data = await res.json();
    if (!res.ok || !data.card) throw new Error(data.detail || "该会话暂无可提炼内容");
    KN_STATE.cardCache[data.card.id] = data.card;
    KN_STATE.selectedCardId = data.card.id;
    KN_STATE.showCandidates = false;
    KN_STATE.inspectorMode = "guide";
    showToast("已生成重点知识图卡，点图即可勾选收纳");
    await loadKnowledge({ silent: true, selectCardId: data.card.id, forceDetail: true });
  } catch (err) {
    showToast("生成失败：" + String((err && err.message) || err));
  } finally {
    KN_STATE.busyAction = "";
    if (STATE.tab === "knowledge") renderKnowledge();
  }
}

async function openKnowledgeForCandidate(opts) {
  const options = opts || {};
  const payload = { trigger_reason: "manual", use_runner: true };
  if (options.voiceClusterId) payload.voice_cluster_id = options.voiceClusterId;
  else if (options.rawId) payload.raw_id = options.rawId;
  else if (options.episodeId) payload.episode_id = options.episodeId;
  else if (options.sessionId) payload.session_id = options.sessionId;
  else return;
  if (options.allowLocalOnly) payload.allow_local_only = true;

  KN_STATE.busyAction = "generate";
  if (STATE.tab === "knowledge") renderKnowledge();
  try {
    const res = await fetch("/api/v1/knowledge/generate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok || !data.card) throw new Error(data.detail || "该上下文暂无足够信号");
    KN_STATE.cardCache[data.card.id] = data.card;
    KN_STATE.selectedCardId = data.card.id;
    KN_STATE.showCandidates = false;
    KN_STATE.inspectorMode = "guide";
    showToast("已生成重点知识草稿图");
    await loadKnowledge({ silent: true, selectCardId: data.card.id, forceDetail: true });
  } catch (err) {
    showToast("生成失败：" + String((err && err.message) || err));
  } finally {
    KN_STATE.busyAction = "";
    if (STATE.tab === "knowledge") renderKnowledge();
  }
}

async function openKnowledgeForEpisode(episodeId) {
  return openKnowledgeForCandidate({ episodeId });
}

async function triggerKnowledgeScan(reason) {
  if (KN_STATE.busyAction) return;
  KN_STATE.busyAction = "scan";
  renderKnowledge();
  showToast("正在执行 0-token 漏斗筛选并单次合批提炼重点图…");
  try {
    const cfg = (KN_STATE.status && KN_STATE.status.config) || {};
    const batchMax = Math.max(1, Math.min(6, Number(cfg.batch_size || 4)));
    const res = await fetch("/api/v1/knowledge/scan", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ trigger_reason: reason || "idle_timeout", use_runner: true, max_cards: batchMax }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "扫描失败");
    if (KN_STATE.status && data.budget) KN_STATE.status.budget = data.budget;
    if (data.skipped && data.reason === "disabled") {
      showToast("自动提炼已暂停，可在「收口设置」开启，或点「+ 选取上下文」手动生成");
      return;
    }
    if (data.skipped && data.reason === "daily_budget_reached") {
      showToast("今日 AI 提炼次数已达上限，可在「收口设置」调整每日配额");
      return;
    }
    if (data.skipped && data.reason === "draft_cap_reached") {
      showToast("待收口草稿已达上限，先收纳或忽略几张再扫描");
      return;
    }
    const createdCnt = (data.created || []).length;
    const updatedCnt = (data.updated || []).length;
    if (createdCnt || updatedCnt) {
      if (data.mode === "batched_ai" && Number(data.llm_calls || 0) > 0) {
        showToast(
          `单次合批提炼完成（仅耗 ${fmtNum(data.llm_calls)} 次调用）：新生成 ${fmtNum(createdCnt)} 张知识图卡${updatedCnt ? `，更新 ${fmtNum(updatedCnt)} 张` : ""}`,
        );
      } else {
        showToast(`已收口 ${fmtNum(createdCnt)} 张新草稿${updatedCnt ? `，增量更新 ${fmtNum(updatedCnt)} 张` : ""}`);
      }
      const firstId = (data.created && data.created[0]) || (data.updated && data.updated[0]) || KN_STATE.selectedCardId;
      await loadKnowledge({ silent: true, selectCardId: firstId, forceDetail: true });
    } else {
      await loadKnowledgeCandidates();
      showToast("暂无新的静默收口上下文，可在下方手动挑选生成");
      KN_STATE.showCandidates = true;
    }
  } catch (err) {
    showToast("扫描失败：" + String((err && err.message) || err));
  } finally {
    KN_STATE.busyAction = "";
    renderKnowledge();
  }
}

async function toggleKnowledgeItemState(cardId, itemId) {
  const card = KN_STATE.cardCache[cardId];
  if (!card || card.status !== "draft") return;
  const item = (card.items || []).find((x) => x.id === itemId);
  if (!item) return;
  const nextState = item.state === "accepted" ? "dismissed" : "accepted";
  item.state = nextState;
  card.accepted_count = (card.items || []).filter((x) => x.state === "accepted").length;
  renderKnowledge();
  try {
    const res = await fetch(`/api/v1/knowledge/cards/${encodeURIComponent(cardId)}/items`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ item_states: { [itemId]: nextState } }),
    });
    if (res.ok) {
      const data = await res.json();
      if (data && data.card) KN_STATE.cardCache[cardId] = data.card;
    }
  } catch (_) {}
}

async function bulkSelectKnowledgeItems(cardId, mode) {
  const card = KN_STATE.cardCache[cardId];
  if (!card || card.status !== "draft") return;
  const patch = {};
  (card.items || []).forEach((it) => {
    const st = mode === "smart"
      ? (it.default_selected ? "accepted" : "pending")
      : (mode === "all" ? "accepted" : "dismissed");
    it.state = st;
    patch[it.id] = st;
  });
  card.accepted_count = (card.items || []).filter((x) => x.state === "accepted").length;
  renderKnowledge();
  try {
    const res = await fetch(`/api/v1/knowledge/cards/${encodeURIComponent(cardId)}/items`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ item_states: patch }),
    });
    if (res.ok) {
      const data = await res.json();
      if (data && data.card) KN_STATE.cardCache[cardId] = data.card;
    }
  } catch (_) {}
}

async function archiveActiveKnowledgeCard(cardId) {
  const card = KN_STATE.cardCache[cardId];
  if (!card || KN_STATE.busyAction) return;
  const acceptedIds = (card.items || []).filter((x) => x.state === "accepted").map((x) => x.id);
  const dismissedIds = (card.items || []).filter((x) => x.state !== "accepted").map((x) => x.id);
  if (!acceptedIds.length) {
    showToast("请至少勾选 1 条认可的重点后再收纳");
    return;
  }
  KN_STATE.busyAction = "archive";
  renderKnowledge();
  try {
    const res = await fetch(`/api/v1/knowledge/cards/${encodeURIComponent(cardId)}/archive`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        accepted_item_ids: acceptedIds,
        dismissed_item_ids: dismissedIds,
        user_note: KN_STATE.noteDraft,
        sync_to_ai: Boolean(KN_STATE.syncToAiDraft),
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "收纳失败");
    if (data && data.card) {
      KN_STATE.cardCache[cardId] = data.card;
      delete KN_STATE.egoCache[cardId];
      KN_STATE.inspectorMode = "markdown";
    }
    const mdInfo = data.markdown || {};
    showToast(
      mdInfo.git_committed
        ? "已收纳生成重点图，并自动归档至本地 Markdown + Git"
        : "已收纳生成重点图，并保存独立 Markdown 档案",
    );
    await loadKnowledge({ silent: true, selectCardId: cardId, forceDetail: true });
    loadKnowledgeStatusBadge();
  } catch (err) {
    showToast("收纳失败：" + String((err && err.message) || err));
  } finally {
    KN_STATE.busyAction = "";
    renderKnowledge();
  }
}

async function resynthesizeActiveKnowledgeCard(cardId) {
  if (!cardId || KN_STATE.busyAction) return;
  KN_STATE.busyAction = "resynth";
  renderKnowledge();
  showToast("正在调用本机 AI 重新提炼这张图卡…");
  try {
    const res = await fetch(`/api/v1/knowledge/cards/${encodeURIComponent(cardId)}/resynthesize`, {
      method: "POST",
    });
    const data = await res.json();
    if (!res.ok || !data.card) throw new Error(data.detail || "重新提炼失败");
    KN_STATE.cardCache[cardId] = data.card;
    showToast(`已由 ${data.card.extractor || "AI"} 重新提炼为清晰重点图`);
    await loadKnowledge({ silent: true, selectCardId: cardId, forceDetail: true });
  } catch (err) {
    showToast("重新提炼失败：" + String((err && err.message) || err));
  } finally {
    KN_STATE.busyAction = "";
    renderKnowledge();
  }
}

async function reopenActiveKnowledgeCard(cardId) {
  if (!cardId || KN_STATE.busyAction) return;
  KN_STATE.busyAction = "reopen";
  renderKnowledge();
  try {
    const res = await fetch(`/api/v1/knowledge/cards/${encodeURIComponent(cardId)}/reopen`, {
      method: "POST",
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "切换失败");
    if (data && data.card) KN_STATE.cardCache[cardId] = data.card;
    showToast("已切回草稿态，可重新调整勾选");
    await loadKnowledge({ silent: true, selectCardId: cardId, forceDetail: true });
  } catch (err) {
    showToast("操作失败：" + String((err && err.message) || err));
  } finally {
    KN_STATE.busyAction = "";
    renderKnowledge();
  }
}

async function dismissActiveKnowledgeCard(cardId) {
  if (!cardId || KN_STATE.busyAction) return;
  KN_STATE.busyAction = "dismiss";
  renderKnowledge();
  try {
    const res = await fetch(`/api/v1/knowledge/cards/${encodeURIComponent(cardId)}`, {
      method: "DELETE",
    });
    if (!res.ok) throw new Error("忽略失败");
    delete KN_STATE.cardCache[cardId];
    delete KN_STATE.egoCache[cardId];
    KN_STATE.selectedCardId = null;
    showToast("已忽略该草稿");
    await loadKnowledge({ silent: true });
    loadKnowledgeStatusBadge();
  } catch (err) {
    showToast("操作失败：" + String((err && err.message) || err));
  } finally {
    KN_STATE.busyAction = "";
    renderKnowledge();
  }
}

async function clearAllKnowledgeDrafts() {
  if (KN_STATE.busyAction) return;
  KN_STATE.busyAction = "clear-drafts";
  KN_STATE.confirmClearDrafts = false;
  renderKnowledge();
  try {
    const res = await fetch("/api/v1/knowledge/prune-drafts", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ drop_all_drafts: true }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "清空失败");
    KN_STATE.cardCache = {};
    KN_STATE.egoCache = {};
    KN_STATE.selectedCardId = null;
    KN_STATE.showSettings = false;
    showToast(`已清空 ${fmtNum(data.removed_count || 0)} 张待收口草稿（已收纳图卡不受影响）`);
    await loadKnowledge({ silent: true });
    loadKnowledgeStatusBadge();
  } catch (err) {
    showToast("清空失败：" + String((err && err.message) || err));
  } finally {
    KN_STATE.busyAction = "";
    renderKnowledge();
  }
}

async function saveKnowledgeSettingsForm() {
  const enabledEl = document.getElementById("knCfgEnabled");
  const idleEl = document.getElementById("knCfgIdle");
  const hourEl = document.getElementById("knCfgHour");
  const minEl = document.getElementById("knCfgMin");
  const budgetEl = document.getElementById("knCfgDailyBudget");
  const batchEl = document.getElementById("knCfgBatchSize");
  const aiChatEl = document.getElementById("knCfgAiChat");
  const voiceEl = document.getElementById("knCfgVoice");
  const browserEl = document.getElementById("knCfgBrowser");
  const privEl = document.getElementById("knCfgPrivateEnabled");
  const extraEl = document.getElementById("knCfgAllowlistExtra");
  const gitEl = document.getElementById("knCfgGit");
  const runnerEl = document.getElementById("knCfgRunner");

  const allowSet = new Set();
  const allowMap = new Map();
  const checkedBoxes = document.querySelectorAll("[data-kn-allowlist-title]");
  if (checkedBoxes.length) {
    checkedBoxes.forEach((box) => {
      if (box instanceof HTMLInputElement && box.checked) {
        const val = String(box.dataset.knAllowlistTitle || "").trim();
        if (val && !allowSet.has(val.toLowerCase())) {
          allowSet.add(val.toLowerCase());
          allowMap.set(val.toLowerCase(), val);
        }
      }
    });
  } else if (Array.isArray(KN_STATE.settingsDraftAllowlist)) {
    KN_STATE.settingsDraftAllowlist.forEach((raw) => {
      const val = String(raw || "").trim();
      if (val && !allowSet.has(val.toLowerCase())) {
        allowSet.add(val.toLowerCase());
        allowMap.set(val.toLowerCase(), val);
      }
    });
  }
  const extraRaw = extraEl ? String(extraEl.value || "") : String(KN_STATE.settingsDraftExtraKeywords || "");
  extraRaw
    .split(/[,，\n]+/)
    .map((s) => s.trim())
    .filter(Boolean)
    .forEach((val) => {
      if (!allowSet.has(val.toLowerCase())) {
        allowSet.add(val.toLowerCase());
        allowMap.set(val.toLowerCase(), val);
      }
    });

  const patch = {
    enabled: enabledEl ? Boolean(enabledEl.checked) : true,
    idle_minutes: idleEl ? Number(idleEl.value || 20) : 20,
    nightly_hour: hourEl ? Number(hourEl.value || 23) : 23,
    nightly_minute: minEl ? Number(minEl.value || 30) : 30,
    daily_llm_budget: budgetEl ? Number(budgetEl.value || 4) : 4,
    batch_size: batchEl ? Number(batchEl.value || 4) : 4,
    include_ai_chat: aiChatEl ? Boolean(aiChatEl.checked) : true,
    include_voice_clusters: voiceEl ? Boolean(voiceEl.checked) : true,
    include_browser_reads: browserEl ? Boolean(browserEl.checked) : true,
    local_only_channels_enabled: privEl ? Boolean(privEl.checked) : Boolean(KN_STATE.settingsDraftPrivateEnabled),
    local_only_title_allowlist: Array.from(allowMap.values()),
    git_auto_commit: gitEl ? Boolean(gitEl.checked) : true,
    runner_mode: runnerEl ? String(runnerEl.value || "auto") : "auto",
  };
  try {
    const res = await fetch("/api/v1/knowledge/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "保存失败");
    if (KN_STATE.status && data.config) KN_STATE.status.config = data.config;
    KN_STATE.showSettings = false;
    KN_STATE.settingsDraftPrivateEnabled = null;
    KN_STATE.settingsDraftAllowlist = null;
    KN_STATE.settingsDraftExtraKeywords = "";
    showToast("已保存自动收口、合批配额与输入渠道设置");
    await loadKnowledgeStatusBadge();
    if (KN_STATE.showCandidates) await loadKnowledgeCandidates();
    renderKnowledge();
  } catch (err) {
    showToast("保存设置失败：" + String((err && err.message) || err));
  }
}

function _knRenderOverlayDrawerHtml(card) {
  if (!card) return "";

  if (KN_STATE.inspectorMode === "evidence" && KN_STATE.selectedItemId) {
    const item = (card.items || []).find((x) => x.id === KN_STATE.selectedItemId);
    const evKey = `${card.id}:${KN_STATE.selectedItemId}`;
    const ev = KN_STATE.evidenceCache[evKey] || null;
    const records = (ev && Array.isArray(ev.records)) ? ev.records : [];
    return `
      <section class="kn-inspector is-drawer" aria-label="原始 Context 溯源">
        <div class="kn-insp-head">
          <div class="kn-insp-title-row">
            <span class="kn-pill-tag">${esc((item && item.source_label) || "原始溯源")}</span>
            <strong>${esc((item && item.title) || "原话摘录")}</strong>
          </div>
          <button type="button" class="md-btn md-btn--text md-btn--compact" data-kn-action="close-inspector">收起</button>
        </div>
        <div class="kn-insp-body">
          ${item && item.detail ? `
            <div class="kn-ev-card is-detail">
              <div class="kn-ev-meta">补充细节与出处</div>
              <div class="kn-ev-text">${esc(item.detail)}</div>
            </div>
          ` : ""}
          ${records.length ? records.map((r) => `
            <div class="kn-ev-card">
              <div class="kn-ev-meta">${esc(r.source_label || r.source)} · ${esc(r.actor || "")} · ${esc(r.date || "")} ${esc(r.time || "")}</div>
              <div class="kn-ev-text">${esc(r.body_text || r.title || "")}</div>
            </div>
          `).join("") : `
            <div class="kn-ev-card">
              <div class="kn-ev-meta">${esc((item && item.source_label) || "摘录")}</div>
              <div class="kn-ev-text">${esc((item && item.evidence_quote) || "正在读取原始上下文…")}</div>
            </div>
          `}
        </div>
      </section>
    `;
  }

  if (KN_STATE.inspectorMode === "evolution" && KN_STATE.selectedPeerId) {
    const lk = (card.links || []).find((x) => x.peer_card_id === KN_STATE.selectedPeerId);
    if (lk) {
      const olderDate = lk.is_peer_older ? lk.peer_date : card.date;
      const newerDate = lk.is_peer_older ? card.date : lk.peer_date;
      return `
        <section class="kn-inspector is-drawer" aria-label="跨上下文观点演进对比">
          <div class="kn-insp-head">
            <div class="kn-insp-title-row">
              <span class="kn-pill-tag ${lk.strength === "strong" ? "is-accent" : ""}">${lk.strength === "strong" ? "强关联" : "弱关联"} · ${esc(lk.relation_label)}</span>
              <strong>${esc(lk.peer_title)}</strong>
            </div>
            <div class="kn-insp-acts">
              <button type="button" class="md-btn md-btn--tonal md-btn--compact" data-kn-action="jump-peer-ego" data-peer-id="${esc(lk.peer_card_id)}">以此为中心继续跳 →</button>
              <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-kn-action="open-peer-card" data-peer-id="${esc(lk.peer_card_id)}">打开该图卡</button>
              <button type="button" class="md-btn md-btn--text md-btn--compact" data-kn-action="close-inspector">收起</button>
            </div>
          </div>
          <div class="kn-insp-body">
            <div class="kn-evo-grid">
              <div class="kn-evo-col">
                <div class="kn-evo-lbl">当时观点（${esc(olderDate || "")}）</div>
                <div class="kn-evo-txt">${esc(lk.before_summary || lk.peer_conclusion || "—")}</div>
              </div>
              <div class="kn-evo-col is-new">
                <div class="kn-evo-lbl">演进后结论（${esc(newerDate || "")}）</div>
                <div class="kn-evo-txt">${esc(lk.after_summary || card.conclusion || "—")}</div>
              </div>
            </div>
            ${lk.explanation ? `<div class="kn-insp-foot">关联依据：${esc(lk.explanation)}</div>` : ""}
          </div>
        </section>
      `;
    }
  }

  if (KN_STATE.inspectorMode === "markdown") {
    return `
      <section class="kn-inspector is-drawer" aria-label="本地独立 Markdown 档案">
        <div class="kn-insp-head">
          <div class="kn-insp-title-row">
            <span class="kn-pill-tag">独立本地档案</span>
            <strong class="mono">${esc(card.markdown_path || "收纳后自动生成 .md 档案")}</strong>
            ${card.markdown_conflict ? `<span class="chip amber">已保留你在外部编辑器的修改</span>` : ""}
          </div>
          <div class="kn-insp-acts">
            ${card.markdown_preview ? `<button type="button" class="md-btn md-btn--outlined md-btn--compact" data-kn-action="copy-markdown">复制 Markdown</button>` : ""}
            <button type="button" class="md-btn md-btn--text md-btn--compact" data-kn-action="close-inspector">收起</button>
          </div>
        </div>
        <div class="kn-insp-body">
          <pre class="kn-md-pre">${esc(card.markdown_preview || "点击「收纳并生成纯净重点图」后，将自动落盘一份干净的独立 Markdown 文件，并支持 Git 自动留历史版本。")}</pre>
        </div>
      </section>
    `;
  }

  return "";
}

function _knRenderQuietFooterHtml(card) {
  if (!card) return "";
  const strongLinks = (card.links || []).filter((l) => l.strength === "strong");
  const weakLinks = (card.links || []).filter((l) => l.strength === "weak");
  if (!strongLinks.length && !weakLinks.length) {
    return `
      <section class="kn-inspector is-quiet">
        <div class="kn-insp-quiet-txt">
          ${card.status === "draft"
            ? "提示：点左侧勾选框切换保留/去噪，点节点正文查看原话出处（键盘 ↑/↓ 移动、Space 切换、⌘Enter 一键收纳）。"
            : "已收纳纯净图卡。点击图中任意节点可浮层查看原话出处，或点右上角导出高清 PNG / SVG。"}
        </div>
      </section>
    `;
  }

  return `
    <section class="kn-inspector is-quiet" aria-label="知识库关联条">
      <div class="kn-link-strip">
        <span class="kn-link-strip-lbl">关联演化：</span>
        ${strongLinks.slice(0, 3).map((lk) => `
          <button type="button" class="kn-link-chip is-strong" data-kn-action="click-link" data-peer-id="${esc(lk.peer_card_id)}">
            <span>● ${esc(lk.relation_label)}</span>
            <span>${esc(lk.peer_title)}</span>
          </button>
        `).join("")}
        ${weakLinks.slice(0, 2).map((lk) => `
          <button type="button" class="kn-link-chip is-weak" data-kn-action="click-link" data-peer-id="${esc(lk.peer_card_id)}">
            <span>○ ${esc(lk.relation_label)}</span>
            <span>${esc(lk.peer_title)}</span>
          </button>
        `).join("")}
      </div>
    </section>
  `;
}

function _knVaultTriggerLabel(vcfg) {
  const m = String((vcfg && vcfg.trigger_mode) || "manual");
  const hh = String((vcfg && vcfg.schedule_hour) ?? 23).padStart(2, "0");
  const mm = String((vcfg && vcfg.schedule_minute) ?? 30).padStart(2, "0");
  const wkNames = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"];
  if (m === "daily") return `定时 · 每日 ${hh}:${mm}`;
  if (m === "weekly") return `定时 · 每${wkNames[Number((vcfg && vcfg.schedule_weekday) ?? 6)] || "周日"} ${hh}:${mm}`;
  if (m === "idle") return `定时 · 满 ${fmtNum((vcfg && vcfg.idle_min_items) || 3)} 条触发`;
  return "Trigger · 手动";
}

function renderKnowledgeVaultView(el) {
  const ov = KN_STATE.vaultOverview || { configured: false, counts: {}, pages: [], logs: [], pending_vault_files: [], raw_candidates: [], trigger_runs: [] };
  const vcfg = ov.config || { trigger_mode: "manual", schedule_hour: 23, schedule_minute: 30, schedule_weekday: 6, idle_min_items: 3, runner_mode: "auto", daily_llm_budget: 3 };
  const ccfg = ov.context_config || {};
  const storage = ov.storage || null;
  const counts = ov.counts || { concepts: 0, maps: 0, connections: 0, total: 0 };
  const budget = ov.budget || { used_today: 0, daily_limit: Number(vcfg.daily_llm_budget || 3), remaining: 3 };
  const lint = ov.lint || null;
  const pendingFiles = Array.isArray(ov.pending_vault_files) ? ov.pending_vault_files : [];
  const rawCands = Array.isArray(ov.raw_candidates) ? ov.raw_candidates : [];
  const pages = Array.isArray(ov.pages) ? ov.pages : [];
  const logs = Array.isArray(ov.logs) ? ov.logs : [];
  const runs = Array.isArray(ov.trigger_runs) ? ov.trigger_runs : [];
  const selectedTargets = Object.keys(KN_STATE.vaultSelectedTargets || {}).filter((k) => KN_STATE.vaultSelectedTargets[k]);

  const trigModeDraft = KN_STATE.vaultTriggerModeDraft || String(vcfg.trigger_mode || "manual");
  const privEnabledDraft = KN_STATE.settingsDraftPrivateEnabled !== null
    ? Boolean(KN_STATE.settingsDraftPrivateEnabled)
    : Boolean(ccfg.local_only_channels_enabled);
  const allowlistDraft = Array.isArray(KN_STATE.settingsDraftAllowlist)
    ? KN_STATE.settingsDraftAllowlist
    : (Array.isArray(ccfg.local_only_title_allowlist) ? ccfg.local_only_title_allowlist : []);
  const allowLowerSet = new Set(allowlistDraft.map((s) => String(s || "").trim().toLowerCase()).filter(Boolean));
  const mergedPrivateChannels = (() => {
    const seen = new Set();
    const out = [];
    (KN_STATE.privateChannels || []).forEach((ch) => {
      const t = String((ch && ch.title) || "").trim();
      if (!t || seen.has(t.toLowerCase())) return;
      seen.add(t.toLowerCase());
      out.push({ title: t, episode_count: Number(ch.episode_count || 0) });
    });
    allowlistDraft.forEach((raw) => {
      const t = String(raw || "").trim();
      if (!t || seen.has(t.toLowerCase())) return;
      seen.add(t.toLowerCase());
      out.push({ title: t, episode_count: 0 });
    });
    return out;
  })();

  const headerHtml = `
    <header class="ma-topbar kn-topbar">
      <div class="kn-header-inner">
        <div class="kn-header-l">
          ${renderMemoryPillarsBarHtml("knowledge", { compact: true })}
          ${ov.configured ? `
            <div class="md-seg kn-view-seg" role="tablist" aria-label="知识库概览分类">
              <button type="button" class="md-seg-btn ${KN_STATE.vaultCategory === "all" ? "on" : ""}" data-kn-action="vault-cat" data-cat="all">全部 ${fmtNum(counts.total || 0)}</button>
              <button type="button" class="md-seg-btn ${KN_STATE.vaultCategory === "concept" ? "on" : ""}" data-kn-action="vault-cat" data-cat="concept">概念 ${fmtNum(counts.concepts || 0)}</button>
              <button type="button" class="md-seg-btn ${KN_STATE.vaultCategory === "map" ? "on" : ""}" data-kn-action="vault-cat" data-cat="map">地图 ${fmtNum(counts.maps || 0)}</button>
              <button type="button" class="md-seg-btn ${KN_STATE.vaultCategory === "connection" ? "on" : ""}" data-kn-action="vault-cat" data-cat="connection">关联 ${fmtNum(counts.connections || 0)}</button>
              <button type="button" class="md-seg-btn ${KN_STATE.vaultCategory === "logs" ? "on" : ""}" data-kn-action="vault-cat" data-cat="logs">日志</button>
            </div>
          ` : ""}
        </div>
        <div class="kn-header-r">
          ${ov.configured ? `
            <div class="mv2-search-pill kn-search-pill">
              <input
                id="knVaultSearchInput"
                class="mv2-search-input"
                type="search"
                value="${esc(KN_STATE.vaultQuery || "")}"
                placeholder="搜概念、摘要、[[关联]]…"
                aria-label="检索知识库摘要"
              />
              ${KN_STATE.vaultQuery ? `<button type="button" class="mv2-search-clear" data-kn-action="vault-clear-search" aria-label="清空搜索">×</button>` : ""}
            </div>
            <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-kn-action="vault-open" data-rel-path="" data-open-mode="obsidian">${storage && storage.has_obsidian ? "在 Obsidian 打开" : "打开 Vault 目录"}</button>
          ` : ""}
          <div class="pop-wrap">
            <button type="button" class="md-btn ${KN_STATE.showSettings ? "md-btn--tonal" : "md-btn--outlined"} md-btn--compact" data-kn-action="toggle-settings">${esc(_knVaultTriggerLabel(vcfg))}</button>
            ${KN_STATE.showSettings ? `
              <div class="pop-menu kn-settings-pop" role="dialog" aria-label="Vault 存储与 Agent Trigger 设置">
                <div class="kn-pop-title">Vault 存储、定时 Trigger 与采集范围</div>
                <label class="kn-pop-field">
                  <span>本地 Vault 目录（GitHub / iCloud / 本地）</span>
                  <input id="knVaultCfgPath" type="text" value="${esc(vcfg.vault_path || "")}" placeholder="/Users/.../OBSIDIAN/MyVault" />
                </label>
                <div class="kn-pop-row2">
                  <label class="kn-pop-field">
                    <span>Trigger 触发方式</span>
                    <select id="knVaultCfgMode">
                      <option value="manual" ${trigModeDraft === "manual" ? "selected" : ""}>仅手动触发</option>
                      <option value="daily" ${trigModeDraft === "daily" ? "selected" : ""}>每日定时触发</option>
                      <option value="weekly" ${trigModeDraft === "weekly" ? "selected" : ""}>每周定时触发</option>
                      <option value="idle" ${trigModeDraft === "idle" ? "selected" : ""}>累计素材自动触发</option>
                    </select>
                  </label>
                  <label class="kn-pop-field">
                    <span>执行 Agent CLI</span>
                    <select id="knVaultCfgRunner">
                      <option value="auto" ${vcfg.runner_mode === "auto" ? "selected" : ""}>自动选择就绪 CLI</option>
                      <option value="agy" ${vcfg.runner_mode === "agy" ? "selected" : ""}>Antigravity (agy)</option>
                      <option value="claude" ${vcfg.runner_mode === "claude" ? "selected" : ""}>Claude Code</option>
                      <option value="codex" ${vcfg.runner_mode === "codex" ? "selected" : ""}>Codex CLI</option>
                      <option value="gemini" ${vcfg.runner_mode === "gemini" ? "selected" : ""}>Gemini CLI</option>
                    </select>
                  </label>
                </div>
                ${trigModeDraft === "daily" || trigModeDraft === "weekly" ? `
                  <div class="kn-pop-row3">
                    <label class="kn-pop-field">
                      <span>时</span>
                      <input id="knVaultCfgHour" type="number" min="0" max="23" value="${esc(vcfg.schedule_hour ?? 23)}" />
                    </label>
                    <label class="kn-pop-field">
                      <span>分</span>
                      <input id="knVaultCfgMin" type="number" min="0" max="59" value="${esc(vcfg.schedule_minute ?? 30)}" />
                    </label>
                    ${trigModeDraft === "weekly" ? `
                      <label class="kn-pop-field">
                        <span>星期</span>
                        <select id="knVaultCfgWeekday">
                          <option value="0" ${Number(vcfg.schedule_weekday) === 0 ? "selected" : ""}>周一</option>
                          <option value="1" ${Number(vcfg.schedule_weekday) === 1 ? "selected" : ""}>周二</option>
                          <option value="2" ${Number(vcfg.schedule_weekday) === 2 ? "selected" : ""}>周三</option>
                          <option value="3" ${Number(vcfg.schedule_weekday) === 3 ? "selected" : ""}>周四</option>
                          <option value="4" ${Number(vcfg.schedule_weekday) === 4 ? "selected" : ""}>周五</option>
                          <option value="5" ${Number(vcfg.schedule_weekday) === 5 ? "selected" : ""}>周六</option>
                          <option value="6" ${Number(vcfg.schedule_weekday ?? 6) === 6 ? "selected" : ""}>周日</option>
                        </select>
                      </label>
                    ` : `
                      <label class="kn-pop-field">
                        <span>每日上限</span>
                        <input id="knVaultCfgBudget" type="number" min="1" max="20" value="${esc(vcfg.daily_llm_budget ?? 3)}" />
                      </label>
                    `}
                  </div>
                ` : `
                  <div class="kn-pop-row2">
                    <label class="kn-pop-field">
                      <span>每日自动上限（次）</span>
                      <input id="knVaultCfgBudget" type="number" min="1" max="20" value="${esc(vcfg.daily_llm_budget ?? 3)}" />
                    </label>
                    <label class="kn-pop-field">
                      <span>累计触发门槛（篇）</span>
                      <input id="knVaultCfgIdleMin" type="number" min="1" max="30" value="${esc(vcfg.idle_min_items ?? 3)}" />
                    </label>
                  </div>
                `}
                <div class="kn-pop-sec">Raw Memory Context 采集范围</div>
                <label class="kn-pop-check">
                  <input id="knCfgVoice" type="checkbox" ${ccfg.include_voice_clusters !== false ? "checked" : ""} />
                  <span>语音录音聚类（15 分钟独立成段）</span>
                </label>
                <label class="kn-pop-check">
                  <input id="knCfgBrowser" type="checkbox" ${ccfg.include_browser_reads !== false ? "checked" : ""} />
                  <span>网页精读长文（≥${fmtNum(ccfg.browser_min_chars || 500)} 字）</span>
                </label>
                <label class="kn-pop-check">
                  <input id="knCfgAiChat" type="checkbox" ${ccfg.include_ai_chat !== false ? "checked" : ""} />
                  <span>AI 对话（含编程/研究会话）</span>
                </label>
                <label class="kn-pop-check">
                  <input id="knCfgPrivateEnabled" type="checkbox" ${privEnabledDraft ? "checked" : ""} />
                  <span>私密/社交会话按白名单纳入</span>
                </label>
                ${privEnabledDraft ? `
                  <div class="kn-allowlist-wrap">
                    <div class="kn-allowlist-hint">仅勾选的会话进入 0-token 长对话筛选（≥600 字且单条 ≥120 字）</div>
                    <div class="kn-allowlist-box">
                      ${mergedPrivateChannels.length ? mergedPrivateChannels.map((ch) => `
                        <label class="kn-allowlist-item">
                          <input type="checkbox" data-kn-allowlist-title="${esc(ch.title)}" ${allowLowerSet.has(ch.title.toLowerCase()) ? "checked" : ""} />
                          <span class="kn-allowlist-name" title="${esc(ch.title)}">${esc(ch.title)}</span>
                          ${ch.episode_count > 0 ? `<span class="kn-allowlist-cnt tnum">${fmtNum(ch.episode_count)}</span>` : ""}
                        </label>
                      `).join("") : `<div class="kn-allowlist-empty">${KN_STATE.privateChannelsLoaded ? "近 14 天暂无本地私密会话" : "读取可选会话…"}</div>`}
                    </div>
                    <input id="knCfgAllowlistExtra" class="kn-allowlist-extra" type="text" value="${esc(KN_STATE.settingsDraftExtraKeywords || "")}" placeholder="手动追加关键词（逗号分隔）" />
                  </div>
                ` : ""}
                <div class="kn-pop-acts">
                  <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-kn-action="vault-refresh">刷新监控</button>
                  <button type="button" class="md-btn md-btn--filled md-btn--compact" data-kn-action="vault-save-settings">保存</button>
                </div>
              </div>
            ` : ""}
          </div>
          ${ov.configured ? `
            <button type="button" class="md-btn md-btn--tonal md-btn--compact" data-kn-action="vault-refresh" ${KN_STATE.busyAction ? "disabled" : ""}>刷新</button>
          ` : ""}
        </div>
      </div>
    </header>
  `;

  let bodyHtml = "";
  if (!ov.configured) {
    bodyHtml = `
      <div class="kn-main-scroll">
        <div class="kn-v-onboard">
          <h2>绑定你的个人知识 Vault（存储完全归你）</h2>
          <p>Raw Memory 专注做好 <strong>全渠道 Context 获取 + 基础质量监控 + 手动/定时 Agent 触发器</strong>。你可以绑定任意本地目录（GitHub 仓库、iCloud Obsidian 目录或普通文件夹），原文件随时用 Obsidian / 编辑器消费，零锁定。</p>
          <div class="kn-v-path-row">
            <input id="knVaultPathOnboard" class="kn-v-path-input" type="text" value="${esc(KN_STATE.vaultPathDraft || "")}" placeholder="输入本地 Vault 路径，例如 ~/Documents/MyVault 或 GitHub 克隆目录" />
          </div>
          <div class="kn-empty-acts">
            <button type="button" class="md-btn md-btn--filled md-btn--compact" data-kn-action="vault-bind-onboard" ${KN_STATE.busyAction ? "disabled" : ""}>绑定已有 Vault</button>
            <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-kn-action="vault-init-onboard" ${KN_STATE.busyAction ? "disabled" : ""}>在此目录初始化 Karpathy Wiki 骨架</button>
          </div>
        </div>
      </div>
    `;
  } else {
    const lintOk = !lint || lint.status === "healthy";
    const leftHtml = `
      <aside class="kn-vault-left" aria-label="Vault 存储监控与 Agent 触发器">
        <section class="kn-v-panel">
          <div class="kn-v-panel-head">
            <span class="kn-v-panel-title">
              <span>${esc((storage && storage.name) || "Wiki Vault")}</span>
              <span class="kn-pill-tag is-accent">${esc((storage && storage.storage_label) || "本地目录")}</span>
            </span>
            <button type="button" class="md-btn md-btn--text md-btn--compact" data-kn-action="vault-open" data-rel-path="" data-open-mode="reveal">Finder</button>
          </div>
          <div class="kn-v-stat-grid tnum">
            <div class="kn-v-stat"><span class="kn-v-stat-val">${fmtNum(counts.concepts || 0)}</span><span class="kn-v-stat-lbl">概念 Concepts</span></div>
            <div class="kn-v-stat"><span class="kn-v-stat-val">${fmtNum(counts.maps || 0)}</span><span class="kn-v-stat-lbl">地图 Maps</span></div>
            <div class="kn-v-stat"><span class="kn-v-stat-val">${fmtNum(counts.connections || 0)}</span><span class="kn-v-stat-lbl">关联 Links</span></div>
          </div>
          <div class="kn-v-meta-line tnum">
            <span>上次更新：${esc(ov.last_updated_date || "暂无")}${ov.days_since_update != null ? `（${fmtNum(ov.days_since_update)} 天前）` : ""}</span>
            ${storage && storage.git_branch ? `<span>${esc(storage.git_branch)}${storage.git_dirty ? ` · ${fmtNum(storage.git_dirty)} 修改` : ""}</span>` : ""}
          </div>
          ${lint ? `
            <div class="kn-v-lint-box">
              <button type="button" class="kn-v-lint-head" data-kn-action="vault-toggle-lint">
                <span>基础质量：<strong class="${lintOk ? "" : "is-warn"}">${lintOk ? "健康" : "需留意"}</strong> · ${fmtNum(lint.broken_links_count)} 断链 · ${fmtNum(lint.orphan_pages_count)} 孤儿 · ${fmtNum(ov.pending_vault_total || 0)} 待收录</span>
                <span>${KN_STATE.vaultShowLintDetails ? "收起" : "详情"}</span>
              </button>
              ${KN_STATE.vaultShowLintDetails ? (
                (lint.issues || []).length
                  ? (lint.issues || []).map((iss) => `<div class="kn-v-lint-item"><strong>${esc(iss.page)}</strong> · ${esc(iss.detail)}</div>`).join("")
                  : `<div class="kn-v-lint-item">所有 Wiki 链接、索引覆盖与来源标注均正常。</div>`
              ) : ""}
            </div>
          ` : ""}
          <div class="kn-v-meta-line tnum">
            <span>${esc(_knVaultTriggerLabel(vcfg))}${storage && (storage.kb_skills || []).length ? ` · 已识别 ${esc(storage.kb_skills.join("/"))}` : ""}</span>
            <span>今日配额 ${fmtNum(budget.used_today || 0)}/${fmtNum(budget.daily_limit || 3)}</span>
          </div>
          <div class="kn-v-trigger-row">
            <button type="button" class="md-btn md-btn--filled md-btn--compact" data-kn-action="vault-trigger" data-trigger-action="ingest" ${KN_STATE.busyAction ? "disabled" : ""}>${KN_STATE.busyAction === "trigger-ingest" ? "收录中…" : "触发 Ingest"}</button>
            <button type="button" class="md-btn md-btn--tonal md-btn--compact" data-kn-action="vault-trigger" data-trigger-action="compile" ${KN_STATE.busyAction ? "disabled" : ""}>${KN_STATE.busyAction === "trigger-compile" ? "编译中…" : "增量 Compile"}</button>
            <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-kn-action="vault-trigger" data-trigger-action="lint" ${KN_STATE.busyAction ? "disabled" : ""}>${KN_STATE.busyAction === "trigger-lint" ? "巡检中…" : "只读 Lint"}</button>
          </div>
        </section>

        <section class="kn-v-panel">
          <div class="kn-v-panel-head">
            <span class="kn-v-panel-title">待收录与 Context 采集队列</span>
          </div>
          <div class="md-seg" role="tablist">
            <button type="button" class="md-seg-btn ${KN_STATE.vaultStagingTab === "vault" ? "on" : ""}" data-kn-action="vault-staging-tab" data-tab-name="vault">Vault 待收录 (${fmtNum(ov.pending_vault_total || 0)})</button>
            <button type="button" class="md-seg-btn ${KN_STATE.vaultStagingTab === "raw" ? "on" : ""}" data-kn-action="vault-staging-tab" data-tab-name="raw">Raw Memory (${fmtNum(rawCands.length)})</button>
          </div>
          ${KN_STATE.vaultStagingTab === "vault" ? `
            ${selectedTargets.length ? `
              <button type="button" class="md-btn md-btn--filled md-btn--compact" data-kn-action="vault-trigger" data-trigger-action="ingest" ${KN_STATE.busyAction ? "disabled" : ""}>交给 Agent 收录已选 (${fmtNum(selectedTargets.length)})</button>
            ` : ""}
            <div class="kn-staging-list">
              ${pendingFiles.length ? pendingFiles.map((pf) => `
                <div class="kn-stage-item">
                  <div class="kn-stage-item-top">
                    <input type="checkbox" data-kn-vault-target="${esc(pf.rel_path)}" ${KN_STATE.vaultSelectedTargets[pf.rel_path] ? "checked" : ""} aria-label="选择 ${esc(pf.title)}" />
                    <div class="kn-stage-item-title">${esc(pf.title)}</div>
                  </div>
                  <div class="kn-stage-item-sub">${esc(pf.folder)} · ${esc(pf.date)} · ${fmtNum(pf.char_len)} 字</div>
                  ${pf.excerpt ? `<div class="kn-stage-item-sub">${esc(pf.excerpt)}</div>` : ""}
                  <div class="kn-stage-item-acts">
                    <div class="kn-match-row">
                      ${(pf.matched_concepts || []).map((mc) => `<button type="button" class="kn-pill-tag is-accent" data-kn-action="vault-jump-term" data-term="${esc(mc.slug)}">→ ${esc(mc.slug)}</button>`).join("")}
                    </div>
                    <button type="button" class="md-btn md-btn--text md-btn--compact" data-kn-action="vault-open" data-rel-path="${esc(pf.rel_path)}" data-open-mode="obsidian">打开</button>
                  </div>
                </div>
              `).join("") : `<div class="kn-rail-empty">Vault 本地 Clippings 与 Inbox 均已编入索引。</div>`}
            </div>
          ` : `
            <div class="kn-staging-list">
              ${rawCands.length ? rawCands.map((rc) => `
                <div class="kn-stage-item">
                  <div class="kn-stage-item-top">
                    <span class="kn-pill-tag">${esc(rc.source_label)}</span>
                    <div class="kn-stage-item-title">${esc(rc.title)}</div>
                  </div>
                  <div class="kn-stage-item-sub">${rc.project ? `${esc(rc.project)} · ` : ""}${fmtNum(rc.event_count)} 条记录 · ${rc.idle_ready ? `静默 ${fmtNum(rc.idle_minutes_ago)} 分钟` : "近期活跃"}</div>
                  <div class="kn-stage-item-acts">
                    <div class="kn-match-row">
                      ${(rc.matched_concepts || []).map((mc) => `<button type="button" class="kn-pill-tag is-accent" data-kn-action="vault-jump-term" data-term="${esc(mc.slug)}">→ ${esc(mc.slug)}</button>`).join("")}
                    </div>
                    <div>
                      <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-kn-action="vault-stage-raw" data-episode-id="${esc(rc.episode_id || "")}" data-voice-cluster-id="${esc(rc.voice_cluster_id || "")}" data-raw-id="${esc(rc.raw_id || "")}" data-allow-local-only="${rc.allow_local_only_override ? "1" : ""}" data-trigger-ingest="0" ${KN_STATE.busyAction ? "disabled" : ""}>存到 raw/</button>
                      <button type="button" class="md-btn md-btn--tonal md-btn--compact" data-kn-action="vault-stage-raw" data-episode-id="${esc(rc.episode_id || "")}" data-voice-cluster-id="${esc(rc.voice_cluster_id || "")}" data-raw-id="${esc(rc.raw_id || "")}" data-allow-local-only="${rc.allow_local_only_override ? "1" : ""}" data-trigger-ingest="1" ${KN_STATE.busyAction ? "disabled" : ""}>投递并收录</button>
                    </div>
                  </div>
                </div>
              `).join("") : `<div class="kn-rail-empty">当前筛选条件下暂无新的 Raw Memory 高信号采集素材，可在右上角设置中调整渠道范围。</div>`}
            </div>
          `}
        </section>

        ${runs.length ? `
          <section class="kn-v-panel">
            <div class="kn-v-panel-head">
              <span class="kn-v-panel-title">最近 Trigger 运行记录</span>
            </div>
            ${runs.slice(0, 5).map((r) => `
              <div class="kn-run-item">
                <div class="kn-run-top tnum">
                  <span><strong>${esc(r.action)}</strong> · ${esc(r.trigger_source)} · ${esc(r.runner || "")}</span>
                  <span>${esc(r.time_label || r.day || "")} · ${r.ok ? "成功" : "异常"}</span>
                </div>
                <div class="kn-run-sum">${esc(r.summary || "")}${(r.files_added || []).length || (r.files_modified || []).length ? `（+${fmtNum((r.files_added || []).length)} / ~${fmtNum((r.files_modified || []).length)} 文件）` : ""}</div>
              </div>
            `).join("")}
          </section>
        ` : ""}
      </aside>
    `;

    const rightHtml = `
      <section class="kn-vault-right" aria-label="知识库概览摘要">
        ${KN_STATE.vaultCategory === "logs" ? `
          <div class="kn-wiki-grid">
            ${logs.length ? logs.map((lg) => `
              <article class="kn-log-card">
                <div class="kn-wiki-card-title-row">
                  <span class="kn-pill-tag is-accent">${esc(lg.action)}</span>
                  <strong class="kn-wiki-card-title">${esc(lg.title)}</strong>
                  <span class="kn-stage-item-sub tnum">${esc(lg.date)}</span>
                </div>
                ${lg.finding ? `<p class="kn-wiki-summary">${esc(lg.finding)}</p>` : ""}
                ${lg.pages ? `<div class="kn-stage-item-sub">变更：${esc(lg.pages)}</div>` : ""}
                ${lg.source ? `<div class="kn-stage-item-sub">来源：${esc(lg.source)}</div>` : ""}
              </article>
            `).join("") : `<div class="kn-rail-empty">wiki/log.md 暂无操作日志。</div>`}
          </div>
        ` : `
          <div class="kn-wiki-grid">
            ${pages.length ? pages.map((pg) => {
              const expanded = Boolean(KN_STATE.vaultExpandedPages[pg.rel_path]);
              const showBullets = expanded ? (pg.bullets || []) : (pg.bullets || []).slice(0, 2);
              return `
                <article class="kn-wiki-card">
                  <div class="kn-wiki-card-head">
                    <div class="kn-wiki-card-title-row">
                      <span class="kn-pill-tag ${pg.category === "map" ? "is-ok" : (pg.category === "connection" ? "is-warn" : "is-accent")}">${esc(pg.category_label)}</span>
                      <h3 class="kn-wiki-card-title">${esc(pg.title)}</h3>
                    </div>
                    <div class="kn-wiki-card-acts">
                      <button type="button" class="md-btn md-btn--tonal md-btn--compact" data-kn-action="vault-open" data-rel-path="${esc(pg.rel_path)}" data-open-mode="obsidian">${storage && storage.has_obsidian ? "Obsidian" : "打开"}</button>
                      <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-kn-action="vault-open" data-rel-path="${esc(pg.rel_path)}" data-open-mode="default">原文件</button>
                    </div>
                  </div>
                  ${pg.summary ? `<p class="kn-wiki-summary">${esc(pg.summary)}</p>` : ""}
                  ${showBullets.length ? `
                    <ul class="kn-wiki-bullets">
                      ${showBullets.map((b) => `<li>${esc(b)}</li>`).join("")}
                    </ul>
                  ` : ""}
                  ${expanded && (pg.links || []).length ? `
                    <div class="kn-wiki-links">
                      ${(pg.links || []).slice(0, 12).map((lk) => `
                        <button type="button" class="kn-pill-tag" data-kn-action="vault-jump-term" data-term="${esc(lk.split("/").pop() || lk)}">[[${esc(lk)}]]</button>
                      `).join("")}
                    </div>
                  ` : ""}
                  <div class="kn-wiki-foot tnum">
                    <span>${fmtNum(pg.source_count || 0)} 条来源 · ${fmtNum(pg.link_count || 0)} 个关联 · 更新于 ${esc(pg.updated_date || "")}</span>
                    <div>
                      ${((pg.bullets || []).length > 2 || (pg.links || []).length > 0) ? `
                        <button type="button" class="md-btn md-btn--text md-btn--compact" data-kn-action="vault-toggle-expand" data-rel-path="${esc(pg.rel_path)}">${expanded ? "收起" : "展开要点与关联"}</button>
                      ` : ""}
                      <button type="button" class="md-btn md-btn--text md-btn--compact" data-kn-action="vault-open" data-rel-path="${esc(pg.rel_path)}" data-open-mode="reveal">Finder</button>
                    </div>
                  </div>
                </article>
              `;
            }).join("") : `<div class="kn-rail-empty"><strong>${KN_STATE.vaultQuery ? "没有匹配的 Wiki 页面" : "当前分类还没有 Wiki 页面"}</strong><p>${KN_STATE.vaultQuery ? "换个关键词试试，或清空搜索条件。" : "从左侧选择素材触发 Agent Ingest / Compile 即可增量生成。"}</p></div>`}
          </div>
        `}
      </section>
    `;

    bodyHtml = `<div class="kn-vault-body">${leftHtml}${rightHtml}</div>`;
  }

  const html = `<div class="kn-shell">${headerHtml}${bodyHtml}</div>`;
  if (typeof patchInnerHtmlPreservingState === "function") {
    patchInnerHtmlPreservingState(el, html);
  } else {
    el.innerHTML = html;
  }
  _knBindEvents(el);
}

function renderKnowledge() {
  const el = document.getElementById("tab-knowledge");
  if (!el) return;
  if (KN_STATE.vaultAvailable && KN_STATE.vaultOverview) {
    renderKnowledgeVaultView(el);
    return;
  }

  const st = KN_STATE.status || {};
  const cfg = st.config || {
    idle_minutes: 20,
    nightly_hour: 23,
    nightly_minute: 30,
    daily_llm_budget: 4,
    batch_size: 4,
    include_voice_clusters: true,
    include_browser_reads: true,
    browser_min_chars: 500,
    local_only_channels_enabled: false,
    local_only_title_allowlist: [],
    git_auto_commit: true,
    runner_mode: "auto",
  };
  const budget = st.budget || {
    used_today: 0,
    daily_limit: Number(cfg.daily_llm_budget || 4),
    remaining: Number(cfg.daily_llm_budget || 4),
    batch_size: Number(cfg.batch_size || 4),
  };
  const privEnabledDraft = KN_STATE.settingsDraftPrivateEnabled !== null
    ? Boolean(KN_STATE.settingsDraftPrivateEnabled)
    : Boolean(cfg.local_only_channels_enabled);
  const allowlistDraft = Array.isArray(KN_STATE.settingsDraftAllowlist)
    ? KN_STATE.settingsDraftAllowlist
    : (Array.isArray(cfg.local_only_title_allowlist) ? cfg.local_only_title_allowlist : []);
  const allowLowerSet = new Set(allowlistDraft.map((s) => String(s || "").trim().toLowerCase()).filter(Boolean));
  const mergedPrivateChannels = (() => {
    const seen = new Set();
    const out = [];
    (KN_STATE.privateChannels || []).forEach((ch) => {
      const t = String((ch && ch.title) || "").trim();
      if (!t || seen.has(t.toLowerCase())) return;
      seen.add(t.toLowerCase());
      out.push({ title: t, episode_count: Number(ch.episode_count || 0) });
    });
    allowlistDraft.forEach((raw) => {
      const t = String(raw || "").trim();
      if (!t || seen.has(t.toLowerCase())) return;
      seen.add(t.toLowerCase());
      out.push({ title: t, episode_count: 0 });
    });
    return out;
  })();
  const listData = KN_STATE.listData || { items: [], draft_count: 0, archived_count: 0, total: 0 };
  const listItems = Array.isArray(listData.items) ? listData.items : [];
  const card = KN_STATE.selectedCardId ? (KN_STATE.cardCache[KN_STATE.selectedCardId] || null) : null;
  const isDraft = Boolean(card && card.status === "draft");

  // Render active pure-SVG diagram + measure O(1) render time
  let diagramRes = { svg: "", nodeCount: 0 };
  let renderMs = "0.2";
  if (card && window.RawKnowledgeDiagram) {
    const t0 = typeof performance !== "undefined" ? performance.now() : 0;
    if (KN_STATE.diagramView === "infographic") {
      diagramRes = window.RawKnowledgeDiagram.renderInfographic(card, {
        mode: isDraft ? "draft" : "final",
        query: KN_STATE.query,
        selectedItemId: KN_STATE.selectedItemId,
      });
    } else if (KN_STATE.diagramView === "ego") {
      const egoData = KN_STATE.egoCache[card.id] || {
        center: card,
        strong: (card.links || []).filter((l) => l.strength === "strong").slice(0, 4),
        weak: (card.links || []).filter((l) => l.strength === "weak").slice(0, 4),
      };
      diagramRes = window.RawKnowledgeDiagram.renderEgoGraph(egoData, {
        query: KN_STATE.query,
        selectedPeerId: KN_STATE.selectedPeerId,
      });
    } else {
      diagramRes = window.RawKnowledgeDiagram.renderMindTree(card, {
        mode: isDraft ? "draft" : "final",
        collapsedBranches: KN_STATE.collapsedBranches,
        query: KN_STATE.query,
        selectedItemId: KN_STATE.selectedItemId,
      });
    }
    if (typeof performance !== "undefined") {
      renderMs = Math.max(0.1, performance.now() - t0).toFixed(1);
    }
  }

  const headerHtml = `
    <header class="ma-topbar kn-topbar">
      <div class="kn-header-inner">
        <div class="kn-header-l">
          ${renderMemoryPillarsBarHtml("knowledge", { compact: true })}
          <div class="md-seg kn-view-seg" role="tablist" aria-label="知识图视图">
            <button type="button" class="md-seg-btn ${KN_STATE.diagramView === "mindtree" ? "on" : ""}" role="tab" aria-selected="${KN_STATE.diagramView === "mindtree"}" data-kn-action="set-diagram" data-diagram="mindtree">思维脉络图</button>
            <button type="button" class="md-seg-btn ${KN_STATE.diagramView === "infographic" ? "on" : ""}" role="tab" aria-selected="${KN_STATE.diagramView === "infographic"}" data-kn-action="set-diagram" data-diagram="infographic">因果信息图</button>
            <button type="button" class="md-seg-btn ${KN_STATE.diagramView === "ego" ? "on" : ""}" role="tab" aria-selected="${KN_STATE.diagramView === "ego"}" data-kn-action="set-diagram" data-diagram="ego">1-Hop 演化</button>
          </div>
        </div>

        <div class="kn-header-r">
          <div class="mv2-search-pill kn-search-pill">
            <input
              id="knSearchInput"
              class="mv2-search-input"
              type="search"
              value="${esc(KN_STATE.query || "")}"
              placeholder="Search Back 搜结论、课题、观点…"
              aria-label="Search Back 检索知识图卡"
            />
            ${KN_STATE.query ? `<button type="button" class="mv2-search-clear" data-kn-action="clear-search" aria-label="清空搜索">×</button>` : ""}
          </div>
          <button type="button" class="md-btn ${KN_STATE.showCandidates ? "md-btn--tonal" : "md-btn--outlined"} md-btn--compact" data-kn-action="toggle-candidates">+ 选取上下文</button>
          <div class="pop-wrap">
            <button type="button" class="md-btn ${KN_STATE.showSettings ? "md-btn--tonal" : "md-btn--outlined"} md-btn--compact" data-kn-action="toggle-settings">${cfg.enabled === false ? "收口 · 已暂停" : `收口 · ${fmtNum(cfg.idle_minutes || 20)}m`}</button>
            ${KN_STATE.showSettings ? `
              <div class="pop-menu kn-settings-pop" role="dialog" aria-label="知识自动收口设置">
                <div class="kn-pop-title">自动收口、省流合批与输入范围</div>
                <label class="kn-pop-check">
                  <input id="knCfgEnabled" type="checkbox" ${cfg.enabled !== false ? "checked" : ""} />
                  <span><strong>开启自动后台提炼</strong>（关闭后仅手动触发）</span>
                </label>
                <div class="kn-budget-pill tnum">
                  <span>今日 AI 合批：<strong>${fmtNum(budget.used_today || 0)} / ${fmtNum(budget.daily_limit || cfg.daily_llm_budget || 4)}</strong> 次</span>
                  <span>剩余 ${fmtNum(budget.remaining ?? 0)} 次</span>
                </div>
                <div class="kn-pop-row2">
                  <label class="kn-pop-field">
                    <span>每日 AI 上限（次）</span>
                    <input id="knCfgDailyBudget" type="number" min="1" max="30" value="${esc(cfg.daily_llm_budget ?? 4)}" />
                  </label>
                  <label class="kn-pop-field">
                    <span>单次合批条数</span>
                    <input id="knCfgBatchSize" type="number" min="1" max="6" value="${esc(cfg.batch_size ?? 4)}" />
                  </label>
                </div>
                <div class="kn-pop-row3">
                  <label class="kn-pop-field">
                    <span>静默（分）</span>
                    <input id="knCfgIdle" type="number" min="5" max="180" value="${esc(cfg.idle_minutes || 20)}" />
                  </label>
                  <label class="kn-pop-field">
                    <span>兜底（时）</span>
                    <input id="knCfgHour" type="number" min="0" max="23" value="${esc(cfg.nightly_hour ?? 23)}" />
                  </label>
                  <label class="kn-pop-field">
                    <span>分</span>
                    <input id="knCfgMin" type="number" min="0" max="59" value="${esc(cfg.nightly_minute ?? 30)}" />
                  </label>
                </div>
                <div class="kn-pop-sec">输入渠道范围</div>
                <label class="kn-pop-check">
                  <input id="knCfgAiChat" type="checkbox" ${cfg.include_ai_chat !== false ? "checked" : ""} />
                  <span>AI 对话（含编程/任务会话）</span>
                </label>
                <label class="kn-pop-check">
                  <input id="knCfgVoice" type="checkbox" ${cfg.include_voice_clusters !== false ? "checked" : ""} />
                  <span>语音录音独立成卡（15 分钟聚类）</span>
                </label>
                <label class="kn-pop-check">
                  <input id="knCfgBrowser" type="checkbox" ${cfg.include_browser_reads !== false ? "checked" : ""} />
                  <span>网页精读长文独立成卡（≥${fmtNum(cfg.browser_min_chars || 500)} 字）</span>
                </label>
                <label class="kn-pop-check">
                  <input id="knCfgPrivateEnabled" type="checkbox" ${privEnabledDraft ? "checked" : ""} />
                  <span>私密/社交会话按白名单纳入</span>
                </label>
                ${privEnabledDraft ? `
                  <div class="kn-allowlist-wrap">
                    <div class="kn-allowlist-hint">仅勾选的会话进入 0-token 长对话筛选（≥600 字且单条 ≥120 字）</div>
                    <div class="kn-allowlist-box">
                      ${mergedPrivateChannels.length ? mergedPrivateChannels.map((ch) => `
                        <label class="kn-allowlist-item">
                          <input type="checkbox" data-kn-allowlist-title="${esc(ch.title)}" ${allowLowerSet.has(ch.title.toLowerCase()) ? "checked" : ""} />
                          <span class="kn-allowlist-name" title="${esc(ch.title)}">${esc(ch.title)}</span>
                          ${ch.episode_count > 0 ? `<span class="kn-allowlist-cnt tnum">${fmtNum(ch.episode_count)}</span>` : ""}
                        </label>
                      `).join("") : `<div class="kn-allowlist-empty">${KN_STATE.privateChannelsLoaded ? "近 14 天暂未发现本地私密会话标题" : "正在读取可选会话列表…"}</div>`}
                    </div>
                    <input id="knCfgAllowlistExtra" class="kn-allowlist-extra" type="text" value="${esc(KN_STATE.settingsDraftExtraKeywords || "")}" placeholder="手动追加会话关键词（逗号分隔，可选）" />
                  </div>
                ` : ""}
                <label class="kn-pop-field">
                  <span>提炼模式</span>
                  <select id="knCfgRunner">
                    <option value="auto" ${cfg.runner_mode === "auto" ? "selected" : ""}>自动（本机 CLI 合批省流）</option>
                    <option value="deterministic" ${cfg.runner_mode === "deterministic" ? "selected" : ""}>纯本地确定性 0-token 抽取</option>
                    <option value="claude" ${cfg.runner_mode === "claude" ? "selected" : ""}>Claude CLI 无头沙箱</option>
                    <option value="codex" ${cfg.runner_mode === "codex" ? "selected" : ""}>Codex CLI 无头沙箱</option>
                    <option value="gemini" ${cfg.runner_mode === "gemini" ? "selected" : ""}>Gemini CLI 无头沙箱</option>
                    <option value="agy" ${cfg.runner_mode === "agy" ? "selected" : ""}>Antigravity CLI 无头沙箱</option>
                  </select>
                </label>
                <label class="kn-pop-check">
                  <input id="knCfgGit" type="checkbox" ${cfg.git_auto_commit ? "checked" : ""} />
                  <span>收纳后自动 Git commit 独立档案</span>
                </label>
                ${st.skill && st.skill.source_path ? `
                  <button type="button" class="kn-skill-row" data-kn-action="copy-skill-path" data-skill-path="${esc(st.skill.source_path)}" title="点击复制本地 SKILL.md 路径，可直接编辑自定义提炼口味">
                    <span>提炼规范：<code>raw-memory-knowledge/SKILL.md</code></span>
                    <span class="kn-skill-copy">复制路径</span>
                  </button>
                ` : ""}
                <div class="kn-pop-acts">
                  ${Number(listData.draft_count || 0) > 0 ? `
                    <button type="button" class="md-btn md-btn--danger md-btn--compact" data-kn-action="clear-drafts" ${KN_STATE.busyAction ? "disabled" : ""}>${KN_STATE.confirmClearDrafts ? `确认清空 ${fmtNum(listData.draft_count)} 张草稿` : `清空草稿 (${fmtNum(listData.draft_count)})`}</button>
                  ` : ""}
                  <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-kn-action="scan-now" ${KN_STATE.busyAction ? "disabled" : ""}>立即扫描</button>
                  <button type="button" class="md-btn md-btn--filled md-btn--compact" data-kn-action="save-settings">保存</button>
                </div>
              </div>
            ` : ""}
          </div>
          ${card && !isDraft ? `
            <button type="button" class="md-btn md-btn--filled md-btn--compact" data-kn-action="export-png">导出 PNG</button>
          ` : `
            <button type="button" class="md-btn md-btn--tonal md-btn--compact" data-kn-action="scan-now" ${KN_STATE.busyAction ? "disabled" : ""}>${KN_STATE.busyAction === "scan" ? "扫描中…" : "扫描收口"}</button>
          `}
        </div>
      </div>
    </header>
  `;

  const leftRailHtml = `
    <aside class="kn-rail" aria-label="知识卡片索引">
      <div class="kn-rail-filters">
        <div class="md-seg kn-status-seg" role="tablist">
          <button type="button" class="md-seg-btn ${KN_STATE.statusFilter === "all" ? "on" : ""}" data-kn-action="set-status" data-status="all">全部 ${fmtNum((listData.draft_count || 0) + (listData.archived_count || 0))}</button>
          <button type="button" class="md-seg-btn ${KN_STATE.statusFilter === "draft" ? "on" : ""}" data-kn-action="set-status" data-status="draft">待收口 ${fmtNum(listData.draft_count || 0)}</button>
          <button type="button" class="md-seg-btn ${KN_STATE.statusFilter === "archived" ? "on" : ""}" data-kn-action="set-status" data-status="archived">已收纳 ${fmtNum(listData.archived_count || 0)}</button>
        </div>
        <div class="kn-chip-row">
          <button type="button" class="md-chip ${KN_STATE.strengthFilter === "strong" ? "on" : ""}" data-kn-action="toggle-strength" data-strength="strong">强关联</button>
          <button type="button" class="md-chip ${KN_STATE.strengthFilter === "weak" ? "on" : ""}" data-kn-action="toggle-strength" data-strength="weak">弱关联</button>
          <button type="button" class="md-chip ${KN_STATE.sourceFilter === "ai_chat" ? "on" : ""}" data-kn-action="toggle-source" data-source="ai_chat">AI 对话</button>
          <button type="button" class="md-chip ${KN_STATE.sourceFilter === "voice" ? "on" : ""}" data-kn-action="toggle-source" data-source="voice">语音</button>
          <button type="button" class="md-chip ${KN_STATE.sourceFilter === "browser" ? "on" : ""}" data-kn-action="toggle-source" data-source="browser">网页</button>
        </div>
      </div>

      <div class="kn-rail-scroll">
        ${KN_STATE.loading && !listItems.length
          ? `<div class="kn-rail-empty">正在加载知识索引…</div>`
          : (listItems.length
              ? listItems.map((it) => {
                  const isOn = card && card.id === it.id && !KN_STATE.showCandidates;
                  return `
                    <button type="button" class="kn-rail-item ${isOn ? "on" : ""}" data-kn-action="select-card" data-card-id="${esc(it.id)}">
                      <div class="kn-rail-item-top">
                        <span class="kn-rail-title">${esc(it.title)}</span>
                        <span class="kn-state-dot ${it.status === "draft" ? "is-draft" : "is-archived"}" title="${it.status === "draft" ? "待勾选收口" : "已收纳"}"></span>
                      </div>
                      <div class="kn-rail-conc">${esc(it.conclusion)}</div>
                      <div class="kn-rail-meta">
                        <span>${it.card_type_label ? `${esc(it.card_type_label)} · ` : ""}${esc((it.source_labels || []).slice(0, 2).join(" · ") || "上下文")}${it.project ? ` · ${esc(it.project)}` : ""}</span>
                        <span class="tnum">${it.strong_count > 0 ? `强 ${it.strong_count} · ` : ""}${esc(it.date || "")}</span>
                      </div>
                    </button>
                  `;
                }).join("")
              : `<div class="kn-rail-empty">
                   <strong>${KN_STATE.query ? "没有搜到匹配的知识图卡" : "还没有知识图卡"}</strong>
                   <p>${KN_STATE.query ? "试试换个关键词，或清空上方筛选条件。" : "点「扫描收口」自动发现静默超过 20 分钟的多源上下文，或直接挑选近期上下文生成。"}</p>
                 </div>`)}
      </div>
    </aside>
  `;

  let mainStageHtml = "";
  if (KN_STATE.showCandidates) {
    const cands = KN_STATE.candidates || [];
    mainStageHtml = `
      <div class="kn-stage-card kn-cand-panel">
        <div class="kn-stage-head">
          <div>
            <h2 class="kn-stage-title">从全量 Context 选取生成知识图卡</h2>
            <div class="kn-stage-sub">覆盖 AI 对话、语音录音、网页阅读、剪贴板与连接器上下文 · 默认静默 20 分钟自动生成，也可随时手动触发</div>
          </div>
          <div class="kn-stage-acts">
            <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-kn-action="scan-now" ${KN_STATE.busyAction ? "disabled" : ""}>自动扫描已静默</button>
            <button type="button" class="md-btn md-btn--text md-btn--compact" data-kn-action="toggle-candidates">返回图卡</button>
          </div>
        </div>
        <div class="kn-cand-list">
          ${cands.length ? cands.map((c) => `
            <div class="kn-cand-row">
              <div class="kn-cand-info">
                <div class="kn-cand-title">${esc(c.title)}</div>
                <div class="kn-cand-meta">${esc(c.source_label)}${c.project ? ` · ${esc(c.project)}` : ""} · ${fmtNum(c.event_count)} 条记录 · ${c.idle_ready ? `已静默 ${fmtNum(c.idle_minutes_ago)} 分钟` : "近期活跃"}</div>
              </div>
              <button
                type="button"
                class="md-btn md-btn--tonal md-btn--compact"
                data-kn-action="gen-candidate"
                data-episode-id="${esc(c.episode_id || "")}"
                data-voice-cluster-id="${esc(c.voice_cluster_id || "")}"
                data-raw-id="${esc(c.raw_id || "")}"
                data-allow-local-only="${c.allow_local_only_override ? "1" : ""}"
                ${KN_STATE.busyAction ? "disabled" : ""}
              >生成重点图</button>
            </div>
          `).join("") : `<div class="kn-empty-stage">近 72 小时暂无未整理的上下文候选。与 AI 对话、录音或精读文章后，静默 20 分钟将自动出现在这里。</div>`}
        </div>
      </div>
    `;
  } else if (card) {
    const accCnt = (card.items || []).filter((x) => x.state === "accepted").length;
    mainStageHtml = `
      <div class="kn-stage-card">
        <div class="kn-stage-head">
          <div class="kn-stage-head-l">
            <div class="kn-stage-title-row">
              <h2 class="kn-stage-title" title="${esc(card.title)}">${esc(card.title)}</h2>
              <span class="kn-pill-tag ${isDraft ? "is-warn" : "is-ok"}">${isDraft ? "待勾选收口" : "已收纳"}</span>
              ${card.card_type_label ? `<span class="kn-pill-tag is-accent">${esc(card.card_type_label)}</span>` : ""}
              ${card.project ? `<span class="kn-pill-tag">${esc(card.project)}</span>` : ""}
              ${(card.source_labels || []).map((s) => `<span class="kn-pill-tag">${esc(s)}</span>`).join("")}
            </div>
            <div class="kn-stage-sub tnum">
              ${esc(card.date)} · 已选 ${fmtNum(accCnt)}/${fmtNum((card.items || []).length)} 条要点 · ${card.extractor && card.extractor !== "deterministic" ? `AI 提炼 (${esc(card.extractor)})` : "基础抽取"} · SVG ${esc(renderMs)} ms
            </div>
          </div>
          <div class="kn-stage-acts">
            ${isDraft ? `<button type="button" class="md-btn ${card.extractor === "deterministic" ? "md-btn--tonal" : "md-btn--outlined"} md-btn--compact" data-kn-action="resynthesize-card" data-card-id="${esc(card.id)}" ${KN_STATE.busyAction ? "disabled" : ""}>${KN_STATE.busyAction === "resynth" ? "提炼中…" : "AI 提炼"}</button>` : ""}
            <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-kn-action="toggle-markdown">本地 .md</button>
            <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-kn-action="export-svg">SVG</button>
            ${isDraft ? `<button type="button" class="md-btn md-btn--outlined md-btn--compact" data-kn-action="export-png">PNG</button>` : ""}
            ${!isDraft ? `<button type="button" class="md-btn md-btn--text md-btn--compact" data-kn-action="reopen-card" data-card-id="${esc(card.id)}">调整勾选</button>` : ""}
          </div>
        </div>

        <div class="kn-canvas-stage">
          <div class="kn-svg-viewport" id="knSvgViewport" data-kn-backdrop="1">
            ${diagramRes.svg}
          </div>
          ${_knRenderOverlayDrawerHtml(card)}
        </div>

        ${isDraft ? `
          <div class="kn-draft-bar">
            <div class="kn-draft-bar-l">
              <input id="knNoteInput" class="kn-note-input" type="text" value="${esc(KN_STATE.noteDraft || "")}" placeholder="顺手补一句个人思考或批注（可选）…" aria-label="个人批注" />
              <label class="kn-sync-check">
                <input id="knSyncAiCheck" type="checkbox" ${KN_STATE.syncToAiDraft ? "checked" : ""} />
                <span>顺便同步给 AI 记住</span>
              </label>
            </div>
            <div class="kn-draft-bar-r">
              <button type="button" class="md-btn md-btn--text md-btn--compact" data-kn-action="bulk-select" data-mode="smart">预选核心</button>
              <button type="button" class="md-btn md-btn--text md-btn--compact" data-kn-action="bulk-select" data-mode="none">清空</button>
              <button type="button" class="md-btn md-btn--danger md-btn--compact" data-kn-action="dismiss-card" data-card-id="${esc(card.id)}" ${KN_STATE.busyAction ? "disabled" : ""}>忽略</button>
              <button type="button" class="md-btn md-btn--filled md-btn--compact" data-kn-action="archive-card" data-card-id="${esc(card.id)}" ${KN_STATE.busyAction || accCnt === 0 ? "disabled" : ""}>${KN_STATE.busyAction === "archive" ? "收纳中…" : `收纳并生成重点图 (${fmtNum(accCnt)}) ✓`}</button>
            </div>
          </div>
        ` : ""}

        ${_knRenderQuietFooterHtml(card)}
      </div>
    `;
  } else {
    mainStageHtml = `
      <div class="kn-stage-card kn-empty-hero">
        <h2>「知识」—— 面向你的认知沉淀与 Search Back</h2>
        <p>自动剥离杂乱的项目流水账与工程日志，把分散在 AI 讨论、语音思考和深度阅读里的概念、底层机理、可复用原则与个人感受，提炼成清晰可勾选的纯矢量知识图卡，沉淀进本地独立 Markdown 与 1-Hop 认知演化网。</p>
        <div class="kn-empty-acts">
          <button type="button" class="md-btn md-btn--filled md-btn--compact" data-kn-action="scan-now" ${KN_STATE.busyAction ? "disabled" : ""}>扫描并生成近期图卡</button>
          <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-kn-action="toggle-candidates">手动选取上下文</button>
        </div>
      </div>
    `;
  }

  const html = `
    <div class="kn-shell">
      ${headerHtml}
      <div class="kn-body">
        ${leftRailHtml}
        <div class="kn-main-col">
          <div class="kn-main-scroll">${mainStageHtml}</div>
        </div>
      </div>
    </div>
  `;

  if (typeof patchInnerHtmlPreservingState === "function") {
    patchInnerHtmlPreservingState(el, html);
  } else {
    el.innerHTML = html;
  }
  _knBindEvents(el);
}

function _knBindEvents(host) {
  if (!host || host.dataset.knBound === "1") return;
  host.dataset.knBound = "1";

  host.addEventListener("input", (ev) => {
    const t = ev.target;
    if (!(t instanceof Element)) return;
    if (t.id === "knSearchInput") {
      KN_STATE.query = t.value;
      clearTimeout(_knSearchTimer);
      _knSearchTimer = setTimeout(() => loadKnowledge({ silent: true }), 180);
    } else if (t.id === "knVaultSearchInput") {
      KN_STATE.vaultQuery = t.value;
      clearTimeout(_knSearchTimer);
      _knSearchTimer = setTimeout(() => loadKnowledgeVaultOverview(), 160);
    } else if (t.id === "knVaultPathOnboard") {
      KN_STATE.vaultPathDraft = t.value;
    } else if (t.id === "knNoteInput") {
      KN_STATE.noteDraft = t.value;
    } else if (t.id === "knCfgAllowlistExtra") {
      KN_STATE.settingsDraftExtraKeywords = t.value;
    }
  });

  host.addEventListener("change", (ev) => {
    const t = ev.target;
    if (!(t instanceof Element)) return;
    if (t.id === "knSyncAiCheck") {
      KN_STATE.syncToAiDraft = Boolean(t.checked);
    } else if (t.id === "knVaultCfgMode") {
      KN_STATE.vaultTriggerModeDraft = String(t.value || "manual");
      renderKnowledge();
    } else if (t.hasAttribute("data-kn-vault-target")) {
      const rp = String(t.getAttribute("data-kn-vault-target") || "");
      if (rp) {
        KN_STATE.vaultSelectedTargets[rp] = Boolean(t.checked);
        renderKnowledge();
      }
    } else if (t.id === "knCfgPrivateEnabled") {
      KN_STATE.settingsDraftPrivateEnabled = Boolean(t.checked);
      if (KN_STATE.settingsDraftPrivateEnabled && !KN_STATE.privateChannelsLoaded) {
        loadKnowledgePrivateChannels(false).then(() => {
          if (KN_STATE.showSettings) renderKnowledge();
        });
      }
      renderKnowledge();
    } else if (t.hasAttribute("data-kn-allowlist-title")) {
      const title = String(t.getAttribute("data-kn-allowlist-title") || "").trim();
      const curCfg = (KN_STATE.status && KN_STATE.status.config) || {};
      const list = Array.isArray(KN_STATE.settingsDraftAllowlist)
        ? [...KN_STATE.settingsDraftAllowlist]
        : [...(curCfg.local_only_title_allowlist || [])];
      const low = title.toLowerCase();
      const filtered = list.filter((x) => String(x || "").trim().toLowerCase() !== low);
      if (t.checked && title) filtered.push(title);
      KN_STATE.settingsDraftAllowlist = filtered;
    }
  });

  host.addEventListener("keydown", (ev) => {
    if (STATE.tab !== "knowledge") return;
    const t = ev.target;
    if (t instanceof Element && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT")) {
      if (t.id === "knNoteInput" && (ev.metaKey || ev.ctrlKey) && ev.key === "Enter" && KN_STATE.selectedCardId) {
        ev.preventDefault();
        archiveActiveKnowledgeCard(KN_STATE.selectedCardId);
      }
      return;
    }
    const card = KN_STATE.selectedCardId ? KN_STATE.cardCache[KN_STATE.selectedCardId] : null;
    if (!card || !Array.isArray(card.items) || !card.items.length) return;
    if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
      ev.preventDefault();
      const idx = card.items.findIndex((x) => x.id === KN_STATE.selectedItemId);
      const nextIdx = ev.key === "ArrowDown"
        ? (idx < 0 ? 0 : (idx + 1) % card.items.length)
        : (idx <= 0 ? card.items.length - 1 : idx - 1);
      KN_STATE.selectedItemId = card.items[nextIdx].id;
      renderKnowledge();
    } else if (ev.key === " " && card.status === "draft" && KN_STATE.selectedItemId) {
      ev.preventDefault();
      toggleKnowledgeItemState(card.id, KN_STATE.selectedItemId);
    } else if ((ev.metaKey || ev.ctrlKey) && ev.key === "Enter" && card.status === "draft") {
      ev.preventDefault();
      archiveActiveKnowledgeCard(card.id);
    }
  });

  host.addEventListener("click", (ev) => {
    const target = ev.target;
    if (!(target instanceof Element)) return;

    const pillarBtn = target.closest("[data-pillar-jump]");
    if (pillarBtn && host.contains(pillarBtn)) {
      _knOpenPillar(pillarBtn.dataset.pillarJump || "knowledge");
      return;
    }

    const actEl = target.closest("[data-kn-action]");
    if (!actEl || !host.contains(actEl)) {
      // Clicking empty canvas backdrop closes open floating inspector drawer cleanly without shifting SVG
      if (KN_STATE.inspectorMode !== "guide" && target.closest("[data-kn-backdrop='1']")) {
        KN_STATE.inspectorMode = "guide";
        KN_STATE.selectedItemId = null;
        KN_STATE.selectedPeerId = null;
        renderKnowledge();
      }
      return;
    }
    const act = actEl.dataset.knAction;

    if (act === "set-diagram") {
      KN_STATE.diagramView = actEl.dataset.diagram || "mindtree";
      KN_STATE.showCandidates = false;
      if (KN_STATE.diagramView === "ego" && KN_STATE.selectedCardId) {
        loadKnowledgeEgo(KN_STATE.selectedCardId).then(() => renderKnowledge());
      } else {
        renderKnowledge();
      }
    } else if (act === "set-status") {
      KN_STATE.statusFilter = actEl.dataset.status || "all";
      loadKnowledge({ silent: true });
    } else if (act === "toggle-strength") {
      const val = actEl.dataset.strength || "";
      KN_STATE.strengthFilter = KN_STATE.strengthFilter === val ? "" : val;
      loadKnowledge({ silent: true });
    } else if (act === "toggle-source") {
      const val = actEl.dataset.source || "";
      KN_STATE.sourceFilter = KN_STATE.sourceFilter === val ? "" : val;
      loadKnowledge({ silent: true });
    } else if (act === "clear-search") {
      KN_STATE.query = "";
      loadKnowledge({ silent: true });
    } else if (act === "select-card") {
      const cid = actEl.dataset.cardId || "";
      KN_STATE.showCandidates = false;
      KN_STATE.selectedItemId = null;
      KN_STATE.selectedPeerId = null;
      KN_STATE.inspectorMode = "guide";
      loadKnowledgeCardDetail(cid);
    } else if (act === "toggle-branch") {
      const bid = actEl.dataset.branchId || "";
      if (bid) {
        KN_STATE.collapsedBranches[bid] = !KN_STATE.collapsedBranches[bid];
        renderKnowledge();
      }
    } else if (act === "toggle-item") {
      ev.stopPropagation();
      const iid = actEl.dataset.itemId || "";
      if (KN_STATE.selectedCardId && iid) {
        toggleKnowledgeItemState(KN_STATE.selectedCardId, iid);
      }
    } else if (act === "click-node") {
      const iid = actEl.dataset.itemId || "";
      const card = KN_STATE.selectedCardId ? KN_STATE.cardCache[KN_STATE.selectedCardId] : null;
      if (card && iid) {
        if (KN_STATE.inspectorMode === "evidence" && KN_STATE.selectedItemId === iid) {
          KN_STATE.inspectorMode = "guide";
          KN_STATE.selectedItemId = null;
          renderKnowledge();
        } else {
          loadKnowledgeEvidence(card.id, iid);
        }
      }
    } else if (act === "click-link") {
      const pid = actEl.dataset.peerId || "";
      if (pid) {
        KN_STATE.selectedPeerId = pid;
        KN_STATE.inspectorMode = "evolution";
        renderKnowledge();
      }
    } else if (act === "jump-peer-ego") {
      const pid = actEl.dataset.peerId || "";
      if (pid) {
        KN_STATE.diagramView = "ego";
        KN_STATE.selectedPeerId = null;
        KN_STATE.inspectorMode = "guide";
        loadKnowledgeCardDetail(pid, { force: true });
      }
    } else if (act === "open-peer-card") {
      const pid = actEl.dataset.peerId || "";
      if (pid) {
        KN_STATE.diagramView = "mindtree";
        KN_STATE.selectedPeerId = null;
        KN_STATE.inspectorMode = "guide";
        loadKnowledgeCardDetail(pid, { force: true });
      }
    } else if (act === "toggle-candidates") {
      KN_STATE.showCandidates = !KN_STATE.showCandidates;
      if (KN_STATE.showCandidates) {
        loadKnowledgeCandidates().then(() => renderKnowledge());
      } else {
        renderKnowledge();
      }
    } else if (act === "toggle-settings") {
      KN_STATE.showSettings = !KN_STATE.showSettings;
      KN_STATE.confirmClearDrafts = false;
      if (KN_STATE.showSettings) {
        const curCfg = (KN_STATE.status && KN_STATE.status.config) || {};
        KN_STATE.settingsDraftPrivateEnabled = Boolean(curCfg.local_only_channels_enabled);
        KN_STATE.settingsDraftAllowlist = Array.isArray(curCfg.local_only_title_allowlist)
          ? [...curCfg.local_only_title_allowlist]
          : [];
        KN_STATE.settingsDraftExtraKeywords = "";
        loadKnowledgePrivateChannels(false).then(() => {
          if (KN_STATE.showSettings) renderKnowledge();
        });
      } else {
        KN_STATE.settingsDraftPrivateEnabled = null;
        KN_STATE.settingsDraftAllowlist = null;
        KN_STATE.settingsDraftExtraKeywords = "";
      }
      renderKnowledge();
    } else if (act === "vault-cat") {
      KN_STATE.vaultCategory = actEl.dataset.cat || "all";
      if (KN_STATE.vaultCategory === "logs") renderKnowledge();
      else loadKnowledgeVaultOverview();
    } else if (act === "vault-clear-search") {
      KN_STATE.vaultQuery = "";
      loadKnowledgeVaultOverview();
    } else if (act === "vault-jump-term") {
      KN_STATE.vaultCategory = "all";
      KN_STATE.vaultQuery = actEl.dataset.term || "";
      loadKnowledgeVaultOverview();
    } else if (act === "vault-open") {
      openVaultInApp(actEl.dataset.relPath || "", actEl.dataset.openMode || "obsidian");
    } else if (act === "vault-bind-onboard") {
      const inp = document.getElementById("knVaultPathOnboard");
      bindOrInitVault(inp ? inp.value : KN_STATE.vaultPathDraft, false);
    } else if (act === "vault-init-onboard") {
      const inp = document.getElementById("knVaultPathOnboard");
      bindOrInitVault(inp ? inp.value : KN_STATE.vaultPathDraft, true);
    } else if (act === "vault-toggle-lint") {
      KN_STATE.vaultShowLintDetails = !KN_STATE.vaultShowLintDetails;
      renderKnowledge();
    } else if (act === "vault-toggle-expand") {
      const rp = actEl.dataset.relPath || "";
      if (rp) {
        KN_STATE.vaultExpandedPages[rp] = !KN_STATE.vaultExpandedPages[rp];
        renderKnowledge();
      }
    } else if (act === "vault-staging-tab") {
      KN_STATE.vaultStagingTab = actEl.dataset.tabName || "vault";
      renderKnowledge();
    } else if (act === "vault-stage-raw") {
      stageRawCandidateToVault({
        episodeId: actEl.dataset.episodeId || "",
        voiceClusterId: actEl.dataset.voiceClusterId || "",
        rawId: actEl.dataset.rawId || "",
        allowLocalOnly: actEl.dataset.allowLocalOnly === "1",
        triggerIngest: actEl.dataset.triggerIngest === "1",
      });
    } else if (act === "vault-trigger") {
      runVaultAgentTrigger(actEl.dataset.triggerAction || "ingest");
    } else if (act === "vault-save-settings") {
      saveVaultTriggerAndContextSettings();
    } else if (act === "vault-refresh") {
      loadKnowledgeVaultOverview();
    } else if (act === "save-settings") {
      saveKnowledgeSettingsForm();
    } else if (act === "clear-drafts") {
      if (!KN_STATE.confirmClearDrafts) {
        KN_STATE.confirmClearDrafts = true;
        renderKnowledge();
      } else {
        clearAllKnowledgeDrafts();
      }
    } else if (act === "scan-now") {
      triggerKnowledgeScan("idle_timeout");
    } else if (act === "gen-candidate") {
      openKnowledgeForCandidate({
        episodeId: actEl.dataset.episodeId || "",
        voiceClusterId: actEl.dataset.voiceClusterId || "",
        rawId: actEl.dataset.rawId || "",
        allowLocalOnly: actEl.dataset.allowLocalOnly === "1",
      });
    } else if (act === "gen-episode") {
      openKnowledgeForEpisode(actEl.dataset.episodeId || "");
    } else if (act === "bulk-select") {
      if (KN_STATE.selectedCardId) bulkSelectKnowledgeItems(KN_STATE.selectedCardId, actEl.dataset.mode || "smart");
    } else if (act === "archive-card") {
      archiveActiveKnowledgeCard(actEl.dataset.cardId || KN_STATE.selectedCardId || "");
    } else if (act === "resynthesize-card") {
      resynthesizeActiveKnowledgeCard(actEl.dataset.cardId || KN_STATE.selectedCardId || "");
    } else if (act === "reopen-card") {
      reopenActiveKnowledgeCard(actEl.dataset.cardId || KN_STATE.selectedCardId || "");
    } else if (act === "dismiss-card") {
      dismissActiveKnowledgeCard(actEl.dataset.cardId || KN_STATE.selectedCardId || "");
    } else if (act === "toggle-markdown") {
      KN_STATE.inspectorMode = KN_STATE.inspectorMode === "markdown" ? "guide" : "markdown";
      renderKnowledge();
    } else if (act === "copy-markdown") {
      const card = KN_STATE.selectedCardId ? KN_STATE.cardCache[KN_STATE.selectedCardId] : null;
      if (card && card.markdown_preview) {
        if (typeof copyTextVal === "function") copyTextVal(card.markdown_preview, "已复制 Markdown 档案");
        else if (navigator.clipboard) navigator.clipboard.writeText(card.markdown_preview).then(() => showToast("已复制 Markdown 档案")).catch(() => {});
      }
    } else if (act === "close-inspector") {
      KN_STATE.inspectorMode = "guide";
      KN_STATE.selectedItemId = null;
      KN_STATE.selectedPeerId = null;
      renderKnowledge();
    } else if (act === "copy-skill-path") {
      const sp = actEl.dataset.skillPath || "";
      if (sp) {
        if (typeof copyTextVal === "function") copyTextVal(sp, "已复制本地 SKILL.md 路径");
        else if (navigator.clipboard) navigator.clipboard.writeText(sp).then(() => showToast("已复制本地 SKILL.md 路径")).catch(() => {});
      }
    } else if (act === "export-png" || act === "export-svg") {
      const svgEl = host.querySelector("#knSvgViewport svg");
      const card = KN_STATE.selectedCardId ? KN_STATE.cardCache[KN_STATE.selectedCardId] : null;
      if (svgEl && window.RawKnowledgeDiagram) {
        window.RawKnowledgeDiagram.exportDiagram(
          svgEl,
          act === "export-svg" ? "svg" : "png",
          (card && card.title) || "knowledge-map",
        );
        showToast(act === "export-svg" ? "已导出矢量 SVG" : "已导出高清 2x PNG 图片");
      }
    }
  });
}
