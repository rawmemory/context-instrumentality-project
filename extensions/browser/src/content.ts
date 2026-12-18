/**
 * Content script:
 * 1. Drives 3-layer effective dwell timer (page visibility ∩ window focus ∩ chrome.idle)
 *    + scroll depth meter.
 * 2. Captures zero-friction implicit highlights (`selectionchange` held > 1.2s) and `copy`
 *    events, emitting append-only `kind="excerpt"` events after initial page capture so
 *    highlights are NEVER dropped by L0 immutability / source_id deduplication.
 * 3. Extracts clean Markdown via Defuddle/Readability once dwell >= minDwellMs (or on excerpt /
 *    manual Pin with optional note) and sends to MV3 background worker (with offline spooling).
 * 4. Handles SPA route changes cleanly (history.pushState / replaceState / popstate + fallback)
 *    and refreshes the non-intrusive Shadow-DOM Promnesia Contextual Sidebar.
 */

import { fillFieldsInDocument } from './blind_fill';
import { EffectiveDwellTracker } from './dwell';
import { extractPageArticle, extractPageArticleAsync } from './extractor';
import {
  canonicalizeUrl,
  containsInlineSecret,
  extractDomain,
  isDomainBlocked,
  redactInlineSecrets,
  stableShortHash,
} from './sanitizer';
import type {
  BrowserRawEvent,
  ClipPrivacySetting,
  ClipSelectionResult,
  ContentFormat,
  Excerpt,
  ExtensionSettings,
  ExtractorKind,
  PageLiveStatus,
  RelatedItem,
} from './types';

const SIDEBAR_HOST_ID = 'context-hub-contextual-sidebar-host';
const CLIP_TOAST_HOST_ID = 'context-hub-clip-toast-host';
const OWN_EXTENSION_HOST_IDS = new Set([SIDEBAR_HOST_ID, CLIP_TOAST_HOST_ID]);
const CLIP_TOAST_DURATION_MS = 8_000;
const MAX_ACTIVE_CLIP_CHARS = 12_000;
const SPA_DEBOUNCE_MS = 800;
const SPA_MAX_WAIT_MS = 4_000;
const SPA_SETTLEMENT_CHAR_TARGET = 600;
const MAX_UPGRADE_ATTEMPTS = 3;

let settings: ExtensionSettings | null = null;
let incognito = false;
let lastWindowFocused = true;
let lastUserActive = true;
let tracker = new EffectiveDwellTracker({ pageVisible: document.visibilityState === 'visible' });
let sessionKey = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
let currentUrl = window.location.href;
let captured = false;
let capturedCharCount = 0;
let capturedHash = '';
let capturedExtractor: ExtractorKind | undefined;
let upgradeAttempts = 0;
let inFlightSession: string | null = null;
let lastExtractor: string | undefined;
let lastFormat: ContentFormat | undefined;
let lastWordCount: number | undefined;
let lastSkipReason: string | undefined;
let settlementWatcher: SpaSettlementWatcher | null = null;
let excerpts: Excerpt[] = [];
let selectionCount = 0;
let copyCount = 0;
let selectionTimer: number | null = null;
let lastSelectionText = '';
let relatedItems: RelatedItem[] = [];
let clipToastTimer: number | null = null;
const revokedClipEpochs = new Map<string, number>();

/**
 * Returns true when two URLs differ ONLY by an in-page document anchor (`#section`),
 * NOT by path/query or a hash-router SPA route (`#/path` or `#!/path`).
 */
export function isSameDocumentAnchorOnlyChange(prevUrl: string, nextUrl: string): boolean {
  if (prevUrl === nextUrl) return true;
  try {
    const a = new URL(prevUrl);
    const b = new URL(nextUrl);
    if (a.origin !== b.origin || a.pathname !== b.pathname || a.search !== b.search) {
      return false;
    }
    const isHashRoute = (hash: string): boolean => hash.startsWith('#/') || hash.startsWith('#!/');
    return !isHashRoute(a.hash) && !isHashRoute(b.hash);
  } catch {
    return false;
  }
}

export function shouldEmitMarkdownUpgrade(params: {
  captured: boolean;
  capturedCharCount: number;
  capturedHash: string;
  capturedExtractor?: ExtractorKind;
  nextMarkdown: string;
  nextExtractor: ExtractorKind;
}): boolean {
  if (!params.captured) return true;
  const nextHash = stableShortHash(params.nextMarkdown);
  if (nextHash === params.capturedHash) return false;
  const nextLen = params.nextMarkdown.length;
  const upgradedToNative =
    params.nextExtractor === 'native_markdown' &&
    params.capturedExtractor !== 'native_markdown' &&
    nextLen >= Math.max(40, Math.round(params.capturedCharCount * 0.8));
  if (upgradedToNative) return true;
  return (
    params.capturedCharCount < SPA_SETTLEMENT_CHAR_TARGET &&
    nextLen >= Math.max(400, params.capturedCharCount * 2)
  );
}

function isMutationInsideOwnExtension(record: MutationRecord): boolean {
  let cur: Node | null = record.target;
  while (cur) {
    if (cur.nodeType === Node.ELEMENT_NODE && OWN_EXTENSION_HOST_IDS.has((cur as Element).id)) {
      return true;
    }
    cur = cur.parentNode;
  }
  return false;
}

export interface SpaSettlementOptions {
  debounceMs?: number;
  maxWaitMs?: number;
  shouldSchedule: () => boolean;
  isComplete: () => boolean;
  onUrlChanged?: (nextUrl: string) => void;
  onSettle: () => void;
  getUrl?: () => string;
}

/**
 * Bounded MutationObserver for SPA async main-content settlement:
 * - Debounces rapid DOM bursts by `debounceMs` (default 800ms)
 * - Caps total wait with `maxWaitMs` (default 4000ms) so live timers/spinners never starve capture
 * - Ignores mutations inside the extension's own Shadow-DOM hosts
 * - Detects main-world URL changes immediately upon DOM updates
 */
