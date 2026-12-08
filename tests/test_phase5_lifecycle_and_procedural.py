"""End-to-end tests for REC-98 (Phase 5: TTL / Forgetting-Curve Auto-Decay,
Sleep-Time Deterministic Lifecycle Sweep, Conflict Detection, Procedural Memory Promotion & Workbench APIs).
"""

from __future__ import annotations

import asyncio
import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from context_eval.workbench import create_workbench_app
from context_hub.api import create_app
from context_hub.dream_runner import run_daily_dream, save_dream_config
from context_hub.markdown_sync import MEMORY_INDEX_MAX_LINES
from context_hub.mcp_server import build_mcp_server
from context_hub.models import (
    CurationBatchIn,
    DecisionCurationIn,
    MemoryCurationIn,
    RawEventIn,
    now_ms,
)
from context_hub.store import HubStore, HubStoreError

DAY_MS = 86_400_000


def _seed_raw(
    store: HubStore,
    *,
    text: str,
    title: str = "sample",
    project: str = "proj-phase5",
    privacy_tier: str = "shareable",
    t_start: int | None = None,
    sid: str | None = None,
    source: str = "ai_chat",
) -> str:
    ts = t_start if t_start is not None else now_ms() - 120_000
    res = store.ingest_event(
        RawEventIn(
            source=source,
            kind="chat_turn" if source == "ai_chat" else "note",
            t_start=ts,
            t_end=ts,
            actor="self",
            project=project,
            privacy={"tier": privacy_tier},
            content={"title": title, "text": text},
            provenance={
                "connector": "test-phase5",
                "source_id": sid or f"p5-{abs(hash((source, title, text, ts)))}",
            },
        )
    )
    return str(res["event"]["id"])


def test_ttl_expired_memory_excluded_from_recall_while_l0_remains_traceable(tmp_path: Path) -> None:
    store = HubStore(tmp_path)
    now = now_ms()

    ev_expired = _seed_raw(
        store,
        title="Temporary migration flag",
        text="EXPIRED_EPHEMERAL_MARKER_ALPHA temporary port 9123 during migration",
        sid="ttl-raw-1",
    )
    ev_active = _seed_raw(
        store,
        title="Active sprint reminder",
        text="ACTIVE_SPRINT_MARKER_BETA keep WAL checkpoint interval short",
        sid="ttl-raw-2",
    )

    m_expired = store.save_manual_memory(
        MemoryCurationIn(
            title="Temporary migration port 9123",
            body="EXPIRED_EPHEMERAL_MARKER_ALPHA use port 9123 only during migration.",
            kind="fact",
            project="proj-phase5",
            scope="ephemeral",
            expires_at=now - 60_000,
            evidence_ids=[ev_expired],
        )
    )
    m_active = store.save_manual_memory(
        MemoryCurationIn(
            title="Active WAL checkpoint hint",
            body="ACTIVE_SPRINT_MARKER_BETA keep WAL checkpoint interval short.",
            kind="fact",
            project="proj-phase5",
            scope="ephemeral",
            expires_at=now + 3 * DAY_MS,
            evidence_ids=[ev_active],
        )
    )

    # 1. Default agent recall excludes overdue TTL memory across all recall surfaces
    agent_mems = {m["id"] for m in store.list_memories(agent=True)}
    assert m_expired["id"] not in agent_mems
    assert m_active["id"] in agent_mems

    searched = store.search_context("EXPIRED_EPHEMERAL_MARKER_ALPHA", project="proj-phase5", agent=True)
    assert all(m["id"] != m_expired["id"] for m in searched["memories"])

    pack = store.get_context_pack(query="EXPIRED_EPHEMERAL_MARKER_ALPHA", project="proj-phase5", agent=True)
    assert all(m["id"] != m_expired["id"] for m in pack["memories"])
    assert "Temporary migration port 9123" not in pack["stable_prefix_markdown"]
    assert m_active["id"] in {m["id"] for m in pack["memories"]}

    hot = store.render_hot_memory_index(agent=True, include_dream_hint=False)
    assert "Temporary migration port 9123" not in hot
    assert "Active WAL checkpoint hint" in hot

    # 2. L0 immutable raw evidence remains 100% searchable and directly traceable
    assert any(r["id"] == ev_expired for r in searched["raw_matches"])
    raw_hits = store.list_raw(q="EXPIRED_EPHEMERAL_MARKER_ALPHA", agent=True)
    assert any(r["id"] == ev_expired for r in raw_hits)
    raw_rec = store.get_raw(ev_expired, agent=True)
    assert "EXPIRED_EPHEMERAL_MARKER_ALPHA" in raw_rec["body_text"]

    # 3. Owner inspection / explicit include_expired can still inspect the expired memory
    assert m_expired["id"] in {m["id"] for m in store.list_memories(agent=True, include_expired=True)}
    assert m_expired["id"] in {m["id"] for m in store.list_memories(agent=False)}


