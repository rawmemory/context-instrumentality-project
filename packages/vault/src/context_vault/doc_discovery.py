"""Local History & Directory Document-Image Discovery and Controlled Vault Import (REC-254).

Security & privacy invariants:
  - 100% platform-neutral: zero third-party IM/social brand names or proprietary hooks.
  - Strict privacy-tier isolation: when `shareable_only=True` (mandatory for MCP agents and
    `--shareable-only` CLI), queries ONLY `privacy_tier = 'shareable' AND deleted = 0` in
    `hub.sqlite3`. Never leaks `local_only` or soft-deleted events.
  - Zero personal chat prose & zero raw image bytes in discovery results: `matched_signals`
    emits ONLY sanitized deterministic tags (e.g. `filename:license_copy`, `context:id_front`,
    `magic:image/jpeg`, `source:clipboard`).
  - Safe local file inspection: refuses symlinks (both leaf `O_NOFOLLOW` and intermediate
    directory symlinks), verifies `stat.S_ISREG`, refuses `vault_dir` self-scans, code/cache
    directories, and system/temp roots, enforces `attachments.detect_and_validate_attachment_mime`
    (size cap, decompression-bomb bounds, real magic bytes), and skips tiny icons/avatars.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import sqlite3
import stat
import time
import unicodedata
from collections.abc import Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlparse

from .attachments import (
    MAX_ATTACHMENT_BYTES,
    detect_and_validate_attachment_mime,
    parse_image_dimensions,
    validate_attachment_filename,
)
from .entities import (
    ATTACHMENT_SLOTS,
    attachment_slot_label,
    normalize_attachment_access_tier,
    normalize_attachment_slot,
)
from .store import VaultRecordKind, VaultStore

SUPPORTED_DOC_EXTENSIONS: frozenset[str] = frozenset(
    {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".pdf"}
)
DEFAULT_MIN_CANDIDATE_BYTES: int = 12 * 1024
DEFAULT_MIN_IMAGE_DIMENSION: int = 200
DEFAULT_MAX_DEPTH: int = 3
DEFAULT_MAX_SCANNED_FILES: int = 5000
_HISTORY_SQL_ROW_LIMIT: int = 2500

_ALWAYS_FORBIDDEN_ROOTS: tuple[Path, ...] = (
    Path("/System"),
    Path("/Library"),
    Path("/Applications"),
    Path("/etc"),
    Path("/private/etc"),
    Path("/usr"),
    Path("/bin"),
    Path("/sbin"),
    Path("/dev"),
    Path("/proc"),
    Path("/sys"),
)
_TEMP_AND_VAR_ROOTS: tuple[Path, ...] = (
    Path("/tmp"),
    Path("/private/tmp"),
    Path("/var"),
    Path("/private/var"),
)
_OS_ROOT_SYMLINKS: frozenset[str] = frozenset({"/tmp", "/var"})
_MAX_EXTRACT_TEXT_CHARS: int = 32_768
_EXCLUDED_DIR_NAMES: frozenset[str] = frozenset(
    {
        ".git",
        "node_modules",
        ".venv",
        "venv",
        "dist",
        "build",
        ".pytest_cache",
        "__pycache__",
    }
)
_SAFE_SOURCE_RE = re.compile(r"[^a-z0-9_.-]+")

# Regexes for extracting local file paths ending in supported document/image extensions
_EXT_ALT = r"(?:jpe?g|png|webp|heic|heif|pdf)"
_FILE_URL_RE = re.compile(
    rf"file://[^\s:\"'`<>|;,\)\]\}}]{{1,1024}}?\.{_EXT_ALT}(?=$|[\s\"'`<>|;,\)\]\}}\u3002\uff0c\uff1b\uff1a\uff01\uff1f])",
    re.IGNORECASE,
)
_QUOTED_PATH_RE = re.compile(
    rf"""(?:"((?:/|~/|file://)[^"\r\n]{{1,1024}}?\.{_EXT_ALT})"|'((?:/|~/|file://)[^'\r\n]{{1,1024}}?\.{_EXT_ALT})'|`((?:/|~/|file://)[^`\r\n]{{1,1024}}?\.{_EXT_ALT})`)""",
    re.IGNORECASE,
)
_MARKDOWN_LINK_RE = re.compile(
    rf"!?\[[^\[\]\r\n]{{0,256}}\]\(\s{{0,16}}((?:/|~/|file://)[^)\r\n]{{1,1024}}?\.{_EXT_ALT})\s{{0,16}}\)",
    re.IGNORECASE,
)
_UNQUOTED_SAFE_CH = r"[^\s\\\"'`<>|;,\)\]\}\u3002\uff0c\uff1b\uff1a\uff01\uff1f]"
_UNQUOTED_PATH_RE = re.compile(
    rf"(?<![A-Za-z0-9_:/])((?:/|~/){_UNQUOTED_SAFE_CH}{{1,256}}(?:\\ {_UNQUOTED_SAFE_CH}{{0,128}}){{0,16}}\.{_EXT_ALT})(?=$|[\s\"'`<>|;,\)\]\}}\u3002\uff0c\uff1b\uff1a\uff01\uff1f])",
    re.IGNORECASE,
)

# Bilingual CN/EN document classification patterns (checked in priority order: specific -> generic).
# ASCII terms use letter-only boundaries `(?<![a-z])...(?![a-z])` so filenames like `scan_id_back_01.jpg`
# or `passport2026.webp` match cleanly while substrings inside ordinary words (e.g. `solid_background`,
# `android_backup`, `valid_frontend`) do not trigger false positives.
_ID_WORD_RE = re.compile(
    r"(?:身份证|居民身份证|(?<![a-z])(?:id[\s_-]?cards?|idcards?|national[\s_-]?ids?|shenfenzheng|sfz)(?![a-z]))",
    re.IGNORECASE,
)
_LICENSE_WORD_RE = re.compile(
    r"(?:营业执照|统一社会信用代码|三证合一|(?<![a-z])(?:business[\s_-]?licenses?|biz[\s_-]?licenses?|yingyezhizhao|yyzz)(?![a-z]))",
    re.IGNORECASE,
)

_SPECIFIC_SLOT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "id_handheld",
        re.compile(
            r"(?:手持.{0,6}(?:身份证|证件)|手举.{0,4}身份证|(?:身份证|证件).{0,4}手持|(?<![a-z])(?:handheld[\s_-]?id(?:[\s_-]?cards?)?|id[\s_-]?handheld|shouchi[\s_-]?(?:sfz|shenfenzheng))(?![a-z]))",
            re.IGNORECASE,
        ),
    ),
    (
        "id_front",
        re.compile(
            r"(?:(?:身份证|居民身份证|(?<![a-z])(?:shenfenzheng|sfz|id[\s_-]?cards?|idcards?)(?![a-z])).{0,10}(?:正面|人像面?|前|(?<![a-z])(?:front|portrait|face|zm|zhengmian)(?![a-z]))|(?:正面|人像面?|(?<![a-z])(?:front|portrait)(?![a-z])).{0,10}(?:身份证|(?<![a-z])(?:sfz|id[\s_-]?cards?|idcards?)(?![a-z]))|人像面|(?<![a-z])id[\s_-]?front(?![a-z]))",
            re.IGNORECASE,
        ),
    ),
    (
        "id_back",
        re.compile(
            r"(?:(?:身份证|居民身份证|(?<![a-z])(?:shenfenzheng|sfz|id[\s_-]?cards?|idcards?)(?![a-z])).{0,10}(?:反面|背面|国徽面?|后|(?<![a-z])(?:back|emblem|fm|bm|fanmian|beimian)(?![a-z]))|(?:反面|背面|国徽面?|(?<![a-z])(?:back|emblem)(?![a-z])).{0,10}(?:身份证|(?<![a-z])(?:sfz|id[\s_-]?cards?|idcards?)(?![a-z]))|国徽面|(?<![a-z])id[\s_-]?back(?![a-z]))",
            re.IGNORECASE,
        ),
    ),
    (
        "license_stamped",
        re.compile(
            r"(?:(?:营业执照|执照|(?<![a-z])(?:business[\s_-]?licenses?|licenses?|yyzz)(?![a-z])).{0,10}(?:盖章|公章|红章|加盖|复印件|(?<![a-z])stamped(?![a-z]))|(?:盖章|公章|(?<![a-z])stamped(?![a-z])).{0,10}(?:营业执照|执照|(?<![a-z])(?:business[\s_-]?licenses?|licenses?|yyzz)(?![a-z])))",
            re.IGNORECASE,
        ),
    ),
    (
        "license_copy",
        re.compile(
            r"(?:(?:营业执照|执照|(?<![a-z])(?:business[\s_-]?licenses?|licenses?|yyzz)(?![a-z])).{0,10}(?:副本|(?<![a-z])(?:copy|fb|fuben)(?![a-z]))|(?:副本|(?<![a-z])copy(?![a-z])).{0,10}(?:营业执照|(?<![a-z])(?:business[\s_-]?licenses?|yyzz)(?![a-z])))",
            re.IGNORECASE,
        ),
    ),
    (
        "license_original",
        re.compile(
            r"(?:(?:营业执照|执照|(?<![a-z])(?:business[\s_-]?licenses?|licenses?|yyzz)(?![a-z])).{0,10}(?:正本|(?<![a-z])(?:original|zb|zhengben)(?![a-z]))|(?:正本|(?<![a-z])original(?![a-z])).{0,10}(?:营业执照|(?<![a-z])(?:business[\s_-]?licenses?|yyzz)(?![a-z])))",
            re.IGNORECASE,
        ),
    ),
    (
        "passport_bio",
        re.compile(
            r"(?:护照|(?<![a-z])(?:passports?(?:[\s_-]?(?:bio|page|info))?|huzhao)(?![a-z]))",
            re.IGNORECASE,
        ),
    ),
)