export class SpaSettlementWatcher {
  private observer: MutationObserver | null = null;
  private debounceTimer: ReturnType<typeof setTimeout> | null = null;
  private maxWaitTimer: ReturnType<typeof setTimeout> | null = null;
  private lastKnownUrl: string;
  private readonly debounceMs: number;
  private readonly maxWaitMs: number;
  private readonly opts: SpaSettlementOptions;

  constructor(opts: SpaSettlementOptions) {
    this.opts = opts;
    this.debounceMs = Math.max(50, opts.debounceMs ?? SPA_DEBOUNCE_MS);
    this.maxWaitMs = Math.max(this.debounceMs, opts.maxWaitMs ?? SPA_MAX_WAIT_MS);
    this.lastKnownUrl = opts.getUrl ? opts.getUrl() : window.location.href;
  }

  observe(root: Node | null | undefined): void {
    this.disconnect();
    if (typeof MutationObserver === 'undefined' || !root) return;
    this.lastKnownUrl = this.opts.getUrl ? this.opts.getUrl() : window.location.href;
    this.observer = new MutationObserver((records) => {
      const liveUrl = this.opts.getUrl ? this.opts.getUrl() : window.location.href;
      if (liveUrl && liveUrl !== this.lastKnownUrl) {
        const prev = this.lastKnownUrl;
        this.lastKnownUrl = liveUrl;
        if (!isSameDocumentAnchorOnlyChange(prev, liveUrl)) {
          this.clearTimers();
          this.opts.onUrlChanged?.(liveUrl);
          return;
        }
      }
      if (records.length > 0 && records.every(isMutationInsideOwnExtension)) {
        return;
      }
      if (this.opts.isComplete()) {
        this.disconnect();
        return;
      }
      if (!this.opts.shouldSchedule()) {
        return;
      }
      this.schedule();
    });
    this.observer.observe(root, { childList: true, subtree: true });
  }

  private schedule(): void {
    if (this.debounceTimer !== null) {
      clearTimeout(this.debounceTimer);
    }
    this.debounceTimer = setTimeout(() => {
      this.flush();
    }, this.debounceMs);

    if (this.maxWaitTimer === null) {
      this.maxWaitTimer = setTimeout(() => {
        this.flush();
      }, this.maxWaitMs);
    }
  }

  private flush(): void {
    this.clearTimers();
    if (this.opts.isComplete()) {
      this.disconnect();
      return;
    }
    this.opts.onSettle();
  }

  clearTimers(): void {
    if (this.debounceTimer !== null) {
      clearTimeout(this.debounceTimer);
      this.debounceTimer = null;
    }
    if (this.maxWaitTimer !== null) {
      clearTimeout(this.maxWaitTimer);
      this.maxWaitTimer = null;
    }
  }

  disconnect(): void {
    this.clearTimers();
    if (this.observer) {
      this.observer.disconnect();
      this.observer = null;
    }
  }
}

function updateScrollDepth(): void {
  const docEl = document.documentElement;
  const scrollHeight = Math.max(1, docEl.scrollHeight - window.innerHeight);
  const ratio = Math.min(1, (window.scrollY + window.innerHeight * 0.2) / scrollHeight);
  tracker.recordScrollDepth(ratio);
}

function getSelectionContextSnippet(sel: Selection | null): string | undefined {
  if (!sel || sel.rangeCount === 0) return undefined;
  const node = sel.anchorNode;
  const parentText = (node?.parentElement?.textContent || '').replace(/\s+/g, ' ').trim();
  if (parentText.length < 30) return undefined;
  return redactInlineSecrets(parentText.slice(0, 320));
}

export function buildExcerptEvent(params: {
  url: string;
  title: string;
  sessionKey: string;
  excerpt: Excerpt;
  dwellMs: number;
  scrollDepth: number;
  attention: number;
}): BrowserRawEvent {
  const normUrl = canonicalizeUrl(params.url);
  const parentSourceId = `${normUrl}#${params.sessionKey}`;
  const exHash = stableShortHash(`${params.excerpt.kind}:${params.excerpt.text}`);
  const body = params.excerpt.context
    ? `> ${params.excerpt.text}\n\n上下文：${params.excerpt.context}`
    : `> ${params.excerpt.text}`;
  return {
    source: 'browser',
    kind: 'excerpt',
    t_start: params.excerpt.captured_at,
    t_end: params.excerpt.captured_at,
    actor: 'self',
    attention: Math.min(1, Number((params.attention + 0.2).toFixed(3))),
    content: {
      title: `${params.title} · 划词摘录`.slice(0, 220),
      url: normUrl,
      url_norm: normUrl,
      text: body,
      summary: params.excerpt.text.slice(0, 260),
      excerpts: [params.excerpt],
    },
    context: {
      dwell_ms: Math.round(params.dwellMs),
      scroll_depth: params.scrollDepth,
      curation_tier: 'auto_curated',
      extractor: 'dom_fallback',
      word_count: params.excerpt.text.length,
      capture_trigger: params.excerpt.kind === 'copy' ? 'implicit_copy' : 'implicit_selection',
      parent_source_id: parentSourceId,
    },
    provenance: {
      connector: 'browser-mv3',
      source_id: `${parentSourceId}#ex-${exHash}`,
      locator: normUrl,
    },
  };
}

