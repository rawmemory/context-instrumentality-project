"""Tests for REC-204 (FrontierMemory v3 AutoDream, Vertex AI runner & Chronological Map-Reduce Backfill)."""

from __future__ import annotations

import json
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from context_hub.dream_backfill import (
    call_vertex_ai_json,
    classify_episode_outcome,
    clone_hub_for_shadow_dream,
    is_automation_or_heartbeat_episode,
    pack_episode_samples,
    run_historical_dream_backfill,
)
from context_hub.dream_runner import (
    detect_dream_runners,
    prepare_daily_dream_brief,
    run_daily_dream,
    save_dream_config,
)
from context_hub.models import (
    CurationBatchIn,
    DecisionCurationIn,
    MemoryCurationIn,
    RawEventIn,
    now_ms,
)
from context_hub.project_resolver import project_from_path
from context_hub.store import HubStore


def _ingest(
    store: HubStore,
    *,
    source: str = "ai_chat",
    kind: str = "chat_turn",
    actor: str = "self",
    text: str,
    title: str = "turn",
    project: str | None = "proj-alpha",
    privacy_tier: str = "shareable",
    t_start: int,
    sid: str,
    session_id: str | None = None,
) -> dict[str, Any]:
    ctx: dict[str, Any] = {}
    if session_id:
        ctx["session_id"] = session_id
    return store.ingest_event(
        RawEventIn(
            source=source,
            kind=kind,
            t_start=t_start,
            t_end=t_start + 1000,
            actor=actor,
            project=project,
            privacy={"tier": privacy_tier},
            content={"title": title, "text": text},
            context=ctx,
            provenance={"connector": "test", "source_id": sid},
        ),
        write_l0=False,
        sync_md=False,
    )


def test_negation_safe_bilingual_outcome_classifier_rec201() -> None:
    # Negations MUST beat positive substrings
    assert classify_episode_outcome("hm, that's not correct") == "FAIL"
    assert classify_episode_outcome("not great, try again") == "FAIL"
    assert classify_episode_outcome("不对，这不是我要的结果，还是不行") == "FAIL"
    assert classify_episode_outcome("没生效，依然报错") == "FAIL"
    # Clean positive approvals -> PASS
    assert classify_episode_outcome("all tests pass, looks good!") == "PASS"
    assert classify_episode_outcome("好了，验收通过，很棒") == "PASS"
    # Neutral / long prompt -> UNKNOWN
    assert classify_episode_outcome("Please explain the architecture of module A.") == "UNKNOWN"


def test_pack_episode_samples_retains_late_review_and_tail_rec202() -> None:
    t0 = 1_760_000_000_000
    rows: list[dict[str, Any]] = []
    for i in range(1, 21):
        actor = "self" if i % 2 == 1 else "assistant"
        if i == 1:
            txt = "Start building feature X for repo alpha."
        elif i == 15:
            txt = "Review feedback: going forward always include a runnable example in docs."
        elif i == 19:
            txt = "好了，全部验收通过！"
        else:
            txt = f"Intermediate working step {i} details."
        rows.append(
            {
                "id": f"ev_t{i:02d}",
                "source": "ai_chat",
                "kind": "chat_turn",
                "actor": actor,
                "title": f"Turn {i}",
                "body_text": txt,
                "t_start": t0 + i * 10_000,
                "privacy_tier": "shareable",
            }
        )
    samples, outcome = pack_episode_samples(rows, max_samples=8, max_snippet_len=300)
    ids = [s["id"] for s in samples]
    assert outcome == "PASS"
    assert "ev_t01" in ids  # head retained
    assert "ev_t15" in ids  # late-session standing review turn retained (REC-202)
    assert "ev_t19" in ids  # final user confirmation retained
    assert "ev_t20" in ids  # tail retained
    # Strict chronological ordering preserved
    assert ids == sorted(ids)


def test_project_resolver_container_and_doc_stem_rec197_and_batch_write_rec196(tmp_path: Path) -> None:
    assert project_from_path("/app/solution/run.py") is None
    assert project_from_path("/workspace/tests/test_foo.py") is None
    assert project_from_path("/Users/demo/Growth/my-product-playbook.md") == "my-product-playbook"

    store = HubStore(tmp_path)
    with store._tx(False) as conn:
        idx_names = {r[1] for r in conn.execute("PRAGMA index_list(raw_events)").fetchall()}
    assert "idx_raw_source_session" in idx_names

    t0 = now_ms() - 60_000
    with store.batch_write():
        for i in range(5):
            _ingest(store, text=f"Batch event {i}", t_start=t0 + i * 1000, sid=f"b-{i}", session_id="bs1")
    with store._tx(False) as conn:
        cnt = conn.execute("SELECT COUNT(*) FROM raw_events").fetchone()[0]
    assert cnt == 5
    store.close()


