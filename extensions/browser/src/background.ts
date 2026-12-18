/**
 * MV3 Service Worker:
 * - Coordinates window focus (`chrome.windows.onFocusChanged`) and user activity (`chrome.idle`)
 *   to power the 3-layer effective dwell gate in content scripts, recovering live state across SW restarts.
 * - Enforces an unconditional Incognito firewall (`sender.tab?.incognito === true` is always dropped).
 * - Accepts captured BrowserRawEvents, pushes to Raw Memory Hub (`:8741`) or Workbench (`:8765`)
 *   `/api/v2/events/batch`, and spools offline events reliably in `chrome.storage.local` with alarm retry.
 * - Proxies `/api/v2/related?url=...` queries for the Promnesia-style Contextual Sidebar and updates
 *   the toolbar badge with match counts.
 */

import {
  canonicalizeUrl,
  extractDomain,
  isDomainBlocked,
  redactInlineSecrets,
  sanitizeActiveTabPayload,
  stableShortHash,
} from './sanitizer';
import { chromeLocalStorageAdapter, EventSpool } from './spool';
import {
  DEFAULT_SETTINGS,
  type ActiveTabReport,
  type BatchPostResult,
  type BrowserRawEvent,
  type ClipPrivacySetting,
  type ExtensionSettings,
  type RelatedResponse,
} from './types';
import { VaultPairingStore } from './vault_pairing';

const SETTINGS_KEY = 'context_hub_settings_v1';
const FLUSH_ALARM = 'context_hub_spool_flush';
const PAIR_CLAIM_ALARM = 'context_hub_vault_pair_claim';
const CONTEXT_MENU_CLIP_ID = 'raw-memory-clip-selection';
const FALLBACK_URLS = ['http://127.0.0.1:8765', 'http://127.0.0.1:8741'];
const storageAdapter = chromeLocalStorageAdapter();
const spool = new EventSpool(storageAdapter);
const pairingStore = new VaultPairingStore(storageAdapter);

const ACTIVE_TAB_OFFLINE_COOLDOWN_MS = 12_000;
const ACTIVE_TAB_FETCH_TIMEOUT_MS = 1_500;
const WORKBENCH_DEFAULT_URL = 'http://127.0.0.1:8765';

let windowFocused = true;
let lastFocusedWindowId: number | null = null;
let userActive = true;
let pairClaimTimer: ReturnType<typeof setTimeout> | null = null;
let lastActiveTabReportKey = '';
let lastActiveTabReportAt = 0;
let activeTabOfflineUntil = 0;

export function resetActiveTabStateForTest(): void {
  lastActiveTabReportKey = '';
  lastActiveTabReportAt = 0;
  activeTabOfflineUntil = 0;
  windowFocused = true;
  lastFocusedWindowId = null;
}

function vaultExtensionHeaders(settings: ExtensionSettings): Record<string, string> {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' };
  const extTok = (settings.vaultExtensionToken || '').trim();
  if (extTok) {
    headers['X-RawMemory-Extension-Token'] = extTok;
  }
  return headers;
}

async function resolveVaultWorkbenchUrls(settings: ExtensionSettings): Promise<string[]> {
  const configured = (settings.hubUrl || '').trim().replace(/\/$/, '');
  return Array.from(
    new Set([configured, ...FALLBACK_URLS].filter(Boolean)),
  );
}

async function clearPairClaimPoll(): Promise<void> {
  if (pairClaimTimer) {
    clearTimeout(pairClaimTimer);
    pairClaimTimer = null;
  }
  await chrome.alarms.clear(PAIR_CLAIM_ALARM).catch(() => {});
}

async function tryClaimPendingPair(): Promise<{ ok: boolean; status: string; error?: string }> {
  const res = await pairingStore.claim({
    onPaired: async (token) => {
      await saveSettings({ vaultExtensionToken: token });
    },
  });
  if (res.status !== 'pending' && res.status !== 'offline') {
    await clearPairClaimPoll();
  }
  return res;
}

async function schedulePairClaimPoll(): Promise<void> {
  if (pairClaimTimer) {
    clearTimeout(pairClaimTimer);
    pairClaimTimer = null;
  }
  const pending = await pairingStore.load();
  if (!pending) {
    await chrome.alarms.clear(PAIR_CLAIM_ALARM).catch(() => {});
    return;
  }
  const existingAlarm = await chrome.alarms.get(PAIR_CLAIM_ALARM).catch(() => null);
  if (!existingAlarm) {
    chrome.alarms.create(PAIR_CLAIM_ALARM, { delayInMinutes: 0.5, periodInMinutes: 0.5 });
  }
  pairClaimTimer = setTimeout(() => {
    pairClaimTimer = null;
    void (async () => {
      const res = await tryClaimPendingPair();
      if (res.status === 'pending' || res.status === 'offline') {
        await schedulePairClaimPoll();
      }
    })();
  }, 2000);
}

async function ensureAlarm(): Promise<void> {
  const existing = await chrome.alarms.get(FLUSH_ALARM).catch(() => null);
  if (!existing) {
    chrome.alarms.create(FLUSH_ALARM, { periodInMinutes: 1 });
  }
  chrome.idle.setDetectionInterval(60);
}

