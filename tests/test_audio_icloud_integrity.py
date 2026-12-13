"""Transport identity, residency and privacy checks for REC-61 / REC-87 / REC-219."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from context_collectors.audio import AudioCollector, AudioPaths
from context_collectors.runtime import DirectHubSink, HubCheckpointStore
from context_hub.store import HubStore

SEGMENT = "aaaaaaa1-5e6f-4789-a000-000000000001"
T0 = 1796950000000


def _sidecar(directory, stem="a", **fields):
    directory.mkdir(parents=True, exist_ok=True)
    p = directory / f"{stem}.json"
    p.write_text(
        json.dumps(
            {
                "id": SEGMENT,
                "startedAt": T0,
                "endedAt": T0 + 60000,
                "sourceDevice": "iphone",
                "transcript": "review the amber garden",
                **fields,
            }
        )
    )
    return p


def _rig(tmp_path):
    root = tmp_path / "Recordings"
    paths = AudioPaths(inbox_dir=tmp_path / "inbox", icloud_recordings_dirs=[root])
    store = HubStore(tmp_path / "store")
    return (
        root / "2026-12-11",
        AudioCollector(paths, asr_mode="existing_only"),
        DirectHubSink(store),
        HubCheckpointStore(store),
    )


def _voices(sink):
    with sink.store._tx() as db:
        return [
            dict(r)
            for r in db.execute(
                "SELECT id,source_id,body_text,privacy_tier,event_json FROM raw_events WHERE source='voice' AND deleted=0"
            )
        ]


def test_icloud_dataless_normal_filenames_skipped_before_read(tmp_path, monkeypatch):
    day, collector, sink, cp = _rig(tmp_path)
    sidecar = _sidecar(day)
    audio = day / "a.m4a"
    audio.write_bytes(b"synthetic")
    (day / ".evicted.json.icloud").write_bytes(b"stub")
    original = Path.stat

    class Dataless:
        st_flags = 0x40000060

        def __init__(self, info):
            self.info = info

        def __getattr__(self, name):
            return getattr(self.info, name)

    def stat(path, **kwargs):
        value = original(path, **kwargs)
        return Dataless(value) if path in (sidecar, audio) else value

    with monkeypatch.context() as patch:
        patch.setattr(Path, "stat", stat)
        summary = collector.doctor()["icloud_recordings"][0]
        assert summary["metadata_pending_download"] == 2
        assert summary["audio_pending_download"] == 1
        result = collector.sync(sink, cp)
        assert result.status == "degraded" and "waiting for iCloud metadata" in result.message
        assert result.created == 0 and "icloud_pending_download=2" in result.message
        assert not cp.get_all("audio")
    recovered = collector.sync(sink, cp)
    assert recovered.created == 1 and recovered.status == "ok"


def test_icloud_same_segment_via_companion_not_reimported_or_declassified(tmp_path):
    day, collector, sink, cp = _rig(tmp_path)
    _sidecar(tmp_path / "inbox", id=SEGMENT.upper(), privacyTier="local_only")
    assert collector.sync(sink, cp).created == 1
    first = _voices(sink)[0]
    _sidecar(day, transcript="another ASR rendering")
    assert collector.sync(sink, cp).created == 0
    assert _voices(sink) == [first]
    assert first["privacy_tier"] == "local_only"


def test_privacy_only_revision_overrides_unchanged_hash_and_cannot_be_relaxed_by_reimport(tmp_path):
    day, collector, sink, cp = _rig(tmp_path)
    _sidecar(day)
    assert collector.sync(sink, cp).created == 1
    _sidecar(day, privacyTier="local_only")
    collector.sync(sink, cp)
    assert _voices(sink)[0]["privacy_tier"] == "local_only"
    _sidecar(day, transcript="later transcript", privacyTier="shareable")
    collector.sync(sink, cp)
    assert _voices(sink)[0]["privacy_tier"] == "local_only"


def test_late_private_overlap_tightens_previous_capture(tmp_path):
    day, collector, sink, cp = _rig(tmp_path)
    _sidecar(day)
    assert collector.sync(sink, cp).created == 1
    _sidecar(day, "b", id="b", sourceDevice="watch", privacyTier="local_only")
    collector.sync(sink, cp)
    assert [v["privacy_tier"] for v in _voices(sink)] == ["local_only"]


def test_metadata_checkpoint_does_not_hide_late_text_or_partial_audio(tmp_path):
    day, collector, sink, cp = _rig(tmp_path)
    sidecar = _sidecar(day, transcript=None, speechRatio=0.01)
    assert collector.sync(sink, cp).created == 0
    sidecar.with_suffix(".txt").write_text("an authorized correction after a silent detector")
    assert collector.sync(sink, cp).created == 1
    payload = b"complete-asset"
    _sidecar(day, "b", id="b", sha256=hashlib.sha256(payload).hexdigest(), byteCount=len(payload))
    (day / "b.m4a").write_bytes(b"partial")
    assert collector.sync(sink, cp).created == 0
    (day / "b.m4a").write_bytes(b"x" * len(payload))
    assert collector.sync(sink, cp).created == 0
    (day / "b.m4a").write_bytes(payload)
    assert collector.sync(sink, cp).created == 1


def test_failed_emit_preserves_retry_for_both_transports(tmp_path, monkeypatch):
    day, collector, sink, cp = _rig(tmp_path)
    _sidecar(tmp_path / "inbox")
    _sidecar(day, "b", id="b")
    _sidecar(day, "c", id="c", sourceDevice="watch")

    def fail(*args):
        raise OSError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(sink, "emit_batch", fail)
        with pytest.raises(OSError):
            collector.sync(sink, cp)
    assert cp.get_all("audio") == {}
    assert collector.sync(sink, cp).created == 2
    assert collector.sync(sink, cp).created == 0


def test_workbench_audio_upload_creates_a_real_retryable_private_receipt(tmp_path, monkeypatch):
    import base64

    from fastapi.testclient import TestClient

    from context_collectors.audio import ASRResult
    from context_eval.workbench import create_workbench_app

    monkeypatch.delenv("CONTEXT_AUDIO_INBOX_DIR", raising=False)
    monkeypatch.setattr(AudioCollector, "_get_transcriber", lambda _: None)
    app = create_workbench_app(tmp_path)
    client = TestClient(app)
    body = {
        "filename": "sample.wav",
        "privacy_tier": "local_only",
        "content_b64": base64.b64encode(b"mock audio").decode(),
    }
    res = client.post("/api/channels/voice/upload", json=body)
    assert res.status_code == 200
    assert "skipped_no_asr=1" in res.json()["report"]["message"]
    (receipt,) = (tmp_path / "inbox" / "audio").glob("*.json")
    assert json.loads(receipt.read_text())["privacyTier"] == "local_only"

    class Offline:
        engine_name = "test-stub"

        def transcribe_file(self, path):
            assert path.read_bytes() == b"mock audio"
            return ASRResult(text="tomorrow we meet in the garden", audio_seconds=4)

    monkeypatch.setattr(AudioCollector, "_get_transcriber", lambda _: Offline())
    res = client.post("/api/channels/voice/upload", json={**body, "privacy_tier": "shareable"})
    assert res.json()["report"]["created"] == 1
    store = HubStore(tmp_path)
    voices = _voices(DirectHubSink(store))
    assert len(voices) == 1 and voices[0]["privacy_tier"] == "local_only"
    assert json.loads(voices[0]["event_json"])["context"]["duration_seconds"] == 4
    assert client.post("/api/channels/voice/upload", json=body).json()["report"]["created"] == 0
    store.close()


def test_short_overlap_cannot_discard_longer_unique_audio():
    from context_collectors.audio.collector import deduplicate_overlapping_device_segments

    captures = [
        dict(
            recording_id="a",
            t_start=T0,
            t_end=T0 + 60_000,
            score=11000,
            source_device="apple_watch",
        ),
        dict(recording_id="b", t_start=T0, t_end=T0 + 600_000, score=90, source_device="iphone"),
    ]
    winners, _, _ = deduplicate_overlapping_device_segments(captures)
    assert {w["recording_id"] for w in winners} == {"a", "b"}


@pytest.mark.parametrize(
    "bad_mark", [{"offsetSeconds": True}, {"offset": -1}, {"offsetSeconds": 62.0}, {"data": 1}]
)
def test_invalid_marker_does_not_bypass_silence_filter(tmp_path, bad_mark):
    day, collector, sink, cp = _rig(tmp_path)
    _sidecar(day, transcript=None, speechRatio=0.01, markers=[bad_mark])
    result = collector.sync(sink, cp)
    assert result.created == 0 and "silence_skipped=1" in str(result)


@pytest.mark.parametrize("replayed", [SEGMENT.lower(), SEGMENT.upper()])
def test_mixed_case_recording_has_one_identity_across_transports(tmp_path, replayed):
    day, collector, sink, cp = _rig(tmp_path)
    mixed = "A" + SEGMENT[1:]
    _sidecar(tmp_path / "inbox", id=mixed, privacyTier="local_only")
    assert collector.sync(sink, cp).created == 1
    (first,) = _voices(sink)
    _sidecar(day, id=replayed, transcript="different transcription")
    assert collector.sync(sink, cp).created == 0
    assert _voices(sink) == [first]
    assert sink.store.delete_raw_by_source("voice", "record-for-agent/icloud-drive", replayed)[
        "deleted"
    ]
    assert not _voices(sink)
    _sidecar(day, id=SEGMENT.swapcase(), transcript="retry once more")
    collector.sync(sink, cp)
    assert not _voices(sink)


def test_mixed_case_tombstone_blocks_replay_even_if_dates_change(tmp_path):
    day, collector, sink, cp = _rig(tmp_path)
    _sidecar(day, id="A" + SEGMENT[1:])
    assert collector.sync(sink, cp).created == 1
    sink.store.delete_raw(_voices(sink)[0]["id"])
    _sidecar(day, startedAt=T0 + 120000, endedAt=T0 + 180000)
    collector.sync(sink, cp)
    assert not _voices(sink)


def test_withdrawal_by_other_transport_applies_to_same_recording_only(tmp_path):
    day, collector, sink, cp = _rig(tmp_path)
    _sidecar(day)
    _sidecar(day, "b", id="unrelated")
    assert collector.sync(sink, cp).created == 2
    assert not sink.store.delete_raw_by_source("voice", "unrelated", SEGMENT)["deleted"]
    assert sink.store.delete_raw_by_source("voice", "record-for-agent/library", SEGMENT)["deleted"]
    assert [r["source_id"] for r in _voices(sink)] == ["unrelated"]


def test_legacy_case_duplicates_are_withdrawn_together(tmp_path):
    day, collector, sink, cp = _rig(tmp_path)
    _sidecar(day, id=SEGMENT)
    _sidecar(day, "b", id="legacy-copy")
    assert collector.sync(sink, cp).created == 2
    ids = [v["id"] for v in _voices(sink)]
    with sink.store._tx(True) as db:
        db.execute(
            """UPDATE raw_events SET source_id=?, event_json=json_set(event_json, '$.provenance.source_id', ?)
               WHERE source='voice' AND source_id='legacy-copy'""",
            (SEGMENT.upper(), SEGMENT.upper()),
        )
    for key in ids:
        sink.store.remember_from_agent(
            title="Synthetic review",
            body="review the amber garden",
            kind="fact",
            evidence_ids=[key],
        )
    assert sink.store.list_memories(agent=True)
    assert sink.store.delete_raw_by_source("voice", "record-for-agent/library", SEGMENT)["deleted"]
    assert not _voices(sink) and not sink.store.list_memories(agent=True)
    assert not sink.store.delete_raw_by_source("voice", "record-for-agent/library", SEGMENT)[
        "deleted"
    ]
