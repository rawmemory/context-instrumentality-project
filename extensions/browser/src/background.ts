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

import { canonicalizeUrl, extractDomain, isDomainBlocked } from './sanitizer';
import { chromeLocalStorageAdapter, EventSpool } from './spool';
import {
  DEFAULT_SETTINGS,
  type BrowserRawEvent,
  type ExtensionSettings,
  type RelatedResponse,
} from './types';
import { VaultPairingStore } from './vault_pairing';

const SETTINGS_KEY = 'context_hub_settings_v1';
const FLUSH_ALARM = 'context_hub_spool_flush';
const PAIR_CLAIM_ALARM = 'context_hub_vault_pair_claim';
const FALLBACK_URLS = ['http://127.0.0.1:8765', 'http://127.0.0.1:8741'];
const storageAdapter = chromeLocalStorageAdapter();
const spool = new EventSpool(storageAdapter);
const pairingStore = new VaultPairingStore(storageAdapter);

let windowFocused = true;
let userActive = true;
let pairClaimTimer: ReturnType<typeof setTimeout> | null = null;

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

async function postBatchToHub(
  settings: ExtensionSettings,
  events: BrowserRawEvent[],
): Promise<boolean> {
  const endpoints = Array.from(
    new Set([settings.hubUrl.replace(/\/$/, ''), ...FALLBACK_URLS]),
  );
  for (const base of endpoints) {
    try {
      const resp = await fetch(`${base}/api/v2/events/batch`, {
        method: 'POST',
        headers: authHeaders(settings),
        body: JSON.stringify({ events }),
      });
      if (resp.ok) {
        return true;
      }
    } catch {
      // Try next local endpoint
    }
  }
  return false;
}

async function flushSpool(): Promise<{ sent: number; remaining: number }> {
  const settings = await loadSettings();
  const res = await spool.flush((batch) => postBatchToHub(settings, batch));
  return res;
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

chrome.runtime.onInstalled.addListener(() => {
  void ensureAlarm();
});

chrome.runtime.onStartup.addListener(() => {
  void ensureAlarm();
  void tryClaimPendingPair();
});

chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === FLUSH_ALARM) {
    void flushSpool();
    void tryClaimPendingPair();
  } else if (alarm.name === PAIR_CLAIM_ALARM) {
    void tryClaimPendingPair();
  }
});

chrome.windows.onFocusChanged.addListener((windowId) => {
  windowFocused = windowId !== chrome.windows.WINDOW_ID_NONE;
  void broadcastSignalState();
});

chrome.idle.onStateChanged.addListener((state) => {
  userActive = state === 'active';
  void broadcastSignalState();
});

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

chrome.tabs.onUpdated.addListener((tabId, changeInfo, tab) => {
  if (changeInfo.status !== 'complete' || !tab.active || tab.incognito || !tab.url) {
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
        const ok = await postBatchToHub(settings, [ev]);
        if (!ok) {
          const queued = await spool.enqueue(ev);
          sendResponse({ ok: false, spooled: true, queued });
          return;
        }
        void flushSpool();
        sendResponse({ ok: true, spooled: false });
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