def test_deterministic_lifecycle_sweep_dream_diffs_rollback_and_local_only_boundary(tmp_path: Path) -> None:
    store = HubStore(tmp_path)
    now = now_ms()

    ev_exp = _seed_raw(store, text="Overdue TTL build note", sid="sw-1")
    ev_soon = _seed_raw(store, text="Expiring in two days note", sid="sw-2")
    ev_old = _seed_raw(store, text="UNUSED_CURVE_MARKER_ZETA unused thirty-five day note", sid="sw-3")
    ev_priv = _seed_raw(store, text="Private local-only overdue note", privacy_tier="local_only", sid="sw-4")

    m_overdue = store.save_manual_memory(
        MemoryCurationIn(
            title="Overdue build override",
            body="Temporary build override expired yesterday.",
            kind="fact",
            project="proj-phase5",
            scope="ephemeral",
            expires_at=now - 3_600_000,
            evidence_ids=[ev_exp],
        )
    )
    m_soon = store.save_manual_memory(
        MemoryCurationIn(
            title="Two-day release window",
            body="Freeze non-critical merges for two days.",
            kind="commitment",
            project="proj-phase5",
            scope="ephemeral",
            expires_at=now + 2 * DAY_MS,
            evidence_ids=[ev_soon],
        )
    )
    m_unused = store.save_manual_memory(
        MemoryCurationIn(
            title="Stale forgotten experiment",
            body="UNUSED_CURVE_MARKER_ZETA old experiment never recalled.",
            kind="fact",
            project="proj-phase5",
            evidence_ids=[ev_old],
        )
    )
    m_private = store.save_manual_memory(
        MemoryCurationIn(
            title="Private household reminder",
            body="STRICTLY_LOCAL_TTL_MARKER must never be touched by agent lifecycle sweep.",
            kind="fact",
            project="proj-private",
            scope="ephemeral",
            expires_at=now - 3_600_000,
            evidence_ids=[ev_priv],
        ),
        allow_local_only=True,
    )

    old_ts = now - 35 * DAY_MS
    with store._tx(True) as conn:
        conn.execute(
            "UPDATE memories SET created_at=?, updated_at=?, last_used_at=NULL, usage_count=0, manual_edited=0 WHERE id=?",
            (old_ts, old_ts, m_unused["id"]),
        )

    # 1. Dry-run reports candidates without mutating DB or emitting diffs
    preview = store.sweep_memory_lifecycle(now_ts_ms=now, dry_run=True, include_local_only=False)
    assert m_overdue["id"] in preview["ttl_expired_ids"]
    assert m_unused["id"] in preview["unused_decayed_ids"]
    assert m_private["id"] not in preview["ttl_expired_ids"]
    assert preview["dream_diffs"] == []
    by_id_pre = {m["id"]: m for m in store.list_memories(agent=False)}
    assert by_id_pre[m_overdue["id"]]["decayed"] is False
    assert by_id_pre[m_unused["id"]]["decayed"] is False

    # 2. Real sweep transitions overdue TTL + 35d unused, emits reversible diffs, leaves local_only untouched
    res = store.sweep_memory_lifecycle(now_ts_ms=now, dry_run=False, record_diffs=True, include_local_only=False)
    assert m_overdue["id"] in res["ttl_expired_ids"]
    assert m_unused["id"] in res["unused_decayed_ids"]
    assert m_private["id"] not in res["ttl_expired_ids"]
    assert m_soon["id"] in {x["id"] for x in res["expiring_soon"]}
    assert m_overdue["id"] in {x["id"] for x in res["expired_recent"]}
    assert m_unused["id"] in {x["id"] for x in res["expired_recent"]}
    assert all(x["id"] != m_private["id"] for x in res["expired_recent"])

    by_id = {m["id"]: m for m in store.list_memories(agent=False)}
    assert by_id[m_overdue["id"]]["decayed"] is True
    assert by_id[m_overdue["id"]]["decay_reason"] == "ttl_expired"
    assert by_id[m_unused["id"]]["decayed"] is True
    assert by_id[m_unused["id"]]["decay_reason"] == "unused_decay"
    assert by_id[m_private["id"]]["decayed"] is False

    # Decayed unused memory is excluded from search_context & get_context_pack while L0 raw stays searchable
    s_unused = store.search_context("UNUSED_CURVE_MARKER_ZETA", project="proj-phase5", agent=True)
    assert all(m["id"] != m_unused["id"] for m in s_unused["memories"])
    assert any(r["id"] == ev_old for r in s_unused["raw_matches"])

    # Idempotent replay emits zero duplicate diffs
    res2 = store.sweep_memory_lifecycle(now_ts_ms=now, dry_run=False, record_diffs=True, include_local_only=False)
    assert res2["ttl_expired_ids"] == []
    assert res2["unused_decayed_ids"] == []
    assert res2["dream_diffs"] == []

    # 3. Reversible dream_diff rollback restores expired TTL memory into active recall
    exp_diff = next(d for d in res["dream_diffs"] if d["target_id"] == m_overdue["id"] and d["change_type"] == "expired")
    rev = store.revert_dream_diff(exp_diff["id"])
    assert rev["ok"] is True
    assert rev["action_taken"] == "restored_expired_memory"
    restored = {m["id"]: m for m in store.list_memories(agent=True)}[m_overdue["id"]]
    assert restored["decayed"] is False
    assert restored["expires_at"] is None
    assert restored["decay_reason"] == ""