_GENERIC_DOC_PATTERNS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    (
        "business_license",
        "license_original",
        _LICENSE_WORD_RE,
    ),
    (
        "identity_doc",
        "id_front",
        re.compile(
            r"(?:身份证|居民身份证|实名认证|(?<![a-z])(?:id[\s_-]?cards?|idcards?|identity[\s_-]?cards?|national[\s_-]?ids?|shenfenzheng|sfz)(?![a-z]))",
            re.IGNORECASE,
        ),
    ),
)

_SLOT_TO_RECORD_KIND: dict[str, str] = {
    "id_front": "identity_doc",
    "id_back": "identity_doc",
    "id_handheld": "identity_doc",
    "license_original": "business_license",
    "license_copy": "business_license",
    "license_stamped": "business_license",
    "passport_bio": "passport",
    "custom": "identity_doc",
}

_RECORD_GROUP_DEFAULTS: dict[str, tuple[VaultRecordKind, str, dict[str, Any]]] = {
    "identity_doc": ("identity_doc", "身份证件", {"doc_type": "cn_id_card"}),
    "business_license": ("business_license", "营业执照", {}),
    "passport": ("identity_doc", "护照", {"doc_type": "passport"}),
}


def _record_kind_for_slot(slot: str) -> str:
    return _SLOT_TO_RECORD_KIND.get(slot, "identity_doc")


def _sanitize_source_tag(source: str | None) -> str:
    cleaned = _SAFE_SOURCE_RE.sub("_", str(source or "unknown").strip().lower()).strip("._-")
    return (cleaned or "unknown")[:48]


def _is_relative_to(path: Path, parent: Path) -> bool:
    """Fast tuple-parts prefix check (zero intermediate Path allocations)."""
    if os.name == "nt":
        return path.is_relative_to(parent)
    if path.anchor != parent.anchor:
        return False
    p_parts = path.parts
    r_parts = parent.parts
    if len(p_parts) < len(r_parts):
        return False
    return p_parts[: len(r_parts)] == r_parts


def _has_symlink_component(path: Path) -> bool:
    """Return True if `path` or any non-OS-root ancestor is a symlink."""
    try:
        if path.is_symlink():
            return True
    except OSError:
        return True
    for anc in path.parents:
        s = str(anc)
        if s in {"/", ""}:
            break
        if s in _OS_ROOT_SYMLINKS:
            continue
        try:
            if anc.is_symlink():
                return True
        except OSError:
            return True
    return False


def _validate_and_resolve_path(
    path: Path,
    *,
    vault_dir: Path,
    home_dir: Path | None = None,
    is_dir: bool = False,
) -> tuple[Path | None, str | None]:
    """Validate `path` against symlink/vault/system/temp/code-dir exclusions and return `(resolved, reason)`."""
    raw = path.expanduser()
    if not raw.is_absolute():
        return None, "non_absolute_path"
    if _has_symlink_component(raw):
        return None, "symlink"

    try:
        resolved = raw.resolve()
    except OSError:
        return None, "unresolvable_path"

    v_raw = vault_dir.expanduser()
    try:
        v_resolved = v_raw.resolve()
    except OSError:
        v_resolved = v_raw

    for vroot in (v_raw, v_resolved):
        if _is_relative_to(raw, vroot) or _is_relative_to(resolved, vroot):
            return None, "inside_vault_dir"

    for forbidden in _ALWAYS_FORBIDDEN_ROOTS:
        if _is_relative_to(raw, forbidden) or _is_relative_to(resolved, forbidden):
            return None, "forbidden_system_dir"

    # Check excluded code/cache directory names on directory parts
    parts_to_check = resolved.parts if is_dir else resolved.parts[:-1]
    if any(part in _EXCLUDED_DIR_NAMES for part in parts_to_check):
        return None, "excluded_code_or_cache_dir"

    # Resolve configured home_dir to distinguish normal OS /tmp & /var (always blocked)
    # from paths strictly inside an isolated home directory (e.g., sandboxed/test home).
    eff_home = (home_dir or Path.home()).expanduser()
    try:
        eff_home_resolved = eff_home.resolve()
    except OSError:
        eff_home_resolved = eff_home

    for temp_root in _TEMP_AND_VAR_ROOTS:
        if _is_relative_to(raw, temp_root) or _is_relative_to(resolved, temp_root):
            # Allow ONLY when `eff_home_resolved` is strictly nested inside `temp_root`
            # (never equal to `temp_root` itself) AND the target path is inside `eff_home_resolved`.
            home_strictly_nested = (
                eff_home_resolved != temp_root
                and _is_relative_to(eff_home_resolved, temp_root)
                and _is_relative_to(resolved, eff_home_resolved)
            )
            if not home_strictly_nested:
                return None, "forbidden_temp_or_var_dir"

    return resolved, None


def _check_path_forbidden(
    path: Path,
    *,
    vault_dir: Path,
    home_dir: Path | None = None,
    is_dir: bool = False,
) -> str | None:
    """Return a non-empty reason string if `path` is unsafe/forbidden to scan or inspect."""
    _resolved, reason = _validate_and_resolve_path(
        path,
        vault_dir=vault_dir,
        home_dir=home_dir,
        is_dir=is_dir,
    )
    return reason


def _open_regular_file_strict(resolved_path: Path) -> int:
    """Open a resolved absolute path component-by-component with O_NOFOLLOW + O_DIRECTORY + O_NONBLOCK.

    Prevents both leaf/intermediate directory symlink TOCTOU races and indefinite blocking on FIFOs.
    """
    if not resolved_path.is_absolute() or len(resolved_path.parts) < 2:
        raise PermissionError("Path must be an absolute regular file path")
    o_dir = getattr(os, "O_DIRECTORY", 0)
    o_nofollow = getattr(os, "O_NOFOLLOW", 0)
    o_nonblock = getattr(os, "O_NONBLOCK", 0)
    o_cloexec = getattr(os, "O_CLOEXEC", 0)

    dfd = os.open(resolved_path.parts[0], os.O_RDONLY | o_dir | o_cloexec)
    try:
        for comp in resolved_path.parts[1:-1]:
            next_dfd = os.open(comp, os.O_RDONLY | o_dir | o_nofollow | o_cloexec, dir_fd=dfd)
            os.close(dfd)
            dfd = next_dfd
        return os.open(
            resolved_path.name,
            os.O_RDONLY | o_nofollow | o_nonblock | o_cloexec,
            dir_fd=dfd,
        )
    finally:
        with suppress(OSError):
            os.close(dfd)


