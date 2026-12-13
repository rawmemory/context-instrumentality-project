"""Keep native pre-transcode receipts separate from locally verified playback media."""

import hashlib
import json

import pytest

from context_collectors.audio import ASRResult, AudioCollector, AudioPaths
from context_collectors.runtime import DirectHubSink, HubCheckpointStore
from context_hub.store import HubStore

SOURCE = b"original watch recording"
PLAYBACK = b"compressed playback"
SOURCE_ID = "6eb4a106-560f-4394-96f0-000000000001"


def sha(data):
    return hashlib.sha256(data).hexdigest()


@pytest.fixture(params=["icloud", "inbox"])
def rig(tmp_path, request):
    root = tmp_path / "Recordings"
    inbox = tmp_path / "Inbox"
    day = root / "2026-12-11" if request.param == "icloud" else inbox
    day.mkdir(parents=True)
    store = HubStore(tmp_path / "hub")
    paths = AudioPaths(inbox_dir=inbox, icloud_recordings_dirs=[root])

    def send(payload=PLAYBACK, transcriber=None, **values):
        manifest = dict(
            schemaVersion=2,
            id=SOURCE_ID,
            startedAt=1796950000000,
            endedAt=1796950060000,
            fileName="segment.m4a",
            sha256=sha(PLAYBACK).upper(),
            byteCount=len(PLAYBACK),
            sourceSHA256=sha(SOURCE).upper(),
            originalByteCount=len(SOURCE),
            transcript="review the amber garden",
        )
        manifest.update(values)
        (day / "segment.json").write_text(json.dumps(manifest))
        audio = day / "segment.m4a"
        if payload is None:
            audio.unlink(missing_ok=True)
        else:
            audio.write_bytes(payload)
        collector = AudioCollector(
            paths, asr_mode="auto" if transcriber else "existing_only", transcriber=transcriber
        )
        return collector.sync(DirectHubSink(store), HubCheckpointStore(store))

    def record():
        with store._tx(False) as db:
            (row,) = db.execute(
                "SELECT id, event_json FROM raw_events WHERE source='voice' AND deleted=0"
            )
        return row["id"], json.loads(row["event_json"])["context"]

    try:
        yield store, send, record
    finally:
        store.close()


def test_receipt_scope_distinguishes_declared_source_and_checked_playback(rig):
    store, send, record = rig
    assert send(None, audio_verification="sha256_verified").created == 1
    key, ctx = record()
    assert ctx["audio_verification"] == "manifest_only"
    assert ctx["source_audio_verification"] == "manifest_only"
    assert ctx["source_audio_sha256"] == sha(SOURCE) and ctx["source_audio_bytes"] == len(SOURCE)
    assert send().updated == 1
    same, ctx = record()
    assert same == key and ctx["audio_verification"] == "sha256_verified"
    assert ctx["source_audio_verification"] == "manifest_only"
    assert ctx["audio_sha256"] == sha(PLAYBACK) and ctx["audio_bytes"] == len(PLAYBACK)
    assert send(sourceSHA256=None, originalByteCount=None).created == 0
    assert record()[1]["source_audio_sha256"] == sha(SOURCE)


@pytest.mark.parametrize(
    "bad",
    [
        dict(schemaVersion="2", sha256="abc"),
        dict(sha256="g" * 64),
        dict(sha256=sha(b"wrong")),
        dict(sha256=None),
        dict(byteCount=None),
        dict(byteCount=len(PLAYBACK) + 1),
        dict(byteCount=float(len(PLAYBACK))),
        dict(byteCount=True, payload=b"x", sha256=sha(b"x")),
    ],
)
def test_malformed_native_receipt_never_reaches_asr_or_consumes_checkpoint(rig, bad):
    store, send, _ = rig

    class Offline:
        engine_name = "synthetic"
        calls = 0

        def transcribe_file(self, path):
            self.calls += 1
            return ASRResult(text="synthetic")

    offline = Offline()
    report = send(**bad, transcriber=offline, transcript="")
    assert not offline.calls and report.skipped_errors == 1 and report.created == 0
    assert not HubCheckpointStore(store).get_all("audio")
    assert send().created == 1


def test_untrusted_original_fields_cannot_impersonate_receipts(rig):
    _, send, record = rig
    assert (
        send(
            sourceSHA256="../private path",
            originalByteCount=True,
            source_audio_verification="sha256_verified",
        ).created
        == 1
    )
    ctx = record()[1]
    assert not any(k.startswith("source_audio_") for k in ctx)
    assert ctx["audio_verification"] == "sha256_verified"
    send(originalByteCount=2**65)
    ctx = record()[1]
    assert ctx["source_audio_sha256"] == sha(SOURCE)
    assert "source_audio_bytes" not in ctx