export function buildActiveClipEvent(params: {
  url: string;
  title: string;
  sessionKey: string;
  text: string;
  capturedAt?: number;
  contextSnippet?: string;
  note?: string;
  dwellMs: number;
  scrollDepth: number;
  privacyTier?: ClipPrivacySetting;
  reclipEpoch?: number;
}): BrowserRawEvent {
  const normUrl = canonicalizeUrl(params.url);
  const cleanedText = redactInlineSecrets(params.text.trim()).slice(0, MAX_ACTIVE_CLIP_CHARS);
  const cleanNote = params.note ? redactInlineSecrets(params.note.trim()).slice(0, 1000) : undefined;
  const cleanContext = params.contextSnippet
    ? redactInlineSecrets(params.contextSnippet.trim()).slice(0, 320)
    : undefined;
  const capturedAt = params.capturedAt ?? Date.now();
  const parentSourceId = `${normUrl}#${params.sessionKey}`;
  const exHash = stableShortHash(`active_selection:${cleanedText}`);
  const epochSuffix = params.reclipEpoch && params.reclipEpoch > 0 ? `-r${params.reclipEpoch}` : '';
  const excerpt: Excerpt = {
    text: cleanedText,
    kind: 'selection',
    captured_at: capturedAt,
    context: cleanContext,
  };
  const parts: string[] = [];
  if (cleanNote) {
    parts.push(`[用户批注] ${cleanNote}`);
  }
  parts.push(`> ${cleanedText}`);
  if (cleanContext && cleanContext !== cleanedText) {
    parts.push(`上下文：${cleanContext}`);
  }
  const event: BrowserRawEvent = {
    source: 'browser',
    kind: 'excerpt',
    t_start: capturedAt,
    t_end: capturedAt,
    actor: 'self',
    attention: 1.0,
    content: {
      title: `${(params.title || normUrl).trim().slice(0, 180)} · 主动剪藏`.slice(0, 220),
      url: normUrl,
      url_norm: normUrl,
      text: parts.join('\n\n'),
      summary: (cleanNote || cleanedText).slice(0, 260),
      note: cleanNote,
      excerpts: [excerpt],
    },
    context: {
      dwell_ms: Math.round(params.dwellMs),
      scroll_depth: params.scrollDepth,
      curation_tier: 'pinned',
      extractor: 'dom_fallback',
      word_count: cleanedText.length,
      capture_trigger: 'active_selection',
      parent_source_id: parentSourceId,
    },
    provenance: {
      connector: 'browser-mv3',
      source_id: `${parentSourceId}#clip-${exHash}${epochSuffix}`,
      locator: normUrl,
    },
  };
  if (params.privacyTier === 'local_only' || params.privacyTier === 'shareable') {
    event.privacy = { tier: params.privacyTier };
  }
  return event;
}

function removeClipToast(): void {
  if (clipToastTimer !== null) {
    window.clearTimeout(clipToastTimer);
    clipToastTimer = null;
  }
  document.getElementById(CLIP_TOAST_HOST_ID)?.remove();
}

function showClipToast(opts: {
  sourceId: string;
  spooled?: boolean;
  activeHubUrl?: string;
  exHash: string;
  clippedText: string;
}): void {
  removeClipToast();
  const host = document.createElement('div');
  host.id = CLIP_TOAST_HOST_ID;
  host.style.position = 'fixed';
  host.style.right = '16px';
  host.style.bottom = '64px';
  host.style.zIndex = '2147483645';
  document.documentElement.appendChild(host);

  const shadow = host.attachShadow({ mode: 'open' });
  const style = document.createElement('style');
  style.textContent = `
    .toast {
      display: inline-flex;
      align-items: center;
      gap: 8px;
      background: #141413;
      color: #faf9f6;
      border: 1px solid rgba(255,255,255,0.16);
      border-radius: 999px;
      padding: 8px 14px;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      font-size: 12.5px;
      font-weight: 500;
      box-shadow: 0 10px 28px rgba(0,0,0,0.28);
    }
    .dot {
      width: 7px;
      height: 7px;
      border-radius: 50%;
      background: ${opts.spooled ? '#f59e0b' : '#22c55e'};
      flex: 0 0 auto;
    }
    .sep {
      opacity: 0.45;
    }
    .undo-btn {
      background: transparent;
      border: none;
      color: #93c5fd;
      font-size: 12.5px;
      font-weight: 600;
      cursor: pointer;
      padding: 0 2px;
      font-family: inherit;
    }
    .undo-btn:hover {
      color: #bfdbfe;
      text-decoration: underline;
    }
    .undo-btn:disabled {
      opacity: 0.55;
      cursor: default;
      text-decoration: none;
    }
  `;

  const toast = document.createElement('div');
  toast.className = 'toast';
  const dot = document.createElement('span');
  dot.className = 'dot';
  const msgSpan = document.createElement('span');
  msgSpan.textContent = opts.spooled ? '已暂存离线队列' : '已剪藏到 Raw Memory';
  const sep = document.createElement('span');
  sep.className = 'sep';
  sep.textContent = '·';
  const undoBtn = document.createElement('button');
  undoBtn.type = 'button';
  undoBtn.className = 'undo-btn';
  undoBtn.textContent = '撤销';

  undoBtn.addEventListener('click', () => {
    undoBtn.disabled = true;
    undoBtn.textContent = '撤销中…';
    void chrome.runtime
      .sendMessage({
        type: 'REVOKE_EVENT',
        sourceId: opts.sourceId,
        activeHubUrl: opts.activeHubUrl,
      })
      .then((res) => {
        if (res?.ok) {
          const prevEpoch = revokedClipEpochs.get(opts.exHash) || 0;
          revokedClipEpochs.set(opts.exHash, prevEpoch + 1);
          excerpts = excerpts.filter((e) => e.text !== opts.clippedText);
          dot.style.background = '#a1a1aa';
          msgSpan.textContent = '已撤销剪藏';
          sep.remove();
          undoBtn.remove();
          if (clipToastTimer !== null) window.clearTimeout(clipToastTimer);
          clipToastTimer = window.setTimeout(() => removeClipToast(), 2_000);
        } else {
          undoBtn.disabled = false;
          undoBtn.textContent = '撤销失败 · 重试';
        }
      })
      .catch(() => {
        undoBtn.disabled = false;
        undoBtn.textContent = '撤销失败 · 重试';
      });
  });

  toast.append(dot, msgSpan, sep, undoBtn);
  shadow.append(style, toast);
  clipToastTimer = window.setTimeout(() => removeClipToast(), CLIP_TOAST_DURATION_MS);
}