def test_sleep_time_autodream_runs_deterministic_lifecycle_sweep_without_llm_runner(tmp_path: Path) -> None:
    store = HubStore(tmp_path)
    now = now_ms()
    save_dream_config(tmp_path, {"enabled": True, "runner_mode": "manual"})

    # Seed historical provenance older than the 180-day first-dream lookback window so no pending episode qualifies
    ev_pub = _seed_raw(store, text="Overdue nightly task memory", sid="dream-lc-1", t_start=now - 200 * DAY_MS)
    ev_priv = _seed_raw(
        store,
        text="Private overdue note",
        privacy_tier="local_only",
        sid="dream-lc-2",
        t_start=now - 200 * DAY_MS,
    )
    m_pub = store.save_manual_memory(
        MemoryCurationIn(
            title="Expired nightly flag",
            body="Temporary nightly flag.",
            kind="fact",
            project="proj-phase5",
            scope="ephemeral",
            expires_at=now - 10_000,
            evidence_ids=[ev_pub],
        )
    )
    m_priv = store.save_manual_memory(
        MemoryCurationIn(
            title="Private overdue flag",
            body="Never touched by headless AutoDream.",
            kind="fact",
            project="proj-private",
            scope="ephemeral",
            expires_at=now - 10_000,
            evidence_ids=[ev_priv],
        ),
        allow_local_only=True,
    )

    # Even with zero recent episodes & runner_mode='manual', sleep-time AutoDream executes lifecycle sweep
    out = run_daily_dream(store, trigger="scheduled", if_due=False, force=False)
    assert out["ok"] is True
    assert out["status"] == "skipped_empty"
    assert m_pub["id"] in out["lifecycle"]["ttl_expired_ids"]
    assert m_priv["id"] not in out["lifecycle"]["ttl_expired_ids"]

    by_id = {m["id"]: m for m in store.list_memories(agent=False)}
    assert by_id[m_pub["id"]]["decayed"] is True
    assert by_id[m_pub["id"]]["decay_reason"] == "ttl_expired"
    assert by_id[m_priv["id"]]["decayed"] is False

    # Also verify sweep executes when pending episodes exist and runner_mode='manual' (runner_missing)
    ev_new = _seed_raw(store, text="Fresh discussion needing curation", sid="dream-lc-3", t_start=now - 30 * 60_000)
    m_pub2 = store.save_manual_memory(
        MemoryCurationIn(
            title="Second expired flag",
            body="Second overdue flag.",
            kind="fact",
            project="proj-phase5",
            scope="ephemeral",
            expires_at=now - 5_000,
            evidence_ids=[ev_new],
        )
    )
    out2 = run_daily_dream(store, trigger="manual", if_due=False, force=True)
    assert out2["status"] == "runner_missing"
    assert m_pub2["id"] in out2["lifecycle"]["ttl_expired_ids"]


