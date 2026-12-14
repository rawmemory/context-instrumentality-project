"""Tests for REC-247: AutoDream live-append reconciliation and IM session delta query speedup."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from context_eval.workbench import create_workbench_app
from context_eval.workbench_channels_vault import (
    _get_im_sessions_by_key,
    _invalidate_im_sessions_cache,
    _probe_raw_events_state,
)
from context_hub.dream_runner import (
    StaleCurationError,
    _apply_structured_dream_payload,
    prepare_daily_dream_brief,
    run_daily_dream,
)
from context_hub.models import CurationBatchIn, DecisionCurationIn, MemoryCurationIn, now_ms
from context_hub.store import HubStore


def _ingest_episode_event(
    store: HubStore,
    *,
    ep_id: str,
    src_id: str,
    text: str,
    tier: str = "shareable",
    project: str | None = "demo-proj",
    t_offset: int = 0,
) -> dict[str, Any]:
    ts = now_ms() - 60_000 + t_offset
    return store.ingest_event(
        {
            "source": "browser",
            "kind": "page_read",
            "t_start": ts,
            "t_end": ts + 1000,
            "actor": "self",
            "device_id": "test-mac",
            "project": project,
            "episode_id": ep_id,
            "content": {"title": f"Title {src_id}", "text": text, "url": f"https://example.org/{src_id}"},
            "provenance": {"connector": "browser-mv3", "source_id": src_id},
            "privacy": {"tier": tier},
        }
    )["event"]


def test_autodream_defers_only_live_appended_episode_and_commits_untouched_work(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "hub_append")
    ev1 = _ingest_episode_event(
        store,
        ep_id="ep_stable",
        src_id="s1",
        text="We decided to standardize all local caches on SQLite WAL with deterministic checkpoints.",
    )
    ev2 = _ingest_episode_event(
        store,
        ep_id="ep_active",
        src_id="s2",
        text="Drafting deployment checklist for upcoming beta milestone release.",
    )

    brief = prepare_daily_dream_brief(store, allow_local_only=False, expand_on_empty=False)
    assert set(brief["episode_revisions"]) == {"ep_stable", "ep_active"}

    # Simulate a background collector appending another shareable event to ep_active during LLM inference
    _ingest_episode_event(
        store,
        ep_id="ep_active",
        src_id="s2_live_append",
        text="New follow-up page visited while AutoDream inference was still running.",
        t_offset=5_000,
    )
    assert store.get_episode("ep_active")["revision"] > brief["episode_revisions"]["ep_active"]

    parsed = {
        "summary": "Daily synthesis complete",
        "episodes": [
            {"episode_id": "ep_stable", "title": "SQLite WAL standard", "summary": "Standardized WAL cache.", "evidence_ids": [ev1["id"]]},
            {"episode_id": "ep_active", "title": "Beta checklist", "summary": "Drafted checklist.", "evidence_ids": [ev2["id"]]},
        ],
        "memories": [
            {
                "kind": "workflow",
                "confidence": "confirmed",
                "title": "Use SQLite WAL checkpoints",
                "body": "Standardize local caches on SQLite WAL with deterministic checkpoints.",
                "project": "demo-proj",
                "scope": "project",
                "evidence_ids": [ev1["id"]],
            },
            {
                "kind": "fact",
                "confidence": "confirmed",
                "title": "Deferred active episode fact",
                "body": "Must be deferred because ep_active received new events during inference.",
                "project": "demo-proj",
                "scope": "project",
                "evidence_ids": [ev2["id"]],
            },
        ],
        "decisions": [],
    }

    summary = _apply_structured_dream_payload(
        store,
        parsed=parsed,
        brief=brief,
        curator_agent="autodream:test:v1",
        allow_local_only=False,
    )
    assert "顺延 1 段" in summary
    # Untouched episode curated + its memory saved
    assert store.get_episode("ep_stable")["status"] == "curated"
    # Live-appended episode stays pending_curation (NOT prematurely retired!)
    assert store.get_episode("ep_active")["status"] == "pending_curation"
    # Only the untouched episode's memory committed; active episode's memory deferred cleanly
    mems = store.list_memories(limit=20, agent=False)
    titles = {m["title"] for m in mems}
    assert "Use SQLite WAL checkpoints" in titles
    assert "Deferred active episode fact" not in titles


def test_autodream_fails_closed_on_privacy_tightening_manual_edit_or_all_mutated(tmp_path: Path) -> None:
    # Case 1: privacy tightened on live-appended episode -> MUST fail closed
    store1 = HubStore(tmp_path / "hub_priv")
    ev1 = _ingest_episode_event(store1, ep_id="ep_a", src_id="a1", text="Public technical specification notes.")
    _ingest_episode_event(store1, ep_id="ep_b", src_id="b1", text="Initial public outline before private note.")
    brief1 = prepare_daily_dream_brief(store1, allow_local_only=False, expand_on_empty=False)

    _ingest_episode_event(
        store1,
        ep_id="ep_b",
        src_id="b2_priv",
        text="Private note added during inference.",
        tier="local_only",
        t_offset=4_000,
    )
    assert store1.get_episode("ep_b")["privacy_tier"] == "local_only"
    with pytest.raises(RuntimeError, match="Curation inventory changed"):
        _apply_structured_dream_payload(
            store1,
            parsed={"summary": "ok", "episodes": [{"episode_id": "ep_a", "title": "A", "summary": "S", "evidence_ids": [ev1["id"]]}]},
            brief=brief1,
            curator_agent="autodream:test:v1",
            allow_local_only=False,
        )

    # Case 2: evidence deleted during inference -> MUST fail closed
    store2 = HubStore(tmp_path / "hub_del")
    ev_x = _ingest_episode_event(store2, ep_id="ep_x", src_id="x1", text="First session notes for curation.")
    _ingest_episode_event(store2, ep_id="ep_y", src_id="y1", text="Second session notes for curation.")
    brief2 = prepare_daily_dream_brief(store2, allow_local_only=False, expand_on_empty=False)
    store2.delete_raw(ev_x["id"])
    with pytest.raises(RuntimeError, match="Curation evidence changed"):
        _apply_structured_dream_payload(
            store2,
            parsed={"summary": "ok", "episodes": []},
            brief=brief2,
            curator_agent="autodream:test:v1",
            allow_local_only=False,
        )

    # Case 3: memory mutated during inference -> MUST fail closed
    store3 = HubStore(tmp_path / "hub_mem")
    ev_m = _ingest_episode_event(store3, ep_id="ep_m", src_id="m1", text="Memory baseline note.")
    _ingest_episode_event(store3, ep_id="ep_n", src_id="n1", text="Second memory baseline note.")
    store3.commit_curation_batch(
        CurationBatchIn(
            curator_agent="owner",
            memories=[
                MemoryCurationIn(
                    kind="fact",
                    title="Existing fact",
                    body="Original value.",
                    project="demo-proj",
                    evidence_ids=[ev_m["id"]],
                )
            ],
        )
    )
    mem = store3.list_memories(limit=5, agent=False)[0]
    brief3 = prepare_daily_dream_brief(store3, allow_local_only=False, expand_on_empty=False)
    store3.commit_curation_batch(
        CurationBatchIn(
            curator_agent="owner",
            memories=[
                MemoryCurationIn(
                    id=mem["id"],
                    kind="fact",
                    title="Existing fact",
                    body="Updated by user during inference.",
                    project="demo-proj",
                    evidence_ids=[ev_m["id"]],
                )
            ],
        )
    )
    with pytest.raises(RuntimeError, match="Curation inventory changed"):
        _apply_structured_dream_payload(
            store3,
            parsed={"summary": "ok", "episodes": []},
            brief=brief3,
            curator_agent="autodream:test:v1",
            allow_local_only=False,
        )


def test_im_session_delta_uses_pk_seek_and_probe_tracks_deletes(tmp_path: Path) -> None:
    hub_dir = tmp_path / "hub_perf"
    store = HubStore(hub_dir)
    db_path = hub_dir / "hub.sqlite3"
    ts = now_ms() - 30_000

    first = store.ingest_event(
        {
            "source": "im.demo",
            "kind": "message",
            "t_start": ts,
            "t_end": ts,
            "actor": "Alice",
            "content": {"title": "Team · Alice", "text": "Initial check-in message"},
            "context": {"session_id": "sess_alpha", "session_name": "Team Alpha", "is_group": True},
            "provenance": {"connector": "demo-im", "source_id": "im-1"},
            "privacy": {"tier": "local_only"},
        }
    )["event"]

    _invalidate_im_sessions_cache(db_path)
    by_key_1 = _get_im_sessions_by_key(db_path)
    assert ("sess_alpha", "im.demo") in by_key_1
    assert by_key_1[("sess_alpha", "im.demo")]["message_count"] == 1

    # Verify delta query plan explicitly uses INTEGER PRIMARY KEY (rowid>?) rather than scanning idx_raw_source_session
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        plan_rows = conn.execute(
            """EXPLAIN QUERY PLAN
               SELECT json_extract(event_json, '$.context.session_id') AS sid, source, COUNT(*)
               FROM raw_events NOT INDEXED
               WHERE rowid > ? AND deleted = 0
                 AND source NOT IN ('browser', 'clipboard', 'window', 'voice', 'vault', 'ai_chat', 'notes.manual')
                 AND json_extract(event_json, '$.context.session_id') IS NOT NULL
               GROUP BY sid, source""",
            (0,),
        ).fetchall()
        plan_text = " ".join(str(r[3]) for r in plan_rows)
        assert "INTEGER PRIMARY KEY (rowid>?)" in plan_text

        act1, del1, max1, priv1 = _probe_raw_events_state(conn)
        assert act1 == 1 and del1 == 0 and max1 >= 1 and priv1.get("local_only") == 1
    finally:
        conn.close()

    # Append a second message -> delta path updates session cleanly
    store.ingest_event(
        {
            "source": "im.demo",
            "kind": "message",
            "t_start": ts + 1000,
            "t_end": ts + 1000,
            "actor": "Bob",
            "content": {"title": "Team · Bob", "text": "Second message in delta"},
            "context": {"session_id": "sess_alpha", "session_name": "Team Alpha", "is_group": True},
            "provenance": {"connector": "demo-im", "source_id": "im-2"},
            "privacy": {"tier": "local_only"},
        }
    )
    client = TestClient(create_workbench_app(hub_dir))
    resp = client.get("/api/channels/chat/sessions/known?source=im.demo")
    assert resp.status_code == 200
    assert resp.json()["count"] == 1
    assert resp.json()["sessions"][0]["message_count"] == 2

    # Deleting first row MUST invalidate delta assumption and reflect exact remaining count = 1
    store.delete_raw(first["id"])
    resp2 = client.get("/api/channels/chat/sessions/known?source=im.demo")
    assert resp2.status_code == 200
    assert resp2.json()["sessions"][0]["message_count"] == 1

    # Also verify bucket_src != "" delta path (`source_filter="im.demo"`)
    store.ingest_event(
        {
            "source": "im.demo",
            "kind": "message",
            "t_start": ts + 2000,
            "t_end": ts + 2000,
            "actor": "Cara",
            "content": {"title": "Team · Cara", "text": "Third message in filtered bucket"},
            "context": {"session_id": "sess_beta", "session_name": "Team Beta", "is_group": True},
            "provenance": {"connector": "demo-im", "source_id": "im-3"},
            "privacy": {"tier": "local_only"},
        }
    )
    by_filtered = _get_im_sessions_by_key(db_path, source_filter="im.demo")
    assert ("sess_beta", "im.demo") in by_filtered
    assert by_filtered[("sess_beta", "im.demo")]["message_count"] == 1
    store.ingest_event(
        {
            "source": "im.demo",
            "kind": "message",
            "t_start": ts + 3000,
            "t_end": ts + 3000,
            "actor": "Dan",
            "content": {"title": "Team · Dan", "text": "Fourth message hits filtered delta"},
            "context": {"session_id": "sess_beta", "session_name": "Team Beta", "is_group": True},
            "provenance": {"connector": "demo-im", "source_id": "im-4"},
            "privacy": {"tier": "local_only"},
        }
    )
    by_filtered_2 = _get_im_sessions_by_key(db_path, source_filter="im.demo")
    assert by_filtered_2[("sess_beta", "im.demo")]["message_count"] == 2


def test_autodream_deferral_blocks_unscoped_deletions_cross_citations_and_propagates_pending_review(
    tmp_path: Path,
) -> None:
    store = HubStore(tmp_path / "hub_unscoped")
    ev0 = _ingest_episode_event(store, ep_id="ep_base", src_id="base1", text="Baseline decision about cache engine.")
    store.commit_curation_batch(
        CurationBatchIn(
            curator_agent="owner",
            memories=[
                MemoryCurationIn(
                    kind="workflow",
                    title="Keep existing workflow X",
                    body="Original workflow X that must not be deleted when replacement episode is deferred.",
                    project="demo-proj",
                    evidence_ids=[ev0["id"]],
                )
            ],
            decisions=[
                DecisionCurationIn(
                    topic="cache-engine",
                    statement="Keep decision X",
                    project="demo-proj",
                    evidence_ids=[ev0["id"]],
                )
            ],
        )
    )
    existing_mem = store.list_memories(limit=5, agent=False)[0]
    existing_dec = store.list_decisions(limit=5, agent=False)[0]
    dr = store.prune_and_reindex(curator_agent="seed", summary="seed")
    diff_id = dr["dream_diffs"][0]["id"]
    store.annotate_dream_diff(diff_id, "Double check workflow X")

    ev1 = _ingest_episode_event(store, ep_id="ep_stable", src_id="st1", text="Adopted pytest coverage gates for CI.")
    ev2 = _ingest_episode_event(store, ep_id="ep_active", src_id="ac1", text="Considering replacing workflow X with Y.")
    brief = prepare_daily_dream_brief(store, allow_local_only=False, expand_on_empty=False)

    # Live append into ep_active during inference
    _ingest_episode_event(
        store,
        ep_id="ep_active",
        src_id="ac2_live",
        text="Actually keep workflow X unchanged for now.",
        t_offset=5_000,
    )

    parsed = {
        "summary": "Partial commit",
        "episodes": [
            {"episode_id": "ep_stable", "title": "CI gates", "summary": "Adopted pytest coverage gates.", "evidence_ids": [ev1["id"]]},
            {"episode_id": "ep_active", "title": "Workflow change", "summary": "Replace X with Y.", "evidence_ids": [ev2["id"]]},
        ],
        "memories": [
            {
                "kind": "workflow",
                "confidence": "confirmed",
                "title": "Pytest CI coverage gate",
                "body": "Enforce pytest coverage gate on pull requests.",
                "project": "demo-proj",
                "scope": "project",
                "evidence_ids": [ev1["id"]],
            },
            {
                "kind": "fact",
                "confidence": "confirmed",
                "title": "Cross-episode hybrid memory",
                "body": "Cites both stable and deferred episodes — must be dropped.",
                "project": "demo-proj",
                "scope": "project",
                "evidence_ids": [ev1["id"], ev2["id"]],
            },
            {
                "kind": "preference",
                "confidence": "speculative",
                "title": "Speculative preference for review queue",
                "body": "Should propagate to brief['pending_review'].",
                "project": "demo-proj",
                "scope": "project",
                "evidence_ids": [ev1["id"]],
            },
        ],
        "decisions": [],
        "delete_memory_ids": [existing_mem["id"]],
        "retract_decision_ids": [existing_dec["id"]],
        "applied_annotation_ids": [diff_id],
    }

    _apply_structured_dream_payload(
        store,
        parsed=parsed,
        brief=brief,
        curator_agent="autodream:test:v1",
        allow_local_only=False,
    )

    # Existing memory, decision, and pending annotation MUST survive deferral intact!
    live_mems = {m["id"]: m for m in store.list_memories(limit=20, agent=False)}
    assert existing_mem["id"] in live_mems
    assert all(m["title"] != "Cross-episode hybrid memory" for m in live_mems.values())
    live_decs = {d["id"]: d for d in store.list_decisions(limit=20, agent=False)}
    assert existing_dec["id"] in live_decs and live_decs[existing_dec["id"]]["status"] == "active"
    pending_anns = [a["id"] for a in store.list_pending_diff_annotations(limit=20)]
    assert diff_id in pending_anns
    # pending_review count from scoped_brief propagated back to caller brief
    assert int(brief.get("pending_review") or 0) >= 1


def test_autodream_fails_closed_on_unsampled_withdrawal_mixed_privacy_manual_edit_project_and_all_mutated(
    tmp_path: Path,
) -> None:
    # 1. Un-sampled event deletion inside >10-event episode sets boundary_reason='evidence_withdrawn' & lowers active count
    store_w = HubStore(tmp_path / "hub_unsampled_withdraw")
    ev_ids_w: list[str] = []
    for idx in range(14):
        ev = _ingest_episode_event(
            store_w,
            ep_id="ep_large",
            src_id=f"lg_{idx}",
            text=f"Detailed architectural review note number {idx} covering storage layers.",
            t_offset=idx * 500,
        )
        ev_ids_w.append(ev["id"])
    ev_other = _ingest_episode_event(store_w, ep_id="ep_other", src_id="oth_1", text="Independent stable session note.")
    brief_w = prepare_daily_dream_brief(store_w, allow_local_only=False, expand_on_empty=False)
    sampled = set(brief_w["valid_evidence_ids"])
    unsampled = [eid for eid in ev_ids_w if eid not in sampled]
    assert unsampled, "Expected >10 events to leave at least one un-sampled event"
    store_w.delete_raw(unsampled[0])
    with pytest.raises(StaleCurationError, match="Curation inventory changed"):
        _apply_structured_dream_payload(
            store_w,
            parsed={"summary": "ok", "episodes": [{"episode_id": "ep_other", "title": "O", "summary": "S", "evidence_ids": [ev_other["id"]]}]},
            brief=brief_w,
            curator_agent="autodream:test:v1",
            allow_local_only=False,
        )

    # 2. Un-sampled privacy tightening in a mixed episode whose episode privacy_tier was already local_only
    store_m = HubStore(tmp_path / "hub_mixed_priv")
    _ingest_episode_event(store_m, ep_id="ep_mix", src_id="mx_priv", text="Initial private note.", tier="local_only", t_offset=0)
    mix_share_ids: list[str] = []
    for idx in range(14):
        ev = _ingest_episode_event(
            store_m,
            ep_id="ep_mix",
            src_id=f"mx_{idx}",
            text=f"Shareable architecture topic {idx} discussed in mixed session.",
            tier="shareable",
            t_offset=(idx + 1) * 500,
        )
        mix_share_ids.append(ev["id"])
    _ingest_episode_event(store_m, ep_id="ep_other_m", src_id="om_1", text="Stable note.")
    brief_m = prepare_daily_dream_brief(store_m, allow_local_only=False, expand_on_empty=False)
    unsampled_share = [eid for eid in mix_share_ids if eid not in set(brief_m["valid_evidence_ids"])]
    assert unsampled_share
    store_m.update_raw_privacy(unsampled_share[0], "local_only")
    with pytest.raises(StaleCurationError, match="Curation inventory changed"):
        _apply_structured_dream_payload(
            store_m,
            parsed={"summary": "ok", "episodes": []},
            brief=brief_m,
            curator_agent="autodream:test:v1",
            allow_local_only=False,
        )

    # 3. Manual curation (status != pending_curation), project reassignment, all episodes mutated, missing ep_ev_map
    store_e = HubStore(tmp_path / "hub_edges")
    _ingest_episode_event(store_e, ep_id="ep_e1", src_id="e1", text="First edge test note.")
    _ingest_episode_event(store_e, ep_id="ep_e2", src_id="e2", text="Second edge test note.")
    brief_e = prepare_daily_dream_brief(store_e, allow_local_only=False, expand_on_empty=False)

    # 3a. Missing episode_evidence_map entry must fail closed on live append
    _ingest_episode_event(store_e, ep_id="ep_e2", src_id="e2_app", text="Appended live note.", t_offset=4_000)
    broken_brief = {**brief_e, "episode_evidence_map": {"ep_e1": brief_e["episode_evidence_map"]["ep_e1"]}}
    with pytest.raises(StaleCurationError, match="Curation inventory changed"):
        _apply_structured_dream_payload(
            store_e,
            parsed={"summary": "ok", "episodes": []},
            brief=broken_brief,
            curator_agent="autodream:test:v1",
            allow_local_only=False,
        )

    # 3b. All episodes mutated -> fail closed
    _ingest_episode_event(store_e, ep_id="ep_e1", src_id="e1_app", text="Now ep_e1 also mutated.", t_offset=5_000)
    with pytest.raises(StaleCurationError, match="Curation inventory changed"):
        _apply_structured_dream_payload(
            store_e,
            parsed={"summary": "ok", "episodes": []},
            brief=brief_e,
            curator_agent="autodream:test:v1",
            allow_local_only=False,
        )

    # 3c. Manual edit (status -> curated) and project reassignment
    store_p = HubStore(tmp_path / "hub_status_proj")
    _ingest_episode_event(store_p, ep_id="ep_p1", src_id="p1", text="Status test note 1.")
    _ingest_episode_event(store_p, ep_id="ep_p2", src_id="p2", text="Status test note 2.")
    brief_p = prepare_daily_dream_brief(store_p, allow_local_only=False, expand_on_empty=False)
    with store_p._tx(True) as conn:
        conn.execute("UPDATE episodes SET project = 'other-proj', revision = revision + 1 WHERE id = 'ep_p2'")
    with pytest.raises(StaleCurationError, match="Curation inventory changed"):
        _apply_structured_dream_payload(
            store_p,
            parsed={"summary": "ok", "episodes": []},
            brief=brief_p,
            curator_agent="autodream:test:v1",
            allow_local_only=False,
        )
    with store_p._tx(True) as conn:
        conn.execute(
            "UPDATE episodes SET project = 'demo-proj', status = 'curated', revision = revision + 1 WHERE id = 'ep_p2'"
        )
    with pytest.raises(StaleCurationError, match="Curation inventory changed"):
        _apply_structured_dream_payload(
            store_p,
            parsed={"summary": "ok", "episodes": []},
            brief=brief_p,
            curator_agent="autodream:test:v1",
            allow_local_only=False,
        )


def test_run_daily_dream_stops_on_stale_inventory_and_distinguishes_unrelated_runtime_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = HubStore(tmp_path / "hub_runner")
    _ingest_episode_event(store, ep_id="ep_r1", src_id="r1", text="Runner failover test episode.")

    called: list[str] = []

    def fake_detect(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return {
            "runners": [
                {"kind": "vertex_ai", "available": True, "executable": ""},
                {"kind": "claude", "available": True, "executable": "/usr/bin/true"},
                {"kind": "codex", "available": True, "executable": "/usr/bin/true"},
            ],
            "recommended": "vertex_ai",
            "candidate_order": ["vertex_ai", "claude", "codex"],
        }

    def fake_vertex(*args: Any, **kwargs: Any) -> tuple[bool, str, str, str]:
        called.append("vertex_ai")
        return False, "stale_inventory", "整理期间上下文发生变化", ""

    monkeypatch.setattr("context_hub.dream_runner.detect_dream_runners", fake_detect)
    monkeypatch.setattr("context_hub.dream_runner._execute_vertex_ai_runner", fake_vertex)

    res = run_daily_dream(store, trigger="manual", force=True, config_override={"model_tier": "standard"})
    assert res["ok"] is False
    assert called == ["vertex_ai"], "Must stop retrying subsequent runners once brief is stale"
    assert res["run"]["error_code"] == "stale_inventory"
    assert res["run"]["runner_kind"] == "vertex_ai"

    # Unrelated RuntimeError during commit must NOT be misclassified as stale_inventory
    called.clear()

    def fake_detect_cli(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return {
            "runners": [{"kind": "claude", "available": True, "executable": "/usr/bin/true"}],
            "recommended": "claude",
            "candidate_order": ["claude"],
        }

    def fake_cli(*args: Any, **kwargs: Any) -> tuple[int, str, str, bool, str, dict[str, int]]:
        called.append("claude")
        return 0, '{"summary":"ok","episodes":[],"decisions":[],"memories":[]}', "", False, "sonnet", {}

    def fake_apply_boom(*args: Any, **kwargs: Any) -> str:
        raise RuntimeError("markdown sync disk full")

    monkeypatch.setattr("context_hub.dream_runner.detect_dream_runners", fake_detect_cli)
    monkeypatch.setattr("context_hub.dream_runner._run_cli_with_model_fallback", fake_cli)
    monkeypatch.setattr("context_hub.dream_runner._apply_structured_dream_payload", fake_apply_boom)

    res2 = run_daily_dream(store, trigger="manual", force=True, config_override={"model_tier": "standard"})
    assert res2["ok"] is False
    assert res2["run"]["error_code"] == "failed"
    assert res2["run"]["runner_kind"] == "claude"
