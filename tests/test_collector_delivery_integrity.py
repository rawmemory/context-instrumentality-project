"""Missing files or receipts cannot advance collection or withdraw prior evidence."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import urllib.error

import pytest

from context_collectors.clipcontext import ClipContextCollector
from context_collectors.runtime import (
    DirectHubSink,
    HttpHubSink,
    HubCheckpointStore,
    open_readonly_sqlite,
    run_collector,
)
from context_hub.models import RawEventIn
from context_hub.store import HubStore


@pytest.fixture
def clip(tmp_path):
    hub = HubStore(tmp_path / "data")
    collector = ClipContextCollector(
        snapshot_path=tmp_path / "snapshot.json",
        raw_manifest_path=tmp_path / "manifest.json",
    )
    try:
        yield collector, DirectHubSink(hub), HubCheckpointStore(hub)
    finally:
        hub.close()


def item(key):
    return {"id": key, "text": "Synthetic source " + key, "firstCopiedAt": "2026-11-01T10:00:00Z"}


def snapshot(collector, rev, items):
    body = {"deviceID": "fixture", "revision": rev, "items": items}
    collector.snapshot_path.write_text(json.dumps(body))


@pytest.mark.parametrize("invalid", [None, {}, [{}], ["bad"]])
def test_incomplete_snapshot_cannot_be_treated_as_empty(clip, invalid):
    collector, sink, cp = clip
    snapshot(collector, 1, [item("first")])
    assert run_collector(*clip).created == 1
    snapshot(collector, 2, invalid)
    report = run_collector(*clip)
    assert report.status == "error" and not report.revoked
    assert cp.get(collector.name, f"snapshot:{collector.snapshot_path}")["cursor"]["revision"] == 1
    assert len(sink.store.list_raw()) == 1
    snapshot(collector, 3, [])
    assert run_collector(*clip).revoked == 1


def test_concealed_revision_withdraws_previously_captured_item(clip):
    collector, sink, _ = clip
    snapshot(collector, 1, [item("first")])
    assert run_collector(*clip).created == 1
    hidden = {**item("first"), "contents": [{"type": "org.nspasteboard.ConcealedType"}]}
    snapshot(collector, 2, [hidden])
    assert run_collector(*clip).revoked == 1
    assert not sink.store.list_raw()


@pytest.mark.parametrize("fault", ["missing", "bad_digest", "shape", "count", "missing_chunks"])
def test_invalid_or_pending_archive_retries_same_manifest(clip, fault):
    collector, sink, cp = clip
    manifest = collector.raw_manifest_path
    chunks = manifest.parent / "chunks"
    chunks.mkdir()
    part = chunks / "part.json"
    first = json.dumps([item("first")]).encode()
    part.write_bytes(first)

    def publish(rev, data):
        obj = {
            "deviceID": "fixture",
            "revision": rev,
            "itemCount": 1,
            "chunks": [
                {
                    "file": "part.json",
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "itemCount": 1,
                }
            ],
        }
        manifest.write_text(json.dumps(obj))

    publish(1, first)
    assert run_collector(*clip).created == 1
    second = json.dumps([item("second")]).encode()
    publish(2, second)
    if fault == "missing":
        part.unlink()
    elif fault in {"shape", "count"}:
        bad = b"{}" if fault == "shape" else b"[]"
        part.write_bytes(bad)
        publish(2, bad)
    elif fault == "missing_chunks":
        manifest.write_text(json.dumps({"deviceID": "fixture", "revision": 2}))
    report = run_collector(*clip)
    assert report.status == "error" and not report.revoked
    assert cp.get(collector.name, f"manifest:{manifest}")["cursor"]["revision"] == 1
    assert len(sink.store.list_raw()) == 1
    part.write_bytes(second)
    if fault not in {"missing", "bad_digest"}:
        publish(2, second)
    retried = run_collector(*clip)
    assert retried.created == retried.revoked == 1
    assert run_collector(*clip).sources_unchanged == 1


@pytest.mark.parametrize(
    "fault", ["unavailable", "wrong_total", "duplicate_item", "malformed_item", "long_id", "overflow"]
)
def test_validate_whole_manifest_before_emitting_first_chunk(clip, fault):
    collector, sink, cp = clip
    manifest = collector.raw_manifest_path
    chunks = manifest.parent / "chunks"
    chunks.mkdir()
    (chunks / "a.json").write_text(json.dumps([item("first")]))
    part = chunks / "b.jsonl"
    if fault != "unavailable":
        part.write_text(json.dumps(item("first" if fault == "duplicate_item" else "second")))
    if fault == "malformed_item":
        part.write_text(json.dumps({**item("second"), "sequence": {"private": "entry"}}))
    if fault == "long_id":
        part.write_text(json.dumps(item("z" * 512)))
    if fault == "overflow":
        part.write_text(json.dumps({**item("second"), "lastCopiedAt": 10 ** 38}))
    meta = {
        "deviceID": "fixture",
        "revision": 1,
        "itemCount": 3 if fault == "wrong_total" else 2,
        "chunks": ["a.json", "b.jsonl"],
    }
    manifest.write_text(json.dumps(meta))
    assert run_collector(*clip).status == "error"
    assert not sink.store.list_raw() and not cp.get_all(collector.name)
    part.write_text(
        json.dumps({**item("second"), "text": "Line\u2028Separator"}, ensure_ascii=False)
    )
    if fault == "wrong_total":
        manifest.write_text(json.dumps({**meta, "itemCount": 2}))
    assert run_collector(*clip).created == 2
    part.write_text(json.dumps({"id": "second"}))
    manifest.write_text(json.dumps({**meta, "itemCount": 2, "revision": 2}))
    assert run_collector(*clip).revoked == 0
    assert len(sink.store.list_raw()) == 2


def offline(*args):
    raise urllib.error.URLError("offline")


def test_unacknowledged_batch_and_revoke_do_not_advance_checkpoint(clip, monkeypatch):
    collector, _, cp = clip
    http = HttpHubSink("http://127.0.0.1")
    snapshot(collector, 1, [item("first")])
    for failure in (offline, lambda *args: {}, lambda *args: {"created": 0}):
        monkeypatch.setattr(http, "_request_json", failure)
        report = run_collector(collector, http, cp)
        assert report.status == "error" and not cp.get_all(collector.name)
    monkeypatch.setattr(http, "_request_json", lambda *args: {"created": 1})
    assert run_collector(collector, http, cp).created == 1
    snapshot(collector, 2, [])
    monkeypatch.setattr(http, "_request_json", offline)
    assert run_collector(collector, http, cp).status == "error"
    monkeypatch.setattr(http, "_request_json", lambda *args: {"deleted": True})
    assert run_collector(collector, http, cp).revoked == 1


def test_replay_retains_unacknowledged_suffix_and_bad_queue_is_isolated(
    clip, tmp_path, monkeypatch
):
    collector, _, cp = clip
    http = HttpHubSink("http://127.0.0.1", spool_dir=tmp_path / "queue", batch_size=1)
    rows = [
        RawEventIn(
            source="clipboard",
            kind="copy",
            t_start=1,
            content={"text": str(i)},
            provenance={"connector": collector.name, "source_id": str(i)},
        )
        for i in range(2)
    ]
    monkeypatch.setattr(http, "_request_json", offline)
    assert http.emit_batch(collector.name, rows)["spooled"] == 2
    receipts = iter([{"existing": 1}, {"created": 0}])
    monkeypatch.setattr(http, "_request_json", lambda *args: next(receipts))
    assert http.drain_spool(collector.name) == 1
    queue = tmp_path / "queue" / "clipcontext.jsonl"
    assert json.loads(queue.read_text())["provenance"]["source_id"] == "1"
    assert queue.stat().st_mode & 0o077 == 0
    queue.write_text('{"truncated":')
    monkeypatch.setattr(http, "_request_json", lambda *args: {})
    assert run_collector(collector, http, cp).status == "error"
    assert queue.read_text() == '{"truncated":'


@pytest.mark.parametrize("offline_pass", [True, False])
def test_offline_revoke_removes_only_matching_unsent_event(
    clip, tmp_path, monkeypatch, offline_pass
):
    collector, _, cp = clip
    http = HttpHubSink("http://127.0.0.1", spool_dir=tmp_path / "queue")
    snapshot(collector, 1, [item("revoked"), item("keep"), item("revoked2")])
    monkeypatch.setattr(http, "_request_json", offline)
    assert run_collector(collector, http, cp).spooled == 3
    if offline_pass:
        assert run_collector(collector, http, cp).status == "degraded"
    snapshot(collector, 2, [item("keep")])
    if offline_pass:
        assert run_collector(collector, http, cp).status == "error"
        assert "revoked" not in (tmp_path / "queue" / "clipcontext.jsonl").read_text()
    sent = []

    def online(method, path, payload):
        if path.endswith("/revoke"):
            return {"deleted": False}
        sent.extend(payload.get("events", []))
        return {"created": len(payload.get("events", []))}

    monkeypatch.setattr(http, "_request_json", online)
    assert run_collector(collector, http, cp).spool_drained == 1
    assert [e["provenance"]["source_id"] for e in sent] == ["fixture:keep"]


def test_lost_ack_replay_and_tombstone_against_hub_api(clip, tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from context_hub.api import create_app

    collector, _, cp = clip
    http = HttpHubSink("http://127.0.0.1", spool_dir=tmp_path / "queue")
    app = create_app(tmp_path / "isolated-hub")
    lost = []
    try:
        with TestClient(app) as client:

            def request(method, path, payload):
                response = client.request(method, path, json=payload)
                response.raise_for_status()
                if path.endswith("/batch") and not lost:
                    lost.append(True)
                    raise OSError("Lost response after commit")
                return response.json()

            monkeypatch.setattr(http, "_request_json", request)
            snapshot(collector, 1, [item("unique")])
            assert run_collector(collector, http, cp).spooled == 1
            assert len(app.state.store.list_raw()) == 1
            again = run_collector(collector, http, cp)
            assert again.spool_drained == 1 and again.status == "ok"
            assert len(app.state.store.list_raw()) == 1
            snapshot(collector, 2, [])
            assert run_collector(collector, http, cp).revoked == 1
            snapshot(collector, 3, [item("unique")])
            report = run_collector(collector, http, cp)
            assert report.deleted_skipped == 1 and report.status == "ok"
            assert not app.state.store.list_raw() and not http.has_pending(collector.name)
    finally:
        app.state.store.close()


@pytest.mark.parametrize("archive", ["snapshot", "manifest"])
def test_crash_before_checkpoint_does_not_replay_withdrawn_copy(
    clip, tmp_path, monkeypatch, archive
):
    collector, _, cp = clip
    http = HttpHubSink("http://127.0.0.1", spool_dir=tmp_path / "queue")

    def publish(rev, items):
        if archive == "snapshot":
            snapshot(collector, rev, items)
            return
        chunks = tmp_path / "chunks"
        chunks.mkdir(exist_ok=True)
        (chunks / "part.json").write_text(json.dumps(items))
        collector.raw_manifest_path.write_text(json.dumps({
            "revision": rev, "deviceID": "fixture", "archiveID": "fixture-stream",
            "chunks": ["part.json"], "itemCount": len(items),
        }))

    publish(1, [item("removed")])
    with monkeypatch.context() as patch:
        patch.setattr(http, "_request_json", offline)
        patch.setattr(cp, "put", lambda *args, **kwargs: offline())
        assert run_collector(collector, http, cp).status == "error"
    assert http.has_pending(collector.name) and not cp.get_all(collector.name)
    publish(2, [item("kept")])
    sent, revoked = [], []

    def reconnect(method, path, payload):
        if path.endswith("/revoke"):
            revoked.append(payload["source_id"])
            if len(revoked) == 1:
                raise OSError("withdrawal response lost")
            return {"deleted": False}
        sent.extend(e["provenance"]["source_id"] for e in payload.get("events", []))
        return {"created": len(payload.get("events", []))}

    monkeypatch.setattr(http, "_request_json", reconnect)
    assert run_collector(collector, http, cp).status == "error"
    assert not sent and http.has_pending(collector.name)
    assert run_collector(collector, http, cp).status == "ok"
    assert revoked == ["fixture:removed", "fixture:removed"]
    assert sent == ["fixture:kept"] and not http.has_pending(collector.name)


@pytest.mark.parametrize("change", ["device", "archive", "missing"])
def test_unrelated_inventory_cannot_authorize_replay_or_removal(
    clip, tmp_path, monkeypatch, change
):
    collector, _, cp = clip
    http = HttpHubSink("http://127.0.0.1", spool_dir=tmp_path / "queue")
    if change == "archive":
        chunks = tmp_path / "chunks"
        chunks.mkdir()
        (chunks / "part.json").write_text(json.dumps([item("first")]))
        collector.raw_manifest_path.write_text(json.dumps({
            "deviceID": "fixture", "archiveID": "old", "chunks": ["part.json"],
        }))
    else:
        snapshot(collector, 1, [item("first")])
    monkeypatch.setattr(http, "_request_json", offline)
    assert run_collector(collector, http, cp).spooled == 1
    if change == "device":
        collector.snapshot_path.write_text(json.dumps({"deviceID": "different", "items": []}))
    else:
        collector.snapshot_path.unlink(missing_ok=True)
        collector.raw_manifest_path.write_text(json.dumps({
            "deviceID": "fixture", "archiveID": "new", "chunks": [],
        }))
    calls = []

    def online(method, path, payload):
        if "/events/" in path:
            calls.append(path)
        return {"created": len(payload.get("events", []))}

    monkeypatch.setattr(http, "_request_json", online)
    assert run_collector(collector, http, cp).status != "ok"
    assert not calls and http.has_pending(collector.name)


def test_external_reader_retries_open_but_never_reenters_caller(tmp_path, monkeypatch):
    db = tmp_path / "fixture.db"
    sqlite3.connect(db).close()
    connect = sqlite3.connect
    attempts = []

    def flaky_connect(*args, **kwargs):
        attempts.append(True)
        if len(attempts) == 1:
            raise sqlite3.OperationalError("database is locked during open")
        return connect(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", flaky_connect)
    with (
        pytest.raises(sqlite3.OperationalError, match="locked during read"),
        open_readonly_sqlite(db) as conn,
    ):
        assert conn.execute("PRAGMA query_only").fetchone()[0] == 1
        raise sqlite3.OperationalError("database is locked during read")
    assert len(attempts) == 2
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("SELECT 1")


@pytest.mark.parametrize("bad", ['{"provenance":{}}', '{"provenance":{"source_id":[]}}'])
def test_invalid_queue_blocks_replay_without_losing_original(clip, tmp_path, monkeypatch, bad):
    collector, _, cp = clip
    http = HttpHubSink("http://127.0.0.1", spool_dir=tmp_path / "queue")
    queue = tmp_path / "queue" / "clipcontext.jsonl"
    queue.write_text(bad)
    snapshot(collector, 1, [item("a")])
    calls = []

    def send(method, path, payload):
        calls.append(path)
        return {"created": 1}

    monkeypatch.setattr(http, "_request_json", send)
    report = run_collector(collector, http, cp)
    assert report.status == "error"
    assert not cp.get_all(collector.name) and queue.read_text() == bad
    assert not any(path.endswith("/batch") for path in calls)
