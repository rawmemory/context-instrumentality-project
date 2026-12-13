"""SSRF-hardened, privacy-gated public webpage article extractor for History-only browser visits (REC-246).

Design invariants:
  - Strictly public HTTPS ONLY (`https://`, standard port 443, zero embedded credentials, zero control/whitespace chars).
  - Fail-closed DNS & IP verification: every resolved address MUST be globally routable
    (blocking loopback, RFC1918, link-local/IMDS 169.254.169.254, CGNAT 100.64.0.0/10, multicast,
    reserved, unspecified, IPv4-mapped IPv6, 6to4, Teredo, and RFC 6052 NAT64 64:ff9b::/96).
  - DNS-rebinding (TOCTOU) prevention: pins the validated IP directly into the TLS socket while
    preserving SNI and hostname certificate verification (`server_hostname=host`).
  - Redirect hops are manually followed and re-validated against the full URL + DNS policy.
  - Sends zero cookies/Authorization headers, closes error sockets, enforces chunked Slowloris
    wall-clock deadline and hard byte cap.
  - Pure stdlib Python HTML5-aware stack parser (handles optional closing tags & `<svg><title>`)
    with UTF-8 / GB18030 / Big5 charset handling and inline secret redaction.
"""

from __future__ import annotations

import contextlib
import html
import http.client
import ipaddress
import json
import re
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from html.parser import HTMLParser
from typing import Any

from context_hub.privacy import EXTRA_SENSITIVE_URL_QUERY_KEYS, SENSITIVE_URL_KEY_RE, detect_secrets

_MAX_EXTRACTED_CHARS = 40_000
_DEFAULT_MAX_BYTES = 1_500_000
_DEFAULT_TIMEOUT_S = 6.0
_DEFAULT_MAX_REDIRECTS = 3
_READ_CHUNK_BYTES = 16_384

_SENSITIVE_QUERY_KEYS = frozenset(
    {
        *EXTRA_SENSITIVE_URL_QUERY_KEYS,
        "token",
        "access_token",
        "id_token",
        "refresh_token",
        "auth",
        "auth_token",
        "sig",
        "signature",
        "secret",
        "client_secret",
        "key",
        "api_key",
        "apikey",
        "private_token",
        "session",
        "session_id",
        "sid",
        "ticket",
        "code",
        "password",
        "pwd",
        "invite",
        "share_token",
        "credential",
        "jwt",
        "bearer",
        "x-amz-signature",
        "x-amz-credential",
        "x-amz-security-token",
        "x-goog-signature",
    }
)
_PRIVATE_HOST_SUFFIXES = (".local", ".localhost", ".internal", ".lan", ".home", ".corp", ".intranet", ".arpa")
_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")
_NAT64_WK_NET = ipaddress.ip_network("64:ff9b::/96")
_NAT64_LOCAL_NET = ipaddress.ip_network("64:ff9b:1::/48")

_INLINE_SECRET_RES = (
    re.compile(r"\bsk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{24,}\b", re.IGNORECASE),
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]{10,4000}?-----END [A-Z0-9 ]*PRIVATE KEY-----"),
)

