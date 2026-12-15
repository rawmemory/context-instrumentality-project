/**
 * URL privacy sanitizer & sensitive-domain blocklist.
 * Mirrors Context Hub v2 `anchors.py` + `privacy.py` rules EXACTLY so tracking parameters,
 * auth tokens, `www.` prefixes, scheme differences, and banking/password-manager sites
 * normalize identically between Browser MV3 extension and Raw Memory Hub.
 */

import type { ActiveTabReport } from './types';

const STRIP_PARAM_EXACT = new Set([
  'fbclid',
  'gclid',
  'dclid',
  'msclkid',
  'mc_cid',
  'mc_eid',
  'yclid',
  'spm',
  'spm_id_from',
  'vd_source',
  'from',
  'isappinstalled',
  'share_source',
  'ref',
  'ref_src',
  'ref_url',
  'token',
  'access_token',
  'refresh_token',
  'id_token',
  'auth',
  'auth_token',
  'oauth_token',
  'private_token',
  'client_secret',
  'authorization',
  'bearer',
  'jwt',
  'csrf_token',
  'xsrf_token',
  'nonce',
  'ticket',
  'code',
  'state',
  'session',
  'session_id',
  'sid',
  'jsessionid',
  'phpsessid',
  'sig',
  'signature',
  'key',
  'api_key',
  'apikey',
  'secret',
  'password',
  'passwd',
  'pwd',
  'x-amz-signature',
  'x-amz-credential',
  'x-amz-security-token',
  'x-goog-signature',
  'x-goog-credential',
]);

const SENSITIVE_PARAM_PATTERN =
  /^(?:x-amz-|x-goog-|oauth_)|(?:^|[_-])(?:token|secret|password|passwd|apikey|api_key|signature|credential|auth_key|access_key|private_key)$/i;

const DEFAULT_BLOCKED_DOMAINS = [
  'localhost',
  '127.0.0.1',
  '::1',
  'accounts.google.com',
  'login.microsoftonline.com',
  'login.live.com',
  'appleid.apple.com',
  'idmsa.apple.com',
  '1password.com',
  'bitwarden.com',
  'vault.bitwarden.com',
  'lastpass.com',
  'dashlane.com',
  'keepersecurity.com',
  'pass.proton.me',
  'paypal.com',
  'alipay.com',
  'tenpay.com',
  'chase.com',
  'bankofamerica.com',
  'icbc.com.cn',
  'cmbchina.com',
  'ccb.com',
  'abchina.com',
  'boc.cn',
];

const SECRET_RE =
  /(?:sk-(?:proj-|svcacct-|admin-|live-|test-|ant-)?[A-Za-z0-9_-]{20,}|(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{20,}|(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{25,}|github_pat_[A-Za-z0-9_]{25,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,}|lin_api_[A-Za-z0-9]{24,}|sbp_[A-Za-z0-9_-]{24,}|sb_secret_[A-Za-z0-9_-]{20,}|gsk_[A-Za-z0-9]{24,}|hf_[A-Za-z0-9]{24,}|pplx-[A-Za-z0-9]{24,}|xai-[A-Za-z0-9]{24,}|xox[baprs]-[A-Za-z0-9-]{20,}|-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----|eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,})/g;

const SECRET_TEST_RE =
  /(?:sk-(?:proj-|svcacct-|admin-|live-|test-|ant-)?[A-Za-z0-9_-]{20,}|(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{20,}|(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{25,}|github_pat_[A-Za-z0-9_]{25,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,}|lin_api_[A-Za-z0-9]{24,}|sbp_[A-Za-z0-9_-]{24,}|sb_secret_[A-Za-z0-9_-]{20,}|gsk_[A-Za-z0-9]{24,}|hf_[A-Za-z0-9]{24,}|pplx-[A-Za-z0-9]{24,}|xai-[A-Za-z0-9]{24,}|xox[baprs]-[A-Za-z0-9-]{20,}|-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----|eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,})/;

export function containsInlineSecret(text: string): boolean {
  return Boolean(text && SECRET_TEST_RE.test(text));
}

export function isSensitiveQueryParam(key: string, value: string): boolean {
  const kl = key.toLowerCase();
  if (kl.startsWith('utm_') || STRIP_PARAM_EXACT.has(kl) || SENSITIVE_PARAM_PATTERN.test(kl)) {
    return true;
  }
  return SECRET_TEST_RE.test(value);
}

export function extractDomain(rawUrl: string): string {
  try {
    const host = new URL(rawUrl).hostname.toLowerCase();
    return host.startsWith('www.') ? host.slice(4) : host;
  } catch {
    return '';
  }
}

export function canonicalizeUrl(rawUrl: string): string {
  const parsed = new URL(rawUrl.trim());
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
    return rawUrl.trim();
  }
  let host = parsed.hostname.toLowerCase();
  if (host.startsWith('www.')) {
    host = host.slice(4);
  }
  const kept: Array<[string, string]> = [];
  for (const [k, v] of parsed.searchParams.entries()) {
    if (!v || isSensitiveQueryParam(k, v)) {
      continue;
    }
    kept.push([k, v]);
  }
  kept.sort((a, b) => (a[0] === b[0] ? a[1].localeCompare(b[1]) : a[0].localeCompare(b[0])));
  const search = new URLSearchParams(kept).toString();
  let pathname = (parsed.pathname || '/').replace(/\/{2,}/g, '/');
  if (pathname.length > 1 && pathname.endsWith('/')) {
    pathname = pathname.slice(0, -1);
  }
  const port = parsed.port && parsed.port !== '80' && parsed.port !== '443' ? `:${parsed.port}` : '';
  return `https://${host}${port}${pathname}${search ? `?${search}` : ''}`;
}

function isNonGlobalIpHost(rawHost: string): boolean {
  const host = rawHost.toLowerCase().replace(/^\[|\]$/g, '').split('%')[0];
  if (!host) return true;
  const ipv4Match = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(host);
  if (ipv4Match) {
    const [a, b] = [Number(ipv4Match[1]), Number(ipv4Match[2])];
    if (a === 0 || a === 10 || a === 127) return true;
    if (a === 169 && b === 254) return true;
    if (a === 172 && b >= 16 && b <= 31) return true;
    if (a === 192 && b === 168) return true;
    if (a === 100 && b >= 64 && b <= 127) return true;
    if (a >= 224) return true;
    return false;
  }
  if (host.includes(':')) {
    if (host === '::' || host === '::1' || host === '0:0:0:0:0:0:0:1' || host === '0:0:0:0:0:0:0:0') {
      return true;
    }
    const mapped = /^::ffff:(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})$/.exec(host);
    if (mapped) {
      return isNonGlobalIpHost(mapped[1]);
    }
    if (/^(?:fc|fd)[0-9a-f]{2}:/.test(host)) return true; // Unique local fc00::/7
    if (/^fe[89ab][0-9a-f]:/.test(host)) return true; // Link-local fe80::/10
    if (/^ff[0-9a-f]{2}:/.test(host)) return true; // Multicast
  }
  return false;
}

