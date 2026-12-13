"""Vault and local-only records cannot escape via secondary context views."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from context_hub.api import create_app
from context_hub.dream_runner import prepare_daily_dream_brief
from context_hub.mcp_server import execute_expand, execute_recall
from context_hub.models import now_ms
from context_hub.store import HubStore, HubStoreError
from context_hub.wiki_v6 import run_stage1_prescreen

FLAG = "OchreCompassInventory"
GRANT = "vrec_catalogdemo"
VISIBLE = "EvergreenSpecimen"
SECRET_LINK = "UserExcludedReference"


@pytest.fixture
def world(tmp_path):
    store = HubStore(tmp_path / "store")
    now = now_ms() - 100_000
    ids = []
    for i, (src, connector, kind, tier, text) in enumerate([
        ("voice", "fixture", "transcript_segment", "shareable", VISIBLE),
        ("vault", "vault-for-agent", "vault_receipt", "redacted", FLAG),
        ("vault", "unknown", "vault_receipt", "redacted", FLAG),
        ("vault.fields", "unknown", "field", "shareable", FLAG),
        ("voice", "fixture", "transcript_segment", "local_only", SECRET_LINK),
    ]):
        receipt = {"vault_record_id": GRANT if i == 1 else "vrec_untrusted",
                   "vault_kind": "credential", "allowed_commands": [text]}
        result = store.ingest_event(dict(
            source=src, actor="self", kind=kind, t_start=now + i * 1000,
            project="gates", content={"title": text, "text": text + " information."},
            privacy={"tier": tier}, context=receipt if src.startswith("vault") else {},
            provenance={"source_id": str(i), "connector": connector},
        ), write_l0=False, sync_md=False)
        ids.append((result["event"]["id"], result["episode_id"]))
    with store._tx(True) as db:
        for i, (key, _) in enumerate(ids[1:]):
            db.execute(
                "INSERT OR REPLACE INTO links VALUES (?,?,?,'shared-topic',1.0,?,'fixture',?)",
                (f"link_{i}", ids[0][0], key, SECRET_LINK, now),
            )
    try:
        yield store, ids
    finally:
        store.close()


def test_agent_can_only_discover_schema_checked_catalog_fields(world):
    store, _ = world
    owner = store.list_raw(sources=["vault"])
    assert len(owner) == 2 and FLAG in str(owner)
    for result in (store.list_raw(sources=["vault"], agent=True),
                   execute_recall(store, query="Local Vault credentials")):
        assert GRANT in str(result) and FLAG not in str(result) and "vrec_untrusted" not in str(result)
    assert FLAG not in str(store.list_raw(agent=True))
    assert FLAG not in str(store.list_raw(q=FLAG, agent=True))
    assert FLAG not in str(store.search_context(FLAG, agent=True, use_semantic=False)["raw_matches"])
    assert FLAG not in str(store.get_curation_queue())


@pytest.mark.parametrize("index", [1, 2, 3])
def test_raw_and_episode_endpoints_never_expand_catalog_records_as_prose(world, index):
    store, ids = world
    key, episode = ids[index]
    assert FLAG in str(store.get_raw(key))
    for get in (store.get_raw, store.get_raw_content, store.get_evidence_context_window):
        with pytest.raises(HubStoreError):
            get(key, agent=True)
    with pytest.raises(HubStoreError):
        execute_expand(store, item_id=key)
    with pytest.raises(HubStoreError):
        execute_expand(store, item_id=episode)
    assert FLAG not in str(store.list_episodes(agent=True))
    app = create_app(store.data_dir)
    with TestClient(app) as client:
        headers = {"Authorization": "Bearer " + app.state.agent_token}
        for url in (f"/api/v2/events/{key}", f"/api/v2/episodes/{episode}"):
            res = client.get(url, headers=headers)
            assert res.status_code in (403, 404)
            assert FLAG not in res.text
        res = client.get("/api/v2/events", params={"source": "vault"}, headers=headers)
        assert res.status_code == 200 and GRANT in res.text and FLAG not in res.text


def test_private_endpoint_of_link_cannot_be_recovered_from_visible_sibling(world):
    store, ids = world
    public, episode = ids[0]
    assert SECRET_LINK in str(store.get_episode(episode))
    for obj in (store.get_episode(episode, agent=True), store.get_curation_queue(),
                execute_expand(store, item_id=episode), store.related(item_id=public, agent=True)):
        assert SECRET_LINK not in str(obj)
        assert FLAG not in str(obj)
        assert all(eid not in str(obj) for eid, _ in ids[1:])
    for key, _ in ids[1:]:
        assert not store.related(item_id=key, agent=True)["items"]


def test_daily_brief_and_wiki_pointer_do_not_copy_record_labels_or_commands(world):
    store, ids = world
    brief = prepare_daily_dream_brief(store, lookback_hours=24)
    assert brief["vault_receipts_count"] == 1
    assert GRANT in brief["prompt_text"]
    assert FLAG not in brief["prompt_text"]
    assert ids[1][0] not in brief["valid_evidence_ids"]
    prescreen = run_stage1_prescreen(store.db_path)
    assert len(prescreen["vault_redacted_pointers"]) == 1
    assert FLAG not in str(prescreen)


def test_materialized_markdown_does_not_copy_receipts(world, tmp_path):
    store, ids = world
    for _, episode in ids:
        store.sync_markdown_for_episode(episode)
    store.sync_markdown_for_project("gates")
    store.sync_markdown_memory_layer()
    bundle = tmp_path / "bundle"
    store.export_static_memory_bundle(bundle)
    for root in (store.markdown.root, bundle):
        text = "\n".join(p.read_text() for p in root.rglob("*.md"))
        assert FLAG not in text and SECRET_LINK not in text


def test_legacy_mixed_episode_hidden_at_aggregate_and_raw_links_filtered(world):
    store, ids = world
    public, episode = ids[0]
    linked, _ = ids[2]
    with store._tx(True) as conn:
        conn.execute("INSERT OR IGNORE INTO episode_events VALUES (?,?)", (episode, linked))
        conn.execute("UPDATE episodes SET title=?, summary=? WHERE id=?", (FLAG, FLAG, episode))
    assert FLAG in str(store.get_episode(episode))
    assert FLAG not in str(store.list_episodes(agent=True))
    assert FLAG not in str(store.get_curation_queue())
    with pytest.raises(HubStoreError):
        execute_expand(store, item_id=episode)
    assert FLAG not in str(execute_expand(store, item_id=public))
    assert VISIBLE in str(execute_expand(store, item_id=public))
    assert not store.sync_markdown_for_episode(episode)


def test_workbench_agent_preview_rejects_direct_receipt_provenance_and_graph(world):
    from context_eval.workbench import create_workbench_app

    store, ids = world
    with TestClient(create_workbench_app(store.data_dir, enable_plugin_scheduler=False)) as client:
        for raw, ep in ids[1:4]:
            for option in ({"privacy": "agent"}, {"redact_preview": True}):
                res = client.get(f"/api/memory/provenance/{raw}", params={"target_kind": "raw", **option})
                assert res.status_code == 404 and FLAG not in res.text
                for key in (raw, ep):
                    graph = client.get("/api/memory/graph", params={"mode": "ego", "focus_id": key, **option})
                    assert graph.status_code == 404 and FLAG not in graph.text
        raw, _ = ids[0]
        res = client.get(f"/api/memory/provenance/{raw}", params={"target_kind": "raw", "privacy": "agent"})
        assert res.status_code == 200 and VISIBLE in res.text
        assert SECRET_LINK not in res.text and FLAG not in res.text


def test_catalog_records_are_excluded_from_entity_and_semantic_indexes(world, monkeypatch):
    from context_hub import semantic

    store, ids = world
    hidden = {key for key, _ in ids[1:]}

    def edges():
        with store._tx(False) as db:
            return {r[0] for r in db.execute("SELECT item_id FROM entity_edges WHERE item_kind='raw'")}

    assert not hidden.intersection(edges())
    for incremental in (True, False):
        store.index_entity_graph(kinds=("raw",), agent=True, incremental=incremental)
        assert not hidden.intersection(edges())

    class Vectors:
        ndim = 2
        shape = (10, 1)

        def __getitem__(self, idx):
            return memoryview(bytes(4))

    def embed(texts, **kwargs):
        assert FLAG not in str(texts) and SECRET_LINK not in str(texts)
        return Vectors()

    monkeypatch.setattr(semantic, "semantic_available", lambda: True)
    monkeypatch.setattr(semantic, "embed_texts_direct", embed)
    result = store.index_semantic(kinds=("raw", "episode", "episode_chunk"), agent=True)
    assert result["indexed"] == {"raw": 1, "episode": 1, "episode_chunk": 1}


def test_private_revocation_during_vector_computation_wins_over_every_view(world, monkeypatch):
    from context_hub import semantic

    store, ids = world
    public, _ = ids[0]
    snapshots = []

    class Vectors:
        ndim = 2
        shape = (1, 1)

        def __getitem__(self, idx):
            return memoryview(bytes(4))

    def embed(texts, **kwargs):
        if not snapshots:
            store.update_raw_privacy(public, "local_only")
        snapshots.append(True)
        return Vectors()

    monkeypatch.setattr(semantic, "semantic_available", lambda: True)
    monkeypatch.setattr(semantic, "embed_texts_direct", embed)
    result = store.index_semantic(kinds=("raw", "episode", "episode_chunk"), agent=True)
    assert snapshots
    assert result["indexed"] == {"raw": 0, "episode": 0, "episode_chunk": 0}
    with store._tx(False) as conn:
        assert conn.execute("SELECT COUNT(*) FROM semantic_vectors").fetchone()[0] == 0


def test_id_lookups_do_not_degenerate_into_privacy_time_scans(world):
    from context_hub.evidence_visibility import raw_scope_sql

    store, _ = world
    with store._tx(False) as db:
        for size in (60, 120, 200):
            keys = [f"ev_{i}" for i in range(size)]
            plan = list(db.execute(
                f"""EXPLAIN QUERY PLAN SELECT * FROM raw_events
                    WHERE id IN ({','.join('?' for _ in keys)}) AND deleted=0 AND {raw_scope_sql()}""",
                keys,
            ))
            assert any("id=?" in row[3] for row in plan)
            assert not any("idx_raw_privacy_time" in row[3] for row in plan)


def test_document_reference_requires_producer_kind_subject_and_canonical_id(world):
    store, _ = world

    def add(rid="driver_license", *, subject="self", kind="identity_doc", key=None, locator=None):
        return store.ingest_event(dict(
            source="vault", kind="vault_receipt", actor="self", t_start=now_ms(),
            content={"title": FLAG, "text": "Legacy text vault://self/driver_license " + FLAG},
            context={"vault_kind": kind, "subject_id": subject, "vault_record_id": rid},
            provenance={"connector": "vault-for-agent", "source_id": key or f"receipt:{rid}:v1:a0",
                        "locator": locator or f"vault://self/{rid}"},
            privacy={"tier": "redacted"},
        ), sync_md=False, write_l0=False)

    add(subject="team", key="receipt:driver_license:v1:a1")
    add(kind="credential", key="receipt:driver_license:v1:a2")
    add(key="receipt:driver_license:v1:a3", locator="vault://self/driver_license?untrusted")
    add(key="receipt:other:v1:a4")
    add(rid="personal_token")
    for query in ("vault://self/driver_license", "vault://self/personal_token"):
        assert not execute_recall(store, query=query)["raw_evidence"]
    valid = add()["event"]["id"]
    direct = execute_recall(store, query="vault://self/driver_license")
    assert [item["id"] for item in direct["raw_evidence"]] == [valid]
    assert FLAG not in str(direct) and GRANT not in str(direct)
    assert "vault://self/driver_license" in str(execute_recall(store, query="查加密资料库的驾驶证"))
    assert "vault://self/driver_license" not in str(execute_recall(store, query="Road trip"))
    assert store.revoke_vault_receipts(["driver_license"]) >= 1
    assert not execute_recall(store, query="vault://self/driver_license")["raw_evidence"]