def test_vertex_ai_runner_thought_filtering_and_daily_dream_integration(tmp_path: Path, monkeypatch) -> None:
    store = HubStore(tmp_path)
    t0 = now_ms() - 40 * 60_000
    ev = _ingest(
        store,
        text="Decided to standardize project builds on Python 3.12 going forward.",
        title="Build decision",
        project="proj-vertex",
        t_start=t0,
        sid="vtx-1",
        session_id="vtx-sess-1",
    )
    ev_id = ev["event"]["id"]
    ep_id = ev["episode_id"]

    # Vertex stays opt-in when unconfigured
    monkeypatch.delenv("RAW_MEMORY_VERTEX_PROJECT", raising=False)
    monkeypatch.delenv("VERTEX_PROJECT", raising=False)
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)
    det_unconfigured = detect_dream_runners(tmp_path)
    vtx_entry = next(r for r in det_unconfigured["runners"] if r["kind"] == "vertex_ai")
    assert vtx_entry["ready"] is False

    # Configure vertex_ai explicitly and mock ADC + HTTPS response containing thought parts
    save_dream_config(
        tmp_path,
        {
            "runner_mode": "vertex_ai",
            "vertex_ai": {"project": "demo-gcp-proj", "location": "global", "model": "gemini-3.8-flash"},
        },
    )
    monkeypatch.setenv("VERTEX_ACCESS_TOKEN", "dummy-test-token")

    fake_vertex_resp = {
        "candidates": [
            {
                "finishReason": "STOP",
                "content": {
                    "parts": [
                        {"thought": True, "text": "Internal reasoning that must be ignored."},
                        {
                            "text": json.dumps(
                                {
                                    "summary": "Consolidated Python 3.12 build standard via Vertex AI.",
                                    "episodes": [
                                        {
                                            "episode_id": ep_id,
                                            "title": "Standardized on Python 3.12",
                                            "summary": "Confirmed Python 3.12 as project build target.",
                                            "evidence_ids": [ev_id],
                                        }
                                    ],
                                    "decisions": [
                                        {
                                            "project": "proj-vertex",
                                            "topic": "python_version",
                                            "statement": "Standardize proj-vertex builds on Python 3.12.",
                                            "evidence_ids": [ev_id],
                                        }
                                    ],
                                    "memories": [
                                        {
                                            "kind": "workflow",
                                            "title": "Use Python 3.12 for proj-vertex builds",
                                            "body": "Always target Python 3.12 when building proj-vertex.",
                                            "project": "proj-vertex",
                                            "scope": "project",
                                            "evidence_ids": [ev_id],
                                        }
                                    ],
                                    "project_profiles": [
                                        {
                                            "project": "proj-vertex",
                                            "display_name": "Proj Vertex",
                                            "summary": "Demo project standardized on Python 3.12.",
                                            "evidence_ids": [ev_id],
                                        }
                                    ],
                                },
                                ensure_ascii=False,
                            )
                        },
                    ]
                },
            }
        ],
        "usageMetadata": {"promptTokenCount": 120, "candidatesTokenCount": 80, "thoughtsTokenCount": 40},
    }

    class _FakeResp:
        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def read(self) -> bytes:
            return json.dumps(fake_vertex_resp, ensure_ascii=False).encode("utf-8")

    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: _FakeResp())

    parsed, usage = call_vertex_ai_json(
        system_prompt="sys", user_prompt="usr", project="demo-gcp-proj"
    )
    assert parsed["decisions"][0]["topic"] == "python_version"
    assert usage["thoughts_tokens"] == 40

    brief = prepare_daily_dream_brief(store, lookback_hours=24)
    assert "outcome=" in Path(brief["brief_path"]).read_text(encoding="utf-8")

    res = run_daily_dream(store, trigger="manual", force=True, runner_override="vertex_ai")
    assert res["ok"] is True
    assert res["run"]["runner_kind"] == "vertex_ai"
    assert res["run"]["memories_added"] >= 1
    assert res["run"]["decisions_added"] >= 1
    prof = store.get_project_profile("proj-vertex")
    assert prof is not None and prof["display_name"] == "Proj Vertex"
    store.close()


