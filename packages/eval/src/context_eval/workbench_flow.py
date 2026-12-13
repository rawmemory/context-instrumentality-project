"""Read graph candidates in a single snapshot without paging private payloads into Python."""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from dataclasses import dataclass

from context_hub.evidence_visibility import evidence_sql


@dataclass
class FlowPage:
    memory_ids: list[str]
    decision_ids: list[str]
    supersedes: dict[str, list[str]]
    shared: dict[tuple[str, str], int] | None
    truncated: bool


def select_flow_page(
    conn: sqlite3.Connection,
    *,
    memory_columns: set[str],
    focus_id: str | None,
    project: str | None,
    kind: str | None,
    agent: bool,
    private_only: bool,
    include_superseded: bool,
    include_dismissed: bool,
    dismissed: list[str],
    now: int,
    limit: int | None,
    check_citations: bool = False,
) -> FlowPage:
    """Rank all visible candidates by overlap, then hydrate only the winning IDs.

    Free-text queries need evidence excerpts to choose their winners and pass
    limit=None. A single extra row distinguishes a full page from truncation.
    """
    privacy = "1"
    if agent:
        privacy = "privacy_tier != 'local_only'"
    elif private_only:
        privacy = "privacy_tier = 'local_only'"
    allowed_mem = privacy + (" AND needs_review=0" if agent else "")
    if agent and check_citations:
        allowed_mem += " AND " + evidence_sql("memory", at_ms=now)
        privacy += " AND " + evidence_sql("decision", at_ms=now)
    evidence = "AND r.privacy_tier!='local_only'" if agent else ""
    inactive = ["COALESCE(deleted,0) != 0"]
    if "expires_at" in memory_columns:
        inactive.append("expires_at <= :now AND expires_at IS NOT NULL")
    if "decayed" in memory_columns:
        inactive.append("COALESCE(decayed,0) != 0")
    usage = "COALESCE(usage_count,0)" if "usage_count" in memory_columns else "0"
    params = {
        "now": now,
        "focus": focus_id,
        "project": project,
        "kind": kind or "all",
        "dismissed": json.dumps(dismissed),
        "show_dismissed": include_dismissed,
        "show_superseded": include_superseded,
        "count": limit + 1 if limit is not None else -1,
    }
    # Feedback is local input. Bind it as data, including when there are too
    # many dismissals for SQLite's positional parameter limit.
    scope = ""
    if project in {"global", "__global__"}:
        scope = "AND trim(COALESCE(project,'')) IN ('','unassigned')"
    elif project:
        scope = "AND trim(project) = :project AND :project != 'unassigned'"
    mem_fb = dec_fb = "0"
    if dismissed:
        mem_fb = "('memory:' || id) IN (SELECT value FROM json_each(:dismissed))"
        dec_fb = "('decision:' || id) IN (SELECT value FROM json_each(:dismissed))"
    candidates = f"""
        WITH candidates AS (
          SELECT 'memory' AS family, id, ({" OR ".join(inactive)} OR {mem_fb}) AS hidden,
                 0 AS superseded, {usage} AS uses,
                 COALESCE(NULLIF(updated_at,0),created_at,0) AS recency
            FROM memories
           WHERE {allowed_mem} {scope}
             AND (:kind IN ('memory','all') OR (:kind!='decision' AND COALESCE(NULLIF(kind,''),'fact')=:kind))
          UNION ALL
          SELECT 'decision', id, (COALESCE(status,'')='retracted' OR {dec_fb}),
                 COALESCE(NULLIF(status,''),'active') != 'active', 0,
                 COALESCE(NULLIF(updated_at,0),NULLIF(created_at,0),valid_at,0)
            FROM decisions
           WHERE {privacy} {scope}
             AND :kind IN ('decision','all') AND (:show_superseded OR COALESCE(status,'')!='superseded')
        ), visible AS (
          SELECT * FROM candidates WHERE :show_dismissed OR NOT hidden
        )"""
    if limit is None:
        sql = candidates + " SELECT family,id,0 FROM visible ORDER BY recency DESC, id"
    else:
        # The two foreign keys are mutually exclusive by family. Left joins keep
        # zero-evidence items in play, while count(r.id) ignores invisible links.
        # Degrees include every eligible owner, even those below this page.
        sql = (
            candidates
            + f""",
        evidence_owners AS (
          SELECT v.*, r.id AS raw_id, count(r.id) OVER (PARTITION BY r.id) AS owners
            FROM visible v
            LEFT JOIN memory_evidence me ON v.family='memory' AND me.memory_id=v.id
            LEFT JOIN decision_evidence de ON v.family='decision' AND de.decision_id=v.id
            LEFT JOIN raw_events r ON r.id=COALESCE(me.raw_id,de.raw_id) AND r.deleted=0 {evidence}
        )
        SELECT family, id, sum(owners>1) AS shared
          FROM evidence_owners
         GROUP BY family,id
         ORDER BY id=:focus DESC, (hidden OR superseded),
                  shared DESC, count(raw_id) DESC, uses DESC, recency DESC, id
         LIMIT :count"""
        )
    ranked = conn.execute(sql, params).fetchall()
    truncated = limit is not None and len(ranked) > limit
    winners = ranked[:limit]
    memory_ids = [key for family, key, _ in winners if family == "memory"]
    decision_ids = [key for family, key, _ in winners if family == "decision"]
    shared = {(family, key): count for family, key, count in winners} if truncated else None
    supersedes: dict[str, list[str]] = defaultdict(list)
    if decision_ids:
        # Include earlier decisions even when their project or status removed
        # them from the page. Their own privacy still applies.
        for key, parent in conn.execute(
            f"""SELECT id, trim(superseded_by) FROM decisions
                WHERE {privacy} AND trim(superseded_by) IN (SELECT value FROM json_each(?))
                ORDER BY COALESCE(updated_at,created_at,valid_at,0) DESC, id""",
            (json.dumps(decision_ids),),
        ):
            supersedes[parent].append(key)
    return FlowPage(memory_ids, decision_ids, dict(supersedes), shared, truncated)
