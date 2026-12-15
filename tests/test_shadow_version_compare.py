"""Isolated zero-network tests for Offline Shadow Version Comparison."""

from __future__ import annotations

import datetime
import json
import sqlite3
import stat
from pathlib import Path

from fastapi.testclient import TestClient

from context_eval.cli import main as eval_cli_main
from context_eval.daily_review import load_day_review
from context_eval.shadow_compare import (
    CandidateSpec,
    evaluate_promotion_verdict,
    list_recent_comparisons,
    materialize_shadow_hub_for_date,
    parse_candidate_spec,
    render_comparison_markdown,
    run_shadow_version_comparison,
    score_snapshot_against_reviews,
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
    hub_dir = tmp_path / "hub_shadow_cmp"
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
            content={"title": "Design option", "text": "Use SQLite WAL with atomic_io?", "role": "assistant"},
            context={"session_id": "s1", "provider": "codex", "turn_index": 0},
            provenance=Provenance(connector="ai_chat", source_id="sc-q-1"),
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
            content={"title": "Confirm", "text": "Yes, always use SQLite WAL and atomic_io in proj_alpha.", "role": "user"},
            context={"session_id": "s1", "provider": "codex", "turn_index": 1, "signal_hints": ["user_decision"]},
            provenance=Provenance(connector="ai_chat", source_id="sc-a-1"),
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
            content={"title": "Gate", "text": "Never auto-rewrite SKILL.md without human diff confirmation.", "role": "user"},
            context={"session_id": "s1", "provider": "codex", "turn_index": 2, "signal_hints": ["user_decision"]},
            provenance=Provenance(connector="ai_chat", source_id="sc-omit-1"),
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
            content={"title": "CI log", "text": "Build 421 CI passed on feat/tmp."},
            context={},
            provenance=Provenance(connector="github", source_id="sc-gh-1"),
            privacy=Privacy(tier="shareable"),
        )
    )["event"]["id"]
    # Private local_only event + vault event + future-day event -> MUST NOT enter shadow DB
    ev_priv = store.ingest_event(
        RawEventIn(
            source="notes.obsidian",
            kind="note",
            t_start=base_ms + 150_000,
            actor="self",
            project="proj_alpha",
            content={"title": "Private", "text": "SHADOW_MUST_EXCLUDE_PRIVATE"},
            context={},
            provenance=Provenance(connector="obsidian", source_id="sc-priv-1"),
            privacy=Privacy(tier="local_only"),
        )
    )["event"]["id"]
    ev_vault = store.ingest_event(
        RawEventIn(
            source="vault",
            kind="receipt",
            t_start=base_ms + 160_000,
            actor="self",
            project="proj_alpha",
            content={"title": "Vault pointer", "text": "SHADOW_MUST_EXCLUDE_VAULT"},
            context={},
            provenance=Provenance(connector="vault", source_id="sc-vault-1"),
            privacy=Privacy(tier="redacted"),
        )
    )["event"]["id"]
    future_ms = base_ms + 2 * 86_400_000
    ev_future = store.ingest_event(
        RawEventIn(
            source="ai_chat",
            kind="turn",
            t_start=future_ms,
            actor="self",
            project="proj_alpha",
            content={"title": "Future turn", "text": "SHADOW_MUST_EXCLUDE_FUTURE"},
            context={"session_id": "s_future", "provider": "codex", "turn_index": 0},
            provenance=Provenance(connector="ai_chat", source_id="sc-fut-1"),
            privacy=Privacy(tier="shareable"),
        )
    )["event"]["id"]

    ep_id = next(e["id"] for e in store.list_episodes(limit=20) if e["primary_source"] == "ai_chat" and e["t_start"] == base_ms)
    store.commit_curation_batch(
        CurationBatchIn(
            curator_agent="test-dream",
            episodes=[
                EpisodeCurationIn(
                    episode_id=ep_id,
                    title="WAL architecture",
                    summary="OLD_LLM_SUMMARY_MUST_CLEAR",
                    overview="OLD_LLM_OVERVIEW_MUST_CLEAR",
                    project="proj_alpha",
                    evidence_ids=[ev_q, ev_a],
                )
            ],
            decisions=[
                DecisionCurationIn(
                    project="proj_alpha",
                    topic="local_state_atomic_io",
                    statement="Always use SQLite WAL and atomic_io in proj_alpha.",
                    authority="user_confirmed",
                    confidence=0.95,
                    evidence_ids=[ev_q, ev_a],
                )
            ],
            memories=[
                MemoryCurationIn(
                    kind="fact",
                    title="Build 421 passed",
                    body="Build 421 CI passed on feat/tmp.",
                    project="proj_alpha",
                    scope="project",
                    evidence_ids=[ev_noisy],
                )
            ],
        )
    )
    dec_id = store.list_decisions(agent=False)[0]["id"]
    mem_id = store.list_memories(agent=False)[0]["id"]
    run_ts = base_ms + 3600_000
    with store._tx(True) as conn:
        conn.execute("UPDATE decisions SET created_at=?, updated_at=?, valid_at=? WHERE id=?", (run_ts, run_ts, run_ts, dec_id))
        conn.execute("UPDATE memories SET created_at=?, updated_at=? WHERE id=?", (run_ts, run_ts, mem_id))
        conn.execute("UPDATE episodes SET updated_at=?, status='curated' WHERE id=?", (run_ts, ep_id))
        conn.execute("INSERT OR IGNORE INTO episode_events (episode_id, raw_id) VALUES (?, ?)", (ep_id, ev_omitted))
        conn.execute(
            """INSERT INTO dream_runs (
                id, run_key, trigger, runner_kind, status, window_start_ms, window_end_ms,
                episodes_scanned, episodes_triaged_noise, episodes_curated,
                memories_added, decisions_added, diffs_created, annotations_consumed,
                model_tier, model_used, started_at, finished_at
            ) VALUES ('drun_sc_1', ?, 'scheduled', 'agy', 'succeeded', ?, ?, 2, 0, 1, 1, 1, 0, 0,
                      'skill_auto', 'test-light', ?, ?)""",
            (f"daily-{target_date}", base_ms - 3600_000, run_ts, run_ts - 5000, run_ts + 2000),
        )
    # Write dream_config.json with allow_local_only=True to verify shadow forces it False
    (hub_dir / "dream_config.json").write_text(
        json.dumps({"allow_local_only": True, "lookback_hours": 72}), encoding="utf-8"
    )
    return hub_dir, store, target_date, {
        "dec_id": dec_id,
        "mem_id": mem_id,
        "ev_q": ev_q,
        "ev_a": ev_a,
        "ev_omitted": ev_omitted,
        "ev_priv": ev_priv,
        "ev_vault": ev_vault,
        "ev_future": ev_future,
        "ep_id": ep_id,
        "base_ms": str(base_ms),
    }