def test_procedural_memory_multi_evidence_gate_privacy_boundary_and_hot_index_priority(tmp_path: Path) -> None:
    store = HubStore(tmp_path)
    day1 = int(datetime.datetime(2026, 12, 1, 10, 0, tzinfo=datetime.UTC).timestamp() * 1000)
    day2 = int(datetime.datetime(2026, 12, 2, 11, 0, tzinfo=datetime.UTC).timestamp() * 1000)
    day3 = int(datetime.datetime(2026, 12, 3, 12, 0, tzinfo=datetime.UTC).timestamp() * 1000)

    ev_d1_a = _seed_raw(store, text="Always run ruff and pytest before committing", t_start=day1, sid="p-d1-a")
    ev_d1_b = _seed_raw(store, text="Verify lint and unit tests before any commit", t_start=day1 + 3_600_000, sid="p-d1-b")
    ev_d1_c = _seed_raw(store, text="Never push without running pytest first", t_start=day1 + 7_200_000, sid="p-d1-c")
    ev_d2_a = _seed_raw(store, text="Day 2 confirmation: always run ruff and pytest", t_start=day2, sid="p-d2-a")
    ev_d3_a = _seed_raw(store, text="Day 3 confirmation: ruff and pytest gate", t_start=day3, sid="p-d3-a")
    ev_d3_priv = _seed_raw(
        store,
        text="Private local-only workflow remark",
        privacy_tier="local_only",
        t_start=day3 + 1000,
        sid="p-d3-priv",
    )

    # 1. Single-day / single-evidence remark -> REJECTED
    m_single = store.save_manual_memory(
        MemoryCurationIn(
            title="One-off remark",
            body="Single remark should never become procedural.",
            kind="preference",
            project="proj-phase5",
            evidence_ids=[ev_d1_a],
        )
    )
    # 2. Same calendar day with 3 evidences -> REJECTED (< 2 distinct days)
    m_same_day = store.save_manual_memory(
        MemoryCurationIn(
            title="Same-day burst preference",
            body="Three messages on the same day are not cross-day proof.",
            kind="preference",
            project="proj-phase5",
            evidence_ids=[ev_d1_a, ev_d1_b, ev_d1_c],
        )
    )
    # 3. Two distinct days but only 2 evidences -> REJECTED (< 3 distinct evidence IDs)
    m_two_evs = store.save_manual_memory(
        MemoryCurationIn(
            title="Two-evidence preference",
            body="Two evidences across two days still below 3-evidence threshold.",
            kind="workflow",
            project="proj-phase5",
            evidence_ids=[ev_d1_a, ev_d2_a],
        )
    )
    # 4. Plain fact even with 3 evidences across 3 days -> REJECTED by kind gate
    m_fact = store.save_manual_memory(
        MemoryCurationIn(
            title="Build server IP fact",
            body="Plain fact is not a procedural rule.",
            kind="fact",
            project="proj-phase5",
            evidence_ids=[ev_d1_a, ev_d2_a, ev_d3_a],
        )
    )
    # 5. local_only evidence mixed in -> STRICTLY BLOCKED (403)
    m_priv_mixed = store.save_manual_memory(
        MemoryCurationIn(
            title="Mixed private workflow",
            body="Contains local_only evidence so promotion must fail closed.",
            kind="workflow",
            project="proj-phase5",
            evidence_ids=[ev_d1_a, ev_d2_a, ev_d3_priv],
        ),
        allow_local_only=True,
    )
    # 6. Qualified multi-day (>=2 days) & multi-evidence (>=3 distinct IDs) shareable workflow
    m_qualified = store.save_manual_memory(
        MemoryCurationIn(
            title="Run lint and pytest before every commit",
            body="Always run ruff check and pytest before committing changes.",
            kind="workflow",
            project=None,
            scope="global",
            evidence_ids=[ev_d1_a, ev_d1_b, ev_d2_a],
        )
    )

    cands = store.detect_procedural_candidates()
    cand_ids = [c["memory_id"] for c in cands]
    assert cand_ids == [m_qualified["id"]]
    assert cands[0]["distinct_days"] == 2
    assert cands[0]["distinct_evidence_count"] == 3

    for bad_id in (m_single["id"], m_same_day["id"], m_two_evs["id"], m_fact["id"]):
        with pytest.raises(HubStoreError) as exc:
            store.promote_procedural_memory(bad_id, promote=True)
        assert exc.value.status == 400

    with pytest.raises(HubStoreError) as exc_priv:
        store.promote_procedural_memory(m_priv_mixed["id"], promote=True)
    assert exc_priv.value.status == 403

    # Dry-run checks eligibility without mutating
    dry_prom = store.promote_procedural_memory(m_qualified["id"], promote=True, dry_run=True)
    assert dry_prom["ok"] is True
    assert dry_prom["action"] == "eligible"
    assert {m["id"]: m for m in store.list_memories(agent=True)}[m_qualified["id"]]["procedural"] is False

    # Promote qualified workflow
    prom = store.promote_procedural_memory(m_qualified["id"], promote=True, dry_run=False)
    assert prom["ok"] is True
    assert prom["action"] == "promoted"
    assert prom["memory"]["procedural"] is True

    # Verify SessionStart hot memory index surfaces Procedural Rules prominently, <=200 lines & cache-stable
    hot1 = store.render_hot_memory_index(agent=True, include_dream_hint=False)
    hot2 = store.render_hot_memory_index(agent=True, include_dream_hint=False)
    assert hot1 == hot2
    assert len(hot1.splitlines()) <= MEMORY_INDEX_MAX_LINES
    assert "## Procedural Rules" in hot1
    assert "Run lint and pytest before every commit" in hot1
    assert "Mixed private workflow" not in hot1
    assert hot1.index("## Procedural Rules") < hot1.index("## Durable Memories")

    # Verify get_context_pack surfaces Procedural Rules in Zone 1 stable prefix & preserves Prompt-Cache stability
    pack1 = store.get_context_pack(query="testing strategy", project="proj-phase5", agent=True)
    pack2 = store.get_context_pack(query="completely different query", project="proj-phase5", agent=True)
    assert "## Procedural Rules" in pack1["stable_prefix_markdown"]
    assert "Run lint and pytest before every commit" in pack1["stable_prefix_markdown"]
    assert pack1["stable_prefix_markdown"] == pack2["stable_prefix_markdown"]
    assert any(p["id"] == m_qualified["id"] for p in pack1["procedural_memories"])

    # Promoted procedural rules resist passive 30-day unused decay
    old_ts = now_ms() - 45 * DAY_MS
    with store._tx(True) as conn:
        conn.execute(
            "UPDATE memories SET created_at=?, updated_at=?, last_used_at=NULL, usage_count=0, manual_edited=0 WHERE id=?",
            (old_ts, old_ts, m_qualified["id"]),
        )
    assert m_qualified["id"] not in [d["id"] for d in store.decay_unused_memories(max_unused_days=30)]

    # Retroactive privacy downgrade on any backing evidence MUST fail closed & revoke procedural flag
    store.update_raw_privacy(ev_d2_a, "local_only")
    m_after_rev = {m["id"]: m for m in store.list_memories(agent=False)}[m_qualified["id"]]
    assert m_after_rev["privacy_tier"] == "local_only"
    assert m_after_rev["procedural"] is False
    assert "Run lint and pytest before every commit" not in store.render_hot_memory_index(
        agent=True, include_dream_hint=False
    )

    # Restoring evidence privacy + re-promoting + reverting procedural_promoted diff demotes cleanly
    store.update_raw_privacy(ev_d2_a, "shareable")
    prom2 = store.promote_procedural_memory(m_qualified["id"], promote=True)
    assert prom2["memory"]["procedural"] is True
    proc_diff = prom2["dream_diffs"][0]
    rev_proc = store.revert_dream_diff(proc_diff["id"])
    assert rev_proc["action_taken"] == "demoted_procedural_memory"
    assert {m["id"]: m for m in store.list_memories(agent=True)}[m_qualified["id"]]["procedural"] is False


