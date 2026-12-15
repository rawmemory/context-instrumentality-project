"""Privacy-compliant opt-in anonymous Experience Improvement Program telemetry (REC-269).

Hard privacy invariants:
- Fail-closed default: disabled until the user explicitly opts in (`enabled=True`).
- Zero hardware/account/username hashing: `install_id` is a random local UUIDv4 generated
  only upon opt-in and rotatable or erasable at any time.
- Respects `DO_NOT_TRACK=1` and `RAWMEMORY_TELEMETRY_DISABLED=1` unconditionally.
- Strict allowlisted numeric/enum schema (`rm-telemetry/v1`): zero memory prose, file paths,
  URLs, project names, third-party connector names, or Vault secrets.
- Full local plaintext JSON preview (`GET /api/v1/telemetry/status`) shows the exact bytes
  that would be transmitted.
- Non-blocking single-flight daily heartbeat (at most 1 POST per UTC day), silent on offline.
"""

from __future__ import annotations

import contextlib
import json
import os
import platform
import sqlite3
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel

from context_hub.atomic_io import atomic_write_json, read_json_dict_safe
from context_hub.diagnostics_log import (
    package_version,
    read_mcp_daily_counters,
    read_recent_diagnostics,
)

from .agent_connect import get_agents_connect_status

DEFAULT_TELEMETRY_URL = "https://rawmemory.app/api/telemetry/daily"
TELEMETRY_CONFIG_FILENAME = "telemetry_config.json"

_ALLOW_SOURCES = frozenset({
    "ai_chat",
    "browser",
    "clipboard",
    "window",
    "audio",
    "calendar",
    "obsidian",
    "github",
    "notes",
    "connector",
    "manual",
})
_ALLOW_AGENTS = frozenset({
    "claude_code",
    "codex",
    "antigravity",
    "cursor",
    "windsurf",
    "gemini_cli",
    "opencode",
    "workbuddy",
    "deepseek_harness",
    "qclaw",
    "claude_desktop",
    "vscode",
    "zed",
    "other",
})
_ALLOW_HOST_MODES = frozenset({"app-owned", "launchagent", "standalone", "cli", "unknown"})
_ALLOW_OS = frozenset({"Darwin", "Linux", "Windows"})
_ALLOW_ARCH = frozenset({"arm64", "x86_64", "aarch64", "amd64"})

_SEND_LOCK = threading.Lock()
_IN_FLIGHT_KEYS: set[str] = set()
_LAST_CHECK_MONO: dict[str, float] = {}
_CHECK_COOLDOWN_S = 60.0
_CONFIG_LOCK = threading.RLock()


class TelemetryConfigPatchIn(BaseModel):
    enabled: bool | None = None
    invite_dismissed: bool | None = None
    reset_id: bool = False
    send_now: bool = False


def telemetry_config_path(data_dir: Path) -> Path:
    return Path(data_dir).expanduser() / TELEMETRY_CONFIG_FILENAME


def is_telemetry_env_disabled() -> bool:
    for key in ("RAWMEMORY_TELEMETRY_DISABLED", "DO_NOT_TRACK"):
        raw = os.environ.get(key, "").strip().lower()
        if raw in {"1", "true", "yes", "on"}:
            return True
    return False


def _utc_today_str() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d")


def _day_start_ms_utc(day_str: str) -> int:
    dt = datetime.strptime(day_str, "%Y-%m-%d").replace(tzinfo=UTC)
    return int(dt.timestamp() * 1000)


def _valid_uuid4(raw: Any) -> str:
    s = str(raw or "").strip().lower()
    if not s:
        return ""
    try:
        u = uuid.UUID(s)
        return str(u) if u.version == 4 else ""
    except ValueError:
        return ""