async function queryLiveSignalState(): Promise<{ windowFocused: boolean; userActive: boolean }> {
  try {
    const [win, idleState] = await Promise.all([
      chrome.windows.getLastFocused().catch(() => null),
      chrome.idle.queryState(60).catch(() => 'active' as chrome.idle.IdleState),
    ]);
    if (win) {
      windowFocused = Boolean(win.focused);
      lastFocusedWindowId = win.focused && typeof win.id === 'number' ? win.id : null;
    }
    userActive = idleState === 'active';
  } catch {
    // Keep last known booleans
  }
  return { windowFocused, userActive };
}

async function loadSettings(): Promise<ExtensionSettings> {
  const res = await chrome.storage.local.get(SETTINGS_KEY);
  return { ...DEFAULT_SETTINGS, ...(res[SETTINGS_KEY] || {}) };
}

async function saveSettings(patch: Partial<ExtensionSettings>): Promise<ExtensionSettings> {
  const next = { ...(await loadSettings()), ...patch };
  await chrome.storage.local.set({ [SETTINGS_KEY]: next });
  return next;
}

function authHeaders(settings: ExtensionSettings): Record<string, string> {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' };
  if (settings.ownerToken.trim()) {
    headers.Authorization = `Bearer ${settings.ownerToken.trim()}`;
  }
  return headers;
}

async function checkEndpointHealth(baseUrl: string): Promise<boolean> {
  try {
    const resp = await fetch(`${baseUrl.replace(/\/$/, '')}/api/v2/health`, {
      method: 'GET',
    });
    return resp.ok;
  } catch {
    return false;
  }
}

async function resolveActiveHubUrl(settings: ExtensionSettings): Promise<string | null> {
  const primary = settings.hubUrl.replace(/\/$/, '');
  if (await checkEndpointHealth(primary)) {
    return primary;
  }
  for (const fallback of FALLBACK_URLS) {
    if (fallback !== primary && (await checkEndpointHealth(fallback))) {
      return fallback;
    }
  }
  return null;
}

function resolveActiveTabWorkbenchUrls(settings: ExtensionSettings): string[] {
  const configured = (settings.hubUrl || '').trim().replace(/\/$/, '');
  const urls: string[] = [];
  // Never fall back to standalone Hub (:8741) for active-tab telemetry; Vault Workbench owns this endpoint.
  if (configured && !/:8741(?:\/|$)/.test(configured)) {
    urls.push(configured);
  }
  urls.push(WORKBENCH_DEFAULT_URL);
  return Array.from(new Set(urls));
}

export async function reportActiveTabToHub(
  settings: ExtensionSettings,
  tabInfo: { url: string; title?: string; observedAtMs?: number },
  fetchFn: typeof fetch = fetch,
  opts: { bypassCooldown?: boolean; nowMs?: number } = {},
): Promise<{ ok: boolean; skipped?: boolean; reason?: string; payload?: ActiveTabReport; activeHubUrl?: string }> {
  if (!settings.enabled) {
    return { ok: false, skipped: true, reason: 'disabled' };
  }
  if (!(settings.vaultExtensionToken || '').trim()) {
    return { ok: false, skipped: true, reason: 'unpaired' };
  }
  const nowVal = typeof opts.nowMs === 'number' ? opts.nowMs : Date.now();
  if (!opts.bypassCooldown && nowVal < activeTabOfflineUntil) {
    return { ok: false, skipped: true, reason: 'offline_cooldown' };
  }
  const payload = sanitizeActiveTabPayload(tabInfo, settings.blockedDomains);
  if (!payload) {
    return { ok: false, skipped: true, reason: 'blocked_or_invalid' };
  }
  const endpoints = resolveActiveTabWorkbenchUrls(settings);
  const timeoutSignal =
    typeof AbortSignal !== 'undefined' && typeof AbortSignal.timeout === 'function'
      ? () => AbortSignal.timeout(ACTIVE_TAB_FETCH_TIMEOUT_MS)
      : () => undefined;
  for (const base of endpoints) {
    try {
      const signal = timeoutSignal();
      const resp = await fetchFn(`${base}/api/v2/browser/active-tab`, {
        method: 'POST',
        headers: vaultExtensionHeaders(settings),
        body: JSON.stringify(payload),
        ...(signal ? { signal } : {}),
      });
      if (resp.ok) {
        activeTabOfflineUntil = 0;
        return { ok: true, payload, activeHubUrl: base };
      }
      if (resp.status === 403) {
        activeTabOfflineUntil = nowVal + ACTIVE_TAB_OFFLINE_COOLDOWN_MS;
        return { ok: false, reason: 'pairing_rejected', payload };
      }
    } catch {
      // Ephemeral telemetry: never spool active-tab reports to disk
    }
  }
  activeTabOfflineUntil = nowVal + ACTIVE_TAB_OFFLINE_COOLDOWN_MS;
  return { ok: false, reason: 'offline', payload };
}

