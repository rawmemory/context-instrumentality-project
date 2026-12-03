"""Workbench FastAPI router for Main Feed Periodic Memory Diffs (REC-117).

Exposes Opt-out periodic Dream diff cards with one-line natural-language annotation
and one-click revert, cleanly decoupled from Vault/Channel routers.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from context_hub.store import HubStore, HubStoreError


class FeedDiffAnnotateIn(BaseModel):
    annotation: str = Field(min_length=1, max_length=1000)


def build_feed_diffs_router(store: HubStore) -> APIRouter:
    router = APIRouter(tags=["feed-memory-diffs"])

    @router.get("/api/v1/feed/memory-diffs")
    def list_feed_memory_diffs(
        limit_batches: int = Query(default=10, ge=1, le=30),
        include_reverted: bool = Query(default=False),
    ) -> dict[str, Any]:
        return store.list_dream_diffs(
            limit_batches=limit_batches,
            include_reverted=include_reverted,
        )

    @router.post("/api/v1/feed/memory-diffs/{diff_id}/annotate")
    def annotate_feed_memory_diff(
        diff_id: str,
        body: FeedDiffAnnotateIn,
    ) -> dict[str, Any]:
        try:
            diff = store.annotate_dream_diff(diff_id, body.annotation)
        except HubStoreError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from None
        return {"ok": True, "diff": diff}

    @router.post("/api/v1/feed/memory-diffs/{diff_id}/revert")
    def revert_feed_memory_diff(diff_id: str) -> dict[str, Any]:
        try:
            return store.revert_dream_diff(diff_id)
        except HubStoreError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from None

    return router