def load_telemetry_config(data_dir: Path) -> dict[str, Any]:
    """Read telemetry_config.json atomically and fail closed on missing or corrupt JSON."""
    path = telemetry_config_path(data_dir)
    with _CONFIG_LOCK:
        raw, corrupt = read_json_dict_safe(path)
    if corrupt or not isinstance(raw, dict):
        return {
            "enabled": False,
            "decided": False,
            "invite_dismissed": False,
            "install_id": "",
            "install_cohort_day": "",
            "last_sent_day": "",
            "last_sent_at_ms": 0,
            "last_status": "corrupt_reset" if corrupt else "",
        }
    return {
        "enabled": raw.get("enabled") is True,
        "decided": raw.get("decided") is True,
        "invite_dismissed": raw.get("invite_dismissed") is True,
        "install_id": _valid_uuid4(raw.get("install_id")),
        "install_cohort_day": str(raw.get("install_cohort_day") or "").strip()[:10],
        "last_sent_day": str(raw.get("last_sent_day") or "").strip()[:10],
        "last_sent_at_ms": int(raw.get("last_sent_at_ms") or 0),
        "last_status": str(raw.get("last_status") or "").strip()[:64],
    }


def save_telemetry_config(data_dir: Path, cfg: dict[str, Any]) -> dict[str, Any]:
    path = telemetry_config_path(data_dir)
    clean = {
        "enabled": cfg.get("enabled") is True,
        "decided": cfg.get("decided") is True,
        "invite_dismissed": cfg.get("invite_dismissed") is True,
        "install_id": _valid_uuid4(cfg.get("install_id")),
        "install_cohort_day": str(cfg.get("install_cohort_day") or "").strip()[:10],
        "last_sent_day": str(cfg.get("last_sent_day") or "").strip()[:10],
        "last_sent_at_ms": int(cfg.get("last_sent_at_ms") or 0),
        "last_status": str(cfg.get("last_status") or "").strip()[:64],
    }
    with _CONFIG_LOCK:
        atomic_write_json(path, clean, mode=0o600)
    return clean


def update_telemetry_config(
    data_dir: Path,
    *,
    enabled: bool | None = None,
    invite_dismissed: bool | None = None,
    reset_id: bool = False,
) -> dict[str, Any]:
    """Update opt-in state, dismissal, or rotate random install_id atomically."""
    with _CONFIG_LOCK:
        cfg = load_telemetry_config(data_dir)
        today = _utc_today_str()
        if enabled is not None:
            cfg["enabled"] = bool(enabled)
            cfg["decided"] = True
            cfg["invite_dismissed"] = True
            if cfg["enabled"]:
                if not cfg["install_id"]:
                    cfg["install_id"] = str(uuid.uuid4())
                if not cfg["install_cohort_day"]:
                    cfg["install_cohort_day"] = today
            else:
                cfg["install_id"] = ""
                cfg["last_status"] = "disabled"
        if invite_dismissed is not None:
            cfg["invite_dismissed"] = bool(invite_dismissed)
        if reset_id:
            if cfg["enabled"]:
                cfg["install_id"] = str(uuid.uuid4())
                cfg["install_cohort_day"] = today
                cfg["last_sent_day"] = ""
                cfg["last_status"] = "id_rotated"
            else:
                cfg["install_id"] = ""
        return save_telemetry_config(data_dir, cfg)


def _normalize_source_enum(raw_source: str) -> str:
    s = str(raw_source or "").strip().lower()
    if s in _ALLOW_SOURCES:
        return s
    if s == "voice" or s.startswith(("voice.", "audio.")):
        return "audio"
    if s == "notes.obsidian" or s.startswith("obsidian."):
        return "obsidian"
    if s == "calendar.local" or s.startswith("calendar."):
        return "calendar"
    if s.startswith("notes."):
        return "notes"
    if s.startswith("github."):
        return "github"
    if s.startswith("browser."):
        return "browser"
    return "connector"


def _normalize_agent_enum(raw_id: str) -> str:
    a = str(raw_id or "").strip().lower().replace("-", "_")
    if a in _ALLOW_AGENTS:
        return a
    return "other"


def _os_major_version() -> str:
    sys_name = platform.system()
    if sys_name == "Darwin":
        ver = platform.mac_ver()[0] or ""
        return ver.split(".", 1)[0] if ver else ""
    rel = platform.release() or ""
    return rel.split(".", 1)[0][:8]


