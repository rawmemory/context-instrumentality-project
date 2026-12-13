"""Bounded, non-hydrating I/O for the user's cloud bridge queues."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import uuid
from pathlib import Path
from typing import Any

from .cloud_files import local_file_stat, safe_directory
from .mobile_publish import assert_no_symlink

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_MAX_REQUEST = 64 * 1024


def queue_files(directory: Path) -> list[Path]:
    if not safe_directory(directory):
        return []
    return [
        p
        for p in sorted(directory.glob("*.json"))
        if not p.name.startswith(".") and local_file_stat(p)
    ]


def read_request(path: Path) -> dict[str, Any]:
    return read_envelope(path)[0]


def read_envelope(path: Path) -> tuple[dict[str, Any], str]:
    """Hash the exact bounded bytes parsed here, never a second cloud read."""
    assert_no_symlink(path)
    info = local_file_stat(path)
    if info is None:
        raise OSError("Unavailable request")
    if info.st_size > _MAX_REQUEST or info.st_nlink != 1:
        raise ValueError("Oversized or linked request")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as fh:
        after = os.fstat(fh.fileno())
        if not stat.S_ISREG(after.st_mode) or not os.path.samestat(info, after):
            raise OSError("Queue item changed")
        raw = fh.read(_MAX_REQUEST + 1)
    if len(raw) > _MAX_REQUEST:
        raise ValueError("Oversized request")
    data = json.loads(raw)
    if not isinstance(data, dict) or data.get("schema_version", 1) != 1:
        raise ValueError("Invalid request")
    return data, hashlib.sha256(raw).hexdigest()


def request_id(path: Path, doc: dict[str, Any], key: str) -> str:
    value = doc.get(key, path.stem)
    if not isinstance(value, str) or value != path.stem or not _ID.fullmatch(value):
        raise ValueError("Invalid request identifier")
    return value


def archive_request(path: Path, *, failed: bool = False) -> None:
    folder = path.parent / ("failed" if failed else "processed")
    assert_no_symlink(folder)
    folder.mkdir(exist_ok=True, mode=0o700)
    dest = folder / path.name
    if dest.exists() or dest.is_symlink():
        dest = folder / f"duplicate-{uuid.uuid4().hex}.json"
    os.replace(path, dest)