_SKIP_TAGS = frozenset(
    {
        "script",
        "style",
        "noscript",
        "template",
        "svg",
        "iframe",
        "canvas",
        "audio",
        "video",
        "object",
        "embed",
        "form",
        "button",
        "input",
        "select",
        "textarea",
        "option",
        "dialog",
        "menu",
        "head",
    }
)
_VOID_TAGS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)
_AUTO_CLOSE_SAME_TAGS = frozenset({"p", "li", "option", "dt", "dd", "tr", "td", "th"})
_BLOCK_CLOSES_P = frozenset(
    {
        "address",
        "article",
        "aside",
        "blockquote",
        "div",
        "dl",
        "fieldset",
        "footer",
        "form",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "main",
        "nav",
        "ol",
        "p",
        "pre",
        "section",
        "table",
        "ul",
    }
)
_BOILERPLATE_TAGS = frozenset({"nav", "footer", "aside"})
_PRIMARY_IDS = frozenset({"js_content", "main-content", "article-content", "post-content", "entry-content"})
_PRIMARY_CLASS_TOKENS = frozenset(
    {
        "rich_media_content",
        "markdown-body",
        "richcontent-inner",
        "post-richtext",
        "notion-page-content",
        "docx-editor-container",
        "article-content",
        "post-content",
        "entry-content",
    }
)
_ALLOWED_CONTENT_TYPES = frozenset({"text/html", "application/xhtml+xml", "text/plain", "text/markdown"})
_CHARSET_HEADER_RE = re.compile(r"charset\s*=\s*['\"]?([A-Za-z0-9._-]+)", re.IGNORECASE)
_META_CHARSET_RE = re.compile(
    rb"<meta[^>]+charset\s*=\s*['\"]?\s*([A-Za-z0-9._-]+)",
    re.IGNORECASE,
)


def redact_inline_secrets(text: str) -> str:
    out = text
    for pat in _INLINE_SECRET_RES:
        out = pat.sub("[REDACTED_SECRET]", out)
    return out


def _is_ip_globally_routable(raw_ip: str) -> bool:
    try:
        ip = ipaddress.ip_address(raw_ip.split("%", 1)[0])
    except ValueError:
        return False

    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return _is_ip_globally_routable(str(ip.ipv4_mapped))
        if ip.sixtofour is not None:
            return _is_ip_globally_routable(str(ip.sixtofour))
        if ip.teredo is not None:
            srv, cli = ip.teredo
            return _is_ip_globally_routable(str(srv)) and _is_ip_globally_routable(str(cli))
        if ip in _NAT64_LOCAL_NET:
            return False
        if ip in _NAT64_WK_NET:
            embedded_v4 = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
            return _is_ip_globally_routable(str(embedded_v4))

    if isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT_NET:
        return False
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    ):
        return False
    return bool(ip.is_global)


def _default_dns_resolver(host: str) -> list[str]:
    infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    ips: list[str] = []
    for info in infos:
        sockaddr = info[4]
        if sockaddr and isinstance(sockaddr[0], str) and sockaddr[0] not in ips:
            ips.append(sockaddr[0])
    return ips


def _validate_and_resolve_public_url(
    url: str,
    *,
    blocked_domains: list[str] | tuple[str, ...] | set[str] | None = None,
    local_only_domains: list[str] | tuple[str, ...] | set[str] | None = None,
    sensitive_substrings: tuple[str, ...] = (),
    noise_hosts: frozenset[str] = frozenset(),
    noise_host_prefixes: tuple[str, ...] = (),
    noise_path_markers: tuple[str, ...] = (),
    dns_resolver: Callable[[str], list[str]] | None = None,
) -> tuple[bool, str, list[str]]:
    raw = (url or "").strip()
    if not raw or len(raw) > 2048:
        return False, "invalid_url", []
    if any(ord(c) <= 0x20 or ord(c) == 0x7F for c in raw):
        return False, "control_or_whitespace_in_url", []
    try:
        parsed = urllib.parse.urlparse(raw)
    except ValueError:
        return False, "parse_error", []

    if parsed.scheme.lower() != "https":
        return False, "https_only", []
    if parsed.username or parsed.password:
        return False, "credentials_forbidden", []
    try:
        port = parsed.port
    except ValueError:
        return False, "invalid_port", []
    if port not in (None, 443):
        return False, "non_standard_port", []

    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host or "." not in host or len(host) > 253:
        return False, "non_public_host", []
    if any(not lbl or len(lbl) > 63 for lbl in host.split(".")):
        return False, "invalid_host_label", []
    if host in noise_hosts or any(host.endswith(sfx) for sfx in _PRIVATE_HOST_SUFFIXES):
        return False, "private_or_noise_host", []
    if any(host.startswith(pref) for pref in noise_host_prefixes):
        return False, "auth_host", []

    try:
        ipaddress.ip_address(host)
        return False, "ip_literal_forbidden", []
    except ValueError:
        pass

    low_url = raw.lower()
    path = (parsed.path or "").lower()
    if any(marker in path for marker in noise_path_markers):
        return False, "auth_or_noise_path", []
    if any(sub in low_url for sub in sensitive_substrings):
        return False, "sensitive_domain", []

    def _matches_domain(domain_list: list[str] | tuple[str, ...] | set[str] | None) -> bool:
        for d in domain_list or ():
            clean = str(d).strip().lower().lstrip(".")
            if clean and (host == clean or host.endswith(f".{clean}")):
                return True
        return False

    if _matches_domain(blocked_domains):
        return False, "blocked_domain", []
    if _matches_domain(local_only_domains):
        return False, "local_only_domain", []

    for qk, qv in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True):
        kl = qk.strip().lower()
        if kl in _SENSITIVE_QUERY_KEYS or SENSITIVE_URL_KEY_RE.search(kl):
            return False, "sensitive_query_param", []
        if qv and detect_secrets(qv):
            return False, "secret_in_query_value", []

    resolver = dns_resolver or _default_dns_resolver
    try:
        ips = resolver(host)
    except (OSError, UnicodeError):
        return False, "dns_failed", []
    if not ips:
        return False, "dns_empty", []
    if not all(_is_ip_globally_routable(ip) for ip in ips):
        return False, "non_global_ip", []

    return True, "ok", list(ips)


