"""Equivalent simultaneous captures should agree regardless of delivery order."""

import json

import pytest

from context_collectors.audio import AudioCollector, AudioPaths
from context_collectors.runtime import DirectHubSink, HubCheckpointStore
from context_hub.mcp_server import execute_expand
from context_hub.mobile_export import export_mobile_snapshot
from context_hub.store import HubStore, HubStoreError

T0 = 1796950000000
WINDOW = 60000
TRANSPORT = "record-for-agent/icloud-drive"
LOW = "低信噪比的版本，识别为周三交书稿。"
HIGH = "高信噪比的版本，确认是周四交书稿。"


def manifest(name, device, text, snr, **extra):
    return dict(
        id=name,
        startedAt=T0,
        endedAt=T0 + WINDOW,
        sourceDevice=device,
        transcript=text,
        snrDb=snr,
        timeZone="Asia/Shanghai",
        **extra,
    )


@pytest.fixture
def rig(tmp_path):
    root = tmp_path / "Recordings"
    day = root / "2026-12-11"
    day.mkdir(parents=True)
    store = HubStore(tmp_path / "db")
    sink = DirectHubSink(store)
    cp = HubCheckpointStore(store)
    collector = AudioCollector(
        paths=AudioPaths(icloud_recordings_dirs=[root]), asr_mode="existing_only"
    )

    def sync(*entries):
        for item in entries:
            (day / (item["id"] + ".json")).write_text(json.dumps(item))
        result = collector.sync(sink, cp)
        assert not result.skipped_errors

    try:
        yield store, sync
    finally:
        store.close()


def voices(store):
    with store._tx(False) as db:
        return [
            dict(r)
            for r in db.execute("SELECT * FROM raw_events WHERE source='voice' AND deleted=0")
        ]


@pytest.mark.parametrize("arrival", ["together", "watch_first", "phone_first"])
@pytest.mark.parametrize("better", ["iphone", "apple_watch"])
def test_later_better_recording_wins_without_changing_evidence_identity(
    rig, tmp_path, arrival, better
):
    store, sync = rig
    watch = manifest(
        "w",
        "apple_watch",
        HIGH if better == "apple_watch" else LOW,
        25 if better == "apple_watch" else 3,
    )
    phone = manifest(
        "p", "iphone", HIGH if better == "iphone" else LOW, 25 if better == "iphone" else 3
    )
    winner = "p" if better == "iphone" else "w"
    if arrival == "together":
        sync(watch, phone)
        key = voices(store)[0]["id"]
    else:
        first, second = (phone, watch) if arrival == "phone_first" else (watch, phone)
        sync(first)
        key = voices(store)[0]["id"]
        if first["id"] != winner:
            store.remember_from_agent(title="交付日期", body=LOW, kind="fact", evidence_ids=[key])
        sync(second)
        assert not store.list_memories(agent=True)
    rows = voices(store)
    assert len(rows) == 1 and rows[0]["id"] == key
    row = rows[0]
    assert row["body_text"] == HIGH and row["source_id"] == winner
    out = execute_expand(store, item_id=key)
    assert HIGH in str(out) and LOW not in str(out)
    ctx = out["record"]["context"]
    assert ctx["snr_db"] == 25 and ctx["source_device"] == better
    assert out["record"]["provenance"]["source_id"] == winner
    assert ctx["audio_relative_path"].endswith("/" + winner + ".m4a")
    export_mobile_snapshot(store, tmp_path / "phone")
    day_files = list((tmp_path / "phone").rglob("*.json"))
    assert any(f'"segment_id": "{winner}"' in p.read_text() for p in day_files)
    assert all(LOW not in p.read_text() for p in day_files)
    sync(phone, watch)
    assert voices(store) == rows


def test_old_transport_identity_can_restrict_and_withdraw_its_replacement(rig):
    store, sync = rig
    watch = manifest("oldwatch", "apple_watch", LOW, 3)
    phone = manifest("newphone", "iphone", HIGH, 26)
    sync(watch)
    key = voices(store)[0]["id"]
    sync(phone)
    assert store.get_raw(key)["body_text"] == HIGH
    sync({**watch, "privacyTier": "local_only"})
    assert store.get_raw(key)["privacy"]["tier"] == "local_only"
    assert store.get_raw(key)["privacy"]["locked"]
    assert store.get_raw(key)["body_text"] == HIGH
    assert store.delete_raw_by_source("voice", TRANSPORT, "oldwatch")["deleted"]
    sync({**phone, "transcript": HIGH + "！"}, {**watch, "transcript": LOW + "！"})
    assert voices(store) == []


