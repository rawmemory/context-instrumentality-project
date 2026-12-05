"""Standalone FastAPI router for Scheduled Daily AutoDream Control & Telemetry (REC-122)."""

from __future__ import annotations

import contextlib
import platform
import threading
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from context_hub.dream_runner import (
    compute_next_scheduled_run_ms,
    detect_dream_runners,
    is_capture_privacy_paused,
    load_dream_config,
    run_daily_dream,
    save_dream_config,
)
from context_hub.mcp_server import default_data_dir
from context_hub.store import HubStore, HubStoreError


class DreamOpenAICompatIn(BaseModel):
    base_url: str | None = None
    model: str | None = None
    api_key_env: str | None = None


class DreamConfigPatchIn(BaseModel):
    enabled: bool | None = None
    runner_mode: str | None = None
    schedule_hour: int | None = Field(default=None, ge=0, le=23)
    schedule_minute: int | None = Field(default=None, ge=0, le=59)
    lookback_hours: int | None = Field(default=None, ge=6, le=336)
    max_episodes_per_run: int | None = Field(default=None, ge=1, le=80)
    timeout_seconds: int | None = Field(default=None, ge=30, le=1200)
    failure_cooldown_hours: int | None = Field(default=None, ge=0, le=72)
    auto_triage_noise: bool | None = None
    auto_promote_procedural: bool | None = None
    allow_local_only: bool | None = None
    openai_compat: DreamOpenAICompatIn | None = None


class DreamRunNowIn(BaseModel):
    date: str | None = None
    runner: str | None = None
    force: bool = True
    dry_run: bool = False


class DreamLifecycleExtendIn(BaseModel):
    memory_id: str = Field(..., min_length=1, max_length=128)
    extend_days: int | None = Field(default=None, ge=1, le=3650)
    clear_ttl: bool = False
    restore: bool = True


class DreamLifecyclePromoteIn(BaseModel):
    memory_id: str = Field(..., min_length=1, max_length=128)
    promote: bool = True
    dry_run: bool = False


class DreamLifecycleSweepIn(BaseModel):
    dry_run: bool = False
    auto_promote_procedural: bool = False
    max_unused_days: int = Field(default=30, ge=1, le=365)


def _scheduler_snapshot(data_dir: Path, cfg: dict[str, Any]) -> dict[str, Any]:
    plist_path = Path.home() / "Library" / "LaunchAgents" / "app.rawmemory.dream.plist"
    return {
        "platform": platform.system(),
        "launchagent_installed": plist_path.is_file(),
        "launchagent_plist": str(plist_path),
        "enabled": bool(cfg.get("enabled", True)),
        "schedule_label": f"{int(cfg.get('schedule_hour', 23)):02d}:{int(cfg.get('schedule_minute', 30)):02d}",
        "next_scheduled_run_ms": compute_next_scheduled_run_ms(cfg),
        "privacy_paused": is_capture_privacy_paused(data_dir),
    }


def _try_sync_launchagent(data_dir: Path, cfg: dict[str, Any]) -> dict[str, Any] | None:
    if platform.system() != "Darwin":
        return None
    # Safety: never mutate the user's live ~/Library/LaunchAgents when running against a temp/test data_dir
    try:
        if Path(data_dir).expanduser().resolve() != default_data_dir().expanduser().resolve():
            return None
    except OSError:
        return None
    agents_dir = Path.home() / "Library" / "LaunchAgents"
    has_any_rm = any(
        (agents_dir / f"{lbl}.plist").is_file()
        for lbl in ("app.rawmemory.dream", "app.rawmemory.collectors", "app.rawmemory.workbench")
    )
    if not has_any_rm:
        return None
    try:
        from context_collectors.service import sync_dream_launchagent

        return sync_dream_launchagent(data_dir=data_dir, agents_dir=agents_dir, config=cfg, load=True)
    except Exception:
        return None


