"""Keep a recording withdrawal effective across device arbitration and delayed deliveries.

A phone may name a recording before it arrives, after a quality upgrade, or
after its clock interval was represented by several shorter clips. The
coverage index contains no speech, payload, location, filename, or ASR data.
"""

from __future__ import annotations

import json
import sqlite3
from typing import TYPE_CHECKING, Any

from .models import now_ms
from .voice_quality import RECORDING_TRANSPORTS

if TYPE_CHECKING:
    from .store import HubStore


def valid_interval(start: int, end: int) -> bool:
    return 0 < start < end <= start + 86_400_000


def withdrawn(conn: sqlite3.Connection, segment: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM mobile_receipts WHERE operation='privacy' AND subject=?",
            (segment.lower(),),
        ).fetchone()
        is not None
    )


def remember_coverage(conn: sqlite3.Connection, event: dict[str, Any]) -> None:
    start, end = event["t_start"], event["t_end"]
    if valid_interval(start, end):
        conn.execute(
            "INSERT OR IGNORE INTO voice_capture_windows(source_id,t_start,t_end) VALUES (?,?,?)",
            (event["provenance"]["source_id"], start, end),
        )


def restrict_recording(store: HubStore, segment: str, request: str) -> bool:
    """Persist the intent first. Unknown segments also keep their queued request.

    Only trusted collector or existing Raw intervals are used. An incoming
    phone request can select an ID but cannot provide a range to suppress.
    """
    now = now_ms()
    with store.batch_write(), store._tx(True) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO mobile_receipts VALUES ('privacy',?,?,?)",
            (segment.lower(), now, request),
        )
        found = conn.execute(
            """SELECT id,connector,t_start,t_end,privacy_tier,event_json,deleted FROM raw_events
               WHERE source='voice' AND (source_id=? COLLATE NOCASE
                   OR id IN (SELECT raw_id FROM voice_capture_aliases WHERE source_id=?))""",
            (segment, segment),
        ).fetchall()
        intervals = set(
            map(
                tuple,
                conn.execute(
                    """SELECT t_start,t_end FROM voice_capture_windows WHERE source_id=?
                   UNION SELECT t_start,t_end FROM voice_private_windows WHERE source_id=?""",
                    (segment, segment),
                ),
            )
        )
        for row in found:
            if row["connector"] in RECORDING_TRANSPORTS and valid_interval(
                row["t_start"], row["t_end"]
            ):
                intervals.add((row["t_start"], row["t_end"]))
            if row["deleted"]:
                continue
            if (
                row["privacy_tier"] == "local_only"
                and (json.loads(row["event_json"]).get("privacy") or {}).get("locked") is True
            ):
                continue
            store._update_raw_privacy_tx(conn, row["id"], "local_only", now, lock=True)
        for start, end in sorted(intervals):
            store._protect_voice_interval(
                conn,
                {"provenance": {"source_id": segment}, "t_start": start, "t_end": end},
                now,
                metadata_only=True,
            )
        return bool(found or intervals)