def test_edited_winner_is_not_overwritten_by_high_snr_or_private_retry(rig):
    store, sync = rig
    sync(manifest("w", "apple_watch", LOW, 4))
    key = voices(store)[0]["id"]
    verified = "周五交书稿，这次已经确认。"
    store.verify_voice_transcript(key, verified_text=verified)
    sync(manifest("p", "iphone", HIGH, 50, privacyTier="local_only"))
    assert len(voices(store)) == 1
    assert store.get_raw(key)["body_text"] == verified
    with pytest.raises(HubStoreError):
        store.get_raw(key, agent=True)


def test_vad_matched_power_snr_does_not_invent_measurements():
    np = pytest.importorskip("numpy")
    from context_collectors.audio.asr import estimate_snr_db

    sr = 16000
    rng = np.random.default_rng(1)
    x = rng.normal(scale=0.01, size=sr * 3).astype(np.float32)
    x[sr : sr * 2] += np.sin(np.arange(sr) * (2 * np.pi * 430 / sr)) * (0.1 * 2**0.5)
    parts = [(1.0, 2.0, x[sr : sr * 2])]
    assert estimate_snr_db(x, sr, parts) == pytest.approx(20.0, abs=1)
    assert estimate_snr_db(x, sr, []) is None
    assert estimate_snr_db(x, sr, [(0.0, 3.0, x)]) is None
    assert estimate_snr_db(x * 0, sr, parts) is None
    x[4] = float("nan")
    assert estimate_snr_db(x, sr, parts) is None


def fragments(*, first_score=25, remaining_score=25, marker=False):
    return [
        dict(
            manifest(
                f"w{i}", "apple_watch", HIGH + str(i), first_score if i == 0 else remaining_score
            ),
            startedAt=T0 + WINDOW * i,
            endedAt=T0 + WINDOW * (i + 1),
            markers=[{"offset": 12}] if i == 0 and marker else [],
        )
        for i in range(10)
    ]


def long_recording(**fields):
    return dict(manifest("p", "iphone", LOW, 12), endedAt=T0 + WINDOW * 10, **fields)


@pytest.mark.parametrize("arrival", ["together", "shorts_first", "long_first"])
def test_complete_asymmetric_recordings_are_represented_once(rig, arrival):
    store, sync = rig
    parts = fragments()
    long = long_recording()
    if arrival == "together":
        sync(long, *parts)
    elif arrival == "shorts_first":
        for part in parts:
            sync(part)
        sync(long)
    else:
        sync(long)
        sync(*parts)
    expected = {"p"} if arrival == "long_first" else {f"w{i}" for i in range(10)}
    assert {r["source_id"] for r in voices(store)} == expected
    assert sum(r["t_end"] - r["t_start"] for r in voices(store)) == WINDOW * 10


@pytest.mark.parametrize("marked", [False, True])
def test_complete_partitions_compare_the_whole_coverage_and_respect_markers(rig, marked):
    store, sync = rig
    sync(long_recording(), *fragments(first_score=25, remaining_score=2, marker=marked))
    expected = {f"w{i}" for i in range(10)} if marked else {"p"}
    assert {r["source_id"] for r in voices(store)} == expected


def test_union_does_not_double_count_overlapping_short_fragments(rig):
    store, sync = rig
    parts = fragments()
    parts[3].update(startedAt=T0, endedAt=T0 + WINDOW)
    sync(*parts, long_recording())
    assert "p" in {r["source_id"] for r in voices(store)}


@pytest.mark.parametrize("late", [False, True])
def test_complete_private_interval_protects_every_short_segment(rig, late):
    store, sync = rig
    parts = fragments()
    private = long_recording(privacyTier="local_only")
    if late:
        sync(*parts)
        sync(private)
    else:
        sync(*parts, private)
    assert len(voices(store)) == 10
    assert {r["privacy_tier"] for r in voices(store)} == {"local_only"}


@pytest.mark.parametrize("ordering", ["first", "together", "last"])
def test_silent_privacy_boundary_survives_vad_and_late_transcript(rig, ordering, tmp_path):
    store, sync = rig
    silent = long_recording(privacyTier="local_only", transcript=None, speechRatio=0.01)
    parts = fragments()
    outside = dict(
        manifest("next", "apple_watch", "边界外的语音", 4),
        startedAt=T0 + WINDOW * 10,
        endedAt=T0 + WINDOW * 11,
    )
    if ordering == "last":
        sync(*parts, outside)
        key = voices(store)[0]["id"]
        store.remember_from_agent(title="私密之前", body=HIGH, kind="fact", evidence_ids=[key])
        sync(silent)
        assert not store.list_memories(agent=True)
    elif ordering == "first":
        sync(silent)
        assert not voices(store)
        sync(*parts, outside)
    else:
        sync(*parts, outside, silent)
    rows = voices(store)
    assert len(rows) == 11
    assert [r["source_id"] for r in rows if r["privacy_tier"] != "local_only"] == ["next"]
    export_mobile_snapshot(store, tmp_path / "mirror")
    assert all(HIGH not in f.read_text() for f in (tmp_path / "mirror").rglob("*.json"))


