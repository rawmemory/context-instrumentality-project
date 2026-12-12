"""Idempotent mobile feedback. Keep replay state in the same transaction as the change."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .atomic_io import atomic_write_json
from .cloud_files import safe_directory
from .evidence_visibility import has_private_evidence
from .mobile_publish import assert_no_symlink
from .mobile_queue import archive_request, queue_files, read_request, request_id
from .models import now_ms
from .store import HubStore, HubStoreError


def _remember(store: HubStore, path: Path, data: dict[str, Any]) -> str:
    key = request_id(path, data, "request_id")
    fields = [data.get(k) for k in ("title", "body", "source_quote")]
    if any(not isinstance(v, str) or not v.strip() for v in fields):
        raise ValueError("Missing note or original quote")
    title, body, quote = (v.strip() for v in fields)
    if not isinstance(data.get("project") or "", str) or data.get("kind", "manual") not in (
        "manual",
        "fact",
        "preference",
        "commitment",
        "person",
    ):
        raise ValueError("Unsupported mobile note")
    marker = f"mobile_req:{key}"
    duplicate = False
    with store.batch_write(), store._tx(True) as conn:
        prior = conn.execute(
            "SELECT 1 FROM mobile_receipts WHERE operation='remember' AND subject=?", (key,)
        ).fetchone()
        if prior is None:
            # Include tombstones from previous exports so deleting a note stays effective.
            old = conn.execute(
                """SELECT 1 FROM memories m, json_each(m.tags_json) tag
                   WHERE tag.value=? LIMIT 1""",
                (marker,),
            ).fetchone()
            if old is None:
                store.remember_from_agent(
                    title=title[:160],
                    body=body[:2000],
                    source_quote=quote,
                    kind=data.get("kind", "manual"),
                    project=data.get("project") or None,
                    tags=["mobile", marker],
                    author="mobile-companion",
                    allow_local_only=False,
                )
            else:
                duplicate = True
            conn.execute(
                "INSERT INTO mobile_receipts VALUES ('remember',?,?,?)", (key, now_ms(), key)
            )
        else:
            duplicate = True
    # Acknowledgements deliberately carry no user text.
    receipt = path.parent.parent / "remember_receipts" / path.name
    assert_no_symlink(receipt)
    atomic_write_json(
        receipt, {"request_id": key, "status": "received", "completed_at_ms": now_ms()}
    )
    return "remember_duplicates_skipped" if duplicate else "remembered"


def _ack(store: HubStore, path: Path, data: dict[str, Any]) -> str:
    key = request_id(path, data, "ack_id")
    mid = data.get("memory_id")
    completed = data.get("completed")
    sent = data.get("created_at_ms", 0)
    if not isinstance(mid, str) or not mid.strip() or not isinstance(completed, bool):
        raise ValueError("Invalid commitment change")
    if type(sent) is not int or sent < 0 or sent > now_ms() + 300_000:
        raise ValueError("Invalid mobile clock")
    with store._tx(True) as conn:
        row = conn.execute(
            """SELECT * FROM memories WHERE id=? AND deleted=0 AND kind='commitment'
               AND privacy_tier IN ('shareable','redacted') AND needs_review=0
               AND (expires_at IS NULL OR expires_at>?)""",
            (mid, now_ms()),
        ).fetchone()
        if not row or has_private_evidence(conn, store._memory_dict(conn, row)["evidence_ids"]):
            return "commitments_ignored"
        last = conn.execute(
            "SELECT sent_at_ms, request_id FROM mobile_receipts WHERE operation='ack' AND subject=?",
            (mid,),
        ).fetchone()
        if last and (sent, key) <= tuple(last):
            return "commitments_ignored"
        tags = [t for t in json.loads(row["tags_json"]) if str(t).lower() != "completed"]
        if completed:
            tags.append("completed")
        conn.execute(
            "UPDATE memories SET tags_json=?,updated_at=?,revision=revision+1 WHERE id=?",
            (json.dumps(tags, ensure_ascii=False), now_ms(), mid),
        )
        conn.execute(
            "INSERT OR REPLACE INTO mobile_receipts VALUES ('ack',?,?,?)", (mid, sent, key)
        )
    return "commitments_acked"


def _privatize(store: HubStore, path: Path, data: dict[str, Any]) -> str:
    request_id(path, data, "override_id")
    seg = data.get("segment_id")
    if not isinstance(seg, str) or not seg.strip() or data.get("privacy_tier") != "local_only":
        raise ValueError("Only local-only downgrades are allowed")
    with store._tx(False) as conn:
        rows = conn.execute(
            """SELECT id FROM raw_events WHERE deleted=0 AND source='voice'
               AND source_id=? COLLATE NOCASE""",
            (seg.strip(),),
        ).fetchall()
    if not rows:
        return "privacy_pending_segment"
    for row in rows:
        store.update_raw_privacy(row["id"], "local_only")
    return "privacy_downgraded"


def process_mobile_feedback_queues(store: HubStore, bridge_dir: Path | str) -> dict[str, Any]:
    root = Path(bridge_dir).expanduser()
    report: dict[str, Any] = {
        "ok": True,
        "bridge_dir": str(root),
        "remembered": 0,
        "remember_duplicates_skipped": 0,
        "commitments_acked": 0,
        "commitments_ignored": 0,
        "privacy_downgraded": 0,
        "privacy_pending_segment": 0,
        "quarantined_malformed": 0,
        "errors": [],
    }
    assert_no_symlink(root)
    if not safe_directory(root):
        return report
    # Apply privacy before responding to any requests about the affected material.
    for folder, handler in (
        ("privacy_overrides", _privatize),
        ("commitment_acks", _ack),
        ("remember_queue", _remember),
    ):
        directory = root / folder
        for subdir in ("failed", "processed"):
            assert_no_symlink(directory / subdir)
        for path in queue_files(directory):
            try:
                outcome = handler(store, path, read_request(path))
                report[outcome] += 1
                if outcome != "privacy_pending_segment":
                    archive_request(path)
            except (HubStoreError, OSError) as exc:
                report["ok"] = False
                report["errors"].append(f"{folder}:{type(exc).__name__}")
            except (ValueError, TypeError, OverflowError, RecursionError):
                archive_request(path, failed=True)
                report["quarantined_malformed"] += 1
    return report
