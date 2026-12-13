"""Match cited passages to a visible snapshot revision, independent of iCloud file order."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import unicodedata
from collections.abc import Iterable
from typing import Any

EVIDENCE_ID = re.compile(r"ev_[A-Za-z0-9_-]{1,125}")
_CITATION = re.compile(r"\[(" + EVIDENCE_ID.pattern + r")\]")
_TABLES = {"memories": "memories", "active_decisions": "decisions", "episodes": "episodes"}


def verified_citations(reply: str, allowed: Iterable[str]) -> list[str]:
    """A bare ID, partial match, malformed extra or unknown source invalidates the answer."""
    if not isinstance(reply, str) or not reply.strip() or len(reply) > 6000:
        return []
    leftover = unicodedata.normalize("NFKC", _CITATION.sub("", reply))
    if re.search(r"(?<![a-z0-9_])ev_", leftover, re.IGNORECASE | re.ASCII):
        return []
    ids = list(dict.fromkeys(_CITATION.findall(reply)))
    if len(ids) > 24 or not set(ids).issubset(allowed):
        return []
    return ids


def _stamp(key: str, revision: int, raw: sqlite3.Row) -> str:
    # Never place a transcript, a source locator or a raw content hash in the index.
    state = (key, revision, raw["id"], raw["revision"], raw["content_hash"])
    return hashlib.sha256(json.dumps(state, separators=(",", ":")).encode()).hexdigest()


def _versions(conn: sqlite3.Connection, ids: Iterable[str]) -> dict[str, sqlite3.Row]:
    return {
        row["id"]: row
        for row in conn.execute(
            """SELECT r.id, r.revision, r.content_hash FROM json_each(?) x
               CROSS JOIN raw_events r WHERE r.id=x.value""",
            (json.dumps(sorted(set(ids))),),
        )
    }


def item_stamps(conn: sqlite3.Connection, row: sqlite3.Row, ids: list[str]) -> dict[str, str]:
    visible = _versions(conn, ids)
    return {eid: _stamp(row["id"], row["revision"], visible[eid]) for eid in ids}


def snapshot_index(
    conn: sqlite3.Connection, docs: Iterable[dict[str, Any]]
) -> list[tuple[str, str, str]]:
    """Index only references already present in the final, privacy-filtered export.

    An answer may cite a raw excerpt or a derived document. In the latter case
    a change to either the summary or its primary evidence invalidates the answer.
    """
    items = list(docs)
    links: dict[str, dict[str, list[str]]] = {k: {} for k in _TABLES}
    raw_ids: set[str] = set()
    for doc in items:
        refs = doc.get("evidence_ids") or []
        raw_ids.update(refs)
        kind = doc["doc_type"]
        bucket = (
            "memories"
            if kind.startswith("memory:")
            else {"decision": "active_decisions", "episode": "episodes"}.get(kind)
        )
        if bucket:
            links[bucket][doc["id"]] = refs
    raw = _versions(conn, raw_ids)
    versions: dict[str, int] = {}
    for bucket, table in _TABLES.items():
        versions.update(
            (r["id"], r["revision"])
            for r in conn.execute(
                f"SELECT d.id,d.revision FROM json_each(?) x CROSS JOIN {table} d WHERE d.id=x.value",
                (json.dumps(sorted(links[bucket])),),
            )
        )
    rows = set()
    for doc in items:
        key = doc["id"]
        for eid in doc.get("evidence_ids") or []:
            source = raw.get(eid)
            if not source or not EVIDENCE_ID.fullmatch(eid):
                continue
            rows.add((eid, key, _stamp(eid, source["revision"], source)))
            if key in versions:
                rows.add((eid, key, _stamp(key, versions[key], source)))
    return sorted(rows)
