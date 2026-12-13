"""Inventory and integrity checks for native, day-partitioned Recordings folders."""

from __future__ import annotations

import hashlib
import os
import re
import stat
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from context_hub.cloud_files import is_placeholder, local_file_stat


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