def test_historical_map_reduce_backfill_privacy_manual_preservation_and_shadow_clone(tmp_path: Path) -> None:
    live_dir = tmp_path / "live_hub"
    shadow_dir = tmp_path / "shadow_hub"
    live_store = HubStore(live_dir)

    base_t = 1_760_000_000_000  # 2025-10
    # 1. Early historical episode (old rule)
    ev1 = _ingest(
        live_store,
        text="Initial rule: use REST v1 for proj-alpha. Contact alice.test@example.com.",
        project="proj-alpha",
        t_start=base_t,
        sid="h-1",
        session_id="sess-1",
    )
    # 2. Later historical episode (superseding rule + PASS)
    ev2 = _ingest(
        live_store,
        text="Update: from 2026-11-01 onwards switch proj-alpha exclusively to GraphQL v2.",
        project="proj-alpha",
        t_start=base_t + 30 * 86_400_000,
        sid="h-2",
        session_id="sess-2",
    )
    _ingest(
        live_store,
        text="Looks good, all tests pass!",
        project="proj-alpha",
        t_start=base_t + 30 * 86_400_000 + 60_000,
        sid="h-2b",
        session_id="sess-2",
    )
    # 3. Strictly local_only episode -> MUST NEVER leak into Map prompts or L3!
    _ingest(
        live_store,
        source="notes.obsidian",
        kind="note",
        text="TOP_SECRET_LOCAL_ONLY_TOKEN_999",
        project="proj-secret",
        privacy_tier="local_only",
        t_start=base_t + 35 * 86_400_000,
        sid="h-priv",
    )
    # 4. Pure ambient noise episode -> auto-triaged
    _ingest(
        live_store,
        source="window",
        kind="window_focus",
        title="Finder",
        text="Finder",
        project="proj-noise",
        t_start=base_t + 10 * 86_400_000,
        sid="h-noise",
    )
    # 5. Pure automation/heartbeat ai_chat session (only Automation: self prompt + assistant reply) -> whole-session triaged!
    ev_auto = _ingest(
        live_store,
        source="ai_chat",
        kind="chat_turn",
        actor="self",
        title="[codex] Automation: 每日巡检",
        text="Automation: 每日巡检\nAutomation ID: daily",
        project="proj-alpha",
        t_start=base_t + 12 * 86_400_000,
        sid="h-auto-1",
        session_id="sess-auto",
    )
    _ingest(
        live_store,
        source="ai_chat",
        kind="chat_turn",
        actor="assistant",
        title="[codex] Automation: 每日巡检",
        text="系统心跳正常，无新增缺陷工单。",
        project="proj-alpha",
        t_start=base_t + 12 * 86_400_000 + 5000,
        sid="h-auto-2",
        session_id="sess-auto",
    )

    ev1_id = ev1["event"]["id"]
    ev2_id = ev2["event"]["id"]
    ep1_id = ev1["episode_id"]
    ep2_id = ev2["episode_id"]
    ep_auto_id = ev_auto["episode_id"]

    # Seed an existing active decision with same (project, topic) to verify IN-PLACE rebuild update (ZERO phantom retracted!)
    live_store.commit_curation_batch(
        CurationBatchIn(
            curator_agent="seed",
            decisions=[
                DecisionCurationIn(
                    project="proj-alpha",
                    topic="api_protocol",
                    statement="Initial api protocol statement before rebuild.",
                    evidence_ids=[ev1_id],
                )
            ],
        )
    )

    # Seed one manual memory (MUST be preserved!) and one old auto-curated memory (MUST be replaced in rebuild)
    manual_mem = live_store.save_manual_memory(
        MemoryCurationIn(
            title="Pinned owner manual rule",
            body="Never overwrite owner manual memories.",
            kind="preference",
            project="proj-alpha",
            evidence_ids=[ev1_id],
        )
    )
    with live_store._tx(True) as conn:
        conn.execute("UPDATE memories SET manual_edited = 1 WHERE id = ?", (manual_mem["id"],))

    old_auto = live_store.save_manual_memory(
        MemoryCurationIn(
            title="Old stale auto memory",
            body="Outdated REST v1 note.",
            kind="fact",
            project="proj-alpha",
            evidence_ids=[ev1_id],
        )
    )
    with live_store._tx(True) as conn:
        conn.execute("UPDATE memories SET origin = 'curated', manual_edited = 0 WHERE id = ?", (old_auto["id"],))
    live_store.close()

    # Clone via WAL-consistent SQLite Online Backup
    clone_info = clone_hub_for_shadow_dream(live_dir, shadow_dir)
    assert clone_info["ok"] is True
    assert (shadow_dir / "hub.sqlite3").is_file()

    shadow_store = HubStore(shadow_dir)
    seen_prompts: list[str] = []

    def _mock_llm(sys_prompt: str, usr_prompt: str, _max_tok: int) -> tuple[dict[str, Any], dict[str, int]]:
        seen_prompts.append(usr_prompt)
        # Strict privacy & redaction assertions on EVERY LLM call
        assert "TOP_SECRET_LOCAL_ONLY_TOKEN_999" not in usr_prompt
        assert "alice.test@example.com" not in usr_prompt

        if "Stage-1 Cluster AutoDream Distiller" in sys_prompt:
            # Verify 3-pane FrontierMemory layout (Directives timeline + PASS pane)
            assert "=== VERIFIED PASS" in usr_prompt or "=== OTHER SUBSTANTIVE EPISODES" in usr_prompt
            return {
                "episodes": [
                    {
                        "episode_id": ep1_id,
                        "title": "Initial REST v1 setup",
                        "summary": "Used REST v1 initially.",
                        "project": "proj-alpha",
                        "evidence_ids": [ev1_id],
                    },
                    {
                        "episode_id": ep2_id,
                        "title": "Migrated proj-alpha to GraphQL v2",
                        "summary": "Switched exclusively to GraphQL v2.",
                        "project": "proj-alpha",
                        "evidence_ids": [ev2_id, "ev_hallucinated_999"],
                    },
                ],
                "standing_rules": [
                    {
                        "date": "2025-11-10",
                        "kind": "workflow",
                        "confidence": "confirmed",
                        "title": "Use GraphQL v2 for proj-alpha",
                        "body": "Switch proj-alpha exclusively to GraphQL v2.",
                        "why": "Unified typed schema.",
                        "how_to_apply": "Generate GraphQL v2 queries for all new endpoints.",
                        "evidence_ids": [ev2_id, "ev_hallucinated_999"],
                    }
                ],
                "verified_workflows": [
                    {"date": "2025-11-10", "title": "GraphQL v2 migration test", "steps": "Run full test suite.", "evidence_ids": [ev2_id]}
                ],
                "pitfalls_and_fixes": [],
                "candidate_decisions": [
                    {
                        "date": "2025-11-10",
                        "topic": "api_protocol",
                        "statement": "Use GraphQL v2 exclusively for proj-alpha.",
                        "evidence_ids": [ev2_id],
                    }
                ],
                "superseded_history": [
                    {"date": "2025-10-10", "topic": "api_protocol", "summary": "REST v1 replaced by GraphQL v2"}
                ],
                "project_signal": {
                    "display_name": "Project Alpha",
                    "summary_hint": "Core API project migrated to GraphQL v2.",
                    "evidence_ids": [ev2_id],
                },
                "global_spillover": [],
                "user_focus_hints": [
                    {"date": "2025-11-10", "text": "GraphQL v2 rollout", "evidence_ids": [ev2_id]}
                ],
            }, {"prompt_tokens": 500, "completion_tokens": 200, "thoughts_tokens": 0, "cached_tokens": 0}

        # Stage-3 Global Bi-Temporal Reduce & Wiki-v6 Synthesis
        return {
            "summary": "Rebuilt full historical memory cleanly with GraphQL v2 active.",
            "memories": [
                {
                    "date": "2025-11-10",
                    "kind": "workflow",
                    "scope": "project",
                    "project": "proj-alpha",
                    "confidence": "confirmed",
                    "title": "Use GraphQL v2 for proj-alpha",
                    "body": "Use GraphQL v2 exclusively for proj-alpha (effective 2025-11-10).",
                    "evidence_ids": [ev2_id],
                },
                {
                    "date": "2025-11-10",
                    "kind": "fact",
                    "scope": "global",
                    "title": "Hallucinated item",
                    "body": "Should be rejected by evidence verifier.",
                    "evidence_ids": ["ev_does_not_exist"],
                },
            ],
            "decisions": [
                {
                    "date": "2025-11-10",
                    "project": "proj-alpha",
                    "topic": "api_protocol",
                    "statement": "proj-alpha exclusively uses GraphQL v2.",
                    "evidence_ids": [ev2_id],
                }
            ],
            "superseded_decisions": [
                {"date": "2025-10-10", "project": "proj-alpha", "topic": "legacy_rest_v1", "summary": "REST v1 superseded by GraphQL v2"}
            ],
            "project_profiles": [
                {
                    "project": "proj-alpha",
                    "display_name": "Project Alpha",
                    "summary": "Core API service on GraphQL v2.",
                    "tech_notes": ["GraphQL v2 only"],
                    "evidence_ids": [ev2_id],
                }
            ],
            "user_profile": {
                "static_traits": ["Prefers clean protocol migrations without legacy hedging."],
                "dynamic_focus": [{"project": "proj-alpha", "text": "GraphQL v2 migration", "ttl_days": 30}],
                "evidence_ids": [ev2_id],
            },
            "wiki_cards": [
                {
                    "slug": "proj_alpha",
                    "type": "project",
                    "name": "Project Alpha",
                    "description": "Core API service migrated exclusively to GraphQL v2.",
                    "status": "active",
                    "body": "Project Alpha runs exclusively on GraphQL v2 as of 2025-11-10.",
                    "why": "Typed API contract.",
                    "how_to_apply": "Use GraphQL v2 endpoints only.",
                    "evidence_ids": [ev2_id],
                }
            ],
        }, {"prompt_tokens": 400, "completion_tokens": 250, "thoughts_tokens": 0, "cached_tokens": 0}

    # Dry run first
    dry = run_historical_dream_backfill(
        shadow_store,
        mode="rebuild",
        dry_run=True,
        llm_caller=_mock_llm,
    )
    assert dry["ok"] is True and dry["status"] == "dry_run"
    assert dry["plan"]["episodes_eligible"] >= 2
    assert len(seen_prompts) == 0

    # Real rebuild on shadow clone
    rep = run_historical_dream_backfill(
        shadow_store,
        mode="rebuild",
        preserve_manual=True,
        shard_max_episodes=10,
        llm_caller=_mock_llm,
    )
    assert rep["ok"] is True and rep["status"] == "succeeded"
    assert rep["automation_sessions_triaged"] == 1
    # The second model summary cited a fabricated ID. Its source excerpt is
    # available in the shard preview but must not advance the curation state.
    assert rep["committed"]["episodes"] == 1
    assert rep["committed"]["episodes_unchanged"] >= 1
    with shadow_store._tx(False) as db:
        assert db.execute("SELECT status FROM episodes WHERE id=?", (ep2_id,)).fetchone()[0] == "pending_curation"
    assert rep["committed"]["memories"] == 1  # Hallucinated memory dropped!
    assert rep["committed"]["decisions"] == 1
    assert rep["replaced"]["decisions"]["updated"] == 1  # In-place update -> ZERO phantom retracted!
    assert rep["committed"]["project_profiles"] == 1
    assert rep["committed"]["user_profile_updated"] is True
    assert rep["wiki_v6_bundle"]["cards_count"] == 1
    assert (shadow_dir / "markdown" / "wiki" / "MEMORY.md").is_file()
    assert Path(rep["report_path"]).is_file()

    # Verify automation/heartbeat session was cleanly marked skipped_low_signal and omitted from project md
    with shadow_store._tx(False) as conn:
        auto_status = conn.execute("SELECT status FROM episodes WHERE id=?", (ep_auto_id,)).fetchone()[0]
        retracted_cnt = conn.execute(
            "SELECT COUNT(*) FROM decisions WHERE project='proj-alpha' AND status='retracted'"
        ).fetchone()[0]
    assert auto_status == "skipped_low_signal"
    assert retracted_cnt == 0
    proj_md = (shadow_dir / "markdown" / "projects" / "proj-alpha.md").read_text(encoding="utf-8")
    assert "Project Alpha" in proj_md
    assert "GraphQL v2 only" in proj_md
    assert "每日巡检" not in proj_md
    assert "历史变更记录" not in proj_md

    # Verify manual memory preserved, old auto memory replaced, hallucinated dropped
    active_mems = shadow_store.list_memories(limit=50, agent=True)
    titles = {m["title"] for m in active_mems}
    assert "Pinned owner manual rule" in titles
    assert "Use GraphQL v2 for proj-alpha" in titles
    assert "Old stale auto memory" not in titles
    assert "Hallucinated item" not in titles

    # Verify helper directly
    auto_ok, _ = is_automation_or_heartbeat_episode(
        ep_title="[codex] Automation: 每日巡检",
        primary_source="ai_chat",
        raw_rows=[{"source": "ai_chat", "actor": "self", "body_text": "Automation: 每日巡检"}],
    )
    assert auto_ok is True
    human_ok, _ = is_automation_or_heartbeat_episode(
        ep_title="[codex] Fix bug",
        primary_source="ai_chat",
        raw_rows=[{"source": "ai_chat", "actor": "self", "body_text": "Please fix login bug"}],
    )
    assert human_ok is False

    # Verify user profile & project profile materialized
    up = shadow_store.get_user_profile("self")
    assert up is not None and any("protocol migrations" in t for t in up["static_traits"])
    pp = shadow_store.get_project_profile("proj-alpha")
    assert pp is not None and pp["display_name"] == "Project Alpha"

    # Verify live DB was NEVER mutated by the shadow run!
    live_check = HubStore(live_dir, read_only=True)
    live_titles = {m["title"] for m in live_check.list_memories(limit=50, agent=True)}
    assert "Old stale auto memory" in live_titles
    assert "Use GraphQL v2 for proj-alpha" not in live_titles
    live_check.close()
    shadow_store.close()


