"""Tests for Memory v2 Daily Review Acknowledgment, Dormancy Metadata & Wake API (REC-205)."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from context_eval.workbench import create_workbench_app
from context_hub.models import (
    CurationBatchIn,
    DecisionCurationIn,
    MemoryCurationIn,
    RawEventIn,
    now_ms,
)
from context_hub.store import HubStore

_DAY_MS = 86_400_000


def _seed_raw(store: HubStore, *, source_id: str, text: str, project: str = "demo-proj") -> str:
    res = store.ingest_event(
        RawEventIn(
            source="ai_chat",
            kind="chat_turn",
            t_start=now_ms() - 60_000,
            t_end=now_ms() - 59_000,
            actor="self",
            project=project,
            content={"title": f"Turn {source_id}", "text": text},
            provenance={"connector": "test", "source_id": source_id},
        )
    )
    return str(res["event"]["id"])


def test_feed_memory_diffs_unread_ack_subset_all_undo_and_cap(tmp_path: Path) -> None:
    store = HubStore(tmp_path)
    ev1 = _seed_raw(store, source_id="r1", text="Prefer concise bullet summaries.")
    ev2 = _seed_raw(store, source_id="r2", text="Keep zero-CDN local architecture.")
    ev3 = _seed_raw(store, source_id="r3", text="Review diffs once per evening.")

    for idx, (ev_id, title, body) in enumerate(
        [
            (ev1, "Concise bullet summaries", "Prefer concise bullet summaries for updates."),
            (ev2, "Zero CDN local architecture", "Keep all workbench assets zero-CDN."),
            (ev3, "Evening review cadence", "Review newly captured memories every evening."),
        ],
        start=1,
    ):
        store.save_manual_memory(
            MemoryCurationIn(
                title=title,
                body=body,
                kind="preference",
                project="demo-proj",
                evidence_ids=[ev_id],
            )
        )
        store.prune_and_reindex(curator_agent="test-curator", summary=f"Batch {idx}")

    # Normalize distinct created_at timestamps on the 3 dream diffs for deterministic watermark testing
    base_ts = now_ms() - 10_000
    with store._tx(True) as conn:
        rows = conn.execute(
            "SELECT id FROM dream_diffs ORDER BY created_at ASC, id ASC"
        ).fetchall()
        assert len(rows) == 3
        diff_ids = [str(r["id"]) for r in rows]
        ts_1, ts_2, ts_3 = base_ts, base_ts + 2_000, base_ts + 4_000
        for did, ts_val in zip(diff_ids, (ts_1, ts_2, ts_3), strict=True):
            conn.execute("UPDATE dream_diffs SET created_at = ? WHERE id = ?", (ts_val, did))

    client = TestClient(create_workbench_app(tmp_path))

    # 1. Fresh state: all 3 items unread, backward-compatible shape intact
    r0 = client.get("/api/v1/feed/memory-diffs")
    assert r0.status_code == 200
    d0 = r0.json()
    assert d0["total_items"] == 3
    assert d0["acknowledged_through_ms"] == 0
    assert d0["acknowledged_ids"] == []
    assert d0["unread_count"] == 3
    all_items_0 = [it for b in d0["batches"] for it in b["items"]]
    assert all(it["reviewed"] is False for it in all_items_0)

    # 2. Ack subset by ids ONLY: must not bump acknowledged_through_ms
    r_sub = client.post("/api/v1/feed/memory-diffs/ack", json={"ids": [diff_ids[0]]})
    assert r_sub.status_code == 200
    sub_body = r_sub.json()
    assert sub_body["ok"] is True
    assert sub_body["acknowledged_through_ms"] == 0
    assert sub_body["acknowledged_ids"] == [diff_ids[0]]
    assert sub_body["previous_through_ms"] == 0
    assert sub_body["previous_ids"] == []

    # Verify atomic persistence file exists without stray tmp files
    state_file = tmp_path / "today_review_state.json"
    assert state_file.is_file()
    assert list(tmp_path.glob(".today_review_state*.tmp")) == []

    d1 = client.get("/api/v1/feed/memory-diffs").json()
    assert d1["unread_count"] == 2
    by_id_1 = {it["id"]: it for b in d1["batches"] for it in b["items"]}
    assert by_id_1[diff_ids[0]]["reviewed"] is True
    assert by_id_1[diff_ids[1]]["reviewed"] is False
    assert by_id_1[diff_ids[2]]["reviewed"] is False

    # 3. Ack through ts_2: marks diff_ids[0] & diff_ids[1] reviewed, leaving diff_ids[2] unread
    r_wm = client.post("/api/v1/feed/memory-diffs/ack", json={"through_ms": ts_2})
    assert r_wm.status_code == 200
    wm_body = r_wm.json()
    assert wm_body["acknowledged_through_ms"] == ts_2
    assert wm_body["previous_through_ms"] == 0
    assert wm_body["previous_ids"] == [diff_ids[0]]

    d2 = client.get("/api/v1/feed/memory-diffs").json()
    assert d2["unread_count"] == 1
    by_id_2 = {it["id"]: it for b in d2["batches"] for it in b["items"]}
    assert by_id_2[diff_ids[0]]["reviewed"] is True
    assert by_id_2[diff_ids[1]]["reviewed"] is True
    assert by_id_2[diff_ids[2]]["reviewed"] is False

    # 4. Ack all with empty body -> advances watermark to now_ms(), unread_count becomes 0
    r_all = client.post("/api/v1/feed/memory-diffs/ack", json={})
    assert r_all.status_code == 200
    all_body = r_all.json()
    assert all_body["acknowledged_through_ms"] >= ts_3
    assert all_body["previous_through_ms"] == ts_2
    assert client.get("/api/v1/feed/memory-diffs").json()["unread_count"] == 0

    # 5. Instant 1-click Undo restores previous watermark & ids cleanly
    r_undo = client.post(
        "/api/v1/feed/memory-diffs/ack",
        json={
            "reset": True,
            "previous_through_ms": all_body["previous_through_ms"],
            "previous_ids": all_body["previous_ids"],
        },
    )
    assert r_undo.status_code == 200
    assert r_undo.json()["acknowledged_through_ms"] == ts_2
    assert r_undo.json()["acknowledged_ids"] == [diff_ids[0]]
    assert client.get("/api/v1/feed/memory-diffs").json()["unread_count"] == 1

    # 6. Full reset (no previous_*) restores all 3 to unread
    r_reset = client.post("/api/v1/feed/memory-diffs/ack", json={"reset": True})
    assert r_reset.status_code == 200
    assert r_reset.json()["acknowledged_through_ms"] == 0
    assert r_reset.json()["acknowledged_ids"] == []
    assert client.get("/api/v1/feed/memory-diffs").json()["unread_count"] == 3

    # 7. Reverted item does not count toward unread_count even when include_reverted=true
    r_rev = client.post(f"/api/v1/feed/memory-diffs/{diff_ids[2]}/revert")
    assert r_rev.status_code == 200
    d_rev = client.get("/api/v1/feed/memory-diffs?include_reverted=true").json()
    assert d_rev["unread_count"] == 2
    by_id_rev = {it["id"]: it for b in d_rev["batches"] for it in b["items"]}
    assert by_id_rev[diff_ids[2]]["status"] == "reverted"
    assert by_id_rev[diff_ids[2]]["reviewed"] is True

    # 8. Bounded to 500 IDs when >500 IDs are acknowledged
    many_ids = [f"diff_bulk_{i:04d}" for i in range(620)]
    r_bulk = client.post("/api/v1/feed/memory-diffs/ack", json={"ids": many_ids})
    assert r_bulk.status_code == 200
    persisted_ids = r_bulk.json()["acknowledged_ids"]
    assert len(persisted_ids) == 500
    assert persisted_ids[0] == "diff_bulk_0120"
    assert persisted_ids[-1] == "diff_bulk_0619"

    # 9. Malformed JSON state file degrades gracefully instead of 500
    state_file.write_text("{not valid json", encoding="utf-8")
    r_corrupt = client.get("/api/v1/feed/memory-diffs")
    assert r_corrupt.status_code == 200
    assert r_corrupt.json()["acknowledged_through_ms"] == 0
    assert r_corrupt.json()["acknowledged_ids"] == []
    assert r_corrupt.json()["unread_count"] == 2


def test_atlas_dormancy_classification_and_usage_fields(tmp_path: Path) -> None:
    store = HubStore(tmp_path)
    ev1 = _seed_raw(store, source_id="d1", text="Fresh active preference")
    ev2 = _seed_raw(store, source_id="d2", text="Old unused fact from 45 days ago")
    ev3 = _seed_raw(store, source_id="d3", text="Old procedural rule from 45 days ago")
    ev4 = _seed_raw(store, source_id="d4", text="Old preference recalled 2 days ago")
    ev5 = _seed_raw(store, source_id="d5", text="Old decayed note")
    ev6 = _seed_raw(store, source_id="d6", text="Decision evidence")

    m_fresh = store.save_manual_memory(
        MemoryCurationIn(
            title="Fresh active preference",
            body="Newly recorded user preference.",
            kind="preference",
            project=None,
            evidence_ids=[ev1],
        )
    )
    m_dormant = store.save_manual_memory(
        MemoryCurationIn(
            title="Old unused fact",
            body="Fact that has not been referenced for 45 days.",
            kind="fact",
            project="demo-proj",
            evidence_ids=[ev2],
        )
    )
    m_proc = store.save_manual_memory(
        MemoryCurationIn(
            title="Old procedural workflow",
            body="Always run checks before merging.",
            kind="workflow",
            project="demo-proj",
            evidence_ids=[ev3],
        )
    )
    m_recent_used = store.save_manual_memory(
        MemoryCurationIn(
            title="Old recently used preference",
            body="Older memory that is still actively recalled.",
            kind="preference",
            project="demo-proj",
            evidence_ids=[ev4],
        )
    )
    m_decayed = store.save_manual_memory(
        MemoryCurationIn(
            title="Already decayed note",
            body="Inactive decayed item should not be classified as dormant.",
            kind="fact",
            project="demo-proj",
            evidence_ids=[ev5],
        )
    )

    batch = store.commit_curation_batch(
        CurationBatchIn(
            curator_agent="test-curator",
            decisions=[
                DecisionCurationIn(
                    project="demo-proj",
                    topic="fresh_decision",
                    statement="Use modular ES files.",
                    evidence_ids=[ev6],
                ),
                DecisionCurationIn(
                    project="demo-proj",
                    topic="dormant_decision",
                    statement="Keep lightweight JSON review watermarks.",
                    evidence_ids=[ev6],
                ),
            ],
        )
    )
    dec_fresh_id, dec_dormant_id = batch["committed"]["decisions"]

    now = now_ms()
    ts_45d = now - 45 * _DAY_MS
    ts_2d = now - 2 * _DAY_MS

    with store._tx(True) as conn:
        conn.execute(
            "UPDATE memories SET created_at=?, updated_at=?, last_used_at=NULL, usage_count=0 WHERE id=?",
            (ts_45d, ts_45d, m_dormant["id"]),
        )
        conn.execute(
            "UPDATE memories SET created_at=?, updated_at=?, last_used_at=NULL, procedural=1 WHERE id=?",
            (ts_45d, ts_45d, m_proc["id"]),
        )
        conn.execute(
            "UPDATE memories SET created_at=?, updated_at=?, last_used_at=?, usage_count=7 WHERE id=?",
            (ts_45d, ts_45d, ts_2d, m_recent_used["id"]),
        )
        conn.execute(
            "UPDATE memories SET created_at=?, updated_at=?, last_used_at=NULL, decayed=1 WHERE id=?",
            (ts_45d, ts_45d, m_decayed["id"]),
        )
        conn.execute(
            "UPDATE decisions SET created_at=?, updated_at=? WHERE id=?",
            (ts_45d, ts_45d, dec_dormant_id),
        )

    client = TestClient(create_workbench_app(tmp_path))
    resp = client.get("/api/memory/atlas?include_inactive=true")
    assert resp.status_code == 200
    data = resp.json()

    mems = {m["id"]: m for m in data["memories"]}
    decs = {d["id"]: d for d in data["decisions"]}

    # Fresh active memory
    assert mems[m_fresh["id"]]["is_dormant"] is False
    assert mems[m_fresh["id"]]["days_unused"] == 0
    assert mems[m_fresh["id"]]["usage_count"] == 0
    assert mems[m_fresh["id"]]["last_used_at"] is None

    # 45d-unused non-procedural active memory -> dormant
    assert mems[m_dormant["id"]]["is_dormant"] is True
    assert mems[m_dormant["id"]]["days_unused"] == 45

    # 45d-unused procedural memory -> NEVER dormant
    assert mems[m_proc["id"]]["procedural"] is True
    assert mems[m_proc["id"]]["is_dormant"] is False
    assert mems[m_proc["id"]]["days_unused"] == 45

    # 45d-old recently-used memory -> NOT dormant
    assert mems[m_recent_used["id"]]["is_dormant"] is False
    assert mems[m_recent_used["id"]]["days_unused"] == 2
    assert mems[m_recent_used["id"]]["usage_count"] == 7
    assert mems[m_recent_used["id"]]["last_used_at"] == ts_2d

    # Inactive decayed memory -> NOT dormant (active == False)
    assert mems[m_decayed["id"]]["active"] is False
    assert mems[m_decayed["id"]]["is_dormant"] is False

    # Decisions expose usage_count/last_used_at/days_unused/is_dormant cleanly
    assert decs[dec_fresh_id]["usage_count"] == 0
    assert decs[dec_fresh_id]["last_used_at"] is None
    assert decs[dec_fresh_id]["days_unused"] == 0
    assert decs[dec_fresh_id]["is_dormant"] is False

    assert decs[dec_dormant_id]["usage_count"] == 0
    assert decs[dec_dormant_id]["last_used_at"] is None
    assert decs[dec_dormant_id]["days_unused"] == 45
    assert decs[dec_dormant_id]["is_dormant"] is True

    # Summary dormancy counts
    assert data["summary"]["dormant_memories"] == 1
    assert data["summary"]["dormant_decisions"] == 1
    assert data["summary"]["dormant_artifacts"] == 2


def test_wake_endpoint_for_dormant_decayed_archived_and_unknown_items(tmp_path: Path) -> None:
    store = HubStore(tmp_path)
    ev1 = _seed_raw(store, source_id="w1", text="Dormant memory source")
    ev2 = _seed_raw(store, source_id="w2", text="Decayed expired memory source")
    ev3 = _seed_raw(store, source_id="w3", text="UI archived memory source")
    ev4 = _seed_raw(store, source_id="w4", text="Decision wake source")

    m_dormant = store.save_manual_memory(
        MemoryCurationIn(
            title="Dormant active memory",
            body="Created 45 days ago and never recalled.",
            kind="fact",
            project="demo-proj",
            evidence_ids=[ev1],
        )
    )
    m_decayed = store.save_manual_memory(
        MemoryCurationIn(
            title="Decayed expired memory",
            body="Was decayed and had an expired TTL.",
            kind="fact",
            project="demo-proj",
            evidence_ids=[ev2],
        )
    )
    m_archived = store.save_manual_memory(
        MemoryCurationIn(
            title="Archived via feedback memory",
            body="Soft deleted and dismissed via adjudication.",
            kind="preference",
            project="demo-proj",
            evidence_ids=[ev3],
        )
    )
    batch = store.commit_curation_batch(
        CurationBatchIn(
            curator_agent="test-curator",
            decisions=[
                DecisionCurationIn(
                    project="demo-proj",
                    topic="dormant_dec",
                    statement="Dormant active decision.",
                    evidence_ids=[ev4],
                ),
                DecisionCurationIn(
                    project="demo-proj",
                    topic="retracted_dec",
                    statement="Retracted archived decision.",
                    evidence_ids=[ev4],
                ),
            ],
        )
    )
    dec_dormant_id, dec_retracted_id = batch["committed"]["decisions"]

    now = now_ms()
    ts_45d = now - 45 * _DAY_MS
    ts_past_exp = now - 5 * _DAY_MS

    with store._tx(True) as conn:
        conn.execute(
            "UPDATE memories SET created_at=?, updated_at=?, last_used_at=NULL WHERE id=?",
            (ts_45d, ts_45d, m_dormant["id"]),
        )
        conn.execute(
            """UPDATE memories
               SET created_at=?, updated_at=?, decayed=1, decay_reason='unused_decay',
                   decayed_at=?, expires_at=?, scope='ephemeral'
               WHERE id=?""",
            (ts_45d, ts_45d, ts_past_exp, ts_past_exp, m_decayed["id"]),
        )
        conn.execute(
            "UPDATE decisions SET created_at=?, updated_at=? WHERE id=?",
            (ts_45d, ts_45d, dec_dormant_id),
        )

    # Archive m_archived via soft-delete + dismiss adjudication (mirrors UI archive flow)
    store.delete_memory(m_archived["id"])
    adj_path = tmp_path / "eval" / "human_adjudications.jsonl"
    adj_path.parent.mkdir(parents=True, exist_ok=True)
    adj_path.write_text(
        json.dumps(
            {
                "target_kind": "memory",
                "target_id": m_archived["id"],
                "verdict": "noise",
                "note": "",
                "project": "demo-proj",
                "snapshot_summary": "",
                "recorded_at_ms": now - 1000,
            }
        )
        + "\n",
        encoding="utf-8",
    )

    # Retract dec_retracted_id
    store.retract_decision(dec_retracted_id, reason="archived", author="owner")

    client = TestClient(create_workbench_app(tmp_path))

    # 1. Wake active dormant memory
    r_w1 = client.post(f"/api/memory/{m_dormant['id']}/wake")
    assert r_w1.status_code == 200
    b_w1 = r_w1.json()
    assert b_w1["ok"] is True
    assert b_w1["id"] == m_dormant["id"]
    assert isinstance(b_w1["last_used_at"], int) and b_w1["last_used_at"] >= now

    # 2. Wake decayed + expired memory -> restored cleanly
    r_w2 = client.post(f"/api/memory/{m_decayed['id']}/wake")
    assert r_w2.status_code == 200
    assert r_w2.json()["ok"] is True
    assert r_w2.json()["restored"] is True

    # 3. Wake soft-deleted + adjudicated archived memory -> active again and re-indexed in FTS
    r_w3 = client.post(f"/api/memory/{m_archived['id']}/wake")
    assert r_w3.status_code == 200
    assert r_w3.json()["ok"] is True
    assert r_w3.json()["restored"] is True

    # 4. Wake dormant active decision -> updated_at refreshed, no longer dormant
    r_w4 = client.post(f"/api/memory/{dec_dormant_id}/wake")
    assert r_w4.status_code == 200
    assert r_w4.json()["ok"] is True
    assert r_w4.json()["id"] == dec_dormant_id

    # 5. Wake retracted decision -> status restored to active and re-indexed in FTS
    r_w5 = client.post(f"/api/memory/{dec_retracted_id}/wake")
    assert r_w5.status_code == 200
    assert r_w5.json()["ok"] is True
    assert r_w5.json()["restored"] is True

    # Verify via GET /api/memory/atlas (default active-only) that ALL 5 items are active & non-dormant
    atlas = client.get("/api/memory/atlas").json()
    mems = {m["id"]: m for m in atlas["memories"]}
    decs = {d["id"]: d for d in atlas["decisions"]}

    for mid in (m_dormant["id"], m_decayed["id"], m_archived["id"]):
        assert mid in mems
        assert mems[mid]["active"] is True
        assert mems[mid]["deleted"] is False
        assert mems[mid]["decayed"] is False
        assert mems[mid]["expires_at"] is None
        assert mems[mid]["is_dormant"] is False
        assert mems[mid]["days_unused"] == 0
        assert mems[mid]["last_used_at"] is not None

    for did in (dec_dormant_id, dec_retracted_id):
        assert did in decs
        assert decs[did]["active"] is True
        assert decs[did]["status"] == "active"
        assert decs[did]["invalid_at"] is None
        assert decs[did]["is_dormant"] is False
        assert decs[did]["days_unused"] == 0

    # Verify FTS rows restored for deleted memory & retracted decision
    with store._tx(False) as conn:
        assert (
            conn.execute(
                "SELECT 1 FROM memories_fts WHERE memory_id = ?", (m_archived["id"],)
            ).fetchone()
            is not None
        )
        assert (
            conn.execute(
                "SELECT 1 FROM decisions_fts WHERE decision_id = ?", (dec_retracted_id,)
            ).fetchone()
            is not None
        )

    # 6. Unknown ID returns HTTP 404
    r_404 = client.post("/api/memory/mem_does_not_exist/wake")
    assert r_404.status_code == 404

    # 7. Security middleware rejects untrusted external Origin on /api/memory/{id}/wake
    r_ext = client.post(
        f"/api/memory/{m_dormant['id']}/wake",
        headers={"Origin": "https://evil.example"},
    )
    assert r_ext.status_code == 403
