"""Publish only locally owned snapshot files. A cloud manifest is never a deletion list."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

from .atomic_io import atomic_write_json
from .cloud_files import local_file_stat
from .store import HubStoreError

_MANIFEST = "snapshot_manifest.json"
_OUTPUT = re.compile(
    r"(?:MEMORY\.md|memory_v2\.json|mobile_fts\.sqlite|snapshot_manifest\.json|"
    r"people/[\w-]+\.md|timeline/\d{4}-\d{2}-\d{2}\.json)"
)


def assert_no_symlink(path: Path) -> None:
    if any(p.is_symlink() for p in (*reversed(path.parents), path)):
        raise HubStoreError("Refusing to follow symlink in mobile path", 400)


def _copy_atomic(src: Path, dest: Path) -> None:
    assert_no_symlink(dest)
    dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(dir=dest.parent, prefix=".rmsync-")
    try:
        with os.fdopen(fd, "wb") as out, src.open("rb") as inp:
            shutil.copyfileobj(inp, out)
            out.flush()
            os.fsync(out.fileno())
        os.replace(name, dest)
    finally:
        Path(name).unlink(missing_ok=True)


def _sha(path: Path) -> str:
    with path.open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def publish_snapshot(data_dir: Path, stage: Path, out: Path) -> dict[str, Any]:
    """Validate all destinations first. Keep a local receipt to recover interrupted publishes."""
    assert_no_symlink(out)
    key = hashlib.sha256(str(out.resolve()).encode()).hexdigest()
    receipt = data_dir / "mobile_exports" / f"{key}.json"
    assert_no_symlink(receipt)
    prior: dict[str, list[str]] = {}
    if receipt.exists():
        prior = json.loads(receipt.read_text("utf-8"))
        if not isinstance(prior, dict) or any(not isinstance(v, list) for v in prior.values()):
            raise HubStoreError("Malformed local mobile export receipt", 409)
    doc = json.loads((stage / _MANIFEST).read_text("utf-8"))
    current = {item["path"]: item["sha256"] for item in doc["files"]}
    current[_MANIFEST] = _sha(stage / _MANIFEST)
    touched = set(prior) | set(current)
    stale = set(prior) - set(current)
    changed = set(current)
    for name in sorted(touched):
        if not _OUTPUT.fullmatch(name):
            raise HubStoreError("Invalid mobile export filename", 400)
        dest = out / name
        assert_no_symlink(dest)
        if not dest.exists():
            continue
        info = local_file_stat(dest)
        if not info or info.st_nlink != 1 or name not in prior:
            raise HubStoreError(f"Unmanaged or unavailable mobile file: {name}", 409)
        digest = _sha(dest)
        if digest not in prior[name]:
            raise HubStoreError(f"Mobile file edited outside Raw Memory: {name}", 409)
        if digest == current.get(name):
            changed.discard(name)
    out.mkdir(parents=True, mode=0o700, exist_ok=True)
    journal = {k: list(dict.fromkeys([*prior.get(k, []), v])) for k, v in current.items()}
    atomic_write_json(receipt, {**prior, **journal})
    for name in sorted(stale):
        target = out / name
        assert_no_symlink(target)
        target.unlink(missing_ok=True)
    for name in sorted(changed - {_MANIFEST}):
        _copy_atomic(stage / name, out / name)
    if _MANIFEST in changed:
        _copy_atomic(stage / _MANIFEST, out / _MANIFEST)
    atomic_write_json(receipt, {name: [value] for name, value in current.items()})
    return {
        "output_dir": str(out),
        "manifest_path": str(out / _MANIFEST),
        "files_written": len(changed),
        "files_pruned": len(stale),
    }
