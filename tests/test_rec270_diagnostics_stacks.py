"""Tests for REC-270 full scrubbed stack traces, subsystem blind-spot coverage & feedback diagnostics v2."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from context_collectors.cli import make_watch_tick_logger
from context_collectors.runtime import DirectHubSink, HubCheckpointStore, run_collector
from context_eval.workbench import create_workbench_app
from context_hub.diagnostics_log import (
    DiagnosticsLogger,
    collect_recent_macos_crash_reports,
    compact_traceback_frames,
    read_recent_diagnostics,
    summarize_recent_incidents,
)
from context_hub.mcp_server import build_mcp_server
from context_hub.store import HubStore


def test_compact_traceback_frames_depth_and_exception_chain() -> None:
    def _recurse(n: int) -> None:
        if n <= 0:
            raise ValueError("inner /Users/alice/secret.db token=ghp_1234567890abcdefghij")
        _recurse(n - 1)

    try:
        try:
            _recurse(9)
        except ValueError as inner:
            raise RuntimeError("outer wrapper failure") from inner
    except RuntimeError as outer:
        frames = compact_traceback_frames(outer, max_frames=16, scrub=True)

    assert len(frames) >= 8  # exceeds old max_frames=4 limit
    assert any("<handled by RuntimeError>" in f for f in frames)
    assert all("/Users/alice" not in f for f in frames)


def test_client_stack_and_incident_summary_preserve_full_scrubbed_frames(tmp_path: Path) -> None:
    hub_dir = tmp_path / "hub_stacks"
    HubStore(hub_dir)
    app = create_workbench_app(hub_dir)
    client = TestClient(app)

    long_stack = "\n".join(
        f"    at renderPanel{i} (http://127.0.0.1:8765/assets/core.js:{100 + i}:12) /Users/bob/proj"
        for i in range(18)
    )
    assert len(long_stack) > 1200

    res = client.post(
        "/api/diagnostics/client-error",
        json={
            "kind": "window_error",
            "message": "TypeError: Cannot read properties of undefined (reading 'cards')",
            "source": "http://127.0.0.1:8765/assets/core.js",
            "lineno": 412,
            "colno": 18,
            "stack": long_stack,
            "tab": "knowledge",
            "route": "/api/v1/knowledge/cards",
        },
        headers={"Origin": "http://127.0.0.1:8765"},
    )
    assert res.status_code == 200
    assert res.json()["recorded"] is True

    # Verify JSONL preserved multi-line scrubbed stack > 1000 chars (not truncated to 300/400!)
    events = read_recent_diagnostics(hub_dir, since_minutes=15, component="workbench_ui")
    assert len(events) == 1
    assert len(events[0]["stack"]) > 1000
    assert "\n" in events[0]["stack"]
    assert "/Users/bob" not in events[0]["stack"]
    assert "renderPanel15" in events[0]["stack"]

    # Verify summarize_recent_incidents keeps stack, source, lineno, tab
    summary = summarize_recent_incidents(hub_dir, since_minutes=15, scrub_for_export=True)
    inc = summary["incidents"][0]
    assert "renderPanel15" in inc["stack"]
    assert inc["lineno"] == 412
    assert inc["tab"] == "knowledge"

    # Verify /api/feedback/diagnostics v2 keeps full stack & dream.err.log without 240-char truncation
    logs_dir = hub_dir / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    long_err_line = "Traceback line: " + ("detail_segment_" * 22) + " /Users/bob/hidden"
    (logs_dir / "dream.err.log").write_text(long_err_line + "\n", encoding="utf-8")

    fb = client.get("/api/feedback/diagnostics", headers={"Origin": "http://127.0.0.1:8765"})
    assert fb.status_code == 200
    fb_json = fb.json()
    diag = fb_json["diagnostics"]
    assert diag["schema"] == "rawmemory-inapp-diagnostics/v2"
    assert diag["ai_diagnostics_summary"]["incidents"][0]["stack"]
    assert "renderPanel15" in diag["ai_diagnostics_summary"]["incidents"][0]["stack"]
    dream_lines = diag["error_logs_scrubbed"]["dream.err.log"]
    assert dream_lines and len(dream_lines[0]) > 260
    assert "/Users/bob" not in fb_json["text"]


def test_collect_recent_macos_crash_reports_parses_and_scrubs_ips(tmp_path: Path) -> None:
    ips_header = json.dumps({"app_name": "RawMemoryApp", "timestamp": "2026-12-16 01:00:00 +0800", "app_version": "0.5.0"})
    ips_body = json.dumps(
        {
            "captureTime": "2026-12-16 01:00:00 +0800",
            "exception": {"type": "EXC_BAD_ACCESS", "signal": "SIGSEGV"},
            "termination": {"namespace": "SIGNAL", "indicator": "Segmentation fault: 11"},
            "faultingThread": 0,
            "usedImages": [{"name": "RawMemoryApp"}],
            "threads": [
                {
                    "frames": [
                        {
                            "imageIndex": 0,
                            "symbol": "AppState.refresh()",
                            "sourceFile": "/Users/charlie/src/AppState.swift",
                            "sourceLine": 512,
                        }
                    ]
                }
            ],
        }
    )
    (tmp_path / "RawMemoryApp-2026-12-16-010000.ips").write_text(ips_header + "\n" + ips_body, encoding="utf-8")
    (tmp_path / "OtherApp-2026-12-16-010000.ips").write_text(ips_header + "\n" + ips_body, encoding="utf-8")

    reports = collect_recent_macos_crash_reports(max_reports=2, max_age_hours=48, reports_dir=tmp_path)
    assert len(reports) == 1
    assert reports[0]["exception"] == "EXC_BAD_ACCESS SIGSEGV"
    assert any("AppState.refresh()" in f for f in reports[0]["frames"])
    assert all("/Users/charlie" not in f for f in reports[0]["frames"])


def test_mcp_and_collector_exceptions_log_frames_to_ai_diagnostics(tmp_path: Path) -> None:
    hub_dir = tmp_path / "hub_subsystems"
    store = HubStore(hub_dir)

    # 1. MCP tool exception hook captures frames and still propagates exception
    mcp = build_mcp_server(store, profile="lite")
    original_remember = store.remember_from_agent

    def _boom(*args, **kwargs):
        raise RuntimeError("sqlite busy at /Users/dana/hub.sqlite3")

    store.remember_from_agent = _boom  # type: ignore[method-assign]
    try:
        tool = mcp._tool_manager.get_tool("remember")
        assert tool is not None
        try:
            tool.fn(title="t", body="b", quote="q")
            raise AssertionError("expected RuntimeError")
        except RuntimeError:
            pass
    finally:
        store.remember_from_agent = original_remember  # type: ignore[method-assign]

    mcp_events = read_recent_diagnostics(hub_dir, since_minutes=15, component="mcp")
    assert len(mcp_events) == 1
    assert mcp_events[0]["ev"] == "mcp_tool_exception"
    assert mcp_events[0]["frames"]
    assert "/Users/dana" not in json.dumps(mcp_events[0])

    # 2. Collector exception captures error_frames and emits into ai_diagnostics.jsonl
    class _BrokenCollector:
        name = "demo_broken"
        source = "browser"

        def doctor(self):
            return {"ok": True}

        def sync(self, sink, checkpoints):
            raise ValueError("corrupt cursor in /Users/dana/browser.db")

    report = run_collector(_BrokenCollector(), DirectHubSink(store), HubCheckpointStore(store))
    assert report.status == "error"
    assert report.error_frames
    on_tick = make_watch_tick_logger(hub_dir)
    on_tick([report])

    col_events = read_recent_diagnostics(hub_dir, since_minutes=15, component="collectors")
    assert len(col_events) == 1
    assert col_events[0]["frames"]
    assert "/Users/dana" not in json.dumps(col_events[0])


def test_incident_summary_backfills_frames_from_older_matching_event(tmp_path: Path) -> None:
    diag = DiagnosticsLogger(tmp_path, component="workbench")
    diag.emit(
        "http_exception",
        severity="error",
        signature="GET|/api/test|RuntimeError#aaaa1111",
        detail="RuntimeError: boom",
        extra={"frames": ["context_eval/workbench.py:99:handler"], "exc": "RuntimeError"},
    )
    diag.emit(
        "http_exception",
        severity="error",
        signature="GET|/api/test|RuntimeError#aaaa1111",
        detail="RuntimeError: boom",
    )
    summary = summarize_recent_incidents(tmp_path, since_minutes=15)
    assert summary["incidents"][0]["frames"] == ["context_eval/workbench.py:99:handler"]
    assert summary["incidents"][0]["exc"] == "RuntimeError"


def test_vault_client_error_forces_strict_scrub_even_when_verbose(tmp_path: Path) -> None:
    from context_hub.diagnostics_log import DIAGNOSTICS_CONFIG_FILENAME

    hub_dir = tmp_path / "hub_vault_scrub"
    hub_dir.mkdir(parents=True)
    (hub_dir / DIAGNOSTICS_CONFIG_FILENAME).write_text(
        json.dumps({"local_verbose": True}), encoding="utf-8"
    )
    client = TestClient(create_workbench_app(hub_dir, enable_plugin_scheduler=False))
    resp = client.post(
        "/api/diagnostics/client-error",
        json={
            "kind": "fetch_error",
            "message": "HTTP 500 on /Users/alice/vault.sqlite3 owner alice@example.com",
            "route": "/api/vault/items/vrec_abcd1234",
            "status": 500,
            "stack": "Error: boom\n    at submit (/Users/alice/workbench.js:42:9)",
        },
        headers={"Origin": "http://127.0.0.1:8765"},
    )
    assert resp.status_code == 200
    events = read_recent_diagnostics(hub_dir, since_minutes=15, component="workbench_ui")
    assert len(events) == 1
    dumped = json.dumps(events[0])
    assert "/Users/alice" not in dumped
    assert "alice@example.com" not in dumped
    assert "vrec_abcd1234" not in dumped
    assert events[0].get("raw_path") is None


def test_feedback_diagnostics_valid_json_budget_and_no_key_corruption(tmp_path: Path, monkeypatch) -> None:
    import getpass

    hub_dir = tmp_path / "hub_budget"
    logs_dir = hub_dir / "logs"
    logs_dir.mkdir(parents=True)
    # Write >40KB across error logs with sensitive values
    (logs_dir / "workbench.err.log").write_text(
        "\n".join(
            f"2026-12-16 ERR line {i} grant_token=secret_tok_{i} /Users/true/file.py " + ("x" * 350)
            for i in range(60)
        ),
        encoding="utf-8",
    )
    (logs_dir / "collectors.err.log").write_text(
        "\n".join(f"2026-12-16 COL line {i} " + ("y" * 350) for i in range(60)),
        encoding="utf-8",
    )
    # Simulate OS username colliding with JSON literal `true`
    monkeypatch.setattr(getpass, "getuser", lambda: "true")

    client = TestClient(create_workbench_app(hub_dir, enable_plugin_scheduler=False))
    resp = client.get("/api/feedback/diagnostics", headers={"Origin": "http://127.0.0.1:8765"})
    assert resp.status_code == 200
    data = resp.json()
    text = data["text"]
    assert len(text) <= 24000
    parsed = json.loads(text)  # must always remain valid JSON
    assert parsed["schema"] == "rawmemory-inapp-diagnostics/v2"
    assert isinstance(parsed["engine"]["mv3_connected"], bool)
    assert "secret_tok_" not in text
    assert "/Users/true/" not in text