def build_dream_router(store: HubStore) -> APIRouter:
    """Expose `/api/v1/dream/*` control & telemetry endpoints cleanly decoupled from legacy routes."""
    router = APIRouter()
    run_lock = threading.Lock()
    state: dict[str, Any] = {"running": False, "last_result": None}

    @router.get("/api/v1/dream/config")
    def get_dream_config() -> dict[str, Any]:
        cfg = load_dream_config(store.data_dir)
        latest = store.get_latest_dream_run()
        latest_ok = store.get_latest_dream_run(status="succeeded")
        sticky = str(latest_ok.get("runner_kind") or "") if latest_ok else None
        runners = detect_dream_runners(store.data_dir, config=cfg, preferred_sticky_runner=sticky)
        return {
            "config": cfg,
            "runners": runners,
            "scheduler": _scheduler_snapshot(store.data_dir, cfg),
            "latest_run": latest,
            "latest_succeeded_run": latest_ok,
            "running_now": bool(state["running"]),
            "last_manual_result": state["last_result"],
        }

    @router.post("/api/v1/dream/config")
    def update_dream_config(body: DreamConfigPatchIn) -> dict[str, Any]:
        patch = body.model_dump(exclude_none=True)
        cfg = save_dream_config(store.data_dir, patch)
        synced = _try_sync_launchagent(store.data_dir, cfg)
        runners = detect_dream_runners(store.data_dir, config=cfg)
        return {
            "ok": True,
            "config": cfg,
            "runners": runners,
            "scheduler": _scheduler_snapshot(store.data_dir, cfg),
            "launchagent_synced": synced,
        }

    @router.get("/api/v1/dream/runners")
    def get_dream_runners() -> dict[str, Any]:
        cfg = load_dream_config(store.data_dir)
        return detect_dream_runners(store.data_dir, config=cfg)

    @router.get("/api/v1/dream/runs")
    def get_dream_runs(limit: int = Query(default=15, ge=1, le=50)) -> dict[str, Any]:
        return {
            "runs": store.list_dream_runs(limit=limit),
            "running_now": bool(state["running"]),
            "last_manual_result": state["last_result"],
        }

    @router.post("/api/v1/dream/run-now")
    def post_dream_run_now(body: DreamRunNowIn | None = None) -> dict[str, Any]:
        req = body or DreamRunNowIn()
        if req.dry_run:
            return run_daily_dream(
                store,
                trigger="manual",
                if_due=False,
                force=req.force,
                dry_run=True,
                target_date=req.date,
                runner_override=req.runner,
            )

        with run_lock:
            if state["running"]:
                return {
                    "ok": True,
                    "accepted": False,
                    "status": "already_running",
                    "message": "AutoDream 正在整理中，请稍候片刻…",
                }
            state["running"] = True
            state["last_result"] = None

        def _worker() -> None:
            try:
                res = run_daily_dream(
                    store,
                    trigger="manual",
                    if_due=False,
                    force=req.force,
                    dry_run=False,
                    target_date=req.date,
                    runner_override=req.runner,
                )
                state["last_result"] = res
            except Exception as exc:
                state["last_result"] = {"ok": False, "status": "failed", "message": str(exc)[:300]}
            finally:
                with contextlib.suppress(Exception), run_lock:
                    state["running"] = False

        t = threading.Thread(target=_worker, name="raw-memory-dream-run-now", daemon=True)
        t.start()
        return {
            "ok": True,
            "accepted": True,
            "status": "running",
            "message": "已启动后台记忆整理，完成后主 Feed 会自动刷新。",
        }

    @router.get("/api/v1/dream/lifecycle")
    def get_dream_lifecycle(
        expiring_days: int = Query(default=7, ge=1, le=90),
        recent_days: int = Query(default=30, ge=1, le=365),
    ) -> dict[str, Any]:
        return store.get_memory_lifecycle_summary(
            expiring_within_days=expiring_days,
            recent_days=recent_days,
            agent=True,
        )

    @router.post("/api/v1/dream/lifecycle/sweep")
    def post_dream_lifecycle_sweep(body: DreamLifecycleSweepIn | None = None) -> dict[str, Any]:
        req = body or DreamLifecycleSweepIn()
        return store.sweep_memory_lifecycle(
            dry_run=req.dry_run,
            record_diffs=not req.dry_run,
            include_local_only=False,
            auto_promote_procedural=req.auto_promote_procedural,
            max_unused_days=req.max_unused_days,
            actor="workbench:lifecycle",
        )

    @router.post("/api/v1/dream/lifecycle/extend")
    def post_dream_lifecycle_extend(body: DreamLifecycleExtendIn) -> dict[str, Any]:
        try:
            res = store.extend_or_restore_memory(
                body.memory_id,
                extend_days=body.extend_days,
                clear_ttl=body.clear_ttl,
                restore=body.restore,
                actor="owner",
            )
        except HubStoreError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from None
        return {
            **res,
            "lifecycle": store.get_memory_lifecycle_summary(agent=True),
        }

    @router.post("/api/v1/dream/lifecycle/promote")
    def post_dream_lifecycle_promote(body: DreamLifecyclePromoteIn) -> dict[str, Any]:
        try:
            res = store.promote_procedural_memory(
                body.memory_id,
                promote=body.promote,
                dry_run=body.dry_run,
                actor="owner",
            )
        except HubStoreError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from None
        return {
            **res,
            "lifecycle": store.get_memory_lifecycle_summary(agent=True),
        }

    return router
