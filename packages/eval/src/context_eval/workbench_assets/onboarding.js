// ==================== Complete 4-Step First-Run Onboarding (with Open Skill Exposure) ====================
const ONBOARDING_STATE = {
  loaded: false,
  open: false,
  step: 1, // 1..4
  completed: false,
  dismissed: false,
  shouldAutoShow: false,
  summary: {},
  nativePerms: null,
  syncingAiChat: false,
  installingClientId: "",
  step4Mode: "auto", // "auto" | "extract" | "intro"
  goalDraft: "",
  extractRunning: false,
  extractStatusText: "",
  extractPollTimer: null,
  introRole: "",
  introPrefs: "",
  introProjects: "",
  introSaving: false,
  previewMemories: [],
  telemetryChoice: null, // null | true | false
  telemetryPreviewJson: "",
  telemetryShowPreview: false,
};

const _OB_TEST_PROMPT = "请先查一下 Raw Memory：你记得我目前的偏好和正在推进的项目吗？";

async function loadOnboardingState(force = false) {
  if (ONBOARDING_STATE.loaded && !force) return ONBOARDING_STATE;
  try {
    const res = await fetch("/api/v1/onboarding/state");
    if (!res.ok) return ONBOARDING_STATE;
    const data = await res.json();
    ONBOARDING_STATE.loaded = true;
    ONBOARDING_STATE.completed = Boolean(data.completed);
    ONBOARDING_STATE.dismissed = Boolean(data.dismissed);
    ONBOARDING_STATE.shouldAutoShow = Boolean(data.should_auto_show);
    ONBOARDING_STATE.summary = data.summary || {};
    if (!ONBOARDING_STATE.open && Number(data.current_step) >= 1 && Number(data.current_step) <= 4) {
      ONBOARDING_STATE.step = Number(data.current_step);
    }
    if (!ONBOARDING_STATE.goalDraft && data.summary && data.summary.curator_default_goal) {
      ONBOARDING_STATE.goalDraft = String(data.summary.curator_default_goal);
    }
  } catch (_) {}
  return ONBOARDING_STATE;
}

async function _persistOnboardingState(patch) {
  try {
    await fetch("/api/v1/onboarding/state", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch),
    });
  } catch (_) {}
}

async function _refreshOnboardingNativePerms() {
  if (typeof hasNativeActionBridge !== "function" || !hasNativeActionBridge()) return;
  try {
    const res = await callNativeAction("getStatus", {}, 3000);
    if (res && res.permissions) {
      ONBOARDING_STATE.nativePerms = res.permissions;
      if (ONBOARDING_STATE.open && ONBOARDING_STATE.step === 2) {
        renderOnboardingOverlay();
      }
    }
  } catch (_) {}
}

async function initOnboardingOnBoot() {
  const st = await loadOnboardingState(true);
  if (st.shouldAutoShow) {
    openOnboardingOverlay(st.step || 1);
  }
}

async function openOnboardingOverlay(startStep) {
  await loadOnboardingState(true);
  if (typeof loadSkillsLibrary === "function" && (!SKILLS_CENTER_STATE || !SKILLS_CENTER_STATE.loaded)) {
    loadSkillsLibrary(false);
  }
  if (typeof loadAgents === "function" && !STATE.agents) {
    Promise.resolve(loadAgents()).then(() => {
      if (ONBOARDING_STATE.open) renderOnboardingOverlay();
    });
  }
  if (typeof startStep === "number" && startStep >= 1 && startStep <= 4) {
    ONBOARDING_STATE.step = startStep;
  } else if (ONBOARDING_STATE.completed) {
    ONBOARDING_STATE.step = 1;
  }
  if (typeof STATE !== "undefined" && STATE && STATE.cmdkOpen && typeof closeCmdK === "function") {
    closeCmdK();
  }
  ONBOARDING_STATE.open = true;
  document.body.classList.toggle("has-ob-open", true);
  _refreshOnboardingNativePerms();
  if (ONBOARDING_STATE.step === 4 && !ONBOARDING_STATE.telemetryPreviewJson) {
    _obLoadTelemetryPreview();
  }
  renderOnboardingOverlay();
}

function closeOnboardingOverlay(markDismissed = false) {
  if (ONBOARDING_STATE.extractPollTimer) {
    clearInterval(ONBOARDING_STATE.extractPollTimer);
    ONBOARDING_STATE.extractPollTimer = null;
  }
  ONBOARDING_STATE.extractRunning = false;
  ONBOARDING_STATE.open = false;
  document.body.classList.toggle("has-ob-open", false);
  if (markDismissed && !ONBOARDING_STATE.completed) {
    ONBOARDING_STATE.dismissed = true;
    _persistOnboardingState({ dismissed: true, current_step: ONBOARDING_STATE.step });
  }
  const host = document.getElementById("onboardingOverlay");
  if (host) host.classList.add("hidden");
}

