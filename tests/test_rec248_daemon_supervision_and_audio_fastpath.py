"""Tests for REC-248: Plugin daemon persistence/crash-backoff supervision and Audio zero-churn fast paths."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from context_collectors.audio import collector as audio_mod
from context_collectors.audio.asr import ASRResult, ASRSpan
from context_collectors.audio.collector import AudioCollector, AudioPaths
from context_collectors.runtime import DirectHubSink, HubCheckpointStore
from context_eval.plugin_manager import (
    DAEMON_HEALTHY_RESET_S,
    PluginManager,
)
from context_hub.store import HubStore


def _create_daemon_plugin(
    src_dir: Path,
    *,
    plugin_id: str,
    namespace: str,
    auto_start: bool,
    exit_immediately: bool = False,
) -> Path:
    src_dir.mkdir(parents=True, exist_ok=True)
    bin_dir = src_dir / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    script = bin_dir / "worker.py"
    if exit_immediately:
        script.write_text("#!/usr/bin/env python3\nimport sys\nsys.exit(1)\n", encoding="utf-8")
    else:
        script.write_text(
            "#!/usr/bin/env python3\nimport signal, time\n"
            "signal.signal(signal.SIGTERM, lambda *_: exit(0))\n"
            "while True:\n    time.sleep(0.2)\n",
            encoding="utf-8",
        )
    script.chmod(0o755)
    manifest = {
        "schema_version": 2,
        "id": plugin_id,
        "name": f"Test Daemon {plugin_id}",
        "version": "0.1.0",
        "source_namespace": namespace,
        "default_privacy": "local_only",
        "platforms": ["darwin", "linux", "win32"],
        "daemon": {
            "command": [sys.executable, "{plugin_dir}/bin/worker.py"],
            "args": [],
            "auto_start": auto_start,
        },
        "actions": [],
    }
    (src_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return src_dir


def test_plugin_daemon_persists_user_desired_state_across_restart_upgrade_and_respects_stop(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "hub_data"
    mgr = PluginManager(data_dir)
    manual_src = _create_daemon_plugin(
        tmp_path / "src_manual",
        plugin_id="demo-manual-daemon",
        namespace="demo.manual",
        auto_start=False,
    )
    auto_src = _create_daemon_plugin(
        tmp_path / "src_auto",
        plugin_id="demo-auto-daemon",
        namespace="demo.auto",
        auto_start=True,
    )

    try:
        mgr.install_from_local_dir(manual_src)
        mgr.install_from_local_dir(auto_src)

        # Fresh install: auto_start=False stays off; auto_start=True boots automatically
        b1 = mgr.bootstrap_auto_start_daemons()
        assert b1["started"] == ["demo-auto-daemon"]
        assert mgr.daemon_status("demo-manual-daemon")["running"] is False
        assert mgr.daemon_status("demo-auto-daemon")["running"] is True

        # User explicitly stops auto_start=True daemon -> supervisor must NOT fight user
        stop_auto = mgr.stop_daemon("demo-auto-daemon")
        assert stop_auto["ok"] is True
        b2 = mgr.bootstrap_auto_start_daemons()
        assert b2["started"] == []
        assert mgr.daemon_status("demo-auto-daemon")["running"] is False

        # User explicitly starts auto_start=False daemon -> persisted in plugins_state.json
        st_manual = mgr.start_daemon("demo-manual-daemon")
        assert st_manual["ok"] is True and st_manual["running"] is True

        # Simulate upgrade via install_from_local_dir -> stops old proc without clearing daemon_desired
        (manual_src / "README.md").write_text("v2 upgrade\n", encoding="utf-8")
        mgr.install_from_local_dir(manual_src)
        assert mgr.daemon_status("demo-manual-daemon")["running"] is False

        # Simulate Workbench restart (fresh PluginManager instance) -> restores user-desired daemon!
        mgr2 = PluginManager(data_dir)
        b3 = mgr2.bootstrap_auto_start_daemons()
        assert b3["started"] == ["demo-manual-daemon"]
        assert mgr2.daemon_status("demo-manual-daemon")["running"] is True
        assert mgr2.daemon_status("demo-auto-daemon")["running"] is False

        # Privacy pause skips supervision without wiping daemon_desired
        mgr2.stop_daemon("demo-manual-daemon", clear_desired=False)
        pause_file = data_dir / "privacy_pause.json"
        pause_file.write_text(
            json.dumps({"paused_until_ms": int(time.time() * 1000) + 60_000}),
            encoding="utf-8",
        )
        b_paused = mgr2.bootstrap_auto_start_daemons(respect_privacy_pause=True)
        assert b_paused["skipped"] is True and b_paused["reason"] == "privacy_paused"
        assert mgr2.daemon_status("demo-manual-daemon")["running"] is False

        pause_file.unlink()
        b_resumed = mgr2.bootstrap_auto_start_daemons(respect_privacy_pause=True)
        assert b_resumed["started"] == ["demo-manual-daemon"]

        # Disabling clears desired back to manifest default; uninstall removes key completely
        mgr2.set_enabled("demo-manual-daemon", False)
        assert "demo-manual-daemon" not in mgr2._load_state()["daemon_desired"]
        # Re-enabling an auto_start=False plugin keeps it off until explicitly started
        mgr2.set_enabled("demo-manual-daemon", True)
        assert mgr2.bootstrap_auto_start_daemons()["started"] == []
        # Disabling and re-enabling an auto_start=True plugin restores its manifest auto_start default
        mgr2.set_enabled("demo-auto-daemon", False)
        assert "demo-auto-daemon" not in mgr2._load_state()["daemon_desired"]
        mgr2.set_enabled("demo-auto-daemon", True)
        assert mgr2.bootstrap_auto_start_daemons()["started"] == ["demo-auto-daemon"]
        mgr2.stop_daemon("demo-auto-daemon")

        mgr2.uninstall_plugin("demo-manual-daemon")
        assert "demo-manual-daemon" not in mgr2._load_state()["daemon_desired"]
    finally:
        for pid in ("demo-manual-daemon", "demo-auto-daemon"):
            mgr.stop_daemon(pid)


def test_plugin_daemon_supervisor_crash_loop_backoff_and_healthy_reset(tmp_path: Path) -> None:
    data_dir = tmp_path / "hub_backoff"
    mgr = PluginManager(data_dir)
    flaky_src = _create_daemon_plugin(
        tmp_path / "src_flaky",
        plugin_id="demo-flaky-daemon",
        namespace="demo.flaky",
        auto_start=True,
        exit_immediately=True,
    )
    mgr.install_from_local_dir(flaky_src)

    # First boot starts immediately
    r1 = mgr.bootstrap_auto_start_daemons(apply_backoff=False, now_monotonic=1000.0)
    assert r1["started"] == ["demo-flaky-daemon"]
    # Wait briefly for immediate exit
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and mgr.daemon_status("demo-flaky-daemon")["running"]:
        time.sleep(0.05)

    # 10s later (< 60s backoff after 1st start): MUST back off instead of spin-looping
    r2 = mgr.bootstrap_auto_start_daemons(apply_backoff=True, now_monotonic=1010.0)
    assert r2["started"] == []
    assert len(r2["backed_off"]) == 1
    assert r2["backed_off"][0]["plugin_id"] == "demo-flaky-daemon"
    assert r2["backed_off"][0]["retry_after_s"] == pytest.approx(50.0, abs=0.5)

    # 65s later (>= 60s): 2nd restart allowed
    r3 = mgr.bootstrap_auto_start_daemons(apply_backoff=True, now_monotonic=1065.0)
    assert r3["started"] == ["demo-flaky-daemon"]
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and mgr.daemon_status("demo-flaky-daemon")["running"]:
        time.sleep(0.05)

    # 100s after 2nd start (< 180s second-tier backoff): MUST still back off
    r4 = mgr.bootstrap_auto_start_daemons(apply_backoff=True, now_monotonic=1165.0)
    assert r4["started"] == []
    assert r4["backed_off"][0]["retry_after_s"] == pytest.approx(80.0, abs=0.5)

    # Replace with healthy long-lived daemon and verify healthy uptime clears backoff
    healthy_src = _create_daemon_plugin(
        tmp_path / "src_flaky_fixed",
        plugin_id="demo-flaky-daemon",
        namespace="demo.flaky",
        auto_start=True,
        exit_immediately=False,
    )
    try:
        mgr.install_from_local_dir(healthy_src)
        r5 = mgr.bootstrap_auto_start_daemons(apply_backoff=True, now_monotonic=1250.0)
        assert r5["started"] == ["demo-flaky-daemon"]
        # After surviving >= DAEMON_HEALTHY_RESET_S, supervision clears restart history
        r6 = mgr.bootstrap_auto_start_daemons(
            apply_backoff=True,
            now_monotonic=1250.0 + DAEMON_HEALTHY_RESET_S + 5.0,
        )
        assert r6["already_running"] == ["demo-flaky-daemon"]
        assert mgr._daemon_supervision["demo-flaky-daemon"]["restart_times"] == []
    finally:
        mgr.stop_daemon("demo-flaky-daemon")


def _seed_library_db(lib_dir: Path, rows: list[tuple[str, str, str]]) -> Path:
    lib_dir.mkdir(parents=True, exist_ok=True)
    db_path = lib_dir / "library.sqlite3"
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(
        """CREATE TABLE IF NOT EXISTS recordings (
               id TEXT PRIMARY KEY,
               session_id TEXT,
               sequence INTEGER,
               started_at TEXT,
               ended_at TEXT,
               manifest_json TEXT
           )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS transcripts (
               recording_id TEXT PRIMARY KEY,
               transcript_json TEXT
           )"""
    )
    for rid, started_at, text in rows:
        manifest = {"id": rid, "startedAt": started_at, "endedAt": started_at, "sessionID": "sess-1", "sequence": 1}
        conn.execute(
            "INSERT OR REPLACE INTO recordings VALUES (?, 'sess-1', 1, ?, ?, ?)",
            (rid, started_at, started_at, json.dumps(manifest)),
        )
        if text:
            conn.execute(
                "INSERT OR REPLACE INTO transcripts VALUES (?, ?)",
                (rid, json.dumps({"text": text, "engine": "apple-speech-transcriber", "locale": "en-US"})),
            )
    conn.commit()
    conn.close()
    return db_path


class _FakeTranscriber:
    engine_name = "fake-sensevoice"

    def transcribe_file(self, audio_path: Path) -> ASRResult:
        return ASRResult(
            text="Transcribed voice note from fake ASR",
            spans=[ASRSpan(start=0.0, end=2.0, text="Transcribed voice note from fake ASR")],
            engine=self.engine_name,
            locale="en-US",
            audio_seconds=2.0,
            speech_seconds=1.8,
        )


def test_audio_library_fast_skip_when_unchanged_and_rechecks_on_db_write_or_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib_dir = tmp_path / "lib"
    _seed_library_db(lib_dir, [("rec-1", "2026-12-13T10:00:00Z", "First recorded meeting summary.")])
    store = HubStore(tmp_path / "hub_lib")
    sink = DirectHubSink(store)
    ckpts = HubCheckpointStore(store)
    col = AudioCollector(
        AudioPaths(library_dir=lib_dir, inbox_dir=tmp_path / "empty_inbox", icloud_recordings_dirs=[]),
        transcriber=None,
        asr_mode="existing_only",
    )

    rep1 = col.sync(sink, ckpts)
    assert rep1.events_emitted == 1
    assert len(store.list_raw(limit=10, agent=False)) == 1

    # Second pass with unchanged DB & all_handled=True MUST skip opening SQLite completely
    orig_open = audio_mod.open_readonly_sqlite
    calls = {"count": 0}

    def guarded_open(*args: Any, **kwargs: Any):
        calls["count"] += 1
        return orig_open(*args, **kwargs)

    monkeypatch.setattr(audio_mod, "open_readonly_sqlite", guarded_open)
    rep2 = col.sync(sink, ckpts)
    assert rep2.events_emitted == 0
    assert rep2.sources_unchanged >= 1
    assert calls["count"] == 0, "Unchanged library.sqlite3 should skip SQLite query entirely"

    # Appending a new recording to library.sqlite3 MUST invalidate freshness and ingest it
    time.sleep(0.02)
    _seed_library_db(
        lib_dir,
        [
            ("rec-1", "2026-12-13T10:00:00Z", "First recorded meeting summary."),
            ("rec-2", "2026-12-13T10:05:00Z", "Second recorded meeting follow-up."),
        ],
    )
    rep3 = col.sync(sink, ckpts)
    assert calls["count"] == 1
    assert rep3.events_emitted == 1

    # Incomplete pass (row with no transcript & no transcriber) sets all_handled=False -> next pass MUST recheck
    time.sleep(0.02)
    _seed_library_db(
        lib_dir,
        [
            ("rec-1", "2026-12-13T10:00:00Z", "First recorded meeting summary."),
            ("rec-2", "2026-12-13T10:05:00Z", "Second recorded meeting follow-up."),
            ("rec-3", "2026-12-13T10:10:00Z", ""),
        ],
    )
    rep4 = col.sync(sink, ckpts)
    assert calls["count"] == 2
    assert rep4.events_emitted == 0
    # Next pass MUST still open SQLite because rec-3 was not handled
    col.sync(sink, ckpts)
    assert calls["count"] == 3


def test_audio_inbox_single_pass_scandir_skips_unchanged_and_detects_late_audio_and_inplace_updates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inbox_dir = tmp_path / "inbox"
    inbox_dir.mkdir(parents=True)

    # Seed 1 complete sidecar + 1 sidecar awaiting late audio + 1 .icloud stub + 1 symlink (must ignore)
    (inbox_dir / "seg-done.json").write_text(
        json.dumps({"id": "seg-done", "startedAt": "2026-12-13T11:00:00Z", "transcript": "Already transcribed note."}),
        encoding="utf-8",
    )
    (inbox_dir / "seg-late.json").write_text(
        json.dumps({"id": "seg-late", "startedAt": "2026-12-13T11:05:00Z"}),
        encoding="utf-8",
    )
    (inbox_dir / ".hidden.json.icloud").write_text("stub", encoding="utf-8")
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps({"id": "sym", "startedAt": "2026-12-13T11:00:00Z", "transcript": "nope"}), encoding="utf-8")
    os.symlink(outside, inbox_dir / "linked.json")

    store = HubStore(tmp_path / "hub_inbox")
    sink = DirectHubSink(store)
    ckpts = HubCheckpointStore(store)
    col = AudioCollector(
        AudioPaths(library_dir=tmp_path / "missing_lib", inbox_dir=inbox_dir, icloud_recordings_dirs=[]),
        transcriber=_FakeTranscriber(),
        upgrade_apple_transcripts=False,
    )

    rep1 = col.sync(sink, ckpts)
    assert rep1.events_emitted == 1
    assert {e["locator"] for e in store.list_raw(limit=10, agent=False)} == {"record-for-agent://inbox/seg-done"}

    # Second pass with unchanged seg-done must NOT call per-file sibling_assets on the unchanged item
    sibling_called_names: list[str] = []
    orig_sibling = audio_mod.sibling_assets

    def spy_sibling(*args: Any, **kwargs: Any):
        sibling_called_names.append(Path(args[0]).name)
        return orig_sibling(*args, **kwargs)

    monkeypatch.setattr(audio_mod, "sibling_assets", spy_sibling)
    rep2 = col.sync(sink, ckpts)
    assert rep2.events_emitted == 0
    assert rep2.sources_unchanged >= 1
    assert "seg-done.json" not in sibling_called_names, (
        "Single-pass scandir should avoid per-file sibling_assets lstat calls on unchanged sidecars"
    )

    # Late-arriving audio for seg-late MUST be detected immediately and transcribed!
    (inbox_dir / "seg-late.m4a").write_bytes(b"FAKE-M4A-AUDIO-PAYLOAD")
    rep3 = col.sync(sink, ckpts)
    assert rep3.events_emitted == 1
    assert "record-for-agent://inbox/seg-late" in {e["locator"] for e in store.list_raw(limit=10, agent=False)}

    # In-place update to seg-late.m4a (different size/mtime) MUST be detected even without dir mtime change!
    time.sleep(0.02)
    (inbox_dir / "seg-late.m4a").write_bytes(b"FAKE-M4A-AUDIO-PAYLOAD-UPDATED-LONGER")
    rep4 = col.sync(sink, ckpts)
    assert rep4.events_emitted == 1

    # Mixed-case sidecar/audio names must agree with _StagedInput.ready() without permanent rejection
    # across both case-insensitive (macOS/Windows) and case-sensitive (Linux) filesystems.
    (inbox_dir / "MyRec.json").write_text(
        json.dumps({"id": "myrec-1", "startedAt": "2026-12-13T11:10:00Z"}),
        encoding="utf-8",
    )
    (inbox_dir / "myrec.m4a").write_bytes(b"MIXED-CASE-AUDIO")
    (inbox_dir / "UpperExt.json").write_text(
        json.dumps({"id": "upper-1", "startedAt": "2026-12-13T11:12:00Z", "transcript": "Transcript with uppercase sibling."}),
        encoding="utf-8",
    )
    (inbox_dir / "UpperExt.M4A").write_bytes(b"UPPER-EXT-AUDIO")
    rep5 = col.sync(sink, ckpts)
    assert rep5.skipped_errors == 0
    if sys.platform in {"darwin", "win32"}:
        assert rep5.events_emitted == 2
    else:
        # On case-sensitive Linux, MyRec.json has no matching MyRec.m4a while UpperExt.json ingests cleanly
        assert rep5.events_emitted == 1


def test_plugin_daemon_ignores_hidden_bak_dirs_backs_off_missing_binary_and_resets_on_upgrade(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "hub_edge"
    mgr = PluginManager(data_dir)
    broken_src = tmp_path / "src_broken"
    broken_src.mkdir(parents=True)
    manifest = {
        "schema_version": 2,
        "id": "demo-missing-bin",
        "name": "Missing Binary Daemon",
        "version": "0.1.0",
        "source_namespace": "demo.missing",
        "default_privacy": "local_only",
        "platforms": ["darwin", "linux", "win32"],
        "daemon": {"command": ["{plugin_dir}/bin/does-not-exist"], "args": [], "auto_start": True},
        "actions": [],
    }
    (broken_src / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    mgr.install_from_local_dir(broken_src)

    # Plant a hidden .bak-* backup dir containing manifest.json -> MUST be ignored
    bak_dir = mgr.plugins_dir / ".demo-missing-bin.bak-12345"
    bak_dir.mkdir(parents=True)
    (bak_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    # First tick logs exactly ONE error (not two!) and records backoff
    b1 = mgr.bootstrap_auto_start_daemons(apply_backoff=True, now_monotonic=2000.0)
    assert len(b1["errors"]) == 1
    assert b1["backed_off"] == []

    # Second tick 10s later MUST back off instead of retrying missing binary every cycle
    b2 = mgr.bootstrap_auto_start_daemons(apply_backoff=True, now_monotonic=2010.0)
    assert b2["errors"] == []
    assert len(b2["backed_off"]) == 1
    assert b2["backed_off"][0]["plugin_id"] == "demo-missing-bin"

    # Upgrading to a working version MUST clear backoff immediately
    fixed_src = _create_daemon_plugin(
        tmp_path / "src_fixed",
        plugin_id="demo-missing-bin",
        namespace="demo.missing",
        auto_start=True,
    )
    try:
        mgr.install_from_local_dir(fixed_src)
        b3 = mgr.bootstrap_auto_start_daemons(apply_backoff=True, now_monotonic=2015.0)
        assert b3["started"] == ["demo-missing-bin"]
        assert b3["backed_off"] == []

        # While _daemon_lock is held by another thread (e.g. upgrade/stop in progress), supervisor skips cleanly
        mgr.stop_daemon("demo-missing-bin", clear_desired=False)
        acquired = threading.Event()
        release = threading.Event()

        def _hold_lock() -> None:
            with mgr._daemon_lock("demo-missing-bin"):
                acquired.set()
                release.wait(timeout=5.0)

        t = threading.Thread(target=_hold_lock)
        t.start()
        assert acquired.wait(timeout=2.0)
        try:
            b_busy = mgr.bootstrap_auto_start_daemons(apply_backoff=False, now_monotonic=2020.0)
            assert b_busy["started"] == []
            assert mgr.daemon_status("demo-missing-bin")["running"] is False
        finally:
            release.set()
            t.join(timeout=2.0)
    finally:
        mgr.stop_daemon("demo-missing-bin")


def test_audio_library_upgrade_waits_for_late_objects_audio_and_inbox_surfaces_scandir_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib_dir = tmp_path / "lib_upgrade"
    _seed_library_db(lib_dir, [("rec-up-1", "2026-12-13T12:00:00Z", "Apple draft transcript.")])
    store = HubStore(tmp_path / "hub_up")
    sink = DirectHubSink(store)
    ckpts = HubCheckpointStore(store)
    col = AudioCollector(
        AudioPaths(library_dir=lib_dir, inbox_dir=tmp_path / "missing_inbox", icloud_recordings_dirs=[]),
        transcriber=_FakeTranscriber(),
        upgrade_apple_transcripts=True,
    )

    # Pass 1: audio file not yet in objects/rec-up-1/ -> emits Apple draft, keeps all_handled=False
    rep1 = col.sync(sink, ckpts)
    assert rep1.events_emitted == 1
    cp1 = ckpts.get("audio", f"library:{lib_dir / 'library.sqlite3'}")
    assert cp1 is not None and cp1["cursor"]["all_handled"] is False

    # Late-arriving audio lands in objects/rec-up-1/ without modifying library.sqlite3 -> Pass 2 MUST upgrade!
    obj_dir = lib_dir / "objects" / "rec-up-1"
    obj_dir.mkdir(parents=True)
    (obj_dir / "rec-up-1.m4a").write_bytes(b"REAL-AUDIO-BYTES")
    rep2 = col.sync(sink, ckpts)
    assert rep2.events_emitted == 1
    cp2 = ckpts.get("audio", f"library:{lib_dir / 'library.sqlite3'}")
    assert cp2 is not None and cp2["cursor"]["all_handled"] is True
    assert cp2["cursor"]["processed"]["rec-up-1"] == "asr:fake-sensevoice"

    # Unreadable inbox_dir scandir OSError must be surfaced in report.skipped_errors & report.errors
    bad_inbox = tmp_path / "bad_inbox"
    bad_inbox.mkdir()
    orig_scandir = os.scandir

    def fail_scandir(path: Any) -> Any:
        if Path(path) == bad_inbox:
            raise PermissionError("denied")
        return orig_scandir(path)

    monkeypatch.setattr(os, "scandir", fail_scandir)
    col_err = AudioCollector(
        AudioPaths(library_dir=tmp_path / "missing_lib", inbox_dir=bad_inbox, icloud_recordings_dirs=[]),
        asr_mode="existing_only",
    )
    rep_err = col_err.sync(sink, ckpts)
    assert rep_err.skipped_errors == 1
    assert any("inbox-scan: PermissionError" in e for e in rep_err.errors)