def read_verified_regular_file(
    path: Path,
    *,
    vault_dir: Path,
    expected_sha256: str | None = None,
    min_bytes: int = 1,
    max_bytes: int = MAX_ATTACHMENT_BYTES,
    min_image_dim: int | None = None,
    home: Path | None = None,
) -> tuple[bytes, str, str, tuple[int | None, int | None]]:
    """Safely open (component-wise `O_NOFOLLOW` + `O_NONBLOCK`), verify regular file, hash, and validate magic bytes + dimensions.

    Returns `(raw_bytes, file_sha256, detected_mime, (width, height))`.
    """
    raw_path = Path(path).expanduser()
    resolved_path, reason = _validate_and_resolve_path(
        raw_path, vault_dir=vault_dir, home_dir=home, is_dir=False
    )
    if reason is not None or resolved_path is None:
        raise PermissionError(f"Refused unsafe document path ({reason or 'invalid_path'})")

    validate_attachment_filename(resolved_path.name)
    if resolved_path.suffix.lower() not in SUPPORTED_DOC_EXTENSIONS:
        raise ValueError(f"Unsupported document extension: {resolved_path.suffix!r}")

    try:
        fd = _open_regular_file_strict(resolved_path)
    except OSError as exc:
        raise PermissionError(f"Cannot safely open regular file: {exc}") from None

    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise PermissionError("Refusing non-regular file")
        cap = max(1, min(int(max_bytes), MAX_ATTACHMENT_BYTES))
        if st.st_size <= 0:
            raise ValueError("File is empty")
        if st.st_size > cap:
            raise ValueError(f"File exceeds maximum allowed size of {cap} bytes")
        if st.st_size < max(1, int(min_bytes)):
            raise ValueError(f"File smaller than minimum candidate threshold ({min_bytes} bytes)")

        chunks: list[bytes] = []
        total = 0
        while True:
            buf = os.read(fd, 65536)
            if not buf:
                break
            total += len(buf)
            if total > cap:
                raise ValueError(f"File exceeds maximum allowed size of {cap} bytes")
            chunks.append(buf)
        data = b"".join(chunks)
    finally:
        with suppress(OSError):
            os.close(fd)

    if len(data) < max(1, int(min_bytes)):
        raise ValueError(f"File smaller than minimum candidate threshold ({min_bytes} bytes)")

    file_sha256 = hashlib.sha256(data).hexdigest()
    if expected_sha256 is not None:
        exp = str(expected_sha256).strip().lower()
        if not exp or not hmac.compare_digest(file_sha256, exp):
            raise ValueError("File content changed since discovery (SHA-256 mismatch)")

    detected_mime = detect_and_validate_attachment_mime(
        data,
        declared_mime=None,
        filename=raw_path.name,
        max_bytes=cap,
    )
    width, height = parse_image_dimensions(data, detected_mime)
    if (
        min_image_dim is not None
        and detected_mime != "application/pdf"
        and width is not None
        and height is not None
        and (width < min_image_dim or height < min_image_dim)
    ):
        raise ValueError(
            f"Image dimensions ({width}x{height}) below minimum document threshold ({min_image_dim}px)"
        )

    return data, file_sha256, detected_mime, (width, height)


def _normalize_candidate_path_str(raw: str, *, home_dir: Path) -> Path | None:
    s = str(raw or "").strip()
    if not s or "\x00" in s or "\n" in s or "\r" in s:
        return None
    if s.lower().startswith("http://") or s.lower().startswith("https://"):
        return None
    if s.lower().startswith("file://"):
        parsed = urlparse(s)
        if parsed.scheme.lower() != "file":
            return None
        if parsed.netloc not in {"", "localhost"}:
            return None
        s = unquote(parsed.path or "")
    else:
        s = s.replace("\\ ", " ")
    s = s.strip()
    if not s:
        return None
    if s.startswith("~/"):
        p = home_dir / s[2:]
    elif s.startswith("/"):
        p = Path(s)
    else:
        return None
    if p.suffix.lower() not in SUPPORTED_DOC_EXTENSIONS:
        return None
    return p


def _extract_paths_from_text(text: str, *, home_dir: Path) -> list[Path]:
    if not text:
        return []
    text = text[:_MAX_EXTRACT_TEXT_CHARS]
    low = text.lower()
    if not any(ext in low for ext in SUPPORTED_DOC_EXTENSIONS):
        return []
    found: list[Path] = []
    seen_raw: set[str] = set()

    def _add(cand_str: str) -> None:
        p = _normalize_candidate_path_str(cand_str, home_dir=home_dir)
        if p is not None:
            key = str(p)
            if key not in seen_raw:
                seen_raw.add(key)
                found.append(p)

    # Direct single-path field (handles unquoted spaces in locator / JSON file_path fields)
    trimmed = text.strip()
    if trimmed.startswith(("/", "~/", "file://")) and "\n" not in trimmed and len(trimmed) <= 1024:
        _add(trimmed)

    for m in _QUOTED_PATH_RE.finditer(text):
        for grp in m.groups():
            if grp:
                _add(grp)
    for m in _MARKDOWN_LINK_RE.finditer(text):
        _add(m.group(1))
    for m in _FILE_URL_RE.finditer(text):
        _add(m.group(0))
    for m in _UNQUOTED_PATH_RE.finditer(text):
        _add(m.group(1))
    return found


def _extract_from_event_json(event_json_str: str | None, *, home_dir: Path) -> tuple[list[Path], list[str]]:
    """Extract local document file paths and non-path context snippets (used only in-memory for tagging)."""
    if not event_json_str:
        return [], []
    try:
        parsed = json.loads(event_json_str)
    except (TypeError, ValueError):
        return _extract_paths_from_text(event_json_str, home_dir=home_dir), []

    paths: list[Path] = []
    seen_paths: set[str] = set()
    ctx_texts: list[str] = []
    visited = 0

    def _walk(node: Any, depth: int) -> None:
        nonlocal visited
        if depth > 8 or visited >= 500:
            return
        visited += 1
        if isinstance(node, str):
            if len(node) <= 4096:
                ext_paths = _extract_paths_from_text(node, home_dir=home_dir)
                if ext_paths:
                    for p in ext_paths:
                        ps = str(p)
                        if ps not in seen_paths:
                            seen_paths.add(ps)
                            paths.append(p)
                elif len(node) <= 512:
                    ctx_texts.append(node)
        elif isinstance(node, dict):
            for k, v in node.items():
                if isinstance(k, str) and k.lower() in {"privacy", "provenance"}:
                    continue
                _walk(v, depth + 1)
        elif isinstance(node, list):
            for item in node[:100]:
                _walk(item, depth + 1)

    _walk(parsed, 0)
    return paths, ctx_texts


def _match_text_signals(text: str, prefix: str) -> tuple[list[str], list[str], list[str]]:
    """Return `(specific_slots, generic_slots, sanitized_signal_tags)` for `text`.

    NEVER returns any substring of `text` — only fixed enum tags (`{prefix}:{tag}`).
    Generic patterns are emitted for any document family not already matched by a specific slot
    so multi-document conversations preserve same-family generic signals without duplicating
    specific matches.
    """
    if not text:
        return [], [], []
    specific_slots: list[str] = []
    generic_slots: list[str] = []
    tags: list[str] = []
    for slot, rx in _SPECIFIC_SLOT_PATTERNS:
        if rx.search(text):
            specific_slots.append(slot)
            tags.append(f"{prefix}:{slot}")
    specific_families = {_record_kind_for_slot(s) for s in specific_slots}
    for gen_tag, default_slot, rx in _GENERIC_DOC_PATTERNS:
        if _record_kind_for_slot(default_slot) in specific_families:
            continue
        if rx.search(text):
            generic_slots.append(default_slot)
            tags.append(f"{prefix}:{gen_tag}")
    return specific_slots, generic_slots, tags


def _tag_family(tag: str) -> str:
    val = tag.split(":", 1)[-1]
    if val in {"identity_doc", "business_license", "passport"}:
        return val
    return _record_kind_for_slot(val)