async function refreshSettingsFromBackground(): Promise<boolean> {
  const cfg = await chrome.runtime.sendMessage({ type: 'GET_CONFIG' }).catch(() => null);
  if (cfg?.settings) {
    incognito = Boolean(cfg.incognito);
    if (incognito) return false;
    settings = cfg.settings as ExtensionSettings;
    lastWindowFocused = Boolean(cfg.windowFocused);
    lastUserActive = Boolean(cfg.userActive);
    return true;
  }
  return Boolean(settings && !incognito);
}

export async function clipActiveSelection(
  selectionOverride?: string,
  note?: string,
  urlOverride?: string,
): Promise<ClipSelectionResult> {
  if (!urlOverride && window.location.href && window.location.href !== currentUrl) {
    handleRouteChange(window.location.href);
  }
  const targetUrl = urlOverride || currentUrl;
  const ready = await refreshSettingsFromBackground();
  if (incognito) {
    return { ok: false, reason: 'incognito_blocked', error: '无痕模式已禁止采集' };
  }
  if (!ready || !settings) {
    return { ok: false, reason: 'unavailable', error: '插件尚未就绪，请刷新页面重试' };
  }
  if (!settings.enabled) {
    return { ok: false, reason: 'disabled', error: '采集已暂停' };
  }
  if (isDomainBlocked(targetUrl, settings.blockedDomains)) {
    return { ok: false, reason: 'blocked_domain', error: '当前域名受隐私防火墙保护' };
  }

  const domSel = window.getSelection();
  const rawSelected =
    typeof selectionOverride === 'string' && selectionOverride.trim().length > 0
      ? selectionOverride.trim()
      : (domSel?.toString() || '').trim();
  if (!rawSelected) {
    return { ok: false, reason: 'empty_selection', error: '当前页面没有选中的文本' };
  }

  const cleanedText = redactInlineSecrets(rawSelected).slice(0, MAX_ACTIVE_CLIP_CHARS);
  const exHash = stableShortHash(`active_selection:${cleanedText}`);
  const reclipEpoch = revokedClipEpochs.get(exHash) || 0;
  const event = buildActiveClipEvent({
    url: targetUrl,
    title: (document.title || targetUrl).trim().slice(0, 180),
    sessionKey,
    text: rawSelected,
    contextSnippet: getSelectionContextSnippet(domSel),
    note,
    dwellMs: tracker.getDwellMs(),
    scrollDepth: tracker.getScrollDepth(),
    privacyTier: settings.clipPrivacyTier || 'auto',
    reclipEpoch,
  });

  selectionCount += 1;
  if (!excerpts.some((e) => e.text === cleanedText)) {
    excerpts.push({
      text: cleanedText,
      kind: 'selection',
      captured_at: event.t_start,
      context: event.content.excerpts?.[0]?.context,
    });
    if (excerpts.length > 20) {
      excerpts = excerpts.slice(-20);
    }
  }

  try {
    const resp = await chrome.runtime.sendMessage({ type: 'INGEST_EVENT', event });
    const ok = Boolean(resp?.ok || resp?.spooled);
    if (ok) {
      showClipToast({
        sourceId: event.provenance.source_id,
        spooled: Boolean(resp?.spooled),
        activeHubUrl: typeof resp?.activeHubUrl === 'string' ? resp.activeHubUrl : undefined,
        exHash,
        clippedText: cleanedText,
      });
    }
    return {
      ok,
      spooled: Boolean(resp?.spooled),
      sourceId: event.provenance.source_id,
      eventId: typeof resp?.eventId === 'string' ? resp.eventId : undefined,
      status: typeof resp?.status === 'string' ? resp.status : undefined,
      activeHubUrl: typeof resp?.activeHubUrl === 'string' ? resp.activeHubUrl : undefined,
      textPreview: cleanedText.slice(0, 120),
      reason: typeof resp?.reason === 'string' ? resp.reason : undefined,
    };
  } catch {
    return { ok: false, error: '与扩展后台通信失败' };
  }
}

function captureExcerpt(rawText: string, kind: 'selection' | 'copy'): void {
  if (incognito || !settings || !settings.enabled) return;
  if (isDomainBlocked(currentUrl, settings.blockedDomains)) return;

  const cleaned = redactInlineSecrets(rawText.replace(/\s+/g, ' ').trim());
  if (cleaned.length < 18 || cleaned.length > 2000) return;
  if (excerpts.some((e) => e.text === cleaned)) return;

  if (kind === 'selection') selectionCount += 1;
  if (kind === 'copy') copyCount += 1;

  const excerpt: Excerpt = {
    text: cleaned,
    kind,
    captured_at: Date.now(),
    context: getSelectionContextSnippet(window.getSelection()),
  };
  excerpts.push(excerpt);
  if (excerpts.length > 20) {
    excerpts = excerpts.slice(-20);
  }

  // If the full page has already been captured, emit an append-only `excerpt` event so it is
  // never dropped by Hub's immutable `(source, connector, source_id)` deduplication!
  if (captured) {
    const exEvent = buildExcerptEvent({
      url: currentUrl,
      title: (document.title || currentUrl).trim().slice(0, 180),
      sessionKey,
      excerpt,
      dwellMs: tracker.getDwellMs(),
      scrollDepth: tracker.getScrollDepth(),
      attention: tracker.computeAttention(Date.now(), true),
    });
    void chrome.runtime.sendMessage({ type: 'INGEST_EVENT', event: exEvent }).catch(() => {});
    return;
  }

  // Excerpt or copy before dwell threshold: strong intent signal -> capture page if dwell >= 3s
  if (tracker.getDwellMs() >= 3_000) {
    void emitPageEvent({ force: true });
  }
}

