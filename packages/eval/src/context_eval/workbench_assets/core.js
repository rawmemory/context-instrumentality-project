if (new URLSearchParams(location.search).get("native") === "1") {
  document.body.classList.add("native-macos");
  const _dragHandler = window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.windowDrag;
  if (_dragHandler) {
    document.addEventListener("mousedown", (ev) => {
      if (ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.altKey || ev.shiftKey) return;
      const t = ev.target;
      if (!(t instanceof Element)) return;
      if (t.closest("button, a, input, textarea, select, label, summary, [role='button'], [role='switch'], [onclick], [data-action]")) return;
      const inHeader = ev.clientY <= 34 || Boolean(t.closest(".sb-head, .mid-head, .detail-head, .tl-head, .ma-topbar, .hb-topbar"));
      if (!inHeader) return;
      ev.preventDefault();
      _dragHandler.postMessage(ev.detail >= 2 ? "zoom" : "drag");
    });
  }
}

const _nativeActionPending = new Map();
let _nativeActionSeq = 1;

function hasNativeActionBridge() {
  return Boolean(window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.nativeAction);
}

window.__onNativeActionResult = function(payload) {
  if (!payload || !payload.requestId) return;
  const entry = _nativeActionPending.get(String(payload.requestId));
  if (!entry) return;
  _nativeActionPending.delete(String(payload.requestId));
  clearTimeout(entry.timer);
  entry.resolve(payload);
};

function callNativeAction(action, params = {}, timeoutMs = 45000) {
  if (!hasNativeActionBridge()) {
    return Promise.resolve({ ok: false, status: "unavailable" });
  }
  const requestId = `nat_${Date.now()}_${_nativeActionSeq++}`;
  return new Promise((resolve) => {
    const timer = setTimeout(() => {
      _nativeActionPending.delete(requestId);
      resolve({ ok: false, status: "timeout", note: "等待 macOS 系统授权超时，请在系统弹窗确认后重试" });
    }, timeoutMs);
    _nativeActionPending.set(requestId, { resolve, timer });
    try {
      window.webkit.messageHandlers.nativeAction.postMessage({ requestId, action, ...params });
    } catch (err) {
      clearTimeout(timer);
      _nativeActionPending.delete(requestId);
      resolve({ ok: false, status: "error", note: String(err) });
    }
  });
}

async function refreshNativeHostStatus() {
  if (!hasNativeActionBridge()) return null;
  const res = await callNativeAction("getStatus", {}, 6000);
  if (res && res.ok) {
    STATE.nativeStatus = res;
    if (
      STATE.tab === "channels"
      && (STATE.selectedChannel === "calendar.local" || STATE.selectedChannel === "window" || STATE.selectedChannel === "browser")
      && typeof renderChannels === "function"
    ) {
      renderChannels();
    }
    if (typeof PERM_PRIMER_STATE !== "undefined" && PERM_PRIMER_STATE.open) {
      _syncPermissionPrimerWithFreshStatus(res.permissions || {});
    }
    if (typeof ONBOARDING_STATE !== "undefined" && ONBOARDING_STATE && ONBOARDING_STATE.open && res.permissions) {
      ONBOARDING_STATE.nativePerms = res.permissions;
      if (typeof renderOnboardingOverlay === "function") renderOnboardingOverlay();
    }
  }
  return res;
}

async function openNativeSystemSettings(pane) {
  if (!hasNativeActionBridge()) return { ok: false, status: "unavailable" };
  return await callNativeAction("openSystemSettings", { pane: pane || "calendars" }, 4000);
}

async function requestNativePermission(key) {
  if (!hasNativeActionBridge()) return { ok: false, status: "unavailable" };
  const res = await callNativeAction("requestPermission", { key: key || "calendars" }, 35000);
  if (res && res.permissions) {
    STATE.nativeStatus = { ...(STATE.nativeStatus || { ok: true, nativeHost: true }), permissions: res.permissions };
  }
  return res;
}

async function relaunchNativeApp() {
  if (!hasNativeActionBridge()) return { ok: false, status: "unavailable" };
  return await callNativeAction("relaunchApp", {}, 4000);
}

async function openNativePermissionsWindow() {
  if (!hasNativeActionBridge()) return { ok: false, status: "unavailable" };
  return await callNativeAction("openPermissionsWindow", {}, 4000);
}

const STATE = {
  tab: "today",
  sidebarMoreOpen: false,
  sidebarProjectsExpanded: false,
  memAtlasGlobalCounts: null,
  memAtlasGlobalProfiles: null,
  memAtlasGlobalActiveTotal: null,
  globalOverviewProjects: null,
  globalOverviewProjectProfiles: null,
  debugSub: "query",
  debugRawSource: null,
  memSub: "fidelity",
  project: "",
  selectedChannel: "browser",
  warehouse: null,
  warehouseLoading: false,
  warehouseError: "",
  warehouseScaleMode: "balanced",
  warehouseWindow: "auto",
  warehouseConfigSource: null,
  warehouseImSearch: "",
  settingsModalOpen: false,
  showPlannedChannels: false,
  showBrowserPanel: false,
  showChatPaste: false,
  showChatConfig: false,
  showChatImportMenu: false,
  showImDetailMore: false,
  showImFilterMenu: false,
  showAiProviderMenu: false,
  showAiPrivacyMenu: false,
  showAiDetailMore: false,
  showRawFilterMenu: false,
  showCalPrivacyMenu: false,
  showClipTypeMenu: false,
  showClipBoardMenu: false,
  showClipDetailMore: false,
  openCalRowMenuId: null,
  clipboardTab: "auto",
  clipboardBoard: "all",
  editingImProjectSessionId: null,
  imProjectDraft: "",
  sessionFilter: "all",
  sessionQuery: "",
  wxSurface: "chat",
  wxFeeds: null,
  wxSelectedFeedId: null,
  plugins: null,
  contextHealth: null,
  pluginsSub: "market",
  pluginOriginFilter: "all",
  pluginRegistryCatalogs: {},
  pluginCatalogLoading: false,
  pluginMarketQuery: "",
  pluginMarketCategory: "all",
  pluginMarketSelected: null,
  pluginShowManual: false,
  pluginValResult: null,
  pluginVerifyResult: null,
  pluginPackResult: null,
  pluginScaffoldResult: null,
  agents: null,
  agentsTest: null,
  agentsTesting: false,
  agentsSnippetTab: "json",
  agentsPreviewQuery: "",
  quickStartJustConnected: false,
  quickStartBusyId: null,
  appUpdate: null,
  appUpdateChecking: false,
  updateModalOpen: false,
  browserRecent: [],
  selectedBrowserId: null,
  previewSessionId: null,
  previewMessages: [],
  previewLoading: false,
  mergeSessionId: null,
  batchMode: false,
  batchSelectedIds: {},
  batchProject: "",
  showChatDistill: false,
  distillScope: "session",
  distillDays: 14,
  distillLoading: false,
  distillData: null,
  distillChecked: {},
  rawStreamSource: null,
  rawStreamData: null,
  rawStreamSelectedId: null,
  rawStreamKind: "all",
  rawStreamSub: "all",
  rawStreamDomain: "",
  rawStreamQuery: "",
  rawStreamPrivacy: "all",
  rawStreamDays: 7,
  rawStreamLoading: false,
  rawStreamError: "",
  rawStreamExpandedIds: {},
  rawFullTextCache: {},
  rawFullTextLoading: {},
  voiceShowAllSpans: {},
  aiSessionsData: null,
  aiSelectedSessionId: null,
  aiSessionTurns: [],
  aiSessionTotalTurns: 0,
  aiSessionLoading: false,
  aiProviderFilter: "all",
  aiPrivacyFilter: "all",
  aiQuery: "",
  pendingJumpSource: null,
  pendingJumpEventId: null,
  pendingJumpSessionId: null,
  aiJumpFocusEventId: null,
  rawJumpFocusEventId: null,
  memLibrary: null,
  memAtlas: null,
  maLoading: false,
  maGroupBy: (() => {
    try {
      const v = localStorage.getItem("rm_atlas_group_by");
      return v === "time" || v === "kind" || v === "heat" ? v : "time";
    } catch (_) {
      return "time";
    }
  })(),
  maSortBy: (() => {
    try {
      const v = localStorage.getItem("rm_atlas_sort_by");
      return v === "recent" || v === "heat" ? v : "recent";
    } catch (_) {
      return "recent";
    }
  })(),
  maPrivacy: "all",
  maRedactPreview: false,
  maIncludeInactive: false,
  maKind: "all",
  maQuery: "",
  maProfileCollapsed: false,
  maAboutProfileOpen: null,
  maCollapsedGroups: (() => {
    try {
      const raw = localStorage.getItem("rm_atlas_collapsed_groups");
      const parsed = raw ? JSON.parse(raw) : null;
      return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {};
    } catch (_) {
      return {};
    }
  })(),
  maSelectedKey: null,
  maReverseRawId: null,
  maHistory: [],
  maProvenanceCache: {},
  maProvenanceLoading: false,
  maProvenanceError: "",
  maExpandedWindows: {},
  maFullTextCache: {},
  maFullTextLoading: {},
  maEditingId: null,
  maShowCompose: false,
  maComposeType: "preference",
  maComposeDraft: null,
  maBusyAction: "",
  memSelectedId: null,
  showVaultForm: false,
  timeline: null,
  timelineRange: "today",
  timelineKind: "all",
  timelinePrivacy: "all",
  timelineIncludeDismissed: false,
  expandedTimelineIds: {},
  timelineCardPanel: {},
  timelineFeedbackChoice: {},
  showQuickMemoryForm: false,
  quickMemoryType: "preference",
  cmdkOpen: false,
  cmdkQuery: "",
  cmdkItems: [],
  cmdkSelectedIdx: 0,
  overview: null,
  benchmarks: null,
  channels: null,
  vault: null,
  vaultSubject: "self",
  vaultMasked: true,
  lastQuery: null,
  queryDraft: "",
  nativeStatus: null,
  theme: (() => {
    try {
      return localStorage.getItem("rm_theme") || "system";
    } catch (_) {
      return "system";
    }
  })(),
};

function applyTheme() {
  const root = document.documentElement;
  if (STATE.theme === "light" || STATE.theme === "dark") {
    root.setAttribute("data-theme", STATE.theme);
  } else {
    root.removeAttribute("data-theme");
  }
  const isDark = STATE.theme === "dark" || (STATE.theme === "system" && window.matchMedia("(prefers-color-scheme: dark)").matches);
  const effective = isDark ? "dark" : "light";
  const btn = document.getElementById("themeBtn");
  if (btn) {
    const themeLabel = STATE.theme === "light" ? "浅色" : (STATE.theme === "dark" ? "深色" : "跟随系统");
    btn.title = `主题：${themeLabel}（点击切换）`;
    btn.innerHTML = isDark
      ? `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>`
      : `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"/></svg>`;
  }
  if (typeof window !== "undefined" && typeof CustomEvent === "function") {
    window.dispatchEvent(new CustomEvent("rm:themechange", { detail: { theme: effective, mode: STATE.theme } }));
  }
}

function cycleTheme() {
  const isDark = STATE.theme === "dark" || (STATE.theme === "system" && window.matchMedia("(prefers-color-scheme: dark)").matches);
  STATE.theme = isDark ? "light" : "dark";
  localStorage.setItem("rm_theme", STATE.theme);
  applyTheme();
  showToast(STATE.theme === "dark" ? "已切换深色模式" : "已切换浅色模式");
}

const CLIENT_DIAG_RING = [];
const _CLIENT_DIAG_LAST_SENT = {};
const _BUG_PROMPT_COOLDOWN_MS = 10 * 60 * 1000;
const _BUG_PROMPT_MAX_PER_SESSION = 3;
const _BUG_PROMPT_LAST_BY_SIG = {};
let _bugPromptShownCount = 0;
let _bugPromptHideTimer = null;
const _TOAST_ERROR_RE = /(?:失败|异常|错误|超时|崩溃|无法连接|未通过|not found|failed|error|denied)/i;
const _TOAST_BENIGN_PREFIX_RE = /^(?:已|请先|请输入|请手动|正在)/;

function _isErrorToastMessage(msg, opts) {
  if (opts && typeof opts.isError === "boolean") return opts.isError;
  const s = String(msg || "").trim();
  if (!s || _TOAST_BENIGN_PREFIX_RE.test(s)) return false;
  return _TOAST_ERROR_RE.test(s);
}

function _dismissSilentBugPrompt() {
  clearTimeout(_bugPromptHideTimer);
  _bugPromptHideTimer = null;
  const el = typeof document !== "undefined" ? document.getElementById("rmSilentErrorPrompt") : null;
  if (el) el.remove();
}

function _maybeShowSilentBugPrompt(sig, summary) {
  try {
    if (typeof document === "undefined" || !document.body) return;
    if (typeof FEEDBACK_UI !== "undefined" && FEEDBACK_UI && FEEDBACK_UI.open) return;
    if (typeof ONBOARDING_STATE !== "undefined" && ONBOARDING_STATE && ONBOARDING_STATE.open) return;
    if (_bugPromptShownCount >= _BUG_PROMPT_MAX_PER_SESSION) return;
    const now = Date.now();
    const key = String(sig || "blocking_error").slice(0, 120);
    if (_BUG_PROMPT_LAST_BY_SIG[key] && (now - _BUG_PROMPT_LAST_BY_SIG[key]) < _BUG_PROMPT_COOLDOWN_MS) return;
    _BUG_PROMPT_LAST_BY_SIG[key] = now;
    _bugPromptShownCount += 1;

    _dismissSilentBugPrompt();
    const bar = document.createElement("div");
    bar.id = "rmSilentErrorPrompt";
    bar.className = "rm-bug-prompt";
    bar.setAttribute("role", "status");
    bar.setAttribute("aria-live", "polite");
    const shortMsg = String(summary || "页面或本地接口遇到未处理异常").slice(0, 120);
    bar.innerHTML = `
      <div class="rm-bug-prompt-body">
        <div class="rm-bug-prompt-title">检测到运行异常 · 已自动脱敏记录现场</div>
        <div class="rm-bug-prompt-sub">${esc(shortMsg)}</div>
      </div>
      <div class="rm-bug-prompt-acts">
        <button type="button" class="md-btn md-btn--filled md-btn--compact" data-bug-prompt="report">查看脱敏栈并上报</button>
        <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-bug-prompt="dismiss">忽略</button>
      </div>
    `;
    bar.addEventListener("click", (ev) => {
      const btn = ev.target && ev.target.closest ? ev.target.closest("[data-bug-prompt]") : null;
      if (!btn) return;
      const act = btn.getAttribute("data-bug-prompt");
      _dismissSilentBugPrompt();
      if (act === "report" && typeof openFeedbackModal === "function") {
        const tabName = (typeof STATE !== "undefined" && STATE && STATE.tab) ? STATE.tab : "today";
        openFeedbackModal({
          category: "bug",
          prefill: `页面 [${tabName}] 异常：${shortMsg}`,
        });
      }
    });
    document.body.appendChild(bar);
    _bugPromptHideTimer = setTimeout(_dismissSilentBugPrompt, 14000);
  } catch (_) {}
}

function reportClientDiagnostic(entry) {
  try {
    const kind = String((entry && entry.kind) || "window_error");
    const message = String((entry && entry.message) || "").trim().slice(0, 900);
    if (!message) return;
    const payload = {
      kind,
      message,
      source: String((entry && entry.source) || "").slice(0, 220),
      lineno: typeof (entry && entry.lineno) === "number" ? entry.lineno : null,
      colno: typeof (entry && entry.colno) === "number" ? entry.colno : null,
      stack: String((entry && entry.stack) || "").slice(0, 3600),
      tab: String((typeof STATE !== "undefined" && STATE && STATE.tab) || ""),
      route: String((entry && entry.route) || (typeof location !== "undefined" ? location.pathname : "")).slice(0, 220),
      status: typeof (entry && entry.status) === "number" ? entry.status : null,
      dur_ms: typeof (entry && entry.dur_ms) === "number" ? entry.dur_ms : null,
    };
    CLIENT_DIAG_RING.push({ ts: new Date().toISOString(), ...payload });
    if (CLIENT_DIAG_RING.length > 30) CLIENT_DIAG_RING.shift();

    const dedupKey = kind + ":" + (payload.route || "") + ":" + message.slice(0, 100);
    const now = Date.now();
    if (_CLIENT_DIAG_LAST_SENT[dedupKey] && now - _CLIENT_DIAG_LAST_SENT[dedupKey] < 15000) return;
    _CLIENT_DIAG_LAST_SENT[dedupKey] = now;

    const rawFetch = (typeof window !== "undefined" && window.__rmOrigFetch) || (typeof fetch === "function" ? fetch : null);
    if (typeof rawFetch === "function") {
      rawFetch("/api/diagnostics/client-error", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      }).catch(() => {});
    }
    if (kind === "window_error" || kind === "unhandled_rejection" || (kind === "fetch_error" && (payload.status || 0) >= 500)) {
      _maybeShowSilentBugPrompt(dedupKey, message);
    }
  } catch (_) {}
}

if (typeof window !== "undefined" && !window.__rmDiagBound) {
  window.__rmDiagBound = true;
  if (typeof window.fetch === "function" && !window.__rmDiagFetchWrapped) {
    window.__rmDiagFetchWrapped = true;
    const origFetch = window.fetch.bind(window);
    window.__rmOrigFetch = origFetch;
    window.fetch = async function wrappedDiagFetch(input, init) {
      const urlStr = typeof input === "string" ? input : (input && typeof input.url === "string" ? input.url : "");
      const isLocalApi = urlStr.startsWith("/api/") && !urlStr.startsWith("/api/diagnostics/") && !urlStr.startsWith("/api/menubar/pulse");
      const t0 = isLocalApi && typeof performance !== "undefined" ? performance.now() : 0;
      const res = await origFetch(input, init);
      if (isLocalApi && res && res.status >= 500) {
        const durMs = t0 ? Math.round(performance.now() - t0) : null;
        const routePath = urlStr.split("?")[0];
        let detail = `HTTP ${res.status} on ${routePath}`;
        if (!routePath.startsWith("/api/vault/")) {
          try {
            const text = await res.clone().text();
            if (text) {
              try {
                const parsed = JSON.parse(text);
                const d = parsed && (parsed.detail || parsed.error || parsed.message);
                if (d) detail = `HTTP ${res.status} ${routePath}: ${String(d).slice(0, 220)}`;
              } catch (_) {
                detail = `HTTP ${res.status} ${routePath}: ${text.slice(0, 220)}`;
              }
            }
          } catch (_) {}
        }
        reportClientDiagnostic({
          kind: "fetch_error",
          message: detail,
          route: routePath,
          status: res.status,
          dur_ms: durMs,
        });
      }
      return res;
    };
  }
  window.addEventListener("error", (ev) => {
    const err = ev && ev.error;
    reportClientDiagnostic({
      kind: "window_error",
      message: (ev && ev.message) || (err && err.message) || "Uncaught window error",
      source: (ev && ev.filename) || "",
      lineno: ev && typeof ev.lineno === "number" ? ev.lineno : null,
      colno: ev && typeof ev.colno === "number" ? ev.colno : null,
      stack: err && err.stack ? String(err.stack) : "",
    });
  });
  window.addEventListener("unhandledrejection", (ev) => {
    const reason = ev && ev.reason;
    const msg = reason && typeof reason === "object"
      ? (reason.message || String(reason))
      : String(reason || "Unhandled promise rejection");
    reportClientDiagnostic({
      kind: "unhandled_rejection",
      message: msg,
      stack: reason && reason.stack ? String(reason.stack) : "",
    });
  });
}