@pytest.mark.parametrize("replace", ["original", "playback", "no_digest"])
def test_different_media_with_identical_words_retires_old_claims(rig, replace):
    store, send, record = rig
    assert send().created == 1
    key, _ = record()
    store.remember_from_agent(
        title="Garden", body="review the amber garden", kind="fact", evidence_ids=[key]
    )
    assert store.list_memories(agent=True)
    other = b"changed recording"
    if replace == "no_digest":
        assert (
            send(
                other,
                schemaVersion=1,
                sha256=None,
                byteCount=len(other),
                sourceSHA256=None,
                originalByteCount=None,
            ).updated
            == 1
        )
        assert "audio_verification" not in record()[1]
    elif replace == "original":
        assert send(sourceSHA256=sha(other), originalByteCount=len(other)).updated == 1
        assert record()[1]["source_audio_sha256"] == sha(other)
    else:
        assert (
            send(
                other,
                sha256=sha(other),
                byteCount=len(other),
                sourceSHA256=None,
                originalByteCount=None,
            ).updated
            == 1
        )
        assert not any(k.startswith("source_audio_") for k in record()[1])
    assert record()[0] == key
    assert not store.list_memories(agent=True)


def test_bad_new_media_cannot_relax_privacy_or_block_restriction(rig):
    store, send, record = rig
    assert send().created == 1
    key, ctx = record()
    assert send(b"incomplete", privacyTier="local_only", transcript="bad").skipped_errors == 1
    assert record() == (key, ctx)
    assert store.get_raw(key)["privacy"]["tier"] == "local_only"
    assert send(privacyTier="shareable").created == 0
    assert store.get_raw(key)["privacy"]["tier"] == "local_only"


@pytest.mark.parametrize("target", ["audio", "metadata"])
def test_replacement_during_asr_discards_raced_text_and_retries(rig, target):
    store, send, _ = rig

    class Replacing:
        engine_name = "synthetic"
        calls = 0

        def transcribe_file(self, path):
            self.calls += 1
            if target == "audio":
                path.write_bytes(b"X" * len(PLAYBACK))
            else:
                receipt = path.with_suffix(".json")
                metadata = json.loads(receipt.read_text())
                metadata["privacyTier"] = "local_only"
                receipt.write_text(json.dumps(metadata))
            return ASRResult(text="this answer must be discarded")

    offline = Replacing()
    report = send(transcriber=offline, transcript="")
    assert offline.calls == 1 and report.skipped_errors == 1 and report.created == 0
    assert not HubCheckpointStore(store).get_all("audio")
    with store._tx(False) as db:
        assert db.execute("SELECT COUNT(*) FROM raw_events WHERE source='voice'").fetchone()[0] == 0
    assert send(privacyTier="local_only").created == 1


def test_library_uses_only_materialized_audio_under_its_recording(tmp_path):
    from context_collectors.audio.collector import _locate_audio_file

    outside = tmp_path / "other.m4a"
    outside.write_bytes(b"unselected")
    lib = tmp_path / "library"
    obj = lib / "objects" / "r"
    obj.mkdir(parents=True)
    for name in (str(outside), "../../../other.m4a"):
        assert _locate_audio_file(lib, "r", {"fileName": name}) is None
    assert _locate_audio_file(lib, "../..", {"fileName": "other.m4a"}) is None
    (obj / "r.m4a").symlink_to(outside)
    assert _locate_audio_file(lib, "r", {}) is None
    (lib / "objects" / "other").symlink_to(tmp_path)
    assert _locate_audio_file(lib, "other", {}) is None
    local = obj / "valid.caf"
    local.write_bytes(PLAYBACK)
    assert _locate_audio_file(lib, "r", {"fileName": "valid.caf"}) == local


@pytest.mark.parametrize("inbox", [True, False])
def test_late_private_rewrite_during_next_segment_protects_existing_text(tmp_path, inbox):
    from context_hub.store import HubStoreError

    paths = AudioPaths(inbox_dir=tmp_path / "inbox", icloud_recordings_dirs=[tmp_path / "drive"])
    root = paths.inbox_dir if inbox else paths.icloud_recordings_dirs[0] / "day"
    root.mkdir(parents=True)
    stamp = 1796950000000

    def write(i, **extra):
        m = dict(
            id=f"id-{i}",
            startedAt=stamp + i * 60000,
            endedAt=stamp + (i + 1) * 60000,
            **extra,
        )
        (root / f"{i}.json").write_text(json.dumps(m))
        (root / f"{i}.m4a").write_bytes(PLAYBACK)

    class Offline:
        engine_name = "offline"

        def transcribe_file(self, path):
            if path.stem == "2":
                write(1, privacyTier="local_only")
            return ASRResult(text="late transcript " + path.stem)

    hub = HubStore(tmp_path / "hub")
    try:
        sink = DirectHubSink(hub)
        cp = HubCheckpointStore(hub)
        write(1, transcript="earlier record")
        assert AudioCollector(paths, asr_mode="existing_only").sync(sink, cp).created == 1
        with hub._tx(False) as db:
            first = db.execute("SELECT id FROM raw_events WHERE source='voice'").fetchone()["id"]
        assert hub.get_raw(first, agent=True)["body_text"] == "earlier record"
        write(1)
        write(2)
        collector = AudioCollector(paths, transcriber=Offline())
        report = collector.sync(sink, cp)
        with pytest.raises(HubStoreError):
            hub.get_raw(first, agent=True)
        assert hub.get_raw(first)["body_text"] == "earlier record"
        assert report.created == 1 and report.skipped_errors == 1
        assert collector.sync(sink, cp).updated == 1
        assert hub.get_raw(first)["privacy"]["tier"] == "local_only"
    finally:
        hub.close()
