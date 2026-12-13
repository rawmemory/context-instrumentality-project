"""Tests for native iCloud Drive audio scanning, privacy propagation, and dual-device overlap deduplication (REC-219)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from context_collectors.audio.collector import (
    AudioCollector,
    AudioPaths,
    deduplicate_overlapping_device_segments,
    discover_icloud_recordings_dirs,
)
from context_collectors.runtime import CheckpointBackend, HubSink
from context_hub.models import RawEventIn


class _MemorySink(HubSink):
    def __init__(self) -> None:
        self.events: list[RawEventIn] = []
        self.coverage: list[RawEventIn] = []

    def emit_batch(self, collector: str, events: list[RawEventIn]) -> dict[str, int]:
        receipts = [event for event in events if event.kind == "recording_coverage"]
        self.coverage.extend(receipts)
        self.events.extend(event for event in events if event.kind != "recording_coverage")
        return {"created": len(events) - len(receipts), "existing": len(receipts), "spooled": 0}


class _MemoryCheckpoints(CheckpointBackend):
    def __init__(self) -> None:
        self.data: dict[tuple[str, str], dict[str, Any]] = {}

    def get(self, collector: str, source_key: str) -> dict[str, Any] | None:
        return self.data.get((collector, source_key))

    def put(self, collector: str, source_key: str, **kwargs: Any) -> None:
        self.data[(collector, source_key)] = dict(kwargs)


def _write_icloud_segment(
    day_dir: Path,
    stem: str,
    manifest: dict[str, Any],
    *,
    txt: str | None = None,
    write_m4a: bool = True,
) -> None:
    day_dir.mkdir(parents=True, exist_ok=True)
    (day_dir / f"{stem}.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    if write_m4a:
        (day_dir / f"{stem}.m4a").write_bytes(b"fake-m4a-bytes")
    if txt is not None:
        (day_dir / f"{stem}.txt").write_text(txt, encoding="utf-8")


def test_discover_icloud_recordings_dirs_env_and_home(tmp_path: Path, monkeypatch: Any) -> None:
    rec_dir = tmp_path / "Library" / "Mobile Documents" / "iCloud~app~rawmemory~RecordForAgent~beta" / "Documents" / "Recordings"
    rec_dir.mkdir(parents=True)
    monkeypatch.delenv("CONTEXT_AUDIO_ICLOUD_DIR", raising=False)
    found = discover_icloud_recordings_dirs(home=tmp_path)
    assert found == [rec_dir]

    custom = tmp_path / "custom-icloud"
    custom.mkdir()
    monkeypatch.setenv("CONTEXT_AUDIO_ICLOUD_DIR", str(custom))
    assert discover_icloud_recordings_dirs(home=tmp_path) == [custom]


def test_dual_device_overlap_dedup_keeps_stronger_and_skips_duplicate(tmp_path: Path) -> None:
    rec_root = tmp_path / "Recordings"
    day_dir = rec_root / "2026-12-11"
    t0 = 1_796_970_000_000
    t1 = t0 + 600_000  # 10 min

    # iPhone always-on segment with richer transcript
    _write_icloud_segment(
        day_dir,
        "14-00-00_001_aaaaaaaa",
        {
            "id": "aaaaaaaa-0000-0000-0000-000000000001",
            "sessionID": "sess-iphone",
            "sequence": 1,
            "startedAt": t0,
            "endedAt": t1,
            "sourceDevice": "iphone",
            "captureMode": "alwaysOn",
            "speechRatio": 0.42,
            "coarseLocationLabel": "公司",
            "sha256": "abc1",
            "byteCount": 14,
            "transcript": "我们先做进 Record for Agent 2.0 版本，底层模块化保留独立 Raw Memory App 的可能性。",
        },
    )
    # Apple Watch overlapping same 10-min window with shorter transcript
    _write_icloud_segment(
        day_dir,
        "14-00-05_001_bbbbbbbb",
        {
            "id": "bbbbbbbb-0000-0000-0000-000000000002",
            "sessionID": "sess-watch",
            "sequence": 1,
            "startedAt": t0 + 5_000,
            "endedAt": t1 - 5_000,
            "sourceDevice": "apple_watch",
            "captureMode": "manual",
            "sha256": "abc2",
            "byteCount": 14,
            "transcript": "先做进 2.0 版本",
        },
    )
    # Pure silence segment (speechRatio < 0.05, no markers, no text) -> skipped cleanly
    _write_icloud_segment(
        day_dir,
        "14-10-00_002_cccccccc",
        {
            "id": "cccccccc-0000-0000-0000-000000000003",
            "sessionID": "sess-iphone",
            "sequence": 2,
            "startedAt": t1,
            "endedAt": t1 + 600_000,
            "sourceDevice": "iphone",
            "captureMode": "alwaysOn",
            "speechRatio": 0.01,
            "sha256": "abc3",
            "byteCount": 14,
        },
    )
    # Evicted iCloud placeholder must be ignored without throwing
    (day_dir / ".14-20-00_003_dddddddd.json.icloud").write_bytes(b"placeholder")

    # Local-only private segment must preserve privacy tier
    _write_icloud_segment(
        day_dir,
        "14-30-00_004_eeeeeeee",
        {
            "id": "eeeeeeee-0000-0000-0000-000000000004",
            "sessionID": "sess-iphone",
            "sequence": 4,
            "startedAt": t1 + 1_200_000,
            "endedAt": t1 + 1_800_000,
            "sourceDevice": "iphone",
            "captureMode": "alwaysOn",
            "privacyTier": "local_only",
            "sha256": "abc4",
            "byteCount": 14,
        },
        txt="这是一段私密家庭对话，不要暴露给 Agent。",
    )

    collector = AudioCollector(
        paths=AudioPaths(library_dir=None, inbox_dir=None, icloud_recordings_dirs=[rec_root]),
        asr_mode="existing_only",
    )
    sink = _MemorySink()
    cps = _MemoryCheckpoints()
    report = collector.sync(sink, cps)

    # Exactly 2 events emitted: winner iPhone segment + non-overlapping private segment (0 duplicates!)
    assert report.created == 2
    assert len(sink.events) == 2
    assert "bbbbbbbb-0000-0000-0000-000000000002" in {r.provenance.source_id for r in sink.coverage}
    assert all(not r.content and not r.context and r.location is None for r in sink.coverage)
    assert all(r.privacy.locked and r.privacy.tier == "local_only" for r in sink.coverage)
    ids = {ev.provenance.source_id for ev in sink.events}
    assert "aaaaaaaa-0000-0000-0000-000000000001" in ids
    assert "bbbbbbbb-0000-0000-0000-000000000002" not in ids
    assert "eeeeeeee-0000-0000-0000-000000000004" in ids

    by_id = {ev.provenance.source_id: ev for ev in sink.events}
    win = by_id["aaaaaaaa-0000-0000-0000-000000000001"]
    assert win.context["source_device"] == "iphone"
    assert win.context["capture_mode"] == "alwaysOn"
    assert win.context["coarse_location_label"] == "公司"
    assert win.context["audio_relative_path"] == "Recordings/2026-12-11/14-00-00_001_aaaaaaaa.m4a"
    assert win.privacy.tier is None

    priv = by_id["eeeeeeee-0000-0000-0000-000000000004"]
    assert priv.privacy.tier == "local_only"
    assert priv.privacy.locked is True

    # Second sync pass with a late-arriving overlapping Watch segment is ALSO deduplicated cross-pass!
    _write_icloud_segment(
        day_dir,
        "14-00-10_009_ffffffff",
        {
            "id": "ffffffff-0000-0000-0000-000000000009",
            "sessionID": "sess-watch-late",
            "sequence": 9,
            "startedAt": t0 + 10_000,
            "endedAt": t1 - 10_000,
            "sourceDevice": "apple_watch",
            "sha256": "abc9",
            "byteCount": 14,
            "transcript": "迟到的重叠手表片段",
        },
    )
    report2 = collector.sync(sink, cps)
    assert report2.created == 0
    assert "dedup_skipped=1" in report2.message


def test_deduplicate_prefers_marked_watch_segment_over_unmarked_iphone() -> None:
    t0 = 1_796_970_000_000
    cands = [
        {"recording_id": "ip1", "source_device": "iphone", "t_start": t0, "t_end": t0 + 60_000, "score": 120.5},
        {"recording_id": "aw1", "source_device": "apple_watch", "t_start": t0, "t_end": t0 + 60_000, "score": 10_080.0},
    ]
    winners, sup, _ = deduplicate_overlapping_device_segments(cands)
    assert [w["recording_id"] for w in winners] == ["aw1"]
    assert len(sup) == 1 and sup[0]["recording_id"] == "ip1" and sup[0]["superseded_by"] == "aw1"