def test_parse_candidate_spec_validation(tmp_path: Path) -> None:
    c_cur = parse_candidate_spec("base=current")
    assert c_cur.label == "base" and c_cur.kind == "current"

    skill_file = tmp_path / "SKILL.md"
    skill_file.write_text("---\nname: context-curator\n---\n# Valid Skill Rules\n", encoding="utf-8")
    c_skill = parse_candidate_spec(f"v2=skill:{skill_file}")
    assert c_skill.kind == "skill" and c_skill.skill_path == skill_file.resolve()

    bad_yaml_skill = tmp_path / "bad_skill.md"
    bad_yaml_skill.write_text("---\nname: [unclosed\n---\n# Body\n", encoding="utf-8")
    symlink_skill = tmp_path / "sym_skill.md"
    symlink_skill.symlink_to(skill_file)

    repo = tmp_path / "fake_repo"
    runner = repo / "packages" / "hub" / "src" / "context_hub" / "dream_runner.py"
    runner.parent.mkdir(parents=True)
    runner.write_text("# stub\n", encoding="utf-8")
    c_wt = parse_candidate_spec(f"wt=worktree:{repo}")
    assert c_wt.kind == "worktree" and c_wt.repo_dir == repo.resolve()

    symlink_wt = tmp_path / "sym_wt"
    symlink_wt.symlink_to(repo)

    for bad in (
        "missing_eq",
        "=current",
        "x=worktree:",
        "x=skill:",
        "x=unknown:foo",
        f"x=skill:{tmp_path / 'nope.md'}",
        f"x=skill:{bad_yaml_skill}",
        f"x=skill:{symlink_skill}",
        f"x=worktree:{tmp_path}",
        f"x=worktree:{symlink_wt}",
    ):
        try:
            parse_candidate_spec(bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"Expected ValueError for {bad!r}")