async function _obLoadTelemetryPreview() {
  try {
    const res = await fetch("/api/v1/telemetry/status");
    if (!res.ok) return;
    const data = await res.json();
    if (data && data.ok) {
      ONBOARDING_STATE.telemetryPreviewJson = String(data.preview_json || "");
      ONBOARDING_STATE.telemetryEnvDisabled = Boolean(data.env_disabled);
      if (data.decided && ONBOARDING_STATE.telemetryChoice === null) {
        ONBOARDING_STATE.telemetryChoice = Boolean(data.configured_enabled);
      }
      if (ONBOARDING_STATE.open && ONBOARDING_STATE.step === 4) renderOnboardingOverlay();
    }
  } catch (_) {}
}

async function finishOnboardingFlow() {
  if (typeof ONBOARDING_STATE.telemetryChoice === "boolean") {
    try {
      const r = await fetch("/api/v1/telemetry/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: ONBOARDING_STATE.telemetryChoice }),
      });
      if (r.ok && typeof STATE !== "undefined" && STATE) {
        const d = await r.json().catch(() => null);
        if (d && d.ok) STATE.telemetry = d;
      }
    } catch (_) {}
  }
  ONBOARDING_STATE.completed = true;
  ONBOARDING_STATE.dismissed = false;
  await _persistOnboardingState({ completed: true, dismissed: false, current_step: 4 });
  if (typeof dismissQuickStart === "function") {
    try { localStorage.setItem("rawmemory_quickstart_dismissed_v1", "1"); } catch (_) {}
  }
  closeOnboardingOverlay(false);
  if (typeof switchTab === "function") switchTab("today");
  if (typeof reloadAll === "function") reloadAll(false);
  showToast("欢迎使用 Raw Memory · 所有数据保存在本机，随时可在左下角重开引导");
}

function setOnboardingStep(nextStep) {
  const clamped = Math.max(1, Math.min(4, Number(nextStep || 1)));
  ONBOARDING_STATE.step = clamped;
  // Do not clobber implicit `completed: true` for existing users revisiting onboarding
  if (!ONBOARDING_STATE.completed) {
    _persistOnboardingState({ current_step: clamped });
  }
  if (clamped === 2) _refreshOnboardingNativePerms();
  if (clamped === 3 && typeof loadAgents === "function") {
    Promise.resolve(loadAgents()).then(() => {
      if (ONBOARDING_STATE.open && ONBOARDING_STATE.step === 3) renderOnboardingOverlay();
    });
  }
  if (clamped === 4 && typeof loadSkillsLibrary === "function" && !SKILLS_CENTER_STATE.loaded) {
    loadSkillsLibrary(false);
  }
  if (clamped === 4 && !ONBOARDING_STATE.telemetryPreviewJson) {
    _obLoadTelemetryPreview();
  }
  renderOnboardingOverlay();
}

async function _obSyncAiChatNow() {
  if (ONBOARDING_STATE.syncingAiChat) return;
  ONBOARDING_STATE.syncingAiChat = true;
  renderOnboardingOverlay();
  try {
    const res = await fetch("/api/channels/sync", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ collector: "ai_chat", since_days: 14.0 }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "同步失败");
    const created = Number((data.report && data.report.created) || 0);
    await loadOnboardingState(true);
    if (typeof loadChannels === "function") loadChannels();
    showToast(created > 0 ? `已扫描到 ${created} 条新增 AI 对话记录` : "本机 AI 对话记录已是最新");
  } catch (err) {
    showToast("同步失败：" + String(err.message || err));
  } finally {
    ONBOARDING_STATE.syncingAiChat = false;
    renderOnboardingOverlay();
  }
}

async function _obInstallAgent(clientId, clientName) {
  if (!clientId || ONBOARDING_STATE.installingClientId) return;
  ONBOARDING_STATE.installingClientId = clientId;
  renderOnboardingOverlay();
  try {
    if (typeof installAgentClient === "function") {
      await installAgentClient(clientId, clientName);
    }
    await loadOnboardingState(true);
    if (typeof loadSkillsLibrary === "function") loadSkillsLibrary(true);
  } finally {
    ONBOARDING_STATE.installingClientId = "";
    renderOnboardingOverlay();
  }
}

async function _obCopySkillById(skillId) {
  let list = (typeof SKILLS_CENTER_STATE !== "undefined" && SKILLS_CENTER_STATE.items) || [];
  if (!list.length && typeof loadSkillsLibrary === "function") {
    list = await loadSkillsLibrary(true);
  }
  const hit = list.find((x) => x && x.id === skillId) || list[0];
  if (!hit || !hit.raw_markdown) {
    showToast("Skill 尚未加载完成，请稍后再试");
    return;
  }
  if (typeof _skcCopyText === "function") {
    await _skcCopyText(hit.raw_markdown, `已复制 ${hit.id}/SKILL.md，可直接粘贴到任意 AI 工具`);
  }
}