def _resolve_slot_and_signals(
    fn_spec: list[str],
    fn_gen: list[str],
    fn_tags: list[str],
    par_spec: list[str],
    par_gen: list[str],
    par_tags: list[str],
    ctx_spec: list[str],
    ctx_gen: list[str],
    ctx_tags: list[str],
) -> tuple[str, int, list[str], list[str], list[str], list[str], list[str]]:
    """Resolve slot, monotonic rank (0..9), effective parent/context signals, and sanitized tags.

    Enforces document-family ownership: when filename (or parent dir when filename is generic)
    identifies a document family (e.g. `business_license`), competing cross-family context
    signals (e.g. `context:id_front` from a multi-document conversation) never override the
    file's document family or pollute `matched_signals`. Same-family context/parent signals
    still refine sub-slots (e.g. `filename:business_license` + `context:license_stamped`).
    """
    if fn_spec:
        owned_fams = {_record_kind_for_slot(s) for s in fn_spec}
        fn_spec_set = set(fn_spec)
        allowed_vals = fn_spec_set | owned_fams
        eff_par_spec = [s for s in par_spec if s in fn_spec_set]
        eff_par_gen = [s for s in par_gen if _record_kind_for_slot(s) in owned_fams]
        eff_par_tags = [t for t in par_tags if t.split(":", 1)[-1] in allowed_vals]
        eff_ctx_spec = [s for s in ctx_spec if s in fn_spec_set]
        eff_ctx_gen = [s for s in ctx_gen if _record_kind_for_slot(s) in owned_fams]
        eff_ctx_tags = [t for t in ctx_tags if t.split(":", 1)[-1] in allowed_vals]
        return (
            fn_spec[0],
            9,
            eff_par_spec,
            eff_par_gen,
            eff_ctx_spec,
            eff_ctx_gen,
            [*fn_tags, *eff_par_tags, *eff_ctx_tags],
        )

    if fn_gen:
        owned_fams = {_record_kind_for_slot(s) for s in fn_gen}
        eff_par_spec = [s for s in par_spec if _record_kind_for_slot(s) in owned_fams]
        eff_par_gen = [s for s in par_gen if _record_kind_for_slot(s) in owned_fams]
        eff_par_tags = [t for t in par_tags if _tag_family(t) in owned_fams]
        eff_ctx_spec = [s for s in ctx_spec if _record_kind_for_slot(s) in owned_fams]
        eff_ctx_gen = [s for s in ctx_gen if _record_kind_for_slot(s) in owned_fams]
        eff_ctx_tags = [t for t in ctx_tags if _tag_family(t) in owned_fams]
        if eff_par_spec:
            slot_choice, rank = eff_par_spec[0], 8
        elif eff_ctx_spec:
            slot_choice, rank = eff_ctx_spec[0], 7
        else:
            slot_choice, rank = fn_gen[0], 6
        return (
            slot_choice,
            rank,
            eff_par_spec,
            eff_par_gen,
            eff_ctx_spec,
            eff_ctx_gen,
            [*fn_tags, *eff_par_tags, *eff_ctx_tags],
        )

    if par_spec:
        owned_fams = {_record_kind_for_slot(s) for s in par_spec}
        par_spec_set = set(par_spec)
        allowed_vals = par_spec_set | owned_fams
        eff_ctx_spec = [s for s in ctx_spec if s in par_spec_set]
        eff_ctx_gen = [s for s in ctx_gen if _record_kind_for_slot(s) in owned_fams]
        eff_ctx_tags = [t for t in ctx_tags if t.split(":", 1)[-1] in allowed_vals]
        return (
            par_spec[0],
            5,
            par_spec,
            par_gen,
            eff_ctx_spec,
            eff_ctx_gen,
            [*par_tags, *eff_ctx_tags],
        )

    if par_gen:
        owned_fams = {_record_kind_for_slot(s) for s in par_gen}
        eff_ctx_spec = [s for s in ctx_spec if _record_kind_for_slot(s) in owned_fams]
        eff_ctx_gen = [s for s in ctx_gen if _record_kind_for_slot(s) in owned_fams]
        eff_ctx_tags = [t for t in ctx_tags if _tag_family(t) in owned_fams]
        if eff_ctx_spec:
            slot_choice, rank = eff_ctx_spec[0], 4
        else:
            slot_choice, rank = par_gen[0], 3
        return (
            slot_choice,
            rank,
            par_spec,
            par_gen,
            eff_ctx_spec,
            eff_ctx_gen,
            [*par_tags, *eff_ctx_tags],
        )

    if ctx_spec:
        return ctx_spec[0], 2, [], [], ctx_spec, ctx_gen, list(ctx_tags)
    if ctx_gen:
        return ctx_gen[0], 1, [], [], [], ctx_gen, list(ctx_tags)
    return "custom", 0, [], [], [], [], []


def _query_matches_text(query_tokens: list[str], full_query: str, text: str) -> bool:
    if not text or not query_tokens:
        return False
    low = text.lower()
    if full_query in low:
        return True
    return all(tok in low for tok in query_tokens)


def _load_vault_active_sha256_map(vault_dir: Path) -> dict[str, str]:
    """Read active (`deleted=0`) attachment `sha256 -> attachment_id` from `vault.sqlite3` read-only."""
    db_path = vault_dir.expanduser() / "vault.sqlite3"
    if not db_path.is_file() or db_path.is_symlink():
        return {}
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True, timeout=5.0)
        rows = conn.execute(
            """SELECT a.sha256, a.id
               FROM vault_attachments a
               JOIN vault_records r ON r.id = a.record_id
               WHERE a.deleted = 0 AND r.deleted = 0
               ORDER BY a.created_at ASC"""
        ).fetchall()
        out: dict[str, str] = {}
        for sha, att_id in rows:
            s = str(sha or "").strip().lower()
            if s and s not in out:
                out[s] = str(att_id)
        return out
    except sqlite3.Error:
        return {}
    finally:
        if conn is not None:
            with suppress(Exception):
                conn.close()


def _resolve_hub_db_path(
    vault_dir: Path,
    *,
    data_dir: Path | None = None,
    hub_db_path: Path | None = None,
) -> Path | None:
    if hub_db_path is not None:
        return Path(hub_db_path).expanduser()
    if data_dir is not None:
        return Path(data_dir).expanduser() / "hub.sqlite3"
    vdir = Path(vault_dir).expanduser()
    if vdir.name == "vault":
        return vdir.parent / "hub.sqlite3"
    return None


def _build_event_context_for_path(
    target_path: Path,
    *,
    all_row_paths: list[Path],
    title: str,
    body: str,
    json_ctx: list[str],
) -> str:
    """Build in-memory context text for `target_path` without letting sibling file paths bleed signals."""
    target_s = str(target_path)
    other_needles: list[str] = []
    for op in all_row_paths:
        ops = str(op)
        if ops == target_s:
            continue
        other_needles.append(ops)
        other_needles.append(ops.replace(" ", "\\ "))
        other_needles.append("file://" + quote(ops, safe="/"))
        if op.name:
            other_needles.append(op.name)

    def _strip_others(s: str) -> str:
        out = s
        for ndl in other_needles:
            if ndl and ndl in out:
                out = out.replace(ndl, " ")
        return out

    clean_title = _strip_others(title)
    clean_body = _strip_others(body[:_MAX_EXTRACT_TEXT_CHARS])
    if clean_body and (len(all_row_paths) > 1 or len(clean_body) > 2000):
        # Search inside the full 32 KiB body slice BEFORE windowing so generic filenames past char 2000
        # still capture surrounding context keywords without sibling file paths bleeding signals.
        hit_idx = -1
        hit_len = 0
        for probe in (target_s, target_s.replace(" ", "\\ "), "file://" + quote(target_s, safe="/"), target_path.name):
            if probe:
                idx = clean_body.find(probe)
                if idx != -1:
                    hit_idx = idx
                    hit_len = len(probe)
                    break
        if hit_idx != -1:
            start = max(0, hit_idx - 120)
            end = min(len(clean_body), hit_idx + hit_len + 80)
            clean_body = clean_body[start:end]
        else:
            clean_body = clean_body[:2000]

    clean_jctx = [_strip_others(x) for x in json_ctx[:10] if x]
    return " ".join(x for x in (clean_title, clean_body, *clean_jctx) if x)