export async function handleReportActiveTabMessage(
  msg: Record<string, unknown> | undefined,
  sender: {
    tab?: { url?: string; title?: string; incognito?: boolean; active?: boolean; windowId?: number };
  },
  opts: {
    settings?: ExtensionSettings;
    fetchFn?: typeof fetch;
    nowMs?: number;
    focusedWindowId?: number | null;
    isWindowFocused?: boolean;
  } = {},
): Promise<{ ok: boolean; skipped?: boolean; reason?: string; payload?: ActiveTabReport; activeHubUrl?: string }> {
  if (sender.tab?.incognito || !sender.tab?.active || !sender.tab.url) {
    return { ok: false, skipped: true, reason: 'inactive_or_incognito' };
  }
  const hasExplicitFocus = opts.isWindowFocused !== undefined || opts.focusedWindowId !== undefined;
  if (!hasExplicitFocus && lastFocusedWindowId === null) {
    await queryLiveSignalState();
  }
  const effFocused = opts.isWindowFocused !== undefined ? opts.isWindowFocused : windowFocused;
  const effWinId = opts.focusedWindowId !== undefined ? opts.focusedWindowId : lastFocusedWindowId;
  if (!effFocused || (effWinId !== null && sender.tab.windowId !== effWinId)) {
    return { ok: false, skipped: true, reason: 'unfocused_window' };
  }
  // Strictly trust Chrome-owned `sender.tab.url` / `sender.tab.title` (NEVER untrusted `msg.url`),
  // and route through the 400ms dedup gate (explicit user `copy` bypasses offline cooldown).
  const isUserCopy = Boolean(msg?.isUserCopy);
  return reportChromeTabIfEligible(sender.tab, {
    force: isUserCopy,
    bypassCooldown: isUserCopy,
    settings: opts.settings,
    fetchFn: opts.fetchFn,
    nowMs: opts.nowMs,
  });
}

export async function reportChromeTabIfEligible(
  tab: { url?: string; title?: string; incognito?: boolean; active?: boolean; windowId?: number } | null | undefined,
  opts: { force?: boolean; bypassCooldown?: boolean; settings?: ExtensionSettings; fetchFn?: typeof fetch; nowMs?: number } = {},
): Promise<{ ok: boolean; skipped?: boolean; reason?: string; payload?: ActiveTabReport; activeHubUrl?: string }> {
  if (!tab || tab.incognito || !tab.url || tab.active === false) {
    return { ok: false, skipped: true, reason: 'inactive_or_incognito' };
  }
  const settings = opts.settings || (await loadSettings());
  if (!settings.enabled || !(settings.vaultExtensionToken || '').trim()) {
    return { ok: false, skipped: true, reason: settings.enabled ? 'unpaired' : 'disabled' };
  }
  const nowVal = typeof opts.nowMs === 'number' ? opts.nowMs : Date.now();
  const payload = sanitizeActiveTabPayload(
    { url: tab.url, title: tab.title, observedAtMs: nowVal },
    settings.blockedDomains,
  );
  if (!payload) {
    return { ok: false, skipped: true, reason: 'blocked_or_invalid' };
  }
  const dedupKey = `${payload.url}|${payload.title}`;
  if (!opts.force && dedupKey === lastActiveTabReportKey && nowVal - lastActiveTabReportAt < 400) {
    return { ok: false, skipped: true, reason: 'dedup_throttled' };
  }
  lastActiveTabReportKey = dedupKey;
  lastActiveTabReportAt = nowVal;
  return reportActiveTabToHub(
    settings,
    {
      url: tab.url,
      title: tab.title,
      observedAtMs: payload.observed_at_ms,
    },
    opts.fetchFn || fetch,
    { bypassCooldown: Boolean(opts.bypassCooldown), nowMs: nowVal },
  );
}

export async function postBatchToHub(
  settings: ExtensionSettings,
  events: BrowserRawEvent[],
  fetchFn: typeof fetch = fetch,
): Promise<BatchPostResult> {
  const endpoints = Array.from(
    new Set([settings.hubUrl.replace(/\/$/, ''), ...FALLBACK_URLS].filter(Boolean)),
  );
  for (const base of endpoints) {
    try {
      const resp = await fetchFn(`${base}/api/v2/events/batch`, {
        method: 'POST',
        headers: authHeaders(settings),
        body: JSON.stringify({ events }),
      });
      if (resp.ok) {
        const data = (await resp.json().catch(() => ({}))) as {
          event_id?: string;
          event_ids?: string[];
          event?: { id?: string };
          created?: number;
          existing?: number;
          deleted_skipped?: number;
          status?: string;
        };
        const eventId =
          data.event_id ||
          (Array.isArray(data.event_ids) && data.event_ids[0]) ||
          data.event?.id ||
          undefined;
        const status =
          data.status ||
          (typeof data.created === 'number' && data.created > 0
            ? 'created'
            : typeof data.existing === 'number' && data.existing > 0
              ? 'existing'
              : typeof data.deleted_skipped === 'number' && data.deleted_skipped > 0
                ? 'deleted_skipped'
                : 'ok');
        return { ok: true, eventId, status, activeHubUrl: base };
      }
    } catch {
      // Try next local endpoint
    }
  }
  return { ok: false };
}

export interface RevokeEventResult {
  ok: boolean;
  deleted: boolean;
  removedFromSpool: boolean;
  revokedOnHub: boolean;
  activeHubUrl?: string;
  rawId?: string;
  error?: string;
}