async function _obRunFirstExtraction() {
  if (ONBOARDING_STATE.extractRunning) return;
  const totalEvCnt = Number((ONBOARDING_STATE.summary || {}).total_events || 0);
  if (totalEvCnt <= 0) {
    showToast("当前本机暂无历史素材，可改用「20 秒手动写 1 条自我介绍」立即生效");
    return;
  }
  const goalEl = document.getElementById("ob_goal_input");
  const goal = goalEl ? String(goalEl.value || "").trim() : String(ONBOARDING_STATE.goalDraft || "").trim();
  ONBOARDING_STATE.goalDraft = goal;
  ONBOARDING_STATE.extractRunning = true;
  ONBOARDING_STATE.extractStatusText = "Agent 正在读取整理 Skill 护栏并构造本轮提取方案…";
  renderOnboardingOverlay();
  try {
    const res = await fetch("/api/v1/dream/run-now", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ force: true, dry_run: false, goal: goal || null }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "启动提炼失败");
    if (ONBOARDING_STATE.extractPollTimer) clearInterval(ONBOARDING_STATE.extractPollTimer);
    let ticks = 0;
    ONBOARDING_STATE.extractPollTimer = setInterval(async () => {
      ticks += 1;
      try {
        const stRes = await fetch("/api/v1/dream/config");
        if (!stRes.ok) return;
        const stData = await stRes.json();
        if (!stData.running_now || ticks >= 45) {
          clearInterval(ONBOARDING_STATE.extractPollTimer);
          ONBOARDING_STATE.extractPollTimer = null;
          ONBOARDING_STATE.extractRunning = false;
          const lr = stData.latest_run || {};
          if (lr.status === "succeeded") {
            ONBOARDING_STATE.extractStatusText = `已完成首轮提炼 · +${lr.memories_added || 0} 条记忆 / +${lr.decisions_added || 0} 条决策${lr.plan_summary ? `（${lr.plan_summary.slice(0, 72)}）` : ""}`;
            await _obFetchLatestPreviewMemories();
            await loadOnboardingState(true);
          } else {
            ONBOARDING_STATE.extractStatusText = lr.error_message
              ? `未能自动完成：${lr.error_message}（你可以先用「20 秒手动写一条」立即生效）`
              : "整理已结束，如暂无新增可直接用「20 秒手动写一条」建立首批记忆";
          }
          renderOnboardingOverlay();
        }
      } catch (_) {}
    }, 2500);
  } catch (err) {
    ONBOARDING_STATE.extractRunning = false;
    ONBOARDING_STATE.extractStatusText = `启动失败：${String(err.message || err)}（可先切到「手动写一条自我介绍」立即见效）`;
    renderOnboardingOverlay();
  }
}

async function _obFetchLatestPreviewMemories() {
  try {
    const res = await fetch("/api/memory/atlas?limit=5");
    if (!res.ok) return;
    const data = await res.json();
    const mems = Array.isArray(data.memories) ? data.memories : [];
    ONBOARDING_STATE.previewMemories = mems.slice(0, 3);
  } catch (_) {}
}

async function _obSubmitQuickIntro() {
  if (ONBOARDING_STATE.introSaving) return;
  const role = String((document.getElementById("ob_intro_role") || {}).value ?? ONBOARDING_STATE.introRole).trim();
  const prefs = String((document.getElementById("ob_intro_prefs") || {}).value ?? ONBOARDING_STATE.introPrefs).trim();
  const projs = String((document.getElementById("ob_intro_projects") || {}).value ?? ONBOARDING_STATE.introProjects).trim();
  ONBOARDING_STATE.introRole = role;
  ONBOARDING_STATE.introPrefs = prefs;
  ONBOARDING_STATE.introProjects = projs;
  if (!role && !prefs && !projs) {
    showToast("至少填 1 项就能生成你的第一条专属记忆");
    return;
  }
  ONBOARDING_STATE.introSaving = true;
  renderOnboardingOverlay();
  try {
    const res = await fetch("/api/v1/onboarding/quick-intro", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ role, preferences: prefs, projects: projs }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "写入失败");
    ONBOARDING_STATE.previewMemories = Array.isArray(data.memories) ? data.memories : [];
    ONBOARDING_STATE.extractStatusText = `已立刻生成 ${data.created_count || ONBOARDING_STATE.previewMemories.length} 条专属记忆（已附原文出处并写入本地记忆库）`;
    await loadOnboardingState(true);
    showToast("首批记忆已生效，现在可以去 AI 里试试看");
  } catch (err) {
    showToast("生成失败：" + String(err.message || err));
  } finally {
    ONBOARDING_STATE.introSaving = false;
    renderOnboardingOverlay();
  }
}