def test_restriction_on_previously_known_partial_interval_covers_other_mic(rig):
    store, sync = rig
    short = fragments()[0]
    sync(short)
    sync(long_recording())
    assert len(voices(store)) == 2
    sync(dict(short, privacyTier="local_only"))
    assert {r["privacy_tier"] for r in voices(store)} == {"local_only"}


def test_replaying_unseen_peer_after_deletion_cannot_revive_recording(rig):
    store, sync = rig
    sync(manifest("a", "iphone", LOW, 1))
    store.delete_raw(voices(store)[0]["id"])
    sync(manifest("b", "apple_watch", HIGH, 56))
    assert not voices(store)


def test_companion_checkpoint_rechecks_privacy_and_corrections_without_engine_change(rig, tmp_path):
    import sqlite3

    store, _ = rig
    library = tmp_path / "Library"
    library.mkdir()
    collector = AudioCollector(paths=AudioPaths(library_dir=library), asr_mode="existing_only")
    sink = DirectHubSink(store)
    cp = HubCheckpointStore(store)
    with sqlite3.connect(library / "library.sqlite3") as db:
        db.executescript("""
            CREATE TABLE recordings(id PRIMARY KEY, started_at, ended_at, manifest_json, session_id, sequence);
            CREATE TABLE transcripts(recording_id PRIMARY KEY, transcript_json);
        """)
        db.execute("INSERT INTO recordings VALUES('w', ?, ?, '{}', 'day', 1)", (T0, T0 + WINDOW))
        db.execute(
            "INSERT INTO transcripts VALUES('w', ?)", (json.dumps(dict(text=LOW, engine="same")),)
        )
        db.commit()
        assert collector.sync(sink, cp).created == 1
        old = voices(store)[0]
        db.execute(
            "UPDATE transcripts SET transcript_json=?",
            (json.dumps(dict(text=HIGH, engine="same", humanVerified=True)),),
        )
        db.commit()
        collector.sync(sink, cp)
        current = voices(store)[0]
        assert current["id"] == old["id"] and current["body_text"] == HIGH
        assert collector.sync(sink, cp).events_emitted == 0
        db.execute(
            "UPDATE recordings SET manifest_json=?", (json.dumps(dict(privacyTier="local_only")),)
        )
        db.commit()
        collector.sync(sink, cp)
        assert voices(store)[0]["privacy_tier"] == "local_only"
        assert collector.sync(sink, cp).events_emitted == 0


def test_origin_asr_and_old_spans_do_not_survive_in_agent_response(rig):
    store, _ = rig
    raw = store.ingest_event(
        dict(
            source="voice",
            kind="transcript_segment",
            t_start=T0,
            t_end=T0 + WINDOW,
            content={
                "title": LOW,
                "text": LOW,
                "transcript": LOW,
                "spans": [{"start": 2, "text": LOW}],
            },
            context={
                "asr_engine": "other",
                "transcript_status": "machine_asr",
                "original_apple_transcript": "最先到达的旧转写",
            },
            provenance={"connector": TRANSPORT, "source_id": "checked"},
        )
    )["event"]["id"]
    store.verify_voice_transcript(raw, verified_text=HIGH)
    result = str(execute_expand(store, item_id=raw))
    assert "最先到达的旧转写" not in result and LOW not in result and HIGH in result
    assert "最先到达的旧转写" in str(store.get_raw(raw, agent=False))


def test_same_text_late_ambient_tag_quarantines_its_prior_memory(rig, tmp_path):
    store, sync = rig
    old = manifest("early", "apple_watch", HIGH, 18)
    sync(old)
    key = voices(store)[0]["id"]
    store.remember_from_agent(title="交付日期", body=HIGH, kind="fact", evidence_ids=[key])
    assert store.list_memories(agent=True)
    sync(dict(old, ambientMedia=True))
    assert store.get_raw(key)["context"]["ambient_media"] is True
    assert not store.list_memories(agent=True)
    export_mobile_snapshot(store, tmp_path / "mobile")
    assert all(HIGH not in f.read_text() for f in (tmp_path / "mobile").rglob("*.json"))