async function emitPageEvent(opts: {
  force?: boolean;
  pinned?: boolean;
  note?: string;
  allowUpgrade?: boolean;
  syncOnly?: boolean;
} = {}): Promise<{
  ok: boolean;
  spooled?: boolean;
  wordCount?: number;
  extractor?: string;
  format?: ContentFormat;
  reason?: string;
}> {
  const { force = false, pinned = false, note, allowUpgrade = false, syncOnly = false } = opts;
  if (incognito || !settings || !settings.enabled) {
    lastSkipReason = incognito ? 'incognito' : 'disabled';
    return { ok: false, reason: lastSkipReason };
  }
  // Never extract current document under a stale URL after an already-completed SPA navigation
  if (
    window.location.href &&
    window.location.href !== currentUrl &&
    !isSameDocumentAnchorOnlyChange(currentUrl, window.location.href)
  ) {
    lastSkipReason = 'url_mismatch';
    return { ok: false, reason: lastSkipReason };
  }
  if (inFlightSession === sessionKey && !pinned) {
    return { ok: false, reason: 'in_flight' };
  }
  if (isDomainBlocked(currentUrl, settings.blockedDomains)) {
    lastSkipReason = 'blocked_domain';
    return { ok: false, reason: lastSkipReason };
  }

  const dwellMs = tracker.getDwellMs();
  if (!force && !pinned && dwellMs < settings.minDwellMs && excerpts.length === 0) {
    lastSkipReason = 'dwell_below_threshold';
    return { ok: false, reason: lastSkipReason };
  }

  if (captured && !pinned && allowUpgrade) {
    if (capturedCharCount >= SPA_SETTLEMENT_CHAR_TARGET || upgradeAttempts >= MAX_UPGRADE_ATTEMPTS) {
      settlementWatcher?.disconnect();
      return { ok: false, reason: 'already_captured' };
    }
    upgradeAttempts += 1;
  } else if (captured && !pinned && !force) {
    return { ok: false, reason: 'already_captured' };
  }

  const captureUrl = currentUrl;
  const captureSession = sessionKey;
  inFlightSession = captureSession;
  try {
    const article = syncOnly
      ? extractPageArticle(document, captureUrl)
      : await extractPageArticleAsync(document, captureUrl, {
          blockedDomains: settings.blockedDomains,
        });

    // Guard against route change occurring while async extraction (e.g. native Markdown fetch) was in flight
    if (
      !syncOnly &&
      (captureSession !== sessionKey ||
        captureUrl !== currentUrl ||
        (window.location.href &&
          window.location.href !== captureUrl &&
          !isSameDocumentAnchorOnlyChange(captureUrl, window.location.href)))
    ) {
      lastSkipReason = 'url_mismatch';
      return { ok: false, reason: lastSkipReason };
    }

    lastExtractor = article.extractor;
    lastFormat = article.format;
    lastWordCount = article.wordCount;
    if (article.markdown.length < 40 && excerpts.length === 0 && !note) {
      lastSkipReason = 'content_too_short';
      return {
        ok: false,
        reason: lastSkipReason,
        wordCount: article.wordCount,
        extractor: article.extractor,
        format: article.format,
      };
    }

    if (captured && !pinned && allowUpgrade) {
      const shouldUpgrade = shouldEmitMarkdownUpgrade({
        captured,
        capturedCharCount,
        capturedHash,
        capturedExtractor,
        nextMarkdown: article.markdown,
        nextExtractor: article.extractor,
      });
      if (!shouldUpgrade) {
        if (upgradeAttempts >= MAX_UPGRADE_ATTEMPTS) settlementWatcher?.disconnect();
        return { ok: false, reason: 'already_captured' };
      }
    }

    const normUrl = canonicalizeUrl(captureUrl);
    const bounds = tracker.getBounds();
    const hasExcerpts = excerpts.length > 0;
    const cleanNote = note ? redactInlineSecrets(note.trim()).slice(0, 1000) : undefined;
    const sourceId = pinned && captured
      ? `${normUrl}#${captureSession}#pin-${Date.now().toString(36)}`
      : `${normUrl}#${captureSession}`;

    const bodyMarkdown = cleanNote
      ? `[用户批注] ${cleanNote}\n\n${article.markdown}`
      : article.markdown;

    const event: BrowserRawEvent = {
      source: 'browser',
      kind: pinned ? 'page_pin' : 'page_read',
      t_start: bounds.tStart,
      t_end: bounds.tEnd,
      actor: 'self',
      attention: pinned ? 1.0 : tracker.computeAttention(Date.now(), hasExcerpts),
      content: {
        title: article.title,
        url: normUrl,
        url_norm: normUrl,
        text: bodyMarkdown,
        format: article.format,
        summary: cleanNote || article.summary,
        author: article.author,
        site: article.site,
        note: cleanNote,
        excerpts: hasExcerpts ? [...excerpts] : undefined,
      },
      context: {
        dwell_ms: Math.round(dwellMs),
        scroll_depth: tracker.getScrollDepth(),
        curation_tier: pinned ? 'pinned' : hasExcerpts ? 'auto_curated' : 'raw',
        format: article.format,
        extractor: article.extractor,
        word_count: article.wordCount,
        ...(article.markdownSourceUrl ? { markdown_source_url: article.markdownSourceUrl } : {}),
        interactions: {
          selection_count: selectionCount,
          copy_count: copyCount,
          highlight_count: excerpts.length,
        },
      },
      provenance: {
        connector: 'browser-mv3',
        source_id: sourceId,
        locator: normUrl,
      },
    };

    const resp = await chrome.runtime.sendMessage({ type: 'INGEST_EVENT', event });
    const ok = Boolean(resp?.ok || resp?.spooled);
    if (ok && captureSession === sessionKey) {
      captured = true;
      capturedCharCount = Math.max(capturedCharCount, article.markdown.length);
      capturedHash = stableShortHash(article.markdown);
      capturedExtractor = article.extractor;
      lastSkipReason = undefined;
      if (capturedCharCount >= SPA_SETTLEMENT_CHAR_TARGET) {
        settlementWatcher?.disconnect();
      }
    }
    return {
      ok,
      spooled: Boolean(resp?.spooled),
      wordCount: article.wordCount,
      extractor: article.extractor,
      format: article.format,
    };
  } catch {
    return { ok: false, reason: 'runtime_send_failed' };
  } finally {
    if (inFlightSession === captureSession) {
      inFlightSession = null;
    }
  }
}

