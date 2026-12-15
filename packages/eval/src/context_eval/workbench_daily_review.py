"""Standalone FastAPI router for the Daily Memory Review & Extraction Optimization Studio."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from context_hub.store import HubStore

from .daily_review import (
    apply_optimization_proposal,
    compute_review_analytics,
    export_golden_extraction_dataset,
    generate_optimization_proposal,
    get_daily_review_payload,
    list_available_review_dates,
    prepare_daily_review_snapshot,
    render_daily_review_summary_markdown,
    save_day_summary,
    save_item_review,
)
from .shadow_compare import list_recent_comparisons

_ASSETS_DIR = Path(__file__).resolve().parent / "workbench_assets"


class DailyReviewPrepareIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    date: str | None = Field(default=None, max_length=16)
    force_refresh: bool = True


class DailyReviewRateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    date: str = Field(min_length=10, max_length=10)
    item_kind: Literal["decision", "memory", "skipped_episode", "omitted_turn"]
    target_id: str = Field(min_length=1, max_length=160)
    verdict: Literal[
        "accurate",
        "noise",
        "over_extrapolated",
        "incomplete_citation",
        "wrong_scope",
        "wrong_supersession",
        "stale",
        "safe_to_skip",
        "must_capture",
    ]
    note: str = Field(default="", max_length=1000)
    ideal_rewrite: str = Field(default="", max_length=1000)
    quality_score: int | None = Field(default=None, ge=1, le=5)
    expected_kind: Literal["decision", "memory"] | None = None
    sync_live: Literal["none", "annotate", "revert"] = "none"


class DailyReviewDaySummaryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    date: str = Field(min_length=10, max_length=10)
    day_rating: int | None = Field(default=None, ge=1, le=5)
    day_tags: list[str] | None = Field(default=None, max_length=12)
    day_note: str = Field(default="", max_length=2000)
    mark_completed: bool = False


class DailyReviewApplySkillIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    markdown: str = Field(min_length=20, max_length=64000)
    confirm: StrictBool
    note: str = Field(default="", max_length=500)


def _render_daily_review_html() -> str:
    return (_ASSETS_DIR / "daily_review.html").read_text(encoding="utf-8")


def build_daily_review_router(data_dir: Path, store: HubStore) -> APIRouter:
    """Expose `/daily-review` UI page and `/api/v1/daily-review/*` API routes."""
    root = Path(data_dir).expanduser()
    router = APIRouter(tags=["daily-memory-review"])

    @router.get("/daily-review", response_class=HTMLResponse)
    def daily_review_page() -> HTMLResponse:
        return HTMLResponse(_render_daily_review_html(), headers={"Cache-Control": "no-cache"})

    # Static API routes MUST stay registered strictly above `/api/v1/daily-review/day/{date}` (L3).
    @router.get("/api/v1/daily-review/dates")
    def api_daily_review_dates(limit: int = Query(default=30, ge=1, le=90)) -> dict[str, Any]:
        dates, default_date = list_available_review_dates(root, limit=limit)
        return {"dates": dates, "default_date": default_date}

    @router.post("/api/v1/daily-review/prepare")
    def api_daily_review_prepare(body: DailyReviewPrepareIn | None = None) -> dict[str, Any]:
        req = body or DailyReviewPrepareIn()
        try:
            snap = prepare_daily_review_snapshot(
                root,
                date=req.date,
                force_refresh=bool(req.force_refresh),
                persist=True,
            )
            payload = get_daily_review_payload(
                root,
                date=snap["date"],
                refresh=False,
                persist_snapshot=False,
            )
            md, summary = render_daily_review_summary_markdown(
                root,
                date=snap["date"],
                refresh=False,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {
            "ok": True,
            "date": snap["date"],
            "summary": summary,
            "markdown": md,
            "payload": payload,
        }

    @router.post("/api/v1/daily-review/rate")
    def api_daily_review_rate(body: DailyReviewRateIn) -> dict[str, Any]:
        try:
            result = save_item_review(
                root,
                store,
                date=body.date,
                item_kind=body.item_kind,
                target_id=body.target_id,
                verdict=body.verdict,
                note=body.note,
                ideal_rewrite=body.ideal_rewrite,
                quality_score=body.quality_score,
                expected_kind=body.expected_kind,
                sync_live=body.sync_live,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {
            "ok": True,
            "saved": result["saved"],
            "live_action": result["live_action"],
            "item_status": result["item_status"],
            "diff_status": result["diff_status"],
            "progress": result["progress"],
        }

    @router.post("/api/v1/daily-review/day-summary")
    def api_daily_review_day_summary(body: DailyReviewDaySummaryIn) -> dict[str, Any]:
        try:
            state = save_day_summary(
                root,
                date=body.date,
                day_rating=body.day_rating,
                day_tags=body.day_tags,
                day_note=body.day_note,
                mark_completed=body.mark_completed,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {
            "ok": True,
            "day_review": {
                "day_rating": state.get("day_rating"),
                "day_tags": state.get("day_tags") or [],
                "day_note": state.get("day_note") or "",
                "completed_at_ms": state.get("completed_at_ms"),
                "updated_at_ms": state.get("updated_at_ms"),
                "corrupt_recovered": bool(state.get("corrupt_recovered")),
            },
        }

    @router.get("/api/v1/daily-review/analytics")
    def api_daily_review_analytics(days: int = Query(default=30, ge=0, le=365)) -> dict[str, Any]:
        return compute_review_analytics(root, days=days)

    @router.get("/api/v1/daily-review/golden-set")
    def api_daily_review_golden_set(
        days: int = Query(default=30, ge=0, le=365),
        download: bool = Query(default=False),
    ) -> Any:
        # Read-only on GET (prevents cross-site GET disk writes); CLI/POST handles disk materialization.
        dataset = export_golden_extraction_dataset(root, days=days, write_file=False)
        headers = {"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"}
        if download:
            headers["Content-Disposition"] = 'attachment; filename="golden_extraction_eval.json"'
        return JSONResponse(content=dataset, headers=headers)

    @router.post("/api/v1/daily-review/golden-set/export")
    def api_daily_review_golden_set_export(
        days: int = Query(default=30, ge=0, le=365),
    ) -> dict[str, Any]:
        dataset = export_golden_extraction_dataset(root, days=days, write_file=True)
        return {"ok": True, "counts": dataset["counts"], "dataset": dataset}

    @router.get("/api/v1/daily-review/optimization-proposal")
    def api_daily_review_optimization_proposal(
        days: int = Query(default=30, ge=0, le=365),
    ) -> dict[str, Any]:
        return generate_optimization_proposal(root, days=days)

    @router.post("/api/v1/daily-review/optimization-proposal/apply")
    def api_daily_review_apply_proposal(body: DailyReviewApplySkillIn) -> dict[str, Any]:
        try:
            return apply_optimization_proposal(
                root,
                markdown=body.markdown,
                confirm=bool(body.confirm),
                note=body.note,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

    @router.get("/api/v1/daily-review/comparisons")
    def api_daily_review_comparisons(limit: int = Query(default=10, ge=1, le=50)) -> dict[str, Any]:
        return {"items": list_recent_comparisons(root, limit=limit)}

    @router.get("/api/v1/daily-review/day/{date}")
    def api_daily_review_day(date: str) -> dict[str, Any]:
        # Strictly read-only on GET (reuses cached snapshot if present, else builds in memory).
        try:
            return get_daily_review_payload(
                root,
                date=date,
                refresh=False,
                persist_snapshot=False,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

    return router
