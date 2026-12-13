"""A stale ID cannot bypass the lifecycle policy used for fresh recall."""

from pathlib import Path

import pytest

from context_hub.mcp_server import execute_expand
from context_hub.mobile_bridge import _load_grounded_pack
from context_hub.models import now_ms
from context_hub.store import HubStore, HubStoreError

FLAG = "HibiscusDraftVersion"
SAFE = "MimosaCurrentVersion"
OLD_SUMMARY = "AmaryllisOnlyInSummary"
PROJECT = "orchard"


@pytest.fixture
def data(tmp_path):
    store = HubStore(tmp_path)
    t = now_ms() - 90000
    refs, episodes = [], []
    try:
        for i in range(2):
            event = store.ingest_event(
                dict(
                    source="notes.demo",
                    t_start=t + i,
                    project=PROJECT,
                    actor="self",
                    kind="note",
                    content={"text": f"Planning for spring, task {i}"},
                    privacy={"tier": "shareable"},
                    provenance={"connector": "fixture", "source_id": str(i)},
                ),
                sync_md=False,
                write_l0=False,
            )
            refs.append(event["event"]["id"])
            episodes.append(event["episode_id"])
        assert episodes[0] == episodes[1]
        result = store.commit_curation_batch(
            dict(
                curator_agent="test",
                memories=[
                    dict(
                        title=word,
                        body=f"Schedule {word} for Thursday",
                        project=PROJECT,
                        kind="fact",
                        evidence_ids=refs[:1],
                        tags=["Schedule"],
                    )
                    for word in (FLAG, SAFE)
                ],
            ),
            sync_md=False,
        )
        ids = result["committed"]["memories"]
        yield store, refs, episodes[0], ids[0], ids[1]
    finally:
        store.close()


@pytest.mark.parametrize("predicate", ["expires_at=1", "decayed=1"])
@pytest.mark.parametrize("channel", ["mcp", "project", "graph", "vectors"])
def test_default_agent_consumers_agree_on_inactive_memory(data, predicate, channel, monkeypatch):
    store, refs, ep, old, current = data
    # The memory expired after a consumer had already cached the ID.
    assert FLAG in str(execute_expand(store, item_id=old))
    with store._tx(True) as db:
        db.execute(f"UPDATE memories SET {predicate} WHERE id=?", (old,))
        usage = db.execute("SELECT usage_count FROM memories WHERE id=?", (old,)).fetchone()[0]
    assert [m["id"] for m in store.list_memories(agent=True)] == [current]
    assert FLAG in str(store.expand(old, agent=False))
    assert refs[0] == store.get_raw(refs[0], agent=True)["id"]
    if channel == "mcp":
        with pytest.raises(HubStoreError, match="Memory not found"):
            execute_expand(store, item_id=old, kind="auto", level="raw")
        assert SAFE in str(execute_expand(store, item_id=current))
        with store._tx(False) as db:
            assert (
                db.execute("SELECT usage_count FROM memories WHERE id=?", (old,)).fetchone()[0]
                == usage
            )
    elif channel == "project":
        store.sync_markdown_for_project(PROJECT)
        text = "\n".join(f.read_text() for f in Path(store.markdown.root).rglob("*.md"))
        assert SAFE in text and FLAG not in text
    elif channel == "graph":
        store.index_entity_graph(kinds=("memory",), agent=True, incremental=True)
        with store._tx(False) as db:
            items = {
                r[0]
                for r in db.execute(
                    "SELECT DISTINCT item_id FROM entity_edges WHERE item_kind='memory'"
                )
            }
        assert items == {current}
    else:
        from context_hub import semantic

        np = pytest.importorskip("numpy")

        monkeypatch.setattr(semantic, "semantic_available", lambda: True)

        def embed(texts, **kwargs):
            assert FLAG not in str(texts)
            return np.ones((len(texts), 4), dtype=np.float32)

        monkeypatch.setattr(semantic, "embed_texts_direct", embed)
        store.index_semantic(kinds=("memory",), agent=True)
        with store._tx(False) as db:
            items = {
                r[0]
                for r in db.execute("SELECT item_id FROM semantic_vectors WHERE item_kind='memory'")
            }
        assert items == {current}


@pytest.mark.parametrize(
    "predicate",
    [
        "deleted=1",
        "valid_until=1",
        "privacy_tier='local_only'",
        "source='voice',event_json=json_set(event_json,'$.source','voice','$.context.capture_mode','always_on')",
    ],
)
@pytest.mark.parametrize("channel", ["agent", "markdown", "phone"])
def test_episode_checks_original_members_including_deleted(data, predicate, channel):
    store, refs, ep, _, _ = data
    with store._tx(True) as db:
        db.execute(
            "UPDATE episodes SET title=?,summary=?,status='curated' WHERE id=?",
            (OLD_SUMMARY, OLD_SUMMARY, ep),
        )
        db.execute(f"UPDATE raw_events SET {predicate} WHERE id=?", (refs[-1],))
    assert OLD_SUMMARY in str(store.expand(ep, agent=False))
    assert store.get_raw(refs[0], agent=True)["id"] == refs[0]
    if channel == "agent":
        with pytest.raises(HubStoreError):
            execute_expand(store, item_id=ep, level="overview")
        assert not store.list_episodes(agent=True)
    elif channel == "markdown":
        store.sync_markdown_for_project(PROJECT)
        store.sync_markdown_for_episode(ep)
        assert OLD_SUMMARY not in "\n".join(
            f.read_text() for f in store.markdown.root.rglob("*.md")
        )
    else:
        with store._tx(False) as db:
            assert not _load_grounded_pack(db, [["episodes", ep]])["episodes"]