def test_score_snapshot_edge_cases_and_verdict_guards() -> None:
    review_state = {
        "date": "2026-12-14",
        "items": {
            "decision:dec_good": {
                "item_key": "decision:dec_good",
                "item_kind": "decision",
                "target_id": "dec_good",
                "verdict": "accurate",
                "project": "proj_alpha",
                "title": "local_state_atomic_io",
                "body_excerpt": "Adopt SQLite WAL and atomic_io for all local state files.",
                "evidence_ids": ["ev_1", "ev_2"],
                "privacy_tier": "shareable",
            },
            "memory:mem_noise": {
                "item_key": "memory:mem_noise",
                "item_kind": "memory",
                "target_id": "mem_noise",
                "verdict": "noise",
                "project": "proj_alpha",
                "title": "Build 421 passed",
                "body_excerpt": "Build 421 passed CI on feat/tmp.",
                "evidence_ids": ["ev_3"],
                "privacy_tier": "shareable",
            },
            "decision:dec_sup": {
                "item_key": "decision:dec_sup",
                "item_kind": "decision",
                "target_id": "dec_sup",
                "verdict": "wrong_supersession",
                "project": "proj_alpha",
                "title": "Duplicate policy",
                "body_excerpt": "Duplicate policy restatement without superseding old decision.",
                "evidence_ids": ["ev_5"],
                "privacy_tier": "shareable",
            },
            "memory:mem_cite": {
                "item_key": "memory:mem_cite",
                "item_kind": "memory",
                "target_id": "mem_cite",
                "verdict": "incomplete_citation",
                "project": "proj_alpha",
                "title": "Short confirmation",
                "body_excerpt": "Use option B for cache storage.",
                "evidence_ids": ["ev_6", "ev_7"],
                "privacy_tier": "shareable",
            },
            "skipped_episode:ep_skip_1": {
                "item_key": "skipped_episode:ep_skip_1",
                "item_kind": "skipped_episode",
                "target_id": "ep_skip_1",
                "verdict": "must_capture",
                "project": "proj_alpha",
                "title": "Streaming JSONL memo",
                "note": "Switch export endpoints to streaming JSONL",
                "body_excerpt": "Switch export endpoints to streaming JSONL to avoid OOM.",
                "privacy_tier": "shareable",
            },
            "omitted_turn:ev_missed": {
                "item_key": "omitted_turn:ev_missed",
                "item_kind": "omitted_turn",
                "target_id": "ev_missed",
                "verdict": "must_capture",
                "project": "proj_alpha",
                "title": "local_state_atomic_io",  # parent episode title — must NOT false-match dec_good!
                "note": "Never auto-rewrite SKILL.md without human diff confirmation",
                "body_excerpt": "Never auto-rewrite SKILL.md without human diff review gate.",
                "privacy_tier": "shareable",
            },
            "memory:mem_priv": {
                "item_key": "memory:mem_priv",
                "item_kind": "memory",
                "target_id": "mem_priv",
                "verdict": "accurate",
                "title": "SECRET",
                "body_excerpt": "SECRET",
                "privacy_tier": "local_only",
            },
        },
    }

    # Baseline where owner reverted mem_noise -> include_reverted=True MUST still count mem_noise against baseline (H3)
    # Also unchanged dec_sup & mem_cite MUST NOT falsely self-score as "fixed" (H6)
    # Also ep_skip_1 is in_brief=True BUT plan_action="skip_noise" -> promoted MUST be False (M1)
    baseline_snap = {
        "dream_run": {"status": "succeeded", "model_used": "m1"},
        "extraction_plan": {"execution_strategy": "single_lightweight"},
        "stats": {"avg_claim_support_rate": 0.9, "auto_alert_count": 2},
        "extracted_items": [
            {
                "item_key": "decision:dec_good",
                "item_kind": "decision",
                "status": "active",
                "project": "proj_alpha",
                "title": "local_state_atomic_io",
                "body": "Adopt SQLite WAL and atomic_io for all local state files.",
                "evidence_ids": ["ev_1", "ev_2"],
                "claim_support_rate": 1.0,
                "unsupported_claims": [],
                "noise_flags": [],
            },
            {
                "item_key": "memory:mem_noise",
                "item_kind": "memory",
                "status": "deleted",  # reverted by owner in /daily-review
                "project": "proj_alpha",
                "title": "Build 421 passed",
                "body": "Build 421 passed CI on feat/tmp.",
                "evidence_ids": ["ev_3"],
                "claim_support_rate": 1.0,
                "unsupported_claims": [],
                "noise_flags": [],
            },
            {
                "item_key": "decision:dec_sup",
                "item_kind": "decision",
                "status": "active",
                "project": "proj_alpha",
                "title": "Duplicate policy",
                "body": "Duplicate policy restatement without superseding old decision.",
                "evidence_ids": ["ev_5"],
                "claim_support_rate": 1.0,
                "unsupported_claims": [],
                "noise_flags": [],
            },
            {
                "item_key": "memory:mem_cite",
                "item_kind": "memory",
                "status": "active",
                "project": "proj_alpha",
                "title": "Short confirmation",
                "body": "Use option B for cache storage.",
                "evidence_ids": ["ev_6", "ev_7"],
                "claim_support_rate": 1.0,
                "unsupported_claims": [],
                "noise_flags": [],
            },
        ],
        "recall_candidates": [],
    }

    b_score = score_snapshot_against_reviews(
        label="active:production",
        date_str="2026-12-14",
        review_state=review_state,
        candidate_snapshot=baseline_snap,
        episode_raw_map={"ep_skip_1": {"ev_ep_1"}},
        stage1_brief_evidence_ids={"ev_ep_1"},
        stage1_plan_actions={"ep_skip_1": "skip_noise"},
        include_reverted=True,
    )
    assert b_score["positives_total"] == 1
    assert b_score["positives_kept"] == 1
    assert b_score["traps_total"] == 3
    assert b_score["traps_eliminated"] == 0  # reverted noise + unchanged sup + unchanged cite all still count!
    assert b_score["recall_captured"] == 0  # omitted_turn did NOT bleed via parent episode title
    assert b_score["recall_promoted_stage1"] == 0  # skip_noise beats in_brief!

    # H4: avg_claim_support_rate == 0.0 MUST NOT turn into 1.0 and MUST fail fidelity check!
    zero_fidelity_cand = {
        **b_score,
        "label": "cand:hallucinated",
        "traps_eliminated": 2,
        "avg_claim_support_rate": 0.0,
    }
    v_zero_fid = evaluate_promotion_verdict(b_score, zero_fidelity_cand)
    assert v_zero_fid["verdict"] == "ITERATE"
    assert any("0.0%" in r for r in v_zero_fid["reasons"])

    # H5a: Mixed tradeoff (traps +1, recall -2) MUST NOT get PROMOTE!
    tradeoff_base = {**b_score, "traps_eliminated": 1, "recall_captured": 2}
    tradeoff_cand = {**tradeoff_base, "label": "cand:tradeoff", "traps_eliminated": 2, "recall_captured": 0}
    assert evaluate_promotion_verdict(tradeoff_base, tradeoff_cand)["verdict"] == "HOLD"

    # H5b: Zero-output collapse (extracted_count=0 when positives_total=0) MUST NOT get PROMOTE!
    no_pos_base = {**b_score, "positives_total": 0, "positives_kept": 0, "extracted_count": 3, "traps_eliminated": 0}
    empty_cand = {**no_pos_base, "label": "cand:empty", "extracted_count": 0, "traps_eliminated": 3, "dream_status": "skipped_empty"}
    assert evaluate_promotion_verdict(no_pos_base, empty_cand)["verdict"] == "HOLD"

    # Stage-1 markdown renders '—' for L3 columns instead of misleading 0%/100% (L2)
    md_s1 = render_comparison_markdown(
        {
            "date": "2026-12-14",
            "mode": "dry_run_stage1",
            "baseline": b_score,
            "candidates": [{**b_score, "label": "cand|pipe`tick", "duration_s": 1.2, "recommendation": {"verdict": "HOLD", "reasons": []}}],
        }
    )
    assert "cand\\|pipe'tick" in md_s1
    assert "| `cand\\|pipe'tick` | — | — | — |" in md_s1


