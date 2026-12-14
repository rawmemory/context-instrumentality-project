"""Regression tests for REC-252: macOS native Vault approval watcher cold-start recovery,
token-safe task lifecycle, relaxed EngineManager cold-start health wait budget, and
MenuBar / diagnostics watcher state observability.
"""

from __future__ import annotations

import re
import time
from pathlib import Path

from fastapi.testclient import TestClient

from context_eval.workbench import create_workbench_app
from context_hub.store import HubStore

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SWIFT_DIR = _REPO_ROOT / "native/RawMemoryApp/Sources/RawMemoryApp"
_APP_STATE_SWIFT = _SWIFT_DIR / "AppState.swift"
_ENGINE_SWIFT = _SWIFT_DIR / "EngineManager.swift"
_VAULT_SWIFT = _SWIFT_DIR / "VaultApprovalManager.swift"
_MENUBAR_SWIFT = _SWIFT_DIR / "MenuBarView.swift"
_WEBVIEW_SWIFT = _SWIFT_DIR / "WorkbenchWebView.swift"


def _extract_brace_block(src: str, open_brace_idx: int) -> str:
    """Return the balanced `{ ... }` block starting at `open_brace_idx` (inclusive)."""
    assert src[open_brace_idx] == "{"
    depth = 0
    i = open_brace_idx
    n = len(src)
    in_string = False
    in_line_comment = False
    in_block_comment = False
    while i < n:
        ch = src[i]
        nxt = src[i + 1] if i + 1 < n else ""
        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
            i += 1
            continue
        if in_block_comment:
            if ch == "*" and nxt == "/":
                in_block_comment = False
                i += 2
                continue
            i += 1
            continue
        if in_string:
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                in_string = False
            i += 1
            continue
        if ch == "/" and nxt == "/":
            in_line_comment = True
            i += 2
            continue
        if ch == "/" and nxt == "*":
            in_block_comment = True
            i += 2
            continue
        if ch == '"':
            in_string = True
            i += 1
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return src[open_brace_idx : i + 1]
        i += 1
    raise AssertionError(f"Unbalanced brace block starting at index {open_brace_idx}")


def _extract_swift_function(src: str, signature_regex: str) -> str:
    m = re.search(signature_regex, src)
    assert m is not None, f"Could not locate Swift function matching {signature_regex!r}"
    brace_idx = src.find("{", m.end() - 1)
    assert brace_idx != -1
    return _extract_brace_block(src, brace_idx)


def test_bootstrap_starts_vault_approval_watcher_unconditionally() -> None:
    src = _APP_STATE_SWIFT.read_text(encoding="utf-8")
    bootstrap = _extract_swift_function(src, r"func\s+bootstrap\s*\(\s*\)\s*\{")

    task_m = re.search(r"Task\s*\{", bootstrap)
    assert task_m is not None
    task_block = _extract_brace_block(bootstrap, task_m.end() - 1)

    if_ok_m = re.search(r"\bif\s+ok\s*\{", task_block)
    assert if_ok_m is not None
    if_ok_block = _extract_brace_block(task_block, if_ok_m.end() - 1)

    # Remove the `if ok { ... }` block and verify `vaultApprovals.start()` is invoked unconditionally outside it.
    outside_if_ok = task_block[: if_ok_m.start()] + task_block[if_ok_m.start() + len(if_ok_block) :]
    assert "vaultApprovals.start()" in outside_if_ok, (
        "AppState.bootstrap() must call vaultApprovals.start() unconditionally outside `if ok`"
    )
    assert "isAnySleepActive" in outside_if_ok, (
        "AppState.bootstrap() must guard unconditional watcher start with !isAnySleepActive"
    )
    assert "vaultApprovals.start()" not in if_ok_block, (
        "vaultApprovals.start() should not be gated solely inside `if ok`"
    )


def test_recovery_restart_and_wake_paths_keep_vault_watcher_alive() -> None:
    src = _APP_STATE_SWIFT.read_text(encoding="utf-8")

    refresh_step = _extract_swift_function(
        src, r"private\s+func\s+performSingleRefreshStep\s*\(\s*mode\s*:\s*String\s*\)\s*async\s*\{"
    )
    # Must ensure vaultApprovals.start() across pulse-ok, health-ok fallback, and ensureRunning auto-recovery paths.
    assert refresh_step.count("vaultApprovals.start()") >= 3, (
        "performSingleRefreshStep() must idempotently ensure vaultApprovals.start() in all online/recovery branches"
    )
    assert "ensureCollectorsRunning()" in refresh_step

    restart_fn = _extract_swift_function(src, r"func\s+restartEngineNow\s*\(\s*\)\s*\{")
    assert "vaultApprovals.start()" in restart_fn, (
        "restartEngineNow() must idempotently ensure vaultApprovals.start()"
    )
    assert "isAnySleepActive" in restart_fn

    sleep_fn = _extract_swift_function(
        src,
        r"private\s+func\s+handleSleepChange\s*\(\s*screenAsleep\s*:\s*Bool\?\s*,\s*systemAsleep\s*:\s*Bool\?\s*\)\s*\{",
    )
    assert "vaultApprovals.setSleeping(true)" in sleep_fn
    assert "vaultApprovals.setSleeping(false)" in sleep_fn
    assert "vaultApprovals.start()" in sleep_fn