def test_project_hierarchy_resolver_store_mcp_and_markdown(tmp_path: Path) -> None:
    """Verify parent_project hierarchy across aliases.json, HubStore, get_project_state & Markdown."""
    from context_hub.models import ProjectProfileIn
    from context_hub.store import HubStoreError

    data_dir = tmp_path / "hier_hub"
    data_dir.mkdir()
    (data_dir / "project_aliases.json").write_text(
        json.dumps(
            {
                "aliases": {"context-补全计划": "raw-memory", "手表录音-app": "record-for-agent"},
                "hierarchy": {
                    "record-for-agent": "raw-memory",
                    "clip-for-agent": "raw-memory",
                    "cycle-a": "cycle-b",
                    "cycle-b": "cycle-a",
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    store = HubStore(data_dir)
    try:
        # Cycle in hierarchy file is defensively broken; valid edges loaded
        assert store.project_resolver.parent_of("record-for-agent") == "raw-memory"
        assert store.project_resolver.parent_of("手表录音-app") == "raw-memory"
        assert store.project_resolver.children_of("raw-memory") == ["clip-for-agent", "record-for-agent"]
        assert store.project_resolver.parent_of("cycle-a") is None

        base_t = 1_774_000_000_000
        ev_p = _ingest(
            store,
            source="ai_chat",
            kind="chat_turn",
            actor="self",
            title="Raw Memory core",
            text="Keep brand family formula Raw Memory + X for Agent.",
            project="raw-memory",
            t_start=base_t,
            sid="h-parent-1",
            session_id="sess-hp",
        )["event"]["id"]
        ev_c = _ingest(
            store,
            source="ai_chat",
            kind="chat_turn",
            actor="self",
            title="Record for Agent watch",
            text="Watch syncs directly to private iCloud Drive.",
            project="record-for-agent",
            t_start=base_t + 3_600_000,
            sid="h-child-1",
            session_id="sess-hc",
        )["event"]["id"]

        store.upsert_project_profile(
            ProjectProfileIn(
                project="raw-memory",
                display_name="Raw Memory (Context 补全计划)",
                summary="Local-first personal context engine.",
                evidence_ids=[ev_p],
            )
        )
        # Child inherits parent_project automatically from hierarchy config even when omitted
        child_prof = store.upsert_project_profile(
            ProjectProfileIn(
                project="record-for-agent",
                display_name="Record for Agent",
                summary="Apple Watch + iPhone voice pipeline.",
                evidence_ids=[ev_c],
            )
        )
        assert child_prof["parent_project"] == "raw-memory"

        # Cycle attempt via upsert_project_profile is rejected cleanly
        with pytest.raises(HubStoreError):
            store.upsert_project_profile(
                ProjectProfileIn(
                    project="raw-memory",
                    display_name="Raw Memory",
                    parent_project="record-for-agent",
                    evidence_ids=[ev_p],
                )
            )

        store.commit_curation_batch(
            CurationBatchIn(
                curator_agent="test",
                decisions=[
                    DecisionCurationIn(
                        project="raw-memory",
                        topic="brand_family",
                        statement="Use X for Agent naming for all edge collectors.",
                        evidence_ids=[ev_p],
                    ),
                    DecisionCurationIn(
                        project="record-for-agent",
                        topic="direct_sync",
                        statement="Upload directly to user cloud drive without relay.",
                        evidence_ids=[ev_c],
                    ),
                ],
            )
        )

        # Parent state exposes sub-projects; child state inherits parent top decisions
        p_state = store.get_project_state("raw-memory")
        assert any(c["project"] == "record-for-agent" for c in p_state["children_projects"])

        c_state = store.get_project_state("record-for-agent")
        assert c_state["parent_project"] == "raw-memory"
        assert c_state["inherited_parent_context"] is not None
        assert c_state["inherited_parent_context"]["project"] == "raw-memory"
        assert any(d["topic"] == "brand_family" for d in c_state["inherited_parent_context"]["active_decisions"])

        # Markdown renders hierarchy tree in MEMORY.md + Sub-projects on parent + Parent link on child
        store.sync_markdown_memory_layer(refresh_projects=True)
        mem_md = (data_dir / "markdown" / "MEMORY.md").read_text(encoding="utf-8")
        parent_md = (data_dir / "markdown" / "projects" / "raw-memory.md").read_text(encoding="utf-8")
        child_md = (data_dir / "markdown" / "projects" / "record-for-agent.md").read_text(encoding="utf-8")
        assert "└ `record-for-agent`" in mem_md
        assert "## 子项目（Sub-projects）" in parent_md
        assert "record-for-agent" in parent_md
        assert "所属父项目：`raw-memory`" in child_md
    finally:
        store.close()


def test_episode_privacy_isolation_voice_isolation_and_tainted_split(tmp_path: Path) -> None:
    """Verify automatic episode matching never taints shareable episodes or swallows voice, and repair splits legacy mixed rows."""
    store = HubStore(tmp_path / "iso_hub")
    try:
        t0 = 1_775_000_000_000
        # 1. Shareable ai_chat + local_only IM notification within 30 seconds -> MUST NOT merge or taint!
        r_chat = _ingest(
            store,
            source="ai_chat",
            kind="chat_turn",
            actor="self",
            title="Architecture discussion",
            text="Let us keep episode privacy strict.",
            project=None,
            t_start=t0,
            sid="iso-1",
            session_id="sess-iso-chat",
        )
        r_lo = _ingest(
            store,
            source="im.personal",
            kind="notification_message",
            actor="peer_a",
            title="Peer A",
            text="Private notification text",
            project=None,
            t_start=t0 + 15_000,
            privacy_tier="local_only",
            sid="iso-2",
        )
        # 2. Shareable voice recording within 30 seconds of ai_chat -> MUST stay in its own voice episode!
        r_voice = _ingest(
            store,
            source="voice",
            kind="transcript_segment",
            actor="self",
            title="Voice reflection",
            text="Spoken note about investment risk management.",
            project=None,
            t_start=t0 + 25_000,
            sid="iso-3",
        )
        assert r_chat["episode_id"] != r_lo["episode_id"]
        assert r_voice["episode_id"] != r_chat["episode_id"]
        assert r_voice["episode_id"] != r_lo["episode_id"]

        with store._tx(False) as conn:
            chat_ep = conn.execute("SELECT privacy_tier, primary_source FROM episodes WHERE id=?", (r_chat["episode_id"],)).fetchone()
            lo_ep = conn.execute("SELECT privacy_tier, primary_source FROM episodes WHERE id=?", (r_lo["episode_id"],)).fetchone()
            voice_ep = conn.execute("SELECT privacy_tier, primary_source FROM episodes WHERE id=?", (r_voice["episode_id"],)).fetchone()
        assert chat_ep["privacy_tier"] == "shareable"
        assert lo_ep["privacy_tier"] == "local_only"
        assert voice_ep["primary_source"] == "voice" and voice_ep["privacy_tier"] == "shareable"

        # 3. Simulate a legacy tainted mixed episode (explicitly forcing local_only + shareable voice + shareable browser into one ep)
        legacy_ep = "ep_legacy_mixed_taint"
        for idx, (src, tier, txt) in enumerate(
            [
                ("im.personal", "local_only", "Private local message"),
                ("voice", "shareable", "Rescued spoken transcript segment"),
                ("browser", "shareable", "Rescued shareable reading page"),
            ]
        ):
            store.ingest_event(
                RawEventIn(
                    source=src,
                    kind="message" if src == "im.personal" else ("transcript_segment" if src == "voice" else "page_visit"),
                    t_start=t0 + 7_200_000 + idx * 1000,
                    t_end=t0 + 7_200_000 + idx * 1000 + 500,
                    actor="self",
                    privacy={"tier": tier},
                    episode_id=legacy_ep,
                    content={"title": f"Legacy {src}", "text": txt},
                    provenance={"connector": f"test/{src}", "source_id": f"leg-{idx}"},
                ),
                write_l0=False,
                sync_md=False,
            )

        dry = store.split_privacy_tainted_episodes(dry_run=True)
        assert dry["tainted_episodes_found"] == 1
        assert dry["rescued_voice_events"] == 1
        assert dry["rescued_shareable_events"] == 1

        repaired = store.split_privacy_tainted_episodes(dry_run=False)
        assert repaired["created_episodes"] == 2

        with store._tx(False) as conn:
            leg_tier = conn.execute("SELECT privacy_tier FROM episodes WHERE id=?", (legacy_ep,)).fetchone()[0]
            leg_cnt = conn.execute("SELECT COUNT(*) FROM episode_events WHERE episode_id=?", (legacy_ep,)).fetchone()[0]
            voice_rescued = conn.execute(
                """SELECT e.primary_source, e.privacy_tier FROM raw_events r
                   JOIN episodes e ON e.id = r.episode_id
                   WHERE r.source_id = 'leg-1'"""
            ).fetchone()
            browser_rescued = conn.execute(
                """SELECT e.primary_source, e.privacy_tier FROM raw_events r
                   JOIN episodes e ON e.id = r.episode_id
                   WHERE r.source_id = 'leg-2'"""
            ).fetchone()
        assert leg_tier == "local_only" and leg_cnt == 1
        assert voice_rescued["primary_source"] == "voice" and voice_rescued["privacy_tier"] == "shareable"
        assert browser_rescued["primary_source"] == "browser" and browser_rescued["privacy_tier"] == "shareable"
    finally:
        store.close()


def test_personal_multichannel_lane_local_guard_and_chat_triage(tmp_path: Path) -> None:
    """Verify personal_voice_chat dedicated lane, hard local-only cloud block, and deterministic chat triage."""
    from context_hub.dream_backfill import (
        PERSONAL_MULTICHANNEL_CLUSTER,
        _assert_local_only_runner_safe,
        _build_project_clusters,
        triage_chat_conversations,
    )

    # 1. Dedicated personal_voice_chat clustering separates voice & IM from coding `global`
    clusters = _build_project_clusters(
        [
            {"id": "ep_code", "project": "proj-a", "primary_source": "ai_chat", "t_start": 1},
            {"id": "ep_voice", "project": "", "primary_source": "voice", "t_start": 2},
            {"id": "ep_im", "project": "", "primary_source": "im.personal", "t_start": 3},
            {"id": "ep_note", "project": "", "primary_source": "notes.obsidian", "t_start": 4},
        ],
        qualified_projects={"proj-a"},
        existing_profile_slugs=set(),
        resolver_apply_alias=lambda s: s,
    )
    assert PERSONAL_MULTICHANNEL_CLUSTER in clusters
    assert {e["id"] for e in clusters[PERSONAL_MULTICHANNEL_CLUSTER]} == {"ep_voice", "ep_im", "ep_note"}
    assert "global" not in clusters

    # 2. Hard security guard: local_only FORBIDDEN on vertex_ai and remote openai_compat, ALLOWED on explicit loopback inference
    with pytest.raises(ValueError, match="vertex_ai"):
        _assert_local_only_runner_safe("vertex_ai", {})
    with pytest.raises(ValueError, match="non-loopback"):
        _assert_local_only_runner_safe("openai_compat", {"openai_compat": {"base_url": "https://api.example.com/v1"}})
    _assert_local_only_runner_safe("openai_compat", {"openai_compat": {"base_url": "http://127.0.0.1:11434/v1"}})
    for cli in ("codex", "claude", "agy", "gemini", "other"):
        with pytest.raises(ValueError, match="unverified"):
            _assert_local_only_runner_safe(cli, {})

    # 3. Deterministic chat/group value triage separates high_value, medium_review, low_signal_lurker, system_noise
    store = HubStore(tmp_path / "triage_hub")
    try:
        base_t = 1_775_100_000_000
        # High-value active chat (6 self turns + 6 peer turns across 3 days)
        for i in range(12):
            store.ingest_event(
                RawEventIn(
                    source="im.personal",
                    kind="visible_message",
                    t_start=base_t + (i // 4) * 86_400_000 + i * 1000,
                    t_end=base_t + (i // 4) * 86_400_000 + i * 1000 + 100,
                    actor="self" if i % 2 == 0 else "Partner A",
                    privacy={"tier": "local_only"},
                    context={"chat_name": "Core Work Group"},
                    content={"title": "Core Work Group", "text": f"Substantive discussion message number {i} on architecture"},
                    provenance={"connector": "test/im", "source_id": f"hv-{i}"},
                ),
                write_l0=False,
                sync_md=False,
            )
        # Medium review group (16 peer turns across 2 days, 0 self turns)
        for i in range(16):
            store.ingest_event(
                RawEventIn(
                    source="im.personal",
                    kind="visible_message",
                    t_start=base_t + (i // 8) * 86_400_000 + i * 1000,
                    t_end=base_t + (i // 8) * 86_400_000 + i * 1000 + 100,
                    actor="Member B",
                    privacy={"tier": "local_only"},
                    context={"chat_name": "Industry Alpha Group"},
                    content={"title": "Industry Alpha Group", "text": f"Detailed research update message {i} about AI agents"},
                    provenance={"connector": "test/im", "source_id": f"mr-{i}"},
                ),
                write_l0=False,
                sync_md=False,
            )
        # Low-signal lurker (2 short msgs)
        for i in range(2):
            store.ingest_event(
                RawEventIn(
                    source="im.personal",
                    kind="visible_message",
                    t_start=base_t + i * 1000,
                    t_end=base_t + i * 1000 + 100,
                    actor="Random Promo",
                    privacy={"tier": "local_only"},
                    context={"chat_name": "Coupon Blast"},
                    content={"title": "Coupon Blast", "text": "Flash sale coupon link today"},
                    provenance={"connector": "test/im", "source_id": f"ls-{i}"},
                ),
                write_l0=False,
                sync_md=False,
            )
        # System notification bleed
        store.ingest_event(
            RawEventIn(
                source="im.personal",
                kind="notification_message",
                t_start=base_t + 5000,
                t_end=base_t + 5100,
                actor="www.pinterest.com",
                privacy={"tier": "local_only"},
                content={"title": "www.pinterest.com", "text": "New pin recommendation"},
                provenance={"connector": "test/notif", "source_id": "sn-1"},
            ),
            write_l0=False,
            sync_md=False,
        )

        res = triage_chat_conversations(store, source="im.personal")
        assert res["ok"] is True
        by_name = {c["conversation"]: c for c in res["conversations"]}
        assert by_name["Core Work Group"]["tier"] == "high_value"
        assert by_name["Industry Alpha Group"]["tier"] == "medium_review"
        assert by_name["Coupon Blast"]["tier"] == "low_signal_lurker"
        assert by_name["www.pinterest.com"]["tier"] == "system_noise"
    finally:
        store.close()