def validate_public_fetch_url(
    url: str,
    *,
    blocked_domains: list[str] | tuple[str, ...] | set[str] | None = None,
    local_only_domains: list[str] | tuple[str, ...] | set[str] | None = None,
    sensitive_substrings: tuple[str, ...] = (),
    noise_hosts: frozenset[str] = frozenset(),
    noise_host_prefixes: tuple[str, ...] = (),
    noise_path_markers: tuple[str, ...] = (),
    dns_resolver: Callable[[str], list[str]] | None = None,
) -> tuple[bool, str]:
    """Verify URL is strictly public HTTPS, privacy-allowed, and resolves only to global IPs."""
    ok, reason, _ = _validate_and_resolve_public_url(
        url,
        blocked_domains=blocked_domains,
        local_only_domains=local_only_domains,
        sensitive_substrings=sensitive_substrings,
        noise_hosts=noise_hosts,
        noise_host_prefixes=noise_host_prefixes,
        noise_path_markers=noise_path_markers,
        dns_resolver=dns_resolver,
    )
    return ok, reason


def decode_html_bytes(raw_bytes: bytes, content_type: str = "") -> str:
    """Decode HTML bytes honoring Content-Type, <meta charset>, UTF-8, and GB18030 without mojibake."""
    if not raw_bytes:
        return ""
    candidates: list[str] = []

    def _add_enc(raw_enc: str) -> None:
        norm = raw_enc.strip().lower().replace("_", "-")
        if not norm:
            return
        if norm in {"gb2312", "gbk", "cp936", "x-gbk"}:
            norm = "gb18030"
        elif norm in {"utf8"}:
            norm = "utf-8"
        if norm not in candidates:
            candidates.append(norm)

    hm = _CHARSET_HEADER_RE.search(content_type or "")
    if hm:
        _add_enc(hm.group(1))
    mm = _META_CHARSET_RE.search(raw_bytes[:4096])
    if mm:
        with contextlib.suppress(UnicodeDecodeError):
            _add_enc(mm.group(1).decode("ascii"))
    for fallback in ("utf-8-sig", "gb18030", "big5"):
        _add_enc(fallback)

    for enc in candidates:
        try:
            return raw_bytes.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw_bytes.decode("utf-8", errors="replace")


def _count_words(text: str) -> int:
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    latin = len(re.findall(r"[A-Za-z0-9_]+", re.sub(r"[\u4e00-\u9fff]+", " ", text)))
    return cjk + latin