def test_same_text_owner_verification_survives_later_retry(rig):
    store, sync = rig
    old = manifest("verified", "apple_watch", HIGH, 14)
    sync(old)
    sync(dict(old, humanVerified=True))
    key = voices(store)[0]["id"]
    assert store.get_raw(key)["context"]["transcript_status"] == "human_verified"
    sync(dict(old, transcript=LOW))
    assert store.get_raw(key)["body_text"] == HIGH


def test_unknown_or_conflicting_privacy_fields_default_private(rig):
    store, sync = rig
    sync(manifest("a", "apple_watch", HIGH, 14, privacyTier="shareable", privacy_tier="local_only"))
    assert voices(store)[0]["privacy_tier"] == "local_only"


def mobile_private(store, tmp_path, segment):
    from context_hub.mobile_feedback import process_mobile_feedback_queues

    root = tmp_path / "bridge"
    path = root / "privacy_overrides" / "request.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(dict(override_id="request", segment_id=segment, privacy_tier="local_only"))
    )
    return process_mobile_feedback_queues(store, root)


@pytest.mark.parametrize("arrival", ["prior", "upgraded", "same_batch", "later", "exact"])
def test_mobile_withdrawal_covers_both_microphones_and_retries(rig, tmp_path, arrival):
    store, sync = rig
    watch = manifest("OldWatch", "apple_watch", LOW, 3)
    phone = manifest("NewPhone", "iphone", HIGH, 30)
    outside = dict(
        manifest("outside", "apple_watch", "公开的下一段", 15),
        startedAt=T0 + WINDOW,
        endedAt=T0 + 2 * WINDOW,
    )
    if arrival == "prior":
        assert mobile_private(store, tmp_path, "OLDWATCH")["privacy_pending_segment"] == 1
        sync(watch)
        assert voices(store)[0]["privacy_tier"] == "local_only"
        sync(phone)
    elif arrival == "upgraded":
        sync(watch)
        sync(phone)
    elif arrival == "later":
        sync(phone)
        sync(watch)
    else:
        sync(watch, phone)
    key = voices(store)[0]["id"]
    assert len(voices(store)) == 1
    if arrival != "prior":
        store.remember_from_agent(title="交付日期", body=HIGH, kind="fact", evidence_ids=[key])
        assert store.list_memories(agent=True)
    sync(outside)
    before = next(r for r in voices(store) if r["source_id"] == "outside")
    segment = "newphone" if arrival == "exact" else "OLDWATCH"
    report = mobile_private(store, tmp_path, segment)
    assert report["privacy_downgraded"] == 1
    assert store.get_raw(key)["privacy"]["tier"] == "local_only"
    assert store.get_raw(key)["privacy"]["locked"]
    assert not store.list_memories(agent=True)
    with pytest.raises(HubStoreError):
        store.get_raw(key, agent=True)
    after = voices(store)
    assert before in after
    assert mobile_private(store, tmp_path, segment)["privacy_downgraded"] == 1
    assert voices(store) == after
    sync(dict(watch, transcript=LOW + "。"), dict(phone, transcript=HIGH + "。"))
    assert {r["id"] for r in voices(store) if r["privacy_tier"] != "local_only"} == {before["id"]}
    export_mobile_snapshot(store, tmp_path / "snapshot")
    assert all(HIGH not in f.read_text() for f in (tmp_path / "snapshot").rglob("*.json"))


@pytest.mark.parametrize("arrival", ["same", "shorts", "long", "silent"])
def test_mobile_withdrawal_handles_asymmetric_boundaries(rig, tmp_path, arrival):
    store, sync = rig
    parts = fragments()
    long = long_recording()
    if arrival == "same":
        sync(long, *parts)
    elif arrival == "shorts":
        sync(*parts)
        sync(long)
    elif arrival == "long":
        sync(long)
        sync(*parts)
    else:
        sync(*parts, dict(long, transcript=None, speechRatio=0.01))
    expected = 1 if arrival == "long" else 10
    assert len(voices(store)) == expected
    report = mobile_private(store, tmp_path, "W4" if arrival == "long" else "P")
    assert report["privacy_downgraded"] == 1
    assert len(voices(store)) == expected
    assert all(row["privacy_tier"] == "local_only" for row in voices(store))