function _bindOnboardingEvents(host) {
  if (!host || host.dataset.obBound === "1") return;
  host.dataset.obBound = "1";

  host.addEventListener("input", (ev) => {
    const t = ev.target;
    if (!(t instanceof Element)) return;
    if (t.id === "ob_goal_input") ONBOARDING_STATE.goalDraft = String(t.value || "");
    else if (t.id === "ob_intro_role") ONBOARDING_STATE.introRole = String(t.value || "");
    else if (t.id === "ob_intro_prefs") ONBOARDING_STATE.introPrefs = String(t.value || "");
    else if (t.id === "ob_intro_projects") ONBOARDING_STATE.introProjects = String(t.value || "");
  });

  host.addEventListener("click", (ev) => {
    const btn = ev.target instanceof Element ? ev.target.closest("[data-ob-action]") : null;
    if (!btn || !host.contains(btn)) return;
    const act = btn.dataset.obAction;
    if (act === "skip") {
      closeOnboardingOverlay(true);
    } else if (act === "go-step") {
      setOnboardingStep(Number(btn.dataset.step || 1));
    } else if (act === "finish") {
      finishOnboardingFlow();
    } else if (act === "sync-ai-chat") {
      _obSyncAiChatNow();
    } else if (act === "jump-tab") {
      const tab = btn.dataset.tab || "today";
      const sub = btn.dataset.sub || "";
      const ch = btn.dataset.channel || undefined;
      closeOnboardingOverlay(false);
      if (tab === "agents" && sub && typeof _getChubState === "function") {
        _getChubState().tab = sub;
      }
      if (typeof switchTab === "function") switchTab(tab, ch);
      if (tab === "agents" && typeof renderAgents === "function") renderAgents();
    } else if (act === "open-permissions") {
      if (typeof openPermissionCenterModal === "function") {
        openPermissionCenterModal();
      } else if (typeof openNativePermissionsWindow === "function") {
        openNativePermissionsWindow();
      }
    } else if (act === "install-agent") {
      _obInstallAgent(btn.dataset.clientId || "", btn.dataset.clientName || "");
    } else if (act === "copy-skill") {
      _obCopySkillById(btn.dataset.skillId || "raw-memory");
    } else if (act === "open-skills") {
      closeOnboardingOverlay(false);
      if (typeof openSkillsCenter === "function") openSkillsCenter(btn.dataset.skillId || "context-curator");
    } else if (act === "set-step4-mode") {
      ONBOARDING_STATE.step4Mode = btn.dataset.mode || "extract";
      renderOnboardingOverlay();
    } else if (act === "run-first-extract") {
      _obRunFirstExtraction();
    } else if (act === "submit-intro") {
      _obSubmitQuickIntro();
    } else if (act === "copy-test-prompt") {
      if (typeof _skcCopyText === "function") {
        _skcCopyText(_OB_TEST_PROMPT, "已复制测试句 · 直接粘贴到你连接的 AI 里试试看");
      }
    } else if (act === "set-telemetry-choice") {
      if (!ONBOARDING_STATE.telemetryEnvDisabled) {
        ONBOARDING_STATE.telemetryChoice = btn.dataset.choice === "yes";
        renderOnboardingOverlay();
      }
    } else if (act === "toggle-telemetry-preview") {
      ONBOARDING_STATE.telemetryShowPreview = !ONBOARDING_STATE.telemetryShowPreview;
      if (!ONBOARDING_STATE.telemetryPreviewJson) _obLoadTelemetryPreview();
      renderOnboardingOverlay();
    }
  });

  if (!document.__obKeyBound) {
    document.__obKeyBound = true;
    document.addEventListener("keydown", (ev) => {
      if (!ONBOARDING_STATE.open) return;
      if (ev.isComposing || ev.keyCode === 229) return;
      if (
        (typeof STATE !== "undefined" && (STATE.cmdkOpen || STATE.updateModalOpen))
        || (typeof FEEDBACK_UI !== "undefined" && FEEDBACK_UI && FEEDBACK_UI.open)
        || (typeof PERM_PRIMER_STATE !== "undefined" && PERM_PRIMER_STATE && PERM_PRIMER_STATE.open)
      ) {
        return;
      }
      const activeEl = document.activeElement;
      const tag = (activeEl && activeEl.tagName || "").toUpperCase();
      const inField = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || Boolean(activeEl && activeEl.isContentEditable);
      if (ev.key === "Escape") {
        ev.preventDefault();
        ev.stopImmediatePropagation();
        closeOnboardingOverlay(true);
      } else if (ev.key === "Enter" && !ev.metaKey && !ev.ctrlKey && !ev.altKey && !ev.shiftKey && !inField && tag !== "BUTTON" && tag !== "A") {
        if (ONBOARDING_STATE.step < 4) {
          ev.preventDefault();
          ev.stopPropagation();
          setOnboardingStep(ONBOARDING_STATE.step + 1);
        }
      }
    });
  }
}