def _normalize_lines(chunks: list[str]) -> str:
    raw = html.unescape("".join(chunks)).replace("\r\n", "\n").replace("\r", "\n")
    out: list[str] = []
    for ln in raw.splitlines():
        clean = re.sub(r"[ \t]+", " ", ln).strip()
        if not clean:
            if out and out[-1] != "":
                out.append("")
            continue
        if out and out[-1] == clean and len(clean) < 80:
            continue
        out.append(clean)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


class _PublicArticleHTMLParser(HTMLParser):
    """Stdlib HTML5-aware stack parser extracting primary content, cleaned body, meta, and JSON-LD."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.title_chunks: list[str] = []
        self.h1_chunks: list[str] = []
        self.meta: dict[str, str] = {}
        self.json_ld_raw: list[str] = []
        self.primary_chunks: list[str] = []
        self.body_chunks: list[str] = []

        # Stack of (tag_name, mode) where mode in {"skip", "boilerplate", "primary", None}
        self._stack: list[tuple[str, str | None]] = []
        self._skip_count = 0
        self._boilerplate_count = 0
        self._primary_count = 0
        self._in_title = False
        self._title_done = False
        self._in_h1 = False
        self._in_body = False
        self._in_json_ld = False
        self._json_ld_buf: list[str] = []

    @staticmethod
    def _is_hidden_attrs(attrs: dict[str, str]) -> bool:
        if "hidden" in attrs:
            return True
        if attrs.get("aria-hidden", "").strip().lower() == "true":
            return True
        style = attrs.get("style", "").lower()
        return bool(style and (re.search(r"display\s*:\s*none", style) or re.search(r"visibility\s*:\s*hidden", style)))

    @staticmethod
    def _is_primary_container(tag: str, attrs: dict[str, str]) -> bool:
        if tag in {"article", "main"}:
            return True
        if attrs.get("role", "").strip().lower() == "main":
            return True
        if attrs.get("itemprop", "").strip().lower() == "articlebody":
            return True
        if attrs.get("id", "").strip().lower() in _PRIMARY_IDS:
            return True
        classes = {c.strip().lower() for c in attrs.get("class", "").split() if c.strip()}
        return bool(classes & _PRIMARY_CLASS_TOKENS)

    def _push(self, tag: str, mode: str | None) -> None:
        self._stack.append((tag, mode))
        if mode == "skip":
            self._skip_count += 1
        elif mode == "boilerplate":
            self._boilerplate_count += 1
        elif mode == "primary":
            self._primary_count += 1

    def _pop_one(self) -> tuple[str, str | None] | None:
        if not self._stack:
            return None
        tag, mode = self._stack.pop()
        if mode == "skip":
            self._skip_count = max(0, self._skip_count - 1)
        elif mode == "boilerplate":
            self._boilerplate_count = max(0, self._boilerplate_count - 1)
        elif mode == "primary":
            self._primary_count = max(0, self._primary_count - 1)
        return tag, mode

    def _pop_to_tag(self, target: str) -> bool:
        for idx in range(len(self._stack) - 1, -1, -1):
            if self._stack[idx][0] == target:
                while len(self._stack) > idx:
                    self._pop_one()
                return True
        return False

    def handle_starttag(self, tag: str, raw_attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attrs = {k.lower(): (v or "") for k, v in raw_attrs}

        if t == "meta":
            key = (attrs.get("property") or attrs.get("name") or "").strip().lower()
            val = attrs.get("content", "").strip()
            if key and val and key not in self.meta:
                self.meta[key] = html.unescape(val)
            return

        # HTML5 implicit close rules so unclosed <head>, <p>, <li>, <option> never trap stack depth
        if t == "body":
            self._pop_to_tag("head")
            self._in_title = False
            self._in_body = True
            self._push("body", None)
            return
        if (t in _AUTO_CLOSE_SAME_TAGS and self._stack and self._stack[-1][0] == t) or (
            t in _BLOCK_CLOSES_P and self._stack and self._stack[-1][0] == "p"
        ):
            self._pop_one()

        if t in _VOID_TAGS:
            if t == "br" and self._skip_count == 0 and self._boilerplate_count == 0:
                self._emit("\n")
            return

        if t == "title":
            # Only capture document <head><title>, NEVER <svg><title> or <template><title>
            inside_non_head_skip = any(
                m == "skip" and tg != "head" for tg, m in self._stack
            )
            if not inside_non_head_skip and not self._title_done:
                self._in_title = True
            self._push("title", None)
            return

        if t == "script":
            if attrs.get("type", "").strip().lower().startswith("application/ld+json"):
                self._in_json_ld = True
                self._json_ld_buf = []
                self._push("script", "skip")
                return
            self._push("script", "skip")
            return

        if self._skip_count > 0:
            self._push(t, None)
            return
        if t in _SKIP_TAGS or self._is_hidden_attrs(attrs):
            self._push(t, "skip")
            return
        if self._boilerplate_count > 0:
            self._push(t, None)
            return
        if t in _BOILERPLATE_TAGS:
            self._push(t, "boilerplate")
            return

        mode = "primary" if self._is_primary_container(t, attrs) else None
        self._push(t, mode)
        if t == "h1" and not self.h1_chunks:
            self._in_h1 = True

        if t in {"h1", "h2", "h3", "h4"}:
            self._emit(f"\n\n{'#' * int(t[1])} ")
        elif t in {"p", "div", "section", "article", "main", "blockquote", "pre", "tr"}:
            self._emit("\n\n")
        elif t == "li":
            self._emit("\n- ")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in _VOID_TAGS:
            return
        if t == "title":
            if self._in_title:
                self._in_title = False
                self._title_done = True
            self._pop_to_tag("title")
            return
        if t == "script" and self._in_json_ld:
            self._in_json_ld = False
            raw = "".join(self._json_ld_buf).strip()
            if raw and len(raw) <= 400_000:
                self.json_ld_raw.append(raw)
            self._json_ld_buf = []
            self._pop_to_tag("script")
            return

        if self._skip_count == 0 and self._boilerplate_count == 0:
            if t == "h1":
                self._in_h1 = False
            if t in {"h1", "h2", "h3", "h4", "p", "blockquote", "pre"}:
                self._emit("\n\n")

        # Unwind only if a matching opening tag exists on the stack (ignore stray closing tags!)
        self._pop_to_tag(t)

    def _emit(self, piece: str) -> None:
        if self._in_body or self._primary_count > 0:
            self.body_chunks.append(piece)
        if self._primary_count > 0:
            self.primary_chunks.append(piece)

    def handle_data(self, data: str) -> None:
        if self._in_json_ld:
            self._json_ld_buf.append(data)
            return
        if self._in_title:
            self.title_chunks.append(data)
            return
        if self._skip_count > 0 or self._boilerplate_count > 0:
            return
        if self._in_h1:
            self.h1_chunks.append(data)
        self._emit(data)

    def handle_entityref(self, name: str) -> None:
        self.handle_data(f"&{name};")

    def handle_charref(self, name: str) -> None:
        self.handle_data(f"&#{name};")


def _extract_json_ld_body(raw_blocks: list[str]) -> dict[str, str] | None:
    best: dict[str, str] | None = None
    best_len = 0

    def _visit(node: Any) -> None:
        nonlocal best, best_len
        if isinstance(node, list):
            for it in node:
                _visit(it)
            return
        if not isinstance(node, dict):
            return
        raw_body = node.get("articleBody") or node.get("text")
        if isinstance(raw_body, str):
            clean = re.sub(r"\s+", " ", html.unescape(raw_body)).strip()
            if len(clean) > best_len:
                best_len = len(clean)
                author_val = node.get("author")
                author = ""
                if isinstance(author_val, str):
                    author = author_val.strip()
                elif isinstance(author_val, dict):
                    author = str(author_val.get("name") or "").strip()
                best = {
                    "title": str(node.get("headline") or "").strip(),
                    "body": clean,
                    "description": str(node.get("description") or "").strip(),
                    "author": author,
                }
        if isinstance(node.get("@graph"), list):
            _visit(node["@graph"])

    for raw in raw_blocks[:8]:
        with contextlib.suppress(ValueError):
            _visit(json.loads(raw))
    return best if (best and best_len >= 60) else None


def extract_article_from_html(html_text: str, *, url: str = "") -> dict[str, Any]:
    """Extract clean article text & metadata from raw HTML without leaking scripts/styles."""
    parser = _PublicArticleHTMLParser()
    parser.feed(html_text)
    parser.close()

    doc_title = html.unescape(" ".join("".join(parser.title_chunks).split())).strip()
    h1_title = html.unescape(" ".join("".join(parser.h1_chunks).split())).strip()
    og_title = parser.meta.get("og:title") or parser.meta.get("twitter:title") or ""
    meta_desc = (
        parser.meta.get("og:description")
        or parser.meta.get("description")
        or parser.meta.get("twitter:description")
        or ""
    )
    author = parser.meta.get("author") or parser.meta.get("article:author") or ""
    site = parser.meta.get("og:site_name") or ""

    primary_md = _normalize_lines(parser.primary_chunks)
    body_md = _normalize_lines(parser.body_chunks)
    ld = _extract_json_ld_body(parser.json_ld_raw)

    chosen = ""
    extractor = "dom_fallback"
    if len(primary_md) >= 80:
        chosen = primary_md
        extractor = "html_primary"
    elif ld and len(ld["body"]) >= 80:
        chosen = ld["body"]
        extractor = "json_ld"
        if not author and ld.get("author"):
            author = ld["author"]
    elif len(body_md) >= 40:
        chosen = body_md
        extractor = "html_body"
    elif len(meta_desc) >= 40:
        chosen = meta_desc
        extractor = "meta_description"
    else:
        chosen = primary_md or body_md or meta_desc

    safe_md = redact_inline_secrets(chosen)[:_MAX_EXTRACTED_CHARS].strip()
    title = (
        (ld["title"] if ld and ld.get("title") and extractor == "json_ld" else "")
        or (og_title if len(og_title) >= 4 else "")
        or doc_title
        or h1_title
        or url
    )[:220]
    first_para = next(
        (p.lstrip("# ").strip() for p in safe_md.split("\n\n") if len(p.strip()) >= 24),
        safe_md,
    )
    summary = redact_inline_secrets(meta_desc or first_para).replace("\n", " ")[:280].strip()

    return {
        "title": title,
        "markdown": safe_md,
        "summary": summary,
        "author": author or None,
        "site": site or None,
        "extractor": extractor,
        "word_count": _count_words(safe_md),
    }


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        return None


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPSConnection pinned to pre-validated global IP(s) to eliminate DNS rebinding TOCTOU."""

    def __init__(self, host: str, *args: Any, pinned_ips: list[str], **kwargs: Any) -> None:
        super().__init__(host, *args, **kwargs)
        self._pinned_ips = pinned_ips

    def connect(self) -> None:
        last_err: OSError | None = None
        for ip in self._pinned_ips:
            try:
                raw_sock = socket.create_connection((ip, self.port), self.timeout, self.source_address)
                self.sock = self._context.wrap_socket(raw_sock, server_hostname=self.host)
                return
            except OSError as exc:
                last_err = exc
        raise last_err or OSError("Failed to connect to validated public IP")