def test_prior_withdrawal_protects_the_very_first_mixed_import(rig, tmp_path):
    store, sync = rig
    assert mobile_private(store, tmp_path, "P")["privacy_pending_segment"] == 1
    assert not (tmp_path / "bridge/privacy_receipts/request.json").exists()
    sync(long_recording(), *fragments())
    assert len(voices(store)) == 10
    assert not store.list_raw(sources=["voice"], agent=True)
    assert all(json.loads(r["event_json"])["privacy"]["locked"] for r in voices(store))
    assert mobile_private(store, tmp_path, "P")["privacy_downgraded"] == 1
    assert not store.list_raw(sources=["voice"], agent=True)


@pytest.mark.parametrize("silent", [True, False])
def test_old_suppressed_sidecar_checkpoint_is_repaired_once(rig, tmp_path, silent):
    store, sync = rig
    other = long_recording()
    if silent:
        other.update(transcript=None, speechRatio=0.01)
    sync(*fragments(), other)
    checkpoint = next(
        cp
        for cp in store.list_collector_checkpoints("audio")
        if cp["cursor"].get("recording_id") == "p"
    )
    key = checkpoint["source_key"]
    with store._tx(True) as conn:
        conn.execute("DELETE FROM voice_capture_windows")
        conn.execute(
            "UPDATE collector_checkpoints SET cursor_json=json_remove(cursor_json,'$.coverage_checked') WHERE source_key=?",
            (key,),
        )
    original = voices(store)
    assert mobile_private(store, tmp_path, "p")["privacy_pending_segment"] == 1
    sync()
    assert {row["id"] for row in voices(store)} == {row["id"] for row in original}
    assert all(r["privacy_tier"] == "local_only" for r in voices(store))
    assert mobile_private(store, tmp_path, "p")["privacy_downgraded"] == 1
    after = store.get_collector_checkpoint("audio", key)
    assert after["cursor"]["coverage_checked"]
    sync()
    assert store.get_collector_checkpoint("audio", key) == after


@pytest.mark.parametrize("fault", ["start", "private", "connector", "payload", "length"])
def test_coverage_controls_refuse_non_native_or_invalid_payloads(rig, fault):
    store, _ = rig
    data = dict(
        source="voice",
        kind="recording_coverage",
        t_start=T0,
        t_end=T0 + WINDOW,
        provenance={"connector": TRANSPORT, "source_id": "older"},
        privacy={"tier": "local_only", "locked": True},
    )
    if fault == "private":
        data["privacy"]["tier"] = "shareable"
    elif fault == "start":
        data["t_start"] = 0
    elif fault == "connector":
        data["provenance"]["connector"] = "unrelated"
    elif fault == "payload":
        data["content"] = dict(text="Should never be archived.")
    elif fault == "length":
        data["t_end"] = T0 + 86_400_001
    with pytest.raises(HubStoreError):
        store.ingest_event(data)
    assert not voices(store)
    with store._tx(False) as conn:
        assert not conn.execute("SELECT * FROM voice_capture_windows").fetchall()


def test_mobile_privacy_receipt_is_bound_to_request_and_target_without_voice(rig, tmp_path):
    import hashlib

    store, sync = rig
    sync(manifest("OldWatch", "apple_watch", LOW, 3))
    assert mobile_private(store, tmp_path, "OLDWATCH")["privacy_downgraded"] == 1
    receipt = tmp_path / "bridge/privacy_receipts/request.json"
    doc = json.loads(receipt.read_text())
    assert doc["request_id"] == "request" and doc["status"] == "restricted"
    assert doc["target_sha256"] == hashlib.sha256(b"request\0oldwatch").hexdigest()
    assert set(doc) == {"request_id", "status", "target_sha256", "completed_at_ms"}
    assert LOW not in receipt.read_text()
    assert "oldwatch" not in receipt.read_text().lower()
    receipt.unlink()
    before = voices(store)
    assert mobile_private(store, tmp_path, "oldwatch")["privacy_downgraded"] == 1
    assert (
        voices(store) == before
        and json.loads(receipt.read_text())["target_sha256"] == doc["target_sha256"]
    )


def test_mobile_privacy_cannot_write_feedback_to_a_linked_receipt_folder(rig, tmp_path):
    store, sync = rig
    sync(manifest("watch", "apple_watch", LOW, 3))
    path = tmp_path / "bridge/privacy_receipts"
    path.parent.mkdir()
    elsewhere = tmp_path / "external"
    elsewhere.mkdir()
    path.symlink_to(elsewhere, target_is_directory=True)
    report = mobile_private(store, tmp_path, "watch")
    assert not report["ok"] and not list(elsewhere.iterdir())
    assert not store.list_raw(sources=["voice"], agent=True)
    assert (tmp_path / "bridge/privacy_overrides/request.json").is_file()
