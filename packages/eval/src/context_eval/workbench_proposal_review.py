"""Owner review of uncertain observations before they become durable memories."""

from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError

from context_hub.conversation_signals import is_pseudo_self_turn, project_reply
from context_hub.dream_checkpoints import digest
from context_hub.evidence_visibility import has_private_evidence, safe_text
from context_hub.models import MemoryCurationIn, now_ms
from context_hub.privacy import detect_outbound_sensitive
from context_hub.store import HubStore, HubStoreError

_CHANGED = "记忆或原文有更新，请关闭后重新核对。"
_BLOCKED = "依据缺失、受限或已失效。这条记忆不能提供给 Agent。"


class _Review(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(min_length=1, max_length=160)
    fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    confirmed: StrictBool
    dismiss: StrictBool = False
    values: list[str] = Field(default_factory=list, max_length=2)


def _snapshot(
    store: HubStore,
    conn: sqlite3.Connection,
    key: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    row = conn.execute("SELECT * FROM memories WHERE id=? AND deleted=0", (key,)).fetchone()
    if not row or not store.is_memory_proposal(row):
        raise HTTPException(409, _CHANGED)
    proposal = store._memory_dict(conn, row)
    ids = proposal["evidence_ids"]
    # Bind the review to all citations, including those outside a preview.
    rows = conn.execute(
        """SELECT r.id,r.revision,r.privacy_tier,r.deleted,r.source,r.t_start,r.actor,r.valid_until,
                  r.content_hash,r.title,r.body_text,
                  CASE WHEN r.source='ai_chat' AND r.body_text GLOB '[QA]: *' THEN r.event_json END AS event_json
             FROM memory_evidence me CROSS JOIN raw_events r ON r.id=me.raw_id
            WHERE me.memory_id=? ORDER BY r.id""",
        (key,),
    ).fetchall()
    version = digest([key, row["source_review"], proposal, [dict(r) for r in rows]])
    blocked = dict(
        can_confirm=False, fingerprint=version, message=_BLOCKED, evidence=[], fields=[],
        reason=row["source_review"] or "tentative",
    )
    if row["source_review"] == "missing":
        return proposal, dict(
            blocked, message="有原文已删除，不能恢复这条旧记忆。可移除它或稍后处理。"
        )
    if (
        has_private_evidence(conn, ids)
        or store._evaluate_evidence_trust(conn, ids)[1]
        or proposal["decayed"]
        or (proposal["expires_at"] is not None and proposal["expires_at"] <= now_ms())
    ):
        return proposal, blocked
    evidence = []
    for src in rows:
        text = src["body_text"] or src["title"] or ""
        actor = src["actor"] or ""
        if src["source"] == "ai_chat" and actor in {"self", "owner", "me", "user"}:
            reply = project_reply(text, src["event_json"])
            if reply is not None:
                text = reply.authored
            if is_pseudo_self_turn(text)[0]:
                return proposal, blocked
        if not text.strip():
            return proposal, blocked
        evidence.append(
            dict(
                time=src["t_start"],
                source=safe_text(src["source"]),
                actor=safe_text(actor),
                text=safe_text(text)[:700],
            )
        )
    return proposal, {
        "can_confirm": True,
        "reason": row["source_review"] or "tentative",
        "fingerprint": version,
        "project": safe_text(proposal["project"] or ""),
        "scope": proposal["scope"],
        "evidence": evidence,
        "fields": [
            {"label": "标题", "value": safe_text(proposal["title"])},
            {"label": "记忆内容", "value": safe_text(proposal["body"])},
        ],
    }


def register_proposal_review(router: APIRouter, store: HubStore) -> None:
    @router.get("/api/memory/proposal-review")
    def inspect_proposal(key: str = Query(min_length=1, max_length=160)) -> JSONResponse:
        with store._tx(False) as conn:
            _, view = _snapshot(store, conn, key)
        return JSONResponse(view, headers={"Cache-Control": "no-store"})

    @router.post("/api/memory/proposal-review")
    def review_proposal(body: _Review) -> dict[str, bool]:
        if body.confirmed == body.dismiss or (body.dismiss and body.values):
            raise HTTPException(400, "请选择确认或放弃这条建议。")
        with store.batch_write(), store._tx(True) as conn:
            item, view = _snapshot(store, conn, body.key)
            if view["fingerprint"] != body.fingerprint:
                raise HTTPException(409, _CHANGED)
            if body.dismiss:
                store.delete_memory(body.key)
                return {"ok": True, "dismissed": True}
            if not view["can_confirm"]:
                raise HTTPException(403, _BLOCKED)
            values = [v.strip() for v in body.values]
            if (
                len(values) != 2
                or not all(values)
                or any(detect_outbound_sensitive(v) for v in values)
            ):
                raise HTTPException(400, "请补全标题和正文，并移除敏感信息。")
            _, injected = store._evaluate_evidence_trust(
                conn, item["evidence_ids"], "\n".join(values)
            )
            if injected:
                raise HTTPException(403, _BLOCKED)
            try:
                updated = MemoryCurationIn(
                    id=body.key,
                    title=values[0],
                    body=values[1],
                    kind=item["kind"],
                    scope=item["scope"],
                    project=item["project"],
                    expires_at=item["expires_at"],
                    evidence_ids=item["evidence_ids"],
                    expected_revision=item["revision"],
                    trust_level="user_direct",
                    tags=[t for t in item["tags"] if t.casefold() != "tentative"]
                    + ["owner_reviewed", "confirmed"],
                )
                store._save_memory_tx(
                    conn,
                    updated,
                    origin="manual",
                    curated_by="owner",
                    allow_local_only=False,
                    now=now_ms(),
                    reviewed_proposal=True,
                )
                conn.execute("UPDATE memories SET manual_edited=1 WHERE id=?", (body.key,))
                store._after_commit(lambda: store._sync_curated_change(item["project"]))
            except (HubStoreError, ValidationError) as exc:
                raise HTTPException(400, "请检查内容长度和原文状态。") from exc
        return {"ok": True, "dismissed": False}
