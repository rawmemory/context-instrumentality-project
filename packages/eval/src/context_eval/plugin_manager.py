"""Platform-neutral Connector Plugin Protocol v1 & Local Plugin Manager for Raw Memory.

Decouples third-party platform integrations (IM clients, social feeds, note apps, etc.)
from the core Raw Memory engine — similar to Magpie / Raycast / Obsidian community plugins:
  - Installed plugins live under `<data_dir>/plugins/<plugin_id>/` with a strict `manifest.json`.
  - Plugins push events strictly via the local open bus (`POST /api/v2/events/batch`).
  - Core NEVER bundles third-party platform code, trademarks, or hardcoded registry URLs.
  - Supports 3 user installation flows (`.rmplugin`/`.zip` upload, local folder, URL/Git/Community Registry)
    plus built-in authoring tools (`scaffold`, `validate`, `pack` -> `.rmplugin` + SHA-256 + registry PR entry).
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import platform
import re
import shutil
import signal
import sqlite3
import stat
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from context_hub.atomic_io import atomic_write_json, read_json_dict_safe
from context_hub.models import now_ms

PLUGIN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")
SOURCE_NS_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)*$")
MAX_UPLOAD_BYTES = 50 * 1024 * 1024  # 50 MB


class PluginSettingField(BaseModel):
    key: str = Field(..., min_length=1, max_length=80)
    type: Literal["boolean", "string", "text", "string_list", "select"] = "boolean"
    label: str = Field(..., min_length=1, max_length=160)
    description: str = Field(default="", max_length=400)
    default: Any = None
    group: str = Field(default="采集设置", max_length=80)
    options: list[dict[str, str]] = Field(default_factory=list)


class PluginDaemonSpec(BaseModel):
    command: list[str] = Field(..., min_length=1, max_length=8)
    args: list[str] = Field(default_factory=list, max_length=32)
    permissions_hint: str = Field(default="", max_length=400)
    auto_start: bool = False


class PluginActionSpec(BaseModel):
    id: str = Field(..., min_length=1, max_length=64)
    label: str = Field(..., min_length=1, max_length=80)
    description: str = Field(default="", max_length=240)
    command: list[str] = Field(..., min_length=1, max_length=8)
    args: list[str] = Field(default_factory=list, max_length=32)


class ConnectorManifest(BaseModel):
    schema_version: Literal[1] = 1
    id: str = Field(..., min_length=2, max_length=64)
    name: str = Field(..., min_length=1, max_length=120)
    version: str = Field(default="0.1.0", min_length=1, max_length=40)
    author: str = Field(default="Community", max_length=120)
    license: str = Field(default="MIT", max_length=60)
    homepage: str = Field(default="", max_length=400)
    repository: str = Field(default="", max_length=400)
    description: str = Field(default="", max_length=600)
    disclaimer: str = Field(default="", max_length=800)
    source_namespace: str = Field(..., min_length=2, max_length=100)
    icon: Literal["chat", "rss", "globe", "mail", "calendar", "doc", "tasks", "code", "plug"] = "plug"
    default_privacy: Literal["local_only", "redacted", "shareable"] = "local_only"
    ui_views: list[
        Literal["im_threads", "social_feed", "article_reader", "other_feeds", "raw_stream"]
    ] = Field(default_factory=lambda: ["raw_stream"])
    surface_labels: dict[str, str] = Field(default_factory=dict)
    capabilities: list[str] = Field(default_factory=list)
    platforms: list[str] = Field(default_factory=lambda: ["darwin", "linux", "win32"])
    config_file: str = Field(default="", max_length=200)
    settings_schema: list[PluginSettingField] = Field(default_factory=list)
    daemon: PluginDaemonSpec | None = None
    actions: list[PluginActionSpec] = Field(default_factory=list)

    @field_validator("id")
    @classmethod
    def _check_id(cls, v: str) -> str:
        s = v.strip().lower()
        if not PLUGIN_ID_RE.match(s):
            raise ValueError(f"Invalid plugin id '{v}': use lowercase letters, digits, '.', '-', '_'")
        return s

    @field_validator("source_namespace")
    @classmethod
    def _check_source(cls, v: str) -> str:
        s = v.strip().lower()
        if not SOURCE_NS_RE.match(s):
            raise ValueError(
                f"Invalid source_namespace '{v}': expected lowercase identifier or 'a.b' namespace"
            )
        return s

    @field_validator("config_file")
    @classmethod
    def _check_config_file(cls, v: str) -> str:
        s = v.strip()
        if not s:
            return ""
        p = Path(s)
        if p.is_absolute() or ".." in p.parts:
            raise ValueError("config_file must be a safe relative path without '..'")
        return s


def _safe_rel_path(member: str) -> Path:
    """Reject Zip-Slip absolute paths or '..' segments."""
    norm = member.replace("\\", "/").lstrip("/")
    p = Path(norm)
    if not norm or p.is_absolute() or ".." in p.parts:
        raise ValueError(f"Unsafe archive path: {member}")
    return p


def _pid_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _verify_pid_matches_plugin(
    pid: int,
    *,
    plugin_id: str,
    plugin_dir: Path,
    expected_cmd: list[str] | None = None,
) -> bool | None:
    """Verify via OS process table that `pid` actually belongs to this plugin (prevents PID-reuse mis-kills).

    Returns:
      - True: process is alive and confirmed to belong to this plugin.
      - False: process is dead OR confirmed to be an unrelated process.
      - None: process is alive, but OS inspection failed/timed out (indeterminate; callers MUST NOT unlink PID file).
    """
    if not _pid_is_alive(pid):
        return False
    if platform.system().lower() not in {"darwin", "linux"} or not shutil.which("ps"):
        return True
    try:
        proc = subprocess.run(
            ["ps", "-p", str(pid), "-o", "command="],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
    except Exception:
        return None if _pid_is_alive(pid) else False
    if proc.returncode != 0:
        return None if _pid_is_alive(pid) else False
    cmdline = (proc.stdout or "").strip()
    if not cmdline:
        return None if _pid_is_alive(pid) else False
    cmdline_low = cmdline.lower()
    if str(plugin_dir).lower() in cmdline_low or plugin_id.lower() in cmdline_low:
        return True
    if expected_cmd:
        exe_name = Path(expected_cmd[0]).name.lower()
        exe_stem = Path(expected_cmd[0]).stem.lower()
        # Check whether an explicit distinctive argument (e.g. script path or marker) AND executable family match
        non_flag_args = [a for a in expected_cmd[1:] if len(a) >= 4 and not a.startswith("-")]
        if (
            non_flag_args
            and any(a.lower() in cmdline_low for a in non_flag_args)
            and (not exe_stem or exe_stem in cmdline_low or exe_name in cmdline_low or "python" in cmdline_low)
        ):
            return True
        if (
            exe_name
            and exe_name not in {"python", "python3", "sh", "bash", "zsh", "node", "env"}
            and exe_name in cmdline_low
        ):
            return True
    return False


def _pid_matches_plugin(
    pid: int,
    *,
    plugin_id: str,
    plugin_dir: Path,
    expected_cmd: list[str] | None = None,
) -> bool:
    """Boolean wrapper around `_verify_pid_matches_plugin` (returns True only when positively verified)."""
    return _verify_pid_matches_plugin(
        pid,
        plugin_id=plugin_id,
        plugin_dir=plugin_dir,
        expected_cmd=expected_cmd,
    ) is True


def _platform_key() -> str:
    sys_name = platform.system().lower()
    if sys_name == "darwin":
        return "darwin"
    if sys_name == "windows":
        return "win32"
    return "linux"


class PluginManager:
    """Manages community Connector plugins under `<data_dir>/plugins/`."""

    def __init__(self, data_dir: Path) -> None:
        self.root = Path(data_dir).expanduser()
        self.plugins_dir = self.root / "plugins"
        self.logs_dir = self.root / "logs"
        self.state_path = self.plugins_dir / "plugins_state.json"

    def _ensure_dirs(self) -> None:
        self.plugins_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.logs_dir.mkdir(parents=True, exist_ok=True, mode=0o700)

    def _load_state(self) -> dict[str, Any]:
        default: dict[str, Any] = {
            "enabled": {},
            "meta": {},
            "registries": [],
            "_corrupt": False,
        }
        if not self.state_path.is_file():
            return default
        obj, is_corrupt = read_json_dict_safe(self.state_path)
        if is_corrupt or not isinstance(obj, dict):
            return {**default, "_corrupt": True}
        return {
            "enabled": dict(obj.get("enabled") or {}),
            "meta": dict(obj.get("meta") or {}),
            "registries": list(obj.get("registries") or []),
            "_corrupt": False,
        }

    def _is_enabled(self, plugin_id: str, state: dict[str, Any] | None = None) -> bool:
        st = state if state is not None else self._load_state()
        if st.get("_corrupt"):
            return False
        return bool(st["enabled"].get(plugin_id, False))

    def _save_state(self, state: dict[str, Any]) -> None:
        self._ensure_dirs()
        clean = {k: v for k, v in state.items() if not k.startswith("_")}
        atomic_write_json(self.state_path, clean, mode=0o600)

    def _plugin_dir(self, plugin_id: str) -> Path:
        if not PLUGIN_ID_RE.match(plugin_id):
            raise ValueError(f"Invalid plugin id: {plugin_id}")
        return self.plugins_dir / plugin_id

    def _load_manifest(self, plugin_dir: Path) -> ConnectorManifest:
        mpath = plugin_dir / "manifest.json"
        if not mpath.is_file():
            raise FileNotFoundError(f"manifest.json not found in {plugin_dir}")
        data = json.loads(mpath.read_text(encoding="utf-8"))
        return ConnectorManifest.model_validate(data)

    def resolve_config_path(self, manifest: ConnectorManifest) -> Path:
        if manifest.config_file:
            return self.root / manifest.config_file
        return self.root / "plugin_configs" / f"{manifest.id}.json"

    def _migrate_legacy_config_if_needed(self, manifest: ConnectorManifest, pdir: Path | None = None) -> Path:
        cfg_path = self.resolve_config_path(manifest)
        if manifest.config_file or cfg_path.is_file():
            return cfg_path
        legacy_dir = pdir if pdir is not None else self._plugin_dir(manifest.id)
        legacy_path = legacy_dir / "config.json"
        if legacy_path.is_file():
            raw, is_corrupt = read_json_dict_safe(legacy_path)
            if not is_corrupt and isinstance(raw, dict):
                cfg_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                atomic_write_json(cfg_path, raw, mode=0o600)
        return cfg_path

    def get_config(self, plugin_id: str) -> dict[str, Any]:
        pdir = self._plugin_dir(plugin_id)
        manifest = self._load_manifest(pdir)
        cfg_path = self._migrate_legacy_config_if_needed(manifest, pdir)
        defaults = {f.key: f.default for f in manifest.settings_schema if f.default is not None}
        if not cfg_path.is_file():
            return defaults
        raw, _ = read_json_dict_safe(cfg_path)
        if isinstance(raw, dict):
            return {**defaults, **raw}
        return defaults

    def save_config(self, plugin_id: str, updates: dict[str, Any]) -> dict[str, Any]:
        pdir = self._plugin_dir(plugin_id)
        manifest = self._load_manifest(pdir)
        cfg_path = self._migrate_legacy_config_if_needed(manifest, pdir)
        cfg_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        existing: dict[str, Any] = {}
        loaded, _ = read_json_dict_safe(cfg_path)
        if isinstance(loaded, dict):
            existing = loaded
        merged = {**existing, **updates}
        atomic_write_json(cfg_path, merged, mode=0o600)
        return merged

    def _pid_file(self, plugin_id: str) -> Path:
        return self._plugin_dir(plugin_id) / ".daemon.pid"

    def _read_pid_record(self, plugin_id: str) -> tuple[int | None, list[str] | None]:
        pid_path = self._pid_file(plugin_id)
        if not pid_path.is_file():
            return None, None
        try:
            raw = pid_path.read_text(encoding="utf-8").strip()
            if not raw:
                return None, None
            if raw.startswith("{"):
                rec = json.loads(raw)
                pid = int(rec.get("pid") or 0)
                cmd = rec.get("cmd")
                return (pid if pid > 0 else None), (list(cmd) if isinstance(cmd, list) else None)
            pid = int(raw)
            return (pid if pid > 0 else None), None
        except (OSError, ValueError, TypeError):
            return None, None

    def _log_file(self, plugin_id: str) -> Path:
        return self.logs_dir / f"plugin_{plugin_id}.log"

    def read_daemon_pid_fast(self, plugin_id: str) -> tuple[int | None, bool]:
        """Side-effect-free, zero-fork liveness probe for monitoring endpoints (never unlinks PID files)."""
        pid, _ = self._read_pid_record(plugin_id)
        if pid is None:
            return None, False
        alive = _pid_is_alive(pid)
        return (pid if alive else None), alive

    def daemon_status(self, plugin_id: str, *, cleanup_stale: bool = True) -> dict[str, Any]:
        pdir = self._plugin_dir(plugin_id)
        if not pdir.is_dir():
            return {"configured": False, "running": False, "pid": None}
        manifest = self._load_manifest(pdir)
        if manifest.daemon is None:
            return {"configured": False, "running": False, "pid": None}
        pid_path = self._pid_file(plugin_id)
        pid, recorded_cmd = self._read_pid_record(plugin_id)
        running = False
        if pid is not None:
            expected_cmd = recorded_cmd or [*manifest.daemon.command, *manifest.daemon.args]
            verdict = _verify_pid_matches_plugin(
                pid,
                plugin_id=plugin_id,
                plugin_dir=pdir,
                expected_cmd=expected_cmd,
            )
            if verdict is True or verdict is None:
                # True = verified alive; None = process alive but `ps` timed out -> never delete live PID file
                running = True
            else:
                if cleanup_stale:
                    cur_pid, _ = self._read_pid_record(plugin_id)
                    if cur_pid == pid:
                        pid_path.unlink(missing_ok=True)
                pid = None
        return {
            "configured": True,
            "running": running,
            "pid": pid,
            "log_path": str(self._log_file(plugin_id)),
            "permissions_hint": manifest.daemon.permissions_hint,
        }

    def _resolve_command_tokens(
        self,
        plugin_dir: Path,
        manifest: ConnectorManifest,
        tokens: list[str],
        *,
        workbench_url: str,
    ) -> list[str]:
        cfg_path = self.resolve_config_path(manifest)
        subs = {
            "{plugin_dir}": str(plugin_dir),
            "{data_dir}": str(self.root),
            "{workbench_url}": workbench_url.rstrip("/"),
            "{config_path}": str(cfg_path),
            "{source_namespace}": manifest.source_namespace,
        }
        resolved: list[str] = []
        for idx, tok in enumerate(tokens):
            val = tok
            for k, v in subs.items():
                val = val.replace(k, v)
            if idx == 0:
                rel_cand = plugin_dir / val
                if not Path(val).is_absolute() and rel_cand.exists():
                    val = str(rel_cand)
            resolved.append(val)
        return resolved

    def start_daemon(self, plugin_id: str, *, workbench_url: str = "http://127.0.0.1:8765") -> dict[str, Any]:
        self._ensure_dirs()
        pdir = self._plugin_dir(plugin_id)
        manifest = self._load_manifest(pdir)
        if not self._is_enabled(plugin_id):
            raise PermissionError(f"Plugin '{plugin_id}' is disabled; enable it before starting its daemon")
        if manifest.daemon is None:
            raise ValueError(f"Plugin '{plugin_id}' does not declare a background daemon")
        st = self.daemon_status(plugin_id)
        if st["running"]:
            return {"ok": True, "already_running": True, **st}

        cfg_path = self._migrate_legacy_config_if_needed(manifest, pdir)
        cmd = self._resolve_command_tokens(
            pdir,
            manifest,
            [*manifest.daemon.command, *manifest.daemon.args],
            workbench_url=workbench_url,
        )
        exe = Path(cmd[0])
        if exe.is_file() and not os.access(exe, os.X_OK):
            exe.chmod(exe.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP)
        if not (exe.is_file() or shutil.which(cmd[0])):
            raise FileNotFoundError(
                f"Plugin daemon executable not found: {cmd[0]} (build or install plugin binary first)"
            )

        log_path = self._log_file(plugin_id)
        env = {
            **os.environ,
            "RAW_MEMORY_DATA_DIR": str(self.root),
            "RAW_MEMORY_WORKBENCH_URL": workbench_url.rstrip("/"),
            "RAW_MEMORY_PLUGIN_DIR": str(pdir),
            "RAW_MEMORY_PLUGIN_CONFIG": str(cfg_path),
            "PYTHONUNBUFFERED": "1",
        }
        with log_path.open("a", encoding="utf-8") as log_fh:
            proc = subprocess.Popen(
                cmd,
                cwd=str(pdir),
                stdin=subprocess.DEVNULL,
                stdout=log_fh,
                stderr=log_fh,
                env=env,
                start_new_session=True,
            )
        atomic_write_json(
            self._pid_file(plugin_id),
            {"pid": proc.pid, "cmd": cmd, "started_at_ms": now_ms()},
            mode=0o600,
        )
        return {"ok": True, "already_running": False, **self.daemon_status(plugin_id)}

    def stop_daemon(self, plugin_id: str) -> dict[str, Any]:
        pdir = self._plugin_dir(plugin_id)
        pid_path = self._pid_file(plugin_id)
        stopped_pid: int | None = None
        still_alive = False
        pid, recorded_cmd = self._read_pid_record(plugin_id)
        if pid is not None:
            expected_cmd = recorded_cmd
            if expected_cmd is None and pdir.is_dir():
                with contextlib.suppress(Exception):
                    manifest = self._load_manifest(pdir)
                    if manifest.daemon is not None:
                        expected_cmd = [*manifest.daemon.command, *manifest.daemon.args]
            verdict = _verify_pid_matches_plugin(
                pid,
                plugin_id=plugin_id,
                plugin_dir=pdir,
                expected_cmd=expected_cmd,
            )
            if verdict is True:
                with contextlib.suppress(OSError):
                    os.kill(pid, signal.SIGTERM)
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline and _pid_is_alive(pid):
                    time.sleep(0.05)
                if _pid_is_alive(pid):
                    still_alive = True
                else:
                    stopped_pid = pid
            elif verdict is None:
                still_alive = True
        if still_alive:
            return {
                "ok": False,
                "error": "Timed out waiting for plugin daemon to exit",
                "stopped_pid": None,
                **self.daemon_status(plugin_id, cleanup_stale=False),
            }
        cur_pid, _ = self._read_pid_record(plugin_id)
        if cur_pid == pid or pid is None:
            pid_path.unlink(missing_ok=True)
        return {"ok": True, "stopped_pid": stopped_pid, **self.daemon_status(plugin_id, cleanup_stale=False)}

    def run_action(
        self,
        plugin_id: str,
        action_id: str,
        *,
        workbench_url: str = "http://127.0.0.1:8765",
        timeout_s: float = 30.0,
    ) -> dict[str, Any]:
        pdir = self._plugin_dir(plugin_id)
        manifest = self._load_manifest(pdir)
        if not self._is_enabled(plugin_id):
            raise PermissionError(f"Plugin '{plugin_id}' is disabled; enable it before running actions")
        act = next((a for a in manifest.actions if a.id == action_id), None)
        if act is None:
            raise KeyError(f"Unknown action '{action_id}' for plugin '{plugin_id}'")
        cfg_path = self._migrate_legacy_config_if_needed(manifest, pdir)
        cmd = self._resolve_command_tokens(
            pdir,
            manifest,
            [*act.command, *act.args],
            workbench_url=workbench_url,
        )
        env = {
            **os.environ,
            "RAW_MEMORY_DATA_DIR": str(self.root),
            "RAW_MEMORY_WORKBENCH_URL": workbench_url.rstrip("/"),
            "RAW_MEMORY_PLUGIN_DIR": str(pdir),
            "RAW_MEMORY_PLUGIN_CONFIG": str(cfg_path),
        }
        proc = subprocess.run(
            cmd,
            cwd=str(pdir),
            capture_output=True,
            text=True,
            timeout=timeout_s,
            env=env,
            check=False,
        )
        return {
            "ok": proc.returncode == 0,
            "action_id": action_id,
            "returncode": proc.returncode,
            "stdout": (proc.stdout or "")[-4000:],
            "stderr": (proc.stderr or "")[-2000:],
        }

    def _source_event_counts(self) -> dict[str, dict[str, int]]:
        db_path = self.root / "hub.sqlite3"
        out: dict[str, dict[str, int]] = {}
        if not db_path.is_file():
            return out
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            for src, total, shareable, local_only in conn.execute(
                """SELECT source,
                          COUNT(*) AS total,
                          SUM(CASE WHEN privacy_tier != 'local_only' THEN 1 ELSE 0 END) AS shareable,
                          SUM(CASE WHEN privacy_tier = 'local_only' THEN 1 ELSE 0 END) AS local_only
                   FROM raw_events
                   WHERE deleted = 0
                   GROUP BY source"""
            ).fetchall():
                out[str(src)] = {
                    "total": int(total or 0),
                    "shareable": int(shareable or 0),
                    "local_only": int(local_only or 0),
                }
        finally:
            conn.close()
        return out

    @staticmethod
    def _read_log_tail(path: Path, *, max_lines: int = 25, max_bytes: int = 16384) -> str:
        try:
            with path.open("rb") as fh:
                fh.seek(0, os.SEEK_END)
                size = fh.tell()
                if size <= 0:
                    return ""
                offset = max(0, size - max_bytes)
                fh.seek(offset)
                chunk = fh.read()
            text = chunk.decode("utf-8", errors="replace")
            lines = text.splitlines()
            if offset > 0 and len(lines) > 1:
                lines = lines[1:]
            return "\n".join(lines[-max_lines:])
        except OSError:
            return ""

    def _serialize_plugin(
        self,
        pdir: Path,
        manifest: ConnectorManifest,
        state: dict[str, Any],
        counts_map: dict[str, dict[str, int]],
    ) -> dict[str, Any]:
        enabled = self._is_enabled(manifest.id, state)
        meta = state["meta"].get(manifest.id) or {}
        dstat = self.daemon_status(manifest.id, cleanup_stale=False)
        lpath = self._log_file(manifest.id)
        log_tail = self._read_log_tail(lpath, max_lines=25) if lpath.is_file() else ""
        return {
            **manifest.model_dump(),
            "enabled": enabled,
            "install_dir": str(pdir),
            "config_path": str(self.resolve_config_path(manifest)),
            "config": self.get_config(manifest.id),
            "daemon_status": dstat,
            "log_tail": log_tail,
            "counts": counts_map.get(manifest.source_namespace, {"total": 0, "shareable": 0, "local_only": 0}),
            "platform_supported": _platform_key() in manifest.platforms,
            "installed_at_ms": int(meta.get("installed_at_ms") or 0),
            "origin": str(meta.get("origin") or "local"),
            "sha256": str(meta.get("sha256") or ""),
        }

    def list_plugins(
        self,
        *,
        counts_map: dict[str, dict[str, int]] | None = None,
    ) -> list[dict[str, Any]]:
        if not self.plugins_dir.is_dir():
            return []
        state = self._load_state()
        eff_counts = counts_map if counts_map is not None else self._source_event_counts()
        out: list[dict[str, Any]] = []
        for entry in sorted(self.plugins_dir.iterdir()):
            if not entry.is_dir() or not (entry / "manifest.json").is_file():
                continue
            try:
                manifest = self._load_manifest(entry)
                out.append(self._serialize_plugin(entry, manifest, state, eff_counts))
            except Exception:
                continue
        return out

    def get_plugin(self, plugin_id: str) -> dict[str, Any]:
        pdir = self._plugin_dir(plugin_id)
        manifest = self._load_manifest(pdir)
        state = self._load_state()
        counts_map = self._source_event_counts()
        return self._serialize_plugin(pdir, manifest, state, counts_map)

    def get_plugin_by_source(self, source_namespace: str) -> dict[str, Any] | None:
        for p in self.list_plugins():
            if p["source_namespace"] == source_namespace:
                return p
        return None

    def source_label_map(self) -> dict[str, str]:
        """Fast manifest-only map `{source_namespace: display_name}` with zero SQLite queries."""
        if not self.plugins_dir.is_dir():
            return {}
        out: dict[str, str] = {}
        for child in sorted(self.plugins_dir.iterdir()):
            mpath = child / "manifest.json"
            if not child.is_dir() or not mpath.is_file():
                continue
            with contextlib.suppress(OSError, ValueError):
                raw = json.loads(mpath.read_text(encoding="utf-8"))
                ns = str(raw.get("source_namespace") or "").strip().lower()
                name = str(raw.get("name") or "").strip()
                if ns and name:
                    out[ns] = name
        return out

    def set_enabled(self, plugin_id: str, enabled: bool) -> dict[str, Any]:
        pdir = self._plugin_dir(plugin_id)
        self._load_manifest(pdir)
        if not enabled:
            self.stop_daemon(plugin_id)
        state = self._load_state()
        state["enabled"][plugin_id] = bool(enabled)
        self._save_state(state)
        return self.get_plugin(plugin_id)

    def uninstall_plugin(self, plugin_id: str) -> dict[str, Any]:
        pdir = self._plugin_dir(plugin_id)
        if not pdir.is_dir():
            raise FileNotFoundError(f"Plugin '{plugin_id}' is not installed")
        self.stop_daemon(plugin_id)
        shutil.rmtree(pdir)
        state = self._load_state()
        state["enabled"].pop(plugin_id, None)
        state["meta"].pop(plugin_id, None)
        self._save_state(state)
        return {"ok": True, "uninstalled": plugin_id}

    def install_from_zip_bytes(
        self,
        raw_bytes: bytes,
        *,
        origin: str = "upload",
    ) -> dict[str, Any]:
        if len(raw_bytes) > MAX_UPLOAD_BYTES:
            raise ValueError(f"Plugin package exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit")
        sha256 = hashlib.sha256(raw_bytes).hexdigest()
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            names = [n for n in zf.namelist() if n and not n.startswith("__MACOSX/")]
            if not names:
                raise ValueError("Empty plugin archive")
            for n in names:
                _safe_rel_path(n)

            # Locate manifest.json at archive root or inside a single top-level directory
            strip_prefix = ""
            if "manifest.json" in names:
                manifest_raw = zf.read("manifest.json")
            else:
                top_candidates = [n for n in names if n.endswith("/manifest.json") and n.count("/") == 1]
                if not top_candidates:
                    raise ValueError("Archive does not contain a root manifest.json")
                strip_prefix = top_candidates[0].rsplit("manifest.json", 1)[0]
                manifest_raw = zf.read(top_candidates[0])

            manifest = ConnectorManifest.model_validate(json.loads(manifest_raw.decode("utf-8")))
            self._ensure_dirs()
            target_dir = self._plugin_dir(manifest.id)
            if target_dir.is_dir():
                self.stop_daemon(manifest.id)
                self._migrate_legacy_config_if_needed(manifest, target_dir)
            with tempfile.TemporaryDirectory(prefix="rm_plug_ext_") as tmp:
                stage = Path(tmp) / manifest.id
                stage.mkdir(parents=True, exist_ok=True)
                for info in zf.infolist():
                    name = info.filename
                    if not name or name.startswith("__MACOSX/"):
                        continue
                    if strip_prefix:
                        if not name.startswith(strip_prefix):
                            continue
                        rel_str = name[len(strip_prefix):]
                    else:
                        rel_str = name
                    if not rel_str or rel_str.endswith("/"):
                        continue
                    rel = _safe_rel_path(rel_str)
                    dst = stage / rel
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info, "r") as src_fh, dst.open("wb") as dst_fh:
                        shutil.copyfileobj(src_fh, dst_fh)
                    unix_mode = (info.external_attr >> 16) & 0o777
                    if unix_mode & 0o111 or (rel.parts and rel.parts[0] == "bin") or rel.suffix == ".sh":
                        dst.chmod(dst.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP)

                # Safe rollback-protected swap into plugins/<id>
                backup_dir: Path | None = None
                if target_dir.exists():
                    backup_dir = target_dir.with_name(f".{manifest.id}.bak-{now_ms()}")
                    target_dir.rename(backup_dir)
                try:
                    shutil.move(str(stage), str(target_dir))
                except Exception:
                    if backup_dir is not None and backup_dir.exists() and not target_dir.exists():
                        backup_dir.rename(target_dir)
                    raise
                if backup_dir is not None and backup_dir.exists():
                    shutil.rmtree(backup_dir, ignore_errors=True)

        state = self._load_state()
        state["enabled"][manifest.id] = True
        state["meta"][manifest.id] = {
            "installed_at_ms": now_ms(),
            "origin": origin,
            "sha256": sha256,
        }
        self._save_state(state)
        return self.get_plugin(manifest.id)

    def install_from_local_dir(self, source_dir: Path, *, origin: str | None = None) -> dict[str, Any]:
        src = Path(source_dir).expanduser().resolve()
        if not src.is_dir():
            raise FileNotFoundError(f"Plugin directory not found: {src}")
        manifest = self._load_manifest(src)
        self._ensure_dirs()
        target_dir = self._plugin_dir(manifest.id)
        if target_dir.resolve() == src:
            self._migrate_legacy_config_if_needed(manifest, target_dir)
            state = self._load_state()
            state["enabled"][manifest.id] = True
            state["meta"].setdefault(manifest.id, {"installed_at_ms": now_ms(), "origin": origin or "local"})
            self._save_state(state)
            return self.get_plugin(manifest.id)
        if target_dir.is_dir():
            self.stop_daemon(manifest.id)
            self._migrate_legacy_config_if_needed(manifest, target_dir)

        ignore = shutil.ignore_patterns(".git", ".build", "__pycache__", "*.pyc", "dist", ".DS_Store")
        with tempfile.TemporaryDirectory(prefix="rm_plug_local_") as tmp:
            stage = Path(tmp) / manifest.id
            shutil.copytree(src, stage, ignore=ignore)
            # Ensure bin/* and *.sh stay executable
            for p in stage.rglob("*"):
                if p.is_file() and ((p.parent.name == "bin") or p.suffix == ".sh"):
                    p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP)

            backup_dir: Path | None = None
            if target_dir.exists():
                backup_dir = target_dir.with_name(f".{manifest.id}.bak-{now_ms()}")
                target_dir.rename(backup_dir)
            try:
                shutil.move(str(stage), str(target_dir))
            except Exception:
                if backup_dir is not None and backup_dir.exists() and not target_dir.exists():
                    backup_dir.rename(target_dir)
                raise
            if backup_dir is not None and backup_dir.exists():
                shutil.rmtree(backup_dir, ignore_errors=True)

        state = self._load_state()
        state["enabled"][manifest.id] = True
        state["meta"][manifest.id] = {
            "installed_at_ms": now_ms(),
            "origin": origin or str(src),
            "sha256": "",
        }
        self._save_state(state)
        return self.get_plugin(manifest.id)

    def install_from_url(self, url: str) -> dict[str, Any]:
        u = url.strip()
        if not u:
            raise ValueError("URL is required")
        # Local path convenience
        local_p = Path(u).expanduser()
        if local_p.is_dir():
            return self.install_from_local_dir(local_p, origin=str(local_p))
        if local_p.is_file() and local_p.suffix.lower() in {".rmplugin", ".zip"}:
            return self.install_from_zip_bytes(local_p.read_bytes(), origin=str(local_p))

        if not (u.startswith("https://") or u.startswith("http://")):
            raise ValueError("Only https://, http://, or local directory/.rmplugin paths are supported")

        if u.lower().endswith((".rmplugin", ".zip")):
            req = urllib.request.Request(u, headers={"User-Agent": "RawMemory-PluginHost/1.0"})
            with urllib.request.urlopen(req, timeout=30.0) as resp:
                raw = resp.read(MAX_UPLOAD_BYTES + 1)
            return self.install_from_zip_bytes(raw, origin=u)

        # Treat as Git repository URL
        if not shutil.which("git"):
            raise RuntimeError("git is required to install plugins from a Git repository URL")
        with tempfile.TemporaryDirectory(prefix="rm_plug_git_") as tmp:
            clone_dir = Path(tmp) / "repo"
            proc = subprocess.run(
                ["git", "clone", "--depth", "1", u, str(clone_dir)],
                capture_output=True,
                text=True,
                timeout=45.0,
                check=False,
            )
            if proc.returncode != 0:
                raise RuntimeError(f"git clone failed: {(proc.stderr or proc.stdout).strip()[:300]}")
            return self.install_from_local_dir(clone_dir, origin=u)

    # ---------------- Community Registry Subscriptions (Magpie / Obsidian Style) ----------------
    def list_registries(self) -> list[dict[str, Any]]:
        return list(self._load_state().get("registries") or [])

    def add_registry(self, url: str, name: str = "") -> dict[str, Any]:
        u = url.strip()
        if not u:
            raise ValueError("Registry URL is required")
        catalog = self.fetch_registry_catalog(u)
        reg_name = name.strip() or str(catalog.get("name") or u)
        state = self._load_state()
        regs = [r for r in state["registries"] if r.get("url") != u]
        entry = {
            "url": u,
            "name": reg_name,
            "description": str(catalog.get("description") or ""),
            "plugin_count": len(catalog.get("plugins") or []),
            "added_at_ms": now_ms(),
        }
        regs.append(entry)
        state["registries"] = regs
        self._save_state(state)
        return {"ok": True, "registry": entry, "catalog": catalog}

    def remove_registry(self, url: str) -> dict[str, Any]:
        state = self._load_state()
        state["registries"] = [r for r in state["registries"] if r.get("url") != url]
        self._save_state(state)
        return {"ok": True, "registries": state["registries"]}

    _REGISTRY_CACHE_LOCK = threading.Lock()
    _REGISTRY_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
    _REGISTRY_CACHE_TTL_SEC = 300.0

    def fetch_registry_catalog(self, url: str, *, force_refresh: bool = False) -> dict[str, Any]:
        u = url.strip()
        p = Path(u).expanduser()
        if p.is_file():
            obj = json.loads(p.read_text(encoding="utf-8"))
        elif u.startswith("https://") or u.startswith("http://"):
            now_mono = time.monotonic()
            cached_entry: tuple[float, dict[str, Any]] | None = None
            with self._REGISTRY_CACHE_LOCK:
                cached_entry = self._REGISTRY_CACHE.get(u)
                if (
                    cached_entry is not None
                    and not force_refresh
                    and (now_mono - cached_entry[0]) < self._REGISTRY_CACHE_TTL_SEC
                ):
                    return cached_entry[1]
            req = urllib.request.Request(u, headers={"User-Agent": "RawMemory-PluginHost/1.0"})
            try:
                with urllib.request.urlopen(req, timeout=15.0) as resp:
                    obj = json.loads(resp.read(2 * 1024 * 1024).decode("utf-8"))
            except (OSError, urllib.error.URLError, TimeoutError):
                if cached_entry is not None:
                    return cached_entry[1]
                raise
            if not isinstance(obj, dict) or not isinstance(obj.get("plugins"), list):
                raise ValueError("Invalid community registry JSON: expected object with 'plugins' array")
            with self._REGISTRY_CACHE_LOCK:
                if len(self._REGISTRY_CACHE) >= 32 and u not in self._REGISTRY_CACHE:
                    oldest_key = min(self._REGISTRY_CACHE, key=lambda k: self._REGISTRY_CACHE[k][0])
                    self._REGISTRY_CACHE.pop(oldest_key, None)
                self._REGISTRY_CACHE[u] = (time.monotonic(), obj)
            return obj
        else:
            raise ValueError("Registry must be an https://, http://, or local JSON file path")
        if not isinstance(obj, dict) or not isinstance(obj.get("plugins"), list):
            raise ValueError("Invalid community registry JSON: expected object with 'plugins' array")
        return obj

    # ---------------- Authoring, Validation & Packaging Tools ("插件上传方法") ----------------
    @staticmethod
    def validate_plugin_dir(source_dir: Path) -> dict[str, Any]:
        src = Path(source_dir).expanduser().resolve()
        errors: list[str] = []
        warnings: list[str] = []
        manifest_dict: dict[str, Any] | None = None
        if not src.is_dir():
            return {"ok": False, "errors": [f"目录不存在：{src}"], "warnings": [], "manifest": None}
        mpath = src / "manifest.json"
        if not mpath.is_file():
            return {"ok": False, "errors": ["根目录缺少 manifest.json"], "warnings": [], "manifest": None}
        try:
            manifest = ConnectorManifest.model_validate(json.loads(mpath.read_text(encoding="utf-8")))
            manifest_dict = manifest.model_dump()
            if not manifest.disclaimer:
                warnings.append("建议在 manifest.json 中填写 disclaimer（社区免责声明）")
            if manifest.daemon:
                cmd0 = manifest.daemon.command[0]
                if not Path(cmd0).is_absolute() and not shutil.which(cmd0) and not (src / cmd0).exists():
                    warnings.append(f"daemon 可执行文件尚未构建：{cmd0}")
            for act in manifest.actions:
                cmd0 = act.command[0]
                if not Path(cmd0).is_absolute() and not shutil.which(cmd0) and not (src / cmd0).exists():
                    warnings.append(f"action '{act.id}' 依赖脚本/命令尚未找到：{cmd0}")
        except Exception as exc:
            errors.append(str(exc))
        return {"ok": len(errors) == 0, "errors": errors, "warnings": warnings, "manifest": manifest_dict}

    @staticmethod
    def pack_plugin_dir(source_dir: Path, out_dir: Path | None = None) -> dict[str, Any]:
        src = Path(source_dir).expanduser().resolve()
        check = PluginManager.validate_plugin_dir(src)
        if not check["ok"] or not check["manifest"]:
            raise ValueError("; ".join(check["errors"]) or "Invalid plugin directory")
        manifest = ConnectorManifest.model_validate(check["manifest"])
        target_out = Path(out_dir).expanduser().resolve() if out_dir else (src / "dist")
        target_out.mkdir(parents=True, exist_ok=True)
        pkg_name = f"{manifest.id}-v{manifest.version}.rmplugin"
        pkg_path = target_out / pkg_name

        skip_dirs = {".git", ".build", "__pycache__", "dist", ".pytest_cache", "node_modules"}
        with zipfile.ZipFile(pkg_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for item in sorted(src.rglob("*")):
                rel = item.relative_to(src)
                if any(part in skip_dirs for part in rel.parts) or item.name == ".DS_Store":
                    continue
                if item.is_file():
                    zinfo = zipfile.ZipInfo(str(rel))
                    mode = item.stat().st_mode
                    if (rel.parts and rel.parts[0] == "bin") or item.suffix == ".sh":
                        mode |= 0o111
                    zinfo.external_attr = (mode & 0xFFFF) << 16
                    zf.writestr(zinfo, item.read_bytes())

        raw_bytes = pkg_path.read_bytes()
        sha256 = hashlib.sha256(raw_bytes).hexdigest()
        repo = manifest.repository or f"https://github.com/<your-handle>/{manifest.id}"
        download_url = f"{repo.rstrip('/')}/releases/download/v{manifest.version}/{pkg_name}"
        registry_entry = {
            "id": manifest.id,
            "name": manifest.name,
            "version": manifest.version,
            "author": manifest.author,
            "description": manifest.description,
            "disclaimer": manifest.disclaimer,
            "source_namespace": manifest.source_namespace,
            "icon": manifest.icon,
            "default_privacy": manifest.default_privacy,
            "ui_views": manifest.ui_views,
            "platforms": manifest.platforms,
            "repository": repo,
            "download_url": download_url,
            "sha256": sha256,
        }
        (target_out / "registry-entry.json").write_text(
            json.dumps(registry_entry, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return {
            "ok": True,
            "package_path": str(pkg_path),
            "package_name": pkg_name,
            "bytes": len(raw_bytes),
            "sha256": sha256,
            "registry_entry": registry_entry,
            "warnings": check["warnings"],
        }

    @staticmethod
    def scaffold_plugin(
        target_dir: Path,
        *,
        plugin_id: str,
        name: str,
        source_namespace: str,
        author: str = "Community Author",
    ) -> dict[str, Any]:
        manifest = ConnectorManifest(
            id=plugin_id,
            name=name,
            version="0.1.0",
            author=author,
            description=f"社区连接器：{name}，通过本地 HTTP 协议将上下文写入 Raw Memory。",
            disclaimer="本插件为社区独立维护的非官方连接器，与原平台无任何官方关联。",
            source_namespace=source_namespace,
            icon="plug",
            default_privacy="local_only",
            ui_views=["im_threads"],
            capabilities=["paste_import", "archive_import"],
            settings_schema=[
                PluginSettingField(
                    key="enabled_auto_sync",
                    type="boolean",
                    label="启用自动同步",
                    description="按需启用本地增量同步（默认仅本机私密 local_only）",
                    default=True,
                )
            ],
            actions=[
                PluginActionSpec(
                    id="sync_once",
                    label="运行一次示例同步",
                    description="向本地 Raw Memory 总线推送一条示例事件",
                    command=["python3", "scripts/sync.py", "--endpoint", "{workbench_url}/api/v2/events/batch"],
                )
            ],
        )
        dst = Path(target_dir).expanduser().resolve()
        (dst / "scripts").mkdir(parents=True, exist_ok=True)
        (dst / "manifest.json").write_text(
            json.dumps(manifest.model_dump(), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        sync_py = f'''#!/usr/bin/env python3
"""Minimal starter connector pushing a standard event to Raw Memory's open local bus."""
import argparse
import json
import time
import urllib.request