function renderOnboardingOverlay() {
  const host = document.getElementById("onboardingOverlay");
  if (!host) return;
  _bindOnboardingEvents(host);
  if (!ONBOARDING_STATE.open) {
    host.classList.add("hidden");
    document.body.classList.toggle("has-ob-open", false);
    return;
  }
  host.classList.remove("hidden");
  document.body.classList.toggle("has-ob-open", true);

  const step = ONBOARDING_STATE.step || 1;
  const sum = ONBOARDING_STATE.summary || {};
  const aiChatCnt = Number(sum.ai_chat_events || 0);
  const totalEvCnt = Number(sum.total_events || 0);
  const skillsCnt = Number(sum.skills_count || 4);
  const ag = STATE.agents || {};
  const allClients = Array.isArray(ag.clients) ? ag.clients : [];
  const connectedCnt = Number(ag.connected_count ?? sum.connected_agents ?? 0);
  const detectedClients = allClients.filter((c) => c && (c.installed || c.detected || c.connected));
  const showClients = (detectedClients.length ? detectedClients : allClients).slice(0, 4);

  const stepsMeta = [
    { n: 1, label: "认识 Raw Memory" },
    { n: 2, label: "选数据来源" },
    { n: 3, label: "连上你的 AI" },
    { n: 4, label: "生成首批记忆" },
  ];

  const stepperHtml = stepsMeta.map((s, idx) => {
    const cls = s.n < step ? "done" : (s.n === step ? "active" : "");
    return `
      ${idx > 0 ? `<span class="ob-st-line" aria-hidden="true"></span>` : ""}
      <button type="button" class="ob-st ${cls}" data-ob-action="go-step" data-step="${s.n}">
        <span class="ob-st-n">${s.n < step ? "✓" : s.n}</span>
        <span>${esc(s.label)}</span>
      </button>
    `;
  }).join("");

  let bodyHtml = "";
  let footHtml = "";

  if (step === 1) {
    bodyHtml = `
      <h1 class="ob-h1">让所有 AI 助手，真正记住你</h1>
      <p class="ob-lead">不需要反复向不同 AI 重新介绍背景。Raw Memory 会在本机收集你同意的上下文，按公开透明、可自由复制修改的 <code>SKILL.md</code> 规范整理成个人记忆，供你连接的本地与云端 AI 随时调用。</p>

      <div class="ob-flow-3">
        <div class="ob-flow-node">
          <div>
            <div class="ob-fn-tag">01 · 你的上下文</div>
            <div class="ob-fn-title">只采你同意的来源</div>
            <div class="ob-fn-desc">AI 对话历史、读过的网页、本地笔记或剪贴板，全部随时可开关。</div>
          </div>
          <div class="ob-fn-pills">
            <span class="chip">AI 对话</span><span class="chip">浏览器</span><span class="chip">Obsidian</span>
          </div>
        </div>
        <div class="ob-flow-arrow" aria-hidden="true">→</div>
        <div class="ob-flow-node is-center">
          <div>
            <div class="ob-fn-tag">02 · Raw Memory 本机 · Skill 规则层</div>
            <div class="ob-fn-title">开放 SKILL.md 驱动整理与调用</div>
            <div class="ob-fn-desc">内置 ${fmtNum(skillsCnt)} 份标准 Markdown Skill，优先云端轻量档低成本整理；支持一键复制带走或导入你自己的 Skill。</div>
          </div>
          <div class="ob-fn-pills">
            <span class="ob-center-pill">100% 本地存储</span>
            <span class="ob-center-pill">开放 SKILL.md</span>
          </div>
        </div>
        <div class="ob-flow-arrow" aria-hidden="true">→</div>
        <div class="ob-flow-node">
          <div>
            <div class="ob-fn-tag">03 · 任意 AI 助手</div>
            <div class="ob-fn-title">跨工具无缝召回记忆</div>
            <div class="ob-fn-desc">无论切到哪个编程助手或云端 AI，都能马上接上你的偏好与项目进度。</div>
          </div>
          <div class="ob-fn-pills">
            <span class="chip">Antigravity</span><span class="chip">Claude</span><span class="chip">Codex</span><span class="chip">云端 AI</span>
          </div>
        </div>
      </div>

      <div class="ob-privacy-strip">
        <span><strong>隐私承诺：</strong>所有原始记录与记忆库默认只留在你的电脑硬盘，绝不擅自上传；标为私密的内容与加密资料库默认隔离。</span>
        <span class="ob-eta">预计 2 分钟</span>
      </div>
    `;
    footHtml = `
      <span class="ob-foot-hint">之后随时可在左下角「引导」重新打开 · 按 <code>Enter</code> 继续</span>
      <button type="button" class="md-btn md-btn--filled" data-ob-action="go-step" data-step="2">开始配置（第 1 / 4 步）→</button>
    `;
  } else if (step === 2) {
    const perms = ONBOARDING_STATE.nativePerms;
    const permText = perms
      ? `完全磁盘访问（${perms.fullDiskAccess ? "已开" : "未开"}）· 辅助功能（${perms.accessibility ? "已开" : "未开"}）· 日历（${perms.calendar ? "已开" : "未开"}）`
      : "所有系统权限均为按需选配，不开也能正常使用 AI 对话记忆";
    bodyHtml = `
      <h1 class="ob-h1">选择你想让 Raw Memory 记住哪些内容</h1>
      <p class="ob-lead">不需要一次全开。本机已有的 AI 历史对话开箱即用，其余来源都是选配，随时可在主界面增删。</p>

      <div class="ob-src-grid">
        <div class="ob-src-card ${aiChatCnt > 0 ? "is-ready" : ""}">
          <div class="ob-src-top">
            <strong class="ob-src-title">本机 AI 历史对话</strong>
            <span class="chip ${aiChatCnt > 0 ? "ok" : ""}">${aiChatCnt > 0 ? `✓ 已发现 ${fmtNum(aiChatCnt)} 条` : "开箱即用"}</span>
          </div>
          <p class="ob-src-desc">自动读取本机 Antigravity / Claude Code / Codex 的历史会话，零复杂配置，马上就能提炼你的工作偏好。</p>
          <div class="ob-src-foot">
            <span class="ob-src-note">默认已开启</span>
            <button type="button" class="md-btn md-btn--tonal md-btn--compact" data-ob-action="sync-ai-chat" ${ONBOARDING_STATE.syncingAiChat ? "disabled" : ""}>${ONBOARDING_STATE.syncingAiChat ? "扫描中…" : "立即扫描一次"}</button>
          </div>
        </div>

        <div class="ob-src-card">
          <div class="ob-src-top">
            <strong class="ob-src-title">浏览器阅读插件</strong>
            <span class="chip">选配 · 1 分钟</span>
          </div>
          <p class="ob-src-desc">自动沉淀你认真读过的文章与文档，隐身窗口和银行/支付网站永不采集。</p>
          <div class="ob-src-foot">
            <span class="ob-src-note">Chrome / Arc / Edge</span>
            <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-ob-action="jump-tab" data-tab="channels" data-channel="browser">查看安装步骤</button>
          </div>
        </div>

        <div class="ob-src-card ${sum.vault_bound ? "is-ready" : ""}">
          <div class="ob-src-top">
            <strong class="ob-src-title">本地笔记 / Obsidian 目录</strong>
            <span class="chip ${sum.vault_bound ? "ok" : ""}">${sum.vault_bound ? "✓ 已绑定" : "选配"}</span>
          </div>
          <p class="ob-src-desc">绑定你的 Markdown 笔记目录后，AI 可以直接引用你的个人知识库并帮你沉淀卡片。</p>
          <div class="ob-src-foot">
            <span class="ob-src-note">原文件完全归你所有</span>
            <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-ob-action="jump-tab" data-tab="knowledge">${sum.vault_bound ? "去知识库看看" : "去绑定目录"}</button>
          </div>
        </div>

        <div class="ob-src-card">
          <div class="ob-src-top">
            <strong class="ob-src-title">连接器市场（GitHub / 剪贴板 / 日历）</strong>
            <span class="chip">选配</span>
          </div>
          <p class="ob-src-desc">按需启用社区与官方连接器插件，每个插件带来的上下文都会自动进入统一记忆健康度管理。</p>
          <div class="ob-src-foot">
            <span class="ob-src-note">随时可按需开启</span>
            <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-ob-action="jump-tab" data-tab="plugins">逛逛连接器市场</button>
          </div>
        </div>
      </div>

      <div class="ob-perm-bar">
        <span><strong>macOS 系统权限体检（全部选配）：</strong>${esc(permText)}</span>
        <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-ob-action="open-permissions">${typeof hasNativeActionBridge === "function" && hasNativeActionBridge() ? "打开权限引导" : "查看权限说明"}</button>
      </div>
    `;
    footHtml = `
      <button type="button" class="md-btn md-btn--outlined" data-ob-action="go-step" data-step="1">← 上一步</button>
      <button type="button" class="md-btn md-btn--filled" data-ob-action="go-step" data-step="3">下一步：连上你的 AI 助手 →</button>
    `;
  } else if (step === 3) {
    bodyHtml = `
      <h1 class="ob-h1">一键连上你正在用的 AI 助手</h1>
      <p class="ob-lead">点击「一键接入」自动配置记忆接口与 <code>SKILL.md</code>；使用其他 AI 工具，也可直接复制 Skill 带走。</p>

      <div class="ob-ag-grid">
        ${showClients.length ? showClients.map((c) => {
          const busy = ONBOARDING_STATE.installingClientId === c.id;
          return `
            <div class="ob-ag-card ${c.connected ? "is-connected" : ""}">
              <div style="min-width:0;">
                <div class="ob-ag-name">${esc(c.name || c.id)}</div>
                <div class="ob-ag-sub">${c.connected ? "已写入记忆接口 & 同步 SKILL.md" : (c.installed || c.detected ? "本机已检测到 · 支持极简低消耗接入" : "支持一键写入配置")}</div>
              </div>
              ${c.connected
                ? `<span class="chip ok">✓ 已接入</span>`
                : `<button type="button" class="md-btn md-btn--filled md-btn--compact" data-ob-action="install-agent" data-client-id="${esc(c.id)}" data-client-name="${esc(c.name || c.id)}" ${busy ? "disabled" : ""}>${busy ? "接入中…" : "一键接入"}</button>`}
            </div>
          `;
        }).join("") : `<div class="ob-empty-note">正在扫描本机已安装的 AI 客户端…也可以直接复制下方开放 Skill 给任意 AI 使用。</div>`}
      </div>

      <div class="ob-skill-expose">
        <div>
          <strong class="ob-se-title">开放友好的 SKILL.md · 不限工具、一键复制拿去用</strong>
          <div class="ob-se-sub">Raw Memory 的所有能力都沉淀在标准 Markdown Skill 里（位于「接入 Agent → Skills」），你不必局限在我们的内置 Skill，随时可复制带走或导入你自己的 Skill。</div>
        </div>
        <div class="ob-se-acts">
          <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-ob-action="open-skills" data-skill-id="raw-memory">浏览 Skills</button>
          <button type="button" class="md-btn md-btn--tonal md-btn--compact" data-ob-action="copy-skill" data-skill-id="raw-memory">一键复制 SKILL.md</button>
        </div>
      </div>

      <div class="ob-cloud-strip">
        <span>主要使用网页版 / 云端 AI（ChatGPT、Claude.ai、Grok、Meta Muse）？</span>
        <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-ob-action="jump-tab" data-tab="agents" data-sub="remote">前往云端 Agent 接入 →</button>
      </div>
    `;
    footHtml = `
      <button type="button" class="md-btn md-btn--outlined" data-ob-action="go-step" data-step="2">← 上一步</button>
      <button type="button" class="md-btn md-btn--filled" data-ob-action="go-step" data-step="4">${connectedCnt > 0 ? "下一步：生成首批记忆 →" : "先跳过接入，去生成首批记忆 →"}</button>
    `;
  } else {
    const resolvedMode = ONBOARDING_STATE.step4Mode === "auto"
      ? (totalEvCnt > 0 ? "extract" : "intro")
      : ONBOARDING_STATE.step4Mode;
    const previews = ONBOARDING_STATE.previewMemories || [];
    const hasMemories = (Number(sum.active_memories || 0) > 0)
      || (Number(sum.active_decisions || 0) > 0)
      || (previews.length > 0);
    const hasEvents = totalEvCnt > 0;
    const extractBtnClass = !hasEvents
      ? "md-btn--outlined"
      : (hasMemories ? "md-btn--tonal" : "md-btn--filled");
    const introBtnClass = hasMemories ? "md-btn--tonal" : "md-btn--filled";
    const finishBtnClass = hasMemories ? "md-btn--filled" : "md-btn--tonal";

    bodyHtml = `
      <h1 class="ob-h1">最后一步：生成你的第一批专属记忆</h1>
      <p class="ob-lead">可直接让 Agent 按 <code>context-curator/SKILL.md</code> 从已有记录提炼，或花 20 秒手动写一条偏好立即生效。</p>

      <div class="ob-s4-switch">
        <div class="md-seg" role="tablist" aria-label="首批记忆生成方式">
          <button type="button" class="md-seg-btn ${resolvedMode === "extract" ? "on" : ""}" data-ob-action="set-step4-mode" data-mode="extract">从已有记录一键提炼（${fmtNum(totalEvCnt)} 条素材）</button>
          <button type="button" class="md-seg-btn ${resolvedMode === "intro" ? "on" : ""}" data-ob-action="set-step4-mode" data-mode="intro">20 秒手动写 1 条自我介绍</button>
        </div>
        <button type="button" class="skc-text-link" data-ob-action="open-skills" data-skill-id="context-curator">查看整理 Skill (SKILL.md) →</button>
      </div>

      ${resolvedMode === "extract" ? `
        <div class="ob-goal-box">
          <div class="ob-gb-head">
            <strong>本轮提取目标（Agent 将据此自主构造提取方案）</strong>
            <span class="chip">云端轻量档优先 · Skill 护栏生效中</span>
          </div>
          <input id="ob_goal_input" type="text" class="ob-goal-input" value="${esc(ONBOARDING_STATE.goalDraft || sum.curator_default_goal || "")}" placeholder="写一句自然语言目标，如：重点提炼我的工作偏好与正在推进的项目，跳过常规噪音" />
          <div class="ob-gb-foot">
            <span class="ob-status-txt">${esc(ONBOARDING_STATE.extractStatusText || (hasEvents ? `本机已有 ${fmtNum(totalEvCnt)} 条素材，点击右侧按钮立即体验 Agent 动态提取` : "当前本机暂无历史素材，可先切到「20 秒手动写一条」立即生效"))}</span>
            <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;flex:none;">
              ${!hasEvents ? `<button type="button" class="md-btn ${introBtnClass} md-btn--compact" data-ob-action="set-step4-mode" data-mode="intro">改用 20 秒手动写一条</button>` : ""}
              <button type="button" class="md-btn ${extractBtnClass} md-btn--compact" data-ob-action="run-first-extract" ${(!hasEvents || ONBOARDING_STATE.extractRunning) ? "disabled" : ""} ${!hasEvents ? 'title="当前本机暂无历史素材，请先扫描来源或改用 20 秒手动写一条"' : ""}>${ONBOARDING_STATE.extractRunning ? "提炼中…" : "立即提炼首批记忆"}</button>
            </div>
          </div>
        </div>
      ` : `
        <div class="ob-intro-box">
          <div class="ob-intro-grid">
            <div class="ob-intro-field">
              <label for="ob_intro_role">你的角色或领域（选填）</label>
              <input id="ob_intro_role" type="text" value="${esc(ONBOARDING_STATE.introRole || "")}" placeholder="如：独立开发者，主要做 macOS 与 AI 产品" />
            </div>
            <div class="ob-intro-field">
              <label for="ob_intro_projects">最近正在推进的项目（选填）</label>
              <input id="ob_intro_projects" type="text" value="${esc(ONBOARDING_STATE.introProjects || "")}" placeholder="如：个人知识库整理、新产品 v1 上线" />
            </div>
            <div class="ob-intro-field ob-intro-wide">
              <label for="ob_intro_prefs">希望 AI 以后怎么配合你（选填）</label>
              <input id="ob_intro_prefs" type="text" value="${esc(ONBOARDING_STATE.introPrefs || "")}" placeholder="如：直给结论、少废话，界面改动先给我看视觉参考图" />
            </div>
          </div>
          <div class="ob-gb-foot" style="margin-top:10px;">
            <span class="ob-status-txt">${esc(ONBOARDING_STATE.extractStatusText || "填完任意 1 项点保存，立刻写入本地记忆库并可被已连 AI 召回")}</span>
            <button type="button" class="md-btn ${introBtnClass} md-btn--compact" data-ob-action="submit-intro" ${ONBOARDING_STATE.introSaving ? "disabled" : ""}>${ONBOARDING_STATE.introSaving ? "生成中…" : (hasMemories ? "继续补充一条记忆" : "立刻生成我的首批记忆")}</button>
          </div>
        </div>
      `}

      ${previews.length ? `
        <div class="ob-preview-list">
          ${previews.slice(0, 3).map((m) => `
            <div class="ob-preview-item">
              <div style="min-width:0;">
                <span class="chip">${esc(m.kind === "preference" ? "偏好" : (m.kind === "workflow" ? "工作流" : "事实"))}</span>
                <div class="ob-pi-title">${esc(m.title || "")}</div>
                ${m.body && String(m.body).trim() !== String(m.title || "").trim() ? `<div class="ob-pi-body">${esc(String(m.body || "").slice(0, 120))}</div>` : ""}
              </div>
              <span class="chip ok">✓ 已有原文出处</span>
            </div>
          `).join("")}
        </div>
      ` : ""}

      <div class="ob-telemetry-box" data-testid="onboarding-telemetry-card">
        <div class="ob-tel-top">
          <div>
            <strong>可选 · 加入匿名用户体验改进计划</strong>
            <div class="ob-tel-sub">帮助我们了解真实活跃与版本分布。默认关闭；开启后每天最多发送 1 条纯数字与版本心跳，绝不含记忆文本、路径或项目名，随时可在左下角「统计」关闭或重置随机 ID。</div>
          </div>
          <button type="button" class="skc-text-link" data-ob-action="toggle-telemetry-preview">${ONBOARDING_STATE.telemetryShowPreview ? "收起明文 JSON" : "预览完整 JSON 明文"}</button>
        </div>
        <div class="ob-tel-choices">
          ${ONBOARDING_STATE.telemetryEnvDisabled ? `
            <span class="chip">已检测到 DO_NOT_TRACK / RAWMEMORY_TELEMETRY_DISABLED 环境变量，匿名统计已强制关闭</span>
          ` : `
            <button type="button" class="md-btn ${ONBOARDING_STATE.telemetryChoice === true ? "md-btn--filled" : "md-btn--outlined"} md-btn--compact" data-ob-action="set-telemetry-choice" data-choice="yes">${ONBOARDING_STATE.telemetryChoice === true ? "✓ " : ""}加入匿名体验计划（推荐）</button>
            <button type="button" class="md-btn ${ONBOARDING_STATE.telemetryChoice === false ? "md-btn--tonal" : "md-btn--outlined"} md-btn--compact" data-ob-action="set-telemetry-choice" data-choice="no">${ONBOARDING_STATE.telemetryChoice === false ? "✓ " : ""}暂不参与，保持纯离线</button>
          `}
        </div>
        ${ONBOARDING_STATE.telemetryShowPreview ? `<pre class="fb-diag-pre" style="margin-top:8px;">${esc(ONBOARDING_STATE.telemetryPreviewJson || "正在生成本机明文预览…")}</pre>` : ""}
      </div>
    `;
    footHtml = `
      <div style="display:flex;gap:8px;align-items:center;">
        <button type="button" class="md-btn md-btn--outlined" data-ob-action="go-step" data-step="3">← 上一步</button>
        <button type="button" class="md-btn md-btn--outlined" data-ob-action="copy-test-prompt">复制测试句去问 AI</button>
      </div>
      <button type="button" class="md-btn ${finishBtnClass}" data-ob-action="finish">完成引导，进入我的工作台 →</button>
    `;
  }

  host.innerHTML = `
    <div class="ob-backdrop">
      <div class="ob-top-bar">
        <div class="ob-brand-pill">
          <span class="brand-mark" aria-hidden="true">
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">
              <rect x="2.5" y="2.5" width="10.5" height="10.5" rx="2.6" fill="currentColor" fill-opacity="0.22" stroke="currentColor" stroke-opacity="0.35" stroke-width="1.1"/>
              <rect x="5.5" y="5.5" width="10.5" height="10.5" rx="2.6" fill="currentColor" fill-opacity="0.42" stroke="currentColor" stroke-opacity="0.52" stroke-width="1.1"/>
              <rect x="8.5" y="8.5" width="10.5" height="10.5" rx="2.6" fill="currentColor" fill-opacity="0.68" stroke="currentColor" stroke-opacity="0.72" stroke-width="1.1"/>
              <rect x="11.5" y="11.5" width="10" height="10" rx="2.6" fill="currentColor"/>
            </svg>
          </span>
          <strong>raw memory</strong>
          <span class="chip ok">本地引擎已就绪</span>
        </div>
        <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-ob-action="skip">${ONBOARDING_STATE.completed ? "关闭引导" : "跳过引导，直接进入工作台"}</button>
      </div>
      <div class="ob-card">
        <div class="ob-stepper">
          <div class="ob-steps">${stepperHtml}</div>
          <span class="chip">第 ${step} / 4 步</span>
        </div>
        <div class="ob-body">${bodyHtml}</div>
        <div class="ob-foot">${footHtml}</div>
      </div>
    </div>
  `;
}
