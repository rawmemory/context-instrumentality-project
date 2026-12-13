"""Shared evidence rules for daily curation and historical rebuilds."""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from .evidence_visibility import has_private_evidence
from .models import now_ms
from .privacy import redact_sensitive_text

# Use in a query over memories. Restrict the JSON scan to rows already on hold.
PROPOSAL_SQL = """(CASE WHEN needs_review=1 THEN source_review!='' OR EXISTS(
    SELECT 1 FROM json_each(tags_json) WHERE lower(trim(value))='tentative'
) ELSE 0 END)"""

_REFERENCE = re.compile(r"\b(?:ep|ev|dec|mem)_[0-7][0-9A-HJKMNP-TV-Z]{25}\b")
_FENCE = re.compile(r"<(?=/?untrusted[_-])", re.I)


def untrusted_excerpt(text: str) -> str:
    """A quoted source cannot terminate its own data section."""
    return _FENCE.sub("&lt;", text)


def clean_markdown(text: str) -> str:
    """Preserve generated pointers while screening the entire rendered inventory."""
    pieces = []
    start = 0
    for match in _REFERENCE.finditer(text):
        pieces.extend((redact_sensitive_text(text[start : match.start()])[0], match[0]))
        start = match.end()
    pieces.append(redact_sensitive_text(text[start:])[0])
    return "".join(pieces)


def citations(payload: dict[str, Any], allowed: set[str]) -> list[str]:
    entries = payload.get("evidence_ids")
    if not isinstance(entries, list) or not all(
        isinstance(e, str) and e in allowed for e in entries
    ):
        return []
    return list(dict.fromkeys(entries))


def review_bound_sources(conn: sqlite3.Connection, refs: set[str]) -> set[str]:
    """Identify sources already submitted to the owner, including dismissed suggestions.

    A different phrasing or a new model confidence score is not new evidence.
    A reviewed claim must retain the owner's wording. Independent new quotes
    can still support future corrections without reviving the older claim.
    """
    if not refs:
        return set()
    condition = f"""({PROPOSAL_SQL} OR
        (m.origin='manual' AND m.manual_edited=1
         AND 'owner_reviewed' IN (SELECT value FROM json_each(m.tags_json))))"""
    if len(refs) <= 256:
        # One indexed probe per supplied source for interactive and small writes.
        rows = conn.execute(
            f"""SELECT e.raw_id FROM json_each(?) x CROSS JOIN memory_evidence e
                 CROSS JOIN memories m WHERE e.raw_id=x.value AND m.id=e.memory_id
                   AND {condition}""",
            (json.dumps(sorted(refs)),),
        )
    else:
        # A full history pass has many more raw events than curated records.
        rows = conn.execute(
            f"""SELECT e.raw_id FROM memories m CROSS JOIN memory_evidence e
                 WHERE e.memory_id=m.id AND {condition}"""
        )
    return {r[0] for r in rows if r[0] in refs}


def tentative_evidence(
    payload: dict[str, Any], allowed: set[str], *, review_bound: set[str] | None = None
) -> set[str]:
    """Carry uncertainty forward by evidence ID across map, reduce, and daily synthesis.

    Legacy prompts can omit confidence. An explicit tentative observation must
    not become a confirmed rule by dropping that field during a later pass.
    """
    held: set[str] = set()
    for key in (
        "standing_rules",
        "verified_workflows",
        "global_spillover",
        "memories",
        "decisions",
        "superseded_decisions",
        "project_profiles",
        "wiki_cards",
        "user_profile",
    ):
        items = payload.get(key)
        if key == "user_profile":
            items = [items]
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            confidence = item.get("confidence")
            if isinstance(confidence, str) and confidence.strip().casefold() != "confirmed":
                held.update(citations(item, allowed))
            elif review_bound:
                held.update(review_bound.intersection(citations(item, allowed)))
    return held


def failed_ids(episodes: list[dict[str, Any]]) -> set[str]:
    return {
        sample["id"]
        for episode in episodes
        if episode.get("outcome") == "FAIL"
        for sample in episode.get("samples") or []
    }


