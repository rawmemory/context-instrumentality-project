"""Deterministic URL canonicalization and cross-channel anchor extraction."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

TRACKING_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "utm_id",
    "fbclid",
    "gclid",
    "mc_cid",
    "mc_eid",
    "spm",
    "spm_id_from",
    "vd_source",
    "from",
    "isappinstalled",
    "share_source",
}

SENSITIVE_QUERY_KEYS = {
    "token",
    "access_token",
    "refresh_token",
    "auth",
    "code",
    "secret",
    "api_key",
    "apikey",
    "key",
    "password",
    "passwd",
    "session",
    "session_id",
    "sig",
    "signature",
}

_URL_RE = re.compile(
    r"https?://[^\s<>\"'`()\[\]{}\u3000-\u303f\uff00-\uffef\u4e00-\u9fff]+", re.I
)
_GH_REPO_RE = re.compile(r"github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)")
_ISSUE_KEY_RE = re.compile(r"\b([A-Z]{2,8}-\d{1,6})\b")
_UNIX_PATH_RE = re.compile(r"(?:^|[\s`'(])(/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+){2,})")

# Platform-neutral generic feed / aggregator / homepage path patterns (never brand/site literals)
_LOW_SIGNAL_EXACT_PATHS = frozenset(
    {
        "",
        "/",
        "/home",
        "/hot",
        "/feed",
        "/feeds",
        "/explore",
        "/discover",
        "/trending",
        "/popular",
        "/recommended",
        "/recommend",
        "/for-you",
        "/foryou",
        "/following",
        "/follow",
        "/timeline",
        "/top",
        "/latest",
        "/newest",
        "/ranking",
        "/rankings",
        "/rank",
        "/ranks",
        "/billboard",
        "/square",
        "/plaza",
        "/index",
        "/index.html",
        "/index.htm",
    }
)
_LOW_SIGNAL_PATH_PREFIXES = (
    "/hot/",
    "/feed/",
    "/feeds/",
    "/explore/",
    "/discover/",
    "/trending/",
    "/popular/",
    "/ranking/",
    "/rankings/",
    "/v/popular",
    "/r/popular",
    "/r/all",
)


def extract_url_host(raw_url: str) -> str:
    """Return normalized lowercase hostname (without leading `www.`) for an HTTP(S) URL."""
    if not raw_url:
        return ""
    try:
        parts = urlsplit(raw_url.strip())
    except ValueError:
        return ""
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return ""
    host = parts.hostname.lower()
    return host[4:] if host.startswith("www.") else host


def is_low_signal_feed_url(raw_url: str) -> bool:
    """Return True when an HTTP(S) URL points to a generic feed, hot-list, or bare homepage."""
    if not isinstance(raw_url, str) or not raw_url.strip():
        return False
    stripped = raw_url.strip()
    try:
        raw_parts = urlsplit(stripped)
    except ValueError:
        return False
    if raw_parts.scheme.lower() not in ("http", "https") or not raw_parts.hostname:
        return False
    # Meaningful client-side hash routes (e.g. `#/projects/...`) are specific views, not bare homepages
    if raw_parts.fragment.startswith("/"):
        return False

    norm = canonicalize_url(stripped)
    try:
        parts = urlsplit(norm)
    except ValueError:
        return False
    path = (parts.path or "/").lower()
    if path in ("", "/"):
        return not bool(parts.query)
    if path in _LOW_SIGNAL_EXACT_PATHS:
        return True
    return any(path == pref or path.startswith(pref + "/") or (pref.endswith("/") and path.startswith(pref)) for pref in _LOW_SIGNAL_PATH_PREFIXES)


def _row_or_dict_val(item: Any, key: str) -> Any:
    if isinstance(item, Mapping):
        return item.get(key)
    try:
        return item[key]
    except (KeyError, IndexError, TypeError):
        return None


def is_low_signal_browser_record(item: Any) -> bool:
    """Classify low-signal browser feed homepages (and bare feed URL copies) across dicts & SQLite rows."""
    source = str(_row_or_dict_val(item, "source") or "").casefold()
    kind = str(_row_or_dict_val(item, "kind") or "").casefold()
    content = _row_or_dict_val(item, "content")
    context = _row_or_dict_val(item, "context")
    provenance = _row_or_dict_val(item, "provenance")
    if (not isinstance(content, Mapping) or not isinstance(context, Mapping)) and _row_or_dict_val(
        item, "event_json"
    ):
        try:
            parsed_ev = json.loads(str(_row_or_dict_val(item, "event_json")))
            if isinstance(parsed_ev, dict):
                if not isinstance(content, Mapping):
                    content = parsed_ev.get("content")
                if not isinstance(context, Mapping):
                    context = parsed_ev.get("context")
                if not isinstance(provenance, Mapping):
                    provenance = parsed_ev.get("provenance")
        except (ValueError, TypeError):
            pass

    c_map = content if isinstance(content, Mapping) else {}
    ctx_map = context if isinstance(context, Mapping) else {}
    prov_map = provenance if isinstance(provenance, Mapping) else {}

    if source == "clipboard":
        if kind != "copy":
            return False
        url_val = str(c_map.get("url") or "").strip()
        clip_type = str(c_map.get("clip_type") or "").casefold()
        body_val = str(c_map.get("text") or _row_or_dict_val(item, "body_text") or "").strip()
        if url_val and (clip_type == "url" or body_val == url_val):
            return is_low_signal_feed_url(url_val)
        return False

    if source != "browser":
        return False
    if kind in ("bookmark", "search_query", "highlight", "annotation"):
        return False
    if c_map.get("excerpts"):
        return False

    tier = _row_or_dict_val(item, "curation_tier") or ctx_map.get("curation_tier")
    if str(tier or "").casefold() == "low_signal":
        return True

    url_candidates: list[str] = []
    for cand in (
        c_map.get("url_norm"),
        c_map.get("url"),
        _row_or_dict_val(item, "locator"),
        prov_map.get("locator"),
    ):
        if isinstance(cand, str) and cand.strip():
            url_candidates.append(cand.strip())
    body_text = str(_row_or_dict_val(item, "body_text") or "").strip()
    if body_text:
        last_line = body_text.splitlines()[-1].strip()
        if last_line.lower().startswith(("http://", "https://")):
            url_candidates.append(last_line)
    return any(is_low_signal_feed_url(u) for u in url_candidates)


def canonicalize_url(raw_url: str) -> str:
    """Normalize URL for deterministic Promnesia-style matching and strip secret/tracking params."""
    raw_url = raw_url.strip().rstrip(".,;:!?)'\"`")
    try:
        parts = urlsplit(raw_url)
        port = parts.port
    except ValueError:
        return raw_url
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return raw_url

    host = parts.hostname.lower()
    if host.startswith("www."):
        host = host[4:]
    netloc = host if port in (None, 80, 443) else f"{host}:{port}"

    path = re.sub(r"/{2,}", "/", parts.path or "/")
    if path != "/" and path.endswith("/"):
        path = path[:-1]

    cleaned_query: list[tuple[str, str]] = []
    for k, v in parse_qsl(parts.query, keep_blank_values=False):
        kl = k.lower()
        if kl in TRACKING_PARAMS or kl in SENSITIVE_QUERY_KEYS or kl.startswith("utm_"):
            continue
        cleaned_query.append((k, v))
    cleaned_query.sort()
    query = urlencode(cleaned_query)

    return urlunsplit(("https", netloc, path, query, ""))


def extract_anchors(event: dict[str, Any]) -> list[str]:
    """Deterministically extract cross-channel join anchors from an event."""
    anchors: set[str] = set()
    for existing in event.get("anchors") or []:
        if isinstance(existing, str) and existing.strip():
            anchors.add(existing.strip())

    content = event.get("content") or {}
    context = event.get("context") or {}

    urls: list[str] = []
    for key in ("url_norm", "url", "source_url"):
        val = content.get(key)
        if isinstance(val, str) and val.strip():
            urls.append(val.strip())
    ctx_source_url = context.get("source_url")
    if isinstance(ctx_source_url, str) and ctx_source_url.strip():
        urls.append(ctx_source_url.strip())

    text_blobs = [
        str(content.get("title") or ""),
        str(content.get("text") or ""),
        str(content.get("summary") or ""),
        str(context.get("window_title") or ""),
    ]
    for ex in content.get("excerpts") or []:
        if isinstance(ex, dict) and ex.get("text"):
            text_blobs.append(str(ex["text"]))
    joined = "\n".join(text_blobs)

    for m in _URL_RE.finditer(joined):
        urls.append(m.group(0))

    for u in list(dict.fromkeys(urls))[:20]:
        norm = canonicalize_url(u)
        anchors.add(f"url:{norm}")
        try:
            parsed = urlsplit(norm)
            hostname = parsed.hostname
        except ValueError:
            hostname = None
        if hostname:
            anchors.add(f"domain:{hostname}")
        gh = _GH_REPO_RE.search(norm)
        if gh:
            repo = gh.group(1).removesuffix(".git").lower()
            anchors.add(f"repo:{repo}")

    for m in _ISSUE_KEY_RE.finditer(joined):
        anchors.add(f"issue:{m.group(1)}")

    for m in _UNIX_PATH_RE.finditer(joined):
        p = m.group(1)
        if len(p) <= 180 and not p.startswith(("/api/", "/v1/", "/v2/", "/static/")):
            anchors.add(f"path:{p}")

    project = event.get("project") or context.get("project")
    if isinstance(project, str) and project.strip():
        anchors.add(f"project:{project.strip().lower()}")

    return sorted(anchors)[:64]