export async function revokeEventFromHub(params: {
  settings: ExtensionSettings;
  spool: EventSpool;
  sourceId: string;
  source?: string;
  connector?: string;
  activeHubUrl?: string;
  fetchFn?: typeof fetch;
}): Promise<RevokeEventResult> {
  const sourceId = (params.sourceId || '').trim();
  if (!sourceId) {
    return {
      ok: false,
      deleted: false,
      removedFromSpool: false,
      revokedOnHub: false,
      error: 'sourceId is required',
    };
  }
  const removedFromSpool = await params.spool.removeBySourceId(sourceId);
  const fetchFn = params.fetchFn || fetch;
  const endpoints = Array.from(
    new Set(
      [
        (params.activeHubUrl || '').trim().replace(/\/$/, ''),
        (params.settings.hubUrl || '').trim().replace(/\/$/, ''),
        ...FALLBACK_URLS,
      ].filter(Boolean),
    ),
  );
  const payload = {
    source: params.source || 'browser',
    connector: params.connector || 'browser-mv3',
    source_id: sourceId,
  };
  let hubReachable = false;
  for (const base of endpoints) {
    try {
      const resp = await fetchFn(`${base}/api/v2/events/revoke`, {
        method: 'POST',
        headers: authHeaders(params.settings),
        body: JSON.stringify(payload),
      });
      if (resp.ok) {
        hubReachable = true;
        const data = (await resp.json().catch(() => ({}))) as {
          deleted?: boolean;
          id?: string;
          raw_id?: string;
        };
        const revokedOnHub = Boolean(data.deleted);
        if (revokedOnHub || endpoints.length === 1) {
          return {
            ok: true,
            deleted: revokedOnHub || removedFromSpool,
            removedFromSpool,
            revokedOnHub,
            activeHubUrl: base,
            rawId: data.id || data.raw_id,
          };
        }
      }
    } catch {
      // Try next local endpoint
    }
  }
  if (hubReachable || removedFromSpool) {
    return {
      ok: true,
      deleted: removedFromSpool,
      removedFromSpool,
      revokedOnHub: false,
    };
  }
  return {
    ok: false,
    deleted: false,
    removedFromSpool: false,
    revokedOnHub: false,
    error: 'Local Raw Memory hub is unreachable',
  };
}

export function buildFallbackActiveClipEvent(params: {
  url: string;
  title?: string;
  selectionText: string;
  capturedAt?: number;
  privacyTier?: ClipPrivacySetting;
}): BrowserRawEvent {
  const normUrl = canonicalizeUrl(params.url);
  const cleanedText = redactInlineSecrets(params.selectionText.trim()).slice(0, 12_000);
  const capturedAt = params.capturedAt ?? Date.now();
  const exHash = stableShortHash(`active_selection:${cleanedText}`);
  const titleBase = (params.title || normUrl).trim().slice(0, 180);
  const event: BrowserRawEvent = {
    source: 'browser',
    kind: 'excerpt',
    t_start: capturedAt,
    t_end: capturedAt,
    actor: 'self',
    attention: 1.0,
    content: {
      title: `${titleBase} · 主动剪藏`.slice(0, 220),
      url: normUrl,
      url_norm: normUrl,
      text: `> ${cleanedText}`,
      summary: cleanedText.slice(0, 260),
      excerpts: [
        {
          text: cleanedText,
          kind: 'selection',
          captured_at: capturedAt,
        },
      ],
    },
    context: {
      dwell_ms: 0,
      scroll_depth: 0,
      curation_tier: 'pinned',
      extractor: 'dom_fallback',
      word_count: cleanedText.length,
      capture_trigger: 'active_selection',
    },
    provenance: {
      connector: 'browser-mv3',
      source_id: `${normUrl}#bg#clip-${exHash}`,
      locator: normUrl,
    },
  };
  if (params.privacyTier === 'local_only' || params.privacyTier === 'shareable') {
    event.privacy = { tier: params.privacyTier };
  }
  return event;
}

async function flushSpool(): Promise<{ sent: number; remaining: number }> {
  const settings = await loadSettings();
  const res = await spool.flush(async (batch) => (await postBatchToHub(settings, batch)).ok);
  return res;
}

function registerContextMenus(): void {
  if (typeof chrome === 'undefined' || !chrome.contextMenus) return;
  chrome.contextMenus.removeAll(() => {
    void chrome.runtime.lastError;
    chrome.contextMenus.create(
      {
        id: CONTEXT_MENU_CLIP_ID,
        title: '剪藏选中内容到 Raw Memory',
        contexts: ['selection'],
      },
      () => {
        void chrome.runtime.lastError;
      },
    );
  });
}

async function flashClipBadge(tabId: number | undefined, ok: boolean): Promise<void> {
  if (tabId === undefined || typeof chrome === 'undefined' || !chrome.action) return;
  await chrome.action.setBadgeText({ tabId, text: ok ? '✓' : '!' }).catch(() => {});
  await chrome.action
    .setBadgeBackgroundColor({ tabId, color: ok ? '#16a34a' : '#dc2626' })
    .catch(() => {});
  setTimeout(() => {
    void chrome.action.setBadgeText({ tabId, text: '' }).catch(() => {});
  }, 2500);
}

async function handleActiveSelectionClipCommand(
  tab: chrome.tabs.Tab | undefined,
  selectionTextOverride?: string,
): Promise<void> {
  if (!tab || tab.incognito || tab.id === undefined) return;
  const contentRes = await chrome.tabs
    .sendMessage(tab.id, {
      type: 'CLIP_SELECTION',
      selectionText: selectionTextOverride,
    })
    .catch(() => null);
  if (contentRes && (contentRes.ok || contentRes.reason)) {
    return;
  }
  // Graceful fallback when content script is not loaded on the tab
  const fallbackText = (selectionTextOverride || '').trim();
  if (!fallbackText || !tab.url) return;
  const settings = await loadSettings();
  if (!settings.enabled || isDomainBlocked(tab.url, settings.blockedDomains)) return;
  const ev = buildFallbackActiveClipEvent({
    url: tab.url,
    title: tab.title,
    selectionText: fallbackText,
    privacyTier: settings.clipPrivacyTier || 'auto',
  });
  const postRes = await postBatchToHub(settings, [ev]);
  if (!postRes.ok) {
    await spool.enqueue(ev);
  } else {
    void flushSpool();
  }
  await flashClipBadge(tab.id, true);
}

