"""Inventory and integrity checks for native, day-partitioned Recordings folders."""

from __future__ import annotations

import datetime
import hashlib
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from context_hub.cloud_files import is_placeholder, local_file_stat, safe_directory

_DAY_DIR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def is_macos_icloud_path(path: Path) -> bool:
    """Return True when `path` sits inside macOS's native iCloud Drive Mobile Documents root."""
    if sys.platform != "darwin":
        return False
    parts = path.expanduser().parts
    for idx in range(len(parts) - 1):
        if parts[idx] == "Library" and parts[idx + 1] == "Mobile Documents":
            return True
    return False


def _canonical_placeholder_name(name: str) -> str:
    if name.endswith(".icloud"):
        core = name.removesuffix(".icloud")
        return core[1:] if core.startswith(".") else core
    return name


def pending_download_groups(
    root: Path,
    *,
    max_day_age_days: int | None = 7,
    today: datetime.date | None = None,
) -> list[tuple[Path, list[Path]]]:
    """Return `(canonical_meta_path, placeholder_paths)` ordered newest-day, newest-segment first.

    Purely metadata-based: never opens any file and rejects symlinked roots/directories/files.
    """
    if not safe_directory(root):
        return []
    cutoff: datetime.date | None = None
    if max_day_age_days is not None:
        if max_day_age_days <= 0:
            return []
        ref_day = today or datetime.date.today()
        cutoff = ref_day - datetime.timedelta(days=max_day_age_days)
    try:
        folders = sorted(root.iterdir(), reverse=True)
    except OSError:
        return []

    groups: list[tuple[Path, list[Path]]] = []
    for day in folders:
        if day.name.startswith(".") or day.is_symlink() or not day.is_dir():
            continue
        if cutoff is not None:
            if not _DAY_DIR_RE.match(day.name):
                continue
            try:
                if datetime.date.fromisoformat(day.name) < cutoff:
                    continue
            except ValueError:
                continue
        try:
            entries = sorted(day.iterdir(), reverse=True)
        except OSError:
            continue
        by_stem: dict[str, list[Path]] = {}
        for p in entries:
            if p.name.startswith(".") and not p.name.endswith(".icloud"):
                continue
            canon = _canonical_placeholder_name(p.name)
            ext = Path(canon).suffix.lower()
            if ext not in {".json", ".m4a", ".caf"}:
                continue
            try:
                info = p.stat(follow_symlinks=False)
            except OSError:
                continue
            if not stat.S_ISREG(info.st_mode) or not is_placeholder(p, info):
                continue
            stem = Path(canon).stem
            by_stem.setdefault(stem, []).append(p)
        for stem in sorted(by_stem.keys(), reverse=True):
            items = by_stem[stem]
            # Order metadata sidecar before sibling audio inside the same segment group
            items.sort(key=lambda item: (0 if _canonical_placeholder_name(item.name).endswith(".json") else 1, item.name))
            groups.append((day / f"{stem}.json", items))
    return groups


def has_pending_sibling_audio(meta_path: Path) -> bool:
    """Return True if a non-symlink sibling audio file exists as a cloud placeholder."""
    parent = meta_path.parent
    stem = meta_path.stem
    for name in (f"{stem}.m4a", f"{stem}.caf", f".{stem}.m4a.icloud", f".{stem}.caf.icloud"):
        cand = parent / name
        try:
            info = cand.stat(follow_symlinks=False)
        except OSError:
            continue
        if stat.S_ISREG(info.st_mode) and is_placeholder(cand, info):
            return True
    return False


