"""One outbound evidence policy for the mobile snapshot and the read-only task bridge."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from .audio_narrative import classify_ambient_media_signal
from .models import now_ms
from .privacy import redact_sensitive_text


def eligible_voice(row: sqlite3.Row) -> dict[str, Any] | None:
    try:
        payload = json.loads(row["event_json"])
        ctx = payload.get("context", {})
    except (TypeError, ValueError, AttributeError):
        return None
    if not isinstance(ctx, dict) or row["privacy_tier"] not in {"shareable", "redacted"}:
        return None
    voice = {"body_text": row["body_text"], "context": ctx}
    if classify_ambient_media_signal(voice)["is_low_signal"]:
        return None
    return ctx


def has_private_evidence(conn: sqlite3.Connection, ev_ids: list[str]) -> bool:
    """Reject the entire derivative if a citation is absent, expired, private, noisy or revoked."""
    ids = set(ev_ids)
    if not ids or any(not isinstance(i, str) or not i.strip() for i in ids):
        return True
    source = list(ids)
    for start in range(0, len(source), 250):
        chunk = source[start : start + 250]
        marks = ",".join("?" for _ in chunk)
        rows = conn.execute(
            f"""SELECT id,source,privacy_tier,
                       CASE WHEN source='voice' THEN event_json END AS event_json,
                       CASE WHEN source='voice' THEN body_text END AS body_text
                FROM raw_events WHERE id IN ({marks}) AND deleted=0
                  AND privacy_tier IN ('shareable','redacted')
                  AND source!='vault' AND source NOT LIKE 'vault.%'
                  AND (valid_until IS NULL OR valid_until>?)""",
            [*chunk, now_ms()],
        ).fetchall()
        if len(rows) != len(chunk) or any(
            r["source"] == "voice" and eligible_voice(r) is None for r in rows
        ):
            return True
    return False


def safe_text(value: Any) -> str:
    return redact_sensitive_text(str(value or ""))[0]


def screened_rows(rows: list[sqlite3.Row]) -> list[sqlite3.Row]:
    """Apply identical voice policy before sampling in daily and historical curation."""
    return [row for row in rows if row["source"] != "voice" or eligible_voice(row) is not None]


def voice_event(row: sqlite3.Row) -> dict[str, Any] | None:
    ctx = eligible_voice(row)
    if ctx is None:
        return None
    content = json.loads(row["event_json"]).get("content")
    spans = content.get("spans") if isinstance(content, dict) else None
    return {
        "id": row["id"],
        "source_id": str(row["source_id"] or ""),
        "t_start": row["t_start"],
        "t_end": row["t_end"],
        "body_text": row["body_text"] or "",
        "context": ctx,
        "spans": spans if isinstance(spans, list) else [],
        "privacy_tier": row["privacy_tier"],
    }