async function fetchRelated(url: string, tabId?: number): Promise<RelatedResponse> {
  const settings = await loadSettings();
  if (isDomainBlocked(url, settings.blockedDomains)) {
    return { items: [], hubOnline: true };
  }
  const activeUrl = await resolveActiveHubUrl(settings);
  if (!activeUrl) {
    return { items: [], hubOnline: false };
  }
  try {
    const norm = canonicalizeUrl(url);
    const endpoint = `${activeUrl}/api/v2/related?url=${encodeURIComponent(norm)}&limit=10`;
    const resp = await fetch(endpoint, { headers: authHeaders(settings) });
    if (!resp.ok) {
      return { items: [], hubOnline: false };
    }
    const data = (await resp.json()) as { items?: RelatedResponse['items'] };
    const items = data.items || [];
    if (tabId !== undefined) {
      void chrome.action
        .setBadgeText({ tabId, text: items.length > 0 ? String(Math.min(items.length, 99)) : '' })
        .catch(() => {});
      void chrome.action
        .setBadgeBackgroundColor({ tabId, color: '#2563eb' })
        .catch(() => {});
    }
    return { items, hubOnline: true };
  } catch {
    return { items: [], hubOnline: false };
  }
}

async function broadcastSignalState(): Promise<void> {
  const tabs = await chrome.tabs.query({ active: true });
  for (const tab of tabs) {
    if (tab.id !== undefined && !tab.incognito) {
      chrome.tabs
        .sendMessage(tab.id, {
          type: 'SIGNAL_STATE',
          windowFocused,
          userActive,
        })
        .catch(() => {});
    }
  }
}

if (typeof chrome !== 'undefined' && chrome.runtime?.onInstalled) {
  chrome.runtime.onInstalled.addListener(() => {
    void ensureAlarm();
    registerContextMenus();
  });
}

if (typeof chrome !== 'undefined' && chrome.runtime?.onStartup) {
  chrome.runtime.onStartup.addListener(() => {
    void ensureAlarm();
    registerContextMenus();
    void tryClaimPendingPair();
  });
}

if (typeof chrome !== 'undefined' && chrome.contextMenus?.onClicked) {
  chrome.contextMenus.onClicked.addListener((info, tab) => {
    if (info.menuItemId === CONTEXT_MENU_CLIP_ID) {
      void handleActiveSelectionClipCommand(tab, info.selectionText);
    }
  });
}

if (typeof chrome !== 'undefined' && chrome.commands?.onCommand) {
  chrome.commands.onCommand.addListener((command) => {
    if (command === 'clip-selection') {
      void chrome.tabs
        .query({ active: true, currentWindow: true })
        .then(([tab]) => handleActiveSelectionClipCommand(tab))
        .catch(() => {});
    }
  });
}

if (typeof chrome !== 'undefined' && chrome.alarms?.onAlarm) {
  chrome.alarms.onAlarm.addListener((alarm) => {
    if (alarm.name === FLUSH_ALARM) {
      void flushSpool();
      void tryClaimPendingPair();
    } else if (alarm.name === PAIR_CLAIM_ALARM) {
      void tryClaimPendingPair();
    }
  });
}

if (typeof chrome !== 'undefined' && chrome.windows?.onFocusChanged) {
  chrome.windows.onFocusChanged.addListener((windowId) => {
    windowFocused = windowId !== chrome.windows.WINDOW_ID_NONE;
    lastFocusedWindowId = windowFocused ? windowId : null;
    void broadcastSignalState();
    if (windowFocused) {
      void chrome.tabs
        .query({ active: true, windowId })
        .then(([tab]) => reportChromeTabIfEligible(tab, { force: true }))
        .catch(() => {});
    }
  });
}

if (typeof chrome !== 'undefined' && chrome.tabs?.onActivated) {
  chrome.tabs.onActivated.addListener((activeInfo) => {
    void (async () => {
      if (lastFocusedWindowId === null) {
        await queryLiveSignalState();
      }
      if (!windowFocused || (lastFocusedWindowId !== null && activeInfo.windowId !== lastFocusedWindowId)) {
        return;
      }
      const tab = await chrome.tabs.get(activeInfo.tabId).catch(() => null);
      if (tab) {
        await reportChromeTabIfEligible(tab, { force: true });
      }
    })();
  });
}

