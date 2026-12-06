"""Tests for REC-184: single-session cwd transitions, session-aware episode backfill, and wiki_v6 cold-start gate."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from context_collectors.ai_chat import AIChatCollector, AIChatPaths
from context_collectors.ai_chat.parsers import parse_claude_code_records
from context_collectors.runtime import DirectHubSink, HubCheckpointStore, run_collector
from context_eval.raw_audit import audit_raw_data
from context_hub.models import Privacy, Provenance, RawEventIn
from context_hub.store import EPISODE_GAP_MS, HubStore
from context_hub.wiki_v6 import run_stage1_prescreen


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )


def _make_14_turn_claude_session() -> list[dict[str, Any]]:
    """Build the exact 14-message 6-minute Claude Code session with /workspace -> /workspace/letta-code transitions."""
    turns: list[tuple[str, str, str, str]] = [
        ("user", "2026-12-06T10:00:00Z", "/workspace", "I am Alex and I prefer concise pytest commands."),
        ("assistant", "2026-12-06T10:00:20Z", "/workspace", "Understood, I will keep pytest invocations concise."),
        ("user", "2026-12-06T10:01:00Z", "/workspace", "Also never use mocked DBs when real SQLite is easy."),
        ("assistant", "2026-12-06T10:01:25Z", "/workspace", "Noted: prefer real SQLite in tests."),
        ("user", "2026-12-06T10:02:00Z", "/workspace/letta-code", "Now inspect the parser in letta-code."),
        ("assistant", "2026-12-06T10:02:30Z", "/workspace/letta-code", "Reading src/parser.py in letta-code."),
        ("user", "2026-12-06T10:03:00Z", "/workspace/letta-code", "Fix the episode boundary split bug."),
        ("assistant", "2026-12-06T10:03:40Z", "/workspace/letta-code", "Updating session-aware episode assignment."),
        ("user", "2026-12-06T10:04:10Z", "/workspace/letta-code", "Run pytest on the episode suite."),
        ("assistant", "2026-12-06T10:04:45Z", "/workspace/letta-code", "All 12 tests passed."),
        ("user", "2026-12-06T10:05:00Z", "/workspace", "Double check git status from root."),
        ("assistant", "2026-12-06T10:05:20Z", "/workspace", "Working tree shows two clean changes."),
        ("user", "2026-12-06T10:05:40Z", "/workspace/letta-code", "Great, summarize the fix."),
        ("assistant", "2026-12-06T10:06:00Z", "/workspace/letta-code", "Session turns now stay unified under letta-code."),
    ]
    rows: list[dict[str, Any]] = []
    prev_uid: str | None = None
    for idx, (role, ts, cwd, text) in enumerate(turns, 1):
        uid = f"msg-{idx:02d}"
        row: dict[str, Any] = {
            "type": role,
            "uuid": uid,
            "sessionId": "claude-letta-session-01",
            "cwd": cwd,
            "timestamp": ts,
            "message": {"role": role, "content": text},
        }
        if prev_uid:
            row["parentUuid"] = prev_uid
        rows.append(row)
        prev_uid = uid
    return rows


def test_rec184_14_turn_claude_session_unified_episode_and_wiki_prescreen(tmp_path: Path) -> None:
    """REC-184 E2E Repro: 14-message 6-min session yields 1 Episode, retains project on early prefs, qualifies in wiki_v6."""
    hub_dir = tmp_path / "hub"
    claude_dir = tmp_path / "claude_projects"
    session_file = claude_dir / "workspace" / "claude-letta-session-01.jsonl"
    _write_jsonl(session_file, _make_14_turn_claude_session())

    store = HubStore(hub_dir)
    try:
        collector = AIChatCollector(
            paths=AIChatPaths(claude_projects=claude_dir, enabled_providers={"claude"})
        )
        report = run_collector(
            collector,
            sink=DirectHubSink(store),
            checkpoints=HubCheckpointStore(store),
        )
        assert report.created == 14
        assert report.errors == []

        with sqlite3.connect(str(hub_dir / "hub.sqlite3")) as conn:
            conn.row_factory = sqlite3.Row
            episodes = conn.execute("SELECT id, project, t_start, t_end FROM episodes").fetchall()
            assert len(episodes) == 1, f"Expected 1 unified episode, got {len(episodes)}"
            assert episodes[0]["project"] == "letta-code"

            raw_rows = conn.execute(
                "SELECT id, project, body_text, episode_id FROM raw_events WHERE deleted = 0 ORDER BY t_start ASC"
            ).fetchall()
            assert len(raw_rows) == 14
            assert {r["episode_id"] for r in raw_rows} == {episodes[0]["id"]}
            # Earlier preference turns authored from /workspace MUST carry project="letta-code"
            assert all(r["project"] == "letta-code" for r in raw_rows)
            assert "prefer concise pytest" in raw_rows[0]["body_text"]

            # Verify event_anchors also carry project:letta-code for the earliest turn
            early_anchors = {
                a[0]
                for a in conn.execute(
                    "SELECT anchor FROM event_anchors WHERE event_id = ?", (raw_rows[0]["id"],)
                ).fetchall()
            }
            assert "project:letta-code" in early_anchors

        # wiki_v6 Stage-1 pre-screener must qualify letta-code in a single-session cold-start DB
        s1 = run_stage1_prescreen(hub_dir / "hub.sqlite3", as_of_date="2026-12-06")
        gate = s1["project_membership_gate"]
        assert [p["project"] for p in gate["qualified_projects"]] == ["letta-code"]
        assert gate["auto_rejected_noise_slugs"] == 0
        assert gate["cold_start_mode"] is True
        assert gate["effective_min_work_days"] == 1

        audit = audit_raw_data(hub_dir, probe_query="letta-code")
        failed = [c.name for c in audit.checks if not c.passed]
        assert audit.ready_for_curation is True, f"Audit gates failed: {failed}"
    finally:
        store.close()


def test_claude_session_project_propagation_preserves_distinct_concrete_projects(
    tmp_path: Path,
) -> None:
    """Session propagation fills generic-root turns without overwriting turns with another concrete project."""
    path = tmp_path / "sess-mixed.jsonl"
    pass1 = [
        (
            1,
            {
                "type": "user",
                "uuid": "u1",
                "sessionId": "s-mixed",
                "cwd": "/workspace",
                "timestamp": "2026-12-06T11:00:00Z",
                "message": {"role": "user", "content": "Start session in root"},
            },
        ),
        (
            2,
            {
                "type": "user",
                "uuid": "u2",
                "sessionId": "s-mixed",
                "cwd": "/workspace/letta-code",
                "timestamp": "2026-12-06T11:01:00Z",
                "message": {"role": "user", "content": "Work on letta-code"},
            },
        ),
        (
            3,
            {
                "type": "assistant",
                "uuid": "a2",
                "sessionId": "s-mixed",
                "cwd": "/workspace/letta-code",
                "timestamp": "2026-12-06T11:01:30Z",
                "message": {"role": "assistant", "content": "Editing letta-code"},
            },
        ),
        (
            4,
            {
                "type": "user",
                "uuid": "u3",
                "sessionId": "s-mixed",
                "cwd": "/workspace/sibling-tool",
                "timestamp": "2026-12-06T11:02:00Z",
                "message": {"role": "user", "content": "Check sibling-tool helper"},
            },
        ),
    ]
    events1, state1 = parse_claude_code_records(pass1, path=path)
    assert [e.project for e in events1] == ["letta-code", "letta-code", "letta-code", "sibling-tool"]
    assert events1[0].context.get("project_propagated_from_session") is True
    assert events1[3].context.get("project_propagated_from_session") is None

    # Incremental Pass 2 returning to generic root `/` inherits session's dominant project from state
    pass2 = [
        (
            5,
            {
                "type": "user",
                "uuid": "u4",
                "sessionId": "s-mixed",
                "cwd": "/",
                "timestamp": "2026-12-06T11:03:00Z",
                "message": {"role": "user", "content": "Wrap up from root"},
            },
        )
    ]
    events2, _ = parse_claude_code_records(pass2, path=path, state=state1)
    assert len(events2) == 1
    assert events2[0].project == "letta-code"
    assert events2[0].context.get("project_propagated_from_session") is True


def test_hubstore_session_aware_episode_merging_and_project_backfill(tmp_path: Path) -> None:
    """HubStore merges same-session None <-> concrete project transitions and isolates distinct sessions."""
    store = HubStore(tmp_path / "hub")
    base_ts = 1796551200000  # 2026-12-06T10:00:00Z
    try:
        # 1. Session A starts with project=None (no device_id -> isolates session logic from device fallback)
        r1 = store.ingest_event(
            RawEventIn(
                source="ai_chat",
                kind="chat_turn",
                t_start=base_ts,
                actor="self",
                project=None,
                content={"title": "pref", "text": "I prefer strict typing and concise diffs."},
                context={"session_id": "sess-a", "provider": "claude"},
                provenance=Provenance(connector="chat-history/claude", source_id="sess-a:1"),
                privacy=Privacy(tier="shareable"),
            ),
            write_l0=False,
        )
        r2 = store.ingest_event(
            RawEventIn(
                source="ai_chat",
                kind="chat_turn",
                t_start=base_ts + 30_000,
                actor="claude",
                project=None,
                content={"title": "ack", "text": "Understood."},
                context={"session_id": "sess-a", "provider": "claude"},
                provenance=Provenance(connector="chat-history/claude", source_id="sess-a:2"),
                privacy=Privacy(tier="shareable"),
            ),
            write_l0=False,
        )
        assert r1["episode_id"] == r2["episode_id"]

        # 2. Unrelated Session B also starts with project=None 1 minute later -> MUST NOT collide with Session A
        rb = store.ingest_event(
            RawEventIn(
                source="ai_chat",
                kind="chat_turn",
                t_start=base_ts + 60_000,
                actor="self",
                project=None,
                content={"title": "other", "text": "Unrelated scratch question"},
                context={"session_id": "sess-b", "provider": "claude"},
                provenance=Provenance(connector="chat-history/claude", source_id="sess-b:1"),
                privacy=Privacy(tier="shareable"),
            ),
            write_l0=False,
        )
        assert rb["episode_id"] != r1["episode_id"]

        # 3. Session A transitions to concrete project="letta-code" -> stays in r1's episode & backfills r1/r2
        r3 = store.ingest_event(
            RawEventIn(
                source="ai_chat",
                kind="chat_turn",
                t_start=base_ts + 120_000,
                actor="self",
                project="letta-code",
                content={"title": "code", "text": "Refactor parser in letta-code"},
                context={"session_id": "sess-a", "provider": "claude"},
                provenance=Provenance(connector="chat-history/claude", source_id="sess-a:3"),
                privacy=Privacy(tier="shareable"),
            ),
            write_l0=False,
        )
        assert r3["episode_id"] == r1["episode_id"]

        # 4. Session A returns to project=None -> stays in same episode & inherits "letta-code"
        r4 = store.ingest_event(
            RawEventIn(
                source="ai_chat",
                kind="chat_turn",
                t_start=base_ts + 180_000,
                actor="self",
                project=None,
                content={"title": "root-check", "text": "Check root status"},
                context={"session_id": "sess-a", "provider": "claude"},
                provenance=Provenance(connector="chat-history/claude", source_id="sess-a:4"),
                privacy=Privacy(tier="shareable"),
            ),
            write_l0=False,
        )
        assert r4["episode_id"] == r1["episode_id"]
        assert r4["event"]["project"] == "letta-code"

        # 5. Session A briefly references another concrete project -> unified episode, concrete project NOT overwritten
        r5 = store.ingest_event(
            RawEventIn(
                source="ai_chat",
                kind="chat_turn",
                t_start=base_ts + 240_000,
                actor="self",
                project="helper-cli",
                content={"title": "helper", "text": "Inspect helper-cli config"},
                context={"session_id": "sess-a", "provider": "claude"},
                provenance=Provenance(connector="chat-history/claude", source_id="sess-a:5"),
                privacy=Privacy(tier="shareable"),
            ),
            write_l0=False,
        )
        assert r5["episode_id"] == r1["episode_id"]
        assert r5["event"]["project"] == "helper-cli"

        # 6. Same session_id after > EPISODE_GAP_MS starts a new episode cleanly
        r6 = store.ingest_event(
            RawEventIn(
                source="ai_chat",
                kind="chat_turn",
                t_start=base_ts + 240_000 + EPISODE_GAP_MS + 60_000,
                actor="self",
                project="letta-code",
                content={"title": "later", "text": "Resume much later"},
                context={"session_id": "sess-a", "provider": "claude"},
                provenance=Provenance(connector="chat-history/claude", source_id="sess-a:6"),
                privacy=Privacy(tier="shareable"),
            ),
            write_l0=False,
        )
        assert r6["episode_id"] != r1["episode_id"]

        # Verify persisted DB state: r1, r2, r3, r4 promoted; r5 kept helper-cli; Session B untouched (NULL)
        assert store.get_raw(r1["event"]["id"])["project"] == "letta-code"
        assert store.get_raw(r2["event"]["id"])["project"] == "letta-code"
        assert store.get_raw(r3["event"]["id"])["project"] == "letta-code"
        assert store.get_raw(r4["event"]["id"])["project"] == "letta-code"
        assert store.get_raw(r5["event"]["id"])["project"] == "helper-cli"
        assert store.get_raw(rb["event"]["id"])["project"] is None

        with sqlite3.connect(str(tmp_path / "hub" / "hub.sqlite3")) as conn:
            ep_a_proj = conn.execute(
                "SELECT project FROM episodes WHERE id = ?", (r1["episode_id"],)
            ).fetchone()[0]
            ep_b_proj = conn.execute(
                "SELECT project FROM episodes WHERE id = ?", (rb["episode_id"],)
            ).fetchone()[0]
            assert ep_a_proj == "letta-code"
            assert ep_b_proj is None
    finally:
        store.close()


def _create_raw_events_db(db_path: Path, rows: list[tuple[Any, ...]]) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE raw_events (
            id TEXT PRIMARY KEY,
            source TEXT NOT NULL,
            actor TEXT,
            project TEXT,
            kind TEXT NOT NULL,
            privacy_tier TEXT NOT NULL,
            t_start INTEGER NOT NULL,
            title TEXT,
            body_text TEXT,
            event_json TEXT,
            deleted INTEGER DEFAULT 0
        )
        """
    )
    conn.executemany("INSERT INTO raw_events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
    conn.commit()
    conn.close()


def test_wiki_v6_prescreen_cold_start_and_large_corpus_noise_filtering(tmp_path: Path) -> None:
    """Cold-start qualifies genuine single-day projects; large multi-project DB strictly rejects noise slugs."""
    day_ms = 86_400_000
    t_day1 = 1796090400000  # 2026-12-01 UTC+8

    # A. Cold-start single-day DB: real project (2 human turns + 6 assistant/tool turns = 8 ai_chat events)
    #    plus 1-turn noise slug + GitHub star noise slug
    cold_db = tmp_path / "cold.sqlite3"
    cold_rows: list[tuple[Any, ...]] = [
        ("ev_c1", "ai_chat", "self", "letta-code", "chat_turn", "shareable", t_day1, "u1", "Fix parser", "{}", 0),
        ("ev_c2", "ai_chat", "claude", "letta-code", "chat_turn", "shareable", t_day1 + 1000, "a1", "[tool_call: Bash] pytest", "{}", 0),
        ("ev_c3", "ai_chat", "claude", "letta-code", "chat_turn", "shareable", t_day1 + 2000, "t1", "[tool_result: Bash] FAILED", "{}", 0),
        ("ev_c4", "ai_chat", "claude", "letta-code", "chat_turn", "shareable", t_day1 + 3000, "a2", "Patching parser", "{}", 0),
        ("ev_c5", "ai_chat", "self", "letta-code", "chat_turn", "shareable", t_day1 + 4000, "u2", "Re-run suite", "{}", 0),
        ("ev_c6", "ai_chat", "claude", "letta-code", "chat_turn", "shareable", t_day1 + 5000, "a3", "[tool_call: Bash] pytest", "{}", 0),
        ("ev_c7", "ai_chat", "claude", "letta-code", "chat_turn", "shareable", t_day1 + 6000, "t2", "[tool_result: Bash] passed", "{}", 0),
        # 1-turn accidental noise slug
        ("ev_n1", "ai_chat", "self", "one-turn-noise", "chat_turn", "shareable", t_day1 + 7000, "n", "what is this", "{}", 0),
        # GitHub star noise
        ("ev_s1", "dev.github", "owner", "starred-noise", "github_star", "shareable", t_day1 + 8000, "Starred org/repo", "starred", '{"kind": "github_star"}', 0),
    ]
    _create_raw_events_db(cold_db, cold_rows)

    cold_res = run_stage1_prescreen(cold_db, as_of_date="2026-12-01")
    cold_gate = cold_res["project_membership_gate"]
    assert [p["project"] for p in cold_gate["qualified_projects"]] == ["letta-code"]
    assert cold_gate["auto_rejected_noise_slugs"] == 2
    assert cold_gate["cold_start_mode"] is True

    # Opt-out flag restores strict multi-day requirement
    strict_cold = run_stage1_prescreen(
        cold_db, as_of_date="2026-12-01", allow_cold_start_single_day=False
    )
    assert strict_cold["project_membership_gate"]["qualified_projects"] == []
    assert strict_cold["project_membership_gate"]["cold_start_mode"] is False

    # B. Large multi-day multi-project DB: strict multi-day gate rejects single-day noise, low-turn noise,
    #    GitHub star noise, and malformed hex-fragment slugs.
    large_db = tmp_path / "large.sqlite3"
    large_rows: list[tuple[Any, ...]] = []
    idx = 0
    for d in range(4):
        for turn in range(5):
            idx += 1
            large_rows.append(
                (f"ev_a_{idx}", "ai_chat", "self", "alpha-app", "chat_turn", "shareable", t_day1 + d * day_ms + turn * 1000, "t", f"alpha work {d}-{turn}", "{}", 0)
            )
    for d in range(3):
        for turn in range(4):
            idx += 1
            large_rows.append(
                (f"ev_b_{idx}", "ai_chat", "self", "beta-core", "chat_turn", "shareable", t_day1 + d * day_ms + turn * 1000, "t", f"beta work {d}-{turn}", "{}", 0)
            )
    # 1-day noise spike (4 turns on only 1 day -> MUST be rejected in multi-day corpus)
    for turn in range(4):
        idx += 1
        large_rows.append(
            (f"ev_spike_{idx}", "ai_chat", "self", "temp-spike", "chat_turn", "shareable", t_day1 + turn * 1000, "t", f"quick spike {turn}", "{}", 0)
        )
    # 2-day low-turn noise (only 2 turns total -> < 3 turns -> MUST be rejected)
    large_rows.append(("ev_low_1", "ai_chat", "self", "brief-peek", "chat_turn", "shareable", t_day1, "t", "peek 1", "{}", 0))
    large_rows.append(("ev_low_2", "ai_chat", "self", "brief-peek", "chat_turn", "shareable", t_day1 + day_ms, "t", "peek 2", "{}", 0))
    # Hex-fragment slug across 3 days -> MUST be rejected by slug hygiene
    for d in range(3):
        large_rows.append(
            (f"ev_hex_{d}", "ai_chat", "self", "2f56fc3b-0e", "chat_turn", "shareable", t_day1 + d * day_ms, "t", f"hex noise {d}", "{}", 0)
        )
    # GitHub star noise
    large_rows.append(
        ("ev_star_1", "dev.github", "owner", "external-star-repo", "github_star", "shareable", t_day1, "Starred foo/bar", "starred", '{"kind": "github_star"}', 0)
    )
    # Generic dir (tmp) skipped cleanly
    large_rows.append(
        ("ev_tmp_1", "ai_chat", "self", "tmp", "chat_turn", "shareable", t_day1, "t", "temp check", "{}", 0)
    )
    _create_raw_events_db(large_db, large_rows)

    large_res = run_stage1_prescreen(large_db, as_of_date="2026-12-05")
    large_gate = large_res["project_membership_gate"]
    assert [p["project"] for p in large_gate["qualified_projects"]] == ["alpha-app", "beta-core"]
    assert large_gate["auto_rejected_noise_slugs"] == 4
    assert large_gate["cold_start_mode"] is False
    assert large_gate["effective_min_work_days"] == 2