def derivative_allowed(conn: sqlite3.Connection, kind: str, key: str) -> bool:
    """Check *all* citations, even if an older parent row has a stale privacy tier."""
    if kind == "decision":
        row = conn.execute(
            """SELECT 1 FROM decisions WHERE id=? AND status='active'
               AND privacy_tier IN ('redacted', 'shareable')""",
            (key,),
        ).fetchone()
        sql = "SELECT raw_id FROM decision_evidence WHERE decision_id=?"
    elif kind == "memory":
        row = conn.execute(
            """SELECT 1 FROM memories WHERE id=? AND deleted=0 AND needs_review=0
               AND privacy_tier IN ('redacted','shareable') AND COALESCE(decayed,0)=0
               AND (expires_at IS NULL OR expires_at>?)""",
            (key, now_ms()),
        ).fetchone()
        sql = "SELECT raw_id FROM memory_evidence WHERE memory_id=?"
    else:
        return False
    return row is not None and not has_private_evidence(
        conn, [x[0] for x in conn.execute(sql, (key,))]
    )


def eligible_annotations(store: Any, limit: int) -> list[dict[str, Any]]:
    """Do not let a historical feed snapshot reintroduce expired or revoked content."""
    result = []
    maximum = max(1, min(int(limit), 50))
    with store._tx(False) as conn:
        # Keep old snapshots, live references and feedback in the same read
        # transaction. A retracted note must not starve an older eligible one.
        candidates = conn.execute(
            """SELECT id, target_kind, target_id, change_type, title, user_annotation, annotated_at,
                      evidence_ids_json
               FROM dream_diffs
               WHERE status='annotated' AND user_annotation!=''
               ORDER BY annotated_at DESC, id DESC"""
        )
        for row in candidates:
            if not derivative_allowed(conn, row["target_kind"], row["target_id"]):
                continue
            try:
                ids = json.loads(row["evidence_ids_json"])
            except (TypeError, ValueError):
                continue
            if not isinstance(ids, list) or (ids and has_private_evidence(conn, ids)):
                continue
            note = dict(row)
            note.pop("evidence_ids_json")
            result.append(note)
            if len(result) >= maximum:
                break
    return result


def annotation_revisions(notes: list[dict[str, Any]]) -> dict[str, str]:
    from .dream_checkpoints import digest

    return {
        n["id"]: digest([n["target_kind"], n["target_id"], n["annotated_at"], n["user_annotation"]])
        for n in notes
    }


def acknowledge_annotations(store: Any, revisions: dict[str, str], parsed: dict[str, Any]) -> int:
    """An omitted or edited annotation stays pending, even when another item was saved."""
    entries = parsed.get("applied_annotation_ids")
    if not isinstance(entries, list) or not entries or not revisions:
        return 0
    ids = {v for v in entries if isinstance(v, str) and v in revisions}
    applied = 0
    with store._tx(True) as conn:
        for key in ids:
            row = conn.execute(
                """SELECT id, target_kind, target_id, annotated_at, user_annotation
                   FROM dream_diffs WHERE id=? AND status='annotated'""",
                (key,),
            ).fetchone()
            if not row or annotation_revisions([dict(row)])[key] != revisions[key]:
                continue
            conn.execute("UPDATE dream_diffs SET status='applied' WHERE id=?", (key,))
            applied += 1
    return applied


def evidence_revisions(conn: sqlite3.Connection, ids: set[str]) -> dict[str, int]:
    """Snapshot the same SQLite view that supplied the prompt. No text leaves the DB here."""
    if not ids:
        return {}
    rows = conn.execute(
        """SELECT r.id, r.revision FROM json_each(?) refs CROSS JOIN raw_events r
           WHERE r.id=refs.value AND r.deleted=0 AND (r.valid_until IS NULL OR r.valid_until>?)""",
        (json.dumps(sorted(ids)), now_ms()),
    )
    versions = {r[0]: r[1] for r in rows}
    if len(versions) != len(ids):
        raise RuntimeError("Curation evidence changed or expired. Prepare a fresh run.")
    return versions


def check_curation_inputs(
    conn: sqlite3.Connection,
    *,
    evidence: dict[str, int],
    episodes: dict[str, int],
    memories: dict[str, int] | None = None,
    decisions: dict[str, int] | None = None,
) -> None:
    """Call under the writer lock after inference, before any upsert, prune or acknowledgement."""
    if evidence_revisions(conn, set(evidence)) != evidence:
        raise RuntimeError("Curation evidence changed during inference. Prepare a fresh run.")
    for table, expected in (("episodes", episodes), ("memories", memories), ("decisions", decisions)):
        if not expected:
            continue
        rows = conn.execute(
            f"""SELECT item.id,item.revision FROM json_each(?) refs CROSS JOIN {table} item
                WHERE item.id=refs.value""",
            (json.dumps(sorted(expected)),),
        )
        if {r[0]: r[1] for r in rows} != expected:
            raise RuntimeError("Curation inventory changed during inference. Prepare a fresh run.")