let _toastTimer = null;
let _lastToastErrorMsg = "";
let _toastActionCb = null;
function showToast(msg, opts) {
  const el = document.getElementById("toast");
  if (!el) return;
  const text = String(msg ?? "");
  const isErr = _isErrorToastMessage(text, opts);
  const hasAction = Boolean(opts && opts.actionLabel && typeof opts.onAction === "function");
  el.classList.toggle("is-error", isErr);
  el.classList.toggle("has-action", isErr || hasAction);
  _toastActionCb = null;
  if (isErr) {
    _lastToastErrorMsg = text;
    reportClientDiagnostic({ kind: "toast_error", message: text });
    el.innerHTML = `<span class="toast-msg">${esc(text)}</span><button type="button" class="toast-act" data-toast-report="1">上报现场</button>`;
  } else if (hasAction) {
    _toastActionCb = opts.onAction;
    el.innerHTML = `<span class="toast-msg">${esc(text)}</span><button type="button" class="toast-act" data-toast-action="1">${esc(opts.actionLabel)}</button>`;
  } else {
    el.textContent = text;
  }
  el.classList.add("show");
  clearTimeout(_toastTimer);
  const dur = isErr ? 5200 : (hasAction ? 4800 : 2600);
  _toastTimer = setTimeout(() => {
    el.classList.remove("show");
    el.classList.remove("is-error");
    el.classList.remove("has-action");
    _toastActionCb = null;
  }, dur);
}

function dismissNonErrorToast() {
  const el = document.getElementById("toast");
  if (!el || !el.classList.contains("show") || el.classList.contains("is-error")) return;
  clearTimeout(_toastTimer);
  el.classList.remove("show");
  el.classList.remove("has-action");
  _toastActionCb = null;
}

if (typeof document !== "undefined" && !document.__rmToastDiagBound) {
  document.__rmToastDiagBound = true;
  document.addEventListener("click", (ev) => {
    const actBtn = ev.target && ev.target.closest ? ev.target.closest("[data-toast-action]") : null;
    if (actBtn) {
      const fn = _toastActionCb;
      _toastActionCb = null;
      const toastEl = document.getElementById("toast");
      if (toastEl) {
        clearTimeout(_toastTimer);
        toastEl.classList.remove("show");
        toastEl.classList.remove("is-error");
        toastEl.classList.remove("has-action");
      }
      if (typeof fn === "function") fn();
      return;
    }
    const btn = ev.target && ev.target.closest ? ev.target.closest("[data-toast-report]") : null;
    if (!btn) return;
    const toastEl = document.getElementById("toast");
    if (toastEl) {
      toastEl.classList.remove("show");
      toastEl.classList.remove("is-error");
      toastEl.classList.remove("has-action");
    }
    if (typeof openFeedbackModal === "function") {
      const tabName = (typeof STATE !== "undefined" && STATE && STATE.tab) ? STATE.tab : "today";
      openFeedbackModal({
        category: "bug",
        prefill: `页面 [${tabName}] 报错：${_lastToastErrorMsg}`,
      });
    }
  });
}

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

const _SNAKE_CASE_TITLE_RE = /^[a-z0-9]+(?:_[a-z0-9]+)+$/i;
const _PREFIXED_SNAKE_TITLE_RE = /^\[([^\]]{1,36})\]\s+([a-z0-9]+(?:_[a-z0-9]+)+)$/i;

function isSnakeCaseTitle(rawTitle) {
  const raw = String(rawTitle || "").trim();
  if (!raw) return false;
  return _SNAKE_CASE_TITLE_RE.test(raw) || _PREFIXED_SNAKE_TITLE_RE.test(raw);
}

function _humanizeSnakeFallback(snakeKey) {
  return String(snakeKey || "")
    .split(/_+/)
    .filter(Boolean)
    .map((w) => (w.length <= 3 && /^(ai|ui|ux|qa|os|db|ip|id|hr|ok|v\d+|l\d+)$/i.test(w))
      ? w.toUpperCase()
      : (w.charAt(0).toUpperCase() + w.slice(1)))
    .join(" ");
}