def _query_hub_daily_counts(data_dir: Path, day_start_ms: int) -> tuple[int, list[str], bool]:
    db_path = Path(data_dir).expanduser() / "hub.sqlite3"
    if not db_path.is_file():
        return 0, [], False
    events_today = 0
    sources: set[str] = set()
    dream_ran = False
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
        try:
            row = conn.execute(
                "SELECT COUNT(*) FROM raw_events WHERE deleted = 0 AND t_start >= ?",
                (day_start_ms,),
            ).fetchone()
            events_today = int(row[0]) if row else 0
            for (src,) in conn.execute(
                "SELECT DISTINCT source FROM raw_events WHERE deleted = 0 AND t_start >= ? LIMIT 32",
                (day_start_ms,),
            ).fetchall():
                if src:
                    sources.add(_normalize_source_enum(str(src)))
            with contextlib.suppress(sqlite3.Error):
                d_row = conn.execute(
                    "SELECT 1 FROM dream_runs WHERE started_at >= ? AND status = 'succeeded' LIMIT 1",
                    (day_start_ms,),
                ).fetchone()
                dream_ran = d_row is not None
        finally:
            conn.close()
    except sqlite3.Error:
        pass
    return events_today, sorted(sources)[:12], dream_ran


def _query_knowledge_cards_today(data_dir: Path, day_start_ms: int) -> int:
    kdb = Path(data_dir).expanduser() / "knowledge_cards.sqlite3"
    if not kdb.is_file():
        return 0
    try:
        conn = sqlite3.connect(f"file:{kdb}?mode=ro", uri=True, timeout=2.0)
        try:
            row = conn.execute(
                "SELECT COUNT(*) FROM knowledge_cards WHERE created_at >= ?",
                (day_start_ms,),
            ).fetchone()
            return int(row[0]) if row else 0
        finally:
            conn.close()
    except sqlite3.Error:
        return 0


def build_daily_telemetry_payload(
    data_dir: Path,
    *,
    host_mode: str = "unknown",
    preview: bool = False,
    store: Any = None,
) -> dict[str, Any]:
    """Assemble the exact strict-allowlist `rm-telemetry/v1` JSON payload."""
    root = Path(data_dir).expanduser()
    cfg = load_telemetry_config(root)
    today = _utc_today_str()
    day_start = _day_start_ms_utc(today)

    events_today, active_sources, dream_ran_today = _query_hub_daily_counts(root, day_start)
    mcp_counts = read_mcp_daily_counters(root, day=today)
    knowledge_today = _query_knowledge_cards_today(root, day_start)
    vault_enabled = (root / "vault" / "vault.sqlite3").is_file()

    # Count today's error events from local ai_diagnostics.jsonl (reusing REC-270 diagnostics).
    err_events = read_recent_diagnostics(root, since_minutes=24 * 60, limit=250, severity="error")
    error_count_today = sum(1 for e in err_events if int(e.get("ts_ms") or 0) >= day_start)

    connected_agents: set[str] = set()
    with contextlib.suppress(Exception):
        ag_st = get_agents_connect_status(root, store=store)
        for c in (ag_st.get("clients") or []):
            if isinstance(c, dict) and c.get("connected"):
                connected_agents.add(_normalize_agent_enum(str(c.get("id") or "")))

    sys_name = platform.system()
    arch_name = platform.machine()
    hmode = str(host_mode or "unknown").strip().lower()
    install_id = cfg["install_id"] or ("<generated-random-uuidv4-on-opt-in>" if preview else "")
    cohort_day = cfg["install_cohort_day"] or today

    return {
        "schema": "rm-telemetry/v1",
        "install_id": install_id,
        "day": today,
        "install_cohort_day": cohort_day,
        "app_version": package_version(),
        "os": sys_name if sys_name in _ALLOW_OS else "other",
        "os_major": _os_major_version(),
        "arch": arch_name if arch_name in _ALLOW_ARCH else "other",
        "host_mode": hmode if hmode in _ALLOW_HOST_MODES else "unknown",
        "events_today": max(0, int(events_today)),
        "mcp_recalls_today": max(0, int(mcp_counts["mcp_recalls"])),
        "mcp_remembers_today": max(0, int(mcp_counts["mcp_remembers"])),
        "active_sources": active_sources,
        "connected_agent_kinds": sorted(connected_agents)[:16],
        "dream_ran_today": bool(dream_ran_today),
        "vault_enabled": bool(vault_enabled),
        "knowledge_cards_today": max(0, int(knowledge_today)),
        "error_count_today": max(0, int(error_count_today)),
    }