_FTS_CJK_RUN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+")
_FTS_ASCII_WORD_RE = re.compile(r"[a-z0-9]+")
_RECENT_WINDOW_ROW_LIMIT: int = 500
_FTS_EXT_MATCH: str = " OR ".join(f'"{ext.lstrip(".")}"' for ext in sorted(SUPPORTED_DOC_EXTENSIONS))
# Aligned with `context_hub.tokenizer.index_tokens` (CJK bigrams + lowercase ASCII pieces).
# Distinctive ASCII stems use FTS5 prefix `*` so digit/plural/compound filenames (e.g.
# `passport2026`, `idcard2026`, `passports`, `businesslicense`) are never missed, while
# compound clauses (`("身份" AND "份证")`, `("identity" AND "card"*)`, `("license"* AND ...)`)
# avoid flooding FTS hits with generic software licenses or unrelated identity/auth logs.
_FTS_DOC_MATCH: str = (
    '("身份" AND "份证") OR "执照" OR "护照" OR "实名" OR "人像" OR "国徽" '
    'OR "手持" OR "手举" OR ("统一" AND "信用") OR "三证" OR "证照" '
    'OR "idcard"* OR "passport"* OR "shenfenzheng"* OR "sfz"* '
    'OR "yingyezhizhao"* OR "yyzz"* OR "huzhao"* '
    'OR "idfront"* OR "idback"* OR "idhandheld"* '
    'OR "businesslicense"* OR "bizlicense"* OR "handheldid"* '
    'OR "identitycard"* OR "nationalid"* '
    'OR ("identity" AND "card"*) '
    'OR ("id" AND ("card"* OR "front"* OR "back"* OR "handheld"* OR "national"*)) '
    'OR ("license"* AND ("business"* OR "biz"* OR "copy"* OR "original"* OR "stamped"* '
    'OR "fb"* OR "fuben"* OR "zb"* OR "zhengben"* '
    'OR "副本" OR "正本" OR "盖章" OR "公章" OR "红章" OR "加盖" OR "复印"))'
)


def _build_fts_query_terms(query_tokens: Sequence[str], *, max_terms: int = 16) -> str | None:
    """Build an injection-safe FTS5 MATCH expression from arbitrary user query tokens.

    Every emitted token is strictly alphanumeric (capped to 64 chars) or CJK (aligned with
    `index_tokens`) and double-quoted so FTS5 operators (`OR`, `AND`, `NOT`, `NEAR`, `*`,
    `"`, `:`, `^`, `()`) can never cause syntax errors or operator injection. ASCII tokens
    of length >= 3 use FTS5 prefix `*` (matching `context_hub.tokenizer._extract_query_clauses`)
    so queries like `passport` match `passport2026` / `passports`. Tokens are joined with `AND`
    to align with `_query_matches_text`'s all-token semantics and prevent noisy stopword scans.
    """
    terms: list[str] = []
    seen: set[str] = set()

    def _add(term: str, *, prefix: bool = False) -> None:
        if not term or term in seen or len(terms) >= max_terms:
            return
        seen.add(term)
        terms.append(f'"{term}"*' if prefix else f'"{term}"')

    for raw_tok in query_tokens:
        if len(terms) >= max_terms:
            break
        norm = unicodedata.normalize("NFKC", str(raw_tok or "")).casefold()
        for m in _FTS_ASCII_WORD_RE.finditer(norm):
            tok = m.group(0)[:64]
            _add(tok, prefix=len(tok) >= 3)
            if len(terms) >= max_terms:
                break
        for m in _FTS_CJK_RUN_RE.finditer(norm):
            run = m.group(0)
            if len(run) == 1:
                _add(run)
            else:
                for i in range(len(run) - 1):
                    _add(run[i : i + 2])
                    if len(terms) >= max_terms:
                        break
            if len(terms) >= max_terms:
                break

    return " AND ".join(terms) if terms else None


def _raw_fts_available(conn: sqlite3.Connection) -> bool:
    """Return True if `raw_fts` exists and contains at least one indexed row."""
    try:
        has_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'raw_fts' LIMIT 1"
        ).fetchone()
        if not has_tbl:
            return False
        return conn.execute("SELECT 1 FROM raw_fts LIMIT 1").fetchone() is not None
    except sqlite3.Error:
        return False


def _build_ext_like_sql(prefix: str = "") -> str:
    ext_clauses: list[str] = []
    for col in ("locator", "title", "body_text", "event_json"):
        for ext in sorted(SUPPORTED_DOC_EXTENSIONS):
            # SQLite LIKE is ASCII case-insensitive by default; avoids full-column LOWER() copies.
            ext_clauses.append(f"{prefix}{col} LIKE '%{ext}%'")
    return " OR ".join(ext_clauses)


def _build_history_sql(shareable_only: bool, *, fts_prefilter: bool = False) -> str:
    prefix = "r." if fts_prefilter else ""
    ext_sql = _build_ext_like_sql(prefix=prefix)
    priv_sql = f"AND {prefix}privacy_tier = 'shareable'" if shareable_only else ""
    if fts_prefilter:
        # MATERIALIZED CTE + CROSS JOIN forces SQLite to drive from `raw_fts` hits and look up
        # `raw_events` by primary key even when `privacy_tier = 'shareable'` is present (avoiding
        # a full `idx_raw_privacy_time` table scan caused by `ORDER BY t_start DESC`).
        return (
            f"WITH fts_hits AS MATERIALIZED ("
            f"SELECT DISTINCT raw_id FROM raw_fts WHERE tokens MATCH ?"
            f") "
            f"SELECT r.id, r.source, r.connector, r.kind, r.t_start, r.title, r.body_text, r.locator, r.event_json "
            f"FROM fts_hits f "
            f"CROSS JOIN raw_events r ON r.id = f.raw_id "
            f"WHERE r.deleted = 0 "
            f"AND r.source != 'vault' COLLATE NOCASE AND r.source NOT LIKE 'vault.%' "
            f"AND (r.valid_until IS NULL OR r.valid_until > ?) "
            f"{priv_sql} AND ({ext_sql}) "
            f"ORDER BY r.t_start DESC "
            f"LIMIT ?"
        )
    return (
        f"SELECT id, source, connector, kind, t_start, title, body_text, locator, event_json "
        f"FROM raw_events "
        f"WHERE deleted = 0 "
        f"AND source != 'vault' COLLATE NOCASE AND source NOT LIKE 'vault.%' "
        f"AND (valid_until IS NULL OR valid_until > ?) "
        f"{priv_sql} AND ({ext_sql}) "
        f"ORDER BY t_start DESC "
        f"LIMIT ?"
    )


def _build_recent_window_sql(shareable_only: bool) -> str:
    """Bounded O(1) recent-window scan via time index to catch `locator`/`event_json`-only & unindexed rows."""
    ext_sql = _build_ext_like_sql(prefix="")
    priv_sql = "AND privacy_tier = 'shareable'" if shareable_only else ""
    return (
        f"SELECT id, source, connector, kind, t_start, title, body_text, locator, event_json "
        f"FROM ("
        f"  SELECT id, source, connector, kind, t_start, title, body_text, locator, event_json "
        f"  FROM raw_events "
        f"  WHERE deleted = 0 "
        f"  AND source != 'vault' COLLATE NOCASE AND source NOT LIKE 'vault.%' "
        f"  AND (valid_until IS NULL OR valid_until > ?) "
        f"  {priv_sql} "
        f"  ORDER BY t_start DESC "
        f"  LIMIT ?"
        f") "
        f"WHERE ({ext_sql})"
    )


def _fetch_history_rows(
    conn: sqlite3.Connection,
    *,
    shareable_only: bool,
    query_tokens: Sequence[str],
    now_query_ms: int,
) -> list[sqlite3.Row]:
    """Fetch candidate history events using `raw_fts` prefiltering + bounded recent window, else full LIKE scan."""
    if _raw_fts_available(conn):
        fts_sql = _build_history_sql(shareable_only=shareable_only, fts_prefilter=True)
        recent_sql = _build_recent_window_sql(shareable_only=shareable_only)
        match_exprs: list[str] = [_FTS_DOC_MATCH, _FTS_EXT_MATCH]
        if query_tokens:
            q_expr = _build_fts_query_terms(query_tokens)
            if q_expr:
                match_exprs.insert(0, q_expr)
        try:
            by_id: dict[str, sqlite3.Row] = {}
            for expr in match_exprs:
                for row in conn.execute(
                    fts_sql,
                    (expr, now_query_ms, _HISTORY_SQL_ROW_LIMIT),
                ).fetchall():
                    rid = str(row["id"] or "")
                    if rid and rid not in by_id:
                        by_id[rid] = row
            # Supplement with bounded recent time-index window (~5-18ms) so events whose paths
            # exist only in `locator`/`event_json` (not indexed in `raw_fts`) or newly unindexed
            # rows are never silently dropped.
            for row in conn.execute(
                recent_sql,
                (now_query_ms, _RECENT_WINDOW_ROW_LIMIT),
            ).fetchall():
                rid = str(row["id"] or "")
                if rid and rid not in by_id:
                    by_id[rid] = row
            return sorted(by_id.values(), key=lambda r: -int(r["t_start"] or 0))
        except sqlite3.Error:
            # Graceful fallback if `raw_fts` schema differs or FTS index is unreadable.
            pass

    fallback_sql = _build_history_sql(shareable_only=shareable_only, fts_prefilter=False)
    return list(conn.execute(fallback_sql, (now_query_ms, _HISTORY_SQL_ROW_LIMIT)).fetchall())