class _PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, pinned_ips: list[str]) -> None:
        super().__init__(context=ssl.create_default_context())
        self._pinned_ips = pinned_ips

    def https_open(self, req: Any) -> Any:
        pinned = self._pinned_ips

        def _factory(host: str, **kwargs: Any) -> _PinnedHTTPSConnection:
            return _PinnedHTTPSConnection(host, pinned_ips=pinned, **kwargs)

        return self.do_open(_factory, req)


def _read_response_bounded(resp: Any, *, max_bytes: int, deadline: float) -> bytes | None:
    chunks: list[bytes] = []
    total = 0
    while total < max_bytes:
        if time.monotonic() > deadline:
            return None
        chunk = resp.read(min(_READ_CHUNK_BYTES, max_bytes - total))
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
    return b"".join(chunks)


def fetch_public_article(
    url: str,
    *,
    blocked_domains: list[str] | tuple[str, ...] | set[str] | None = None,
    local_only_domains: list[str] | tuple[str, ...] | set[str] | None = None,
    sensitive_substrings: tuple[str, ...] = (),
    noise_hosts: frozenset[str] = frozenset(),
    noise_host_prefixes: tuple[str, ...] = (),
    noise_path_markers: tuple[str, ...] = (),
    timeout_s: float = _DEFAULT_TIMEOUT_S,
    max_bytes: int = _DEFAULT_MAX_BYTES,
    max_redirects: int = _DEFAULT_MAX_REDIRECTS,
    opener: Any | None = None,
    dns_resolver: Callable[[str], list[str]] | None = None,
) -> dict[str, Any] | None:
    """Safely fetch and extract a public HTTPS article with pinned-IP SSRF protection."""
    current = (url or "").strip()
    deadline = time.monotonic() + max(1.0, timeout_s * 1.5)

    for _ in range(max_redirects + 1):
        if time.monotonic() > deadline:
            return None
        ok, _reason, pinned_ips = _validate_and_resolve_public_url(
            current,
            blocked_domains=blocked_domains,
            local_only_domains=local_only_domains,
            sensitive_substrings=sensitive_substrings,
            noise_hosts=noise_hosts,
            noise_host_prefixes=noise_host_prefixes,
            noise_path_markers=noise_path_markers,
            dns_resolver=dns_resolver,
        )
        if not ok or not pinned_ips:
            return None

        http_opener = opener or urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            _PinnedHTTPSHandler(pinned_ips),
            _NoRedirectHandler(),
        )
        req = urllib.request.Request(
            current,
            headers={
                "User-Agent": "RawMemory-ReadForAgent/0.5 (+local-first reader)",
                "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.1",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            },
            method="GET",
        )
        try:
            rem_timeout = max(0.5, min(timeout_s, deadline - time.monotonic()))
            with http_opener.open(req, timeout=rem_timeout) as resp:
                status = int(getattr(resp, "status", 200) or 200)
                if 300 <= status < 400:
                    loc = resp.headers.get("Location") if hasattr(resp, "headers") else None
                    if not loc:
                        return None
                    current = urllib.parse.urljoin(current, loc)
                    continue
                if status != 200:
                    return None
                ctype = str(resp.headers.get("Content-Type") or "") if hasattr(resp, "headers") else ""
                media = ctype.split(";", 1)[0].strip().lower()
                if media and media not in _ALLOWED_CONTENT_TYPES:
                    return None
                raw_bytes = _read_response_bounded(resp, max_bytes=max_bytes, deadline=deadline)
                if raw_bytes is None:
                    return None
                text = decode_html_bytes(raw_bytes, ctype)
                if media in {"text/plain", "text/markdown"}:
                    safe = redact_inline_secrets(text)[:_MAX_EXTRACTED_CHARS].strip()
                    if len(safe) < 40:
                        return None
                    return {
                        "title": current,
                        "markdown": safe,
                        "summary": safe.replace("\n", " ")[:280],
                        "author": None,
                        "site": None,
                        "extractor": "plain_text",
                        "word_count": _count_words(safe),
                        "final_url": current,
                    }
                article = extract_article_from_html(text, url=current)
                if len(article["markdown"]) < 40:
                    return None
                article["final_url"] = current
                return article
        except urllib.error.HTTPError as exc:
            with contextlib.closing(exc):
                if 300 <= exc.code < 400:
                    loc = exc.headers.get("Location") if exc.headers else None
                    if not loc:
                        return None
                    current = urllib.parse.urljoin(current, loc)
                    continue
                return None
        except (OSError, ValueError, UnicodeError, urllib.error.URLError, http.client.HTTPException):
            return None
    return None
