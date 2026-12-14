"""Regression tests for REC-249: Orca-hosted Antigravity discovery, Codex partial-first-line
checkpointing, space-preserving & skill-ignoring project attribution, fail-closed WAL freshness,
HTML-only clipboard stripping, and beta.8 manifest version lockstep.
"""

from __future__ import annotations

import base64
import json
import os
import re
import sqlite3
import tomllib
from pathlib import Path
from typing import Any

import pytest

from context_collectors.ai_chat import AIChatCollector, AIChatPaths, discover_default_paths
from context_collectors.ai_chat.parsers import parse_antigravity_records
from context_collectors.clipcontext import ClipContextCollector
from context_collectors.runtime import DirectHubSink, HubCheckpointStore, run_collector
from context_hub.project_resolver import project_from_path
from context_hub.store import HubStore

_REPO_ROOT = Path(__file__).resolve().parents[1]


def _jsonl(obj: dict[str, Any]) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n"


def test_antigravity_discovers_orca_session_roots_dynamically_and_respects_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_home = tmp_path / "home"
    primary_conv = (
        fake_home
        / ".gemini"
        / "antigravity"
        / "brain"
        / "conv-primary"
        / ".system_generated"
        / "logs"
    )
    primary_conv.mkdir(parents=True)
    (primary_conv / "transcript.jsonl").write_text(
        _jsonl(
            {
                "type": "USER_INPUT",
                "step_index": 0,
                "created_at": "2026-12-14T01:00:00Z",
                "content": "Primary brain message",
            }
        ),
        encoding="utf-8",
    )

    orca_sessions = fake_home / "Library" / "Application Support" / "orca" / "agy-sessions"
    orca_conv_1 = (
        orca_sessions / "sess-a" / "brain" / "conv-orca-1" / ".system_generated" / "logs"
    )
    orca_conv_1.mkdir(parents=True)
    (orca_conv_1 / "transcript.jsonl").write_text(
        _jsonl(
            {
                "type": "USER_INPUT",
                "step_index": 0,
                "created_at": "2026-12-14T02:00:00Z",
                "content": "Orca hosted Antigravity message one",
            }
        ),
        encoding="utf-8",
    )

    for env_key in (
        "CONTEXT_ANTIGRAVITY_BRAIN_DIR",
        "CONTEXT_ANTIGRAVITY_EXTRA_BRAIN_DIRS",
        "CONTEXT_ANTIGRAVITY_SESSION_ROOTS",
    ):
        monkeypatch.delenv(env_key, raising=False)

    paths = discover_default_paths(fake_home)
    paths.enabled_providers = {"antigravity"}
    col = AIChatCollector(paths)

    doc = col.doctor()["providers"]["antigravity"]
    assert doc["available"] is True
    assert doc["files"] == 2
    assert doc["total_files"] == 2
    assert any("sess-a" in p for p in doc.get("extra_paths", []))

    store = HubStore(tmp_path / "hub_ag")
    sink = DirectHubSink(store)
    cps = HubCheckpointStore(store)

    rep1 = run_collector(col, sink, cps)
    assert rep1.status == "ok"
    assert rep1.created == 2

    # A brand-new Orca session created while the collector is already running MUST be picked up.
    orca_conv_2 = (
        orca_sessions / "sess-b" / "brain" / "conv-orca-2" / ".system_generated" / "logs"
    )
    orca_conv_2.mkdir(parents=True)
    (orca_conv_2 / "transcript.jsonl").write_text(
        _jsonl(
            {
                "type": "USER_INPUT",
                "step_index": 0,
                "created_at": "2026-12-14T03:00:00Z",
                "content": "Dynamically spawned Orca session turn",
            }
        ),
        encoding="utf-8",
    )

    rep2 = run_collector(col, sink, cps)
    assert rep2.status == "ok"
    assert rep2.created == 1
    assert rep2.sources_unchanged == 2

    # Explicit CONTEXT_ANTIGRAVITY_BRAIN_DIR isolates tests from host Orca sessions.
    isolated_root = tmp_path / "isolated_brain"
    isolated_root.mkdir()
    monkeypatch.setenv("CONTEXT_ANTIGRAVITY_BRAIN_DIR", str(isolated_root))
    iso_paths = discover_default_paths(fake_home)
    assert iso_paths.antigravity_brain == isolated_root
    assert iso_paths.antigravity_session_roots == ()

    # Empty CONTEXT_ANTIGRAVITY_SESSION_ROOTS="" explicitly disables default Orca discovery.
    monkeypatch.delenv("CONTEXT_ANTIGRAVITY_BRAIN_DIR", raising=False)
    monkeypatch.setenv("CONTEXT_ANTIGRAVITY_SESSION_ROOTS", "")
    disabled_paths = discover_default_paths(fake_home)
    assert disabled_paths.antigravity_session_roots == ()

    # Top-level brain symlink is followed, while intermediate `.system_generated/logs` symlink is rejected.
    real_brain = tmp_path / "real_brain"
    good_logs = real_brain / "conv-good" / ".system_generated" / "logs"
    good_logs.mkdir(parents=True)
    (good_logs / "transcript.jsonl").write_text(
        _jsonl({"type": "USER_INPUT", "step_index": 0, "content": "Valid symlinked root"}),
        encoding="utf-8",
    )
    outside_logs = tmp_path / "outside_logs"
    outside_logs.mkdir()
    (outside_logs / "transcript.jsonl").write_text(
        _jsonl({"type": "USER_INPUT", "step_index": 0, "content": "Escaped symlink"}),
        encoding="utf-8",
    )
    bad_sys = real_brain / "conv-bad" / ".system_generated"
    bad_sys.mkdir(parents=True)
    (bad_sys / "logs").symlink_to(outside_logs, target_is_directory=True)
    linked_brain = tmp_path / "linked_brain"
    linked_brain.symlink_to(real_brain, target_is_directory=True)
    sym_col = AIChatCollector(
        AIChatPaths(antigravity_brain=linked_brain, enabled_providers={"antigravity"})
    )
    sym_files = sym_col._list_antigravity_files()
    assert [cid for cid, _ in sym_files] == ["conv-good"]