// ---------------- Shadow-DOM Promnesia Contextual Sidebar ----------------
function removeSidebar(): void {
  document.getElementById(SIDEBAR_HOST_ID)?.remove();
}

function sourceLabel(src?: string): string {
  const map: Record<string, string> = {
    ai_chat: 'AI 对话',
    clipboard: '剪贴板',
    voice: '录音',
    browser: '浏览器',
    window: '窗口',
    vault: 'Vault',
    notes: '笔记',
    calendar: '日程',
  };
  if (src && map[src]) return map[src];
  if (src?.startsWith('im.')) return '聊天消息';
  if (src?.startsWith('notes.')) return '笔记';
  return src || 'context';
}

function mountSidebar(items: RelatedItem[], hubUrl: string): void {
  removeSidebar();
  if (!items.length) return;

  const host = document.createElement('div');
  host.id = SIDEBAR_HOST_ID;
  host.style.position = 'fixed';
  host.style.right = '16px';
  host.style.bottom = '16px';
  host.style.zIndex = '2147483640';
  document.documentElement.appendChild(host);

  const shadow = host.attachShadow({ mode: 'open' });
  const base = hubUrl.replace(/\/$/, '');
  const style = document.createElement('style');
  style.textContent = `
    .wrap { display: flex; flex-direction: column; align-items: flex-end; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }
    .pill {
      background: #141413;
      color: #faf9f6;
      border: 1px solid rgba(255,255,255,0.16);
      border-radius: 999px;
      padding: 7px 13px;
      font-size: 12px;
      font-weight: 600;
      cursor: pointer;
      box-shadow: 0 6px 20px rgba(0,0,0,0.22);
      display: inline-flex;
      align-items: center;
      gap: 6px;
    }
    .dot { width: 7px; height: 7px; border-radius: 50%; background: #22c55e; display: inline-block; }
    .drawer {
      margin-bottom: 8px;
      width: 340px;
      max-height: 430px;
      overflow-y: auto;
      background: #ffffff;
      color: #18181b;
      border: 1px solid #e4e4e7;
      border-radius: 12px;
      padding: 12px 14px;
      box-shadow: 0 14px 36px rgba(0,0,0,0.16);
      display: none;
    }
    .drawer.open { display: block; }
    .hdr { display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px; }
    .hdr strong { font-size: 13px; }
    .hdr-actions { display: flex; gap: 10px; align-items: center; }
    .close { background: none; border: none; color: #71717a; cursor: pointer; font-size: 14px; padding: 0 2px; }
    .card { border-top: 1px solid #f0f0f2; padding: 8px 0; font-size: 12px; }
    .meta { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
    .badge { display: inline-block; background: #eff6ff; color: #1d4ed8; border-radius: 4px; padding: 1px 6px; font-size: 10px; font-weight: 600; }
    .proj { display: inline-block; background: #f4f4f5; color: #52525b; border-radius: 4px; padding: 1px 6px; font-size: 10px; }
    a { color: #18181b; text-decoration: none; font-weight: 600; }
    a:hover { color: #2563eb; text-decoration: underline; }
    .snip { color: #52525b; margin-top: 4px; line-height: 1.45; }
  `;

  const wrap = document.createElement('div');
  wrap.className = 'wrap';

  const drawer = document.createElement('div');
  drawer.className = 'drawer';
  const hdr = document.createElement('div');
  hdr.className = 'hdr';
  const hTitle = document.createElement('strong');
  hTitle.textContent = 'Raw Memory · 跨渠道关联';
  const hdrActions = document.createElement('div');
  hdrActions.className = 'hdr-actions';
  const wbLink = document.createElement('a');
  wbLink.href = base;
  wbLink.target = '_blank';
  wbLink.rel = 'noopener noreferrer';
  wbLink.textContent = '工作台 ↗';
  wbLink.style.fontSize = '11px';
  wbLink.style.color = '#2563eb';
  const closeBtn = document.createElement('button');
  closeBtn.className = 'close';
  closeBtn.textContent = '×';
  closeBtn.title = '隐藏侧边栏';
  closeBtn.addEventListener('click', () => removeSidebar());
  hdrActions.append(wbLink, closeBtn);
  hdr.append(hTitle, hdrActions);
  drawer.appendChild(hdr);

  for (const item of items.slice(0, 8)) {
    const card = document.createElement('div');
    card.className = 'card';
    const meta = document.createElement('div');
    meta.className = 'meta';
    const badge = document.createElement('span');
    badge.className = 'badge';
    badge.textContent = sourceLabel(item.source || item.kind);
    meta.appendChild(badge);
    if (item.project) {
      const proj = document.createElement('span');
      proj.className = 'proj';
      proj.textContent = item.project;
      meta.appendChild(proj);
    }
    const link = document.createElement('a');
    link.href = item.episode_id
      ? `${base}/#/episodes/${encodeURIComponent(item.episode_id)}`
      : base;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    link.textContent = (item.title || item.id).slice(0, 72);
    meta.appendChild(link);
    card.appendChild(meta);
    if (item.snippet) {
      const snip = document.createElement('div');
      snip.className = 'snip';
      snip.textContent = item.snippet.slice(0, 140);
      card.appendChild(snip);
    }
    drawer.appendChild(card);
  }

  const pill = document.createElement('button');
  pill.className = 'pill';
  const dot = document.createElement('span');
  dot.className = 'dot';
  const label = document.createElement('span');
  label.textContent = `Raw Memory · ${items.length} 条关联`;
  pill.append(dot, label);
  pill.addEventListener('click', () => drawer.classList.toggle('open'));

  wrap.append(drawer, pill);
  shadow.append(style, wrap);
}