def discover_document_candidates(
    vault_dir: Path,
    *,
    data_dir: Path | None = None,
    hub_db_path: Path | None = None,
    query: str | None = None,
    slot: str | None = None,
    from_history: bool = True,
    scan_dirs: Sequence[Path] | None = None,
    include_common_dirs: bool = False,
    shareable_only: bool = False,
    limit: int = 20,
    max_depth: int = DEFAULT_MAX_DEPTH,
    max_scanned_files: int = DEFAULT_MAX_SCANNED_FILES,
    min_bytes: int = DEFAULT_MIN_CANDIDATE_BYTES,
    min_image_dim: int = DEFAULT_MIN_IMAGE_DIMENSION,
    home: Path | None = None,
) -> dict[str, Any]:
    """Discover verified local document/ID image candidates from `hub.sqlite3` history and/or directories.

    Returns sanitized metadata only (zero raw bytes, zero personal chat/note text).
    """
    vdir = Path(vault_dir).expanduser()
    home_dir = (Path(home) if home is not None else Path.home()).expanduser()
    eff_limit = max(1, min(int(limit), 100))
    eff_depth = max(0, min(int(max_depth), 6))
    eff_max_files = max(1, min(int(max_scanned_files), 25_000))

    filter_slot = normalize_attachment_slot(slot) if (slot and str(slot).strip()) else None
    clean_query = str(query or "").strip()
    full_query_low = clean_query.lower()
    query_tokens = [tok for tok in re.split(r"\s+", full_query_low) if tok] if full_query_low else []

    # Accumulator keyed by resolved path string
    # Each entry stores sanitized signals only (NEVER personal prose!)
    acc_by_path: dict[str, dict[str, Any]] = {}
    path_check_cache: dict[str, Path | None] = {}
    skipped_count = 0
    scanned_history = False
    scanned_dirs_out: list[str] = []

    def _record_path_hit(
        cand_path: Path,
        *,
        source: str,
        event_id: str | None,
        t_start: int,
        context_text: str,
    ) -> None:
        nonlocal skipped_count
        raw_key = str(cand_path)
        if raw_key in path_check_cache:
            resolved = path_check_cache[raw_key]
            if resolved is None:
                skipped_count += 1
                return
        else:
            resolved, reason = _validate_and_resolve_path(
                cand_path, vault_dir=vdir, home_dir=home_dir, is_dir=False
            )
            if reason is not None or resolved is None:
                path_check_cache[raw_key] = None
                skipped_count += 1
                return
            try:
                st = resolved.lstat()
            except OSError:
                path_check_cache[raw_key] = None
                skipped_count += 1
                return
            if not stat.S_ISREG(st.st_mode):
                path_check_cache[raw_key] = None
                skipped_count += 1
                return
            path_check_cache[raw_key] = resolved

        fname = resolved.name
        parent_name = resolved.parent.name if resolved.parent else ""
        fn_spec, fn_gen, fn_tags = _match_text_signals(fname, "filename")
        par_spec, par_gen, par_tags = _match_text_signals(parent_name, "parent")
        ctx_spec, ctx_gen, ctx_tags = _match_text_signals(context_text, "context")

        (
            slot_choice,
            slot_tier_rank,
            eff_par_spec,
            eff_par_gen,
            eff_ctx_spec,
            eff_ctx_gen,
            filtered_doc_tags,
        ) = _resolve_slot_and_signals(
            fn_spec,
            fn_gen,
            fn_tags,
            par_spec,
            par_gen,
            par_tags,
            ctx_spec,
            ctx_gen,
            ctx_tags,
        )

        slot_meta = ATTACHMENT_SLOTS.get(slot_choice) or ATTACHMENT_SLOTS["custom"]
        slot_searchable = f"{slot_choice} {slot_meta['label_zh']} {slot_meta['label_en']}".lower()

        q_tags: list[str] = []
        if query_tokens:
            if _query_matches_text(query_tokens, full_query_low, fname):
                q_tags.append("query_match:filename")
            if _query_matches_text(query_tokens, full_query_low, parent_name):
                q_tags.append("query_match:parent")
            if context_text and _query_matches_text(query_tokens, full_query_low, context_text):
                q_tags.append("query_match:context")
            if _query_matches_text(query_tokens, full_query_low, slot_searchable):
                q_tags.append("query_match:slot")

        has_doc_signal = bool(filtered_doc_tags)
        if query_tokens:
            if not q_tags:
                return
        elif not has_doc_signal:
            return

        pkey = str(resolved)
        src_tag = _sanitize_source_tag(source)

        entry = acc_by_path.get(pkey)
        if entry is None:
            entry = {
                "path": resolved,
                "filename": fname,
                "slot": slot_choice,
                "slot_rank": slot_tier_rank,
                "sources": {src_tag},
                "evidence_event_ids": set(),
                "latest_t_start": int(t_start or 0),
                "matched_signals": set(),
                "has_fn_spec": bool(fn_spec),
                "has_fn_gen": bool(fn_gen),
                "has_par_spec": bool(eff_par_spec),
                "has_par_gen": bool(eff_par_gen),
                "has_ctx_spec": bool(eff_ctx_spec),
                "has_ctx_gen": bool(eff_ctx_gen),
                "has_q_fn": "query_match:filename" in q_tags,
                "has_q_par": "query_match:parent" in q_tags,
                "has_q_ctx": "query_match:context" in q_tags,
                "has_q_slot": "query_match:slot" in q_tags,
            }
            acc_by_path[pkey] = entry
        else:
            entry["sources"].add(src_tag)
            if int(t_start or 0) > entry["latest_t_start"]:
                entry["latest_t_start"] = int(t_start or 0)
            if slot_tier_rank > entry["slot_rank"]:
                entry["slot"] = slot_choice
                entry["slot_rank"] = slot_tier_rank
            entry["has_fn_spec"] = entry["has_fn_spec"] or bool(fn_spec)
            entry["has_fn_gen"] = entry["has_fn_gen"] or bool(fn_gen)
            entry["has_par_spec"] = entry["has_par_spec"] or bool(eff_par_spec)
            entry["has_par_gen"] = entry["has_par_gen"] or bool(eff_par_gen)
            entry["has_ctx_spec"] = entry["has_ctx_spec"] or bool(eff_ctx_spec)
            entry["has_ctx_gen"] = entry["has_ctx_gen"] or bool(eff_ctx_gen)
            entry["has_q_fn"] = entry["has_q_fn"] or ("query_match:filename" in q_tags)
            entry["has_q_par"] = entry["has_q_par"] or ("query_match:parent" in q_tags)
            entry["has_q_ctx"] = entry["has_q_ctx"] or ("query_match:context" in q_tags)
            entry["has_q_slot"] = entry["has_q_slot"] or ("query_match:slot" in q_tags)

        if event_id:
            entry["evidence_event_ids"].add(event_id)
        entry["matched_signals"].add(f"source:{src_tag}")
        for t in (*filtered_doc_tags, *q_tags):
            entry["matched_signals"].add(t)

    # 1. History Scanner (`hub.sqlite3`, read-only SQLite URI)
    if from_history:
        resolved_hub = _resolve_hub_db_path(vdir, data_dir=data_dir, hub_db_path=hub_db_path)
        if resolved_hub is not None and resolved_hub.is_file() and not resolved_hub.is_symlink():
            conn: sqlite3.Connection | None = None
            try:
                conn = sqlite3.connect(
                    f"{resolved_hub.resolve().as_uri()}?mode=ro",
                    uri=True,
                    timeout=5.0,
                )
                conn.row_factory = sqlite3.Row
                scanned_history = True
                now_query_ms = int(time.time() * 1000)
                rows = _fetch_history_rows(
                    conn,
                    shareable_only=bool(shareable_only),
                    query_tokens=query_tokens,
                    now_query_ms=now_query_ms,
                )
                for row in rows:
                    ev_id = str(row["id"] or "")
                    source = str(row["source"] or "history")
                    t_start = int(row["t_start"] or 0)
                    title = str(row["title"] or "")
                    body = str(row["body_text"] or "")
                    locator = str(row["locator"] or "")
                    ev_json_str = row["event_json"]

                    row_paths: list[Path] = []
                    seen_row_p: set[str] = set()
                    for p in (
                        *_extract_paths_from_text(locator, home_dir=home_dir),
                        *_extract_paths_from_text(title, home_dir=home_dir),
                        *_extract_paths_from_text(body, home_dir=home_dir),
                    ):
                        ps = str(p)
                        if ps not in seen_row_p:
                            seen_row_p.add(ps)
                            row_paths.append(p)
                    j_paths, j_ctx = _extract_from_event_json(ev_json_str, home_dir=home_dir)
                    for p in j_paths:
                        ps = str(p)
                        if ps not in seen_row_p:
                            seen_row_p.add(ps)
                            row_paths.append(p)

                    if not row_paths:
                        continue
                    # Build per-path in-memory context for deterministic enum tagging only
                    # (strips sibling file paths so one file's name cannot bleed into another)
                    for p in row_paths:
                        ctx_for_p = _build_event_context_for_path(
                            p,
                            all_row_paths=row_paths,
                            title=title,
                            body=body,
                            json_ctx=j_ctx,
                        )
                        _record_path_hit(
                            p,
                            source=source,
                            event_id=ev_id,
                            t_start=t_start,
                            context_text=ctx_for_p,
                        )
            except sqlite3.Error:
                scanned_history = False
            finally:
                if conn is not None:
                    with suppress(Exception):
                        conn.close()

    # 2. Optional Directory Scanner (bounded walk, followlinks=False)
    dirs_to_scan: list[Path] = []
    if include_common_dirs:
        for sub_name in ("Downloads", "Desktop", "Documents"):
            cand_dir = home_dir / sub_name
            if cand_dir.exists() and not cand_dir.is_symlink() and cand_dir.is_dir():
                dirs_to_scan.append(cand_dir)
    for extra in scan_dirs or ():
        dirs_to_scan.append(Path(extra).expanduser())

    seen_roots: set[str] = set()
    scanned_files_total = 0
    for root in dirs_to_scan:
        if scanned_files_total >= eff_max_files:
            break
        root_resolved, reason = _validate_and_resolve_path(
            root, vault_dir=vdir, home_dir=home_dir, is_dir=True
        )
        if reason is not None or root_resolved is None or not root_resolved.is_dir():
            skipped_count += 1
            continue
        rkey = str(root_resolved)
        if rkey in seen_roots:
            continue
        seen_roots.add(rkey)
        scanned_dirs_out.append(rkey)

        for dirpath, dirnames, filenames in os.walk(root_resolved, topdown=True, followlinks=False):
            if scanned_files_total >= eff_max_files:
                break
            cur = Path(dirpath)
            try:
                rel_parts = cur.relative_to(root_resolved).parts
            except ValueError:
                dirnames[:] = []
                continue
            depth = len(rel_parts)

            if depth >= eff_depth:
                dirnames[:] = []
            else:
                pruned: list[str] = []
                for dname in sorted(dirnames):
                    if dname.startswith(".") or dname in _EXCLUDED_DIR_NAMES:
                        continue
                    sub = cur / dname
                    if _check_path_forbidden(sub, vault_dir=vdir, home_dir=home_dir, is_dir=True) is not None:
                        continue
                    pruned.append(dname)
                dirnames[:] = pruned

            for fname in sorted(filenames):
                if scanned_files_total >= eff_max_files:
                    break
                scanned_files_total += 1
                if fname.startswith("."):
                    continue
                fpath = cur / fname
                if fpath.suffix.lower() not in SUPPORTED_DOC_EXTENSIONS:
                    continue
                try:
                    lst = fpath.lstat()
                except OSError:
                    skipped_count += 1
                    continue
                if not stat.S_ISREG(lst.st_mode):
                    skipped_count += 1
                    continue
                mtime_ms = int(lst.st_mtime * 1000)
                _record_path_hit(
                    fpath,
                    source="dir_scan",
                    event_id=None,
                    t_start=mtime_ms,
                    context_text="",
                )
            if scanned_files_total >= eff_max_files:
                break

    # 3. Verify files (O_NOFOLLOW + magic bytes + size/dims), score, deduplicate by SHA-256, check Vault
    vault_sha_map = _load_vault_active_sha256_map(vdir)
    now_ms_val = int(time.time() * 1000)
    ninety_days_ms = 90 * 86_400 * 1000

    dedup_by_sha: dict[str, dict[str, Any]] = {}
    for entry in acc_by_path.values():
        slot_val = normalize_attachment_slot(entry["slot"])
        if filter_slot is not None and slot_val != filter_slot:
            continue

        cand_path: Path = entry["path"]
        try:
            raw_bytes, file_sha256, detected_mime, (width, height) = read_verified_regular_file(
                cand_path,
                vault_dir=vdir,
                min_bytes=min_bytes,
                max_bytes=MAX_ATTACHMENT_BYTES,
                min_image_dim=min_image_dim,
                home=home_dir,
            )
        except (OSError, PermissionError, ValueError):
            skipped_count += 1
            continue

        score = 0
        if entry["has_fn_spec"]:
            score += 60
        elif entry["has_fn_gen"]:
            score += 45
        if entry["has_par_spec"]:
            score += 35
        elif entry["has_par_gen"]:
            score += 25
        if entry["has_ctx_spec"]:
            score += 45
        elif entry["has_ctx_gen"]:
            score += 30
        if entry["has_q_fn"]:
            score += 35
        if entry["has_q_par"]:
            score += 20
        if entry["has_q_ctx"]:
            score += 25
        if entry["has_q_slot"]:
            score += 20

        ev_cnt = len(entry["evidence_event_ids"])
        if ev_cnt > 1:
            score += min(15, (ev_cnt - 1) * 5)
        if entry["latest_t_start"] and (now_ms_val - entry["latest_t_start"]) <= ninety_days_ms:
            score += 5
        if detected_mime == "application/pdf" or (
            width is not None and height is not None and width >= 600 and height >= 400
        ):
            score += 5
        score = max(1, min(100, score))

        confidence = "high" if score >= 70 else ("medium" if score >= 45 else "low")
        signals = set(entry["matched_signals"])
        signals.add(f"magic:{detected_mime}")

        existing_att_id = vault_sha_map.get(file_sha256)
        cand_obj: dict[str, Any] = {
            "candidate_id": f"cand_{file_sha256[:16]}",
            "path": str(cand_path),
            "filename": cand_path.name,
            "suggested_slot": slot_val,
            "suggested_record_kind": _record_kind_for_slot(slot_val),
            "suggested_label": attachment_slot_label(slot_val),
            "confidence": confidence,
            "score": score,
            "mime_type": detected_mime,
            "width": width,
            "height": height,
            "byte_size": len(raw_bytes),
            "file_sha256": file_sha256,
            "already_in_vault": existing_att_id is not None,
            "existing_attachment_id": existing_att_id,
            "sources": sorted(entry["sources"]),
            "evidence_event_ids": sorted(entry["evidence_event_ids"]),
            "latest_t_start": int(entry["latest_t_start"] or 0),
            "matched_signals": sorted(signals),
        }

        prev = dedup_by_sha.get(file_sha256)
        if prev is None:
            dedup_by_sha[file_sha256] = cand_obj
        else:
            merged_sources = sorted(set(prev["sources"]) | set(cand_obj["sources"]))
            merged_evs = sorted(set(prev["evidence_event_ids"]) | set(cand_obj["evidence_event_ids"]))
            merged_sigs = sorted(set(prev["matched_signals"]) | set(cand_obj["matched_signals"]))
            latest_ts = max(int(prev["latest_t_start"]), int(cand_obj["latest_t_start"]))
            winner = cand_obj if (cand_obj["score"], cand_obj["latest_t_start"]) > (prev["score"], prev["latest_t_start"]) else prev
            winner = {
                **winner,
                "sources": merged_sources,
                "evidence_event_ids": merged_evs,
                "matched_signals": merged_sigs,
                "latest_t_start": latest_ts,
            }
            dedup_by_sha[file_sha256] = winner

    ranked = sorted(
        dedup_by_sha.values(),
        key=lambda c: (-int(c["score"]), -int(c["latest_t_start"]), str(c["filename"]), str(c["path"])),
    )

    return {
        "ok": True,
        "shareable_only": bool(shareable_only),
        "scanned_history": scanned_history,
        "scanned_dirs": scanned_dirs_out,
        "total_candidates": len(ranked),
        "candidates": ranked[:eff_limit],
        "skipped_count": skipped_count,
    }


