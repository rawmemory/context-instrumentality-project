"""Fail-Closed Redacted Mobile Snapshot Exporter & Feedback Queue Consumer (`REC-221`).

Exports a read-only mobile snapshot into the user's own iCloud Drive container
(`~/Library/Mobile Documents/iCloud~...~RecordForAgent/Documents/RawMemory/` or custom dir):
- `MEMORY.md` (rendered strictly from verified shareable/redacted data, capped <=200 lines)
- `memory_v2.json` (`about_me`, `active_projects`, `people`, `commitments`, `knowledge_cards`)
- `timeline/YYYY-MM-DD.json` (scene-grouped moments with 100% L0-verified verbatim quotes)
- `people/<slug>.md` (Markdown person profiles)
- `mobile_fts.sqlite` (lightweight read-only SQLite FTS5 index for <10ms offline mobile search)
- `snapshot_manifest.json` (written LAST atomically with SHA-256 checksums for every exported file)

Hard security invariants:
1. NEVER reads, imports, or references `context-vault`.
2. Strictly excludes every `local_only` or `source='vault'` raw event, memory, episode, decision,
   project profile, user profile, or knowledge card, including items whose evidence references
   any `local_only` / `vault` record.
3. Prunes stale `timeline/*.json` and `people/*.md` files on re-export so downgraded/deleted data
   cannot linger in iCloud Drive.
4. Refuses symlinks and validates every generated filename against strict allowlist regexes.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import tempfile
from contextlib import closing, nullcontext
from itertools import islice
from pathlib import Path
from typing import Any

from .atomic_io import atomic_write_json, atomic_write_text, ensure_valid_tempdir
from .audio_curation import transcript_hash
from .audio_highlights import marked_turns, matches_reviewed_turn
from .audio_narrative import build_fallback_timeline_days, validate_and_filter_timeline_day
from .cloud_files import local_file_stat, safe_directory
from .evidence_visibility import evidence_sql, lookup_only_ids, safe_text, voice_event
from .evidence_visibility import has_private_evidence as _has_private_evidence
from .markdown_sync import cap_markdown_index
from .mobile_feedback import process_mobile_feedback_queues as process_mobile_feedback_queues
from .mobile_grounding import commitment_versions, snapshot_index
from .mobile_publish import assert_no_symlink as _assert_not_symlink
from .mobile_publish import prewarm_owned_cloud_files, publish_snapshot
from .models import now_ms
from .privacy import redact_sensitive_text
from .store import HubStore, HubStoreError
from .voice_calendar import closing_dates_match, moment_dates_match

MOBILE_SNAPSHOT_SCHEMA_VERSION = 1
_SLUG_RE = re.compile(r"[^\w\u4e00-\u9fff-]+", re.UNICODE)


def _anchor_and_split_scenes(day: dict[str, Any], by_id: dict[str, dict[str, Any]]) -> None:
    scenes = []
    for scene in day["scenes"]:
        current = None
        for moment in scene["moments"]:
            event = by_id[moment["evidence_id"]]
            title = moment.pop("scene_title", None) or scene["title"]
            if current is None or current["title"] != title:
                current = {
                    **scene,
                    "title": title,
                    "moments": [],
                    "started_at_ms": event["t_start"],
                    "ended_at_ms": event["t_start"],
                    "scene_id": f"scn_{day['date']}_{len(scenes) + 1:02d}",
                }
                scenes.append(current)
            current["ended_at_ms"] = max(current["ended_at_ms"], event["t_end"] or event["t_start"])
            current["moments"].append(moment)
            anchor = moment["audio_anchor"]
            quote = moment["verbatim_quote"]
            if not anchor or not quote:
                continue
            pinned = marked_turns(event["context"], event["spans"], event["body_text"])
            for span in [*pinned, *event["spans"]]:
                if not isinstance(span, dict) or quote not in str(span.get("text") or ""):
                    continue
                try:
                    start, end = float(span["start"]), float(span["end"])
                except (ValueError, OverflowError, TypeError, KeyError):
                    continue
                if math.isfinite(end) and 0 <= start < end <= anchor["duration_seconds"]:
                    anchor.update(offset_seconds=start, duration_seconds=round(end - start, 3))
                    break
    day["scenes"] = scenes


def _slug(text: str, max_len: int = 48) -> str:
    cleaned = _SLUG_RE.sub("-", (text or "").strip()).strip("-").lower()
    return (cleaned[:max_len].strip("-")) or "unknown"


def _sha256_file(path: Path) -> tuple[str, int]:
    h = hashlib.sha256()
    total = 0
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(128 * 1024), b""):
            h.update(chunk)
            total += len(chunk)
    return h.hexdigest(), total


def discover_default_mobile_export_dir(home: Path | None = None) -> Path | None:
    """Resolve `RAW_MEMORY_MOBILE_EXPORT_DIR` or native iCloud `Record for Agent/Documents/RawMemory`."""
    env_dir = os.environ.get("RAW_MEMORY_MOBILE_EXPORT_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser()
    h = (home or Path.home()).expanduser()
    mobile_docs = h / "Library" / "Mobile Documents"
    if mobile_docs.is_dir():
        try:
            containers = sorted(
                p
                for p in mobile_docs.iterdir()
                if p.is_dir() and not p.is_symlink() and "recordforagent" in p.name.lower()
            )
        except OSError:
            containers = []
        if containers:
            return containers[0] / "Documents" / "RawMemory"
    return None


def _load_shareable_knowledge_cards(
    data_dir: Path,
    hub_conn: sqlite3.Connection,
    limit: int = 120,
) -> list[dict[str, Any]]:
    """Fail-closed reader for `knowledge_cards.sqlite3` excluding `local_only`, `vault`, and tainted evidence."""
    kc_db = data_dir / "knowledge_cards.sqlite3"
    if not local_file_stat(kc_db):
        return []
    cards: list[dict[str, Any]] = []
    try:
        conn = sqlite3.connect(f"file:{kc_db}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(knowledge_cards)").fetchall()}
            # Fail closed if required privacy column is absent
            if not {"privacy_tier", "status"} <= cols:
                return []
            where = ["privacy_tier IN ('shareable', 'redacted')"]
            if "deleted" in cols:
                where.append("COALESCE(deleted, 0) = 0")
            if "status" in cols:
                where.append("status = 'archived'")
            if "primary_source" in cols:
                where.append("COALESCE(primary_source, '') != 'vault'")

            has_items_tbl = (
                conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='knowledge_items'"
                ).fetchone()
                is not None
            )
            order_col = "updated_at" if "updated_at" in cols else "rowid"
            rows = conn.execute(
                f"SELECT * FROM knowledge_cards WHERE {' AND '.join(where)} ORDER BY {order_col} DESC LIMIT ?",
                (limit,),
            ).fetchall()
            for r in rows:
                rd = dict(r)
                sources_raw = str(rd.get("sources_json") or "[]")
                try:
                    sources = [str(s).lower() for s in json.loads(sources_raw)]
                except (ValueError, TypeError):
                    continue
                if any(src == "vault" or src.startswith("vault.") for src in sources):
                    continue

                card_id = str(rd.get("id") or "")
                card_ev_ids: list[str] = []
                invalid = False
                if has_items_tbl and card_id:
                    item_rows = conn.execute(
                        "SELECT evidence_ids_json,state,source_type FROM knowledge_items WHERE card_id=?",
                        (card_id,),
                    ).fetchall()
                    for ir in item_rows:
                        try:
                            if ir["state"] != "accepted" or str(
                                ir["source_type"]
                            ).lower().startswith("vault"):
                                invalid = True
                                break
                            parsed = json.loads(ir["evidence_ids_json"] or "[]")
                            if not isinstance(parsed, list) or not parsed:
                                invalid = True
                                break
                            card_ev_ids.extend(str(x) for x in parsed)
                        except (ValueError, TypeError):
                            invalid = True
                            break
                if invalid or _has_private_evidence(hub_conn, card_ev_ids):
                    continue

                # An archived card lives in a separate database. User corrections
                # replace the words behind a stable source ID. Require a
                # subsequent review before those statements can leave the Mac.
                try:
                    last_update = int(rd.get("updated_at") or rd.get("created_at") or 0)
                    reviewed_at = (
                        int(rd.get("archived_at") or 0) if "archived_at" in rd else last_update
                    )
                except (TypeError, ValueError, OverflowError):
                    continue
                if hub_conn.execute(
                    """SELECT 1 FROM json_each(?) refs CROSS JOIN raw_events r
                       WHERE r.id=refs.value AND COALESCE(
                           json_extract(r.event_json,'$.context.transcript_edited_at_ms'),
                           json_extract(r.event_json,'$.context.evidence_edited_at_ms'),
                           CASE WHEN r.source='voice'
                                AND json_extract(r.event_json,'$.context.raw_asr_transcript') IS NOT NULL
                                THEN COALESCE(json_extract(r.event_json,'$.context.verified_at_ms'), r.updated_at)
                           END
                       ) >= ?
                       LIMIT 1""",
                    (json.dumps(card_ev_ids), reviewed_at),
                ).fetchone():
                    continue

                title, _ = redact_sensitive_text(str(rd.get("title") or "").strip())
                summary, _ = redact_sensitive_text(
                    str(rd.get("summary") or rd.get("conclusion") or "").strip()[:400]
                )
                if not title and not summary:
                    continue
                cards.append(
                    {
                        "id": card_id,
                        "title": title[:140],
                        "summary": summary,
                        "topic": safe_text(rd.get("project") or rd.get("topic")).strip() or None,
                        "evidence_ids": sorted(set(card_ev_ids))[:16],
                        "updated_at": last_update,
                    }
                )
        finally:
            conn.close()
    except sqlite3.Error:
        return []
    return cards


def _search_pairs(doc: dict[str, Any]) -> str:
    """Add Han pairs and preserve item numbers embedded in unspaced text."""
    pairs: dict[str, None] = {}
    for col in ("title", "body", "project"):
        # Keep the display text untouched. unicode61 would index
        # "查ABC123状态" as one word and "REC-22今天" as "REC" and "22今天".
        for ticket in re.finditer(
            r"(?<![A-Za-z0-9])[A-Za-z]{2,32}[-_]?[0-9]{1,16}[A-Za-z0-9]{0,8}(?![A-Za-z0-9])",
            doc.get(col) or "",
        ):
            source = ticket.string
            left = source[ticket.start() - 1] if ticket.start() else ""
            right = source[ticket.end():ticket.end() + 1]
            if left.isalnum() or right.isalnum():
                pairs.setdefault(ticket[0], None)
        for run in re.findall(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]{2,}", doc.get(col) or ""):
            for i in range(len(run) - 1):
                pairs.setdefault(run[i : i + 2], None)
    return " ".join(pairs)


def _build_mobile_fts_sqlite(
    dest_path: Path, docs: list[dict[str, Any]], index: list[tuple[str, str, str]]
) -> None:
    """Atomically construct a compact read-only FTS5 SQLite index for mobile offline recall."""
    _assert_not_symlink(dest_path)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=dest_path.parent, prefix=".mobile-fts-", suffix=".sqlite")
    os.close(fd)
    tmp_path = Path(tmp_name)
    # Deduplicate by `id` so `docs_fts` never accumulates duplicate rows
    deduped: dict[str, dict[str, Any]] = {}
    for d in docs:
        doc_id = str(d.get("id") or "").strip()
        if doc_id:
            deduped[doc_id] = d
    try:
        conn = sqlite3.connect(str(tmp_path))
        try:
            conn.execute("PRAGMA journal_mode = DELETE")
            conn.execute("PRAGMA synchronous = FULL")
            conn.execute(
                """CREATE TABLE docs (
                    id TEXT PRIMARY KEY,
                    doc_type TEXT NOT NULL,
                    title TEXT NOT NULL,
                    body TEXT NOT NULL,
                    project TEXT,
                    source TEXT,
                    evidence_ids_json TEXT NOT NULL DEFAULT '[]',
                    updated_at INTEGER NOT NULL DEFAULT 0
                )"""
            )
            conn.execute(
                """CREATE VIRTUAL TABLE docs_fts USING fts5(
                    id UNINDEXED,
                    title,
                    body,
                    project,
                    han_pairs,
                    tokenize='unicode61 remove_diacritics 2'
                )"""
            )
            conn.execute("""CREATE TABLE evidence_index (
                evidence_id TEXT NOT NULL, doc_id TEXT NOT NULL, stamp TEXT NOT NULL,
                PRIMARY KEY(evidence_id, stamp, doc_id)) WITHOUT ROWID""")
            conn.executemany("INSERT INTO evidence_index VALUES (?,?,?)", index)
            # FTS rowid is the stable tie-break for common phrases. Assign the
            # lowest IDs to the newest items before building either table.
            for d in sorted(deduped.values(), key=lambda row: -int(row.get("updated_at") or 0)):
                conn.execute(
                    """INSERT INTO docs
                       (id, doc_type, title, body, project, source, evidence_ids_json, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        d["id"],
                        d["doc_type"],
                        d["title"],
                        d["body"],
                        d.get("project"),
                        d.get("source"),
                        json.dumps(d.get("evidence_ids") or [], ensure_ascii=False),
                        int(d.get("updated_at") or 0),
                    ),
                )
                conn.execute(
                    "INSERT INTO docs_fts (id, title, body, project, han_pairs) VALUES (?,?,?,?,?)",
                    (d["id"], d["title"], d["body"], d.get("project") or "", _search_pairs(d)),
                )
            conn.commit()
            conn.execute("VACUUM")
        finally:
            conn.close()
        os.replace(tmp_path, dest_path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def export_mobile_snapshot(
    store: HubStore,
    output_dir: Path | str,
    *,
    max_days: int = 30,
) -> dict[str, Any]:
    """Export strictly redacted, read-only mobile snapshot for Record for Agent 2.0 / Raw Memory Mobile."""
    out = Path(output_dir).expanduser()
    _assert_not_symlink(out)
    resolved_out = out.resolve()
    if not store.in_memory:
        data_resolved = store.data_dir.resolve()
        md_resolved = store.markdown.root.resolve()
        if data_resolved.is_relative_to(resolved_out) or resolved_out.is_relative_to(data_resolved):
            raise HubStoreError("Refusing to export mobile snapshot over HubStore data_dir", 400)
        if md_resolved.is_relative_to(resolved_out) or resolved_out.is_relative_to(md_resolved):
            raise HubStoreError(
                "Refusing to export mobile snapshot over live markdown directory", 400
            )

    # Build off-cloud. If the hub changes underneath the staging read (including
    # privacy revocation), discard the generation and let the next sync retry.
    guard = (
        nullcontext(None)
        if store.in_memory
        else closing(
            sqlite3.connect(store.db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=20)
        )
    )
    ensure_valid_tempdir()
    with guard as watcher, tempfile.TemporaryDirectory(prefix="rm-mobile-") as tmp:
        version = watcher.execute("PRAGMA data_version").fetchone()[0] if watcher else None
        stage = Path(tmp).resolve()
        result = _render_snapshot(store, stage, max_days=max_days)
        prewarm_owned_cloud_files(store.data_dir, stage, resolved_out)
        with store._tx(not store.read_only):
            if watcher and version != watcher.execute("PRAGMA data_version").fetchone()[0]:
                raise HubStoreError(
                    "Raw Memory changed while preparing mobile snapshot. Retry sync.", 409
                )
            result.update(publish_snapshot(store.data_dir, stage, resolved_out, allow_hydrate=False))
        return result


def _render_snapshot(store: HubStore, out: Path, *, max_days: int) -> dict[str, Any]:
    out.mkdir(parents=True, exist_ok=True)
    timeline_dir = out / "timeline"
    people_dir = out / "people"
    _assert_not_symlink(timeline_dir)
    _assert_not_symlink(people_dir)
    timeline_dir.mkdir(parents=True, exist_ok=True)
    people_dir.mkdir(parents=True, exist_ok=True)

    now = now_ms()
    fts_docs: list[dict[str, Any]] = []
    exported_files: list[Path] = []

    shareable_projects = [
        p
        for p in store.list_projects(agent=True)
        if str(p.get("project") or "").strip() not in {"", "unassigned", "vault"}
    ]
    shareable_proj_names = {str(p["project"]) for p in shareable_projects}
    raw_project_profiles = store.list_project_profiles(agent=True)
    raw_user_profile = store.get_user_profile(agent=True)

    with store._tx(False) as conn:
        m_cols = store._memory_columns(conn)
        mem_where = ["deleted=0", "needs_review=0", "privacy_tier IN ('shareable', 'redacted')"]
        mem_params: list[Any] = []
        if "decayed" in m_cols:
            mem_where.append("COALESCE(decayed, 0) = 0")
        if "expires_at" in m_cols:
            mem_where.append("(expires_at IS NULL OR expires_at > ?)")
            mem_params.append(now)

        # Evaluate original links in this read transaction, before trimming
        # history. Revoked or unreviewed items must not consume a visible slot.
        mem_where.append(evidence_sql("memory", at_ms=now))
        safe_memories = [
            store._memory_dict(conn, r)
            for r in conn.execute(
                f"""SELECT * FROM memories WHERE {' AND '.join(mem_where)}
                    ORDER BY updated_at DESC, id LIMIT 600""",
                mem_params,
            )
        ]
        task_versions = commitment_versions(conn, safe_memories)
        safe_decisions = [
            store._decision_dict(conn, r)
            for r in conn.execute(
                f"""SELECT * FROM decisions
                    WHERE status='active' AND privacy_tier IN ('shareable', 'redacted')
                      AND {evidence_sql("decision", at_ms=now)}
                    ORDER BY updated_at DESC, id LIMIT 200"""
            )
        ]
        lookup_only = lookup_only_ids(conn, safe_memories + safe_decisions)
        safe_episodes = [
            store._episode_dict(conn, r, agent=True)
            for r in conn.execute(
                f"""SELECT * FROM episodes
                    WHERE {evidence_sql("episode", at_ms=now)}
                      AND (trim(title)!='' OR trim(summary)!='' OR trim(overview)!='')
                    ORDER BY t_end DESC, id LIMIT 150"""
            )
        ]

        # Filter user_profile & project_profiles under the same fail-closed evidence gate
        profile_traits: list[dict[str, Any]] = []
        if isinstance(raw_user_profile, dict) and not _has_private_evidence(
            conn, list(raw_user_profile.get("evidence_ids") or [])
        ):
            for trait_text in list(raw_user_profile.get("static_traits") or []):
                val, _ = redact_sensitive_text(str(trait_text or "").strip())
                if val:
                    profile_traits.append({"category": "trait", "project": None, "summary": val})
            for focus_item in list(raw_user_profile.get("dynamic_focus") or []):
                if not isinstance(focus_item, dict):
                    continue
                proj = str(focus_item.get("project") or "").strip() or None
                if proj and proj not in shareable_proj_names:
                    continue
                val, _ = redact_sensitive_text(
                    str(
                        focus_item.get("text")
                        or focus_item.get("summary")
                        or focus_item.get("focus")
                        or ""
                    ).strip()
                )
                if val:
                    profile_traits.append(
                        {"category": "focus", "project": safe_text(proj) or None, "summary": val}
                    )

        project_profiles: list[dict[str, Any]] = []
        for pp in raw_project_profiles:
            pname = str(pp.get("project") or "").strip()
            if not pname or pname in {"vault", "unassigned"} or pname not in shareable_proj_names:
                continue
            if _has_private_evidence(conn, list(pp.get("evidence_ids") or [])):
                continue
            disp, _ = redact_sensitive_text(str(pp.get("display_name") or pname).strip())
            summary, _ = redact_sensitive_text(str(pp.get("summary") or "").strip())
            project_profiles.append(
                {
                    "project": safe_text(pname),
                    "display_name": disp,
                    "summary": summary,
                    "updated_at": int(pp.get("updated_at") or 0),
                }
            )

        # Fetch newest shareable voice L0 records first (DESC -> reversed to ASC) so today is never truncated
        cutoff_ms = now - max(1, max_days) * 86_400_000
        with closing(conn.execute(
            """SELECT id, source, source_id, t_start, t_end, title, body_text, event_json, privacy_tier
               FROM raw_events
               WHERE deleted=0 AND source='voice'
                 AND privacy_tier IN ('shareable', 'redacted')
                 AND (valid_until IS NULL OR valid_until > ?)
                 AND t_start >= ?
               ORDER BY t_start DESC, id""",
            (now, cutoff_ms),
        )) as cursor:
            reviewed = (event for row in cursor if (event := voice_event(row)))
            voice_events = list(islice(reviewed, 10_000))
        voice_events.reverse()

        knowledge_cards = _load_shareable_knowledge_cards(store.data_dir, conn)

    l0_voice_texts = {e["id"]: e["body_text"] for e in voice_events}

    # 1. Build & validate timeline/YYYY-MM-DD.json (strict YYYY-MM-DD filename allowlist + prune stale days)
    fallback_days = build_fallback_timeline_days(voice_events, max_days=max_days)
    narratives_dir = store.data_dir / "mobile_narratives"
    quote_fidelity_stats = {
        "moments_in": 0,
        "moments_kept": 0,
        "moments_dropped_private_or_missing": 0,
        "quotes_verified": 0,
        "quotes_stripped_unfaithful": 0,
    }
    by_id = {e["id"]: e for e in voice_events}
    merged_days = fallback_days
    if safe_directory(narratives_dir):
        for day_key, day in merged_days.items():
            p = narratives_dir / f"{day_key}.json"
            if not local_file_stat(p):
                continue
            try:
                raw_doc = json.loads(p.read_text(encoding="utf-8"))
                if not isinstance(raw_doc, dict) or raw_doc.get("date") != day_key:
                    continue
                validated, stats = validate_and_filter_timeline_day(raw_doc, l0_voice_texts)
                for key in quote_fidelity_stats:
                    quote_fidelity_stats[key] += stats[key]
                # Never use a stale scene title or closing after a citation went
                # private, changed day, expired or had its transcript corrected.
                current = {m["evidence_id"] for sc in day["scenes"] for m in sc["moments"]}
                prior = {m["evidence_id"]: m for sc in raw_doc["scenes"] for m in sc["moments"]}
                if (
                    not prior
                    or stats["moments_dropped_private_or_missing"]
                    or stats["quotes_stripped_unfaithful"]
                    or not set(prior) <= current
                    or any(
                        m.get("transcript_hash") != transcript_hash(l0_voice_texts[eid])
                        or not matches_reviewed_turn(by_id[eid], str(m.get("verbatim_quote") or ""))
                        or not moment_dates_match(by_id[eid], m)
                        for eid, m in prior.items()
                    )
                ):
                    continue
                descriptions = {
                    m["evidence_id"]: m for sc in validated["scenes"] for m in sc["moments"]
                }
                # Leave later, uncurated recordings in place. Model supplied paths,
                # timestamps, record IDs and unverified quotes are never copied.
                for scene in day["scenes"]:
                    for moment in scene["moments"]:
                        eid = moment["evidence_id"]
                        if (desc := descriptions.get(eid)) and desc["verbatim_quote"]:
                            moment.update(
                                {k: desc[k] for k in ("headline", "summary", "verbatim_quote")}
                            )
                            moment["scene_title"] = safe_text(prior[eid].get("scene_title"))[:36]
                closing_text = validated["nightly_closing"]
                if closing_text and closing_dates_match(closing_text, (by_id[i] for i in prior)):
                    day["nightly_closing"] = closing_text
            except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
                continue
    for day in merged_days.values():
        _anchor_and_split_scenes(day, by_id)
    selected_day_keys = sorted(merged_days.keys(), reverse=True)[: max(1, max_days)]
    for day_key in selected_day_keys:
        fname = f"{day_key}.json"
        day_path = timeline_dir / fname
        _assert_not_symlink(day_path)
        day_doc = merged_days[day_key]
        atomic_write_json(day_path, day_doc)
        for scene in day_doc["scenes"]:
            for moment in scene["moments"]:
                fts_docs.append(
                    {
                        "id": moment["moment_id"],
                        "doc_type": "voice_moment",
                        "source": "voice",
                        "title": moment["headline"],
                        "body": moment["summary"],
                        "evidence_ids": [moment["evidence_id"]],
                        "updated_at": scene["started_at_ms"],
                    }
                )
        exported_files.append(day_path)

    # 2. Classify Memory v2 sections + people/*.md (with collision disambiguation + stale prune)
    about_me: list[dict[str, Any]] = []
    people: list[dict[str, Any]] = []
    commitments: list[dict[str, Any]] = []
    general_memories: list[dict[str, Any]] = []
    used_person_slugs: set[str] = set()

    for mem in safe_memories:
        title, _ = redact_sensitive_text(str(mem.get("title") or "").strip())
        body, _ = redact_sensitive_text(str(mem.get("body") or "").strip())
        item = {
            "id": str(mem["id"]),
            "title": title,
            "body": body,
            "kind": str(mem.get("kind") or "fact"),
            "project": safe_text(mem.get("project")) or None,
            "tags": [
                safe_text(t) for t in mem.get("tags") or [] if not t.startswith("mobile_req:")
            ],
            "evidence_ids": list(mem.get("evidence_ids") or []),
            "updated_at": int(mem.get("updated_at") or 0),
        }
        kind = item["kind"]
        if kind == "person":
            base_slug = _slug(title)
            slug = (
                base_slug
                if base_slug not in used_person_slugs
                else f"{base_slug}-{item['id'][-6:].lower()}"
            )
            used_person_slugs.add(slug)
            fname = f"{slug}.md"
            person_md_rel = f"people/{fname}"
            person_path = people_dir / fname
            _assert_not_symlink(person_path)
            md_text = (
                f"---\nid: {item['id']}\nkind: person\nupdated_at: {item['updated_at']}\n---\n\n"
                f"# {title}\n\n{body}\n"
            )
            atomic_write_text(person_path, md_text)
            exported_files.append(person_path)
            people.append({**item, "markdown_path": person_md_rel})
        elif kind == "commitment":
            completed = "completed" in {t.lower() for t in item["tags"]}
            commitments.append(
                {**item, "completed": completed, **task_versions[item["id"]].export()}
            )
        elif kind in {"preference", "procedure", "workflow"} and not item["project"]:
            about_me.append(item)
        else:
            general_memories.append(item)

        fts_docs.append(
            {
                "id": item["id"],
                "doc_type": f"memory:{kind}",
                "title": title,
                "body": body,
                "project": item["project"],
                "source": "memory",
                "evidence_ids": item["evidence_ids"],
                "updated_at": item["updated_at"],
            }
        )

    decisions_out: list[dict[str, Any]] = []
    for dec in safe_decisions:
        topic, _ = redact_sensitive_text(str(dec.get("topic") or "").strip())
        stmt, _ = redact_sensitive_text(str(dec.get("statement") or "").strip())
        d_item = {
            "id": str(dec["id"]),
            "project": safe_text(dec.get("project")),
            "topic": topic,
            "statement": stmt,
            "evidence_ids": list(dec.get("evidence_ids") or []),
            "updated_at": int(dec.get("updated_at") or 0),
        }
        decisions_out.append(d_item)
        fts_docs.append(
            {
                "id": d_item["id"],
                "doc_type": "decision",
                "title": f"[{d_item['project']}] {topic}",
                "body": stmt,
                "project": d_item["project"],
                "source": "decision",
                "evidence_ids": d_item["evidence_ids"],
                "updated_at": d_item["updated_at"],
            }
        )

    for ep in safe_episodes:
        ep_title, _ = redact_sensitive_text(str(ep.get("title") or "").strip())
        ep_sum, _ = redact_sensitive_text(
            str(ep.get("summary") or ep.get("overview") or "").strip()[:500]
        )
        if not ep_title and not ep_sum:
            continue
        ep_ev_ids = list(ep.get("event_ids") or ep.get("evidence_ids") or [])
        fts_docs.append(
            {
                "id": str(ep["id"]),
                "doc_type": "episode",
                "title": ep_title,
                "body": ep_sum,
                "project": safe_text(ep.get("project")) or None,
                "source": str(ep.get("primary_source") or "episode"),
                "evidence_ids": ep_ev_ids[:16],
                "updated_at": int(ep.get("t_end") or ep.get("updated_at") or 0),
            }
        )

    for kc in knowledge_cards:
        fts_docs.append(
            {
                "id": kc["id"] or f"kc_{len(fts_docs)}",
                "doc_type": "knowledge_card",
                "title": kc["title"],
                "body": kc["summary"],
                "project": kc.get("topic"),
                "source": "knowledge",
                "evidence_ids": list(kc.get("evidence_ids") or []),
                "updated_at": kc.get("updated_at") or 0,
            }
        )

    # 3. Always render MEMORY.md freshly from strictly verified safe_* objects (never copy raw disk MEMORY.md)
    md_lines = ["# Raw Memory · Personal Memory Index (Mobile Redacted Snapshot)", ""]
    if profile_traits:
        md_lines.append("## User Profile")
        for tr in profile_traits[:12]:
            proj_tag = f" (`{tr['project']}`)" if tr.get("project") else ""
            md_lines.append(f"- [{tr['category']}]{proj_tag} {tr['summary'][:140]}")
        md_lines.append("")
    if project_profiles:
        md_lines.append("## Active Projects")
        for p in project_profiles[:20]:
            md_lines.append(f"- `{p['project']}` ({p['display_name']}) — {p['summary'][:120]}")
        md_lines.append("")
    def for_index(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [it for it in entries if it["id"] not in lookup_only]

    if index_decisions := for_index(decisions_out):
        md_lines.append("## Active Decisions")
        for d in index_decisions[:25]:
            md_lines.append(f"- **[{d['project']}] {d['topic']}**: {d['statement'][:160]}")
        md_lines.append("")
    if index_people := for_index(people):
        md_lines.append("## People")
        for person in index_people[:20]:
            md_lines.append(
                f"- **{person['title']}** (`{person['markdown_path']}`): {person['body'][:120]}"
            )
        md_lines.append("")
    if commitments:
        open_c = [c for c in for_index(commitments) if not c["completed"]]
        if open_c:
            md_lines.append("## Open Commitments")
            for c in open_c[:20]:
                md_lines.append(f"- [ ] **{c['title']}**: {c['body'][:120]}")
            md_lines.append("")
    if indexed := for_index(about_me + general_memories):
        md_lines.append("## Durable Memories")
        for m in indexed[:30]:
            md_lines.append(f"- **[{m['kind']}] {m['title']}**: {m['body'][:140]}")
        md_lines.append("")

    capped_md, _ = cap_markdown_index("\n".join(md_lines) + "\n")
    memory_md_dest = out / "MEMORY.md"
    _assert_not_symlink(memory_md_dest)
    atomic_write_text(memory_md_dest, capped_md)
    exported_files.append(memory_md_dest)

    # 4. Write memory_v2.json
    memory_v2 = {
        "schema_version": MOBILE_SNAPSHOT_SCHEMA_VERSION,
        "exported_at_ms": now,
        "about_me": {"traits": profile_traits, "memories": about_me[:60]},
        "active_projects": project_profiles,
        "decisions": decisions_out,
        "people": people,
        "commitments": commitments,
        "memories": general_memories[:120],
        "knowledge_cards": knowledge_cards,
        "timeline_dates": selected_day_keys,
        "stats": {
            "memories": len(safe_memories),
            "decisions": len(decisions_out),
            "people": len(people),
            "commitments": len(commitments),
            "knowledge_cards": len(knowledge_cards),
            "timeline_days": len(selected_day_keys),
            "fts_docs": len({d["id"] for d in fts_docs if d.get("id")}),
        },
    }
    memory_v2_path = out / "memory_v2.json"
    _assert_not_symlink(memory_v2_path)
    atomic_write_json(memory_v2_path, memory_v2)
    exported_files.append(memory_v2_path)

    # 5. Write read-only mobile_fts.sqlite
    fts_path = out / "mobile_fts.sqlite"
    with store._tx(False) as conn:
        index = snapshot_index(conn, {d["id"]: d for d in fts_docs if d.get("id")}.values())
    _build_mobile_fts_sqlite(fts_path, fts_docs, index)
    exported_files.append(fts_path)

    # 6. Write snapshot_manifest.json LAST with deterministic SHA-256 digests
    manifest_entries: list[dict[str, Any]] = []
    seen_rel: set[str] = set()
    for fp in sorted(exported_files, key=lambda p: p.relative_to(out).as_posix()):
        rel = fp.relative_to(out).as_posix()
        if rel in seen_rel or not fp.is_file():
            continue
        seen_rel.add(rel)
        digest, nbytes = _sha256_file(fp)
        manifest_entries.append({"path": rel, "sha256": digest, "bytes": nbytes})

    manifest_doc = {
        "schema_version": MOBILE_SNAPSHOT_SCHEMA_VERSION,
        "exported_at_ms": now,
        "files": manifest_entries,
        "stats": memory_v2["stats"],
        "quote_fidelity": quote_fidelity_stats,
    }
    manifest_path = out / "snapshot_manifest.json"
    _assert_not_symlink(manifest_path)
    atomic_write_json(manifest_path, manifest_doc)

    return {
        "ok": True,
        "output_dir": str(out),
        "manifest_path": str(manifest_path),
        "files_exported": len(manifest_entries),
        "stats": memory_v2["stats"],
        "quote_fidelity": quote_fidelity_stats,
    }
