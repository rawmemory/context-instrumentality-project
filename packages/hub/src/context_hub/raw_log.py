"""L0 Immutable Append-Only Raw Event Archive (HPI-inspired replayable storage)."""

from __future__ import annotations

import datetime
import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any


class RawLog:
    """Append-only raw JSONL archive partitioned by UTC date and source channel."""

    def __init__(self, root: Path, *, create: bool = True):
        self.root = Path(root)
        if create:
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.tombstones_path = self.root / "_tombstones.jsonl"

    def _bucket_path(self, source: str, t_start_ms: int) -> Path:
        dt = datetime.datetime.fromtimestamp(max(0, t_start_ms) / 1000.0, tz=datetime.UTC)
        safe_source = source.replace("/", "_").replace("..", "_")
        folder = self.root / f"{dt.year:04d}" / f"{dt.month:02d}" / f"{dt.day:02d}"
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        return folder / f"{safe_source}.jsonl"

    def append(self, event: dict[str, Any]) -> Path:
        path = self._bucket_path(event["source"], int(event["t_start"]))
        line = json.dumps(event, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
        with path.open("a", encoding="utf-8") as fh:
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())
        return path

    def record_tombstone(self, event_id: str, deleted_at_ms: int) -> None:
        entry = {"id": event_id, "deleted_at": deleted_at_ms}
        line = json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n"
        with self.tombstones_path.open("a", encoding="utf-8") as fh:
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())

    @staticmethod
    def _records(path: Path) -> Iterator[dict[str, Any]]:
        # Never commit a partial replay or silently forget a withdrawal.
        with path.open("r", encoding="utf-8") as fh:
            for number, line in enumerate(fh, 1):
                if not line.strip():
                    continue
                try:
                    record = json.loads(line)
                except ValueError as exc:
                    raise ValueError(f"Invalid JSON at {path.name}:{number}") from exc
                if not isinstance(record, dict) or not isinstance(record.get("id"), str) or not record["id"]:
                    raise ValueError(f"Missing record ID at {path.name}:{number}")
                yield record

    def deleted_ids(self) -> set[str]:
        if not self.tombstones_path.exists():
            return set()
        ids: set[str] = set()
        for record in self._records(self.tombstones_path):
            if type(record.get("deleted_at")) is not int:
                raise ValueError("Invalid deletion time in _tombstones.jsonl")
            ids.add(record["id"])
        return ids

    def iter_events(self, *, tombstones: set[str] | None = None) -> Iterator[dict[str, Any]]:
        """Stream all non-tombstoned raw events in chronological file order for L1 rebuild."""
        if tombstones is None:
            tombstones = self.deleted_ids()
        for path in sorted(self.root.rglob("*.jsonl")):
            if path.name.startswith("_"):
                continue
            for event in self._records(path):
                if event["id"] not in tombstones:
                    yield event