async function refreshSidebarForCurrentUrl(): Promise<void> {
  relatedItems = [];
  if (incognito || !settings || !settings.sidebarEnabled || isDomainBlocked(currentUrl, settings.blockedDomains)) {
    removeSidebar();
    return;
  }
  const rel = await chrome.runtime
    .sendMessage({ type: 'GET_RELATED', url: currentUrl })
    .catch(() => null);
  if (rel?.items?.length) {
    relatedItems = rel.items as RelatedItem[];
    mountSidebar(relatedItems, settings.hubUrl);
  } else {
    removeSidebar();
  }
}

function reportActiveTabPresence(opts?: { isUserCopy?: boolean }): void {
  if (incognito || !settings || !settings.enabled) return;
  if (document.visibilityState !== 'visible' || !lastWindowFocused) return;
  const targetUrl = window.location.href;
  if (!targetUrl || isDomainBlocked(targetUrl, settings.blockedDomains)) return;
  void chrome.runtime
    .sendMessage({
      type: 'REPORT_ACTIVE_TAB',
      isUserCopy: Boolean(opts?.isUserCopy),
    })
    .catch(() => {});
}

function handleRouteChange(nextUrl: string, flushCurrent = true): void {
  if (!nextUrl || isSameDocumentAnchorOnlyChange(currentUrl, nextUrl)) return;
  settlementWatcher?.clearTimers();
  if (selectionTimer !== null) {
    window.clearTimeout(selectionTimer);
    selectionTimer = null;
  }
  if (
    flushCurrent &&
    window.location.href === currentUrl &&
    (!captured || capturedCharCount < SPA_SETTLEMENT_CHAR_TARGET)
  ) {
    void emitPageEvent({ force: false, allowUpgrade: captured, syncOnly: true });
  }
  currentUrl = nextUrl;
  sessionKey = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
  captured = false;
  capturedCharCount = 0;
  capturedHash = '';
  capturedExtractor = undefined;
  upgradeAttempts = 0;
  lastExtractor = undefined;
  lastFormat = undefined;
  lastWordCount = undefined;
  lastSkipReason = undefined;
  excerpts = [];
  selectionCount = 0;
  copyCount = 0;
  lastSelectionText = '';
  revokedClipEpochs.clear();
  removeClipToast();
  tracker = new EffectiveDwellTracker({
    pageVisible: document.visibilityState === 'visible',
    windowFocused: lastWindowFocused,
    userActive: lastUserActive,
  });
  removeSidebar();
  installHydrationObserver();
  void refreshSidebarForCurrentUrl();
  reportActiveTabPresence();
}

function resolveNextHistoryUrl(urlArg: string | URL | null | undefined): string {
  if (!urlArg) return window.location.href;
  try {
    return new URL(String(urlArg), window.location.href).href;
  } catch {
    return window.location.href;
  }
}

function installSpaHooks(): void {
  const origPush = history.pushState.bind(history);
  const origReplace = history.replaceState.bind(history);
  history.pushState = (...args: Parameters<History['pushState']>) => {
    const nextHref = resolveNextHistoryUrl(args[2]);
    // Capture outgoing SPA page BEFORE mutating URL / DOM state
    if (
      !isSameDocumentAnchorOnlyChange(currentUrl, nextHref) &&
      (!captured || capturedCharCount < SPA_SETTLEMENT_CHAR_TARGET)
    ) {
      void emitPageEvent({ force: false, allowUpgrade: captured, syncOnly: true });
    }
    origPush(...args);
    handleRouteChange(window.location.href, false);
  };
  history.replaceState = (...args: Parameters<History['replaceState']>) => {
    const nextHref = resolveNextHistoryUrl(args[2]);
    if (
      !isSameDocumentAnchorOnlyChange(currentUrl, nextHref) &&
      (!captured || capturedCharCount < SPA_SETTLEMENT_CHAR_TARGET)
    ) {
      void emitPageEvent({ force: false, allowUpgrade: captured, syncOnly: true });
    }
    origReplace(...args);
    handleRouteChange(window.location.href, false);
  };
  // On popstate/hashchange/Navigation API, window.location & DOM have already transitioned to the new route
  window.addEventListener('popstate', () => handleRouteChange(window.location.href, false));
  window.addEventListener('hashchange', () => handleRouteChange(window.location.href, false));
  const navApi = (window as unknown as {
    navigation?: { addEventListener?: (type: string, listener: () => void) => void };
  }).navigation;
  if (navApi && typeof navApi.addEventListener === 'function') {
    navApi.addEventListener('currententrychange', () => handleRouteChange(window.location.href, false));
  }
}

function installHydrationObserver(): void {
  if (typeof MutationObserver === 'undefined' || !document.body) return;
  settlementWatcher?.disconnect();
  settlementWatcher = new SpaSettlementWatcher({
    debounceMs: SPA_DEBOUNCE_MS,
    maxWaitMs: SPA_MAX_WAIT_MS,
    shouldSchedule: () =>
      Boolean(settings && settings.enabled && !incognito && tracker.getDwellMs() >= settings.minDwellMs),
    isComplete: () =>
      Boolean(
        (captured && capturedCharCount >= SPA_SETTLEMENT_CHAR_TARGET) ||
        upgradeAttempts >= MAX_UPGRADE_ATTEMPTS,
      ),
    onUrlChanged: (nextUrl) => handleRouteChange(nextUrl, false),
    onSettle: () => {
      if (!captured) {
        void emitPageEvent({ force: false });
      } else if (capturedCharCount < SPA_SETTLEMENT_CHAR_TARGET && upgradeAttempts < MAX_UPGRADE_ATTEMPTS) {
        void emitPageEvent({ force: false, allowUpgrade: true });
      }
    },
  });
  settlementWatcher.observe(document.body);
}

async function fetchConfigWithRetry(): Promise<{
  settings?: ExtensionSettings;
  incognito?: boolean;
  windowFocused?: boolean;
  userActive?: boolean;
} | null> {
  const delays = [0, 1000, 2500, 5000];
  for (const ms of delays) {
    if (ms > 0) {
      await new Promise((resolve) => window.setTimeout(resolve, ms));
    }
    const cfg = await chrome.runtime.sendMessage({ type: 'GET_CONFIG' }).catch(() => null);
    if (cfg?.settings) {
      return cfg;
    }
  }
  return null;
}