def test_codex_partial_first_line_does_not_skip_session_meta(tmp_path: Path) -> None:
    codex_dir = tmp_path / "codex_sessions"
    codex_dir.mkdir()
    uid = "12345678-1234-4123-8123-123456789abc"
    rollout = codex_dir / f"rollout-2026-12-14-{uid}.jsonl"

    meta_line = json.dumps(
        {
            "type": "session_meta",
            "payload": {"id": uid, "cwd": str(tmp_path / "alpha-app"), "source": "cli"},
        },
        separators=(",", ":"),
    )
    # Pass 1: concurrent writer has flushed line 1 WITHOUT trailing newline yet.
    rollout.write_text(meta_line, encoding="utf-8")

    col = AIChatCollector(AIChatPaths(codex_sessions=codex_dir, enabled_providers={"codex"}))
    store = HubStore(tmp_path / "hub_codex")
    sink = DirectHubSink(store)
    cps = HubCheckpointStore(store)

    rep1 = run_collector(col, sink, cps)
    assert rep1.status == "ok"
    assert rep1.created == 0
    cp1 = cps.get("ai_chat", f"codex:{rollout}")
    assert cp1 is not None
    assert int(cp1["byte_offset"]) == 0

    # Pass 2: writer finishes newline and appends user + assistant messages.
    with rollout.open("a", encoding="utf-8") as fh:
        fh.write("\n")
        fh.write(
            _jsonl(
                {
                    "type": "event_msg",
                    "timestamp": "2026-12-14T04:00:01Z",
                    "payload": {
                        "type": "item_completed",
                        "thread_id": uid,
                        "item": {
                            "id": "u-1",
                            "type": "UserMessage",
                            "content": [{"type": "text", "text": "Check alpha-app deployment"}],
                        },
                    },
                }
            )
        )
        fh.write(
            _jsonl(
                {
                    "type": "event_msg",
                    "timestamp": "2026-12-14T04:00:05Z",
                    "payload": {
                        "type": "item_completed",
                        "thread_id": uid,
                        "item": {
                            "id": "a-1",
                            "type": "AgentMessage",
                            "content": [{"type": "text", "text": "Deployment verified cleanly."}],
                        },
                    },
                }
            )
        )

    rep2 = run_collector(col, sink, cps)
    assert rep2.status == "ok"
    assert rep2.created == 2
    with sqlite3.connect(store.db_path) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT project, body_text FROM raw_events ORDER BY t_start ASC"
        ).fetchall()
    assert len(rows) == 2
    assert all(r["project"] == "alpha-app" for r in rows)