def request_icloud_downloads(paths: list[Path], root: Path, *, timeout_s: float = 10.0) -> int:
    """Ask macOS `brctl download` asynchronously to materialize bounded verified iCloud files.

    Never blocks waiting for network transfer (`brctl download` returns in ~20-80ms after
    scheduling background downloads with File Provider / bird). Refuses symlinks, `..`
    traversal, and paths outside `root/<day>/<file>`.
    """
    if not paths or ".." in root.parts:
        return 0
    abs_root = Path(os.path.abspath(root))
    if not safe_directory(abs_root):
        return 0
    try:
        resolved_root = abs_root.resolve(strict=True)
    except OSError:
        return 0
    brctl = shutil.which("brctl") or ("/usr/bin/brctl" if os.access("/usr/bin/brctl", os.X_OK) else None)
    if not brctl:
        return 0
    verified: list[str] = []
    seen: set[str] = set()
    for p in paths:
        if ".." in p.parts or p.name in {"", ".", ".."} or p.is_symlink():
            continue
        day = p.parent
        if (
            day.name in {"", ".", ".."}
            or day.name.startswith(".")
            or day.parent != root
            or day.is_symlink()
            or not day.is_dir()
        ):
            continue
        abs_p = os.path.abspath(p)
        if abs_p in seen:
            continue
        try:
            info = Path(abs_p).stat(follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode):
                continue
            resolved_p = Path(abs_p).resolve(strict=True)
        except OSError:
            continue
        if resolved_p.parent.parent != resolved_root:
            continue
        seen.add(abs_p)
        verified.append(abs_p)
    if not verified:
        return 0

    deadline = time.monotonic() + max(0.5, float(timeout_s))
    try:
        proc = subprocess.run(
            [brctl, "download", "--", *verified],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
        if proc.returncode == 0:
            return len(verified)
    except (OSError, subprocess.SubprocessError):
        return 0

    if len(verified) <= 1:
        return 0

    # Batch call failed fast (e.g. one `.icloud` stub materialized/vanished mid-flight);
    # fall back per-path within the remaining timeout budget so healthy entries still drain.
    succeeded = 0
    for target in verified:
        remaining = deadline - time.monotonic()
        if remaining <= 0.1:
            break
        try:
            one = subprocess.run(
                [brctl, "download", "--", target],
                capture_output=True,
                text=True,
                timeout=min(remaining, 3.0),
                check=False,
            )
            if one.returncode == 0:
                succeeded += 1
        except (OSError, subprocess.SubprocessError):
            continue
    return succeeded


def recording_inventory(root: Path) -> tuple[list[Path], dict[str, int]]:
    """Return resident sidecars (newest day first) and aggregate availability, without file reads."""
    counts: Counter[str] = Counter(
        day_folders=0,
        metadata_pending_download=0,
        audio_pending_download=0,
        metadata_local=0,
        audio_local=0,
    )
    sidecars = []
    if root.is_symlink() or not root.is_dir():
        return [], dict(counts)
    try:
        folders = sorted(root.iterdir(), reverse=True)
    except OSError:
        counts["unreadable"] += 1
        return [], dict(counts)
    for day in folders:
        if day.name.startswith(".") or day.is_symlink() or not day.is_dir():
            continue
        counts["day_folders"] += 1
        try:
            paths = sorted(day.iterdir())
        except OSError:
            counts["unreadable"] += 1
            continue
        for p in paths:
            if p.name.startswith(".") and not p.name.endswith(".icloud"):
                continue
            ext = Path(p.name.removesuffix(".icloud")).suffix
            if ext not in {".json", ".m4a", ".caf"}:
                continue
            try:
                info = p.stat(follow_symlinks=False)
            except OSError:
                counts["unreadable"] += 1
                continue
            if not stat.S_ISREG(info.st_mode):
                continue
            group = "metadata" if ext == ".json" else "audio"
            pending = is_placeholder(p, info)
            counts[group + ("_pending_download" if pending else "_local")] += 1
            if not pending and group == "metadata":
                sidecars.append(p)
    return sidecars, dict(counts)


INBOX_AUDIO_SUFFIXES = (".m4a", ".caf", ".wav", ".mp3", ".ogg", ".opus")


def sibling_assets(meta: Path, *, inbox: bool = False) -> dict[str, list[int]]:
    """Sidecar-only checkpoints miss late downloads, transcript corrections and re-evictions."""
    result = {}
    for ext in INBOX_AUDIO_SUFFIXES if inbox else (".txt", ".m4a", ".caf"):
        info = local_file_stat(meta.with_suffix(ext))
        if info is not None:
            result[ext] = [info.st_ino, info.st_size, info.st_mtime_ns]
    return result


def _sha256(value: Any) -> str | None:
    if isinstance(value, str) and re.fullmatch("[0-9a-fA-F]{64}", value):
        return value.lower()
    return None


def _byte_count(value: Any) -> int | None:
    return value if type(value) is int and 0 < value < (1 << 63) else None


def receipt_fields(manifest: dict[str, Any], *, verified: bool = False) -> dict[str, Any]:
    """Only the playback artifact can be checked here. Its pre-transcode parent is declared."""
    fields: dict[str, Any] = {}
    if digest := _sha256(manifest.get("sha256")):
        fields["audio_sha256"] = digest
        fields["audio_verification"] = "sha256_verified" if verified else "manifest_only"
    if size := _byte_count(manifest.get("byteCount")):
        fields["audio_bytes"] = size
    if original := _sha256(manifest.get("sourceSHA256")):
        fields["source_audio_sha256"] = original
        fields["source_audio_verification"] = "manifest_only"
        if original_size := _byte_count(manifest.get("originalByteCount")):
            fields["source_audio_bytes"] = original_size
    return fields


def _revision(info: os.stat_result) -> tuple[int, ...]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def same_revision(path: Path, expected: os.stat_result) -> bool:
    latest = local_file_stat(path)
    return latest is not None and _revision(latest) == _revision(expected)


@dataclass(frozen=True)
class AudioCheck:
    path: Path | None
    revision: tuple[int, ...] = ()
    verified: bool = False

    def current(self) -> bool:
        """Files may be evicted or replaced while the transcriber runs."""
        if self.path is None:
            return True
        info = local_file_stat(self.path)
        return info is not None and _revision(info) == self.revision


def check_audio_file(path: Path | None, manifest: dict[str, Any]) -> AudioCheck | None:
    """Accept text-only delivery without claiming a local check. Reject partial native audio."""
    if path is None:
        return AudioCheck(None)
    info = local_file_stat(path)
    if not info or info.st_size <= 0:
        return None
    revision = _revision(info)
    expected = _sha256(manifest.get("sha256"))
    native = str(manifest.get("schemaVersion", 1)).strip() != "1"
    if not expected:
        # Old companions also emitted short, non-cryptographic identifiers.
        if native or len(str(manifest.get("sha256") or "")) >= 64:
            return None
        return AudioCheck(path, revision)
    if (native or "byteCount" in manifest) and _byte_count(manifest.get("byteCount")) != info.st_size:
        return None
    try:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            if _revision(os.fstat(stream.fileno())) != revision:
                return None
            if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                return None
    except OSError:
        return None
    check = AudioCheck(path, revision, verified=True)
    return check if check.current() else None


def audio_matches_manifest(path: Path, manifest: dict[str, Any]) -> bool:
    """Compatibility predicate for callers that do not consume verification details."""
    return check_audio_file(path, manifest) is not None
