"""Legacy curation that has one shareable citation must not bypass the other citations."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from context_eval.workbench import create_workbench_app
from context_hub.mcp_server import execute_expand, execute_recall
from context_hub.models import now_ms
from context_hub.store import HubStore, HubStoreError

HIDDEN = "PineconeAuditChoice"
VISIBLE = "OrchidPolicyDraft"


@pytest.fixture
def stale(tmp_path):
    store = HubStore(tmp_path / "data")
    refs = []
    for i in range(2):
        ev = store.ingest_event(dict(
            source="voice", actor="self", kind="transcript_segment", t_start=now_ms() - 2000 + i,
            project="demo", content={"text": f"Keep a record of the customer review number {i}."},
            privacy={"tier": "shareable"}, provenance={"source_id": str(i), "connector": "fixture"},
        ), write_l0=False, sync_md=False)
        refs.append(ev["event"]["id"])
    items = [(VISIBLE, refs[:1]), (HIDDEN, refs)]
    result = store.commit_curation_batch(
        dict(
            curator_agent="test",
            memories=[dict(title=word, body=f"Choice {word}", project="demo", evidence_ids=ids)
                      for word, ids in items],
            decisions=[dict(topic=word, statement=f"Choice {word}", project="demo", evidence_ids=ids)
                       for word, ids in items],
        ), sync_md=False,
    )["committed"]
    with store._tx(True) as conn:
        # Ensure the bad record would occupy the only slot without a pre-limit check.
        conn.execute("UPDATE memories SET updated_at=updated_at+1000 WHERE id=?", (result["memories"][1],))
    try:
        yield store, refs[1], result["memories"][1], result["decisions"][1]
    finally:
        store.close()


def disrupt(store, ref, mode):
    # Change only the evidence. This models old DBs and expiry without an ingest callback.
    clause = {
        "private": "privacy_tier='local_only'",
        "deleted": "deleted=1",
        "expired": "valid_until=1",
        "receipt": "source='vault',kind='vault_receipt',connector='vault-for-agent',privacy_tier='redacted'",
        "vault_field": "source='vault.fields'",
        "invalid_voice": "event_json='{}',body_text=''",
        "malformed": "event_json='[]'",
        "unattributed": """event_json='{"context":{"capture_mode":"scheduled"}}'""",
    }[mode]
    with store._tx(True) as conn:
        conn.execute(f"UPDATE raw_events SET {clause} WHERE id=?", (ref,))


@pytest.mark.parametrize("mode", [
    "private", "deleted", "expired", "receipt", "vault_field", "invalid_voice", "malformed", "unattributed",
])
def test_all_consumers_check_each_link_even_if_the_parent_looks_shareable(stale, mode, tmp_path):
    store, ref, mem, dec = stale
    assert HIDDEN in str(execute_recall(store, query="Choice"))
    disrupt(store, ref, mode)
    assert HIDDEN in str(store.list_memories()) and HIDDEN in str(store.list_decisions())
    assert [m["title"] for m in store.list_memories(agent=True, limit=1)] == [VISIBLE]
    assert [d["topic"] for d in store.list_decisions(agent=True)] == [VISIBLE]
    assert HIDDEN not in str(store.list_memories(agent=True, q=HIDDEN))
    assert HIDDEN not in str(store.find_similar_memories(HIDDEN, HIDDEN))
    assert HIDDEN not in str(store.search_context("Choice", agent=True, use_semantic=False))
    assert HIDDEN not in str(execute_recall(store, query="Choice", project="demo"))
    assert HIDDEN not in str(store.get_project_state("demo", agent=True))
    assert HIDDEN not in store.render_hot_memory_index(agent=True)
    for item, kind in [(mem, "memory"), (dec, "decision")]:
        with pytest.raises(HubStoreError):
            execute_expand(store, item_id=item, kind=kind, level="overview")
    assert VISIBLE in str(execute_recall(store, query="Choice"))
    store.sync_markdown_for_project("demo")
    store.sync_markdown_memory_layer()
    export_dir = tmp_path / "bundle"
    store.export_static_memory_bundle(export_dir)
    for root in (store.data_dir / "markdown", export_dir):
        output = "\n".join(f.read_text() for f in root.rglob("*.md"))
        assert HIDDEN not in output and VISIBLE in output


def test_health_flags_partially_restricted_records_without_exposing_titles(stale):
    store, ref, _, _ = stale
    assert store.get_context_health()["dimensions"]["privacy_integrity"]["metrics"]["total_leaks"] == 0
    disrupt(store, ref, "private")
    report = store.get_context_health()
    metrics = report["dimensions"]["privacy_integrity"]["metrics"]
    assert metrics["dangling_memory_leaks"] == 1
    assert metrics["dangling_decision_leaks"] == 1
    assert metrics["total_leaks"] == 2
    assert report["by_source"]["voice"]["memories_count"] == 1
    assert report["by_source"]["voice"]["decisions_count"] == 1
    assert HIDDEN not in str(report)


@pytest.mark.parametrize("mode", ["private", "deleted", "expired", "receipt", "unattributed"])
def test_atlas_agent_mode_does_not_return_titles_ids_or_evidence_paths(stale, mode):
    store, ref, mem, dec = stale
    disrupt(store, ref, mode)
    with TestClient(create_workbench_app(store.data_dir, enable_plugin_scheduler=False)) as client:
        for url in ("/api/memory/atlas", "/api/memory/graph"):
            assert HIDDEN in client.get(url).text
            for params in ({"privacy": "agent"}, {"redact_preview": True}):
                res = client.get(url, params=params)
                assert res.status_code == 200
                assert VISIBLE in res.text
                assert all(value not in res.text for value in (HIDDEN, mem, dec))
        for key, kind in ((mem, "memory"), (dec, "decision")):
            res = client.get(f"/api/memory/provenance/{key}", params={"kind": kind, "privacy": "agent"})
            assert res.status_code == 404 and HIDDEN not in res.text


@pytest.mark.parametrize("mode", ["receipt", "vault_field"])
def test_catalog_is_never_general_purpose_evidence(stale, mode):
    store, ref, _, _ = stale
    disrupt(store, ref, mode)
    with pytest.raises(HubStoreError, match="catalog"):
        store.commit_curation_batch(
            dict(
                curator_agent="test",
                memories=[dict(title="Catalog entry", body="Test", project="demo", evidence_ids=[ref])],
            ),
            sync_md=False,
        )


@pytest.mark.parametrize(("mode", "dimension", "metric"), [
    ("expired", "freshness", "expired_evidence_records"),
    ("receipt", "privacy_integrity", "catalog_only_records"),
    ("unattributed", "privacy_integrity", "restricted_voice_records"),
])
def test_health_separates_withheld_records_from_confirmed_privacy_errors(stale, mode, dimension, metric):
    store, ref, _, _ = stale
    disrupt(store, ref, mode)
    report = store.get_context_health()
    assert report["dimensions"]["retrieval_efficiency"]["metrics"]["active_memories"] == 1
    assert report["dimensions"]["privacy_integrity"]["metrics"]["total_leaks"] == 0
    assert report["dimensions"][dimension]["metrics"][metric] == 2
    assert report["by_source"]["voice"]["memories_count"] == 1
    assert report["by_source"]["voice"]["decisions_count"] == 1


def test_health_does_not_follow_redirected_markdown(stale, tmp_path):
    store, _, mem, _ = stale
    with store._tx(True) as conn:
        conn.execute("UPDATE memories SET privacy_tier='local_only' WHERE id=?", (mem,))
    index = store.markdown.root / "MEMORY.md"
    elsewhere = tmp_path / "outside.md"
    elsewhere.write_text(f"private key reference: {mem}")
    index.unlink(missing_ok=True)
    index.symlink_to(elsewhere)
    dimensions = store.get_context_health()["dimensions"]
    assert dimensions["privacy_integrity"]["metrics"]["markdown_private_leaks"] == 0
    assert dimensions["retrieval_efficiency"]["metrics"]["memory_index_lines"] == 0
    index.unlink()
    index.write_text(f"Unexpected: {mem}")
    dimensions = store.get_context_health()["dimensions"]
    assert dimensions["privacy_integrity"]["metrics"]["markdown_private_leaks"] == 1