def test_antigravity_project_attribution_preserves_spaces_ignores_skills_and_backfills(
    tmp_path: Path,
) -> None:
    # Skill, plugin, Linux Orca, bare skill dir, and hub-data paths must never resolve as user projects.
    for ignored in (
        "/Users/demo/.agents/skills/orchestration/SKILL.md",
        "/Users/demo/.gemini/config/plugins/custom-plugin/rules/AGENTS.md",
        "/Users/demo/.gemini/skills",
        "/Users/demo/.claude/skills/helper/SKILL.md",
        "/Users/demo/.codex/skills/reviewer/SKILL.md",
        "/Users/demo/.local/share/context-hub-v2/artifacts/MEMORY.md",
        "/home/demo/.config/orca/agy-sessions/sess-1/brain/conv-1/implementation_plan.md",
    ):
        assert project_from_path(ignored) is None

    records = [
        (
            0,
            {
                "type": "SYSTEM_MESSAGE",
                "step_index": 0,
                "created_at": "2026-12-14T04:09:59Z",
                "content": "Active Workspaces:\n- /Users/demo/Downloads/My Workspace/quantum-engine",
            },
        ),
        (
            1,
            {
                "type": "USER_INPUT",
                "step_index": 1,
                "created_at": "2026-12-14T04:10:00Z",
                "content": "Please inspect the sync pipeline.",
            },
        ),
        (
            2,
            {
                "type": "PLANNER_RESPONSE",
                "step_index": 2,
                "created_at": "2026-12-14T04:10:05Z",
                "content": "Checking workflow instructions first.",
                "tool_calls": [
                    {
                        "name": "read_file",
                        "arguments": {
                            "Path": "/Users/demo/.agents/skills/orchestration/SKILL.md",
                        },
                    }
                ],
            },
        ),
        (
            3,
            {
                "type": "PLANNER_RESPONSE",
                "step_index": 3,
                "created_at": "2026-12-14T04:10:12Z",
                "content": "Updated the sync module.",
                "tool_calls": [
                    {
                        "name": "edit_file",
                        "arguments": {
                            "Path": "/Users/demo/Downloads/My Workspace/quantum-engine/src/sync.py",
                        },
                    }
                ],
            },
        ),
    ]
    events, meta = parse_antigravity_records(
        records,
        conversation_id="conv-spaces-1",
        path=tmp_path / "transcript.jsonl",
    )
    assert len(events) == 3
    assert meta["project"] == "quantum-engine"
    assert all(ev.project == "quantum-engine" for ev in events)
    assert all(ev.context.get("project") == "quantum-engine" for ev in events)
    assert events[0].context.get("cwd") == "/Users/demo/Downloads/My Workspace/quantum-engine/src/sync.py"

    # Noise explicit project arg ("tmp") must be normalized to None rather than bypassing normalization.
    noise_events, noise_meta = parse_antigravity_records(
        [
            (
                1,
                {
                    "type": "USER_INPUT",
                    "step_index": 0,
                    "created_at": "2026-12-14T04:11:00Z",
                    "content": "Quick check",
                },
            )
        ],
        conversation_id="conv-noise",
        path=tmp_path / "noise.jsonl",
        project="tmp",
    )
    assert noise_meta["project"] is None
    assert noise_events[0].project is None

    # Quoted path with spaces inside CommandLine resolves accurately, while CLI flags & mismatched quotes don't fabricate slugs.
    cmd_records = [
        (
            1,
            {
                "type": "PLANNER_RESPONSE",
                "step_index": 0,
                "created_at": "2026-12-14T04:12:00Z",
                "content": 'Checking echo "path="/Users/demo/Work Folder/orbit-service/run --flag "done"',
                "tool_calls": [
                    {
                        "name": "run_command",
                        "arguments": {
                            "CommandLine": 'bash -c "/Users/demo/Work Folder/orbit-service/bin/cli --verbose" && cd "/Users/demo/Work Folder/orbit-service" && pytest -q',
                        },
                    }
                ],
            },
        )
    ]
    cmd_events, cmd_meta = parse_antigravity_records(
        cmd_records,
        conversation_id="conv-spaces-2",
        path=tmp_path / "transcript2.jsonl",
    )
    assert len(cmd_events) == 1
    assert cmd_meta["project"] == "orbit-service"
    assert cmd_events[0].project == "orbit-service"