@pytest.mark.parametrize("source", ["vault", "Vault.demo", "VAULT"])
def test_bridge_rechecks_reserved_episode_namespace(data, source):
    store, _, ep, _, _ = data
    with store._tx(True) as db:
        db.execute("UPDATE episodes SET primary_source=? WHERE id=?", (source, ep))
        assert not _load_grounded_pack(db, [["episodes", ep]])["episodes"]


@pytest.mark.parametrize(
    "change", ["decayed=1", "expires_at=1", "needs_review=1", "privacy_tier='local_only'"]
)
def test_stale_usage_receipt_cannot_reactivate_or_boost_a_withheld_memory(data, change):
    store, _, _, old, current = data
    with store._tx(True) as db:
        db.execute(f"UPDATE memories SET {change} WHERE id=?", (old,))
        prior = dict(db.execute("SELECT * FROM memories WHERE id=?", (old,)).fetchone())
    assert store.record_memory_usage([old, current], agent=True) == 1
    with store._tx(False) as db:
        after = dict(db.execute("SELECT * FROM memories WHERE id=?", (old,)).fetchone())
        assert after == prior
        assert (
            db.execute("SELECT usage_count FROM memories WHERE id=?", (current,)).fetchone()[0] == 1
        )


@pytest.mark.parametrize("mode", ["expiration", "decay"])
def test_lifecycle_transition_refreshes_project_and_removes_indexes_until_restored(data, mode):
    store, _, _, old, current = data
    store.sync_markdown_for_project(PROJECT)
    store.sync_markdown_memory_layer()
    project = store.markdown.root / "projects" / f"{PROJECT}.md"
    assert FLAG in project.read_text()
    with store._tx(True) as db:
        assert db.execute("SELECT 1 FROM entity_edges WHERE item_id=?", (old,)).fetchone()
        db.execute(
            "INSERT INTO semantic_vectors(item_kind,item_id,model,dim,text_hash,vec_blob,updated_at)"
            " VALUES ('memory',?,'test',1,'x',?,1)",
            (old, bytes(4)),
        )
        if mode == "expiration":
            db.execute("UPDATE memories SET expires_at=1 WHERE id=?", (old,))
            action = store.expire_ttl_memories
        else:
            db.execute(
                "UPDATE memories SET created_at=1,updated_at=1,last_used_at=1 WHERE id=?", (old,)
            )
            action = store.decay_unused_memories
    assert [r["id"] for r in action(dry_run=True)] == [old]
    assert FLAG in project.read_text()
    assert [r["id"] for r in action()] == [old]
    assert FLAG not in project.read_text() and SAFE in project.read_text()
    assert old not in str(store.list_memories(agent=True))
    with store._tx(False) as db:
        assert not db.execute("SELECT 1 FROM entity_edges WHERE item_id=?", (old,)).fetchone()
        assert not db.execute("SELECT 1 FROM semantic_vectors WHERE item_id=?", (old,)).fetchone()
        assert not db.execute("SELECT 1 FROM withdrawal_jobs").fetchone()
    assert store.extend_or_restore_memory(old)["restored"]
    assert FLAG in project.read_text()
    assert FLAG in str(execute_expand(store, item_id=old, kind="memory"))
    with store._tx(False) as db:
        assert db.execute("SELECT 1 FROM entity_edges WHERE item_id=?", (old,)).fetchone()


def test_expiration_during_vector_generation_discards_stale_result(data, monkeypatch):
    from context_hub import semantic

    np = pytest.importorskip("numpy")
    store, _, _, old, current = data
    monkeypatch.setattr(semantic, "semantic_available", lambda: True)

    def embed(texts, **kwargs):
        with store._tx(True) as db:
            db.execute("UPDATE memories SET expires_at=1 WHERE id=?", (old,))
        return np.ones((len(texts), 4), dtype=np.float32)

    monkeypatch.setattr(semantic, "embed_texts_direct", embed)
    store.index_semantic(kinds=("memory",), agent=True)
    with store._tx(False) as db:
        items = {
            r[0]
            for r in db.execute("SELECT item_id FROM semantic_vectors WHERE item_kind='memory'")
        }
        assert items == {current}


def test_owner_receipt_does_not_publish_or_resurrect_history(data):
    store, _, _, private, cold = data
    with store._tx(True) as db:
        db.execute(
            "UPDATE memories SET privacy_tier='local_only',last_used_at=100 WHERE id=?", (private,)
        )
        db.execute("UPDATE memories SET decayed=1 WHERE id=?", (cold,))
    assert not store.record_memory_usage([private, cold], agent=True)
    assert store.record_memory_usage([private, private, cold], used_at_ms=70) == 1
    assert not store.list_memories(agent=True)
    r = store.expand(private, agent=False)["record"]
    assert r["usage_count"] == 1 and r["last_used_at"] == 100
    assert store.expand(cold, agent=False)["record"]["decayed"]