def _post_telemetry_json(url: str, payload: dict[str, Any], timeout_s: float = 5.0) -> tuple[bool, str]:
    if not url or not (
        url.startswith("https://")
        or url.startswith("http://127.0.0.1")
        or url.startswith("http://localhost")
    ):
        return False, "invalid_endpoint"
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "raw-memory-telemetry/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            code = int(getattr(resp, "status", 200))
            if 200 <= code < 300:
                return True, f"http_{code}"
            return False, f"http_{code}"
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return False, "offline"


def _send_daily_sync(
    data_dir: Path,
    *,
    host_mode: str = "unknown",
    endpoint_url: str | None = None,
    timeout_s: float = 5.0,
    store: Any = None,
) -> bool:
    root = Path(data_dir).expanduser()
    with _CONFIG_LOCK:
        cfg = load_telemetry_config(root)
        if not cfg["enabled"] or is_telemetry_env_disabled():
            return False
        if not cfg["install_id"]:
            cfg["install_id"] = str(uuid.uuid4())
            if not cfg["install_cohort_day"]:
                cfg["install_cohort_day"] = _utc_today_str()
            cfg = save_telemetry_config(root, cfg)
        sent_id = cfg["install_id"]

    payload = build_daily_telemetry_payload(root, host_mode=host_mode, preview=False, store=store)
    if not payload.get("install_id") or payload["install_id"] != sent_id:
        return False
    url = (endpoint_url or os.environ.get("RAWMEMORY_TELEMETRY_URL") or DEFAULT_TELEMETRY_URL).strip()
    ok, status_label = _post_telemetry_json(url, payload, timeout_s=timeout_s)
    # Re-check current config under lock so an in-flight POST can never resurrect a disabled or rotated state.
    with _CONFIG_LOCK:
        latest = load_telemetry_config(root)
        if not latest["enabled"] or latest["install_id"] != sent_id or is_telemetry_env_disabled():
            return False
        latest["last_status"] = status_label
        if ok:
            latest["last_sent_day"] = payload["day"]
            latest["last_sent_at_ms"] = int(time.time() * 1000)
        with contextlib.suppress(OSError):
            save_telemetry_config(root, latest)
    return ok


def maybe_send_daily_telemetry(
    data_dir: Path,
    *,
    host_mode: str = "unknown",
    non_blocking: bool = True,
    force: bool = False,
    endpoint_url: str | None = None,
    timeout_s: float = 5.0,
    store: Any = None,
) -> bool:
    """Send at most one anonymous daily heartbeat if explicitly opted in. Never blocks `/api/menubar/pulse`."""
    if is_telemetry_env_disabled():
        return False
    has_explicit_test_ep = bool(endpoint_url or os.environ.get("RAWMEMORY_TELEMETRY_URL"))
    if os.environ.get("PYTEST_CURRENT_TEST") and not has_explicit_test_ep:
        return False

    root = Path(data_dir).expanduser()
    key = str(root.resolve())
    if non_blocking and not force:
        now_mono = time.monotonic()
        with _SEND_LOCK:
            last_check = _LAST_CHECK_MONO.get(key)
            if last_check is not None and (now_mono - last_check) < _CHECK_COOLDOWN_S:
                return False
            _LAST_CHECK_MONO[key] = now_mono

    cfg = load_telemetry_config(root)
    if not cfg["enabled"]:
        return False

    today = _utc_today_str()
    if not force and cfg["last_sent_day"] == today:
        return False

    if not non_blocking:
        return _send_daily_sync(root, host_mode=host_mode, endpoint_url=endpoint_url, timeout_s=timeout_s, store=store)

    with _SEND_LOCK:
        if key in _IN_FLIGHT_KEYS:
            return False
        _IN_FLIGHT_KEYS.add(key)

    def _worker() -> None:
        try:
            _send_daily_sync(root, host_mode=host_mode, endpoint_url=endpoint_url, timeout_s=timeout_s, store=store)
        finally:
            with _SEND_LOCK:
                _IN_FLIGHT_KEYS.discard(key)

    threading.Thread(target=_worker, name="rawmemory-daily-telemetry", daemon=True).start()
    return True


