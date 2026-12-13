"""Project reconciliation must agree with the evidence the agent can actually find."""

import json

import pytest

from context_hub.dream_runner import prepare_daily_dream_brief
from context_hub.models import RawEventIn, now_ms
from context_hub.store import HubStore


@pytest.fixture
def store(tmp_path):
    hub = HubStore(tmp_path / "hub")
    try:
        yield hub
    finally:
        hub.close()


def save(hub, seq=0, *, long=False, project="pastfolder", tier="shareable"):
    t = now_ms() - 300_000 + seq
    return hub.ingest_event(
        RawEventIn(
            id=f"ev_scope_{seq}",
            source="ai_chat",
            kind="chat_turn",
            actor="self",
            t_start=t,
            t_end=t + 1,
            project=project,
            context={"session_id": f"scope{seq}", "project": project},
            content={
                "title": "Project alignment",
                "text": "Keep this searchable. "
                + (("reference material " * 460) + "deepterm" if long else "shortterm"),
            },
            provenance={"connector": "fixture", "source_id": f"scope-{seq}"},
            privacy={"tier": tier},
        )
    )["event"]["id"]


def alias(hub):
    (hub.data_dir / "project_aliases.json").write_text(
        json.dumps({"aliases": {"pastfolder": "currentfolder"}})
    )
    return hub.reconcile_projects(curation_only=True)


def matches(conn, table, term):
    return [
        r[0] for r in conn.execute(f"SELECT raw_id FROM {table} WHERE {table} MATCH ?", (term,))
    ]


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("long", [False, True])
def test_project_change_updates_both_headers_without_replacing_the_deep_index(store, legacy, long):
    key = save(store, long=long)
    first = store.get_raw(key)
    tables = ["raw_fts", "raw_chunks_fts"] if long else ["raw_fts"]
    with store._tx(True) as db:
        if legacy:
            db.execute("DELETE FROM raw_fts_rowids")
        for table in tables:
            assert matches(db, table, "pastfolder") == [key]
        oldtails = {
            table: list(
                db.execute(f"SELECT rowid,tokens FROM {table} ORDER BY rowid LIMIT -1 OFFSET 1")
            )
            for table in tables
        }
    assert alias(store)["raw_events_updated"] == 1
    after = store.get_raw(key)
    with store._tx(False) as db:
        for table in tables:
            assert matches(db, table, "currentfolder") == [key]
            assert not matches(db, table, "pastfolder")
            assert matches(db, table, "searchable") == [key]
            assert matches(db, table, "deepterm" if long else "shortterm") == [key]
            assert (
                list(
                    db.execute(f"SELECT rowid,tokens FROM {table} ORDER BY rowid LIMIT -1 OFFSET 1")
                )
                == oldtails[table]
            )
    assert first["content_hash"] == after["content_hash"]
    assert after["project"] == after["context"]["project"] == "currentfolder"
    assert after["revision"] == first["revision"] + 1
    assert (
        "project:currentfolder" in after["anchors"] and "project:pastfolder" not in after["anchors"]
    )
    assert alias(store)["raw_events_updated"] == 0
    assert store.get_raw(key)["revision"] == after["revision"]


def test_scope_change_invalidates_a_pending_brief_but_does_not_touch_private_events(store):
    key = save(store)
    priv = save(store, 1, tier="local_only")
    before = store.get_raw(priv)
    pack = prepare_daily_dream_brief(store, allow_local_only=False, expand_on_empty=False)
    assert key in pack["valid_evidence_ids"]
    assert alias(store)["raw_events_updated"] == 1
    assert store.get_raw(priv) == before
    assert pack["evidence_revisions"][key] != store.get_raw(key)["revision"]
    ep = store.get_raw(key)["episode_id"]
    assert pack["episode_revisions"][ep] != store.get_episode(ep)["revision"]


def test_reassigning_a_project_in_same_session_also_updates_recall(store):
    key = save(store, project=None, long=True)
    item = store.get_raw(key)
    assert item["project"] is None
    ep = item["episode_id"]
    with store._tx(True) as conn:
        store._promote_episode_project(conn, ep, "currentfolder", now_ms())
        for table in ("raw_fts", "raw_chunks_fts"):
            assert matches(conn, table, "currentfolder") == [key]
            assert matches(conn, table, "deepterm") == [key]
    assert store.get_raw(key)["revision"] == item["revision"] + 1


def test_legacy_or_recycled_tracker_cannot_destroy_an_unrelated_document(store):
    key = save(store, long=True)
    other = save(store, 1, long=False, project="elsewhere")
    with store._tx(True) as db:
        row = db.execute("SELECT MIN(rowid) FROM raw_fts WHERE raw_id=?", (other,)).fetchone()[0]
        db.execute("DELETE FROM raw_fts_rowids WHERE raw_id=?", (key,))
        db.execute("INSERT INTO raw_fts_rowids VALUES(?,?,?)", (key, "raw_fts", row))
    alias(store)
    with store._tx(False) as db:
        assert matches(db, "raw_fts", "currentfolder") == [key]
        assert matches(db, "raw_fts", "elsewhere") == [other]
        assert matches(db, "raw_fts", "shortterm") == [other]
    store.delete_raw(key)
    with store._tx(False) as db:
        assert matches(db, "raw_fts", "elsewhere") == [other]
        assert matches(db, "raw_fts", "shortterm") == [other]
        assert matches(db, "raw_fts", "deepterm") == []
