"""Inventory and integrity checks for native, day-partitioned Recordings folders."""

from __future__ import annotations

import hashlib
import os
import stat
from collections import Counter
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


def sibling_assets(meta: Path, *, inbox: bool = False) -> dict[str, list[int]]:
    """Sidecar-only checkpoints miss late downloads, transcript corrections and re-evictions."""
    result = {}
    for ext in (".m4a", ".caf", ".wav") if inbox else (".txt", ".m4a", ".caf"):
        info = local_file_stat(meta.with_suffix(ext))
        if info is not None:
            result[ext] = [info.st_ino, info.st_size, info.st_mtime_ns]
    return result


def audio_matches_manifest(path: Path, manifest: dict[str, Any]) -> bool:
    """Check native v2 receipts before ASR, never hash unchanged recordings on idle scans."""
    info = local_file_stat(path)
    if not info or info.st_size <= 0:
        return False
    expected = str(manifest.get("sha256") or "").strip().lower()
    if len(expected) != 64:
        # Early sidecars may lack digests. Do not accept malformed v2 receipts.
        return manifest.get("schemaVersion") != 2
    size = manifest.get("byteCount")
    if size is not None and size != info.st_size:
        return False
    with os.fdopen(os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)), "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == expected