def test_engine_manager_cold_start_health_wait_budget_relaxed() -> None:
    src = _ENGINE_SWIFT.read_text(encoding="utf-8")

    timeout_m = re.search(r"defaultColdStartHealthTimeoutSec\s*:\s*TimeInterval\s*=\s*([0-9.]+)", src)
    attempts_m = re.search(r"defaultHealthWaitMaxAttempts\s*:\s*Int\s*=\s*([0-9_]+)", src)
    interval_m = re.search(r"healthPollIntervalNs\s*:\s*UInt64\s*=\s*([0-9_]+)", src)
    assert timeout_m and attempts_m and interval_m

    timeout_sec = float(timeout_m.group(1))
    max_attempts = int(attempts_m.group(1).replace("_", ""))
    interval_sec = int(interval_m.group(1).replace("_", "")) / 1_000_000_000.0
    assert timeout_sec >= 20.0, f"Expected cold-start health timeout >= 20s, got {timeout_sec}s"
    assert max_attempts * interval_sec >= 20.0, (
        f"Expected attempts * poll interval >= 20s, got {max_attempts * interval_sec}s"
    )

    wait_fn = _extract_swift_function(src, r"private\s+func\s+waitForHealth\s*\([^)]*\)\s*async\s*->\s*Bool\s*\{")
    assert "0..<32" not in wait_fn, "Old 8s (32 x 250ms) hardcoded health wait loop must be removed"
    assert "Task.isCancelled" in wait_fn, "waitForHealth must abort immediately on Task cancellation"
    assert "isAppShuttingDown()" in wait_fn
    assert "systemUptime" in wait_fn, "waitForHealth must use monotonic systemUptime for deadline"
    assert "!proc.isRunning" in wait_fn, "waitForHealth must fail fast if owned workbench process exits"
    assert "try await Task.sleep(nanoseconds: Self.healthPollIntervalNs)" in wait_fn


def test_vault_approval_coordinator_lifecycle_and_token_safe_defer() -> None:
    src = _VAULT_SWIFT.read_text(encoding="utf-8")

    # Observable watcher state properties and transitions
    assert "@Published private(set) var isWatching: Bool = false" in src
    assert '@Published private(set) var watcherStatus: String = "stopped"' in src
    for status_name in ('"active"', '"reconnecting"', '"sleeping"', '"stopped"'):
        assert status_name in src

    # Bounded reconnect backoff constants (2s-5s)
    init_bo_m = re.search(r"initialReconnectBackoffNs\s*:\s*UInt64\s*=\s*([0-9_]+)", src)
    max_bo_m = re.search(r"maxReconnectBackoffNs\s*:\s*UInt64\s*=\s*([0-9_]+)", src)
    assert init_bo_m and max_bo_m
    init_bo_s = int(init_bo_m.group(1).replace("_", "")) / 1_000_000_000.0
    max_bo_s = int(max_bo_m.group(1).replace("_", "")) / 1_000_000_000.0
    assert 1.5 <= init_bo_s <= 3.0
    assert init_bo_s <= max_bo_s <= 5.0

    # start() must be idempotent, self-healing if cancelled, and use token-gated defer cleanup
    start_fn = _extract_swift_function(src, r"func\s+start\s*\(\s*\)\s*\{")
    assert "guard !isSleeping" in start_fn
    assert "if let existing = watchTask, !existing.isCancelled" in start_fn
    assert "let token = UUID()" in start_fn
    assert "watchTaskToken = token" in start_fn
    defer_m = re.search(r"\bdefer\s*\{", start_fn)
    assert defer_m is not None
    defer_block = _extract_brace_block(start_fn, defer_m.end() - 1)
    assert "self.watchTaskToken == token" in defer_block
    assert "self.watchTask = nil" in defer_block
    assert "self.watchTaskToken = nil" in defer_block

    # stop() and setSleeping(_:) invalidate token before cancelling so stale defer cannot race
    stop_fn = _extract_swift_function(src, r"func\s+stop\s*\(\s*\)\s*\{")
    assert "watchTaskToken = nil" in stop_fn
    assert "watchTask?.cancel()" in stop_fn
    assert "watchTask = nil" in stop_fn
    assert '"stopped"' in stop_fn

    sleep_fn = _extract_swift_function(src, r"func\s+setSleeping\s*\(\s*_\s+sleeping\s*:\s*Bool\s*\)\s*\{")
    assert "watchTaskToken = nil" in sleep_fn
    assert "watchTask?.cancel()" in sleep_fn
    assert '"sleeping"' in sleep_fn
    assert "start()" in sleep_fn

    # runWatchLoop() checks taskToken after every await, probes with timeoutSeconds=0 while reconnecting, and resets lastSeq on disconnect
    loop_fn = _extract_swift_function(
        src, r"private\s+func\s+runWatchLoop\s*\(\s*taskToken\s*:\s*UUID\s*\)\s*async\s*\{"
    )
    assert loop_fn.count("watchTaskToken == taskToken") >= 4, (
        "runWatchLoop must guard watchTaskToken == taskToken at loop entry and after every await"
    )
    assert "self.lastSeq = 0" in loop_fn
    assert "self.serverDisarmedByOwner = false" in loop_fn
    assert '(watcherStatus == "active") ? 25 : 0' in loop_fn
    assert "Self.initialReconnectBackoffNs" in loop_fn
    assert "Self.maxReconnectBackoffNs" in loop_fn

    # refreshPendingNow() must be private, tracked, cancellable, and monotonic against active lastSeq
    refresh_fn = _extract_swift_function(src, r"private\s+func\s+refreshPendingNow\s*\(\s*\)\s*\{")
    assert "refreshPendingTask?.cancel()" in refresh_fn
    assert "!self.isDeciding" in refresh_fn
    assert "res.seq < self.lastSeq" in refresh_fn

    # Diagnostic transitions logged without exposing sensitive payload variables
    update_fn = _extract_swift_function(
        src,
        r"private\s+func\s+updateWatcherState\s*\(\s*status\s*:\s*String\s*,\s*watching\s*:\s*Bool\s*,\s*reason\s*:\s*String\s*\)\s*\{",
    )
    assert "Self.logger.info" in update_fn
    assert "passphrase" not in update_fn.lower()
    assert "secret" not in update_fn.lower()

    # Keep VaultPendingRequest struct untouched for parallel REC-253 track compatibility
    pending_struct = _extract_swift_function(src, r"struct\s+VaultPendingRequest\s*:[^{]+\{")
    for required_prop in ("let id: String", "let mode: String", "let requestedFields: [String]", "let purpose: String"):
        assert required_prop in pending_struct


