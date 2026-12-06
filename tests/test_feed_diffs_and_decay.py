"""End-to-end tests for REC-116 (Codex-style usage decay & idempotent dream_diffs) and REC-117 (Main Feed Diff API)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from context_eval.workbench import create_workbench_app
from context_hub.api import create_app
from context_hub.models import MemoryCurationIn, RawEventIn, now_ms
from context_hub.store import HubStore


def _seed_raw(store: HubStore, *, text: str, project: str = "demo-proj") -> str:
    res = store.ingest_event(
        RawEventIn(
            source="ai_chat",
            kind="chat_turn",
            t_start=now_ms() - 60_000,
            t_end=now_ms() - 60_000,
            actor="self",
            project=project,
            content={"title": "demo", "text": text},
            provenance={"connector": "test", "source_id": f"s-{abs(hash(text))}"},
        )
    )
    return str(res["event"]["id"])


def test_rec116_usage_tracking_and_30d_unused_decay(tmp_path: Path) -> None:
    store = HubStore(tmp_path)
    ev1 = _seed_raw(store, text="Prefer concise Chinese summaries for project updates")
    ev2 = _seed_raw(store, text="Remember this old unused experiment note")
    ev3 = _seed_raw(store, text="Human edited durable preference should never auto-decay")

    m_hot = store.save_manual_memory(
        MemoryCurationIn(
            title="Concise Chinese summaries",
            body="Prefer concise Chinese summaries for project updates.",
            kind="preference",
            project="demo-proj",
            evidence_ids=[ev1],
        )
    )
    m_cold = store.save_manual_memory(
        MemoryCurationIn(
            title="Old unused experiment",
            body="Old experiment note never recalled again.",
            kind="fact",
            project="demo-proj",
            evidence_ids=[ev2],
        )
    )
    m_manual = store.save_manual_memory(
        MemoryCurationIn(
            title="Human edited rule",
            body="Human edited durable preference.",
            kind="preference",
            project="demo-proj",
            evidence_ids=[ev3],
        )
    )

    # Recall triggers atomic usage_count bump on returned memories
    pack = store.get_context_pack(query="concise Chinese summaries", project="demo-proj", agent=True)
    recalled_ids = [m["id"] for m in pack["memories"]]
    assert m_hot["id"] in recalled_ids
    mems_after = {m["id"]: m for m in store.list_memories(agent=True)}
    assert mems_after[m_hot["id"]]["usage_count"] >= 1
    assert mems_after[m_hot["id"]]["last_used_at"] is not None

    # Simulate 35 days elapsed: cold unused item decays; manual_edited & high-usage survive
    now = now_ms()
    old_ts = now - 35 * 86_400_000
    with store._tx(True) as conn:
        conn.execute(
            "UPDATE memories SET created_at=?, updated_at=?, last_used_at=NULL, usage_count=0 WHERE id=?",
            (old_ts, old_ts, m_cold["id"]),
        )
        conn.execute(
            "UPDATE memories SET created_at=?, updated_at=?, manual_edited=1 WHERE id=?",
            (old_ts, old_ts, m_manual["id"]),
        )
        conn.execute(
            "UPDATE memories SET created_at=?, updated_at=?, last_used_at=?, usage_count=6 WHERE id=?",
            (old_ts, old_ts, old_ts, m_hot["id"]),
        )

    decayed = store.decay_unused_memories(max_unused_days=30, now_ts_ms=now)
    decayed_ids = [d["id"] for d in decayed]
    assert m_cold["id"] in decayed_ids
    assert m_manual["id"] not in decayed_ids
    # High-usage (usage_count >= 5) gets double grace (60 days), so 35 days does not decay it
    assert m_hot["id"] not in decayed_ids

    # Decayed memory is excluded from default agent list_memories
    visible_ids = {m["id"] for m in store.list_memories(agent=True)}
    assert m_cold["id"] not in visible_ids
    assert m_hot["id"] in visible_ids
    assert m_manual["id"] in visible_ids


def test_rec116_and_rec117_periodic_diff_idempotency_annotate_revert_and_api(tmp_path: Path) -> None:
    store = HubStore(tmp_path)
    # Seed a shareable evidence row that contains synthetic PII to verify outbound redaction in Feed previews
    ev_sens = _seed_raw(
        store,
        text="Confirm naming rule; contact demo.owner@example.com or 192.168.10.22 for check",
    )
    m1 = store.save_manual_memory(
        MemoryCurationIn(
            title="Clear naming preference",
            body="Prefer clear, natural product naming.",
            kind="preference",
            project="demo-proj",
            evidence_ids=[ev_sens],
        )
    )

    # AutoDream Phase 4 emits periodic diff batch
    dream1 = store.prune_and_reindex(curator_agent="test-curator", summary="Nightly dream")
    assert dream1["ok"] is True
    assert len(dream1["dream_diffs"]) >= 1
    diff_id = dream1["dream_diffs"][0]["id"]

    # Idempotent replay with no new changes emits ZERO duplicate diffs
    dream2 = store.prune_and_reindex(curator_agent="test-curator", summary="Replay")
    assert dream2["dream_diffs"] == []

    # Test Workbench API (/api/v1/feed/memory-diffs, /annotate, /revert)
    wb_app = create_workbench_app(tmp_path)
    wb_client = TestClient(wb_app)

    r_list = wb_client.get("/api/v1/feed/memory-diffs")
    assert r_list.status_code == 200
    body = r_list.json()
    assert body["total_batches"] == 1
    item = body["batches"][0]["items"][0]
    assert item["id"] == diff_id
    # Evidence preview MUST be outbound-redacted!
    assert item["evidence_previews"]
    preview_txt = item["evidence_previews"][0]["snippet"]
    assert "demo.owner@example.com" not in preview_txt
    assert "192.168.10.22" not in preview_txt
    assert "[REDACTED:email]" in preview_txt

    # Annotate via natural language one-liner
    r_ann = wb_client.post(
        f"/api/v1/feed/memory-diffs/{diff_id}/annotate",
        json={"annotation": "这条只针对消费级产品生效"},
    )
    assert r_ann.status_code == 200
    assert r_ann.json()["diff"]["status"] == "annotated"

    # Annotation immediately surfaces in next Dream status & locks manual_edited
    ds = store.get_dream_status(agent=True)
    assert len(ds["pending_feed_annotations"]) == 1
    assert "只针对消费级产品生效" in ds["pending_feed_annotations"][0]["user_annotation"]
    mem_row = {m["id"]: m for m in store.list_memories(agent=False)}[m1["id"]]
    assert mem_row["manual_edited"] is True

    # Test Hub API as well (owner token auth)
    hub_app = create_app(tmp_path)
    owner_token = hub_app.state.owner_token
    hub_client = TestClient(hub_app)
    r_hub = hub_client.get(
        "/api/v1/feed/memory-diffs",
        headers={"Authorization": f"Bearer {owner_token}"},
    )
    assert r_hub.status_code == 200
    assert r_hub.json()["total_items"] == 1

    # One-click revert removes the newly added memory cleanly & hides reverted diff by default
    r_rev = wb_client.post(f"/api/v1/feed/memory-diffs/{diff_id}/revert")
    assert r_rev.status_code == 200
    assert r_rev.json()["action_taken"] == "deleted_added_memory"
    assert m1["id"] not in {m["id"] for m in store.list_memories(agent=False)}
    assert wb_client.get("/api/v1/feed/memory-diffs").json()["total_items"] == 0

    # REC-120: Repeating revert on an already-reverted diff MUST be idempotent (200 OK, zero 404)
    r_rev2 = wb_client.post(f"/api/v1/feed/memory-diffs/{diff_id}/revert")
    assert r_rev2.status_code == 200
    assert r_rev2.json()["action_taken"] == "already_reverted"


def test_rec120_revert_tolerates_pre_deleted_target_and_single_pass_list_projects(
    tmp_path: Path, monkeypatch
) -> None:
    store = HubStore(tmp_path)
    ev1 = _seed_raw(store, text="Orphan memory target check", project="proj-alpha")
    ev2 = _seed_raw(store, text="Second project activity check", project="proj-beta")
    m1 = store.save_manual_memory(
        MemoryCurationIn(
            title="Ephemeral test memory",
            body="Will be deleted externally before Feed revert.",
            kind="fact",
            project="proj-alpha",
            evidence_ids=[ev1],
        )
    )
    dream = store.prune_and_reindex(curator_agent="test-curator", summary="Batch")
    diff_id = dream["dream_diffs"][0]["id"]

    # Delete target memory out-of-band (e.g. from Memory Library page)
    store.delete_memory(m1["id"])

    # Count sync_markdown_memory_layer invocations during revert (must be <= 1, never double-synced)
    sync_calls = {"n": 0}
    orig_sync = store.sync_markdown_memory_layer

    def _counted_sync() -> list[str]:
        sync_calls["n"] += 1
        return orig_sync()

    monkeypatch.setattr(store, "sync_markdown_memory_layer", _counted_sync)

    res = store.revert_dream_diff(diff_id)
    assert res["ok"] is True
    assert res["action_taken"] == "already_deleted_memory"
    assert res["diff"]["status"] == "reverted"
    assert sync_calls["n"] == 1

    # Verify GROUP BY list_projects returns exact counts for both projects
    projs = {p["project"]: p for p in store.list_projects(agent=False)}
    assert projs["proj-alpha"]["event_count"] == 1
    assert projs["proj-beta"]["event_count"] == 1
    assert ev2  # silence unused lint


def test_rec140_dream_status_ignores_historical_pending_backlog(tmp_path: Path) -> None:
    store = HubStore(tmp_path)
    base_ts = now_ms() - 72 * 3_600_000

    # Seed 20 historical pending episodes (each in its own explicit session)
    for idx in range(20):
        t = base_ts + idx * 60_000
        store.ingest_event(
            RawEventIn(
                source="ai_chat",
                kind="chat_turn",
                t_start=t,
                t_end=t,
                actor="self",
                project="proj-backlog",
                episode_id=f"ep-hist-{idx}",
                content={"title": f"Historical turn {idx}", "text": f"Historical discussion item {idx}"},
                provenance={"connector": "test", "source_id": f"hist-{idx}"},
            )
        )

    # Before first consolidation: all 20 count as new_pending_episodes and trigger due=True
    ds_initial = store.get_dream_status(agent=True)
    assert ds_initial["due"] is True
    assert ds_initial["pending_episodes"] == 20
    assert ds_initial["new_pending_episodes"] == 20
    assert ds_initial["historical_pending_episodes"] == 0
    hot_before = store.render_hot_memory_index(agent=True, include_dream_hint=True)
    assert "AutoDream consolidation is due" in hot_before

    # Run consolidation without curating old historical episodes (mirrors 72h lookback window)
    store.prune_and_reindex(curator_agent="test-curator", summary="Daily consolidation")
    ds_after = store.get_dream_status(agent=True)
    assert ds_after["last_consolidated_at_ms"] is not None
    assert ds_after["pending_episodes"] == 20
    assert ds_after["new_pending_episodes"] == 0
    assert ds_after["historical_pending_episodes"] == 20
    assert ds_after["due"] is False
    assert ds_after["reasons"] == []
    hot_after = store.render_hot_memory_index(agent=True, include_dream_hint=True)
    assert "AutoDream consolidation is due" not in hot_after

    # Add 6 fresh episodes after last_consolidated_at_ms: still below surge threshold (15) inside 24h
    last_ms = int(ds_after["last_consolidated_at_ms"])
    for idx in range(6):
        t = last_ms + 1_000 + idx * 1_000
        store.ingest_event(
            RawEventIn(
                source="ai_chat",
                kind="chat_turn",
                t_start=t,
                t_end=t,
                actor="self",
                project="proj-backlog",
                episode_id=f"ep-fresh-{idx}",
                content={"title": f"Fresh turn {idx}", "text": f"Fresh discussion item {idx}"},
                provenance={"connector": "test", "source_id": f"fresh-{idx}"},
            )
        )

    ds_six = store.get_dream_status(agent=True, min_hours=24.0, min_pending_episodes=5)
    assert ds_six["pending_episodes"] == 26
    assert ds_six["new_pending_episodes"] == 6
    assert ds_six["historical_pending_episodes"] == 20
    assert ds_six["due"] is False

    # Once time gate opens (min_hours=0), 6 new pending episodes (>=5) trigger due=True
    ds_time_open = store.get_dream_status(agent=True, min_hours=0.0, min_pending_episodes=5)
    assert ds_time_open["due"] is True
    assert any("上次整理后新增 6 个待整理情景" in r for r in ds_time_open["reasons"])

    # Adding 9 more fresh episodes (total 15 new) triggers surge gate even inside 24h
    for idx in range(6, 15):
        t = last_ms + 1_000 + idx * 1_000
        store.ingest_event(
            RawEventIn(
                source="ai_chat",
                kind="chat_turn",
                t_start=t,
                t_end=t,
                actor="self",
                project="proj-backlog",
                episode_id=f"ep-fresh-{idx}",
                content={"title": f"Fresh turn {idx}", "text": f"Fresh discussion item {idx}"},
                provenance={"connector": "test", "source_id": f"fresh-{idx}"},
            )
        )

    ds_surge = store.get_dream_status(agent=True, min_hours=24.0, min_pending_episodes=5)
    assert ds_surge["pending_episodes"] == 35
    assert ds_surge["new_pending_episodes"] == 15
    assert ds_surge["historical_pending_episodes"] == 20
    assert ds_surge["due"] is True
    assert any("上次整理后新增待整理情景较多（15 条）" in r for r in ds_surge["reasons"])
    store.close()
