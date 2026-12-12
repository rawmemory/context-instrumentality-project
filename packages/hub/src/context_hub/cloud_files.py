"""Non-materializing checks for user-owned cloud folders (including macOS File Provider)."""
from __future__ import annotations

import os
import stat
from pathlib import Path

# Darwin's sys/stat.h defines SF_DATALESS. Python does not expose it on every version.
_DATALESS = getattr(stat, "SF_DATALESS", 0x40000000)


def is_placeholder(path: Path, info: os.stat_result) -> bool:
    return path.name.endswith(".icloud") or bool(getattr(info, "st_flags", 0) & _DATALESS)


def local_file_stat(path: Path) -> os.stat_result | None:
    """Return lstat for materialized ordinary files only. Never open a cloud stub."""
    try:
        info = path.stat(follow_symlinks=False)
    except OSError:
        return None
    return info if stat.S_ISREG(info.st_mode) and not is_placeholder(path, info) else None


def safe_directory(path: Path) -> bool:
    """Reject symlinked leaf or parent directories without following them to inspect data."""
    return not any(p.is_symlink() for p in (*reversed(path.parents), path)) and path.is_dir()