def test_conflict_detection_for_contradicting_memories_and_decisions(tmp_path: Path) -> None:
    store = HubStore(tmp_path)
    ev1 = _seed_raw(store, text="Always enable strict type checking for backend modules", sid="cf-1")
    ev2 = _seed_raw(store, text="Disable strict type checking for backend modules", sid="cf-2")
    ev3 = _seed_raw(store, text="Prefer SQLite WAL storage engine for local hub", sid="cf-3")
    ev_priv = _seed_raw(store, text="Never enable strict type checking locally", privacy_tier="local_only", sid="cf-4")

    m_pos = store.save_manual_memory(
        MemoryCurationIn(
            title="Backend strict type checking",
            body="Always enable strict type checking for backend modules.",
            kind="preference",
            project="proj-phase5",
            evidence_ids=[ev1],
        )
    )
    m_neg = store.save_manual_memory(
        MemoryCurationIn(
            title="Skip backend strict type checking",
            body="Never enable strict type checking for backend modules.",
            kind="preference",
            project="proj-phase5",
            evidence_ids=[ev2],
        )
    )
    m_dec_conflict = store.save_manual_memory(
        MemoryCurationIn(
            title="SQLite WAL storage engine",
            body="Avoid SQLite WAL storage engine for local hub.",
            kind="preference",
            project="proj-phase5",
            evidence_ids=[ev3],
        )
    )
    store.save_manual_memory(
        MemoryCurationIn(
            title="Private conflict test",
            body="Never enable strict type checking for backend modules.",
            kind="preference",
            project="proj-phase5",
            evidence_ids=[ev_priv],
        ),
        allow_local_only=True,
    )
    store.commit_curation_batch(
        CurationBatchIn(
            curator_agent="test",
            decisions=[
                DecisionCurationIn(
                    project="proj-phase5",
                    topic="SQLite WAL storage engine",
                    statement="Always use SQLite WAL storage engine for local hub.",
                    evidence_ids=[ev3],
                )
            ],
        )
    )

    conflicts = store.detect_conflict_candidates(agent=True)
    mem_pairs = {(c["item_a"]["id"], c["item_b"]["id"]) for c in conflicts if c["kind"] == "memory_vs_memory"}
    assert (m_pos["id"], m_neg["id"]) in mem_pairs or (m_neg["id"], m_pos["id"]) in mem_pairs
    assert any(
        c["kind"] == "memory_vs_decision" and c["item_a"]["id"] == m_dec_conflict["id"]
        for c in conflicts
    )
    # local_only memory never surfaces in agent conflict diagnostics
    assert all("Private conflict test" not in (c["item_a"]["title"], c["item_b"]["title"]) for c in conflicts)