def test_ai_chat_db_freshness_handles_empty_wal_and_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "opencode.db"
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(
        "CREATE TABLE session (id TEXT PRIMARY KEY, project_id TEXT, directory TEXT, parent_id TEXT)"
    )
    conn.execute(
        "CREATE TABLE message (id TEXT PRIMARY KEY, session_id TEXT, time_created INTEGER, data TEXT)"
    )
    conn.execute(
        "CREATE TABLE part (id TEXT PRIMARY KEY, session_id TEXT, message_id TEXT, time_created INTEGER, data TEXT)"
    )
    conn.execute(
        "INSERT INTO session VALUES ('s1', 'p1', ?, NULL)",
        (str(tmp_path / "delta-proj"),),
    )
    conn.execute(
        "INSERT INTO message VALUES ('m1', 's1', 1734148800000, ?)",
        (json.dumps({"role": "user", "time": {"created": 1734148800000}}),),
    )
    conn.execute(
        "INSERT INTO part VALUES ('pt1', 's1', 'm1', 1734148800000, ?)",
        (json.dumps({"type": "text", "text": "Initial opencode question"}),),
    )
    conn.commit()
    conn.close()

    # Create a 0-byte -wal file to verify empty WAL does not bust freshness.
    wal_path = Path(f"{db_path}-wal")
    wal_path.write_bytes(b"")

    col = AIChatCollector(AIChatPaths(opencode_db=db_path, enabled_providers={"opencode"}))
    store = HubStore(tmp_path / "hub_oc")
    sink = DirectHubSink(store)
    cps = HubCheckpointStore(store)

    rep1 = run_collector(col, sink, cps)
    assert rep1.status == "ok"
    assert rep1.created == 1

    rep2 = run_collector(col, sink, cps)
    assert rep2.status == "ok"
    assert rep2.sources_unchanged == 1

    # Simulate an unreadable -wal sidecar: must fail closed (do not skip as unchanged).
    real_stat = os.stat

    def _deny_wal(target: Any, *args: Any, **kwargs: Any) -> Any:
        if str(target) == str(wal_path):
            raise PermissionError("simulated wal stat error")
        return real_stat(target, *args, **kwargs)

    monkeypatch.setattr(os, "stat", _deny_wal)
    assert col._db_freshness(db_path) is None
    rep3 = run_collector(col, sink, cps)
    assert rep3.status == "ok"
    assert rep3.sources_unchanged == 0

    # Insert a 2nd message while -wal stat fails: logical cursor advances once and does not re-emit on next tick.
    conn2 = sqlite3.connect(db_path)
    conn2.execute(
        "INSERT INTO message VALUES ('m2', 's1', 1734148860000, ?)",
        (json.dumps({"role": "user", "time": {"created": 1734148860000}}),),
    )
    conn2.execute(
        "INSERT INTO part VALUES ('pt2', 's1', 'm2', 1734148860000, ?)",
        (json.dumps({"type": "text", "text": "Second opencode question during wal failure"}),),
    )
    conn2.commit()
    conn2.close()

    rep4 = run_collector(col, sink, cps)
    assert rep4.status == "ok"
    assert rep4.events_emitted == 1
    assert rep4.created == 1

    rep5 = run_collector(col, sink, cps)
    assert rep5.status == "ok"
    assert rep5.sources_unchanged == 0
    assert rep5.events_emitted == 0