def _is_existing_upgraded_user(data_dir: Path, store: Any) -> bool:
    """Return True when the user already completed onboarding or has existing memories/events."""
    ob_cfg, corrupt = read_json_dict_safe(Path(data_dir) / "onboarding_state.json")
    if not corrupt and isinstance(ob_cfg, dict) and ob_cfg.get("completed") is True:
        return True
    if store is not None:
        with contextlib.suppress(Exception), store._tx(write=False) as conn:
            row_m = conn.execute("SELECT COUNT(*) FROM memories WHERE deleted = 0").fetchone()
            if row_m and int(row_m[0]) > 0:
                return True
            row_e = conn.execute("SELECT COUNT(*) FROM raw_events").fetchone()
            if row_e and int(row_e[0]) >= 5:
                return True
    return False


def build_telemetry_router(*, root: Path, store: Any = None) -> APIRouter:
    """Expose loopback-only opt-in telemetry settings & plaintext JSON preview routes."""
    router = APIRouter(tags=["telemetry"])

    def _status_response(*, include_preview: bool = True) -> dict[str, Any]:
        cfg = load_telemetry_config(root)
        env_disabled = is_telemetry_env_disabled()
        host_mode = "app-owned" if os.environ.get("RAW_MEMORY_NATIVE_HOST") == "1" else "standalone"
        preview_payload = (
            build_daily_telemetry_payload(root, host_mode=host_mode, preview=True, store=store)
            if include_preview
            else None
        )
        existing_user = _is_existing_upgraded_user(root, store)
        should_show_upgrade_invite = (
            existing_user
            and (not cfg["enabled"])
            and (not cfg["decided"])
            and (not cfg["invite_dismissed"])
            and (not env_disabled)
        )
        return {
            "ok": True,
            "enabled": bool(cfg["enabled"] and not env_disabled),
            "configured_enabled": bool(cfg["enabled"]),
            "decided": bool(cfg["decided"]),
            "invite_dismissed": bool(cfg["invite_dismissed"]),
            "env_disabled": env_disabled,
            "should_show_upgrade_invite": should_show_upgrade_invite,
            "install_id": cfg["install_id"],
            "install_cohort_day": cfg["install_cohort_day"],
            "last_sent_day": cfg["last_sent_day"],
            "last_sent_at_ms": cfg["last_sent_at_ms"],
            "last_status": cfg["last_status"],
            "endpoint": (os.environ.get("RAWMEMORY_TELEMETRY_URL") or DEFAULT_TELEMETRY_URL).strip(),
            "preview_payload": preview_payload,
            "preview_json": json.dumps(preview_payload, ensure_ascii=False, indent=2) if preview_payload is not None else "",
        }

    @router.get("/api/v1/telemetry/status")
    def get_telemetry_status(preview: bool = True) -> dict[str, Any]:
        return _status_response(include_preview=preview)

    @router.post("/api/v1/telemetry/config")
    def post_telemetry_config(body: TelemetryConfigPatchIn) -> dict[str, Any]:
        cfg = update_telemetry_config(
            root,
            enabled=body.enabled,
            invite_dismissed=body.invite_dismissed,
            reset_id=body.reset_id,
        )
        if cfg["enabled"] and (body.send_now or body.enabled is True):
            host_mode = "app-owned" if os.environ.get("RAW_MEMORY_NATIVE_HOST") == "1" else "standalone"
            maybe_send_daily_telemetry(
                root,
                host_mode=host_mode,
                non_blocking=True,
                force=bool(body.send_now),
                store=store,
            )
        return _status_response(include_preview=True)

    return router