def test_menubar_and_native_diagnostics_surface_watcher_state() -> None:
    app_state_src = _APP_STATE_SWIFT.read_text(encoding="utf-8")
    menubar_src = _MENUBAR_SWIFT.read_text(encoding="utf-8")
    webview_src = _WEBVIEW_SWIFT.read_text(encoding="utf-8")

    payload_fn = _extract_swift_function(src=app_state_src, signature_regex=r"func\s+nativeStatusPayload\s*\(\s*\)\s*->\s*\[String:\s*Any\]\s*\{")
    assert '"vaultApprovalWatcher"' in payload_fn
    assert '"active": isVaultApprovalWatcherActive' in payload_fn
    assert "vaultApprovals.isWatching" in payload_fn
    assert "vaultApprovals.watcherStatus" in payload_fn

    ensure_fn = _extract_swift_function(
        app_state_src, r"func\s+ensureVaultApprovalWatcherRunning\s*\([^)]*\)\s*\{"
    )
    assert "forceWake" in ensure_fn
    assert "handleSleepChange(screenAsleep: false, systemAsleep: false)" in ensure_fn

    assert '"watcherActive": state.isVaultApprovalWatcherActive' in webview_src
    assert '"watcherWatching": state.vaultApprovals.isWatching' in webview_src
    assert '"watcherStatus": state.vaultApprovals.watcherStatus' in webview_src

    assert "vaultApprovals.watcherStatus" in menubar_src
    assert "vaultApprovals.isWatching" in menubar_src
    assert "ensureVaultApprovalWatcherRunning(forceWake: true)" in menubar_src
    assert "state.isVaultApprovalWatcherActive" in menubar_src


def test_vault_requests_wait_supports_zero_timeout_probe_for_fast_reconnect(tmp_path: Path) -> None:
    hub_dir = tmp_path / "hub_vault_wait"
    HubStore(hub_dir)
    client = TestClient(create_workbench_app(hub_dir))

    for stale_since_seq in (0, 99):
        t0 = time.monotonic()
        resp = client.get("/api/vault/requests/wait", params={"since_seq": stale_since_seq, "timeout_seconds": 0})
        elapsed = time.monotonic() - t0

        assert resp.status_code == 200
        assert elapsed < 2.0, (
            f"timeout_seconds=0 probe (since_seq={stale_since_seq}) should return immediately, took {elapsed:.2f}s"
        )
        body = resp.json()
        assert body["seq"] == 0
        assert body["pending"] == []
        assert "vault_initialized" in body
        assert "vault_unlocked" in body
        assert "blind_delegate_armed" in body
        assert "blind_delegate_disarmed_by_owner" in body