export function isDomainBlocked(rawUrl: string, userBlocked: string[] = []): boolean {
  let parsed: URL;
  try {
    parsed = new URL(rawUrl);
  } catch {
    return true;
  }
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
    return true;
  }
  const host = parsed.hostname.toLowerCase().replace(/^\[|\]$/g, '');
  if (!host || host.endsWith('.local') || isNonGlobalIpHost(host)) {
    return true;
  }
  if (/(?:^|\.)(?:bank|ebank|onlinebanking|sso|oauth|auth|signin|login)\./.test(host)) {
    return true;
  }
  const combined = [...DEFAULT_BLOCKED_DOMAINS, ...userBlocked.map((d) => d.trim().toLowerCase())];
  for (const rule of combined) {
    if (!rule) continue;
    const cleanRule = rule.replace(/^\[|\]$/g, '');
    if (host === cleanRule || host.endsWith(`.${cleanRule}`)) {
      return true;
    }
  }
  return false;
}

export function redactInlineSecrets(text: string): string {
  return text.replace(SECRET_RE, '[REDACTED_SECRET]');
}

/**
 * Build a strictly sanitized Active Tab payload for `/api/v2/browser/active-tab` (REC-262).
 * Strips ALL query strings, fragments, userinfo, and inline secrets in paths/titles, and
 * drops blocked/sensitive/localhost/non-HTTP(S) URLs fail-closed.
 */
export function sanitizeActiveTabPayload(
  params: {
    url: string;
    title?: string;
    observedAtMs?: number;
  },
  userBlocked: string[] = [],
): ActiveTabReport | null {
  const rawUrl = String(params.url || '').trim();
  if (!rawUrl || isDomainBlocked(rawUrl, userBlocked)) {
    return null;
  }
  let parsed: URL;
  try {
    parsed = new URL(rawUrl);
  } catch {
    return null;
  }
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
    return null;
  }
  const host = parsed.hostname.toLowerCase();
  if (!host) {
    return null;
  }
  const port =
    parsed.port &&
    !((parsed.protocol === 'https:' && parsed.port === '443') || (parsed.protocol === 'http:' && parsed.port === '80'))
      ? `:${parsed.port}`
      : '';
  const origin = `${parsed.protocol}//${host}${port}`;
  const rawSegments = (parsed.pathname || '/').split('/').filter(Boolean);
  const safeSegments = rawSegments.map((seg) => (SECRET_TEST_RE.test(seg) ? '[REDACTED]' : seg));
  const safePath = safeSegments.length > 0 ? `/${safeSegments.join('/')}` : '/';
  const cleanTitle = redactInlineSecrets(String(params.title || '').trim()).slice(0, 200);
  const observedAtMs =
    typeof params.observedAtMs === 'number' && Number.isFinite(params.observedAtMs) && params.observedAtMs > 0
      ? Math.round(params.observedAtMs)
      : Date.now();
  return {
    origin,
    url: `${origin}${safePath}`,
    title: cleanTitle,
    observed_at_ms: observedAtMs,
  };
}

export function stableShortHash(input: string): string {
  // Deterministic 64-bit FNV-1a hex digest (browser-safe without subtleCrypto async overhead)
  let h1 = 0x811c9dc5;
  let h2 = 0x01000193;
  for (let i = 0; i < input.length; i++) {
    const ch = input.charCodeAt(i);
    h1 = Math.imul(h1 ^ ch, 0x01000193);
    h2 = Math.imul(h2 ^ (ch + i), 0x85ebca6b);
  }
  return `${(h1 >>> 0).toString(16).padStart(8, '0')}${(h2 >>> 0).toString(16).padStart(8, '0')}`;
}
