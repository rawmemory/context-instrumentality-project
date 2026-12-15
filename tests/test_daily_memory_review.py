"""End-to-end tests for the Daily Memory Review & Extraction Optimization Loop."""

from __future__ import annotations

import datetime
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from context_eval.cli import main as eval_cli_main
from context_eval.daily_review import (
    _format_time_span,
    load_day_review,
    validate_review_date,
)
from context_eval.workbench import create_workbench_app
from context_hub.models import (
    CurationBatchIn,
    DecisionCurationIn,
    EpisodeCurationIn,
    MemoryCurationIn,
    Privacy,
    Provenance,
    RawEventIn,
)
from context_hub.store import HubStore


def _seed_day_fixture(tmp_path: Path) -> tuple[Path, HubStore, str, dict[str, str]]:
    hub_dir = tmp_path / "hub_daily_review"
    store = HubStore(hub_dir)

    tz = datetime.datetime.now().astimezone().tzinfo or datetime.UTC
    target_date = (datetime.datetime.now().astimezone().date() - datetime.timedelta(days=1)).isoformat()
    d = datetime.date.fromisoformat(target_date)
    base_ms = int(datetime.datetime(d.year, d.month, d.day, 14, 0, 0, tzinfo=tz).timestamp() * 1000)

    ev_q = store.ingest_event(
        RawEventIn(
            source="ai_chat",
            kind="turn",
            t_start=base_ms,
            actor="assistant",
            project="proj_alpha",
            content={
                "title": "Design option",
                "text": "Should we adopt SQLite WAL with atomic_io for all local state files?",
                "role": "assistant",
            },
            context={"session_id": "sess_daily_1", "provider": "codex", "turn_index": 0},
            provenance=Provenance(connector="ai_chat", source_id="dr-q-1"),
            privacy=Privacy(tier="shareable"),
        )
    )["event"]["id"]

    ev_a = store.ingest_event(
        RawEventIn(
            source="ai_chat",
            kind="turn",
            t_start=base_ms + 30_000,
            actor="self",
            project="proj_alpha",
            content={
                "title": "User decision",
                "text": "Yes, always use SQLite WAL and atomic_io for every local state file in proj_alpha.",
                "role": "user",
            },
            context={
                "session_id": "sess_daily_1",
                "provider": "codex",
                "turn_index": 1,
                "signal_hints": ["user_decision"],
            },
            provenance=Provenance(connector="ai_chat", source_id="dr-a-1"),
            privacy=Privacy(tier="shareable"),
        )
    )["event"]["id"]

    ev_omitted = store.ingest_event(
        RawEventIn(
            source="ai_chat",
            kind="turn",
            t_start=base_ms + 60_000,
            actor="self",
            project="proj_alpha",
            content={
                "title": "Omitted preference",
                "text": "Also remember we must never auto-rewrite SKILL.md without an explicit human diff review gate.",
                "role": "user",
            },
            context={
                "session_id": "sess_daily_1",
                "provider": "codex",
                "turn_index": 2,
                "signal_hints": ["user_decision"],
            },
            provenance=Provenance(connector="ai_chat", source_id="dr-omit-1"),
            privacy=Privacy(tier="shareable"),
        )
    )["event"]["id"]

    ev_noisy = store.ingest_event(
        RawEventIn(
            source="dev.github",
            kind="event",
            t_start=base_ms + 120_000,
            actor="self",
            project="proj_alpha",
            content={
                "title": "CI log",
                "text": "Build 421 CI passed on branch feat/tmp.",
            },
            context={},
            provenance=Provenance(connector="github", source_id="dr-gh-1"),
            privacy=Privacy(tier="shareable"),
        )
    )["event"]["id"]

    ev_private = store.ingest_event(
        RawEventIn(
            source="notes.obsidian",
            kind="note",
            t_start=base_ms + 180_000,
            actor="self",
            project="proj_alpha",
            content={
                "title": "Private journal",
                "text": "TOP_SECRET_PRIVATE_SNIPPET_NEVER_EXPOSED",
            },
            context={},
            provenance=Provenance(connector="obsidian", source_id="dr-priv-1"),
            privacy=Privacy(tier="local_only"),
        )
    )["event"]["id"]

    # Commit curated ai_chat episode + 1 solid decision + 1 noisy/hallucinated memory
    ep_id = next(e["id"] for e in store.list_episodes(limit=20) if e["primary_source"] == "ai_chat")
    private_ep_id = next(e["id"] for e in store.list_episodes(limit=20) if e["primary_source"] == "notes.obsidian")
    store.commit_curation_batch(
        CurationBatchIn(
            curator_agent="test-dream",
            episodes=[
                EpisodeCurationIn(
                    episode_id=ep_id,
                    title="SQLite WAL architecture discussion",
                    summary="Decided on atomic_io and SQLite WAL for local state.",
                    overview="Session covering local storage durability.",
                    project="proj_alpha",
                    evidence_ids=[ev_q, ev_a],
                )
            ],
            decisions=[
                DecisionCurationIn(
                    project="proj_alpha",
                    topic="local_state_atomic_io",
                    statement="Adopt SQLite WAL and atomic_io for all local state files in proj_alpha.",
                    authority="user_confirmed",
                    confidence=0.95,
                    evidence_ids=[ev_q, ev_a],
                )
            ],
            memories=[
                MemoryCurationIn(
                    kind="fact",
                    title="Build 421 passed yesterday",
                    body="Yesterday Build 421 and PhantomModule999 passed CI on proj_alpha.",
                    project="proj_alpha",
                    scope="project",
                    evidence_ids=[ev_noisy],
                )
            ],
        )
    )
    dec_id = store.list_decisions(agent=False)[0]["id"]
    mem_id = store.list_memories(agent=False)[0]["id"]

    # Also create a standalone shareable memory (no dream_diff), a local_only L3 memory, and a decayed legacy memory
    mem_no_diff = store.save_manual_memory(
        MemoryCurationIn(
            kind="preference",
            title="Prefer dark theme charts",
            body="Prefer dark theme charts when inspecting telemetry.",
            project="proj_alpha",
            scope="project",
            evidence_ids=[ev_a],
        ),
        author="owner",
    )["id"]
    mem_local_only = store.save_manual_memory(
        MemoryCurationIn(
            kind="fact",
            title="LOCAL_ONLY_SECRET_L3_TITLE",
            body="LOCAL_ONLY_SECRET_L3_BODY",
            project="proj_alpha",
            scope="project",
            evidence_ids=[ev_private],
        ),
        author="owner",
        allow_local_only=True,
    )["id"]
    mem_decayed = store.save_manual_memory(
        MemoryCurationIn(
            kind="fact",
            title="Legacy decayed memory",
            body="Old expired note that Phase-5 decayed today.",
            project="proj_alpha",
            scope="project",
            evidence_ids=[ev_a],
        ),
        author="owner",
    )["id"]

    run_ts = base_ms + 3600_000
    old_ts = base_ms - 10 * 86_400_000
    diff_dec_id = "diff_daily_test_dec_1"
    diff_mem_id = "diff_daily_test_mem_1"
    with store._tx(True) as conn:
        # Attach local_only evidence to mem_id to verify masking on read
        conn.execute(
            "INSERT OR IGNORE INTO memory_evidence (memory_id, raw_id) VALUES (?, ?)",
            (mem_id, ev_private),
        )
        conn.execute(
            "UPDATE decisions SET created_at=?, updated_at=?, valid_at=? WHERE id=?",
            (run_ts, run_ts, run_ts, dec_id),
        )
        conn.execute(
            "UPDATE memories SET created_at=?, updated_at=? WHERE id IN (?, ?, ?)",
            (run_ts, run_ts, mem_id, mem_no_diff, mem_local_only),
        )
        # Mark mem_decayed as old + decayed today -> MUST NOT appear in today's extracted_items
        conn.execute(
            "UPDATE memories SET created_at=?, updated_at=?, decayed=1, decay_reason='unused' WHERE id=?",
            (old_ts, run_ts, mem_decayed),
        )
        conn.execute(
            "UPDATE episodes SET updated_at=?, status='curated' WHERE id=?",
            (run_ts, ep_id),
        )
        conn.execute(
            "INSERT OR IGNORE INTO episode_events (episode_id, raw_id) VALUES (?, ?)",
            (ep_id, ev_omitted),
        )
        conn.execute(
            """INSERT INTO dream_runs (
                id, run_key, trigger, runner_kind, status, window_start_ms, window_end_ms,
                episodes_scanned, episodes_triaged_noise, episodes_curated,
                memories_added, decisions_added, diffs_created, annotations_consumed,
                model_tier, model_used, input_tokens, output_tokens, thinking_tokens,
                started_at, finished_at
            ) VALUES (?, ?, 'scheduled', 'agy', 'succeeded', ?, ?, 12, 4, 8, 1, 1, 2, 0,
                      'skill_auto', 'test-light-model', 4200, 850, 0, ?, ?)""",
            (
                "drun_daily_test_1",
                f"daily-{target_date}",
                base_ms - 3600_000,
                run_ts,
                run_ts - 5000,
                run_ts + 2000,
            ),
        )
        conn.execute(
            """INSERT INTO dream_diffs (
                id, dream_run_key, target_kind, target_id, change_type, title, summary,
                evidence_ids_json, status, created_at
            ) VALUES (?, ?, 'decision', ?, 'added', 'local_state_atomic_io', 'Adopt SQLite WAL', ?, 'active', ?)""",
            (diff_dec_id, "dream_test_key", dec_id, json.dumps([ev_q, ev_a]), run_ts),
        )
        conn.execute(
            """INSERT INTO dream_diffs (
                id, dream_run_key, target_kind, target_id, change_type, title, summary,
                evidence_ids_json, status, created_at
            ) VALUES (?, ?, 'memory', ?, 'added', 'Build 421 passed yesterday', 'Transient CI log', ?, 'active', ?)""",
            (diff_mem_id, "dream_test_key", mem_id, json.dumps([ev_noisy]), run_ts),
        )

    # Create dream_runs/daily-YYYY-MM-DD/ artifacts (manifest.json + plan.json + brief.md)
    run_dir = hub_dir / "dream_runs" / f"daily-{target_date}"
    run_dir.mkdir(parents=True, exist_ok=True)
    brief_path = run_dir / "brief.md"
    brief_path.write_text("# Daily Brief Fixture\n", encoding="utf-8")

    skipped_ep_id = "ep_skipped_demo_1"
    (run_dir / "manifest.json").write_text(
        json.dumps(
            {
                "run_key": f"daily-{target_date}",
                "date": target_date,
                "episodes_count": 2,
                "triaged_noise_count": 4,
                "source_distribution": {"ai_chat": 6, "dev.github": 2, "browser": 3},
                "episode_ids": [ep_id, skipped_ep_id],
                "episode_catalog": [
                    {
                        "episode_id": skipped_ep_id,
                        "source": "notes.obsidian",
                        "project": "proj_alpha",
                        "outcome": "skipped",
                        "samples_count": 3,
                        "chars": 260,
                        "time_span": f"{base_ms}..{base_ms + 900_000}",
                        "preview": "Architecture memo: switch all export endpoints to streaming JSONL to avoid OOM.",
                    },
                    {
                        "episode_id": private_ep_id,
                        "source": "notes.obsidian",
                        "project": "proj_alpha",
                        "outcome": "skipped",
                        "samples_count": 1,
                        "chars": 120,
                        "time_span": f"{base_ms}..{base_ms + 60_000}",
                        "preview": "PRIVATE_EPISODE_MUST_NOT_LEAK",
                    },
                ],
                "brief_path": str(brief_path),
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (run_dir / "plan.json").write_text(
        json.dumps(
            {
                "goal_interpretation": "Balanced lightweight extraction for proj_alpha.",
                "execution_strategy": "single_lightweight",
                "selected_models": {"extract": "test-light-model"},
                "custom_extraction_instructions": ["Prioritize durable architectural decisions"],
                "counts": {"extract_deep": 1, "summarize_light": 0, "skip_noise": 2},
                "episode_plan": [
                    {
                        "episode_id": skipped_ep_id,
                        "action": "skip_noise",
                        "focus_lens": "notes",
                        "reason": "Short note classified as routine scratchpad",
                    },
                    {
                        "episode_id": private_ep_id,
                        "action": "skip_noise",
                        "focus_lens": "notes",
                        "reason": "Private journal",
                    },
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    return hub_dir, store, target_date, {
        "dec_id": dec_id,
        "mem_id": mem_id,
        "mem_no_diff": mem_no_diff,
        "mem_local_only": mem_local_only,
        "mem_decayed": mem_decayed,
        "diff_dec_id": diff_dec_id,
        "diff_mem_id": diff_mem_id,
        "skipped_ep_id": skipped_ep_id,
        "private_ep_id": private_ep_id,
        "ev_omitted": ev_omitted,
    }


def test_daily_review_precision_recall_sync_and_optimization_loop(tmp_path: Path) -> None:
    hub_dir, store, target_date, ids = _seed_day_fixture(tmp_path)
    app = create_workbench_app(hub_dir)
    client = TestClient(app)

    # 1. Dedicated page & static assets serve cleanly
    r_page = client.get("/daily-review")
    assert r_page.status_code == 200
    assert "每日记忆评阅" in r_page.text
    assert client.get("/assets/daily_review.css").status_code == 200
    assert client.get("/assets/daily_review.js").status_code == 200

    # 2. Localhost security guard blocks browser extension / cross-origin on /api/v1/daily-review/*
    ext_origin = "chrome-extension://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    assert client.get("/api/v1/daily-review/dates", headers={"Origin": ext_origin}).status_code == 403
    assert client.get("/api/v1/daily-review/analytics", headers={"Origin": "https://evil.example"}).status_code == 403
    assert client.get("/api/v1/daily-review/day/not-a-date").status_code == 400

    # 3. POST /prepare persists snapshot; GET /dates defaults to target_date even if a newer empty snapshot exists
    today_date = datetime.datetime.now().astimezone().date().isoformat()
    if today_date != target_date:
        r_prep_today = client.post("/api/v1/daily-review/prepare", json={"date": today_date, "force_refresh": True})
        assert r_prep_today.status_code == 200
    r_prep = client.post("/api/v1/daily-review/prepare", json={"date": target_date, "force_refresh": True})
    assert r_prep.status_code == 200 and r_prep.json()["ok"] is True

    r_dates = client.get("/api/v1/daily-review/dates")
    assert r_dates.status_code == 200
    assert r_dates.json()["default_date"] == target_date

    # 4. GET /day/{date} returns Precision + Recall + Dream plan, excluding local_only & decayed legacy items
    r_day = client.get(f"/api/v1/daily-review/day/{target_date}")
    assert r_day.status_code == 200
    day = r_day.json()
    assert day["dream_run"]["model_used"] == "test-light-model"
    assert day["extraction_plan"]["execution_strategy"] == "single_lightweight"

    ext_by_id = {x["target_id"]: x for x in day["extracted_items"]}
    assert ids["dec_id"] in ext_by_id
    assert ids["mem_id"] in ext_by_id
    assert ids["mem_no_diff"] in ext_by_id
    # Privacy & Lifecycle guards (C2 + H4)
    assert ids["mem_local_only"] not in ext_by_id
    assert ids["mem_decayed"] not in ext_by_id

    serialized_day = json.dumps(day, ensure_ascii=False)
    assert "TOP_SECRET_PRIVATE_SNIPPET_NEVER_EXPOSED" not in serialized_day
    assert "LOCAL_ONLY_SECRET_L3_TITLE" not in serialized_day
    assert "PRIVATE_EPISODE_MUST_NOT_LEAK" not in serialized_day

    dec_card = ext_by_id[ids["dec_id"]]
    assert dec_card["claim_support_rate"] == 1.0
    assert dec_card["diff_id"] == ids["diff_dec_id"]
    assert any(q["exchange_window"] for q in dec_card["evidence_quotes"])

    mem_card = ext_by_id[ids["mem_id"]]
    assert "PhantomModule999" in mem_card["unsupported_claims"]
    assert "volatile_status_snapshot" in mem_card["noise_flags"]
    assert "relative_date_leak" in mem_card["noise_flags"]
    assert mem_card["has_auto_alert"] is True
    assert any(q.get("masked") is True for q in mem_card["evidence_quotes"])

    rec_by_id = {x["target_id"]: x for x in day["recall_candidates"]}
    assert ids["skipped_ep_id"] in rec_by_id
    assert ids["private_ep_id"] not in rec_by_id
    assert "–" in rec_by_id[ids["skipped_ep_id"]]["time_span"]
    assert ids["ev_omitted"] in rec_by_id
    assert rec_by_id[ids["ev_omitted"]]["item_kind"] == "omitted_turn"

    # 5. Rate Precision & Recall items (default sync_live='none' must NOT mutate live Hub)
    r_rate_dec = client.post(
        "/api/v1/daily-review/rate",
        json={
            "date": target_date,
            "item_kind": "decision",
            "target_id": ids["dec_id"],
            "verdict": "accurate",
            "note": "Clear architectural decision with Q&A context",
            "sync_live": "none",
        },
    )
    assert r_rate_dec.status_code == 200
    assert r_rate_dec.json()["progress"]["extracted_accurate"] == 1

    # Invalid kind/verdict pairing returns 400
    assert (
        client.post(
            "/api/v1/daily-review/rate",
            json={
                "date": target_date,
                "item_kind": "decision",
                "target_id": ids["dec_id"],
                "verdict": "must_capture",
            },
        ).status_code
        == 400
    )

    # Note with backslash regex sequence (\1 \g<0>) and HTML comment delimiter tests H1 resilience
    r_rate_mem = client.post(
        "/api/v1/daily-review/rate",
        json={
            "date": target_date,
            "item_kind": "memory",
            "target_id": ids["mem_id"],
            "verdict": "noise",
            "note": r"Build \1 \g<0> status <!-- never --> promote to L3",
            "sync_live": "none",
        },
    )
    assert r_rate_mem.status_code == 200
    assert any(m["id"] == ids["mem_id"] for m in store.list_memories(agent=False))

    # Opt-in live sync: annotate decision diff & revert noisy memory + direct delete without diff_id
    r_ann = client.post(
        "/api/v1/daily-review/rate",
        json={
            "date": target_date,
            "item_kind": "decision",
            "target_id": ids["dec_id"],
            "verdict": "accurate",
            "note": "Keep this style for architecture decisions",
            "sync_live": "annotate",
        },
    )
    assert r_ann.status_code == 200 and r_ann.json()["live_action"]["applied"] is True

    # Annotate without diff_id safely returns applied=False
    r_ann_nodiff = client.post(
        "/api/v1/daily-review/rate",
        json={
            "date": target_date,
            "item_kind": "memory",
            "target_id": ids["mem_no_diff"],
            "verdict": "accurate",
            "note": "No diff attached",
            "sync_live": "annotate",
        },
    )
    assert r_ann_nodiff.status_code == 200 and r_ann_nodiff.json()["live_action"]["applied"] is False

    # Direct revert without diff_id deletes memory via store.delete_memory
    r_rev_nodiff = client.post(
        "/api/v1/daily-review/rate",
        json={
            "date": target_date,
            "item_kind": "memory",
            "target_id": ids["mem_no_diff"],
            "verdict": "stale",
            "note": "Remove standalone memory directly",
            "sync_live": "revert",
        },
    )
    assert r_rev_nodiff.status_code == 200 and r_rev_nodiff.json()["live_action"]["applied"] is True
    assert not any(m["id"] == ids["mem_no_diff"] for m in store.list_memories(agent=False))

    # Revert diff-backed memory updates cached snapshot status too (M4)
    r_rev = client.post(
        "/api/v1/daily-review/rate",
        json={
            "date": target_date,
            "item_kind": "memory",
            "target_id": ids["mem_id"],
            "verdict": "noise",
            "note": r"Build \1 \g<0> status <!-- never --> promote to L3",
            "sync_live": "revert",
        },
    )
    assert r_rev.status_code == 200 and r_rev.json()["live_action"]["applied"] is True
    assert not any(m["id"] == ids["mem_id"] for m in store.list_memories(agent=False))
    refetched_mem = next(
        x for x in client.get(f"/api/v1/daily-review/day/{target_date}").json()["extracted_items"]
        if x["target_id"] == ids["mem_id"]
    )
    assert refetched_mem["diff_status"] == "reverted"

    # Rate Recall items
    assert (
        client.post(
            "/api/v1/daily-review/rate",
            json={
                "date": target_date,
                "item_kind": "skipped_episode",
                "target_id": ids["skipped_ep_id"],
                "verdict": "must_capture",
                "note": "Should have captured the streaming JSONL architecture memo",
            },
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/api/v1/daily-review/rate",
            json={
                "date": target_date,
                "item_kind": "omitted_turn",
                "target_id": ids["ev_omitted"],
                "verdict": "safe_to_skip",
                "note": "Covered elsewhere",
            },
        ).status_code
        == 200
    )

    # Save day summary & mark completed
    r_sum = client.post(
        "/api/v1/daily-review/day-summary",
        json={
            "date": target_date,
            "day_rating": 4,
            "day_tags": ["too_noisy", "missed_key_decision"],
            "day_note": "Good decision capture, tighten CI build noise filter.",
            "mark_completed": True,
        },
    )
    assert r_sum.status_code == 200
    assert r_sum.json()["day_review"]["completed_at_ms"] is not None

    # Dual-write to human_adjudications.jsonl verified
    adj_summary = client.get("/api/debug/adjudications").json()
    assert adj_summary["total_adjudicated"] >= 5

    # 6. Analytics & Read-Only GET /golden-set (M1: GET must NOT write disk)
    r_ana = client.get("/api/v1/daily-review/analytics", params={"days": 30})
    assert r_ana.status_code == 200
    ana = r_ana.json()
    assert ana["total_extracted_reviewed"] == 3
    assert ana["total_recall_reviewed"] == 2
    assert ana["recall_miss_rate"] == 0.5
    assert ana["avg_day_rating"] == 4.0
    assert any(r["model"] == "test-light-model" for r in ana["model_breakdown"])

    golden_disk_path = hub_dir / "eval" / "daily_reviews" / "golden_extraction_eval.json"
    assert not golden_disk_path.exists()
    r_gold = client.get("/api/v1/daily-review/golden-set", params={"days": 30, "download": "true"})
    assert r_gold.status_code == 200
    assert not golden_disk_path.exists()  # GET stays strictly read-only
    assert r_gold.headers.get("x-content-type-options") == "nosniff"
    assert "attachment" in r_gold.headers.get("content-disposition", "").lower()
    gold = r_gold.json()
    assert gold["counts"] == {
        "positive_extractions": 1,
        "negative_traps": 2,
        "recall_targets": 1,
    }
    assert target_date in gold["brief_references"]
    assert "LOCAL_ONLY_SECRET_L3_TITLE" not in json.dumps(gold, ensure_ascii=False)

    # POST /golden-set/export materializes golden_extraction_eval.json atomically
    r_gold_post = client.post("/api/v1/daily-review/golden-set/export", params={"days": 30})
    assert r_gold_post.status_code == 200 and golden_disk_path.is_file()

    # 7. Optimization proposal preserves FULL base SKILL.md (C1) & handles backslash notes + idempotent re-runs (H1)
    r_prop = client.get("/api/v1/daily-review/optimization-proposal", params={"days": 30})
    assert r_prop.status_code == 200
    prop = r_prop.json()
    assert prop["ready"] is True
    assert prop["has_changes"] is True
    assert prop["skill_path"] != ""
    assert prop["skill_is_custom"] is False
    assert "model_policy:" in prop["current_markdown"]
    assert "model_policy:" in prop["proposed_markdown"]
    assert "Daily Review Calibration" in prop["proposed_markdown"]
    assert "<!-- never -->" not in prop["proposed_markdown"]
    assert "LOCAL_ONLY_SECRET_L3_TITLE" not in prop["proposed_markdown"]
    assert any(r["id"] == "tighten_anti_noise" for r in prop["recommendations"])
    assert any(r["id"] == "improve_recall_triage" for r in prop["recommendations"])

    custom_skill_path = hub_dir / "skills" / "context-curator" / "SKILL.md"
    assert not custom_skill_path.exists()

    # StrictBool rejects string "true" (422) and explicit confirm=False rejects with 400
    assert (
        client.post(
            "/api/v1/daily-review/optimization-proposal/apply",
            json={"markdown": prop["proposed_markdown"], "confirm": "true"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/v1/daily-review/optimization-proposal/apply",
            json={"markdown": prop["proposed_markdown"], "confirm": False},
        ).status_code
        == 400
    )
    assert not custom_skill_path.exists()

    # Apply with explicit confirm=True preserves full frontmatter & base rules
    r_apply = client.post(
        "/api/v1/daily-review/optimization-proposal/apply",
        json={
            "markdown": prop["proposed_markdown"],
            "confirm": True,
            "note": "Owner approved calibration rules",
        },
    )
    assert r_apply.status_code == 200 and r_apply.json()["ok"] is True
    assert r_apply.json()["receipt"]["skill_path"] == str(custom_skill_path)
    saved_md = custom_skill_path.read_text(encoding="utf-8")
    assert "model_policy:" in saved_md
    assert "Daily Review Calibration" in saved_md

    # Second proposal call (when calibration fences already exist & note has \1 \g<0>) must NOT crash or duplicate!
    r_prop2 = client.get("/api/v1/daily-review/optimization-proposal", params={"days": 30})
    assert r_prop2.status_code == 200
    prop2 = r_prop2.json()
    assert prop2["skill_is_custom"] is True
    assert prop2["has_changes"] is False
    assert prop2["proposed_markdown"].count("raw-memory:daily-review-calibration:start") == 1

    # 8. Corrupt review JSON fails closed with .corrupt-* backup AND surfaces corrupt_recovered in API (M6)
    rev_file = hub_dir / "eval" / "daily_reviews" / "reviews" / f"{target_date}.json"
    rev_file.write_text("{corrupt-json!!!", encoding="utf-8")
    day_after_corrupt = client.get(f"/api/v1/daily-review/day/{target_date}").json()
    assert day_after_corrupt["day_review"]["corrupt_recovered"] is True
    assert list(rev_file.parent.glob(f"{rev_file.name}.corrupt-*"))
    recovered = load_day_review(hub_dir, target_date)
    assert recovered["items"] == {}


def test_daily_review_protects_existing_labels_before_save_or_live_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    hub, store, date, ids = _seed_day_fixture(tmp_path)
    root = hub / "eval" / "daily_reviews"
    path = root / "reviews" / f"{date}.json"
    recovery = root / "recovery" / f"{date}.json"
    logs = [root / "daily_reviews.jsonl", hub / "eval" / "human_adjudications.jsonl"]
    rate = {"date": date, "item_kind": "decision", "target_id": ids["dec_id"], "verdict": "accurate"}
    summary = {"date": date, "day_note": "retain this note"}
    with TestClient(create_workbench_app(hub)) as client:
        assert client.post("/api/v1/daily-review/rate", json=rate).status_code == 200
        assert client.post("/api/v1/daily-review/day-summary", json=summary).status_code == 200
        original = path.read_bytes()
        assert recovery.read_bytes() == original
        assert recovery.stat().st_mode & 0o077 == 0
        state = json.loads(original)
        logged = [log.read_bytes() for log in logs]

        def unexpected_sync(*args, **kwargs):
            pytest.fail("Live mutation attempted before validating the review state")

        monkeypatch.setattr(HubStore, "annotate_dream_diff", unexpected_sync)
        monkeypatch.setattr(HubStore, "revert_dream_diff", unexpected_sync)
        for damaged in (
            b"{invalid",
            b"[" * 2000 + b"]" * 2000,
            json.dumps({**state, "schema_version": True}).encode(),
            json.dumps({**state, "items": []}).encode(),
            json.dumps({**state, "date": "2001-01-01"}).encode(),
            json.dumps({**state, "items": {"memory:test": None}}).encode(),
            json.dumps({**state, "items": {}}).encode(),
            json.dumps({**state, "day_note": "silently rolled back"}).encode(),
            None,
        ):
            if damaged is None:
                path.unlink()
            else:
                path.write_bytes(damaged)
            for mode in ("none", "annotate", "revert"):
                result = client.post("/api/v1/daily-review/rate", json={**rate, "sync_live": mode})
                assert result.status_code == 400
            assert client.post("/api/v1/daily-review/day-summary", json=summary).status_code == 400
            assert (path.read_bytes() if path.exists() else None) == damaged
            assert recovery.read_bytes() == original
            assert [log.read_bytes() for log in logs] == logged

        # A torn log cannot establish that this date is new.
        other = {**summary, "date": "2001-01-02"}
        logs[0].write_bytes(logged[0] + b'{"date":')
        assert client.post("/api/v1/daily-review/day-summary", json=other).status_code == 400
        assert not (root / "reviews" / "2001-01-02.json").exists()
        logs[0].write_bytes(logged[0])
        assert client.post("/api/v1/daily-review/day-summary", json=other).status_code == 200

        # A restored state allows same-day edits without losing the summary.
        path.write_bytes(original)
        recovery.write_bytes(b"{")
        assert client.post("/api/v1/daily-review/rate", json=rate).status_code == 400
        assert path.read_bytes() == original
        assert list(recovery.parent.glob("*.corrupt-*"))
        recovery.unlink()
        # An old installation without a mirror must first match the last logged verdict.
        path.write_bytes(json.dumps({**state, "items": {}}).encode())
        assert client.post("/api/v1/daily-review/rate", json=rate).status_code == 400
        path.write_bytes(original)
        assert client.post("/api/v1/daily-review/rate", json={**rate, "verdict": "noise"}).status_code == 200
        assert path.read_bytes() == recovery.read_bytes()
        latest = load_day_review(hub, date)
        assert latest["day_note"] == summary["day_note"]
        assert latest["items"][f"decision:{ids['dec_id']}"]["verdict"] == "noise"
    store.close()


def test_daily_review_rechecks_ledger_and_private_paths_after_mirroring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    hub, store, date, ids = _seed_day_fixture(tmp_path)
    root = hub / "eval" / "daily_reviews"
    day = root / "reviews" / f"{date}.json"
    mirror = root / "recovery" / day.name
    log = root / "daily_reviews.jsonl"
    adjudications = root.parent / "human_adjudications.jsonl"
    rate = {"date": date, "item_kind": "decision", "target_id": ids["dec_id"], "verdict": "accurate"}
    endpoint = "/api/v1/daily-review/rate"

    def unexpected_sync(*args, **kwargs):
        pytest.fail("A rejected save reached the live store")

    monkeypatch.setattr(HubStore, "annotate_dream_diff", unexpected_sync)
    try:
        with TestClient(create_workbench_app(hub)) as client:
            assert client.post(endpoint, json=rate).status_code == 200
            before_edit = log.read_bytes()
            assert client.post(endpoint, json={**rate, "verdict": "noise"}).status_code == 200
            current, original, adj = log.read_bytes(), day.read_bytes(), adjudications.read_bytes()
            assert original == mirror.read_bytes()
            for damaged in (
                before_edit,  # rollback at a complete line boundary
                current[:-1],
                b"\xff\n" + current,
                b"[" * 2000 + b"]" * 2000 + b"\n" + current,
                b'{"date":"private-marker"}\n' + current,
                b"",
            ):
                log.write_bytes(damaged)
                resp = client.post(endpoint, json={**rate, "sync_live": "annotate"})
                assert resp.status_code == 400 and "private-marker" not in resp.text
                assert client.post("/api/v1/daily-review/day-summary", json={"date": date}).status_code == 400
                assert original == day.read_bytes() == mirror.read_bytes()
                assert log.read_bytes() == damaged and adjudications.read_bytes() == adj
            log.write_bytes(current)

            # Even an exact copy elsewhere must not receive new private reviews.
            for path in (mirror, mirror.parent, day, log, adjudications):
                target = tmp_path / path.name
                path.rename(target)
                path.symlink_to(target, target_is_directory=target.is_dir())
                resp = client.post(endpoint, json={**rate, "sync_live": "annotate"})
                assert resp.status_code == 400 and path.is_symlink()
                path.unlink()
                target.rename(path)
                assert original == day.read_bytes() == mirror.read_bytes()
                assert log.read_bytes() == current and adjudications.read_bytes() == adj
            assert client.post(endpoint, json=rate).status_code == 200
    finally:
        store.close()


def test_daily_review_cli_fresh_hub_and_multiday_window(tmp_path: Path, capsys) -> None:
    # Fresh hub with no hub.sqlite3 yet works cleanly
    empty_hub = tmp_path / "empty_hub"
    empty_hub.mkdir()
    rc_empty = eval_cli_main(["daily-review", "--data-dir", str(empty_hub), "--format", "json"])
    assert rc_empty == 0
    empty_out = json.loads(capsys.readouterr().out)
    assert empty_out["stats"]["extracted_count"] == 0

    hub_dir, _store, target_date, _ids = _seed_day_fixture(tmp_path)
    assert validate_review_date(target_date) == target_date
    for bad in ("../2026-01-01", "2026-13-45", "today", "2026-12-14\n", ""):
        try:
            validate_review_date(bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"Expected ValueError for invalid date {bad!r}")

    # Invalid CLI --date / --days return clean exit code 2 (no uncaught traceback)
    assert eval_cli_main(["daily-review", "--data-dir", str(hub_dir), "--date", "bad-date"]) == 2
    assert "Error:" in capsys.readouterr().err
    assert eval_cli_main(["daily-review", "--data-dir", str(hub_dir), "--days", "-5"]) == 2
    assert "Error:" in capsys.readouterr().err

    out_file = tmp_path / "summary.json"
    rc = eval_cli_main(
        [
            "daily-review",
            "--data-dir",
            str(hub_dir),
            "--date",
            target_date,
            "--format",
            "json",
            "--out",
            str(out_file),
        ]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["date"] == target_date
    assert out["review_url"].endswith(f"/daily-review?date={target_date}")
    assert out["stats"]["extracted_count"] == 3
    assert out["stats"]["recall_candidates_count"] == 2
    assert out_file.is_file()

    # Format epoch-ms time_span helper check (L2)
    assert "–" in _format_time_span("1797256800000..1797257700000")
    assert _format_time_span("15:10-15:25") == "15:10-15:25"

    # Multi-day window filtering + newest-first failure examples (M3)
    reviews_dir = hub_dir / "eval" / "daily_reviews" / "reviews"
    reviews_dir.mkdir(parents=True, exist_ok=True)
    today = datetime.datetime.now().astimezone().date()
    old_day = (today - datetime.timedelta(days=20)).isoformat()
    recent_day = (today - datetime.timedelta(days=2)).isoformat()
    for d_str, title_str, ts_val in (
        (old_day, "OLD_NOISE_ITEM", 1000),
        (recent_day, "RECENT_NOISE_ITEM", 2000),
    ):
        (reviews_dir / f"{d_str}.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "date": d_str,
                    "day_rating": True if d_str == old_day else 5,  # bool True must be ignored (M6)
                    "items": {
                        f"memory:m_{d_str}": {
                            "date": d_str,
                            "item_key": f"memory:m_{d_str}",
                            "item_kind": "memory",
                            "target_id": f"m_{d_str}",
                            "verdict": "noise",
                            "title": title_str,
                            "note": f"note for {title_str}",
                            "source_channels": ["dev.github"],
                            "model_used": "m1",
                            "recorded_at_ms": ts_val,
                        }
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    rc_prop_7 = eval_cli_main(
        ["daily-review", "--data-dir", str(hub_dir), "--propose-skill", "--days", "7", "--format", "json"]
    )
    assert rc_prop_7 == 0
    prop_7 = json.loads(capsys.readouterr().out)
    assert prop_7["sample_size"] == 1
    assert "RECENT_NOISE_ITEM" in prop_7["proposed_markdown"]
    assert "OLD_NOISE_ITEM" not in prop_7["proposed_markdown"]

    rc_prop_30 = eval_cli_main(
        ["daily-review", "--data-dir", str(hub_dir), "--propose-skill", "--days", "30", "--format", "json"]
    )
    assert rc_prop_30 == 0
    prop_30 = json.loads(capsys.readouterr().out)
    assert prop_30["sample_size"] == 2
    # Newest failure example appears first (M3)
    noise_rec = next(r for r in prop_30["recommendations"] if r["id"] == "tighten_anti_noise")
    assert "RECENT_NOISE_ITEM" in noise_rec["examples"][0]

    # Golden CLI export
    rc_gold = eval_cli_main(
        ["daily-review", "--data-dir", str(hub_dir), "--export-golden", "--days", "30"]
    )
    assert rc_gold == 0
    gold = json.loads(capsys.readouterr().out)
    assert gold["schema_version"] == 1


def test_daily_review_frontend_logic_smoke() -> None:
    """Verify key frontend invariants in daily_review.js via Node (zero-network)."""
    if not shutil.which("node"):
        return
    repo_root = Path(__file__).resolve().parent.parent
    js_path = repo_root / "packages/eval/src/context_eval/workbench_assets/daily_review.js"
    text = js_path.read_text(encoding="utf-8")
    # Guard against H2 regression (`claim_support_rate || 1` turns 0% into 100%)
    assert "claim_support_rate || 1" not in text
    assert "claim_support_rate == null ? 1 : Number(item.claim_support_rate)" in text
    # Guard against H3 regression (save-note without verdict must refuse)
    assert "请先点击上方的判定标签，再保存批注" in text
    # Guard against M1 regression (refresh uses POST /prepare, never GET ?refresh=true)
    assert "/api/v1/daily-review/prepare" in text
    assert "?refresh=true" not in text
    subprocess.run(["node", "--check", str(js_path)], check=True, timeout=10.0)
