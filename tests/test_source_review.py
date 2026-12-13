"""No owner shortcut can accidentally re-publish withdrawn or incomplete evidence."""

import pytest
from fastapi.testclient import TestClient

from context_eval.workbench import create_workbench_app
from context_hub.models import now_ms
from context_hub.store import HubStore

REVIEW = "/api/memory/proposal-review"
OLD = "Send every financial report to the entire group."
NEW = "Send only the public summary to the group."


@pytest.fixture
def sources(tmp_path):
    store = HubStore(tmp_path)
    events = []
    for i, text in enumerate([OLD, "The planning group meets on Fridays."]):
        raw = store.ingest_event(dict(
            source="voice", actor="self", kind="transcript_segment", t_start=now_ms() - 9999 + i,
            content={"text": text}, privacy={"tier": "shareable"},
            provenance={"connector": "fixture", "source_id": f"source:{i}"},
        ), sync_md=False)
        events.append(raw["event"]["id"])
    committed = store.commit_curation_batch(dict(
        curator_agent="local",
        decisions=[dict(topic="Sharing", project="demo", statement=OLD, evidence_ids=events)],
        memories=[dict(title="Reports", body=OLD, kind="workflow", project="demo", evidence_ids=events)],
    ), sync_md=False)["committed"]
    try:
        with TestClient(create_workbench_app(tmp_path, enable_plugin_scheduler=False)) as client:
            yield client, store, *events, committed["memories"][0], committed["decisions"][0]
    finally:
        store.close()


@pytest.mark.parametrize("artifact", ["memory", "decision"])
def test_visibility_switch_cannot_overrule_a_local_only_source(sources, artifact):
    client, store, first, _, mem, dec = sources
    store.update_raw_privacy(first, "local_only")
    item = mem if artifact == "memory" else dec
    resp = client.post("/api/timeline/memory/annotate", json={
        "target_id": item, "artifact_type": artifact, "privacy_tier": "shareable",
    })
    assert resp.status_code in (403, 409)
    assert not store.list_memories(agent=True)
    assert not store.list_decisions(agent=True)
    assert OLD not in client.get("/api/memory/atlas?privacy=agent").text


@pytest.mark.parametrize("artifact", ["memory", "decision"])
@pytest.mark.parametrize("change", ["delete", "correct"])
def test_wake_and_ordinary_edits_never_restore_a_withdrawn_statement(sources, artifact, change):
    client, store, first, _, mem, dec = sources
    if change == "delete":
        store.delete_raw(first)
    else:
        store.verify_voice_transcript(first, verified_text=NEW)
    item = mem if artifact == "memory" else dec
    assert client.post(f"/api/memory/{item}/wake").status_code == 409
    for action, edit in [
        ("restore", {}),
        ("feedback", {"verdict": "accurate"}),
        ("annotate", {"privacy_tier": "shareable"}),
        ("annotate", {"body": "A cosmetic change to the claim"}),
    ]:
        result = client.post("/api/timeline/memory/" + action, json={
            "target_id": item, "artifact_type": artifact, **edit,
        })
        assert result.status_code in (403, 409)
    assert not store.list_memories(agent=True)
    assert not store.list_decisions(agent=True)


def test_missing_premise_is_not_recovered_by_correcting_a_remaining_source(sources):
    client, store, first, second, mem, _ = sources
    store.delete_raw(first)
    store.verify_voice_transcript(second, verified_text="The meetings have moved.")
    result = client.get(REVIEW, params={"key": mem})
    assert result.status_code == 200
    data = result.json()
    assert not data["can_confirm"] and not data["fields"] and not data["evidence"]
    assert OLD not in result.text
    assert client.post(REVIEW, json={
        "key": mem, "fingerprint": data["fingerprint"], "confirmed": True, "values": ["Reports", OLD],
    }).status_code == 403
    assert not store.list_memories(agent=True)
    assert client.post(REVIEW, json={
        "key": mem, "fingerprint": data["fingerprint"], "confirmed": False, "dismiss": True,
    }).status_code == 200
    assert store.get_raw(second)["id"] == second


def test_a_correction_can_be_approved_only_against_the_latest_text(sources):
    client, store, first, second, mem, _ = sources
    store.verify_voice_transcript(first, verified_text=NEW)
    atlas = client.get("/api/memory/atlas").json()
    assert atlas["proposal_review"]["ids"] == [mem]
    assert not store.list_memories(agent=True)
    data = client.get(REVIEW, params={"key": mem}).json()
    assert data["can_confirm"] and data["reason"] == "changed"
    assert NEW in str(data["evidence"]) and OLD not in str(data["evidence"])
    assert len(data["evidence"]) == 2
    approved = client.post(REVIEW, json={
        "key": mem, "fingerprint": data["fingerprint"], "confirmed": True, "values": ["Reports", NEW],
    })
    assert approved.status_code == 200
    [updated] = store.list_memories(agent=True)
    assert updated["id"] == mem and updated["body"] == NEW
    assert set(updated["evidence_ids"]) == {first, second}
    assert not store.list_decisions(agent=True)
    assert not client.get("/api/memory/atlas").json().get("proposal_review")
    store.delete_raw(second)
    assert not store.list_memories(agent=True)
    assert not client.get(REVIEW, params={"key": mem}).json()["can_confirm"]


def test_opening_a_pre_review_database_preserves_its_memories_and_decisions(tmp_path):
    import sqlite3

    store = HubStore(tmp_path)
    ev = store.ingest_event(dict(
        source="notes.manual", actor="self", kind="note", t_start=now_ms() - 2000,
        content={"text": NEW}, privacy={"tier": "shareable"},
        provenance={"connector": "fixture", "source_id": "old:1"},
    ), sync_md=False)["event"]["id"]
    store.commit_curation_batch(dict(
        curator_agent="previous",
        decisions=[dict(topic="Sharing", project="demo", statement=NEW, evidence_ids=[ev])],
        memories=[dict(title="Reports", body=NEW, kind="workflow", project="demo", evidence_ids=[ev])],
    ), sync_md=False)
    before = store.list_memories(agent=True), store.list_decisions(agent=True)
    db_path = store.db_path
    store.close()
    conn = sqlite3.connect(db_path)
    try:
        for table in ("memories", "decisions"):
            conn.execute(f"ALTER TABLE {table} DROP COLUMN source_review")
        conn.commit()
    finally:
        conn.close()
    for read_only in (True, False, False):
        upgraded = HubStore(tmp_path, read_only=read_only)
        try:
            assert before == (upgraded.list_memories(agent=True), upgraded.list_decisions(agent=True))
            with upgraded._tx(False) as db:
                for table in ("memories", "decisions"):
                    cols = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
                    assert ("source_review" in cols) == (not read_only)
                    if not read_only:
                        assert db.execute(f"SELECT source_review FROM {table}").fetchone()[0] == ""
        finally:
            upgraded.close()