def _find_matching_record(
    records: list[dict[str, Any]],
    group_kind: str,
) -> dict[str, Any] | None:
    if group_kind == "business_license":
        for r in records:
            if r.get("kind") == "business_license":
                return r
        for r in records:
            if r.get("kind") == "company_entity":
                return r
        return None
    if group_kind == "passport":
        for r in records:
            if r.get("kind") == "identity_doc":
                lbl = str(r.get("label") or "").lower()
                if "护照" in lbl or "passport" in lbl:
                    return r
        return None
    # identity_doc
    for r in records:
        if r.get("kind") == "identity_doc":
            lbl = str(r.get("label") or "").lower()
            if "护照" not in lbl and "passport" not in lbl:
                return r
    return None


def import_discovered_candidates(
    vault: VaultStore,
    passphrase: str | None,
    candidates: list[dict[str, Any]],
    *,
    record_id: str | None = None,
    create_record: bool = False,
    subject_id: str = "self",
    slot_override: str | None = None,
    label_override: str | None = None,
    access_tier: str = "approval_required",
    dry_run: bool = False,
    home: Path | None = None,
) -> dict[str, Any]:
    """Encrypt and import verified discovery candidates into Vault (or preview with `dry_run=True`)."""
    clean_tier = normalize_attachment_access_tier(access_tier)
    clean_slot_override = normalize_attachment_slot(slot_override) if (slot_override and str(slot_override).strip()) else None
    clean_label_override = (label_override or "").strip()[:120]
    clean_subject = (subject_id or "self").strip() or "self"
    target_rid = (record_id or "").strip() or None

    if not target_rid and not create_record:
        raise ValueError("Either `record_id` or `create_record=True` is required to import candidates")

    if not dry_run:
        if not passphrase:
            raise ValueError("Vault passphrase is required to encrypt and import attachments")
        vault.unlock_key(passphrase)

    existing_sha_map = _load_vault_active_sha256_map(vault.vault_dir)
    existing_records = vault.list_records(subject_id=clean_subject) if vault.is_initialized() else []
    if target_rid and vault.is_initialized():
        all_ids = {str(r["id"]) for r in vault.list_records()}
        if target_rid not in all_ids:
            raise KeyError(f"Vault record not found: {target_rid}")

    resolved_group_records: dict[str, dict[str, Any]] = {}
    imported: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []

    for cand in candidates:
        if not isinstance(cand, dict):
            continue
        cand_id = str(cand.get("candidate_id") or "")
        cand_path_str = str(cand.get("path") or "").strip()
        cand_fname = str(cand.get("filename") or (Path(cand_path_str).name if cand_path_str else ""))
        cand_sha = str(cand.get("file_sha256") or "").strip().lower()

        dup_att_id = existing_sha_map.get(cand_sha) if cand_sha else None
        if cand.get("already_in_vault") or dup_att_id is not None:
            skipped.append(
                {
                    "candidate_id": cand_id,
                    "path": cand_path_str,
                    "filename": cand_fname,
                    "status": "skipped_duplicate",
                    "existing_attachment_id": dup_att_id or cand.get("existing_attachment_id"),
                }
            )
            continue

        if not cand_path_str:
            errors.append({"candidate_id": cand_id, "filename": cand_fname, "error": "Missing candidate path"})
            continue

        try:
            orig_slot = normalize_attachment_slot(str(cand.get("suggested_slot") or "custom"))
        except ValueError:
            orig_slot = "custom"
        target_slot = clean_slot_override or orig_slot
        slot_changed = bool(clean_slot_override and clean_slot_override != orig_slot)
        if clean_label_override:
            target_label = clean_label_override
        elif slot_changed:
            target_label = attachment_slot_label(target_slot)
        else:
            target_label = (
                str(cand.get("suggested_label") or "").strip()[:120]
                or attachment_slot_label(target_slot)
            )
        group_kind = (
            _record_kind_for_slot(target_slot)
            if slot_changed
            else str(cand.get("suggested_record_kind") or _record_kind_for_slot(target_slot))
        )
        if group_kind not in _RECORD_GROUP_DEFAULTS:
            group_kind = "identity_doc"

        rec_id_for_item = target_rid
        would_create = False
        rec_kind_planned, rec_label_planned, rec_payload_planned = _RECORD_GROUP_DEFAULTS[group_kind]

        if dry_run:
            if rec_id_for_item is None:
                cached_rec = resolved_group_records.get(group_kind)
                if cached_rec is None:
                    matched = _find_matching_record(existing_records, group_kind)
                    if matched is not None:
                        cached_rec = {
                            "id": str(matched["id"]),
                            "kind": str(matched["kind"]),
                            "label": str(matched["label"]),
                            "created": False,
                        }
                    else:
                        cached_rec = {
                            "id": None,
                            "kind": rec_kind_planned,
                            "label": rec_label_planned,
                            "created": True,
                        }
                    resolved_group_records[group_kind] = cached_rec
                rec_id_for_item = cached_rec["id"]
                would_create = bool(cached_rec["created"])
                rec_kind_planned = cached_rec["kind"]
                rec_label_planned = cached_rec["label"]
            imported.append(
                {
                    "candidate_id": cand_id,
                    "path": cand_path_str,
                    "filename": cand_fname,
                    "status": "planned",
                    "record_id": rec_id_for_item,
                    "would_create_record": would_create,
                    "target_record_kind": rec_kind_planned,
                    "target_record_label": rec_label_planned,
                    "subject_id": clean_subject,
                    "slot": target_slot,
                    "label": target_label,
                    "access_tier": clean_tier,
                }
            )
            continue

        try:
            # Verify & read the file AND check post-read SHA-256 deduplication BEFORE
            # creating any new Vault record so failed/tampered/duplicate files never leave empty records behind!
            assert passphrase is not None
            raw_bytes, verified_sha, detected_mime, _dims = read_verified_regular_file(
                Path(cand_path_str),
                vault_dir=vault.vault_dir,
                expected_sha256=cand_sha or None,
                min_bytes=1,
                max_bytes=MAX_ATTACHMENT_BYTES,
                min_image_dim=None,
                home=home,
            )
            if verified_sha in existing_sha_map:
                skipped.append(
                    {
                        "candidate_id": cand_id,
                        "path": cand_path_str,
                        "filename": cand_fname,
                        "status": "skipped_duplicate",
                        "existing_attachment_id": existing_sha_map[verified_sha],
                    }
                )
                continue

            if rec_id_for_item is None:
                cached_rec = resolved_group_records.get(group_kind)
                if cached_rec is None:
                    matched = _find_matching_record(existing_records, group_kind)
                    if matched is not None:
                        cached_rec = {
                            "id": str(matched["id"]),
                            "kind": str(matched["kind"]),
                            "label": str(matched["label"]),
                            "created": False,
                        }
                    else:
                        created_meta = vault.put_record(
                            passphrase,
                            kind=rec_kind_planned,
                            subject_id=clean_subject,
                            label=rec_label_planned,
                            secret_payload=dict(rec_payload_planned),
                        )
                        existing_records.append(created_meta)
                        cached_rec = {
                            "id": str(created_meta["id"]),
                            "kind": str(created_meta["kind"]),
                            "label": str(created_meta["label"]),
                            "created": True,
                        }
                    resolved_group_records[group_kind] = cached_rec
                rec_id_for_item = cached_rec["id"]

            assert rec_id_for_item is not None
            att = vault.add_attachment(
                passphrase,
                record_id=rec_id_for_item,
                filename=Path(cand_path_str).name,
                data=raw_bytes,
                mime_type=detected_mime,
                slot=target_slot,
                label=target_label,
                access_tier=clean_tier,
            )
            existing_sha_map[verified_sha] = str(att["attachment_id"])
            imported.append(
                {
                    "candidate_id": cand_id,
                    "path": cand_path_str,
                    "filename": cand_fname,
                    "status": "imported",
                    "record_id": rec_id_for_item,
                    "slot": target_slot,
                    "label": target_label,
                    "attachment": att,
                }
            )
        except (OSError, PermissionError, ValueError, KeyError) as exc:
            errors.append(
                {
                    "candidate_id": cand_id,
                    "path": cand_path_str,
                    "filename": cand_fname,
                    "error": str(exc),
                }
            )

    return {
        "ok": len(errors) == 0,
        "dry_run": bool(dry_run),
        "imported": imported,
        "skipped": skipped,
        "errors": errors,
    }