def test_conflict_detection_ignores_generic_shared_tokens_while_catching_real_contradictions(tmp_path: Path) -> None:
    store = HubStore(tmp_path)
    ev1 = _seed_raw(store, text="空间检索工具使用高精度坐标索引", sid="cf-gen-1")
    ev2 = _seed_raw(store, text="记忆整理任务按批处理避免频繁写入", sid="cf-gen-2")
    ev3 = _seed_raw(store, text="推送前必须执行静态检查与单元测试", sid="cf-real-1")
    ev4 = _seed_raw(store, text="推送前禁止执行静态检查与单元测试", sid="cf-real-2")

    # Unrelated memory & decision sharing only generic tokens ("agent", "策略", "记忆") -> MUST NOT trigger
    m_unrelated = store.save_manual_memory(
        MemoryCurationIn(
            title="空间索引 Agent 检索策略",
            body="总是优先使用高精度坐标网格索引提升空间查询准确率。",
            kind="preference",
            project="proj-phase5",
            evidence_ids=[ev1],
        )
    )
    store.commit_curation_batch(
        CurationBatchIn(
            curator_agent="test",
            decisions=[
                DecisionCurationIn(
                    project="proj-phase5",
                    topic="curation_paradigm",
                    statement="Agent 记忆策略避免每条普通日志都触发在线模型整理。",
                    evidence_ids=[ev2],
                )
            ],
        )
    )

    assert store.detect_conflict_candidates(agent=True) == []

    # Genuine contradiction on specific domain topic -> MUST still trigger
    m_pos = store.save_manual_memory(
        MemoryCurationIn(
            title="提交前静态检查与单元测试规范",
            body="推送代码前必须运行静态检查与单元测试套件。",
            kind="workflow",
            project="proj-phase5",
            evidence_ids=[ev3],
        )
    )
    m_neg = store.save_manual_memory(
        MemoryCurationIn(
            title="跳过静态检查与单元测试规范",
            body="推送代码前禁止运行静态检查与单元测试套件。",
            kind="workflow",
            project="proj-phase5",
            evidence_ids=[ev4],
        )
    )

    conflicts = store.detect_conflict_candidates(agent=True)
    assert len(conflicts) == 1
    pair = {conflicts[0]["item_a"]["id"], conflicts[0]["item_b"]["id"]}
    assert pair == {m_pos["id"], m_neg["id"]}
    assert m_unrelated["id"] not in pair