if (typeof chrome !== 'undefined' && chrome.tabs?.onUpdated) {
  chrome.tabs.onUpdated.addListener((tabId, changeInfo, tab) => {
    if (!changeInfo.url || tab.incognito) return;
    if (!/^https?:\/\//i.test(changeInfo.url)) return;
    chrome.tabs
      .sendMessage(tabId, {
        type: 'SPA_URL_CHANGED',
        url: changeInfo.url,
      })
      .catch(() => {});
  });
}

if (typeof chrome !== 'undefined' && chrome.idle?.onStateChanged) {
  chrome.idle.onStateChanged.addListener((state) => {
    userActive = state === 'active';
    void broadcastSignalState();
  });
}

function extractHttpOrigin(rawUrl?: string): string {
  if (!rawUrl) return '';
  try {
    const parsed = new URL(rawUrl);
    if (parsed.protocol === 'http:' || parsed.protocol === 'https:') {
      return parsed.origin;
    }
  } catch {
    // ignore invalid URL
  }
  return '';
}

async function pollAndApplyPendingBlindFill(
  tabId: number,
  tabUrl: string,
  selectorMap: Record<string, string> = {},
): Promise<{
  ok: boolean;
  hasPending?: boolean;
  pairingRequired?: boolean;
  boundOrigin?: string;
  filledFields?: string[];
  skippedFields?: string[];
  error?: string;
}> {
  const currentOrigin = extractHttpOrigin(tabUrl);
  if (!currentOrigin) {
    return { ok: false, error: 'Blind fill only supports http/https pages' };
  }
  let settings = await loadSettings();
  if (!(settings.vaultExtensionToken || '').trim()) {
    const claimed = await tryClaimPendingPair();
    if (claimed.status === 'paired') {
      settings = await loadSettings();
    }
  }
  if (!(settings.vaultExtensionToken || '').trim()) {
    return {
      ok: false,
      pairingRequired: true,
      error: '请先在插件弹窗点击「授权自动填表」完成一次绑定',
    };
  }
  const endpoints = await resolveVaultWorkbenchUrls(settings);
  let activeBase = '';
  interface PulledBlindGrantResponse {
    ok?: boolean;
    has_pending?: boolean;
    grant_id?: string;
    bound_origin?: string;
    fields?: Record<string, unknown>;
    detail?: string;
  }
  let pulled: PulledBlindGrantResponse | null = null;
  for (const base of endpoints) {
    try {
      const resp = await fetch(`${base}/api/vault/grants/pull`, {
        method: 'POST',
        headers: vaultExtensionHeaders(settings),
        body: JSON.stringify({ current_origin: currentOrigin, actor: 'mv3_blind_fill' }),
      });
      if (resp.ok) {
        activeBase = base;
        pulled = (await resp.json().catch(() => ({}))) as PulledBlindGrantResponse;
        break;
      }
      if (resp.status === 403) {
        const errData = (await resp.json().catch(() => ({}))) as { detail?: string };
        return {
          ok: false,
          pairingRequired: true,
          error: errData.detail || '插件尚未绑定或授权已失效，请重新点击「授权自动填表」',
        };
      }
    } catch {
      // Try next local endpoint
    }
  }
  if (!pulled) {
    return { ok: false, error: 'Local Raw Memory Workbench (:8765) is unreachable' };
  }
  if (!pulled.has_pending || !pulled.fields) {
    return { ok: true, hasPending: false, boundOrigin: currentOrigin };
  }
  const fillRes = await chrome.tabs
    .sendMessage(tabId, {
      type: 'APPLY_BLIND_FILL',
      fields: pulled.fields,
      selectorMap,
    })
    .catch(() => null);
  if (!fillRes) {
    return { ok: false, error: 'Content script unavailable — refresh this page and retry' };
  }
  const filledFields = Array.isArray(fillRes.filledFields) ? (fillRes.filledFields as string[]) : [];
  const skippedFields = Array.isArray(fillRes.skippedFields) ? (fillRes.skippedFields as string[]) : [];
  if (pulled.grant_id && activeBase) {
    void fetch(`${activeBase}/api/vault/grants/receipt`, {
      method: 'POST',
      headers: vaultExtensionHeaders(settings),
      body: JSON.stringify({
        grant_id: pulled.grant_id,
        bound_origin: pulled.bound_origin || currentOrigin,
        filled_fields: filledFields,
        skipped_fields: skippedFields,
        actor: 'mv3_blind_fill',
      }),
    }).catch(() => {});
  }
  return {
    ok: true,
    hasPending: true,
    boundOrigin: pulled.bound_origin || currentOrigin,
    filledFields,
    skippedFields,
  };
}

if (typeof chrome !== 'undefined' && chrome.tabs?.onUpdated) {
  chrome.tabs.onUpdated.addListener((tabId, changeInfo, tab) => {
    if (!tab.active || tab.incognito || !tab.url) {
      return;
    }
    if (changeInfo.url || changeInfo.status === 'complete' || changeInfo.title) {
      void (async () => {
        if (lastFocusedWindowId === null) {
          await queryLiveSignalState();
        }
        if (windowFocused && (lastFocusedWindowId === null || tab.windowId === lastFocusedWindowId)) {
          await reportChromeTabIfEligible(tab, {
            force: Boolean(changeInfo.url || changeInfo.status === 'complete'),
          });
        }
      })();
    }
    if (changeInfo.status !== 'complete') {
      return;
    }
    if (extractHttpOrigin(tab.url)) {
      void loadSettings().then((s) => {
        if ((s.vaultExtensionToken || '').trim()) {
          void pollAndApplyPendingBlindFill(tabId, tab.url!);
        }
      });
    }
  });
}

if (typeof chrome !== 'undefined' && chrome.runtime?.onMessage) {
  chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  void (async () => {
    void ensureAlarm();
    const isIncognito = Boolean(sender.tab?.incognito);

    switch (msg?.type) {
      case 'GET_CONFIG': {
        const [settings, sig] = await Promise.all([loadSettings(), queryLiveSignalState()]);
        sendResponse({
          settings,
          windowFocused: sig.windowFocused,
          userActive: sig.userActive,
          incognito: isIncognito,
        });
        return;
      }
      case 'SAVE_CONFIG': {
        const settings = await saveSettings(msg.patch || {});
        sendResponse({ settings });
        return;
      }
      case 'BLOCK_DOMAIN': {
        const domain = extractDomain(String(msg.url || msg.domain || '')) || String(msg.domain || '').trim().toLowerCase();
        if (!domain) {
          sendResponse({ ok: false });
          return;
        }
        const cur = await loadSettings();
        const set = new Set(cur.blockedDomains.map((d) => d.trim().toLowerCase()));
        if (msg.unblock) {
          set.delete(domain);
        } else {
          set.add(domain);
        }
        const settings = await saveSettings({ blockedDomains: Array.from(set).sort() });
        sendResponse({ ok: true, domain, settings });
        return;
      }
      case 'INGEST_EVENT': {
        if (isIncognito) {
          sendResponse({ ok: false, reason: 'incognito_blocked' });
          return;
        }
        const settings = await loadSettings();
        if (!settings.enabled) {
          sendResponse({ ok: false, reason: 'disabled' });
          return;
        }
        const ev = msg.event as BrowserRawEvent;
        if (isDomainBlocked(ev.content.url, settings.blockedDomains)) {
          sendResponse({ ok: false, reason: 'blocked_domain' });
          return;
        }
        const postRes = await postBatchToHub(settings, [ev]);
        if (!postRes.ok) {
          const queued = await spool.enqueue(ev);
          sendResponse({
            ok: false,
            spooled: true,
            queued,
            sourceId: ev.provenance.source_id,
          });
          return;
        }
        void flushSpool();
        sendResponse({
          ok: true,
          spooled: false,
          eventId: postRes.eventId,
          status: postRes.status,
          activeHubUrl: postRes.activeHubUrl,
          sourceId: ev.provenance.source_id,
        });
        return;
      }
      case 'REVOKE_EVENT': {
        const settings = await loadSettings();
        const result = await revokeEventFromHub({
          settings,
          spool,
          sourceId: String(msg.sourceId || msg.source_id || ''),
          source: typeof msg.source === 'string' ? msg.source : 'browser',
          connector: typeof msg.connector === 'string' ? msg.connector : 'browser-mv3',
          activeHubUrl: typeof msg.activeHubUrl === 'string' ? msg.activeHubUrl : undefined,
        });
        sendResponse(result);
        return;
      }
      case 'REPORT_ACTIVE_TAB': {
        const res = await handleReportActiveTabMessage(
          msg as Record<string, unknown>,
          sender,
        );
        sendResponse(res);
        return;
      }
      case 'GET_RELATED': {
        if (isIncognito) {
          sendResponse({ items: [], hubOnline: true });
          return;
        }
        const related = await fetchRelated(String(msg.url || ''), sender.tab?.id);
        sendResponse(related);
        return;
      }
      case 'GET_STATUS': {
        const settings = await loadSettings();
        const [activeHubUrl, queued] = await Promise.all([
          resolveActiveHubUrl(settings),
          spool.list(),
        ]);
        sendResponse({
          online: activeHubUrl !== null,
          activeHubUrl: activeHubUrl || settings.hubUrl,
          queuedCount: queued.length,
          settings,
        });
        return;
      }
      case 'FLUSH_SPOOL': {
        const result = await flushSpool();
        sendResponse(result);
        return;
      }
      case 'VAULT_PAIR_STATUS': {
        await tryClaimPendingPair();
        const [settings, pendingPair] = await Promise.all([loadSettings(), pairingStore.load()]);
        const endpoints = await resolveVaultWorkbenchUrls(settings);
        interface PairStatusResp {
          paired?: boolean;
          matched_origin?: boolean;
          token_valid?: boolean;
          label?: string;
        }
        let pairInfo: PairStatusResp | null = null;
        for (const base of endpoints) {
          try {
            const resp = await fetch(`${base}/api/vault/extension/pair/status`, {
              method: 'POST',
              headers: vaultExtensionHeaders(settings),
              body: '{}',
            });
            if (resp.ok) {
              pairInfo = (await resp.json().catch(() => ({}))) as PairStatusResp;
              break;
            }
          } catch {
            // try next endpoint
          }
        }
        sendResponse({
          online: pairInfo !== null,
          paired: Boolean(pairInfo?.matched_origin && pairInfo?.token_valid),
          pending: Boolean(pendingPair),
        });
        return;
      }
      case 'VAULT_PAIR_START': {
        const existingPending = await pairingStore.load();
        if (existingPending) {
          const claimed = await tryClaimPendingPair();
          if (claimed.status === 'paired') {
            sendResponse({ ok: true, alreadyPaired: true });
            return;
          }
          if (claimed.status === 'pending') {
            await schedulePairClaimPoll();
            await chrome.tabs.create({ url: existingPending.approveUrl }).catch(() => {});
            sendResponse({
              ok: true,
              pairId: existingPending.pairId,
              approveUrl: existingPending.approveUrl,
            });
            return;
          }
        }
        const settings = await loadSettings();
        const endpoints = await resolveVaultWorkbenchUrls(settings);
        let started: { pair_id?: string; approve_url?: string; baseUrl?: string } | null = null;
        for (const base of endpoints) {
          try {
            const resp = await fetch(`${base}/api/vault/extension/pair/start`, {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ label: 'Read for Agent' }),
            });
            if (resp.ok) {
              const data = (await resp.json().catch(() => ({}))) as { pair_id?: string; approve_url?: string };
              if (data.pair_id) {
                started = { ...data, baseUrl: base };
                break;
              }
            }
          } catch {
            // try next endpoint
          }
        }
        if (!started?.pair_id || !started.baseUrl) {
          sendResponse({ ok: false, error: '无法连接本地 Raw Memory Workbench (:8765)，请先打开 Raw Memory.app' });
          return;
        }
        const approveUrl = started.approve_url || `${started.baseUrl}/#/vault?pair=${encodeURIComponent(started.pair_id)}`;
        await pairingStore.save({
          pairId: started.pair_id,
          baseUrl: started.baseUrl,
          approveUrl,
          expiresAt: Date.now() + 300_000,
        });
        await schedulePairClaimPoll();
        await chrome.tabs.create({ url: approveUrl }).catch(() => {});
        sendResponse({ ok: true, pairId: started.pair_id, approveUrl });
        return;
      }
      case 'VAULT_POLL_PENDING_FILL': {
        const targetTabId = typeof msg.tabId === 'number' ? msg.tabId : sender.tab?.id;
        if (targetTabId === undefined) {
          sendResponse({ ok: false, error: 'No active tab to blind-fill' });
          return;
        }
        const tab = await chrome.tabs.get(targetTabId).catch(() => null);
        if (!tab?.url || tab.incognito) {
          sendResponse({ ok: false, error: 'Target tab is unavailable or incognito' });
          return;
        }
        const selMap = msg.selectorMap && typeof msg.selectorMap === 'object' ? msg.selectorMap : {};
        const res = await pollAndApplyPendingBlindFill(targetTabId, tab.url, selMap);
        sendResponse(res);
        return;
      }
      case 'VAULT_BLIND_FILL': {
        const token = String(msg.grantToken || '').trim();
        if (!token) {
          sendResponse({ ok: false, error: 'grantToken is required' });
          return;
        }
        const targetTabId = typeof msg.tabId === 'number' ? msg.tabId : sender.tab?.id;
        if (targetTabId === undefined) {
          sendResponse({ ok: false, error: 'No active tab to blind-fill' });
          return;
        }
        const tab = await chrome.tabs.get(targetTabId).catch(() => null);
        if (!tab?.url || tab.incognito) {
          sendResponse({ ok: false, error: 'Target tab is unavailable or incognito' });
          return;
        }
        let currentOrigin = '';
        try {
          const parsed = new URL(tab.url);
          if (parsed.protocol === 'http:' || parsed.protocol === 'https:') {
            currentOrigin = parsed.origin;
          }
        } catch {
          currentOrigin = '';
        }
        if (!currentOrigin) {
          sendResponse({ ok: false, error: 'Blind fill only supports http/https pages' });
          return;
        }
        const settings = await loadSettings();
        const endpoints = Array.from(
          new Set(['http://127.0.0.1:8765', settings.hubUrl.replace(/\/$/, ''), ...FALLBACK_URLS]),
        );
        let redeemed: { ok?: boolean; fields?: Record<string, unknown>; bound_origin?: string; detail?: string } | null = null;
        for (const base of endpoints) {
          try {
            const resp = await fetch(`${base}/api/vault/grants/redeem`, {
              method: 'POST',
              headers: vaultExtensionHeaders(settings),
              body: JSON.stringify({
                grant_token: token,
                current_origin: currentOrigin,
                actor: 'mv3_blind_fill',
              }),
            });
            const data = (await resp.json().catch(() => ({}))) as {
              ok?: boolean;
              fields?: Record<string, unknown>;
              bound_origin?: string;
              detail?: string;
            };
            if (resp.ok && data.ok && data.fields) {
              redeemed = data;
              break;
            }
            if (resp.status === 403 || resp.status === 404 || resp.status === 400) {
              sendResponse({ ok: false, error: data.detail || `Vault rejected grant (HTTP ${resp.status})` });
              return;
            }
          } catch {
            // Try next local endpoint
          }
        }
        if (!redeemed?.fields) {
          sendResponse({ ok: false, error: 'Local Raw Memory Workbench (:8765) is unreachable' });
          return;
        }
        const fillRes = await chrome.tabs
          .sendMessage(targetTabId, {
            type: 'APPLY_BLIND_FILL',
            fields: redeemed.fields,
            selectorMap: (msg.selectorMap && typeof msg.selectorMap === 'object') ? msg.selectorMap : {},
          })
          .catch(() => null);
        if (!fillRes) {
          sendResponse({ ok: false, error: 'Content script unavailable — refresh this page and retry' });
          return;
        }
        sendResponse({
          ok: true,
          boundOrigin: redeemed.bound_origin || currentOrigin,
          filledFields: fillRes.filledFields || [],
          skippedFields: fillRes.skippedFields || [],
        });
        return;
      }
      default:
        sendResponse({ ok: false, error: 'unknown_message' });
    }
  })();
  return true;
});
}