def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--endpoint", default="http://127.0.0.1:8765/api/v2/events/batch")
    args = parser.parse_args()
    now_ms = int(time.time() * 1000)
    payload = {{
        "events": [
            {{
                "source": "{manifest.source_namespace}",
                "kind": "message",
                "t_start": now_ms,
                "actor": "demo",
                "content": {{"title": "{manifest.name} 示例", "text": "这是一条通过标准 Connector 协议推送的事件。"}},
                "context": {{"session_id": "demo_session_1", "session_name": "示例会话"}},
                "provenance": {{"connector": "{manifest.id}", "source_id": f"demo-{{now_ms}}"}},
                "privacy": {{"tier": "{manifest.default_privacy}"}},
            }}
        ]
    }}
    req = urllib.request.Request(
        args.endpoint,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={{"Content-Type": "application/json"}},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        print(resp.read().decode("utf-8"))

if __name__ == "__main__":
    main()
'''
        sync_path = dst / "scripts" / "sync.py"
        sync_path.write_text(sync_py, encoding="utf-8")
        sync_path.chmod(0o755)
        (dst / "README.md").write_text(
            f"# {manifest.name} (`{manifest.id}`)\n\n"
            f"> {manifest.disclaimer}\n\n"
            "## 安装使用\n"
            "1. 打开 Raw Memory 客户端 → 左侧栏「连接器」→「安装插件」\n"
            "2. 拖入 `.rmplugin` 包，或粘贴本仓库 Git URL / 本地目录路径即可安装。\n\n"
            "## 打包与上传到社区市场\n"
            "1. 在 Raw Memory「连接器 → 开发与上传插件」里校验并一键打包生成 `.rmplugin` 与 `registry-entry.json`；\n"
            "2. 在你的独立 GitHub 仓库创建 Release 并上传 `.rmplugin` 文件；\n"
            "3. 将 `registry-entry.json` 提交 PR 到社区连接器目录仓库即可供其他用户一键订阅安装。\n",
            encoding="utf-8",
        )
        return {"ok": True, "plugin_dir": str(dst), "manifest": manifest.model_dump()}