def test_workbench_and_hub_lifecycle_apis_extend_promote_mcp_and_security_guards(tmp_path: Path) -> None:
    store = HubStore(tmp_path)
    now = now_ms()
    day1 = now - 3 * DAY_MS
    day2 = now - 2 * DAY_MS

    ev_soon = _seed_raw(store, text="Expiring soon note", sid="api-1")
    ev_exp = _seed_raw(store, text="Already expired note", sid="api-2")
    ev_p1 = _seed_raw(store, text="Use concise Chinese changelog entries", t_start=day1, sid="api-p1")
    ev_p2 = _seed_raw(store, text="Keep changelog entries short and direct", t_start=day1 + 10_000, sid="api-p2")
    ev_p3 = _seed_raw(store, text="Day 2 confirm concise Chinese changelog style", t_start=day2, sid="api-p3")
    ev_priv = _seed_raw(store, text="Private rule", privacy_tier="local_only", t_start=day2 + 10_000, sid="api-priv")

    m_soon = store.save_manual_memory(
        MemoryCurationIn(
            title="Expiring release checklist",
            body="Check wheel build before release.",
            kind="commitment",
            project="proj-phase5",
            scope="ephemeral",
            expires_at=now + 2 * DAY_MS,
            evidence_ids=[ev_soon],
        )
    )
    m_exp = store.save_manual_memory(
        MemoryCurationIn(
            title="Expired rollout note",
            body="Rollout window ended.",
            kind="fact",
            project="proj-phase5",
            scope="ephemeral",
            expires_at=now - 60_000,
            evidence_ids=[ev_exp],
        )
    )
    m_proc = store.save_manual_memory(
        MemoryCurationIn(
            title="Concise Chinese changelog style",
            body="Always keep changelog summaries concise and plain Chinese.",
            kind="preference",
            project=None,
            scope="global",
            evidence_ids=[ev_p1, ev_p2, ev_p3],
        )
    )
    m_single = store.save_manual_memory(
        MemoryCurationIn(
            title="Single evidence preference",
            body="Should fail multi-evidence gate.",
            kind="preference",
            project=None,
            scope="global",
            evidence_ids=[ev_p1],
        )
    )
    m_priv = store.save_manual_memory(
        MemoryCurationIn(
            title="Private local preference",
            body="Should fail privacy gate with 403.",
            kind="preference",
            project=None,
            scope="global",
            evidence_ids=[ev_p1, ev_p2, ev_priv],
        ),
        allow_local_only=True,
    )

    wb_client = TestClient(create_workbench_app(tmp_path))

    # 1. GET /api/v1/dream/lifecycle returns clean observability snapshot
    r_lc = wb_client.get("/api/v1/dream/lifecycle")
    assert r_lc.status_code == 200
    body = r_lc.json()
    assert m_soon["id"] in {x["id"] for x in body["expiring_soon"]}
    assert m_exp["id"] in {x["id"] for x in body["expired_recent"]}
    assert m_proc["id"] in {x["memory_id"] for x in body["procedural_candidates"]}
    assert body["procedural_active"] == []

    # 2. POST /api/v1/dream/lifecycle/sweep transitions overdue TTL cleanly
    r_sw = wb_client.post("/api/v1/dream/lifecycle/sweep", json={"dry_run": False})
    assert r_sw.status_code == 200
    assert m_exp["id"] in r_sw.json()["ttl_expired_ids"]

    # 3. POST /api/v1/dream/lifecycle/extend extends expiring-soon TTL & restores expired memory
    old_exp = m_soon["expires_at"]
    r_ext = wb_client.post(
        "/api/v1/dream/lifecycle/extend",
        json={"memory_id": m_soon["id"], "extend_days": 7, "restore": True},
    )
    assert r_ext.status_code == 200
    assert r_ext.json()["memory"]["expires_at"] >= old_exp + 7 * DAY_MS - 1_000

    r_clear = wb_client.post(
        "/api/v1/dream/lifecycle/extend",
        json={"memory_id": m_soon["id"], "clear_ttl": True, "restore": True},
    )
    assert r_clear.status_code == 200
    assert r_clear.json()["memory"]["expires_at"] is None
    assert r_clear.json()["memory"]["scope"] == "project"

    r_rest = wb_client.post(
        "/api/v1/dream/lifecycle/extend",
        json={"memory_id": m_exp["id"], "restore": True},
    )
    assert r_rest.status_code == 200
    assert r_rest.json()["restored"] is True
    assert r_rest.json()["memory"]["decayed"] is False
    assert r_rest.json()["memory"]["expires_at"] is None
    assert m_exp["id"] in {m["id"] for m in store.list_memories(agent=True)}

    # 4. POST /api/v1/dream/lifecycle/promote enforces multi-evidence & privacy gates
    assert (
        wb_client.post(
            "/api/v1/dream/lifecycle/promote",
            json={"memory_id": m_single["id"], "promote": True},
        ).status_code
        == 400
    )
    assert (
        wb_client.post(
            "/api/v1/dream/lifecycle/promote",
            json={"memory_id": m_priv["id"], "promote": True},
        ).status_code
        == 403
    )

    r_prom = wb_client.post(
        "/api/v1/dream/lifecycle/promote",
        json={"memory_id": m_proc["id"], "promote": True},
    )
    assert r_prom.status_code == 200
    assert r_prom.json()["action"] == "promoted"
    assert m_proc["id"] in {p["memory_id"] for p in r_prom.json()["lifecycle"]["procedural_active"]}

    r_dem = wb_client.post(
        "/api/v1/dream/lifecycle/promote",
        json={"memory_id": m_proc["id"], "promote": False},
    )
    assert r_dem.status_code == 200
    assert r_dem.json()["action"] == "demoted"
    assert r_dem.json()["lifecycle"]["procedural_active"] == []

    # 5. Security guards: cross-origin, Origin: null, extension origin & DNS rebinding MUST be 403
    ext_origin = "chrome-extension://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    for bad_origin in ("https://evil.example", "null", ext_origin):
        assert wb_client.get("/api/v1/dream/lifecycle", headers={"Origin": bad_origin}).status_code == 403
        assert (
            wb_client.post(
                "/api/v1/dream/lifecycle/extend",
                json={"memory_id": m_soon["id"], "extend_days": 7},
                headers={"Origin": bad_origin},
            ).status_code
            == 403
        )
        assert (
            wb_client.post(
                "/api/v1/dream/lifecycle/promote",
                json={"memory_id": m_proc["id"], "promote": True},
                headers={"Origin": bad_origin},
            ).status_code
            == 403
        )
    assert wb_client.get("/api/v1/dream/lifecycle", headers={"Host": "evil.example:8765"}).status_code == 403
    assert wb_client.get("/api/v1/dream/lifecycle", headers={"Origin": "http://127.0.0.1:8765"}).status_code == 200

    # 6. Hub API parity (owner bearer auth required; agent token rejected with 403)
    hub_app = create_app(tmp_path, allow_loopback_owner=False)
    tok = hub_app.state.owner_token
    agent_tok = hub_app.state.agent_token
    hub_client = TestClient(hub_app)
    assert hub_client.get("/api/v1/dream/lifecycle").status_code == 401
    assert hub_client.get("/api/v1/dream/lifecycle", headers={"Authorization": f"Bearer {agent_tok}"}).status_code == 403
    r_hub = hub_client.get("/api/v1/dream/lifecycle", headers={"Authorization": f"Bearer {tok}"})
    assert r_hub.status_code == 200
    assert m_proc["id"] in {c["memory_id"] for c in r_hub.json()["procedural_candidates"]}

    # 7. MCP compact consolidate_memory lifecycle & promote_procedural actions
    mcp = build_mcp_server(store, profile="compact")

    async def _run_mcp() -> None:
        _, lc_out = await mcp.call_tool("consolidate_memory", {"action": "lifecycle"})
        assert m_proc["id"] in {c["memory_id"] for c in lc_out["lifecycle"]["procedural_candidates"]}
        _, pr_out = await mcp.call_tool(
            "consolidate_memory", {"action": "promote_procedural", "memory_id": m_proc["id"]}
        )
        assert pr_out["ok"] is True
        assert pr_out["memory"]["procedural"] is True

    asyncio.run(_run_mcp())