def test_shadow_isolation_security_full_worktree_replay_and_api(tmp_path: Path, capsys, monkeypatch) -> None:
    hub_dir, store, target_date, ids = _seed_day_fixture(tmp_path)
    app = create_workbench_app(hub_dir)
    client = TestClient(app)

    # Empty hub GET /comparisons MUST NOT create comparisons dir or lockfile (M4)
    assert client.get("/api/v1/daily-review/comparisons").json() == {"items": []}
    assert not (hub_dir / "eval" / "daily_reviews" / "comparisons").exists()

    # C1: Reject disjoint/overlapping shadow_dir and symlinked shadow_dir
    for bad_shadow in (hub_dir, hub_dir / "sub_inside"):
        try:
            materialize_shadow_hub_for_date(hub_dir, bad_shadow, target_date)
        except ValueError:
            pass
        else:
            raise AssertionError(f"Expected ValueError for overlapping shadow_dir {bad_shadow}")

    sym_shadow = tmp_path / "sym_shadow"
    real_target = tmp_path / "real_target"
    real_target.mkdir()
    sym_shadow.symlink_to(real_target)
    try:
        materialize_shadow_hub_for_date(hub_dir, sym_shadow, target_date)
    except ValueError:
        pass
    else:
        raise AssertionError("Expected ValueError for symlinked shadow_dir")

    # C1: Reject path-traversal body_blob_sha256 without reading outside blobs/
    outside_secret = tmp_path / "outside_secret.txt"
    outside_secret.write_text("DO_NOT_COPY", encoding="utf-8")
    with store._tx(True) as conn:
        conn.execute(
            "UPDATE raw_events SET body_blob_sha256 = ? WHERE id = ?",
            ("../../outside_secret.txt", ids["ev_q"]),
        )

    # Create a multi-day manifest.json (window_start_ms 2 days earlier -> triggers lookback replay & run_key normalization)
    run_dir = hub_dir / "dream_runs" / f"daily-{target_date}"
    run_dir.mkdir(parents=True, exist_ok=True)
    base_ms = int(ids["base_ms"])
    (run_dir / "manifest.json").write_text(
        json.dumps(
            {
                "run_key": f"daily-{target_date}",
                "date": target_date,
                "window_start_ms": base_ms - 48 * 3_600_000,
                "window_end_ms": base_ms + 3600_000,
                "episode_ids": [ids["ep_id"]],
                "valid_evidence_ids": [ids["ev_q"], ids["ev_a"]],
            }
        ),
        encoding="utf-8",
    )

    # Verify corrupt source dream_config.json does NOT write .corrupt-* into source_data_dir and fails closed in shadow
    corrupt_src_cfg = hub_dir / "dream_config.json"
    orig_cfg_text = corrupt_src_cfg.read_text(encoding="utf-8")
    corrupt_src_cfg.write_text("{broken-json!!!", encoding="utf-8")
    shadow_corrupt_cfg = tmp_path / "shadow_corrupt_cfg"
    materialize_shadow_hub_for_date(hub_dir, shadow_corrupt_cfg, target_date)
    assert not list(hub_dir.glob("dream_config.json.corrupt-*"))
    corrupt_shadow_loaded = json.loads((shadow_corrupt_cfg / "dream_config.json").read_text(encoding="utf-8"))
    assert corrupt_shadow_loaded["runner_mode"] == "manual"
    assert corrupt_shadow_loaded["enabled"] is False
    assert corrupt_shadow_loaded["allow_local_only"] is False
    corrupt_src_cfg.write_text(orig_cfg_text, encoding="utf-8")

    # Verify materialized shadow hub excludes local_only, vault, future episodes, clears old summary, enforces 0o600
    shadow_check = tmp_path / "shadow_check"
    materialize_shadow_hub_for_date(hub_dir, shadow_check, target_date)
    assert stat.S_IMODE((shadow_check / "hub.sqlite3").stat().st_mode) == 0o600
    assert json.loads((shadow_check / "dream_config.json").read_text())["allow_local_only"] is False
    assert json.loads((shadow_check / "mobile_sync.json").read_text())["enabled"] is False
    assert not list((shadow_check / "blobs").rglob("*")) if (shadow_check / "blobs").exists() else True

    sconn = sqlite3.connect(str(shadow_check / "hub.sqlite3"))
    try:
        raw_ids = {r[0] for r in sconn.execute("SELECT id FROM raw_events").fetchall()}
        assert ids["ev_priv"] not in raw_ids
        assert ids["ev_vault"] not in raw_ids
        assert ids["ev_future"] not in raw_ids
        ep_row = sconn.execute(
            "SELECT status, summary, overview FROM episodes WHERE id = ?", (ids["ep_id"],)
        ).fetchone()
        assert ep_row == ("pending_curation", "", "")
    finally:
        sconn.close()

    # Owner rates target_date active production version
    assert client.post("/api/v1/daily-review/prepare", json={"date": target_date, "force_refresh": True}).status_code == 200
    assert client.post("/api/v1/daily-review/rate", json={"date": target_date, "item_kind": "decision", "target_id": ids["dec_id"], "verdict": "accurate"}).status_code == 200
    assert client.post("/api/v1/daily-review/rate", json={"date": target_date, "item_kind": "memory", "target_id": ids["mem_id"], "verdict": "noise", "sync_live": "revert"}).status_code == 200
    assert client.post("/api/v1/daily-review/rate", json={"date": target_date, "item_kind": "omitted_turn", "target_id": ids["ev_omitted"], "verdict": "must_capture"}).status_code == 200

    # C2 + C3: Full shadow replay via a stub worktree returning nested `res["run"]["run_key"] = "daily-2099-01-01"`
    # Also asserts RAW_MEMORY_MOBILE_EXPORT_DIR is stripped from subprocess env!
    fake_mobile_dir = tmp_path / "live_mobile_export"
    fake_mobile_dir.mkdir()
    monkeypatch.setenv("RAW_MEMORY_MOBILE_EXPORT_DIR", str(fake_mobile_dir))

    stub_repo = tmp_path / "stub_worktree"
    stub_pkg = stub_repo / "packages" / "hub" / "src" / "context_hub"
    stub_pkg.mkdir(parents=True)
    # Re-export real context_hub modules while overriding dream_runner.run_daily_dream
    real_hub_src = Path(__file__).resolve().parent.parent / "packages" / "hub" / "src" / "context_hub"
    (stub_pkg / "__init__.py").write_text(
        f"__path__ = [str({str(stub_pkg)!r}), str({str(real_hub_src)!r})]\n",
        encoding="utf-8",
    )
    (stub_pkg / "dream_runner.py").write_text(
        f"""
import json, os
from pathlib import Path
from context_hub.models import CurationBatchIn, DecisionCurationIn, now_ms

def load_dream_config(data_dir):
    return {{"lookback_hours": 72, "allow_local_only": False}}

def run_daily_dream(store, **kwargs):
    assert "RAW_MEMORY_MOBILE_EXPORT_DIR" not in os.environ, "Mobile export env leaked!"
    ts = now_ms()
    store.commit_curation_batch(CurationBatchIn(
        curator_agent="stub-cand",
        decisions=[
            DecisionCurationIn(
                project="proj_alpha",
                topic="local_state_atomic_io",
                statement="Always use SQLite WAL and atomic_io in proj_alpha.",
                authority="user_confirmed",
                confidence=0.95,
                evidence_ids=[{ids['ev_q']!r}, {ids['ev_a']!r}],
            ),
            DecisionCurationIn(
                project="proj_alpha",
                topic="skill_human_gate",
                statement="Never auto-rewrite SKILL.md without human diff confirmation.",
                authority="user_confirmed",
                confidence=0.95,
                evidence_ids=[{ids['ev_omitted']!r}],
            ),
        ],
    ))
    actual_rk = "daily-2099-01-01"
    with store._tx(True) as conn:
        conn.execute(
            "INSERT INTO dream_runs (id, run_key, trigger, runner_kind, status, model_used, started_at, finished_at) VALUES ('drun_stub_1', ?, 'manual', 'stub', 'succeeded', 'stub-v2', ?, ?)",
            (actual_rk, ts - 1000, ts + 1000),
        )
    rdir = Path(store.data_dir) / "dream_runs" / actual_rk
    rdir.mkdir(parents=True, exist_ok=True)
    (rdir / "manifest.json").write_text(json.dumps({{"valid_evidence_ids": [{ids['ev_q']!r}, {ids['ev_a']!r}, {ids['ev_omitted']!r}]}}), encoding="utf-8")
    (rdir / "plan.json").write_text(json.dumps({{"execution_strategy": "single_lightweight", "episode_plan": []}}), encoding="utf-8")
    return {{"ok": True, "status": "succeeded", "run": {{"id": "drun_stub_1", "run_key": actual_rk, "model_used": "stub-v2", "status": "succeeded"}}}}
""",
        encoding="utf-8",
    )

    report = run_shadow_version_comparison(
        hub_dir,
        date=target_date,
        candidates=[CandidateSpec(label="cand:stub_v2", kind="worktree", repo_dir=stub_repo)],
        dry_run_stage1=False,
    )
    assert report["mode"] == "full_shadow_replay"
    # Baseline had reverted noise trap -> still counts as baseline trap failure (0/1), candidate eliminated it (1/1) + recovered recall (1/1)!
    assert report["baseline"]["traps_eliminated"] == 0
    cand = report["candidates"][0]
    assert cand.get("error") is None
    assert cand["extracted_count"] == 2  # proves C3 run_key normalization worked!
    assert cand["positives_kept"] == 1
    assert cand["traps_eliminated"] == 1
    assert cand["recall_captured"] == 1
    assert cand["recommendation"]["verdict"] == "PROMOTE"
    assert not list(fake_mobile_dir.iterdir())  # C2: mobile export untouched

    # CLI error exits (missing --date / missing --candidate)
    assert eval_cli_main(["daily-review", "--data-dir", str(hub_dir), "--compare"]) == 2
    assert "Error:" in capsys.readouterr().err
    assert eval_cli_main(["daily-review", "--data-dir", str(hub_dir), "--date", target_date, "--compare"]) == 2
    assert "Error:" in capsys.readouterr().err

    # Malformed JSON inside comparisons/ must not 500 GET /comparisons (M4)
    comp_dir = hub_dir / "eval" / "daily_reviews" / "comparisons"
    (comp_dir / "2026-12-14-badshape.json").write_text(
        json.dumps({"date": "2026-12-14", "baseline": "not-a-dict", "candidates": ["bad"]}),
        encoding="utf-8",
    )
    r_cmp = client.get("/api/v1/daily-review/comparisons")
    assert r_cmp.status_code == 200 and len(r_cmp.json()["items"]) >= 2
    assert len(list_recent_comparisons(hub_dir)) >= 2
    assert client.get("/api/v1/daily-review/comparisons", headers={"Origin": "https://evil.example"}).status_code == 403
    assert load_day_review(hub_dir, target_date)["items"]