def test_clipcontext_html_only_strips_markup_but_preserves_plain_text_code(tmp_path: Path) -> None:
    snap = tmp_path / "clipboard.json"
    html_payload = (
        "<html><head><style>.x{color:red}</style><title>Hidden</title></head>"
        "<body><p>Hello <b>World</b></p><script>alert(1)</script>"
        "<div>Line 2 &amp; verified</div></body></html>"
    )
    html5_unclosed_head = (
        "<html><head><meta charset='utf-8'><title>Unclosed"
        "<body><table><tr><th>Alice</th><td>Bob</td></tr></table></body></html>"
    )
    payload = {
        "deviceID": "mac-test",
        "revision": 1,
        "items": [
            {
                "id": "item-html-b64",
                "application": "com.apple.Safari",
                "firstCopiedAt": "2026-12-14T04:20:00Z",
                "lastCopiedAt": "2026-12-14T04:20:00Z",
                "contents": [
                    {
                        "type": "public.html",
                        "base64": base64.b64encode(html_payload.encode("utf-8")).decode("ascii"),
                    }
                ],
            },
            {
                "id": "item-html5-unclosed",
                "application": "com.apple.Safari",
                "firstCopiedAt": "2026-12-14T04:20:10Z",
                "lastCopiedAt": "2026-12-14T04:20:10Z",
                "contents": [{"type": "public.html", "text": html5_unclosed_head}],
            },
            {
                "id": "item-html-entities-only",
                "application": "com.apple.Safari",
                "firstCopiedAt": "2026-12-14T04:20:20Z",
                "lastCopiedAt": "2026-12-14T04:20:20Z",
                "contents": [{"type": "public.html", "text": "Tom &amp; Jerry &lt;3&gt;"}],
            },
            {
                "id": "item-plain-code",
                "application": "com.microsoft.VSCode",
                "firstCopiedAt": "2026-12-14T04:21:00Z",
                "lastCopiedAt": "2026-12-14T04:21:00Z",
                "contents": [
                    {
                        "type": "public.utf8-plain-text",
                        "text": 'const el = "<div>raw snippet</div>";',
                    }
                ],
            },
        ],
    }
    snap.write_text(json.dumps(payload), encoding="utf-8")

    store = HubStore(tmp_path / "hub_clip")
    sink = DirectHubSink(store)
    cps = HubCheckpointStore(store)
    col = ClipContextCollector(snapshot_path=snap, raw_manifest_path=tmp_path / "missing.json")
    rep = run_collector(col, sink, cps)
    assert rep.status == "ok"
    assert rep.created == 4

    with sqlite3.connect(store.db_path) as conn:
        conn.row_factory = sqlite3.Row
        rows = {
            r["source_id"]: r["body_text"]
            for r in conn.execute("SELECT source_id, body_text FROM raw_events").fetchall()
        }
    html_text = rows["mac-test:item-html-b64"]
    assert "Hello World" in html_text
    assert "Line 2 & verified" in html_text
    assert "<script>" not in html_text
    assert "alert(1)" not in html_text
    assert "color:red" not in html_text
    assert "<p>" not in html_text

    assert rows["mac-test:item-html5-unclosed"] == "Alice Bob"
    assert rows["mac-test:item-html-entities-only"] == "Tom & Jerry <3>"
    assert rows["mac-test:item-plain-code"] == 'const el = "<div>raw snippet</div>";'


def test_beta8_manifest_version_lockstep() -> None:
    plugin_manifest = json.loads(
        (_REPO_ROOT / "plugins/context-hub/plugin.json").read_text(encoding="utf-8")
    )
    browser_pkg = json.loads(
        (_REPO_ROOT / "extensions/browser/package.json").read_text(encoding="utf-8")
    )
    browser_lock = json.loads(
        (_REPO_ROOT / "extensions/browser/package-lock.json").read_text(encoding="utf-8")
    )
    browser_manifest = json.loads(
        (_REPO_ROOT / "extensions/browser/manifest.json").read_text(encoding="utf-8")
    )
    pyproject = tomllib.loads((_REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    expected = browser_manifest["version_name"]
    expected_pep440 = re.sub(r"-beta\.(\d+)$", r"b\1", expected)
    assert plugin_manifest["version"] == expected
    assert browser_pkg["version"] == expected
    assert browser_lock["version"] == expected
    assert browser_lock["packages"][""]["version"] == expected
    assert pyproject["project"]["version"] == expected_pep440