async function init(): Promise<void> {
  const cfg = await fetchConfigWithRetry();
  if (!cfg?.settings) return;
  incognito = Boolean(cfg.incognito);
  if (incognito) return;

  settings = cfg.settings as ExtensionSettings;
  lastWindowFocused = Boolean(cfg.windowFocused);
  lastUserActive = Boolean(cfg.userActive);
  if (!settings.enabled || isDomainBlocked(currentUrl, settings.blockedDomains)) return;

  tracker = new EffectiveDwellTracker({
    pageVisible: document.visibilityState === 'visible',
    windowFocused: lastWindowFocused,
    userActive: lastUserActive,
  });

  installSpaHooks();
  installHydrationObserver();

  document.addEventListener('visibilitychange', () => {
    tracker.update({ pageVisible: document.visibilityState === 'visible' });
    if (document.visibilityState === 'visible') {
      reportActiveTabPresence();
    } else if (!captured || capturedCharCount < SPA_SETTLEMENT_CHAR_TARGET) {
      void emitPageEvent({ force: false, allowUpgrade: captured });
    }
  });

  window.addEventListener('scroll', updateScrollDepth, { passive: true });
  updateScrollDepth();

  document.addEventListener('selectionchange', () => {
    if (selectionTimer !== null) window.clearTimeout(selectionTimer);
    selectionTimer = window.setTimeout(() => {
      const sel = window.getSelection()?.toString().trim() || '';
      if (sel && sel !== lastSelectionText && !containsInlineSecret(sel)) {
        lastSelectionText = sel;
        captureExcerpt(sel, 'selection');
      }
    }, 1200);
  });

  document.addEventListener('copy', (event) => {
    if (event.isTrusted) {
      reportActiveTabPresence({ isUserCopy: true });
    }
    const sel = window.getSelection()?.toString().trim() || '';
    if (sel && !containsInlineSecret(sel)) {
      captureExcerpt(sel, 'copy');
    }
  });

  window.addEventListener('pagehide', () => {
    if (!captured || capturedCharCount < SPA_SETTLEMENT_CHAR_TARGET) {
      void emitPageEvent({ force: false, allowUpgrade: captured, syncOnly: true });
    }
  });

  // Periodic dwell threshold + bounded SPA hydration upgrade check (every 3s)
  window.setInterval(() => {
    if (
      window.location.href !== currentUrl &&
      !isSameDocumentAnchorOnlyChange(currentUrl, window.location.href)
    ) {
      // Main-world SPA already switched URL/DOM; never attribute new DOM to old URL
      handleRouteChange(window.location.href, false);
      return;
    }
    if (settings && tracker.getDwellMs() >= settings.minDwellMs) {
      if (!captured) {
        void emitPageEvent({ force: false });
      } else if (capturedCharCount < SPA_SETTLEMENT_CHAR_TARGET && upgradeAttempts < MAX_UPGRADE_ATTEMPTS) {
        void emitPageEvent({ force: false, allowUpgrade: true });
      }
    }
  }, 3000);

  void refreshSidebarForCurrentUrl();
  if (document.visibilityState === 'visible') {
    reportActiveTabPresence();
  }
}

if (typeof chrome !== 'undefined' && chrome.runtime?.onMessage) {
  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (msg?.type === 'SIGNAL_STATE') {
      lastWindowFocused = Boolean(msg.windowFocused);
      lastUserActive = Boolean(msg.userActive);
      tracker.update({
        windowFocused: lastWindowFocused,
        userActive: lastUserActive,
      });
      sendResponse({ dwellMs: tracker.getDwellMs() });
      return true;
    }
    if (msg?.type === 'SPA_URL_CHANGED' && typeof msg.url === 'string') {
      handleRouteChange(msg.url, false);
      sendResponse({ ok: true });
      return true;
    }
    if (msg?.type === 'GET_PAGE_STATUS') {
      const selPreview = (window.getSelection()?.toString() || '').replace(/\s+/g, ' ').trim();
      const status: PageLiveStatus = {
        url: currentUrl,
        domain: extractDomain(currentUrl),
        dwellMs: Math.round(tracker.getDwellMs()),
        scrollDepth: tracker.getScrollDepth(),
        captured,
        excerptCount: excerpts.length,
        blocked: Boolean(incognito || (settings && isDomainBlocked(currentUrl, settings.blockedDomains))),
        relatedCount: relatedItems.length,
        hasSelection: selPreview.length > 0,
        selectionPreview: selPreview.slice(0, 120),
        lastExtractor,
        lastFormat,
        lastWordCount,
        lastSkipReason,
      };
      sendResponse(status);
      return true;
    }
    if (msg?.type === 'CLIP_SELECTION') {
      void clipActiveSelection(
        typeof msg.selectionText === 'string' ? msg.selectionText : undefined,
        typeof msg.note === 'string' ? msg.note : undefined,
      ).then((res) => sendResponse(res));
      return true;
    }
    if (msg?.type === 'CAPTURE_NOW') {
      void emitPageEvent({
        force: true,
        pinned: true,
        note: typeof msg.note === 'string' ? msg.note : undefined,
      }).then((res) => sendResponse(res));
      return true;
    }
    if (msg?.type === 'APPLY_BLIND_FILL') {
      const fields = (msg.fields && typeof msg.fields === 'object') ? (msg.fields as Record<string, unknown>) : {};
      const selMap = (msg.selectorMap && typeof msg.selectorMap === 'object') ? (msg.selectorMap as Record<string, string>) : {};
      const res = fillFieldsInDocument(document, fields, selMap);
      sendResponse(res);
      return true;
    }
    return false;
  });
}

if (typeof chrome !== 'undefined' && typeof chrome.runtime?.sendMessage === 'function') {
  void init();
}