function _trimHeadlineClean(text, maxLen) {
  const s = String(text || "").trim();
  if (s.length <= maxLen) return s;
  let cut = s.slice(0, maxLen).trimEnd();
  // Avoid cutting in the middle of an ASCII word
  if (/[A-Za-z0-9]$/.test(cut) && /^[A-Za-z0-9]/.test(s.slice(cut.length))) {
    const lastSpace = cut.lastIndexOf(" ");
    if (lastSpace >= Math.floor(maxLen * 0.55)) {
      cut = cut.slice(0, lastSpace).trimEnd();
    }
  }
  cut = cut.replace(/[，,、：:（(「『【\[\-\s]+$/g, "").trim();
  return cut ? cut + "…" : s.slice(0, maxLen - 1).trimEnd() + "…";
}

function formatReadableTitle(rawTitle, body) {
  const raw = String(rawTitle || "").trim();
  if (!raw) return raw;
  const prefMatch = raw.match(_PREFIXED_SNAKE_TITLE_RE);
  const isPureSnake = _SNAKE_CASE_TITLE_RE.test(raw);
  if (!isPureSnake && !prefMatch) return raw;
  const snakePart = prefMatch ? prefMatch[2] : raw;
  const bodyClean = String(body || "")
    .replace(/\r\n?/g, "\n")
    .replace(/```[\s\S]*?```/g, " ")
    .replace(/^#{1,6}\s+/gm, "")
    .replace(/^\s*(?:[-*•>]|(?:\d+\.))\s+/gm, "")
    .replace(/\*\*(.+?)\*\*/g, "$1")
    .replace(/__(.+?)__/g, "$1")
    .replace(/`([^`]+)`/g, "$1")
    .trim();
  if (!bodyClean) return _humanizeSnakeFallback(snakePart);
  const firstLine = bodyClean.split("\n").map((ln) => ln.trim()).find(Boolean) || "";
  if (!firstLine) return _humanizeSnakeFallback(snakePart);
  const firstSentence = (firstLine.split(/[。！？!?；;]/)[0] || firstLine).trim();
  const cleanSent = firstSentence.replace(/[，,、：:\s]+$/g, "").trim();
  if (!cleanSent) return _humanizeSnakeFallback(snakePart);
  // Prefer a natural pre-colon subject if concise and self-contained
  const colonIdx = cleanSent.search(/[：:]/);
  if (colonIdx >= 8 && colonIdx <= 42) {
    const beforeColon = cleanSent.slice(0, colonIdx).trim();
    if (beforeColon.length >= 8) return beforeColon;
  }
  if (cleanSent.length <= 42) return cleanSent;
  // Prefer the first complete comma clause if it makes a crisp headline without ellipsis
  const commaIdx = cleanSent.search(/[，,]/);
  if (commaIdx >= 8 && commaIdx <= 42) {
    const beforeComma = cleanSent.slice(0, commaIdx).trim();
    if (beforeComma.length >= 8) return beforeComma;
  }
  return _trimHeadlineClean(cleanSent, 40);
}
if (typeof window !== "undefined") {
  window.formatReadableTitle = formatReadableTitle;
  window.isSnakeCaseTitle = isSnakeCaseTitle;
}
function safeExternalUrl(raw) {
  const s = String(raw || "").trim();
  if (!s) return "";
  try {
    const u = new URL(s);
    return (u.protocol === "http:" || u.protocol === "https:") ? u.href : "";
  } catch (_) {
    return "";
  }
}

document.addEventListener("click", (ev) => {
  const el = ev.target && ev.target.closest ? ev.target.closest("[data-action]") : null;
  if (!el) return;
  const act = el.dataset.action;
  if (act === "jump-source") {
    const src = el.dataset.source || "";
    const evId = el.dataset.eventId || "";
    const sessId = el.dataset.sessionId || "";
    if (!src) return;
    STATE.pendingJumpSource = src;
    STATE.pendingJumpEventId = evId || null;
    STATE.pendingJumpSessionId = sessId || null;
    STATE.aiJumpFocusEventId = src === "ai_chat" ? (evId || null) : null;
    STATE.rawJumpFocusEventId = src !== "ai_chat" ? (evId || null) : null;
    if (src === "ai_chat") {
      STATE.aiQuery = "";
      STATE.aiProviderFilter = "all";
      STATE.aiPrivacyFilter = "all";
      if (sessId) STATE.aiSelectedSessionId = sessId;
    } else {
      if (evId) STATE.rawStreamSelectedId = evId;
      STATE.rawStreamQuery = "";
      STATE.rawStreamKind = "all";
      STATE.rawStreamSub = "all";
      STATE.rawStreamDomain = "";
      STATE.rawStreamPrivacy = "all";
    }
    switchTab("channels", src);
  } else if (act === "plugin-action") {
    const pid = el.dataset.pluginId || "";
    const aid = el.dataset.actionId || "";
    const lbl = el.dataset.label || aid;
    const src = el.dataset.source || "";
    STATE.showChatImportMenu = false;
    if (typeof triggerRawPluginSync === "function" && src) {
      triggerRawPluginSync(pid, aid, lbl, src);
    } else if (typeof runPluginAction === "function") {
      runPluginAction(pid, aid, lbl);
    }
  } else if (act === "filter-sub") {
    const src = el.dataset.source || "";
    const sub = el.dataset.sub || "all";
    if (typeof setRawStreamSub === "function" && src) setRawStreamSub(src, sub);
  } else if (act === "filter-domain") {
    const dom = el.dataset.domain || "";
    if (typeof setRawStreamDomain === "function") setRawStreamDomain(dom);
  } else if (act === "delete-im-session") {
    const sid = el.dataset.sessionId || "";
    const sname = el.dataset.sessionName || sid;
    if (typeof deleteChatSession === "function" && sid) deleteChatSession(sid, sname);
  } else if (act === "copy-session-ctx") {
    const sname = el.dataset.sessionName || "";
    if (typeof copySessionContext === "function") copySessionContext(sname);
  } else if (act === "copy-distill-prompt") {
    if (typeof copyDistillPromptForAgent === "function") {
      copyDistillPromptForAgent(el.dataset.productName || "", el.dataset.sessionName || "");
    }
  } else if (act === "copy-ai-turn") {
    const tid = el.dataset.turnId || "";
    const t = (STATE.aiSessionTurns || []).find(x => x.id === tid);
    if (t) {
      const full = (STATE.rawFullTextCache || {})[tid];
      copyTextVal(full !== undefined ? full : (t.body_text || ""), "已复制该条发言");
    }
  } else if (act === "copy-ai-thread") {
    if (typeof copyAIChatThreadForAgent === "function") copyAIChatThreadForAgent(el.dataset.title || "");
  } else if (act === "copy-url") {
    const u = el.dataset.url || "";
    if (u) copyTextVal(u, "已复制链接");
  } else if (act === "uninstall-plugin") {
    if (typeof uninstallPlugin === "function") uninstallPlugin(el.dataset.pluginId || "", el.dataset.pluginName || "");
  } else if (act === "install-plugin-url") {
    if (typeof installPluginFromUrl === "function") installPluginFromUrl(el.dataset.url || "");
  } else if (act === "fetch-registry") {
    if (typeof fetchPluginRegistryCatalog === "function") fetchPluginRegistryCatalog(el.dataset.url || "");
  } else if (act === "remove-registry") {
    if (typeof removePluginRegistry === "function") removePluginRegistry(el.dataset.url || "");
  } else if (act === "select-vault-subject") {
    if (typeof selectVaultSubject === "function") selectVaultSubject(el.dataset.subject || "self");
  } else if (act === "submit-verdict") {
    if (typeof submitVerdict === "function") {
      submitVerdict(
        el.dataset.itemKind || "",
        el.dataset.itemId || "",
        el.dataset.verdict || "",
        el.dataset.noteId || "",
        el.dataset.project || "",
        el.dataset.title || "",
      );
    }
  } else if (act === "run-sample-query") {
    STATE.queryDraft = el.dataset.query || "";
    if (typeof renderQuery === "function") renderQuery();
    if (typeof runDebugQuery === "function") runDebugQuery();
  } else if (act === "filter-ai-provider") {
    if (typeof setAIProviderFilter === "function") setAIProviderFilter(el.dataset.provider || "all");
  } else if (act === "open-ai-session") {
    if (typeof openAIChatSession === "function") openAIChatSession(el.dataset.sessionId || "", false);
  } else if (act === "toggle-ai-session-privacy") {
    if (typeof toggleAIChatSessionPrivacy === "function") {
      toggleAIChatSessionPrivacy(el.dataset.sessionId || "", el.dataset.tier || "local_only");
    }
  } else if (act === "load-full-text") {
    if (typeof loadRawEventFullText === "function") loadRawEventFullText(el.dataset.eventId || "");
  } else if (act === "select-raw-item") {
    const eid = el.dataset.eventId || "";
    if (eid) {
      STATE.rawStreamSelectedId = eid;
      STATE.rawJumpFocusEventId = null;
      STATE.showChatConfig = false;
      STATE.showVoiceMoreMenu = false;
      STATE.showRawFilterMenu = false;
      STATE.showClipTypeMenu = false;
      STATE.showClipBoardMenu = false;
      STATE.showClipDetailMore = false;
      STATE.openCalRowMenuId = null;
      if (typeof renderChannels === "function") renderChannels();
    }
  } else if (act === "copy-raw-body") {
    ev.stopPropagation();
    if (typeof copyRawStreamBodyOnly === "function") copyRawStreamBodyOnly(el.dataset.eventId || "");
  } else if (act === "copy-raw-agent") {
    if (typeof copyRawStreamEventForAgent === "function") copyRawStreamEventForAgent(el.dataset.eventId || "");
  } else if (act === "clear-raw-filters") {
    if (typeof clearRawStreamFilters === "function") clearRawStreamFilters(el.dataset.source || "");
  } else if (act === "retry-raw-stream") {
    if (typeof loadSourceRawStream === "function") loadSourceRawStream(el.dataset.source || STATE.rawStreamSource || "");
  } else if (act === "clear-ai-filters") {
    if (typeof clearAIChatFilters === "function") clearAIChatFilters();
  } else if (act === "expand-voice-spans") {
    const eid = el.dataset.eventId || "";
    if (eid) {
      STATE.voiceShowAllSpans = { ...(STATE.voiceShowAllSpans || {}), [eid]: true };
      if (typeof renderChannels === "function") renderChannels();
    }
  }
});

document.addEventListener("keydown", (ev) => {
  if (ev.key !== "Enter" && ev.key !== " ") return;
  const el = ev.target && ev.target.closest ? ev.target.closest("[data-action][role='button']") : null;
  if (!el || el.tagName === "BUTTON" || el.tagName === "A") return;
  ev.preventDefault();
  el.click();
});
function pct(v) { return (Number(v || 0) * 100).toFixed(1) + "%"; }
function fmtNum(n) { return Number(n || 0).toLocaleString("en-US"); }
function fmtCompact(n) {
  const v = Number(n || 0);
  if (v >= 10000) return `${(v / 1000).toFixed(1).replace(/\.0$/, "")}k`;
  if (v >= 1000) return `${(v / 1000).toFixed(1)}k`;
  return String(v);
}

function fmtDurationHuman(ms) {
  const totalSec = Math.max(0, Math.round(Number(ms || 0) / 1000));
  if (!totalSec) return "0s";
  const h = Math.floor(totalSec / 3600);
  const m = Math.floor((totalSec % 3600) / 60);
  const s = totalSec % 60;
  if (h > 0) return m > 0 ? `${h}h ${m}m` : `${h}h`;
  if (m > 0) return s > 0 ? `${m}m ${s}s` : `${m}m`;
  return `${s}s`;
}

function fmtDayBucket(tsMs) {
  if (!tsMs) return "更早";
  const d = new Date(Number(tsMs));
  if (isNaN(d.getTime())) return "更早";
  const now = new Date();
  const startOf = (x) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const diffDays = Math.round((startOf(now) - startOf(d)) / 86400000);
  if (diffDays === 0) return "今天";
  if (diffDays === 1) return "昨天";
  if (diffDays === -1) return "明天";
  const wd = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"][d.getDay()];
  if (d.getFullYear() === now.getFullYear()) return `${d.getMonth() + 1} 月 ${d.getDate()} 日 · ${wd}`;
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

function fmtClockOnly(tsMs) {
  if (!tsMs) return "";
  const d = new Date(Number(tsMs));
  if (isNaN(d.getTime())) return "";
  return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}

function _mdInline(rawEscaped, opts) {
  const options = opts || {};
  let s = String(rawEscaped || "").replace(/\u0000/g, "");
  const tokens = [];
  const stash = (html) => {
    const idx = tokens.length;
    tokens.push(html);
    return `\u0000T${idx}\u0000`;
  };
  const restoreOne = (txt) => txt.replace(/\u0000T(\d+)\u0000/g, (_, idx) => tokens[Number(idx)] || "");
  s = s.replace(/`([^`\n]+)`/g, (_, inner) => stash(`<code>${inner}</code>`));
  // Optional XSS-safe [[wiki-link]] / [[target|alias]] buttons for Knowledge read-only Markdown reader.
  // Input is already HTML-escaped via esc(); unescape entities for target resolution & reject dangerous schemes strictly.
  if (options.enableWikiLinks) {
    s = s.replace(/\[\[([^\[\]\n]{1,220})\]\]/g, (_, rawInner) => {
      const pipeIdx = rawInner.indexOf("|");
      const targetPart = (pipeIdx >= 0 ? rawInner.slice(0, pipeIdx) : rawInner).trim();
      const aliasPart = pipeIdx >= 0 ? rawInner.slice(pipeIdx + 1).trim() : "";
      const unwrappedTargetEsc = targetPart.replace(
        /\u0000T(\d+)\u0000/g,
        (_, idx) => (tokens[Number(idx)] || "").replace(/^<code>|<\/code>$/g, ""),
      );
      const rawTarget = _unescapeHtmlEntities(unwrappedTargetEsc).trim();
      if (!rawTarget || /^(?:javascript|vbscript|data)\s*:/i.test(rawTarget)) {
        return stash(`<code>[[${restoreOne(rawInner)}]]</code>`);
      }
      const cleanRawTarget = (rawTarget.split("#")[0] || "").trim() || rawTarget;
      let labelHtml = aliasPart ? restoreOne(aliasPart) : "";
      if (!labelHtml) {
        if (typeof options.resolveWikiLabel === "function") {
          try {
            const resolved = options.resolveWikiLabel(cleanRawTarget);
            if (resolved) labelHtml = esc(resolved);
          } catch (_) {}
        }
        if (!labelHtml) {
          const base = cleanRawTarget.replace(/\.md$/i, "");
          labelHtml = esc(base.includes("/") ? base.split("/").pop() : base);
        }
      }
      return stash(
        `<button type="button" class="kn-md-wikilink" data-kn-action="vault-wikilink" data-wiki-target="${esc(cleanRawTarget)}">${labelHtml}</button>`,
      );
    });
  }
  // Handle file:// Markdown images/links BEFORE emitting any <a> tags and stash emitted HTML
  // so no later regex can cross tag boundaries (prevents stored XSS & `*` mangling in filenames).
  s = s.replace(_MD_FILE_IMG_RE, (_, alt) => String(alt || "").trim());
  s = s.replace(_MD_FILE_LINK_RE, (_, label) => {
    const trimmed = String(label || "").trim();
    if (/^\u0000T\d+\u0000$/.test(trimmed)) return trimmed;
    const unwrapped = trimmed.replace(/\u0000T(\d+)\u0000/g, (_, idx) => (tokens[Number(idx)] || "").replace(/^<code>|<\/code>$/g, ""));
    return stash(`<code>${unwrapped}</code>`);
  });
  s = s.replace(_MD_BARE_FILE_URL_RE, (rawMatch) => {
    const m = rawMatch.match(/^(.*?)([.,;:!?]+)$/);
    const urlPart = m ? m[1] : rawMatch;
    const trail = m ? m[2] : "";
    return stash(`<code>${_mdBareFileLabel(urlPart)}</code>`) + trail;
  });
  // Strictly allow only http:// and https:// links; neutralize javascript:/data:/vbscript: links into inert text
  s = s.replace(
    /\[([^\]\n]{1,240})\]\((https?:\/\/[^\s<>'"\)\u0000]{1,1024})\)/g,
    (_, label, url) => stash(`<a href="${url}" target="_blank" rel="noopener noreferrer">${restoreOne(label)}</a>`),
  );
  s = s.replace(
    /\[([^\]\n]{1,240})\]\((?:javascript|vbscript|data)\s*:[^)\n]*\)/gi,
    (_, label) => stash(`<span class="md-blocked-link">${restoreOne(label)}</span>`),
  );
  s = s.replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
  s = s.replace(/(^|[^*])\*([^*\n]+)\*(?!\*)/g, "$1<em>$2</em>");
  return restoreOne(s);
}

const _MD_FILE_URL_TARGET =
  "file:\\/\\/[^()\\r\\n<>\"'\\u0000]{1,512}(?:\\([^()\\r\\n<>\"'\\u0000]{0,120}\\)[^()\\r\\n<>\"'\\u0000]{0,512}){0,4}";
const _MD_FILE_IMG_RE = new RegExp(`!\\[([^\\]\\n]{0,240})\\]\\(${_MD_FILE_URL_TARGET}\\)`, "gi");
const _MD_FILE_LINK_RE = new RegExp(`\\[([^\\]\\n]{1,240})\\]\\(${_MD_FILE_URL_TARGET}\\)`, "gi");
const _MD_BARE_FILE_URL_RE = /file:\/\/[^\s<>'"\)\]\u0000\u3000-\u303F\uFF00-\uFFEF]{1,1024}/gi;

function _mdBareFileLabel(escapedUrl) {
  const stripped = String(escapedUrl || "").replace(/[?#].*$/, "").replace(/\/+$/, "");
  const seg = stripped.split("/").pop() || "";
  if (!seg) return "本地文件";
  if (!seg.includes("%")) return seg;
  return seg.replace(/(?:%[0-9A-Fa-f]{2})+/g, (seq) => {
    try { return esc(decodeURIComponent(seq)); } catch (_) { return seq; }
  });
}

function _splitMdTableCells(line) {
  let s = String(line || "").trim();
  if (s.startsWith("|")) s = s.slice(1);
  if (s.endsWith("|") && !s.endsWith("\\|")) s = s.slice(0, -1);
  const cells = [];
  let cur = "";
  for (let i = 0; i < s.length; i++) {
    if (s[i] === "\\" && s[i + 1] === "|") {
      cur += "|";
      i++;
    } else if (s[i] === "|") {
      cells.push(cur.trim());
      cur = "";
    } else {
      cur += s[i];
    }
  }
  cells.push(cur.trim());
  return cells;
}

function _isMdTableSep(line) {
  const s = String(line || "").trim();
  if (!s.includes("-") || !s.includes("|")) return false;
  const cells = _splitMdTableCells(s);
  return cells.length >= 1 && cells.every(c => /^:?-{3,}:?$/.test(c));
}

function _unescapeHtmlEntities(s) {
  return String(s || "")
    .replace(/&quot;/g, "\"")
    .replace(/&#39;/g, "'")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&amp;/g, "&");
}

function _stripYamlFrontmatter(text) {
  const s = String(text || "").replace(/\r\n/g, "\n");
  if (!s.startsWith("---\n") && !s.startsWith("---\r\n")) return s;
  const endMatch = s.slice(4).match(/^---[ \t]*(?:\n|$)/m);
  if (!endMatch || typeof endMatch.index !== "number") return s;
  const fmBlock = s.slice(4, 4 + endMatch.index);
  // Require at least one YAML key: value line so a leading horizontal rule is not mistakenly stripped
  if (!/^[A-Za-z0-9_.\u4e00-\u9fff-]+\s*:/m.test(fmBlock)) return s;
  return s.slice(4 + endMatch.index + endMatch[0].length);
}

function renderSafeMarkdown(text, opts) {
  const options = opts || {};
  let rawSrc = String(text || "").replace(/\r\n/g, "\n");
  if (options.stripFrontmatter !== false) {
    rawSrc = _stripYamlFrontmatter(rawSrc);
  }
  const src = rawSrc.trim();
  if (!src) return `<p style="color:var(--muted);">（暂无正文内容）</p>`;
  const lines = src.split("\n");
  const out = [];
  let inCode = false;
  let codeBuf = [];
  let listType = null;
  let paraBuf = [];

  const flushPara = () => {
    if (!paraBuf.length) return;
    out.push(`<p>${paraBuf.map(l => _mdInline(esc(l), options)).join("<br />")}</p>`);
    paraBuf = [];
  };
  const closeList = () => {
    if (!listType) return;
    out.push(listType === "ol" ? "</ol>" : "</ul>");
    listType = null;
  };

  for (let i = 0; i < lines.length; i++) {
    const ln = lines[i];
    if (ln.trim().startsWith("```")) {
      flushPara();
      closeList();
      if (inCode) {
        out.push(`<pre><code>${esc(codeBuf.join("\n"))}</code></pre>`);
        codeBuf = [];
        inCode = false;
      } else {
        inCode = true;
      }
      continue;
    }
    if (inCode) {
      codeBuf.push(ln);
      continue;
    }
    if (!ln.trim()) {
      flushPara();
      closeList();
      continue;
    }
    if (ln.includes("|") && i + 1 < lines.length && _isMdTableSep(lines[i + 1])) {
      flushPara();
      closeList();
      const headers = _splitMdTableCells(ln);
      const sepCells = _splitMdTableCells(lines[i + 1]);
      const aligns = sepCells.map(c => {
        if (c.startsWith(":") && c.endsWith(":")) return "center";
        if (c.endsWith(":")) return "right";
        return "left";
      });
      i += 2;
      const bodyRows = [];
      while (i < lines.length && lines[i].trim() && lines[i].includes("|")) {
        bodyRows.push(_splitMdTableCells(lines[i]));
        i++;
      }
      i--;
      const colCount = Math.max(headers.length, sepCells.length);
      const headHtml = Array.from({ length: colCount }, (_, ci) => {
        const align = aligns[ci] ? ` style="text-align:${aligns[ci]};"` : "";
        return `<th${align}>${_mdInline(esc(headers[ci] || ""), options)}</th>`;
      }).join("");
      const bodyHtml = bodyRows.map(row => `<tr>${
        Array.from({ length: colCount }, (_, ci) => {
          const align = aligns[ci] ? ` style="text-align:${aligns[ci]};"` : "";
          return `<td${align}>${_mdInline(esc(row[ci] || ""), options)}</td>`;
        }).join("")
      }</tr>`).join("");
      out.push(`<div class="md-table-wrap"><table><thead><tr>${headHtml}</tr></thead>${bodyHtml ? `<tbody>${bodyHtml}</tbody>` : ""}</table></div>`);
      continue;
    }
    const hMatch = ln.match(/^(#{1,6})\s+(.+)$/);
    if (hMatch) {
      flushPara();
      closeList();
      const lvl = hMatch[1].length;
      out.push(`<h${lvl}>${_mdInline(esc(hMatch[2].trim()), options)}</h${lvl}>`);
      continue;
    }
    if (/^(-{3,}|\*{3,}|_{3,})$/.test(ln.trim())) {
      flushPara();
      closeList();
      out.push("<hr />");
      continue;
    }
    const bqMatch = ln.match(/^>\s?(.*)$/);
    if (bqMatch) {
      flushPara();
      closeList();
      out.push(`<blockquote>${_mdInline(esc(bqMatch[1]), options)}</blockquote>`);
      continue;
    }
    const ulMatch = ln.match(/^\s*[-*+]\s+(.+)$/);
    if (ulMatch) {
      flushPara();
      if (listType !== "ul") { closeList(); out.push("<ul>"); listType = "ul"; }
      const taskMatch = ulMatch[1].match(/^\[([ xX])\]\s+(.+)$/);
      if (taskMatch) {
        const checked = taskMatch[1].toLowerCase() === "x";
        out.push(`<li class="md-task-item"><span class="md-task-box ${checked ? "is-checked" : ""}" aria-hidden="true">${checked ? "✓" : ""}</span><span>${_mdInline(esc(taskMatch[2]), options)}</span></li>`);
      } else {
        out.push(`<li>${_mdInline(esc(ulMatch[1]), options)}</li>`);
      }
      continue;
    }
    const olMatch = ln.match(/^\s*\d+\.\s+(.+)$/);
    if (olMatch) {
      flushPara();
      if (listType !== "ol") { closeList(); out.push("<ol>"); listType = "ol"; }
      out.push(`<li>${_mdInline(esc(olMatch[1]), options)}</li>`);
      continue;
    }
    closeList();
    paraBuf.push(ln);
  }
  if (inCode && codeBuf.length) {
    out.push(`<pre><code>${esc(codeBuf.join("\n"))}</code></pre>`);
  }
  flushPara();
  closeList();
  return out.join("");
}

function channelIconSvg(source) {
  const map = {
    ai_chat: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>`,
    clipboard: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="8" y="2" width="8" height="4" rx="1"/><path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2"/></svg>`,
    voice: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2"/><line x1="12" y1="19" x2="12" y2="22"/></svg>`,
    browser: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><line x1="2" y1="12" x2="22" y2="12"/><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/></svg>`,
    chat: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M17 10c0-3.3-3.1-6-7-6S3 6.7 3 10c0 1.8.9 3.4 2.4 4.5L4.5 17l2.9-1.2c.8.2 1.7.2 2.6.2"/><path d="M21 15c0-2.5-2.5-4.5-5.5-4.5S10 12.5 10 15s2.5 4.5 5.5 4.5c.7 0 1.4-.1 2-.3L20 20l-.7-2c1-.8 1.7-1.8 1.7-3z"/></svg>`,
    rss: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 11a9 9 0 0 1 9 9"/><path d="M4 4a16 16 0 0 1 16 16"/><circle cx="5" cy="19" r="1"/></svg>`,
    globe: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><line x1="2" y1="12" x2="22" y2="12"/></svg>`,
    mail: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="4" width="20" height="16" rx="2"/><path d="M22 7l-10 6L2 7"/></svg>`,
    calendar: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="18" rx="2"/><line x1="16" y1="2" x2="16" y2="6"/><line x1="8" y1="2" x2="8" y2="6"/><line x1="3" y1="10" x2="21" y2="10"/></svg>`,
    doc: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="8" y1="13" x2="16" y2="13"/><line x1="8" y1="17" x2="13" y2="17"/></svg>`,
    tasks: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><polyline points="9 11 12 14 22 4"/><path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11"/></svg>`,
    code: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>`,
    plug: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 22v-5"/><path d="M9 8V2"/><path d="M15 8V2"/><path d="M18 8v5a4 4 0 0 1-4 4h-4a4 4 0 0 1-4-4V8z"/></svg>`,
    window: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="2"/><line x1="3" y1="9" x2="21" y2="9"/></svg>`,
    vault: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg>`,
    "email.local": `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="4" width="20" height="16" rx="2"/><path d="M22 7l-10 6L2 7"/></svg>`,
    "calendar.local": `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="18" rx="2"/><line x1="16" y1="2" x2="16" y2="6"/><line x1="8" y1="2" x2="8" y2="6"/><line x1="3" y1="10" x2="21" y2="10"/></svg>`,
    "notes.obsidian": `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>`,
    "dev.github": `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>`,
    location: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 10c0 7-9 13-9 13s-9-6-9-13a9 9 0 0 1 18 0z"/><circle cx="12" cy="10" r="3"/></svg>`,
  };
  return map[source] || `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="12" cy="12" r="8"/></svg>`;
}

function privacyLabel(tier) {
  if (tier === "shareable") return "Agent 可用";
  if (tier === "redacted") return "脱敏可见";
  return "仅本机私密";
}

function fmtTimeShort(tsMs) {
  if (!tsMs) return "";
  const d = new Date(Number(tsMs));
  if (isNaN(d.getTime())) return "";
  const now = new Date();
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  const sameDay = d.getFullYear() === now.getFullYear() && d.getMonth() === now.getMonth() && d.getDate() === now.getDate();
  if (sameDay) return `${hh}:${mm}`;
  return `${d.getMonth() + 1}/${d.getDate()} ${hh}:${mm}`;
}

function fmtTodayDateBanner() {
  const d = new Date();
  const weekdays = ["星期日", "星期一", "星期二", "星期三", "星期四", "星期五", "星期六"];
  return `${d.getFullYear()} 年 ${d.getMonth() + 1} 月 ${d.getDate()} 日 · ${weekdays[d.getDay()]}`;
}

function patchInnerHtmlPreservingState(el, html) {
  if (!el) return;
  const scrolls = [];
  const trackSel = [
    ".mid-scroll",
    ".detail-scroll",
    ".sb-scroll",
    ".conn-scroll",
    ".ma-tree-scroll",
    ".mv2-rail",
    ".mv2-sheet.ma-sheet",
    ".kn-rail-scroll",
    ".kn-main-scroll",
    ".kn-svg-viewport",
    ".kn-allowlist-box",
    ".kn-insp-body",
    ".kn-settings-pop",
    ".kn-atlas-list-stage",
    ".kn-atlas-inspector-body",
    ".kn-staging-list",
    ".wh-im-allow-list",
  ];
  const rootScroll = el.scrollTop || 0;
  trackSel.forEach(sel => {
    const node = el.querySelector(sel);
    if (node) scrolls.push([sel, node.scrollTop || 0, node.scrollLeft || 0]);
  });
  const active = document.activeElement;
  let focusSnap = null;
  if (active && el.contains(active) && active.id && (active.tagName === "INPUT" || active.tagName === "TEXTAREA")) {
    focusSnap = {
      id: active.id,
      start: typeof active.selectionStart === "number" ? active.selectionStart : null,
      end: typeof active.selectionEnd === "number" ? active.selectionEnd : null,
    };
  }
  el.innerHTML = html;
  if (rootScroll) el.scrollTop = rootScroll;
  scrolls.forEach(([sel, top, left]) => {
    if (!top && !left) return;
    const node = el.querySelector(sel);
    if (node) {
      if (top) node.scrollTop = top;
      if (left) node.scrollLeft = left;
    }
  });
  if (focusSnap) {
    const next = document.getElementById(focusSnap.id);
    if (next && typeof next.focus === "function") {
      try {
        next.focus({ preventScroll: true });
        if (focusSnap.start != null && typeof next.setSelectionRange === "function") {
          next.setSelectionRange(focusSnap.start, focusSnap.end ?? focusSnap.start);
        }
      } catch (_) {}
    }
  }
}

let _sidebarRaf = null;
function scheduleSidebarRender() {
  if (_sidebarRaf !== null) return;
  _sidebarRaf = requestAnimationFrame(() => {
    _sidebarRaf = null;
    renderSidebar();
  });
}

function _syncRouteHash() {
  try {
    const h = STATE.tab === "channels" && STATE.selectedChannel
      ? `#channels/${encodeURIComponent(STATE.selectedChannel)}`
      : `#${encodeURIComponent(STATE.tab || "today")}`;
    if (location.hash !== h) history.replaceState(null, "", h);
  } catch (_) {}
}

function _parseFeedbackHashOpts(rawHash) {
  const qIdx = rawHash.indexOf("?");
  if (qIdx < 0) return {};
  const sp = new URLSearchParams(rawHash.slice(qIdx + 1));
  const opts = {};
  const cat = (sp.get("category") || "").trim().toLowerCase();
  if (cat === "bug" || cat === "ux" || cat === "feature") opts.category = cat;
  const msg = sp.get("message");
  if (msg) opts.prefill = msg;
  return opts;
}

function restoreRouteFromHash() {
  try {
    const raw = (location.hash || "").replace(/^#\/?/, "").trim();
    if (!raw) return;
    const pathPart = raw.split("?")[0];
    const parts = pathPart.split("/");
    const tab = decodeURIComponent(parts[0] || "");
    if (tab === "feedback") {
      const fbOpts = _parseFeedbackHashOpts(raw);
      setTimeout(() => openFeedbackModal(fbOpts), 120);
      return;
    }
    const valid = new Set(["today", "knowledge", "warehouse", "channels", "agents", "plugins", "vault", "memory", "profiles", "debug"]);
    if (!valid.has(tab)) return;
    STATE.tab = tab;
    if (tab === "channels" && parts[1]) {
      STATE.selectedChannel = decodeURIComponent(parts.slice(1).join("/"));
    }
    ["today", "knowledge", "warehouse", "channels", "agents", "plugins", "vault", "memory", "profiles", "debug"].forEach(t => {
      const el = document.getElementById("tab-" + t);
      if (el) el.classList.toggle("hidden", t !== STATE.tab);
    });
  } catch (_) {}
}

window.addEventListener("hashchange", () => {
  try {
    const raw = (location.hash || "").replace(/^#\/?/, "").trim();
    if (!raw) return;
    const pathPart = raw.split("?")[0];
    const parts = pathPart.split("/");
    const tab = decodeURIComponent(parts[0] || "");
    if (tab === "feedback") {
      openFeedbackModal(_parseFeedbackHashOpts(raw));
      return;
    }
    const valid = new Set(["today", "knowledge", "warehouse", "channels", "agents", "plugins", "vault", "memory", "profiles", "debug"]);
    if (!valid.has(tab)) return;
    const chSrc = tab === "channels" && parts[1] ? decodeURIComponent(parts.slice(1).join("/")) : undefined;
    if (STATE.tab === tab && (!chSrc || STATE.selectedChannel === chSrc)) return;
    switchTab(tab, chSrc);
  } catch (_) {}
});

function switchTab(name, channelSource) {
  if (name === "feedback") {
    openFeedbackModal();
    return;
  }
  dismissNonErrorToast();
  if (name === "query" || name === "benchmarks") {
    STATE.tab = "debug";
    STATE.debugSub = name;
  } else {
    STATE.tab = name;
  }
  if (channelSource || STATE.tab !== "channels") {
    STATE.showChatImportMenu = false;
    STATE.showImDetailMore = false;
    STATE.showImFilterMenu = false;
    STATE.showVoiceMoreMenu = false;
    STATE.showAiProviderMenu = false;
    STATE.showAiPrivacyMenu = false;
    STATE.showAiDetailMore = false;
    STATE.showRawFilterMenu = false;
    STATE.showCalPrivacyMenu = false;
    STATE.showClipTypeMenu = false;
    STATE.showClipBoardMenu = false;
    STATE.showClipDetailMore = false;
    STATE.openCalRowMenuId = null;
    STATE.editingImProjectSessionId = null;
    STATE.imProjectDraft = "";
  }
  if (channelSource) {
    STATE.selectedChannel = channelSource;
    STATE.showChatConfig = false;
    STATE.showChatPaste = false;
    STATE.showChatDistill = false;
    STATE.batchMode = false;
    STATE.batchSelectedIds = {};
  }
  if (STATE.tab === "warehouse" || STATE.tab === "plugins" || STATE.tab === "profiles" || STATE.tab === "channels") {
    STATE.sidebarMoreOpen = true;
  }
  _syncRouteHash();
  ["today", "knowledge", "warehouse", "channels", "agents", "plugins", "vault", "memory", "profiles", "debug"].forEach(t => {
    const el = document.getElementById("tab-" + t);
    if (el) el.classList.toggle("hidden", t !== STATE.tab);
  });
  renderSidebar();
  if (STATE.tab === "today") loadTimeline();
  if (STATE.tab === "knowledge" && typeof loadKnowledge === "function") loadKnowledge();
  if (STATE.tab === "warehouse" && typeof loadWarehouse === "function") loadWarehouse();
  if (STATE.tab === "memory") loadMemoryLibrary();
  if (STATE.tab === "agents") loadAgents();
  if (STATE.tab === "plugins") loadPlugins();
  if (STATE.tab === "channels") {
    renderChannels();
    const selCh = ((STATE.channels || {}).channels || []).find(c => c.source === STATE.selectedChannel);
    const isImPlugin = Boolean(selCh && selCh.is_plugin && (selCh.ui_views || []).includes("im_threads"));
    const isReservedSlot = Boolean(selCh && (selCh.category === "reserved" || selCh.category === "planned"));
    if (isImPlugin) {
      if (STATE.pendingJumpSource === selCh.source && STATE.pendingJumpSessionId && typeof openPluginSession === "function") {
        const jumpSid = STATE.pendingJumpSessionId;
        STATE.pendingJumpSource = null;
        STATE.pendingJumpEventId = null;
        STATE.pendingJumpSessionId = null;
        openPluginSession(jumpSid);
      } else {
        autoSelectFirstPluginSession(selCh.source);
      }
      loadConnectorFeeds(selCh.source);
    } else if (STATE.selectedChannel === "ai_chat" && typeof loadAIChatSessions === "function") {
      loadAIChatSessions();
    } else if (!isReservedSlot && STATE.selectedChannel) {
      loadSourceRawStream(STATE.selectedChannel);
    }
  }
  if (STATE.tab === "vault") loadVault();
  if (STATE.tab === "profiles") {
    if (STATE.overview) {
      renderProfiles();
    } else {
      const qs = STATE.project ? ("?project=" + encodeURIComponent(STATE.project)) : "";
      fetch("/api/debug/overview" + qs).then(r => r.json()).then(ov => {
        STATE.overview = ov;
        if (STATE.tab === "profiles") renderProfiles();
      }).catch(() => renderProfiles());
    }
  }
  if (STATE.tab === "debug") setDebugSub(STATE.debugSub || "query");
}

function setDebugSub(sub) {
  STATE.debugSub = sub;
  document.querySelectorAll("#debugSubNav button").forEach(b => b.classList.toggle("on", b.dataset.dsub === sub));
  const qEl = document.getElementById("tab-query");
  const rEl = document.getElementById("tab-debug-raw");
  const bEl = document.getElementById("tab-benchmarks");
  const fEl = document.getElementById("tab-debug-fidelity");
  if (qEl) qEl.classList.toggle("hidden", sub !== "query");
  if (rEl) rEl.classList.toggle("hidden", sub !== "raw");
  if (bEl) bEl.classList.toggle("hidden", sub !== "benchmarks");
  if (fEl) fEl.classList.toggle("hidden", sub !== "memory");
  if (sub === "query") renderQuery();
  if (sub === "raw" && typeof renderDebugRawInspector === "function") renderDebugRawInspector();
  if (sub === "benchmarks") renderBenchmarks();
  if (sub === "memory" && fEl) {
    renderFidelityDebug(fEl);
  }
}

function setProjectScope(proj) {
  STATE.project = proj || "";
  reloadAll(false);
}

function selectSidebarProject(proj) {
  const next = (proj && STATE.project === proj) ? "" : (proj || "");
  STATE.project = next;
  if (next) {
    if (STATE.tab !== "memory") {
      switchTab("memory");
    } else {
      renderSidebar();
      if (typeof loadMemoryLibrary === "function") loadMemoryLibrary();
    }
    return;
  }
  renderSidebar();
  if (STATE.tab === "memory" && typeof loadMemoryLibrary === "function") {
    loadMemoryLibrary();
  } else if (STATE.tab === "knowledge" && typeof loadKnowledge === "function") {
    loadKnowledge({ silent: true });
  } else if (STATE.tab === "today") {
    loadTimeline();
  } else {
    reloadAll(false);
  }
}

async function loadTimeline() {
  try {
    const params = new URLSearchParams({
      range: STATE.timelineRange || "today",
      kind: STATE.timelineKind || "all",
      limit: "80",
    });
    if (STATE.project) params.set("project", STATE.project);
    if (STATE.timelineIncludeDismissed) params.set("include_dismissed", "true");
    STATE.timeline = await fetch("/api/timeline/memory?" + params.toString()).then(r => r.json());
    renderToday();
    renderSidebar();
  } catch (err) {
    console.error(err);
  }
}

async function refreshTimelineAndOverview() {
  await loadTimeline();
  try {
    const qs = STATE.project ? ("?project=" + encodeURIComponent(STATE.project)) : "";
    const ov = await fetch("/api/debug/overview" + qs).then(r => r.json());
    STATE.overview = ov;
    if (!STATE.project && ov && Array.isArray(ov.projects)) {
      STATE.globalOverviewProjects = ov.projects;
      if (ov.project_profiles) STATE.globalOverviewProjectProfiles = ov.project_profiles;
    }
    if (typeof loadMemoryLibrary === "function") {
      await loadMemoryLibrary({ silent: true });
    } else if (typeof renderMemory === "function") {
      renderMemory();
    }
    renderSidebar();
  } catch (_) {}
}

async function reloadAll(announce) {
  const btn = document.getElementById("refreshBtn");
  if (btn) btn.classList.add("spin");
  const safeRender = (fn, fallbackId) => {
    try { fn(); } catch (err) {
      console.error(err);
      const box = fallbackId ? document.getElementById(fallbackId) : null;
      if (box) box.innerHTML = `<div class="list"><div class="empty"><strong>界面渲染异常</strong>${esc(String(err))}</div></div>`;
    }
  };
  safeRender(renderSidebar);
  if (!STATE.timeline) safeRender(renderToday, "tab-today");
  try {
    const qs = STATE.project ? ("?project=" + encodeURIComponent(STATE.project)) : "";
    const chUrl = announce ? "/api/channels/status?refresh=true" : "/api/channels/status";
    const agUrl = announce ? "/api/agents/status?refresh=true" : "/api/agents/status";
    const pTl = loadTimeline();
    const pKn = (STATE.tab === "knowledge" && typeof loadKnowledge === "function")
      ? loadKnowledge({ silent: Boolean(!announce && typeof KN_STATE !== "undefined" && KN_STATE.loaded) })
      : Promise.resolve();
    if (typeof loadFeedMemoryDiffs === "function") loadFeedMemoryDiffs(true);
    if (typeof loadDreamControlStatus === "function") loadDreamControlStatus(true);
    if (hasNativeActionBridge()) refreshNativeHostStatus();
    const pAg = fetch(agUrl).then(r => r.json()).then(ag => {
      STATE.agents = ag;
      if (STATE.tab === "agents") safeRender(renderAgents, "tab-agents");
      if (STATE.tab === "today") safeRender(renderToday, "tab-today");
      scheduleSidebarRender();
    });
    const pPl = fetch("/api/plugins").then(r => r.json()).then(pl => {
      STATE.plugins = pl;
      if (STATE.tab === "plugins") {
        safeRender(renderPlugins, "tab-plugins");
        if (typeof prefetchSubscribedRegistries === "function") prefetchSubscribedRegistries(false);
      }
      if (STATE.tab === "today" && typeof renderTodayRailSlot === "function") {
        renderTodayRailSlot();
      }
      scheduleSidebarRender();
    });
    const pMem = loadMemoryLibrary();
    const pWf = fetch("/api/channels/chat/feeds?surface=all&limit=100").then(r => r.json()).then(wf => {
      STATE.wxFeeds = wf;
      const selCh = ((STATE.channels || {}).channels || []).find(c => c.source === STATE.selectedChannel);
      const isIm = Boolean(selCh && selCh.is_plugin && (selCh.ui_views || []).includes("im_threads"));
      const inDebugRaw = STATE.tab === "debug" && STATE.debugSub === "raw";
      if ((STATE.tab === "channels" || inDebugRaw) && isIm) {
        safeRender(renderChannels, inDebugRaw ? "tab-debug-raw-stage" : "tab-channels");
      }
    });
    const pCh = fetch(chUrl).then(r => r.json()).then(ch => {
      STATE.channels = ch;
      scheduleSidebarRender();
      if (STATE.tab === "today" && typeof renderTodayRailSlot === "function") {
        renderTodayRailSlot();
      }
      if (STATE.tab === "plugins") safeRender(renderPlugins, "tab-plugins");
      if (STATE.tab === "warehouse" && typeof loadWarehouse === "function") {
        loadWarehouse(Boolean(announce), { skipChannelsFetch: true });
      }
      if (STATE.tab === "debug" && STATE.debugSub === "raw" && typeof renderDebugRawInspector === "function") {
        safeRender(renderDebugRawInspector, "tab-debug-raw");
      }
      if (STATE.tab === "channels") {
        safeRender(renderChannels, "tab-channels");
        const selCh = (ch.channels || []).find(c => c.source === STATE.selectedChannel)
          || (ch.builtin_modules || []).find(m => m.source === STATE.selectedChannel);
        if (selCh) {
          const isIm = selCh.is_plugin && (selCh.ui_views || []).includes("im_threads");
          const isRes = selCh.category === "reserved" || selCh.category === "planned";
          if (isIm) autoSelectFirstPluginSession(selCh.source);
          else if (selCh.source === "ai_chat" && typeof loadAIChatSessions === "function") loadAIChatSessions();
          else if (!isRes) loadSourceRawStream(selCh.source);
        }
      }
    });
    const pVt = fetch("/api/vault/status").then(r => r.json()).then(vt => {
      STATE.vault = vt;
      if (STATE.tab === "vault") safeRender(renderVault, "tab-vault");
      if (STATE.tab === "today" && typeof renderTodayRailSlot === "function") {
        renderTodayRailSlot();
      }
      scheduleSidebarRender();
      if (vt && vt.unlocked) loadAutofillPreview();
    });
    const pBm = fetch("/api/debug/benchmarks").then(r => r.json()).then(bm => {
      STATE.benchmarks = bm;
      if (STATE.tab === "debug") safeRender(renderBenchmarks, "tab-benchmarks");
    });
    const pOv = fetch("/api/debug/overview" + qs).then(r => r.json()).then(ov => {
      STATE.overview = ov;
      if (!STATE.project && ov && Array.isArray(ov.projects)) {
        STATE.globalOverviewProjects = ov.projects;
        if (ov.project_profiles) STATE.globalOverviewProjectProfiles = ov.project_profiles;
      }
      if (STATE.tab === "profiles") safeRender(renderProfiles, "tab-profiles");
      if (STATE.tab === "debug") {
        if (STATE.debugSub === "memory") safeRender(renderFidelityDebug, "tab-debug-fidelity");
        else if (STATE.debugSub === "benchmarks") safeRender(renderBenchmarks, "tab-benchmarks");
        else if (STATE.debugSub === "raw" && typeof renderDebugRawInspector === "function") safeRender(renderDebugRawInspector, "tab-debug-raw");
        else safeRender(renderQuery, "tab-query");
      }
      scheduleSidebarRender();
    });
    const pUpd = fetch("/api/v1/app/update")
      .then(r => (r && r.ok ? r.json() : null))
      .then(u => {
        if (u && u.ok && typeof u.update_available === "boolean") {
          STATE.appUpdate = u;
          scheduleSidebarRender();
          if (STATE.updateModalOpen) renderUpdateModal();
          // Cold-start update check is non-blocking; if background refresh just started, quietly hydrate once.
          if (!u.checked && !STATE._appUpdateHydrateScheduled) {
            STATE._appUpdateHydrateScheduled = true;
            setTimeout(() => {
              fetch("/api/v1/app/update")
                .then(r2 => (r2 && r2.ok ? r2.json() : null))
                .then(u2 => {
                  if (u2 && u2.ok && typeof u2.update_available === "boolean") {
                    STATE.appUpdate = u2;
                    scheduleSidebarRender();
                    if (STATE.updateModalOpen) renderUpdateModal();
                  }
                })
                .catch(() => {});
            }, 5000);
          }
        }
      })
      .catch(() => {});
    const pTel = fetch("/api/v1/telemetry/status?preview=0")
      .then(r => (r.ok ? r.json() : null))
      .then(tel => {
        if (tel && tel.ok) {
          STATE.telemetry = tel;
          scheduleSidebarRender();
          if (TELEMETRY_UI.open) renderTelemetryModal();
        }
      })
      .catch(() => {});
    await Promise.allSettled([pTl, pKn, pMem, pAg, pPl, pWf, pCh, pVt, pBm, pOv, pUpd, pTel]);
    if (!STATE._onboardingBootChecked && typeof initOnboardingOnBoot === "function") {
      STATE._onboardingBootChecked = true;
      initOnboardingOnBoot();
    }
    if (announce) showToast("已刷新本地状态");
  } finally {
    if (btn) btn.classList.remove("spin");
  }
}

function renderScopeBar() {
  renderSidebar();
}

function _bindSidebarEvents() {
  const aside = document.getElementById("sidebar") || document.querySelector(".sidebar");
  if (!aside || aside.dataset.sbBound === "1") return;
  aside.dataset.sbBound = "1";
  aside.addEventListener("click", (ev) => {
    const btn = ev.target instanceof Element ? ev.target.closest("[data-sb-action]") : null;
    if (!btn || !aside.contains(btn)) return;
    const act = btn.dataset.sbAction;
    if (act === "open-cmdk") {
      if (typeof openCmdK === "function") openCmdK();
    } else if (act === "cycle-theme") {
      cycleTheme();
    } else if (act === "reload-all") {
      reloadAll(true);
    } else if (act === "switch-tab") {
      const tab = btn.dataset.tab || "today";
      const ch = btn.dataset.channel || undefined;
      switchTab(tab, ch);
    } else if (act === "toggle-more") {
      STATE.sidebarMoreOpen = !STATE.sidebarMoreOpen;
      renderSidebar();
    } else if (act === "open-market") {
      STATE.sidebarMoreOpen = true;
      STATE.pluginsSub = "market";
      STATE.pluginOriginFilter = "all";
      switchTab("plugins");
      if (typeof renderPlugins === "function") renderPlugins();
    } else if (act === "select-project") {
      selectSidebarProject(btn.dataset.project || "");
    } else if (act === "clear-project") {
      selectSidebarProject("");
    } else if (act === "toggle-projects") {
      STATE.sidebarProjectsExpanded = !STATE.sidebarProjectsExpanded;
      renderSidebar();
    } else if (act === "open-onboarding") {
      if (typeof openOnboardingOverlay === "function") openOnboardingOverlay();
    } else if (act === "open-feedback") {
      openFeedbackModal();
    } else if (act === "open-settings") {
      openSettingsModal();
    } else if (act === "open-telemetry") {
      openTelemetryModal();
    } else if (act === "dismiss-telemetry-invite") {
      dismissTelemetryInviteNow();
    } else if (act === "open-update") {
      openUpdateModal();
    } else if (act === "dismiss-update") {
      dismissAppUpdateNow();
    } else if (act === "check-update") {
      checkAppUpdateNow();
    }
  });
  aside.addEventListener("change", (ev) => {
    const sel = ev.target instanceof Element ? ev.target.closest("#projectSel") : null;
    if (!sel || !aside.contains(sel)) return;
    setProjectScope(sel.value);
  });
  const scrollEl = aside.querySelector(".sb-scroll");
  if (scrollEl && scrollEl.dataset.sbScrollBound !== "1") {
    scrollEl.dataset.sbScrollBound = "1";
    const syncScroll = () => {
      scrollEl.classList.toggle("is-scrolled", (scrollEl.scrollTop || 0) > 2);
    };
    scrollEl.addEventListener("scroll", syncScroll, { passive: true });
    syncScroll();
  }
}

function renderSidebar() {
  _bindSidebarEvents();
  const navEl = document.getElementById("sidebarNav");
  const footEl = document.getElementById("sidebarFoot");
  if (!navEl || !footEl) return;

  const primaryItems = [
    {
      tab: "today",
      label: "今天",
      ic: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><polyline points="12 7 12 12 15 14"/></svg>`,
    },
    {
      tab: "knowledge",
      label: "知识",
      ic: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="5" cy="12" r="2.5"/><circle cx="19" cy="6" r="2.5"/><circle cx="19" cy="18" r="2.5"/><path d="M7.5 11.2 16.5 6.8"/><path d="M7.5 12.8 16.5 17.2"/></svg>`,
    },
    {
      tab: "memory",
      label: "记忆全景",
      ic: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2a7 7 0 0 0-7 7c0 2.5 1.3 4.7 3.3 6L9 19h6l.7-4c2-1.3 3.3-3.5 3.3-6a7 7 0 0 0-7-7z"/><line x1="9" y1="22" x2="15" y2="22"/></svg>`,
    },
    {
      tab: "agents",
      label: "接入 Agent",
      ic: `<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/></svg>`,
    },
    {
      tab: "vault",
      label: "加密资料库",
      ic: channelIconSvg("vault"),
    },
  ];

  const inMoreTab = STATE.tab === "warehouse" || STATE.tab === "plugins" || STATE.tab === "profiles" || STATE.tab === "channels";
  if (STATE._sbLastTab !== STATE.tab) {
    STATE._sbLastTab = STATE.tab;
    if (inMoreTab) STATE.sidebarMoreOpen = true;
  }
  const isMoreOpen = Boolean(STATE.sidebarMoreOpen);

  const ov = STATE.overview || {};
  const atlas = STATE.memAtlas || {};
  const atlasProfiles = atlas.project_profiles && typeof atlas.project_profiles === "object"
    ? atlas.project_profiles
    : {};
  const ovProfiles = (STATE.globalOverviewProjectProfiles && typeof STATE.globalOverviewProjectProfiles === "object")
    ? STATE.globalOverviewProjectProfiles
    : (ov.project_profiles && typeof ov.project_profiles === "object" ? ov.project_profiles : {});
  const profiledSet = new Set();
  if (Array.isArray(STATE.memAtlasGlobalProfiles)) {
    STATE.memAtlasGlobalProfiles.forEach(k => { if (k && k !== "unassigned") profiledSet.add(String(k)); });
  }
  if (Array.isArray(atlasProfiles)) {
    atlasProfiles.forEach(p => { if (p && (p.project || p.slug)) profiledSet.add(String(p.project || p.slug)); });
  } else {
    Object.keys(atlasProfiles).forEach(k => { if (k && k !== "unassigned") profiledSet.add(k); });
  }
  if (Array.isArray(ovProfiles)) {
    ovProfiles.forEach(p => { if (p && (p.project || p.slug)) profiledSet.add(String(p.project || p.slug)); });
  } else {
    Object.keys(ovProfiles).forEach(k => { if (k && k !== "unassigned") profiledSet.add(k); });
  }
  // Keep sidebar project ranking anchored to global counts; never overwrite with project-filtered STATE.memAtlas
  const artifactCounts = {};
  if (STATE.memAtlasGlobalCounts && typeof STATE.memAtlasGlobalCounts === "object") {
    Object.entries(STATE.memAtlasGlobalCounts).forEach(([k, v]) => {
      if (k && k !== "unassigned" && Number(v) > 0) artifactCounts[k] = Number(v);
    });
  } else if (!STATE.project) {
    [...(Array.isArray(atlas.memories) ? atlas.memories : []), ...(Array.isArray(atlas.decisions) ? atlas.decisions : [])]
      .forEach(item => {
        const p = String((item && (item.project || (item.effective_scope && item.effective_scope.project))) || "").trim();
        if (p && p !== "unassigned") artifactCounts[p] = (artifactCounts[p] || 0) + 1;
      });
  }

  const ovProjects = Array.isArray(STATE.globalOverviewProjects) && STATE.globalOverviewProjects.length
    ? STATE.globalOverviewProjects
    : (ov.projects || []);
  const projMap = new Map();
  ovProjects.forEach((p, idx) => {
    const name = String((p && p.project) || "").trim();
    if (!name || name === "unassigned") return;
    projMap.set(name, {
      name,
      idx,
      events: Number(p.event_count || 0),
      artifacts: Number(p.memory_count || 0) + Number(p.decision_count || 0) + Number(artifactCounts[name] || 0),
      hasProfile: Boolean(p.has_profile || profiledSet.has(name)),
    });
  });
  Object.keys(artifactCounts).forEach(name => {
    if (!projMap.has(name)) {
      projMap.set(name, {
        name,
        idx: projMap.size,
        events: 0,
        artifacts: artifactCounts[name],
        hasProfile: profiledSet.has(name),
      });
    }
  });
  profiledSet.forEach(name => {
    if (!projMap.has(name)) {
      projMap.set(name, { name, idx: projMap.size, events: 0, artifacts: 0, hasProfile: true });
    }
  });

  const projNames = Array.from(projMap.values())
    .sort((a, b) => {
      const aPri = (a.hasProfile || a.artifacts > 0) ? 1 : 0;
      const bPri = (b.hasProfile || b.artifacts > 0) ? 1 : 0;
      if (bPri !== aPri) return bPri - aPri;
      if (b.artifacts !== a.artifacts) return b.artifacts - a.artifacts;
      if (b.events !== a.events) return b.events - a.events;
      return a.idx - b.idx;
    })
    .map(p => p.name);

  if (STATE.project && !projNames.includes(STATE.project)) {
    projNames.unshift(STATE.project);
  }
  const SB_TOP_PROJECTS_CAP = 5;
  const projExpanded = Boolean(STATE.sidebarProjectsExpanded);
  const hasMoreProjs = projNames.length > SB_TOP_PROJECTS_CAP;
  let visibleProjs = projExpanded ? projNames : projNames.slice(0, SB_TOP_PROJECTS_CAP);
  if (!projExpanded && STATE.project && !visibleProjs.includes(STATE.project)) {
    visibleProjs = [...projNames.slice(0, SB_TOP_PROJECTS_CAP - 1), STATE.project];
  }

  const prevNavScroll = navEl.scrollTop || 0;
  navEl.innerHTML = `
    <nav class="sb-primary" aria-label="主导航">
      ${primaryItems.map(it => `
        <button type="button" class="sb-item ${STATE.tab === it.tab ? "on" : ""}" data-sb-action="switch-tab" data-tab="${esc(it.tab)}">
          <span class="sb-ic">${it.ic}</span>
          <span class="sb-name">${esc(it.label)}</span>
        </button>
      `).join("")}

      <button type="button" class="sb-item sb-more-btn ${isMoreOpen ? "open" : ""} ${(!isMoreOpen && inMoreTab) ? "on" : ""}" data-sb-action="toggle-more" aria-expanded="${isMoreOpen ? "true" : "false"}" aria-controls="sidebarMorePanel">
        <span class="sb-ic" aria-hidden="true">
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="5" cy="12" r="1.4" fill="currentColor"/><circle cx="12" cy="12" r="1.4" fill="currentColor"/><circle cx="19" cy="12" r="1.4" fill="currentColor"/></svg>
        </span>
        <span class="sb-name">更多</span>
        <span class="sb-chev" aria-hidden="true">
          <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 12 15 18 9"/></svg>
        </span>
      </button>

      <div id="sidebarMorePanel" class="sb-more-panel ${isMoreOpen ? "" : "hidden"}">
        <button type="button" class="sb-item sb-sub-item ${STATE.tab === "warehouse" || STATE.tab === "plugins" || STATE.tab === "channels" ? "on" : ""}" data-sb-action="switch-tab" data-tab="warehouse">
          <span class="sb-ic"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="4"/><path d="M12 3v5m7.8 8.5-4.3-2.5M4.2 16.5l4.3-2.5"/></svg></span>
          <span class="sb-name">上下文仓</span>
        </button>
        <button type="button" class="sb-item sb-sub-item ${STATE.tab === "profiles" ? "on" : ""}" data-sb-action="switch-tab" data-tab="profiles">
          <span class="sb-ic"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/></svg></span>
          <span class="sb-name">项目档案</span>
        </button>
      </div>
    </nav>

    <div class="sb-proj-section">
      <div class="sb-sec sb-proj-head">
        <span>项目</span>
        <div style="display:inline-flex;align-items:center;gap:4px;">
          ${STATE.project ? `<button type="button" class="sb-proj-clear" data-sb-action="clear-project" title="查看全部项目">全部</button>` : ""}
          ${hasMoreProjs && projExpanded ? `<button type="button" class="sb-proj-clear" data-sb-action="toggle-projects" title="收起全部项目">收起</button>` : ""}
        </div>
      </div>
      <div class="sb-proj-list" role="list">
        ${visibleProjs.length
          ? visibleProjs.map(proj => `
              <button type="button" class="sb-item sb-proj-item ${STATE.project === proj ? "on" : ""}" data-sb-action="select-project" data-project="${esc(proj)}" title="在记忆全景中查看「${esc(proj)}」">
                <span class="sb-ic" aria-hidden="true">
                  <svg width="13.5" height="13.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/></svg>
                </span>
                <span class="sb-name">${esc(proj)}</span>
              </button>
            `).join("")
          : `<div class="sb-proj-empty">暂无活跃项目</div>`}
      </div>
      ${hasMoreProjs ? `
        <button type="button" class="sb-proj-more" data-sb-action="toggle-projects" aria-expanded="${projExpanded ? "true" : "false"}">
          <span>${projExpanded ? "收起项目" : `展开全部项目 (${projNames.length})`}</span>
        </button>
      ` : ""}
    </div>
  `;
  if (prevNavScroll) navEl.scrollTop = prevNavScroll;
  navEl.classList.toggle("is-scrolled", (navEl.scrollTop || 0) > 2);

  const upd = STATE.appUpdate;
  const curVerTag = upd && upd.current_version ? _formatVersionTag(upd.current_version) : "";
  const latestVerTag = upd && upd.latest_version ? _formatVersionTag(upd.latest_version) : "";
  const showUpdPill = Boolean(upd && upd.update_available && !upd.dismissed && latestVerTag);
  const updPillHtml = showUpdPill ? `
    <div class="sb-update-pill" data-testid="sidebar-update-pill">
      <button type="button" class="sb-update-main" data-sb-action="open-update" title="发现新版本 ${esc(latestVerTag)}，点击查看更新方式">
        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 19V5"/><polyline points="5 12 12 5 19 12"/></svg>
        <span class="sb-update-label">${esc(latestVerTag)}</span>
      </button>
      <button type="button" class="sb-update-act" data-sb-action="open-update">更新</button>
      <button type="button" class="sb-update-dismiss" data-sb-action="dismiss-update" title="忽略此版本" aria-label="忽略此版本">
        <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
      </button>
    </div>
  ` : "";

  const tel = STATE.telemetry;
  const showTelInvite = Boolean(!showUpdPill && tel && tel.should_show_upgrade_invite);
  const telInviteHtml = showTelInvite ? `
    <div class="sb-update-pill" data-testid="sidebar-telemetry-invite">
      <button type="button" class="sb-update-main" data-sb-action="open-telemetry" title="可选：加入匿名用户体验改进计划，查看明文预览">
        <span class="sb-update-label">体验改进计划 · 可选</span>
      </button>
      <button type="button" class="sb-update-act" data-sb-action="open-telemetry">查看</button>
      <button type="button" class="sb-update-dismiss" data-sb-action="dismiss-telemetry-invite" title="暂不参与" aria-label="暂不参与">
        <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
      </button>
    </div>
  ` : "";

  footEl.innerHTML = `
    <select id="projectSel" class="hidden" aria-hidden="true" tabindex="-1">
      <option value="" ${STATE.project === "" ? "selected" : ""}>全部项目</option>
      ${projNames.map(p => `<option value="${esc(p)}" ${STATE.project === p ? "selected" : ""}>${esc(p)}</option>`).join("")}
    </select>
    ${updPillHtml}
    ${telInviteHtml}
    <div class="sb-foot-row">
      <button type="button" class="sb-engine-status sb-engine-btn" data-sb-action="check-update" title="${esc(curVerTag ? `本地引擎就绪 · ${curVerTag} · 点击检查更新` : "点击检查更新")}"><span class="sb-engine-dot" aria-hidden="true"></span><span>${STATE.appUpdateChecking ? "正在检查更新…" : "本地引擎就绪"}</span></button>
      <div class="sb-foot-btns">
        <button type="button" class="sb-debug-btn" data-sb-action="open-feedback" title="提交问题或建议">
          <span>反馈</span>
        </button>
        <button type="button" class="sb-debug-btn ${STATE.settingsModalOpen || STATE.tab === "debug" ? "on" : ""}" data-sb-action="open-settings" title="应用设置与开发者调试">
          <span>设置</span>
        </button>
      </div>
    </div>
  `;
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", _bindSidebarEvents);
} else {
  _bindSidebarEvents();
}

// ==================== In-App Instant Feedback Modal ====================
const _MODAL_CLOSE_ICON_SVG = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>`;

function _formatVersionTag(raw) {
  const s = String(raw || "").trim();
  if (!s) return "";
  return /^\d/.test(s) ? `v${s}` : s;
}

function _upgradeModalHeaderCloseBtn(modal, dataAttr, dataVal) {
  if (!modal) return;
  const closeBtn = modal.querySelector(".modal-head button");
  if (!closeBtn) return;
  closeBtn.type = "button";
  closeBtn.className = "md-icon-btn";
  closeBtn.removeAttribute("onclick");
  closeBtn.setAttribute(dataAttr, dataVal);
  closeBtn.setAttribute("aria-label", "关闭");
  closeBtn.setAttribute("title", "关闭");
  closeBtn.innerHTML = _MODAL_CLOSE_ICON_SVG;
}

function _bindFeedbackModalEvents() {
  const modal = document.getElementById("feedbackModal");
  if (!modal) return;
  _upgradeModalHeaderCloseBtn(modal, "data-fb-action", "close");
  modal.removeAttribute("onclick");
  if (modal.dataset.fbBound === "1") return;
  modal.dataset.fbBound = "1";
  modal.addEventListener("click", (ev) => {
    if (ev.target === modal) {
      closeFeedbackModal();
      return;
    }
    const btn = ev.target instanceof Element ? ev.target.closest("[data-fb-action]") : null;
    if (!btn || !modal.contains(btn)) return;
    const act = btn.dataset.fbAction;
    if (act === "close") {
      closeFeedbackModal();
    } else if (act === "set-category") {
      setFeedbackCategory(btn.dataset.category || "bug");
    } else if (act === "toggle-include-diag") {
      toggleFeedbackDiag(!FEEDBACK_UI.includeDiag);
    } else if (act === "toggle-diag-preview") {
      toggleFeedbackDiagPreview();
    } else if (act === "copy-fallback") {
      copyFeedbackFallback();
    } else if (act === "submit") {
      submitInAppFeedback();
    }
  });
  modal.addEventListener("input", (ev) => {
    const t = ev.target;
    if (!(t instanceof Element)) return;
    if (t.id === "fbMessageInput") FEEDBACK_UI.message = t.value;
    else if (t.id === "fbContactInput") FEEDBACK_UI.contact = t.value;
  });
  modal.addEventListener("change", (ev) => {
    const t = ev.target;
    if (t instanceof HTMLInputElement && t.dataset.fbField === "include-diag") {
      toggleFeedbackDiag(t.checked);
    }
  });
}

const FEEDBACK_ENDPOINT = "https://rawmemory.app/api/beta-feedback";
const FEEDBACK_CONTACT_KEY = "rawmemory_feedback_contact_v1";
const FEEDBACK_UI = {
  open: false,
  category: "bug",
  message: "",
  contact: "",
  includeDiag: true,
  showDiagPreview: false,
  diagLoading: false,
  diagText: "",
  diagVersion: "",
  diagAgents: [],
  history: [],
  submitting: false,
  result: null,
};

function _readSavedFeedbackContact() {
  try {
    return localStorage.getItem(FEEDBACK_CONTACT_KEY) || "";
  } catch (_) {
    return "";
  }
}

function _saveFeedbackContact(val) {
  try {
    localStorage.setItem(FEEDBACK_CONTACT_KEY, String(val || "").trim());
  } catch (_) {}
}

async function openFeedbackModal(opts = {}) {
  const modal = document.getElementById("feedbackModal");
  if (!modal) return;
  _bindFeedbackModalEvents();
  FEEDBACK_UI.open = true;
  FEEDBACK_UI.category = opts.category || "bug";
  if (typeof opts.prefill === "string") {
    FEEDBACK_UI.message = opts.prefill;
  } else if (FEEDBACK_UI.result && FEEDBACK_UI.result.ok) {
    FEEDBACK_UI.message = "";
  }
  if (!FEEDBACK_UI.contact) {
    FEEDBACK_UI.contact = _readSavedFeedbackContact();
  }
  FEEDBACK_UI.result = null;
  FEEDBACK_UI.showDiagPreview = false;
  modal.classList.remove("hidden");
  renderFeedbackModal();

  FEEDBACK_UI.diagLoading = true;
  renderFeedbackModal();
  try {
    const [diagRes, histRes] = await Promise.allSettled([
      fetch("/api/feedback/diagnostics"),
      fetch("/api/feedback/history?limit=5"),
    ]);
    if (diagRes.status === "fulfilled" && diagRes.value.ok) {
      const data = await diagRes.value.json();
      FEEDBACK_UI.diagText = data.text || "";
      FEEDBACK_UI.diagVersion = data.package_version || "";
      FEEDBACK_UI.diagAgents = Array.isArray(data.connected_agents) ? data.connected_agents : [];
    }
    if (histRes.status === "fulfilled" && histRes.value.ok) {
      const hData = await histRes.value.json();
      FEEDBACK_UI.history = Array.isArray(hData.items) ? hData.items : [];
    }
  } catch (_) {
    FEEDBACK_UI.diagText = "";
  } finally {
    FEEDBACK_UI.diagLoading = false;
    if (FEEDBACK_UI.open) renderFeedbackModal();
  }
}

function closeFeedbackModal() {
  FEEDBACK_UI.open = false;
  const modal = document.getElementById("feedbackModal");
  if (modal) modal.classList.add("hidden");
}

function setFeedbackCategory(cat) {
  FEEDBACK_UI.category = cat;
  renderFeedbackModal();
}

function toggleFeedbackDiag(checked) {
  FEEDBACK_UI.includeDiag = Boolean(checked);
  renderFeedbackModal();
}

function toggleFeedbackDiagPreview() {
  FEEDBACK_UI.showDiagPreview = !FEEDBACK_UI.showDiagPreview;
  renderFeedbackModal();
}

async function copyFeedbackFallback() {
  const text = [
    `[Category] ${FEEDBACK_UI.category}`,
    `[Message]\n${FEEDBACK_UI.message || "(empty)"}`,
    FEEDBACK_UI.includeDiag && FEEDBACK_UI.diagText ? `\n[Scrubbed Diagnostics]\n${FEEDBACK_UI.diagText}` : "",
  ].filter(Boolean).join("\n");
  try {
    await navigator.clipboard.writeText(text);
    showToast("已复制脱敏反馈内容，可直接粘贴到 GitHub Issue");
  } catch (_) {
    showToast("复制失败，请手动展开脱敏摘要复制");
  }
}

async function submitInAppFeedback() {
  const msgEl = document.getElementById("fbMessageInput");
  const contactEl = document.getElementById("fbContactInput");
  if (msgEl) FEEDBACK_UI.message = msgEl.value;
  if (contactEl) FEEDBACK_UI.contact = contactEl.value;

  const msg = (FEEDBACK_UI.message || "").trim();
  if (!msg) {
    showToast("请先写一句你遇到的问题或建议");
    if (msgEl) msgEl.focus();
    return;
  }

  _saveFeedbackContact(FEEDBACK_UI.contact);
  FEEDBACK_UI.submitting = true;
  FEEDBACK_UI.result = null;
  renderFeedbackModal();

  const catLabel = FEEDBACK_UI.category === "bug"
    ? "bug"
    : (FEEDBACK_UI.category === "ux" ? "ux" : "feature");
  const resolvedVer = FEEDBACK_UI.diagVersion || (STATE && STATE.update && STATE.update.current_version) || "";
  const payload = {
    source: "in-app",
    category: catLabel,
    releaseTag: resolvedVer ? (resolvedVer.startsWith("v") ? resolvedVer : `v${resolvedVer}`) : "unknown",
    lang: "zh",
    currentTab: STATE.tab || "today",
    contact: (FEEDBACK_UI.contact || "").trim(),
    agents: FEEDBACK_UI.diagAgents || [],
    blocker: catLabel === "feature" ? "" : msg,
    suggestions: catLabel === "feature" ? msg : "",
    diagnostics: FEEDBACK_UI.includeDiag ? (FEEDBACK_UI.diagText || "") : "",
  };

  try {
    const res = await fetch(FEEDBACK_ENDPOINT, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.ok) {
      throw new Error(data.error || `HTTP ${res.status}`);
    }
    FEEDBACK_UI.result = {
      ok: true,
      id: data.id || "",
      githubIssueUrl: data.githubIssueUrl || "",
      linearIssueId: data.linearIssueId || "",
    };
    fetch("/api/feedback/history", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        id: data.id || `fb_local_${Date.now()}`,
        category: catLabel,
        summary: msg.slice(0, 300),
        github_issue_url: data.githubIssueUrl || "",
        linear_issue_id: data.linearIssueId || "",
        source: "in-app",
      }),
    })
      .then(r => (r.ok ? r.json() : null))
      .then(saved => {
        if (saved && saved.item) {
          FEEDBACK_UI.history = [saved.item, ...FEEDBACK_UI.history.filter(x => x.id !== saved.item.id)].slice(0, 5);
          if (FEEDBACK_UI.open) renderFeedbackModal();
        }
      })
      .catch(() => {});
    showToast("反馈已直达开发团队，感谢！");
  } catch (err) {
    FEEDBACK_UI.result = {
      ok: false,
      error: String(err.message || err),
    };
  } finally {
    FEEDBACK_UI.submitting = false;
    if (FEEDBACK_UI.open) renderFeedbackModal();
  }
}

function renderFeedbackModal() {
  const body = document.getElementById("feedbackModalBody");
  if (!body) return;
  const cats = [
    { key: "bug", label: "遇到 Bug / 报错" },
    { key: "ux", label: "没看懂 / 体验卡顿" },
    { key: "feature", label: "功能建议" },
  ];
  const res = FEEDBACK_UI.result;
  const resultHtml = res
    ? (res.ok
      ? `<div class="fb-result ok">
           <div><strong>✓ 已收到反馈（编号 <code>${esc(res.id)}</code>）</strong></div>
           <div style="margin-top:4px;">已实时同步给开发团队，我们会尽快跟进。</div>
           ${res.githubIssueUrl ? `<div style="margin-top:6px;"><a href="${esc(res.githubIssueUrl)}" target="_blank" rel="noopener" style="color:var(--accent);font-weight:600;">查看公开 GitHub Issue 追踪进度 ↗</a></div>` : ""}
         </div>`
      : `<div class="fb-result err">
           <div><strong>暂时无法连接反馈服务器</strong>（${esc(res.error || "网络波动")}）</div>
           <div style="margin-top:6px;display:flex;gap:8px;flex-wrap:wrap;">
             <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-fb-action="copy-fallback">复制脱敏报告</button>
             <a class="md-btn md-btn--filled md-btn--compact" href="https://github.com/rawmemory/context-instrumentality-project/issues/new" target="_blank" rel="noopener" style="text-decoration:none;">前往 GitHub 提 Issue ↗</a>
           </div>
         </div>`)
    : "";

  body.innerHTML = `
    <div class="fb-form">
      <div class="fb-cat-row">
        ${cats.map(c => `<button type="button" class="fb-cat-btn ${FEEDBACK_UI.category === c.key ? "on" : ""}" data-fb-action="set-category" data-category="${c.key}">${c.label}</button>`).join("")}
      </div>

      <textarea
        id="fbMessageInput"
        class="fb-textarea"
        placeholder="简述遇到的问题或想要的改进…"
      >${esc(FEEDBACK_UI.message)}</textarea>

      <input
        id="fbContactInput"
        class="fb-input"
        type="text"
        value="${esc(FEEDBACK_UI.contact)}"
        placeholder="联系方式（选填，邮箱或 GitHub 账号，仅用于回复）"
      />

      <div class="fb-diag-box">
        <div class="fb-diag-top">
          <label class="fb-diag-chk">
            <button
              type="button"
              class="md-switch ${FEEDBACK_UI.includeDiag ? "on" : ""}"
              role="switch"
              aria-checked="${FEEDBACK_UI.includeDiag ? "true" : "false"}"
              aria-label="附带本机脱敏环境摘要"
              data-fb-action="toggle-include-diag"
            ></button>
            <span>附带本机脱敏环境摘要（强烈推荐，定位快 10 倍）</span>
          </label>
          <button type="button" class="fd-link-btn" data-fb-action="toggle-diag-preview">
            ${FEEDBACK_UI.showDiagPreview ? "收起预览" : (FEEDBACK_UI.diagLoading ? "采集中…" : "预览脱敏全文")}
          </button>
        </div>
        <div class="fb-diag-note">仅含版本号、系统架构、引擎状态与脱敏错误日志；绝不包含任何记忆、对话、剪贴板、浏览 URL 或加密资料。</div>
        ${FEEDBACK_UI.showDiagPreview ? `<pre class="fb-diag-pre">${esc(FEEDBACK_UI.diagText || (FEEDBACK_UI.diagLoading ? "正在采集脱敏摘要…" : "(暂无日志)"))}</pre>` : ""}
      </div>

      ${resultHtml}

      ${FEEDBACK_UI.history && FEEDBACK_UI.history.length ? `
        <div class="fb-diag-box" style="gap:5px;">
          <div style="font-size:11.5px;font-weight:650;color:var(--fg-2);">本机最近提交记录（你的 AI Agent 也可查询）</div>
          ${FEEDBACK_UI.history.slice(0, 4).map(h => `
            <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;font-size:11.5px;color:var(--muted);">
              <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">
                <code>${esc(h.id || "")}</code> · ${esc((h.summary || "").slice(0, 48))}
              </span>
              ${h.github_issue_url ? `<a href="${esc(h.github_issue_url)}" target="_blank" rel="noopener" style="color:var(--accent);flex:none;text-decoration:none;">GitHub ↗</a>` : ""}
            </div>
          `).join("")}
        </div>
      ` : ""}

      <div class="fb-actions">
        <a href="https://rawmemory.app/beta#feedback" target="_blank" rel="noopener" style="font-size:11.5px;color:var(--muted);text-decoration:none;">或在网页端填写详细问卷 ↗</a>
        <div style="display:flex;gap:8px;">
          <button type="button" class="md-btn md-btn--outlined" data-fb-action="close">取消</button>
          <button type="button" class="md-btn md-btn--filled" ${FEEDBACK_UI.submitting ? "disabled" : ""} data-fb-action="submit">
            ${FEEDBACK_UI.submitting ? "发送中…" : "立即发送反馈"}
          </button>
        </div>
      </div>
    </div>
  `;
}

document.addEventListener("keydown", (ev) => {
  if (ev.key === "Escape" && typeof PERM_PRIMER_STATE !== "undefined" && PERM_PRIMER_STATE.open) {
    ev.preventDefault();
    ev.stopImmediatePropagation();
    closePermissionPrimer();
    return;
  }
  if (ev.key === "Escape" && FEEDBACK_UI.open) {
    closeFeedbackModal();
  }
  if (ev.key === "Escape" && typeof TELEMETRY_UI !== "undefined" && TELEMETRY_UI.open) {
    closeTelemetryModal();
  }
  if (ev.key === "Escape" && STATE.updateModalOpen) {
    closeUpdateModal();
  }
  if (ev.key === "Escape" && STATE.settingsModalOpen) {
    closeSettingsModal();
  }
  if (ev.key === "Escape" && STATE.warehouseConfigSource && typeof closeWarehouseConfig === "function") {
    closeWarehouseConfig();
  }
});

// ==================== Global Settings Modal (Theme, Onboarding, Telemetry & Developer Debug) ====================
function _bindSettingsModalEvents() {
  const modal = document.getElementById("settingsModal");
  if (!modal || modal.dataset.settingsBound === "1") return;
  modal.dataset.settingsBound = "1";
  modal.addEventListener("click", (ev) => {
    if (ev.target === modal) {
      closeSettingsModal();
      return;
    }
    const btn = ev.target instanceof Element ? ev.target.closest("[data-settings-action]") : null;
    if (!btn || !modal.contains(btn)) return;
    const act = btn.dataset.settingsAction;
    if (act === "close") {
      closeSettingsModal();
    } else if (act === "set-theme") {
      const next = btn.dataset.theme || "system";
      STATE.theme = next;
      try { localStorage.setItem("rm_theme", next); } catch (_) {}
      applyTheme();
      renderSettingsModal();
    } else if (act === "open-onboarding") {
      closeSettingsModal();
      if (typeof openOnboardingOverlay === "function") openOnboardingOverlay();
    } else if (act === "open-telemetry") {
      closeSettingsModal();
      openTelemetryModal();
    } else if (act === "open-feedback") {
      closeSettingsModal();
      openFeedbackModal();
    } else if (act === "check-update") {
      closeSettingsModal();
      checkAppUpdateNow();
    } else if (act === "open-debug") {
      const dsub = btn.dataset.dsub || "raw";
      closeSettingsModal();
      STATE.debugSub = dsub;
      switchTab("debug");
    }
  });
}

function openSettingsModal() {
  _bindSettingsModalEvents();
  const modal = document.getElementById("settingsModal");
  if (!modal) return;
  STATE.settingsModalOpen = true;
  renderSettingsModal();
  modal.classList.remove("hidden");
  renderSidebar();
}

function closeSettingsModal() {
  const modal = document.getElementById("settingsModal");
  if (modal) modal.classList.add("hidden");
  STATE.settingsModalOpen = false;
  renderSidebar();
}

function renderSettingsModal() {
  const body = document.getElementById("settingsModalBody");
  if (!body) return;
  const theme = STATE.theme || "system";
  const upd = STATE.appUpdate || {};
  const curVerTag = upd.current_version ? _formatVersionTag(upd.current_version) : "";
  const tel = STATE.telemetry || {};
  const telOn = Boolean(tel.enabled);
  body.innerHTML = `
    <div class="settings-sec">
      <div class="settings-sec-title">常规与外观</div>
      <div class="settings-row">
        <div>
          <div class="settings-row-t">外观主题</div>
          <div class="settings-row-s">浅色、深色或自动跟随 macOS 系统外观</div>
        </div>
        <div class="md-seg" role="tablist" aria-label="外观主题">
          <button type="button" class="md-seg-btn ${theme === "system" ? "on" : ""}" data-settings-action="set-theme" data-theme="system">跟随系统</button>
          <button type="button" class="md-seg-btn ${theme === "light" ? "on" : ""}" data-settings-action="set-theme" data-theme="light">浅色</button>
          <button type="button" class="md-seg-btn ${theme === "dark" ? "on" : ""}" data-settings-action="set-theme" data-theme="dark">深色</button>
        </div>
      </div>
      <div class="settings-row">
        <div>
          <div class="settings-row-t">新手引导与权限体检</div>
          <div class="settings-row-s">复查本地采集权限、客户端接入与默认配置</div>
        </div>
        <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-settings-action="open-onboarding">打开引导</button>
      </div>
      <div class="settings-row">
        <div>
          <div class="settings-row-t">用户体验改进计划</div>
          <div class="settings-row-s">当前状态：${telOn ? "已开启匿名统计" : "未开启（默认关闭）"} · 可查看完整明文预览</div>
        </div>
        <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-settings-action="open-telemetry">查看设置</button>
      </div>
      <div class="settings-row">
        <div>
          <div class="settings-row-t">版本与问题反馈</div>
          <div class="settings-row-s">${curVerTag ? `当前版本 ${esc(curVerTag)}` : "本地桌面引擎就绪"} · 诊断日志自动脱敏</div>
        </div>
        <div style="display:flex;gap:6px;">
          <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-settings-action="check-update">检查更新</button>
          <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-settings-action="open-feedback">提交反馈</button>
        </div>
      </div>
    </div>

    <div class="settings-sec settings-sec--dev">
      <div class="settings-sec-title">开发者与调试模式</div>
      <div class="settings-row">
        <div>
          <div class="settings-row-t">L0 原始采集检验器</div>
          <div class="settings-row-s">仅在排查采集漏录、校对语音转写、或检查折叠后的工具调用原文时进入；日常浏览不展示原始正文</div>
        </div>
        <button type="button" class="md-btn md-btn--tonal md-btn--compact" data-settings-action="open-debug" data-dsub="raw">打开 L0 检验器 →</button>
      </div>
      <div class="settings-row">
        <div>
          <div class="settings-row-t">检索联调与评测套件</div>
          <div class="settings-row-s">上下文召回探针、基准评测回归与记忆忠实度裁决</div>
        </div>
        <button type="button" class="md-btn md-btn--outlined md-btn--compact" data-settings-action="open-debug" data-dsub="query">进入调试台 →</button>
      </div>
    </div>
  `;
}

if (typeof window !== "undefined") {
  window.addEventListener("rm:themechange", () => {
    if (STATE.tab === "warehouse" && typeof renderWarehouse === "function") {
      renderWarehouse();
    }
  });
}

// ==================== Opt-In Experience Improvement Telemetry Modal (REC-269) ====================
const TELEMETRY_UI = {
  open: false,
  loading: false,
  saving: false,
  showPreview: true,
};

function _bindTelemetryModalEvents() {
  const modal = document.getElementById("telemetryModal");
  if (!modal) return;
  _upgradeModalHeaderCloseBtn(modal, "data-tel-action", "close");
  if (modal.dataset.telBound === "1") return;
  modal.dataset.telBound = "1";
  modal.addEventListener("click", (ev) => {
    if (ev.target === modal) {
      closeTelemetryModal();
      return;
    }
    const btn = ev.target instanceof Element ? ev.target.closest("[data-tel-action]") : null;
    if (!btn || !modal.contains(btn)) return;
    const act = btn.dataset.telAction;
    if (act === "close") closeTelemetryModal();
    else if (act === "toggle") {
      const cur = Boolean(STATE.telemetry && STATE.telemetry.configured_enabled);
      updateTelemetryConfig({ enabled: !cur });
    } else if (act === "reset-id") {
      updateTelemetryConfig({ reset_id: true });
    } else if (act === "toggle-preview") {
      TELEMETRY_UI.showPreview = !TELEMETRY_UI.showPreview;
      renderTelemetryModal();
    }
  });
}

async function openTelemetryModal() {
  const modal = document.getElementById("telemetryModal");
  if (!modal) return;
  _bindTelemetryModalEvents();
  TELEMETRY_UI.open = true;
  TELEMETRY_UI.loading = true;
  modal.classList.remove("hidden");
  renderTelemetryModal();
  try {
    const res = await fetch("/api/v1/telemetry/status?preview=1");
    if (res.ok) {
      const data = await res.json();
      if (data && data.ok) STATE.telemetry = data;
    }
  } catch (_) {}
  TELEMETRY_UI.loading = false;
  if (TELEMETRY_UI.open) renderTelemetryModal();
}

function closeTelemetryModal() {
  TELEMETRY_UI.open = false;
  const modal = document.getElementById("telemetryModal");
  if (modal) modal.classList.add("hidden");
}

async function updateTelemetryConfig(patch) {
  if (TELEMETRY_UI.saving) return;
  TELEMETRY_UI.saving = true;
  if (TELEMETRY_UI.open) renderTelemetryModal();
  try {
    const res = await fetch("/api/v1/telemetry/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch || {}),
    });
    const data = await res.json().catch(() => ({}));
    if (res.ok && data.ok) {
      STATE.telemetry = data;
      scheduleSidebarRender();
      if (patch && patch.reset_id) showToast("已重新生成随机匿名 ID");
      else if (patch && patch.enabled === true) showToast("已加入匿名用户体验改进计划，感谢支持！");
      else if (patch && patch.enabled === false) showToast("已关闭匿名统计，保持完全离线");
    }
  } catch (_) {
    showToast("保存体验计划设置失败");
  } finally {
    TELEMETRY_UI.saving = false;
    if (TELEMETRY_UI.open) renderTelemetryModal();
  }
}

async function dismissTelemetryInviteNow() {
  if (STATE.telemetry) {
    STATE.telemetry.should_show_upgrade_invite = false;
    STATE.telemetry.invite_dismissed = true;
    scheduleSidebarRender();
  }
  try {
    await fetch("/api/v1/telemetry/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ invite_dismissed: true }),
    });
  } catch (_) {}
}

function renderTelemetryModal() {
  const body = document.getElementById("telemetryModalBody");
  if (!body) return;
  const tel = STATE.telemetry || {};
  const enabled = Boolean(tel.enabled);
  const envDisabled = Boolean(tel.env_disabled);
  const lastDay = tel.last_sent_day || "尚未发送";
  const previewJson = tel.preview_json || (TELEMETRY_UI.loading ? "正在生成本机明文预览…" : "{}");

  body.innerHTML = `
    <div class="fb-form">
      <div class="fb-diag-box">
        <div class="fb-diag-top">
          <label class="fb-diag-chk">
            <button
              type="button"
              class="md-switch ${enabled ? "on" : ""}"
              role="switch"
              aria-checked="${enabled ? "true" : "false"}"
              aria-label="参与匿名用户体验改进计划"
              ${envDisabled || TELEMETRY_UI.saving ? "disabled" : ""}
              data-tel-action="toggle"
            ></button>
            <span>参与匿名用户体验改进计划（每日至多 1 次）</span>
          </label>
          <span class="chip ${enabled ? "ok" : ""}">${envDisabled ? "环境变量已禁发" : (enabled ? "已开启" : "已关闭")}</span>
        </div>
        <div class="fb-diag-note">
          默认关闭，未同意绝不发送任何请求。开启后仅在本地生成随机 UUIDv4（绝不采集硬件序列号、Apple ID 或用户名），每天最多发送 1 条纯数字与枚举心跳（版本号、系统架构、当日计数、已连客户端类型）；<strong>绝不含任何记忆内容、路径、项目名、URL 或加密资料</strong>。服务端 90 天自动删除。
        </div>
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;font-size:11.5px;color:var(--muted);">
          <span>最近上报日：<code>${esc(lastDay)}</code>${tel.install_id ? ` · 匿名 ID：<code>${esc(String(tel.install_id).slice(0, 8))}…</code>` : ""}</span>
          <div style="display:flex;gap:8px;align-items:center;">
            ${enabled ? `<button type="button" class="fd-link-btn" data-tel-action="reset-id" ${TELEMETRY_UI.saving ? "disabled" : ""}>重置随机 ID</button>` : ""}
            <button type="button" class="fd-link-btn" data-tel-action="toggle-preview">${TELEMETRY_UI.showPreview ? "收起 JSON 明文" : "展开 JSON 明文"}</button>
          </div>
        </div>
        ${TELEMETRY_UI.showPreview ? `<pre class="fb-diag-pre" data-testid="telemetry-preview-json">${esc(previewJson)}</pre>` : ""}
      </div>
      <div class="fb-actions">
        <a href="https://rawmemory.app/privacy#telemetry" target="_blank" rel="noopener" style="font-size:11.5px;color:var(--muted);text-decoration:none;">隐私政策与 90 天清理说明 ↗</a>
        <button type="button" class="md-btn md-btn--filled" data-tel-action="close">完成</button>
      </div>
    </div>
  `;
}

// ==================== Release Update Modal & Actions (REC-212) ====================
function _copyUpdateText(val, msg) {
  const text = String(val || "");
  if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
    navigator.clipboard.writeText(text).then(() => showToast(msg || "已复制")).catch(() => showToast("复制失败，请手动复制"));
  } else {
    showToast("请手动选中并复制");
  }
}

function _bindUpdateModalEvents() {
  const modal = document.getElementById("updateModal");
  if (!modal) return;
  _upgradeModalHeaderCloseBtn(modal, "data-upd-action", "close");
  if (modal.dataset.updBound === "1") return;
  modal.dataset.updBound = "1";
  modal.addEventListener("click", (ev) => {
    if (ev.target === modal) {
      closeUpdateModal();
      return;
    }
    const btn = ev.target instanceof Element ? ev.target.closest("[data-upd-action]") : null;
    if (!btn || !modal.contains(btn)) return;
    const act = btn.dataset.updAction;
    if (act === "close") {
      closeUpdateModal();
    } else if (act === "copy-cmd") {
      const cmd = (STATE.appUpdate && STATE.appUpdate.install_command) || "curl -fsSL https://rawmemory.app/install | bash";
      _copyUpdateText(cmd, "已复制更新命令，在终端粘贴运行即可完成升级");
    } else if (act === "copy-agent") {
      const upd = STATE.appUpdate || {};
      const cmd = upd.install_command || "curl -fsSL https://rawmemory.app/install | bash";
      const targetVer = upd.latest_version ? `（${upd.latest_version}）` : "";
      const prompt = `请帮我将本机的 Raw Memory 升级到最新版本${targetVer}：先阅读 https://rawmemory.app/agent-install.md，然后执行 \`${cmd}\`，完成后确认版本号和本地引擎状态。`;
      _copyUpdateText(prompt, "已复制升级指令，直接粘贴给你的 AI Agent 即可");
    } else if (act === "native-update") {
      if (hasNativeActionBridge()) {
        callNativeAction("runAppUpdate", {}, 5000).then((res) => {
          if (res && res.ok) {
            showToast("已在终端启动更新程序，完成后将自动重启 Raw Memory");
            closeUpdateModal();
          } else {
            showToast("未能自动拉起终端，请复制下方命令手动更新");
          }
        });
      }
    } else if (act === "dismiss") {
      dismissAppUpdateNow();
    } else if (act === "recheck") {
      checkAppUpdateNow({ openIfUpToDate: true });
    }
  });
}

function openUpdateModal() {
  _bindUpdateModalEvents();
  const modal = document.getElementById("updateModal");
  if (!modal) return;
  STATE.updateModalOpen = true;
  modal.classList.remove("hidden");
  renderUpdateModal();
}

function closeUpdateModal() {
  STATE.updateModalOpen = false;
  const modal = document.getElementById("updateModal");
  if (modal) modal.classList.add("hidden");
}

function renderUpdateModal() {
  const body = document.getElementById("updateModalBody");
  const titleEl = document.getElementById("updateModalTitle");
  if (!body) return;
  const upd = STATE.appUpdate || {};
  const curVer = _formatVersionTag(upd.current_version) || "当前版本";
  const latestVer = _formatVersionTag(upd.latest_version);
  const avail = Boolean(upd.update_available && latestVer);
  const installCmd = upd.install_command || "curl -fsSL https://rawmemory.app/install | bash";
  const releaseUrl = upd.release_url || "https://rawmemory.app/beta";
  const notes = upd.release_notes || "包含最新版本改进与问题修复，升级过程会自动保留全部本地记忆库与加密资料。";
  const isNative = hasNativeActionBridge();

  if (titleEl) {
    titleEl.textContent = avail ? `发现新版本 ${latestVer}` : "版本与更新";
  }

  body.innerHTML = `
    <div class="upd-wrap">
      <div class="upd-ver-row">
        <span>当前版本</span>
        <span class="upd-ver-chip">${esc(curVer)}</span>
        ${avail ? `<span>→</span><span class="upd-ver-chip latest">${esc(latestVer)}</span>` : `<span class="upd-ver-chip latest">已是最新</span>`}
      </div>
      <div class="upd-notes">${esc(notes)}</div>
      <div class="upd-cmd-box">
        <div class="upd-cmd-label">一键覆盖升级命令（自动校验 SHA-256 并保留全部本地数据）</div>
        <pre class="upd-cmd-code">${esc(installCmd)}</pre>
      </div>
      <div class="upd-actions">
        ${isNative ? `<button type="button" class="md-btn md-btn--filled" data-upd-action="native-update">立即在终端更新</button>` : ""}
        <button type="button" class="md-btn ${isNative ? "md-btn--outlined" : "md-btn--filled"}" data-upd-action="copy-cmd">复制更新命令</button>
        <button type="button" class="md-btn md-btn--outlined" data-upd-action="copy-agent">复制给 AI Agent 更新</button>
      </div>
      <div class="upd-foot">
        <a class="upd-link" href="${esc(releaseUrl)}" target="_blank" rel="noopener">查看发布详情 ↗</a>
        <div style="display:flex;align-items:center;gap:8px;">
          ${avail ? `<button type="button" class="md-btn md-btn--outlined md-btn--compact" data-upd-action="dismiss">忽略此版本</button>` : `<button type="button" class="md-btn md-btn--outlined md-btn--compact" data-upd-action="recheck">重新检查</button>`}
        </div>
      </div>
    </div>
  `;
}

async function checkAppUpdateNow(opts = {}) {
  if (STATE.appUpdateChecking) return;
  STATE.appUpdateChecking = true;
  renderSidebar();
  try {
    const res = await fetch("/api/v1/app/update?force=true");
    if (!res || !res.ok) throw new Error("检查更新失败");
    const u = await res.json();
    STATE.appUpdate = u;
    if (u && u.update_available && u.latest_version) {
      openUpdateModal();
    } else if (u && u.offline) {
      showToast("当前离线或网络受限，暂时无法检查更新");
    } else {
      const verTag = u && u.current_version ? ` (${_formatVersionTag(u.current_version)})` : "";
      showToast(`当前已是最新版本${verTag}`);
      if (opts.openIfUpToDate || STATE.updateModalOpen) renderUpdateModal();
    }
  } catch (_) {
    showToast("检查更新失败，请稍后重试");
  } finally {
    STATE.appUpdateChecking = false;
    renderSidebar();
  }
}

async function dismissAppUpdateNow() {
  const latest = (STATE.appUpdate && STATE.appUpdate.latest_version) || "";
  try {
    const res = await fetch("/api/v1/app/update/dismiss", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ version: latest }),
    });
    if (res && res.ok) {
      const u = await res.json();
      STATE.appUpdate = u;
    } else if (STATE.appUpdate) {
      STATE.appUpdate = { ...STATE.appUpdate, dismissed: true, dismissed_version: latest };
    }
    closeUpdateModal();
    renderSidebar();
    showToast("已忽略此版本，有新版本时会再次提醒");
  } catch (_) {
    showToast("忽略失败，请稍后重试");
  }
}

// ==================== Unified Just-in-Time System Permission Primer (REC-266) ====================
const PERM_PRIMER_ORDER = ["calendars", "reminders", "accessibility", "fullDiskAccess", "screenRecording"];

const PERM_PRIMER_CATALOG = {
  calendars: {
    key: "calendars",
    permField: "calendar",
    stateField: "calendarState",
    title: "日历（只读）",
    shortTitle: "日历",
    headline: "需要「日历」只读权限",
    defaultReason: "开启后，Raw Memory 可以只读同步你的近期与未来日程，帮助 AI 了解会议安排与项目节奏。",
    privacyNote: "仅只读获取，默认仅留本机，绝不修改或删除原日历。",
    settingsPath: "系统设置 → 隐私与安全性 → 日历",
    requiresRestart: false,
    directPrompt: true,
    iconSvg: `<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4" width="18" height="18" rx="2"/><line x1="16" y1="2" x2="16" y2="6"/><line x1="8" y1="2" x2="8" y2="6"/><line x1="3" y1="10" x2="21" y2="10"/></svg>`,
    stepsPrompt: [
      "点击下方「立即授权」，macOS 会弹出原生权限确认框。",
      "在系统确认框中选择「完全访问」，授权后立即生效并继续同步。",
    ],
    stepsSettings: [
      "点击下方「前往系统设置」，打开「隐私与安全性 → 日历」。",
      "在列表中找到 Raw Memory，切换为「完全访问」。",
      "切回本窗口后会自动识别为已开启。",
    ],
  },
  reminders: {
    key: "reminders",
    permField: "reminders",
    stateField: "remindersState",
    title: "提醒事项（只读）",
    shortTitle: "提醒事项",
    headline: "需要「提醒事项」只读权限",
    defaultReason: "开启后，Raw Memory 可以只读归档未完成的待办提醒，让 AI 协助你跟进重要事项。",
    privacyNote: "仅只读获取，默认仅留本机，不会修改或勾选你的原待办。",
    settingsPath: "系统设置 → 隐私与安全性 → 提醒事项",
    requiresRestart: false,
    directPrompt: true,
    iconSvg: `<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="9 11 12 14 22 4"/><path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11"/></svg>`,
    stepsPrompt: [
      "点击下方「立即授权」，在系统确认框中点击允许。",
      "授权后无需重启，立即即可同步未完成提醒。",
    ],
    stepsSettings: [
      "点击下方「前往系统设置」，打开「隐私与安全性 → 提醒事项」。",
      "开启 Raw Memory 右侧开关，切回窗口后自动刷新状态。",
    ],
  },
  accessibility: {
    key: "accessibility",
    permField: "accessibility",
    stateField: null,
    title: "辅助功能",
    shortTitle: "辅助功能",
    headline: "需要「辅助功能」权限",
    defaultReason: "开启后，可以精准识别当前专注的窗口标题，让你的工作时间线与项目归属更准确。",
    privacyNote: "自动跳过密码管理器与浏览器无痕窗口，数据仅保存在你的电脑本地。",
    settingsPath: "系统设置 → 隐私与安全性 → 辅助功能",
    requiresRestart: false,
    directPrompt: false,
    iconSvg: `<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4" width="18" height="16" rx="2"/><line x1="3" y1="9" x2="21" y2="9"/></svg>`,
    stepsSettings: [
      "点击下方「前往系统设置」，打开「隐私与安全性 → 辅助功能」。",
      "在列表中打开 Raw Memory 开关（若列表未显示，点左下角「+」添加「应用程序 → Raw Memory」）。",
      "开启后无需重启，切回窗口约 1 秒会自动识别为已开启。",
    ],
  },
  fullDiskAccess: {
    key: "fullDiskAccess",
    permField: "fullDiskAccess",
    stateField: null,
    title: "完全磁盘访问",
    shortTitle: "完全磁盘访问",
    headline: "需要「完全磁盘访问」权限",
    defaultReason: "Safari 浏览历史等本地文件受 macOS 系统保护，开启后可按需只读同步，丰富你的阅读上下文。",
    privacyNote: "仅按你开启的来源只读扫描，绝不上传云端，随时可在系统设置关闭。",
    settingsPath: "系统设置 → 隐私与安全性 → 完全磁盘访问权限",
    requiresRestart: true,
    directPrompt: false,
    iconSvg: `<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M21 12c0 1.66-4 3-9 3s-9-1.34-9-3"/><path d="M3 5v14c0 1.66 4 3 9 3s9-1.34 9-3V5"/></svg>`,
    stepsSettings: [
      "点击下方「前往系统设置」，打开「隐私与安全性 → 完全磁盘访问权限」。",
      "打开 Raw Memory 开关（若未列出，点左下角「+」选择「应用程序 → Raw Memory」）。",
      "勾选后点击下方「重启 Raw Memory 使权限生效」。",
    ],
  },
  screenRecording: {
    key: "screenRecording",
    permField: "screenRecording",
    stateField: null,
    title: "屏幕录制（按需）",
    shortTitle: "屏幕录制",
    headline: "需要「屏幕录制」权限",
    defaultReason: "你启用的桌面采集连接器需要读取当前窗口中的可见文字内容，才能为你整理上下文。",
    privacyNote: "默认不录屏、不保存截图，仅在你主动启用的连接器范围内本地处理。",
    settingsPath: "系统设置 → 隐私与安全性 → 录屏与系统录音",
    requiresRestart: true,
    directPrompt: false,
    iconSvg: `<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="2" y="4" width="20" height="14" rx="2"/><line x1="8" y1="21" x2="16" y2="21"/><line x1="12" y1="18" x2="12" y2="21"/></svg>`,
    stepsSettings: [
      "点击下方「前往系统设置」，打开「隐私与安全性 → 录屏与系统录音」。",
      "在列表中打开 Raw Memory 开关。",
      "勾选后点击下方「重启 Raw Memory 使权限生效」。",
    ],
  },
};

const PERM_PRIMER_STATE = {
  open: false,
  mode: "single", // "single" | "overview"
  key: "accessibility",
  contextReason: "",
  continueLabel: "",
  onGranted: null,
  waiting: false,
  justGranted: false,
  initiallyGranted: false,
  requesting: false,
  showTroubleshoot: false,
  sessionSeq: 0,
  pollTimer: null,
  pollStartedAt: 0,
  pollInFlight: false,
  focusHandler: null,
  visHandler: null,
};

function _normalizePermissionKey(raw) {
  const k = String(raw || "").trim();
  if (k === "calendar" || k === "calendars") return "calendars";
  if (k === "reminder" || k === "reminders") return "reminders";
  if (k === "accessibility" || k === "ax") return "accessibility";
  if (k === "fullDiskAccess" || k === "full_disk_access" || k === "fda" || k === "disk") return "fullDiskAccess";
  if (k === "screenRecording" || k === "screen_recording" || k === "screen") return "screenRecording";
  return "";
}

function inferPermissionKeyFromHint(hintText, source) {
  const txt = String(hintText || "").toLowerCase();
  const src = String(source || "").toLowerCase();
  if (/录屏|屏幕录制|screen\s*record|screen\s*capture|ocr/.test(txt)) return "screenRecording";
  if (/完全磁盘|磁盘访问|full\s*disk|safari|history\.db|operation not permitted/.test(txt) || src === "browser") return "fullDiskAccess";
  if (/辅助功能|accessibility|axtrusted|窗口标题/.test(txt) || src === "window" || src === "clipboard") return "accessibility";
  if (/提醒事项|reminder/.test(txt)) return "reminders";
  if (/日历|calendar|eventkit/.test(txt) || src === "calendar.local") return "calendars";
  return "";
}

function _isPermissionGranted(key, permsObj) {
  const meta = PERM_PRIMER_CATALOG[key];
  if (!meta) return false;
  const p = permsObj || (STATE.nativeStatus && STATE.nativeStatus.permissions) || {};
  return Boolean(p[meta.permField]);
}

function _stopPermissionPrimerPolling() {
  if (PERM_PRIMER_STATE.pollTimer) {
    clearInterval(PERM_PRIMER_STATE.pollTimer);
    PERM_PRIMER_STATE.pollTimer = null;
  }
  PERM_PRIMER_STATE.pollInFlight = false;
  if (PERM_PRIMER_STATE.focusHandler) {
    window.removeEventListener("focus", PERM_PRIMER_STATE.focusHandler);
    PERM_PRIMER_STATE.focusHandler = null;
  }
  if (PERM_PRIMER_STATE.visHandler) {
    document.removeEventListener("visibilitychange", PERM_PRIMER_STATE.visHandler);
    PERM_PRIMER_STATE.visHandler = null;
  }
}

function _syncPermissionPrimerWithFreshStatus(permsObj) {
  if (!PERM_PRIMER_STATE.open) return;
  if (PERM_PRIMER_STATE.mode === "single") {
    const grantedNow = _isPermissionGranted(PERM_PRIMER_STATE.key, permsObj);
    if (grantedNow && (PERM_PRIMER_STATE.waiting || !PERM_PRIMER_STATE.initiallyGranted) && !PERM_PRIMER_STATE.justGranted) {
      PERM_PRIMER_STATE.waiting = false;
      PERM_PRIMER_STATE.justGranted = true;
      _stopPermissionPrimerPolling();
      const meta = PERM_PRIMER_CATALOG[PERM_PRIMER_STATE.key];
      showToast(`已开启「${meta ? meta.shortTitle : "系统"}」权限`);
    }
  }
  renderPermissionPrimerModal();
}

function _startPermissionPrimerPolling() {
  _stopPermissionPrimerPolling();
  if (!hasNativeActionBridge()) return;
  PERM_PRIMER_STATE.pollStartedAt = Date.now();
  const MAX_POLL_MS = 180000;
  const tick = async (force = false) => {
    if (!PERM_PRIMER_STATE.open || !PERM_PRIMER_STATE.waiting || PERM_PRIMER_STATE.pollInFlight) return;
    if (!force && document.hidden) return;
    if (Date.now() - PERM_PRIMER_STATE.pollStartedAt > MAX_POLL_MS) {
      PERM_PRIMER_STATE.waiting = false;
      _stopPermissionPrimerPolling();
      renderPermissionPrimerModal();
      return;
    }
    PERM_PRIMER_STATE.pollInFlight = true;
    try {
      await refreshNativeHostStatus();
    } finally {
      PERM_PRIMER_STATE.pollInFlight = false;
    }
  };
  PERM_PRIMER_STATE.pollTimer = setInterval(() => { tick(false); }, 1500);
  PERM_PRIMER_STATE.focusHandler = () => { tick(true); };
  PERM_PRIMER_STATE.visHandler = () => { if (!document.hidden) tick(true); };
  window.addEventListener("focus", PERM_PRIMER_STATE.focusHandler);
  document.addEventListener("visibilitychange", PERM_PRIMER_STATE.visHandler);
}

function _bindPermissionPrimerEvents() {
  const modal = document.getElementById("permissionPrimerModal");
  if (!modal) return;
  _upgradeModalHeaderCloseBtn(modal, "data-perm-action", "close");
  if (modal.dataset.permBound === "1") return;
  modal.dataset.permBound = "1";
  modal.addEventListener("click", async (ev) => {
    if (ev.target === modal) {
      closePermissionPrimer();
      return;
    }
    const btn = ev.target instanceof Element ? ev.target.closest("[data-perm-action]") : null;
    if (!btn || !modal.contains(btn)) return;
    const act = btn.dataset.permAction;
    if (act === "close") {
      closePermissionPrimer();
    } else if (act === "show-overview") {
      _stopPermissionPrimerPolling();
      PERM_PRIMER_STATE.sessionSeq += 1;
      PERM_PRIMER_STATE.mode = "overview";
      PERM_PRIMER_STATE.waiting = false;
      PERM_PRIMER_STATE.justGranted = false;
      PERM_PRIMER_STATE.requesting = false;
      renderPermissionPrimerModal();
    } else if (act === "focus-key") {
      const k = _normalizePermissionKey(btn.dataset.permKey);
      if (k && PERM_PRIMER_CATALOG[k]) {
        _stopPermissionPrimerPolling();
        PERM_PRIMER_STATE.sessionSeq += 1;
        PERM_PRIMER_STATE.mode = "single";
        PERM_PRIMER_STATE.key = k;
        PERM_PRIMER_STATE.contextReason = "";
        PERM_PRIMER_STATE.continueLabel = "";
        PERM_PRIMER_STATE.onGranted = null;
        PERM_PRIMER_STATE.waiting = false;
        PERM_PRIMER_STATE.justGranted = false;
        PERM_PRIMER_STATE.initiallyGranted = _isPermissionGranted(k);
        PERM_PRIMER_STATE.requesting = false;
        PERM_PRIMER_STATE.showTroubleshoot = false;
        renderPermissionPrimerModal();
      }
    } else if (act === "request-now") {
      await _triggerPermissionPrimerRequest();
    } else if (act === "open-settings") {
      const meta = PERM_PRIMER_CATALOG[PERM_PRIMER_STATE.key];
      if (meta) {
        await openNativeSystemSettings(meta.key);
      }
    } else if (act === "recheck") {
      if (hasNativeActionBridge()) {
        const wasJustGranted = PERM_PRIMER_STATE.justGranted;
        await refreshNativeHostStatus();
        if (!PERM_PRIMER_STATE.justGranted || wasJustGranted) {
          showToast("已刷新系统权限状态");
        }
      } else {
        showToast("请在 Raw Memory 桌面应用内检测与开启系统权限");
      }
    } else if (act === "continue-action") {
      const cb = PERM_PRIMER_STATE.onGranted;
      closePermissionPrimer();
      if (typeof cb === "function") {
        await cb();
      }
    } else if (act === "relaunch-app") {
      if (!hasNativeActionBridge()) {
        showToast("请在 Raw Memory 桌面应用中重启生效");
        return;
      }
      const res = await relaunchNativeApp();
      if (res && res.ok) {
        showToast("正在重启 Raw Memory 使新权限生效…");
        closePermissionPrimer();
      } else {
        showToast("请手动退出并重新打开 Raw Memory 使权限生效");
      }
    } else if (act === "open-native-window") {
      await openNativePermissionsWindow();
    } else if (act === "toggle-troubleshoot") {
      PERM_PRIMER_STATE.showTroubleshoot = !PERM_PRIMER_STATE.showTroubleshoot;
      renderPermissionPrimerModal();
    }
  });
}

async function _triggerPermissionPrimerRequest() {
  const meta = PERM_PRIMER_CATALOG[PERM_PRIMER_STATE.key];
  if (!meta) return;
  if (!hasNativeActionBridge()) {
    showToast("请打开桌面端 Raw Memory 应用，或在系统设置中勾选 Raw Memory");
    return;
  }
  if (PERM_PRIMER_STATE.requesting) return;
  const seq = PERM_PRIMER_STATE.sessionSeq;
  PERM_PRIMER_STATE.requesting = true;
  renderPermissionPrimerModal();
  try {
    const res = await requestNativePermission(meta.key);
    if (seq !== PERM_PRIMER_STATE.sessionSeq || !PERM_PRIMER_STATE.open || PERM_PRIMER_STATE.mode !== "single") {
      return;
    }
    const perms = (res && res.permissions) || (STATE.nativeStatus && STATE.nativeStatus.permissions) || {};
    if (_isPermissionGranted(meta.key, perms)) {
      PERM_PRIMER_STATE.waiting = false;
      PERM_PRIMER_STATE.justGranted = true;
      _stopPermissionPrimerPolling();
      showToast(`已开启「${meta.shortTitle}」权限`);
    } else {
      PERM_PRIMER_STATE.waiting = true;
      PERM_PRIMER_STATE.justGranted = false;
      _startPermissionPrimerPolling();
    }
  } finally {
    if (seq === PERM_PRIMER_STATE.sessionSeq) {
      PERM_PRIMER_STATE.requesting = false;
      if (PERM_PRIMER_STATE.open) renderPermissionPrimerModal();
    }
  }
}

function openPermissionPrimer(rawKey, opts = {}) {
  const k = _normalizePermissionKey(rawKey);
  if (!k || !PERM_PRIMER_CATALOG[k]) {
    openPermissionCenterModal(opts);
    return;
  }
  _bindPermissionPrimerEvents();
  _stopPermissionPrimerPolling();
  PERM_PRIMER_STATE.sessionSeq += 1;
  PERM_PRIMER_STATE.open = true;
  PERM_PRIMER_STATE.mode = "single";
  PERM_PRIMER_STATE.key = k;
  PERM_PRIMER_STATE.contextReason = String(opts.contextReason || "").trim();
  PERM_PRIMER_STATE.continueLabel = String(opts.continueLabel || "").trim();
  PERM_PRIMER_STATE.onGranted = typeof opts.onGranted === "function" ? opts.onGranted : null;
  PERM_PRIMER_STATE.waiting = false;
  PERM_PRIMER_STATE.justGranted = false;
  PERM_PRIMER_STATE.initiallyGranted = _isPermissionGranted(k);
  PERM_PRIMER_STATE.requesting = false;
  PERM_PRIMER_STATE.showTroubleshoot = false;
  const modal = document.getElementById("permissionPrimerModal");
  if (modal) modal.classList.remove("hidden");
  renderPermissionPrimerModal();
  if (hasNativeActionBridge()) {
    refreshNativeHostStatus();
  }
}

function openPermissionCenterModal(opts = {}) {
  _bindPermissionPrimerEvents();
  _stopPermissionPrimerPolling();
  PERM_PRIMER_STATE.sessionSeq += 1;
  PERM_PRIMER_STATE.open = true;
  PERM_PRIMER_STATE.mode = "overview";
  PERM_PRIMER_STATE.contextReason = String(opts.contextReason || "").trim();
  PERM_PRIMER_STATE.continueLabel = "";
  PERM_PRIMER_STATE.onGranted = null;
  PERM_PRIMER_STATE.waiting = false;
  PERM_PRIMER_STATE.justGranted = false;
  PERM_PRIMER_STATE.initiallyGranted = false;
  PERM_PRIMER_STATE.requesting = false;
  PERM_PRIMER_STATE.showTroubleshoot = false;
  const modal = document.getElementById("permissionPrimerModal");
  if (modal) modal.classList.remove("hidden");
  renderPermissionPrimerModal();
  if (hasNativeActionBridge()) {
    refreshNativeHostStatus();
  }
}

function closePermissionPrimer() {
  _stopPermissionPrimerPolling();
  PERM_PRIMER_STATE.sessionSeq += 1;
  PERM_PRIMER_STATE.open = false;
  PERM_PRIMER_STATE.waiting = false;
  PERM_PRIMER_STATE.requesting = false;
  PERM_PRIMER_STATE.onGranted = null;
  const modal = document.getElementById("permissionPrimerModal");
  if (modal) modal.classList.add("hidden");
}

function renderPermissionPrimerModal() {
  const body = document.getElementById("permissionPrimerBody");
  const titleEl = document.getElementById("permPrimerTitle");
  if (!body) return;
  const isNative = hasNativeActionBridge();
  const perms = (STATE.nativeStatus && STATE.nativeStatus.permissions) || {};

  if (PERM_PRIMER_STATE.mode === "overview") {
    const grantedCount = PERM_PRIMER_ORDER.filter((k) => _isPermissionGranted(k, perms)).length;
    if (titleEl) titleEl.textContent = "系统权限管理";
    body.innerHTML = `
      <div class="perm-wrap">
        <div class="perm-overview-head">
          <p class="perm-lead">${esc(PERM_PRIMER_STATE.contextReason || "所有系统权限均为按需选配，不开也能正常使用 AI 对话记忆。数据默认只留在你的电脑本地，随时可在系统设置关闭。")}</p>
          ${isNative ? `<span class="chip ${grantedCount === PERM_PRIMER_ORDER.length ? "ok" : ""}">已开启 ${grantedCount} / ${PERM_PRIMER_ORDER.length}</span>` : `<span class="chip">需在桌面端开启</span>`}
        </div>
        <div class="perm-overview-list">
          ${PERM_PRIMER_ORDER.map((k) => {
            const m = PERM_PRIMER_CATALOG[k];
            const ok = isNative && _isPermissionGranted(k, perms);
            return `
              <div class="perm-overview-row">
                <div class="perm-ov-ic ${ok ? "is-ok" : ""}">${m.iconSvg}</div>
                <div class="perm-ov-main">
                  <div class="perm-ov-title-row">
                    <strong>${esc(m.title)}</strong>
                    ${isNative
                      ? `<span class="chip ${ok ? "ok" : ""}">${ok ? "已开启" : "未开启"}</span>`
                      : `<span class="chip">选配</span>`}
                    ${m.requiresRestart && !ok ? `<span class="perm-tag-soft">需重启生效</span>` : ""}
                  </div>
                  <div class="perm-ov-desc">${esc(m.defaultReason)}</div>
                </div>
                <button type="button" class="md-btn ${ok ? "md-btn--outlined" : "md-btn--tonal"} md-btn--compact" data-perm-action="focus-key" data-perm-key="${esc(k)}">${ok ? "管理" : "去开启"}</button>
              </div>
            `;
          }).join("")}
        </div>
        <div class="perm-foot">
          <span class="perm-foot-note">本地优先 · 权限随时可撤回</span>
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
            ${isNative ? `<button type="button" class="md-btn md-btn--outlined md-btn--compact" data-perm-action="open-native-window">原生窗口管理</button>` : ""}
            ${isNative ? `<button type="button" class="md-btn md-btn--outlined md-btn--compact" data-perm-action="recheck">刷新状态</button>` : ""}
            <button type="button" class="md-btn md-btn--filled md-btn--compact" data-perm-action="close">完成</button>
          </div>
        </div>
      </div>
    `;
    return;
  }

  const meta = PERM_PRIMER_CATALOG[PERM_PRIMER_STATE.key] || PERM_PRIMER_CATALOG.accessibility;
  const granted = isNative && _isPermissionGranted(meta.key, perms);
  const stateVal = meta.stateField ? String(perms[meta.stateField] || "not_determined") : "";
  const canPromptDirect = Boolean(isNative && meta.directPrompt && stateVal === "not_determined");
  const steps = canPromptDirect && meta.stepsPrompt ? meta.stepsPrompt : meta.stepsSettings;
  const reasonText = PERM_PRIMER_STATE.contextReason || meta.defaultReason;

  if (titleEl) {
    titleEl.textContent = granted ? `「${meta.shortTitle}」权限已开启` : meta.headline;
  }

  const primaryBtnLabel = PERM_PRIMER_STATE.requesting
    ? "正在请求权限…"
    : (canPromptDirect ? "立即授权" : (PERM_PRIMER_STATE.waiting ? "再次打开系统设置" : "前往系统设置开启"));

  body.innerHTML = `
    <div class="perm-wrap" data-perm-key="${esc(meta.key)}" data-perm-granted="${granted ? "1" : "0"}">
      <div class="perm-hero">
        <div class="perm-hero-ic ${granted ? "is-ok" : (PERM_PRIMER_STATE.waiting ? "is-wait" : "")}">${meta.iconSvg}</div>
        <div class="perm-hero-copy">
          <div class="perm-hero-title-row">
            <strong>${esc(meta.title)}</strong>
            ${granted
              ? `<span class="chip ok">✓ 已开启</span>`
              : (PERM_PRIMER_STATE.waiting
                ? `<span class="chip perm-chip-wait">等待开启中…</span>`
                : `<span class="chip">${isNative ? "未开启" : "需桌面端授权"}</span>`)}
            ${meta.requiresRestart && !granted ? `<span class="perm-tag-soft">开启后需重启生效</span>` : ""}
          </div>
          <p class="perm-lead">${esc(reasonText)}</p>
        </div>
      </div>

      <div class="perm-privacy-pill">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><polyline points="9 12 11 14 15 10"/></svg>
        <span>${esc(meta.privacyNote)}</span>
      </div>

      ${granted ? `
        <div class="perm-success-banner" role="status">
          <strong>${PERM_PRIMER_STATE.justGranted ? `已成功开启「${esc(meta.shortTitle)}」权限` : `「${esc(meta.shortTitle)}」权限已开启`}</strong>
          <span>${PERM_PRIMER_STATE.justGranted ? "相关本地同步能力已就绪，你可以立即继续刚才的操作。" : `随时可在「${esc(meta.settingsPath)}」中调整或撤回此权限。`}</span>
        </div>
      ` : `
        <div class="perm-steps-card">
          <div class="perm-steps-head">
            <span>操作步骤</span>
            <span class="perm-steps-path">${esc(meta.settingsPath)}</span>
          </div>
          <ol class="perm-steps">
            ${steps.map((s, idx) => `<li><span class="perm-step-num">${idx + 1}</span><span>${esc(s)}</span></li>`).join("")}
          </ol>
        </div>
      `}

      ${!isNative && !granted ? `
        <div class="perm-browser-tip" role="note">
          当前通过浏览器访问工作台，浏览器无法直接拉起 macOS 系统设置。请打开 <strong>「应用程序 → Raw Memory」</strong> 完成授权，或按上方路径手动勾选 <strong>Raw Memory</strong>。
        </div>
      ` : ""}

      ${PERM_PRIMER_STATE.waiting && !granted ? `
        <div class="perm-wait-bar" role="status">
          <span class="perm-wait-dot" aria-hidden="true"></span>
          <span>正在自动检测「${esc(meta.shortTitle)}」权限状态，切回窗口后立即刷新…</span>
        </div>
      ` : ""}

      ${!granted ? `
        <div class="perm-troubleshoot">
          <button type="button" class="perm-link-btn" data-perm-action="toggle-troubleshoot">
            ${PERM_PRIMER_STATE.showTroubleshoot ? "▾" : "▸"} 系统设置里已勾选，但仍显示未开启？
          </button>
          ${PERM_PRIMER_STATE.showTroubleshoot ? `
            <div class="perm-troubleshoot-body">
              更新应用后，macOS 有时会缓存旧版授权条目。请在「${esc(meta.settingsPath)}」中选中 Raw Memory，点击左下角「−」移除，再点「+」重新添加「应用程序 → Raw Memory」并重启应用即可。
            </div>
          ` : ""}
        </div>
      ` : ""}

      <div class="perm-actions">
        ${granted
          ? (PERM_PRIMER_STATE.onGranted
              ? `<button type="button" class="md-btn md-btn--filled" data-perm-action="continue-action">${esc(PERM_PRIMER_STATE.continueLabel || "继续刚才的操作")}</button>`
              : `<button type="button" class="md-btn md-btn--filled" data-perm-action="close">完成</button>`)
          : (isNative
              ? `<button type="button" class="md-btn md-btn--filled" data-perm-action="request-now" ${PERM_PRIMER_STATE.requesting ? "disabled" : ""}>${esc(primaryBtnLabel)}</button>`
              : `<button type="button" class="md-btn md-btn--filled" data-perm-action="close">知道了</button>`)}
        ${isNative && granted
          ? `<button type="button" class="md-btn md-btn--outlined" data-perm-action="open-settings">在系统设置中管理</button>`
          : ""}
        ${isNative && !granted && meta.requiresRestart
          ? `<button type="button" class="md-btn md-btn--tonal" data-perm-action="relaunch-app">已开启？重启 Raw Memory 生效</button>`
          : ""}
        ${isNative && !granted
          ? `<button type="button" class="md-btn md-btn--outlined" data-perm-action="recheck">我已开启，立即检测</button>`
          : ""}
      </div>

      <div class="perm-foot">
        <button type="button" class="perm-link-btn" data-perm-action="show-overview">查看全部 ${PERM_PRIMER_ORDER.length} 项系统权限</button>
        ${granted ? "" : `<button type="button" class="md-btn md-btn--text md-btn--compact" data-perm-action="close">暂不开启</button>`}
      </div>
    </div>
  `;
}

