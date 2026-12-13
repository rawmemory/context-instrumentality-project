"""Owner-side decision restoration and rollback within one Hub write transaction."""

from __future__ import annotations

import sqlite3
from typing import Literal

from fastapi import HTTPException
from fastapi.responses import JSONResponse

from context_hub.evidence_withdrawal import plan_decision_updates
from context_hub.store import HubStore
from context_hub.tokenizer import index_tokens


def _last_version(conn: sqlite3.Connection, row: sqlite3.Row) -> sqlite3.Row:
    """Follow the complete chain. Display pagination must never decide write eligibility."""
    seen = {row["id"]}
    while row["superseded_by"]:
        key = row["superseded_by"]
        if key in seen or row["status"] == "active":
            raise HTTPException(409, "决策版本关系冲突，请先核对历史。")
        seen.add(key)
        row = conn.execute("SELECT * FROM decisions WHERE id=?", (key,)).fetchone()
        if row is None:
            raise HTTPException(409, "找不到关联的决策版本，请先核对历史。")
    return row


def restore_version(
    store: HubStore,
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    ts: int,
    *,
    action: Literal["wake", "restore", "verify"],
    rollback: bool = False,
) -> str | JSONResponse | None:
    """Return a displaced active ID, a conflict response, or None for ordinary restoration.

    A retracted predecessor can still point to its replacement. When a newer
    version was withdrawn, keep that withdrawn tip linked to the version being
    restored. Otherwise a second restore from another tab could fork the chain.
    """
    if row["source_review"]:
        raise HTTPException(409, "原文已变更或删除，请依据新证据重新记录决策。")
    key = row["id"]
    tip = _last_version(conn, row)
    displaced = None
    if tip["id"] != key:
        if tip["status"] == "active":
            if not rollback:
                msg = "该决策已被新版本取代，请查看最新版本"
                return JSONResponse(
                    status_code=409,
                    content={
                        "ok": False,
                        "error": msg,
                        "detail": msg,
                        "superseded_by": tip["id"],
                        "direct_superseded_by": row["superseded_by"],
                    },
                )
            displaced = tip["id"]
            conn.execute("DELETE FROM decisions_fts WHERE decision_id=?", (displaced,))
        # Retain the withdrawal status and effective end date of a retracted tip.
        conn.execute(
            """UPDATE decisions
               SET status=CASE WHEN status='active' THEN 'superseded' ELSE status END,
                   invalid_at=COALESCE(invalid_at,?), superseded_by=?, updated_at=?,
                   revision=revision+1
               WHERE id=?""",
            (ts, key, ts, tip["id"]),
        )
        plan_decision_updates(store, conn, tip["id"], ts)

    if action == "wake" and row["status"] == "active":
        conn.execute("UPDATE decisions SET updated_at=? WHERE id=?", (ts, key))
        return None

    conn.execute(
        """UPDATE decisions SET status='active', invalid_at=NULL, superseded_by=NULL,
               trust_level=CASE WHEN ? THEN 'user_direct' ELSE trust_level END,
               authority=CASE WHEN ? THEN 'user_confirmed' ELSE authority END,
               curated_by=CASE WHEN ? THEN 'owner' ELSE curated_by END,
               revision=revision+1, updated_at=? WHERE id=?""",
        (action != "wake", action == "verify", action == "verify" or rollback, ts, key),
    )
    conn.execute("DELETE FROM decisions_fts WHERE decision_id=?", (key,))
    conn.execute(
        "INSERT INTO decisions_fts(decision_id, tokens) VALUES (?, ?)",
        (key, index_tokens(f"{row['project']}\n{row['topic']}\n{row['statement']}")),
    )
    plan_decision_updates(store, conn, key, ts)
    return displaced
