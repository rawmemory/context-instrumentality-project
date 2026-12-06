"""Fast, indexed, privacy-safe Memory Atlas & Deep Provenance API router (REC-149).

Exposes two read-only localhost endpoints under `/api/memory/*`:
  1. `GET /api/memory/atlas` — Unified L3 inventory (`user_profile`, `project_profiles`,
     `memories` across all kinds including `procedure`, `decisions` with `superseded_by`,
     `facets`, and `summary`) with batched SQL evidence/episode joins (zero N+1).
  2. `GET /api/memory/provenance/{target_id}` — Bidirectional deep provenance:
     - Forward (`target_kind=memory|decision`): full target item, backing raw evidence
       grouped by Episode with bounded `±context_window` Q&A exchange turns, sibling
       `shared_artifacts` sharing any backing `raw_id` or `episode_id`, and decision
       `supersession_chain`.
     - Reverse (`target_kind=raw`): parent episode, `±context_window` turns, all derived
       memories & decisions via `idx_mem_ev_raw`/`idx_dec_ev_raw`, and bounded top L1 `links`.

Performance & Security Red Lines:
  - Static `/api/memory/atlas` is strictly registered BEFORE `/api/memory/provenance/{target_id}`.
  - ZERO queries on `entity_edges` (never scan `entity_edges WHERE item_kind='raw'`).
  - ZERO L0.5 blob decompression (`body_blob_sha256` is never read from disk).
  - ZERO collector, plugin, or daemon subprocess probes.
  - Strict `privacy=agent` & `redact_preview=true` enforcement (zero `local_only` or
    `needs_review` leaks across items, evidence, exchange windows, shared artifacts,
    supersession chains, and L1 links; outbound redaction via `redact_sensitive_text`).
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections import defaultdict
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, FastAPI, HTTPException, Query

from context_hub.models import now_ms
from context_hub.privacy import redact_sensitive_text
from context_hub.store import HubStore

_BATCH_CHUNK = 400
_MAX_L1_LINKS = 12
_MAX_CHAIN_HOPS = 20

# Pure static built-in source labels — zero plugin/collector/process probes inside `/api/memory/*`.
_SOURCE_LABELS: dict[str, str] = {
    "browser": "浏览器",
    "ai_chat": "AI 对话",
    "clipboard": "剪贴板",
    "window": "窗口焦点",
    "voice": "语音记录",
    "vault": "加密资料库",
    "notes.obsidian": "Obsidian",
    "notes.manual": "手动记录",
    "calendar.local": "日历",
    "email.local": "邮件",
    "location": "位置",
    "dev.github": "GitHub",
    "dev.git": "Git",
}

_MEM_KIND_META: dict[str, dict[str, str]] = {
    "decision": {"label": "决策", "desc": "带取代链与明确结论的拍板"},
    "preference": {"label": "偏好", "desc": "个人习惯、审美与长期规则"},
    "fact": {"label": "事实", "desc": "项目、环境与稳定背景知识"},
    "commitment": {"label": "承诺", "desc": "约定、待办与带时效的事项"},
    "workflow": {"label": "工作流", "desc": "常用操作步骤与 SOP 惯例"},
    "procedure": {"label": "程序性规则", "desc": "经高频复用沉淀的可执行规范与自动化规则"},
    "person": {"label": "人物", "desc": "联系人、角色与协作关系"},
    "episode_note": {"label": "情景要点", "desc": "单次讨论或调研的浓缩要点"},
    "manual": {"label": "手动备忘", "desc": "人工写下的硬规则或备忘"},
}

_PRIVACY_LABELS: dict[str, str] = {
    "shareable": "已对 Agent 生效",
    "redacted": "脱敏引用",
    "local_only": "仅本机私密",
}

_STATUS_LABELS: dict[str, str] = {
    "active": "生效中",
    "curated": "已沉淀",
    "pending_curation": "待沉淀",
    "manual": "手动创建",
    "superseded": "已被取代",
    "retracted": "已撤回",
    "deleted": "已移除",
    "decayed": "已降权",
    "expired": "已到期",
    "needs_review": "待核验",
    "orphan": "独立片段",
}

_VERDICT_LABELS: dict[str, str] = {
    "accurate": "已确认准确",
    "over_extrapolated": "不准确 / 过度推断",
    "incomplete_citation": "证据不全",
    "wrong_supersession": "取代关系有误",
    "stale": "已过时",
    "wrong_scope": "归类 / 范围有误",
    "noise": "无用噪点",
    "must_capture": "重点必留",
    "safe_to_skip": "已跳过",
    "annotated": "已添加批注",
}

_DISMISS_VERDICTS: frozenset[str] = frozenset({"noise", "stale", "safe_to_skip"})


def _label_for_source(source: str | None) -> str:
    src = str(source or "").strip()
    if not src:
        return "未知来源"
    return _SOURCE_LABELS.get(src, src)


def _norm_project(raw: Any) -> str | None:
    proj = str(raw or "").strip()
    if not proj or proj == "unassigned":
        return None
    return proj


def _parse_json_list(raw: Any) -> list[Any]:
    if not raw:
        return []
    try:
        parsed = json.loads(str(raw))
        return parsed if isinstance(parsed, list) else []
    except (TypeError, ValueError):
        return []


def _parse_tags_json(raw: Any) -> list[str]:
    return [str(t).strip() for t in _parse_json_list(raw) if str(t).strip()]


def _row_val(row: sqlite3.Row, keys: set[str], col: str, default: Any = None) -> Any:
    if col not in keys:
        return default
    val = row[col]
    return default if val is None else val


def _maybe_redact(text: str, *, redact_preview: bool) -> tuple[str, bool]:
    if not redact_preview or not text:
        return text, False
    out, matched = redact_sensitive_text(text)
    return out, bool(matched)


def _maybe_redact_opt(raw: Any, *, redact_preview: bool) -> tuple[str | None, bool]:
    if raw is None:
        return None, False
    text = str(raw)
    if not text:
        return None, False
    return _maybe_redact(text, redact_preview=redact_preview)


def _scope_display(
    *,
    scope: str,
    project: str | None,
    expires_at: int | None,
    now: int,
) -> tuple[str, str]:
    expiry_label = ""
    if expires_at:
        rem_days = (int(expires_at) - now) / (86_400 * 1000)
        if rem_days <= 0:
            expiry_label = "已到期"
        elif rem_days < 1:
            expiry_label = "24h 内到期"
        else:
            expiry_label = f"剩 {int(rem_days + 0.99)} 天"

    sr = (scope or "").strip().lower()
    if sr == "ephemeral" or expires_at:
        base = f"短期 · {project}" if project else "短期生效"
        return (f"{base}（{expiry_label}）" if expiry_label else base), expiry_label
    if sr == "global" or not project:
        return (f"全局生效（{project}）" if project else "全局生效"), expiry_label
    return f"项目 · {project}", expiry_label


def _load_adjudications(root: Path) -> dict[str, dict[str, Any]]:
    path = Path(root).expanduser() / "eval" / "human_adjudications.jsonl"
    latest: dict[str, dict[str, Any]] = {}
    if not path.is_file():
        return latest
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return latest
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        key = f"{obj.get('target_kind')}:{obj.get('target_id')}"
        v = str(obj.get("verdict") or "")
        latest[key] = {
            "verdict": v,
            "verdict_label": _VERDICT_LABELS.get(v, v),
            "note": str(obj.get("note") or ""),
            "recorded_at_ms": int(obj.get("recorded_at_ms") or 0),
        }
    return latest


def _redact_feedback(
    fb: dict[str, Any] | None, *, redact_preview: bool
) -> tuple[dict[str, Any] | None, bool]:
    if fb is None:
        return None, False
    if not redact_preview:
        return dict(fb), False
    note, changed = _maybe_redact(str(fb.get("note") or ""), redact_preview=True)
    return {**fb, "note": note}, changed


def _batched_fetch(
    conn: sqlite3.Connection,
    sql_template: str,
    ids: list[str],
    *,
    prefix_params: list[Any] | None = None,
    suffix_params: list[Any] | None = None,
) -> list[sqlite3.Row]:
    """Execute a batched `IN ({placeholders})` query across chunks of `_BATCH_CHUNK`."""
    if not ids:
        return []
    out: list[sqlite3.Row] = []
    pre = prefix_params or []
    suf = suffix_params or []
    for start in range(0, len(ids), _BATCH_CHUNK):
        chunk = ids[start : start + _BATCH_CHUNK]
        ph = ",".join("?" for _ in chunk)
        sql = sql_template.format(ph=ph)
        out.extend(conn.execute(sql, [*pre, *chunk, *suf]).fetchall())
    return out


def _filter_agent_safe_raw_ids(conn: sqlite3.Connection, raw_ids: list[str]) -> set[str]:
    if not raw_ids:
        return set()
    uniq = list(dict.fromkeys(str(rid) for rid in raw_ids if rid))
    rows = _batched_fetch(
        conn,
        "SELECT id FROM raw_events WHERE id IN ({ph}) AND deleted = 0 AND privacy_tier != 'local_only'",
        uniq,
    )
    return {str(r["id"]) for r in rows}


def _existing_tables(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('user_profiles', 'project_profiles')"
    ).fetchall()
    return {str(r[0]) for r in rows}


def _load_profiles(
    conn: sqlite3.Connection,
    *,
    now: int,
    include_inactive: bool,
    enforce_agent_privacy: bool,
    redact_preview: bool,
    project_filter: str | None,
) -> tuple[dict[str, Any] | None, dict[str, dict[str, Any]]]:
    tables = _existing_tables(conn)
    user_row = (
        conn.execute("SELECT * FROM user_profiles WHERE profile_key = 'self'").fetchone()
        if "user_profiles" in tables
        else None
    )
    proj_rows = (
        conn.execute(
            "SELECT * FROM project_profiles ORDER BY updated_at DESC, project ASC"
        ).fetchall()
        if "project_profiles" in tables
        else []
    )

    # Batch-check evidence_ids referenced by profiles when enforcing Agent privacy.
    all_profile_ev_ids: list[str] = []
    user_ev_raw: list[str] = []
    if user_row is not None:
        user_ev_raw = [str(e) for e in _parse_json_list(user_row["evidence_ids_json"]) if e]
        all_profile_ev_ids.extend(user_ev_raw)
    proj_ev_map: dict[str, list[str]] = {}
    for pr in proj_rows:
        slug = str(pr["project"])
        evs = [str(e) for e in _parse_json_list(pr["evidence_ids_json"]) if e]
        proj_ev_map[slug] = evs
        all_profile_ev_ids.extend(evs)

    safe_raw_ids: set[str] | None = (
        _filter_agent_safe_raw_ids(conn, all_profile_ev_ids) if enforce_agent_privacy else None
    )

    user_profile: dict[str, Any] | None = None
    if user_row is not None:
        raw_traits = [str(t) for t in _parse_json_list(user_row["static_traits_json"]) if str(t).strip()]
        raw_focus = _parse_json_list(user_row["dynamic_focus_json"])
        traits: list[str] = []
        redacted_any = False
        for t in raw_traits:
            rt, ch = _maybe_redact(t, redact_preview=redact_preview)
            redacted_any = redacted_any or ch
            traits.append(rt)

        focus: list[dict[str, Any]] = []
        for item in raw_focus:
            if not isinstance(item, dict):
                continue
            exp = item.get("expires_at")
            is_exp = exp is not None and int(exp) <= now
            if not include_inactive and is_exp:
                continue
            txt, ch = _maybe_redact(str(item.get("text") or ""), redact_preview=redact_preview)
            redacted_any = redacted_any or ch
            focus.append(
                {
                    "text": txt,
                    "project": _norm_project(item.get("project")),
                    "expires_at": int(exp) if exp is not None else None,
                    "expired": is_exp,
                    "updated_at": int(item["updated_at"]) if item.get("updated_at") is not None else None,
                }
            )
        ev_ids = (
            [eid for eid in user_ev_raw if eid in safe_raw_ids]
            if safe_raw_ids is not None
            else user_ev_raw
        )
        user_profile = {
            "profile_key": str(user_row["profile_key"]),
            "static_traits": traits,
            "dynamic_focus": focus,
            "evidence_ids": ev_ids,
            "updated_by": str(user_row["updated_by"] or "owner"),
            "updated_at": int(user_row["updated_at"] or 0),
            "redacted": redacted_any,
        }

    project_profiles: dict[str, dict[str, Any]] = {}
    for pr in proj_rows:
        slug = str(pr["project"])
        if project_filter and project_filter not in {"global", "__global__"} and slug != project_filter:
            continue
        dname, ch1 = _maybe_redact(str(pr["display_name"] or slug), redact_preview=redact_preview)
        summary, ch2 = _maybe_redact(str(pr["summary"] or ""), redact_preview=redact_preview)
        redacted_p = ch1 or ch2
        tech_notes: list[str] = []
        for note in _parse_json_list(pr["tech_notes_json"]):
            rn, ch = _maybe_redact(str(note), redact_preview=redact_preview)
            redacted_p = redacted_p or ch
            tech_notes.append(rn)
        status_pointers: list[dict[str, str]] = []
        for sp in _parse_json_list(pr["status_pointers_json"]):
            if not isinstance(sp, dict):
                continue
            lbl, c1 = _maybe_redact(str(sp.get("label") or ""), redact_preview=redact_preview)
            how, c2 = _maybe_redact(str(sp.get("how_to_check") or ""), redact_preview=redact_preview)
            redacted_p = redacted_p or c1 or c2
            status_pointers.append({"label": lbl, "how_to_check": how})
        ev_ids = (
            [eid for eid in proj_ev_map[slug] if eid in safe_raw_ids]
            if safe_raw_ids is not None
            else proj_ev_map[slug]
        )
        project_profiles[slug] = {
            "project": slug,
            "display_name": dname,
            "summary": summary,
            "repos": [str(r) for r in _parse_json_list(pr["repos_json"]) if str(r).strip()],
            "domains": [str(d) for d in _parse_json_list(pr["domains_json"]) if str(d).strip()],
            "status_pointers": status_pointers,
            "tech_notes": tech_notes,
            "evidence_ids": ev_ids,
            "updated_by": str(pr["updated_by"] or "owner"),
            "updated_at": int(pr["updated_at"] or 0),
            "redacted": redacted_p,
        }

    return user_profile, project_profiles


def _summarize_evidence_sources(
    ev_rows: list[sqlite3.Row],
) -> tuple[list[str], dict[str, int], list[dict[str, Any]]]:
    counts: dict[str, int] = {}
    for r in ev_rows:
        src = str(r["source"] or "unknown")
        counts[src] = counts.get(src, 0) + 1
    ordered = sorted(counts.keys(), key=lambda s: (-counts[s], s))
    sources = [
        {"source": src, "label": _label_for_source(src), "count": counts[src]}
        for src in ordered
    ]
    return ordered, counts, sources


def _build_exchange_window(
    target_row: sqlite3.Row,
    ep_siblings: list[sqlite3.Row],
    *,
    context_window: int,
    redact_preview: bool,
) -> list[dict[str, Any]]:
    if context_window <= 0:
        return []

    raw_id = str(target_row["id"])
    target_keys = set(target_row.keys())
    target_sess = str(target_row["session_id"] or "").strip() if "session_id" in target_keys else ""

    siblings = ep_siblings
    if target_sess:
        same_sess = [
            s for s in siblings if str(s["session_id"] or "").strip() == target_sess
        ]
        if any(str(s["id"]) == raw_id for s in same_sess):
            siblings = same_sess

    idx = next((i for i, s in enumerate(siblings) if str(s["id"]) == raw_id), -1)

    def _format_turn(row: sqlite3.Row, role: str) -> dict[str, Any]:
        row_keys = set(row.keys())
        src = str(row["source"] or "unknown")
        title_raw = str(row["title"] or "")
        quote_raw = str(row["body_preview"] or "").replace("\n", " ").strip()[:360]
        title, _ = _maybe_redact(title_raw, redact_preview=redact_preview)
        quote, _ = _maybe_redact(quote_raw, redact_preview=redact_preview)
        return {
            "role": role,
            "raw_id": str(row["id"]),
            "actor": str(row["actor"] or "unknown"),
            "turn_role": str(row["turn_role"] or "") if "turn_role" in row_keys else "",
            "source": src,
            "source_label": _label_for_source(src),
            "t_start": int(row["t_start"] or 0),
            "title": title,
            "quote": quote,
            "privacy_tier": str(row["privacy_tier"] or "local_only"),
        }

    if idx < 0:
        return [_format_turn(target_row, "cited")]

    start = max(0, idx - context_window)
    end = min(len(siblings), idx + context_window + 1)
    turns: list[dict[str, Any]] = []
    for pos in range(start, end):
        role = "cited" if pos == idx else ("prev_context" if pos < idx else "next_context")
        turns.append(_format_turn(siblings[pos], role))
    return turns


def _fetch_episode_siblings_batched(
    conn: sqlite3.Connection,
    episode_ids: list[str],
    *,
    enforce_agent_privacy: bool,
) -> dict[str, list[sqlite3.Row]]:
    if not episode_ids:
        return {}
    priv_sql = "AND r.privacy_tier != 'local_only'" if enforce_agent_privacy else ""
    rows = _batched_fetch(
        conn,
        f"""SELECT ee.episode_id AS ep_id,
                   r.id, r.source, r.connector, r.actor, r.t_start,
                   r.privacy_tier, r.title,
                   substr(r.body_text, 1, 360) AS body_preview,
                   json_extract(r.event_json, '$.context.session_id') AS session_id,
                   json_extract(r.event_json, '$.context.role') AS turn_role
            FROM episode_events ee
            JOIN raw_events r ON r.id = ee.raw_id
            WHERE ee.episode_id IN ({{ph}}) AND r.deleted = 0 {priv_sql}
            ORDER BY ee.episode_id, r.t_start ASC, r.id ASC""",
        episode_ids,
    )
    grouped: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for r in rows:
        grouped[str(r["ep_id"])].append(r)
    return grouped


def _serialize_memory_item(
    row: sqlite3.Row,
    m_keys: set[str],
    *,
    now: int,
    ev_rows: list[sqlite3.Row],
    episode_ids: list[str],
    shared_evidence_count: int,
    shared_artifact_count: int,
    feedback: dict[str, Any] | None,
    redact_preview: bool,
) -> tuple[dict[str, Any], str]:
    mem_id = str(row["id"])
    kind = str(row["kind"] or "fact")
    kind_meta = _MEM_KIND_META.get(kind, {"label": kind, "desc": ""})
    proj = _norm_project(row["project"])
    expires_at_raw = _row_val(row, m_keys, "expires_at")
    expires_at = int(expires_at_raw) if expires_at_raw is not None else None
    scope = str(_row_val(row, m_keys, "scope") or ("ephemeral" if expires_at else ("project" if proj else "global")))
    scope_label, expiry_label = _scope_display(scope=scope, project=proj, expires_at=expires_at, now=now)

    is_deleted = bool(row["deleted"])
    is_expired = bool(expires_at is not None and expires_at <= now)
    is_decayed = bool(_row_val(row, m_keys, "decayed", 0))
    needs_review = bool(row["needs_review"])
    is_dismissed = bool(feedback and feedback["verdict"] in _DISMISS_VERDICTS)
    is_active = not (is_deleted or is_expired or is_decayed or is_dismissed)

    if is_deleted:
        status = "deleted"
    elif is_expired:
        status = "expired"
    elif is_decayed:
        status = "decayed"
    elif needs_review:
        status = "needs_review"
    else:
        status = "active"

    title, ch_t = _maybe_redact(str(row["title"] or "记忆条目"), redact_preview=redact_preview)
    body, ch_b = _maybe_redact(str(row["body"] or ""), redact_preview=redact_preview)
    decay_reason, ch_d = _maybe_redact(
        str(_row_val(row, m_keys, "decay_reason", "") or ""), redact_preview=redact_preview
    )
    fb_out, ch_fb = _redact_feedback(feedback, redact_preview=redact_preview)
    redacted_any = ch_t or ch_b or ch_d or ch_fb

    ev_sources, ev_source_counts, sources_list = _summarize_evidence_sources(ev_rows)
    raw_tags = _parse_tags_json(row["tags_json"])
    tags: list[str] = []
    for tag in raw_tags:
        r_tag, ch_tag = _maybe_redact(tag, redact_preview=redact_preview)
        redacted_any = redacted_any or ch_tag
        tags.append(r_tag)
    privacy_tier = str(row["privacy_tier"] or "local_only")
    trust_level = str(_row_val(row, m_keys, "trust_level", "user_direct") or "user_direct")
    procedural = bool(_row_val(row, m_keys, "procedural", 0)) or kind == "procedure"
    last_used_raw = _row_val(row, m_keys, "last_used_at")
    decayed_at_raw = _row_val(row, m_keys, "decayed_at")
    proc_at_raw = _row_val(row, m_keys, "procedural_promoted_at")

    # Build post-redaction search haystack so `q` cannot act as an oracle on redacted PII.
    ev_snippets: list[str] = []
    for r in ev_rows:
        et, _ = _maybe_redact(str(r["title"] or ""), redact_preview=redact_preview)
        es, _ = _maybe_redact(str(r["snippet"] or ""), redact_preview=redact_preview)
        ev_snippets.append(f"{et} {es}")
    haystack = " ".join(
        [title, body, proj or "global", kind, kind_meta["label"], " ".join(tags), " ".join(ev_sources), *ev_snippets]
    ).casefold()

    item = {
        "id": mem_id,
        "artifact_type": "memory",
        "kind": kind,
        "kind_label": kind_meta["label"],
        "title": title,
        "body": body,
        "project": proj,
        "scope": scope,
        "scope_label": scope_label,
        "expiry_label": expiry_label,
        "privacy_tier": privacy_tier,
        "privacy_label": _PRIVACY_LABELS.get(privacy_tier, privacy_tier),
        "trust_level": trust_level,
        "origin": str(row["origin"] or "curated"),
        "tags": tags,
        "curated_by": str(row["curated_by"] or ""),
        "revision": int(row["revision"] or 1),
        "created_at": int(row["created_at"] or 0),
        "updated_at": int(row["updated_at"] or row["created_at"] or 0),
        "usage_count": int(_row_val(row, m_keys, "usage_count", 0) or 0),
        "last_used_at": int(last_used_raw) if last_used_raw is not None else None,
        "expires_at": expires_at,
        "expired": is_expired,
        "decayed": is_decayed,
        "decay_reason": decay_reason,
        "decayed_at": int(decayed_at_raw) if decayed_at_raw is not None else None,
        "procedural": procedural,
        "procedural_promoted_at": int(proc_at_raw) if proc_at_raw is not None else None,
        "needs_review": needs_review,
        "manual_edited": bool(_row_val(row, m_keys, "manual_edited", 0)),
        "deleted": is_deleted,
        "active": is_active,
        "status": status,
        "status_label": _STATUS_LABELS.get(status, status),
        "evidence_count": len(ev_rows),
        "evidence_ids": [str(r["raw_id"]) for r in ev_rows],
        "evidence_sources": ev_sources,
        "evidence_source_counts": ev_source_counts,
        "sources": sources_list,
        "shared_evidence_count": shared_evidence_count,
        "shared_artifact_count": shared_artifact_count,
        "episode_ids": episode_ids,
        "feedback": fb_out,
        "redacted": redacted_any,
    }
    return item, haystack


def _serialize_decision_item(
    row: sqlite3.Row,
    d_keys: set[str],
    *,
    now: int,
    ev_rows: list[sqlite3.Row],
    episode_ids: list[str],
    shared_evidence_count: int,
    shared_artifact_count: int,
    supersedes: list[str],
    feedback: dict[str, Any] | None,
    redact_preview: bool,
) -> tuple[dict[str, Any], str]:
    dec_id = str(row["id"])
    proj = _norm_project(row["project"])
    scope = "project" if proj else "global"
    scope_label, _ = _scope_display(scope=scope, project=proj, expires_at=None, now=now)
    status = str(row["status"] or "active")
    is_dismissed = bool(feedback and feedback["verdict"] in _DISMISS_VERDICTS)
    is_active = status == "active" and not is_dismissed

    topic, ch_t = _maybe_redact(str(row["topic"] or "决策记录"), redact_preview=redact_preview)
    statement, ch_s = _maybe_redact(str(row["statement"] or ""), redact_preview=redact_preview)
    fb_out, ch_fb = _redact_feedback(feedback, redact_preview=redact_preview)
    redacted_any = ch_t or ch_s or ch_fb

    ev_sources, ev_source_counts, sources_list = _summarize_evidence_sources(ev_rows)
    privacy_tier = str(row["privacy_tier"] or "local_only")
    trust_level = str(_row_val(row, d_keys, "trust_level", "user_direct") or "user_direct")
    invalid_raw = row["invalid_at"]

    ev_snippets: list[str] = []
    for r in ev_rows:
        et, _ = _maybe_redact(str(r["title"] or ""), redact_preview=redact_preview)
        es, _ = _maybe_redact(str(r["snippet"] or ""), redact_preview=redact_preview)
        ev_snippets.append(f"{et} {es}")
    haystack = " ".join(
        [topic, statement, proj or "global", "decision", "决策", " ".join(ev_sources), *ev_snippets]
    ).casefold()

    item = {
        "id": dec_id,
        "artifact_type": "decision",
        "kind": "decision",
        "kind_label": _MEM_KIND_META["decision"]["label"],
        "topic": topic,
        "title": topic,
        "statement": statement,
        "body": statement,
        "project": proj,
        "scope": scope,
        "scope_label": scope_label,
        "status": status,
        "status_label": _STATUS_LABELS.get(status, status),
        "active": is_active,
        "authority": str(row["authority"] or "observed"),
        "confidence": float(row["confidence"] or 0.0),
        "valid_at": int(row["valid_at"] or 0),
        "invalid_at": int(invalid_raw) if invalid_raw is not None else None,
        "superseded_by": str(row["superseded_by"]) if row["superseded_by"] else None,
        "supersedes": supersedes,
        "privacy_tier": privacy_tier,
        "privacy_label": _PRIVACY_LABELS.get(privacy_tier, privacy_tier),
        "trust_level": trust_level,
        "curated_by": str(row["curated_by"] or ""),
        "revision": int(row["revision"] or 1),
        "created_at": int(row["created_at"] or 0),
        "updated_at": int(row["updated_at"] or row["created_at"] or row["valid_at"] or 0),
        "evidence_count": len(ev_rows),
        "evidence_ids": [str(r["raw_id"]) for r in ev_rows],
        "evidence_sources": ev_sources,
        "evidence_source_counts": ev_source_counts,
        "sources": sources_list,
        "shared_evidence_count": shared_evidence_count,
        "shared_artifact_count": shared_artifact_count,
        "episode_ids": episode_ids,
        "feedback": fb_out,
        "redacted": redacted_any,
    }
    return item, haystack


def _build_supersession_chain(
    conn: sqlite3.Connection,
    target_row: sqlite3.Row,
    *,
    enforce_agent_privacy: bool,
    redact_preview: bool,
) -> list[dict[str, Any]]:
    priv_sql = "AND privacy_tier != 'local_only'" if enforce_agent_privacy else ""
    target_id = str(target_row["id"])
    visited: set[str] = {target_id}

    # Walk backwards (predecessors pointing to current via superseded_by)
    predecessors: list[sqlite3.Row] = []
    cur_id = target_id
    for _ in range(_MAX_CHAIN_HOPS):
        prev = conn.execute(
            f"SELECT * FROM decisions WHERE superseded_by = ? {priv_sql} ORDER BY valid_at ASC, id ASC LIMIT 1",
            (cur_id,),
        ).fetchone()
        if prev is None or str(prev["id"]) in visited:
            break
        visited.add(str(prev["id"]))
        predecessors.append(prev)
        cur_id = str(prev["id"])
    predecessors.reverse()

    # Walk forwards (successors via superseded_by)
    successors: list[sqlite3.Row] = []
    next_id = str(target_row["superseded_by"] or "").strip()
    for _ in range(_MAX_CHAIN_HOPS):
        if not next_id or next_id in visited:
            break
        nxt = conn.execute(
            f"SELECT * FROM decisions WHERE id = ? {priv_sql}",
            (next_id,),
        ).fetchone()
        if nxt is None:
            break
        visited.add(str(nxt["id"]))
        successors.append(nxt)
        next_id = str(nxt["superseded_by"] or "").strip()

    if not predecessors and not successors:
        return []

    def _fmt(row: sqlite3.Row, relation: str) -> dict[str, Any]:
        topic, _ = _maybe_redact(str(row["topic"] or ""), redact_preview=redact_preview)
        stmt, _ = _maybe_redact(str(row["statement"] or ""), redact_preview=redact_preview)
        status = str(row["status"] or "active")
        return {
            "id": str(row["id"]),
            "topic": topic,
            "title": topic,
            "statement": stmt,
            "status": status,
            "status_label": _STATUS_LABELS.get(status, status),
            "authority": str(row["authority"] or "observed"),
            "valid_at": int(row["valid_at"] or 0),
            "invalid_at": int(row["invalid_at"]) if row["invalid_at"] is not None else None,
            "superseded_by": str(row["superseded_by"]) if row["superseded_by"] else None,
            "privacy_tier": str(row["privacy_tier"] or "local_only"),
            "relation": relation,
            "is_current": relation == "current",
        }

    chain = [_fmt(r, "predecessor") for r in predecessors]
    chain.append(_fmt(target_row, "current"))
    chain.extend(_fmt(r, "successor") for r in successors)
    return chain


def build_memory_atlas_router(*, store: HubStore, root: Path) -> APIRouter:
    """Create the Memory Atlas & Deep Provenance APIRouter."""
    router = APIRouter(tags=["memory-atlas"])
    root_path = Path(root).expanduser()

    # IMPORTANT (LESSONS.md L3): Static `/api/memory/atlas` MUST be registered BEFORE `/api/memory/provenance/{target_id}`.
    @router.get("/api/memory/atlas")
    def get_memory_atlas(
        privacy: Literal["all", "agent", "local_only"] = Query(default="all"),
        redact_preview: bool = Query(default=False),
        include_inactive: bool = Query(default=False),
        project: str | None = Query(default=None),
        kind: str | None = Query(default=None),
        source: str | None = Query(default=None),
        q: str = Query(default=""),
        limit: int = Query(default=500, ge=1, le=2000),
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        now = now_ms()
        enforce_agent_privacy = privacy == "agent" or bool(redact_preview)
        proj_filter = (project or "").strip() or None
        kind_filter = (kind or "").strip().lower() or None
        source_filter = (source or "").strip() or None
        query_tokens = [tok for tok in q.strip().casefold().split() if tok]
        adjs = _load_adjudications(root_path)

        with store._tx(False) as conn:
            user_profile, project_profiles = _load_profiles(
                conn,
                now=now,
                include_inactive=include_inactive,
                enforce_agent_privacy=enforce_agent_privacy,
                redact_preview=redact_preview,
                project_filter=proj_filter,
            )

            m_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(memories)").fetchall()}
            d_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(decisions)").fetchall()}

            # Impossible intersection: asking specifically for `local_only` while forcing Agent redaction.
            if privacy == "local_only" and redact_preview:
                mem_rows_all: list[sqlite3.Row] = []
                dec_rows_all: list[sqlite3.Row] = []
            else:
                mem_where: list[str] = ["1=1"]
                if enforce_agent_privacy:
                    mem_where.append("privacy_tier != 'local_only'")
                    mem_where.append("needs_review = 0")
                elif privacy == "local_only":
                    mem_where.append("privacy_tier = 'local_only'")

                order_parts: list[str] = []
                if "procedural" in m_cols:
                    order_parts.append("COALESCE(procedural, 0) DESC")
                if "usage_count" in m_cols:
                    order_parts.append("COALESCE(usage_count, 0) DESC")
                order_parts.append("COALESCE(updated_at, created_at, 0) DESC")
                order_parts.append("id ASC")

                mem_rows_all = conn.execute(
                    f"SELECT * FROM memories WHERE {' AND '.join(mem_where)} ORDER BY {', '.join(order_parts)}"
                ).fetchall()

                dec_where: list[str] = ["1=1"]
                if enforce_agent_privacy:
                    dec_where.append("privacy_tier != 'local_only'")
                elif privacy == "local_only":
                    dec_where.append("privacy_tier = 'local_only'")

                dec_rows_all = conn.execute(
                    f"SELECT * FROM decisions WHERE {' AND '.join(dec_where)} "
                    "ORDER BY COALESCE(updated_at, created_at, valid_at, 0) DESC, id ASC"
                ).fetchall()

            # Partition active vs inactive within the privacy-allowed scope
            active_mem_count = 0
            inactive_mem_count = 0
            kept_mem_rows: list[sqlite3.Row] = []
            for m in mem_rows_all:
                fb = adjs.get(f"memory:{m['id']}")
                exp_val = _row_val(m, m_cols, "expires_at")
                is_inactive = (
                    bool(m["deleted"])
                    or bool(exp_val is not None and int(exp_val) <= now)
                    or bool(_row_val(m, m_cols, "decayed", 0))
                    or bool(fb and fb["verdict"] in _DISMISS_VERDICTS)
                )
                if is_inactive:
                    inactive_mem_count += 1
                    if not include_inactive:
                        continue
                else:
                    active_mem_count += 1
                kept_mem_rows.append(m)

            supersedes_map: dict[str, list[str]] = defaultdict(list)
            active_dec_count = 0
            inactive_dec_count = 0
            kept_dec_rows: list[sqlite3.Row] = []
            for d in dec_rows_all:
                sup_by = str(d["superseded_by"] or "").strip()
                if sup_by:
                    supersedes_map[sup_by].append(str(d["id"]))
                fb = adjs.get(f"decision:{d['id']}")
                st = str(d["status"] or "active")
                is_inactive = st != "active" or bool(fb and fb["verdict"] in _DISMISS_VERDICTS)
                if is_inactive:
                    inactive_dec_count += 1
                    if not include_inactive:
                        continue
                else:
                    active_dec_count += 1
                kept_dec_rows.append(d)

            # Batched indexed joins for backing raw evidence & episode mappings (ZERO N+1, ZERO blobs).
            ev_priv_sql = "AND r.privacy_tier != 'local_only'" if enforce_agent_privacy else ""
            mem_ids = [str(m["id"]) for m in kept_mem_rows]
            dec_ids = [str(d["id"]) for d in kept_dec_rows]

            mem_ev_rows = _batched_fetch(
                conn,
                f"""SELECT me.memory_id AS owner_id,
                           r.id AS raw_id, r.source, r.connector, r.t_start,
                           r.privacy_tier, r.episode_id, r.title,
                           substr(r.body_text, 1, 180) AS snippet
                    FROM memory_evidence me
                    JOIN raw_events r ON r.id = me.raw_id
                    WHERE me.memory_id IN ({{ph}}) AND r.deleted = 0 {ev_priv_sql}
                    ORDER BY me.memory_id, r.t_start DESC, r.id ASC""",
                mem_ids,
            )
            dec_ev_rows = _batched_fetch(
                conn,
                f"""SELECT de.decision_id AS owner_id,
                           r.id AS raw_id, r.source, r.connector, r.t_start,
                           r.privacy_tier, r.episode_id, r.title,
                           substr(r.body_text, 1, 180) AS snippet
                    FROM decision_evidence de
                    JOIN raw_events r ON r.id = de.raw_id
                    WHERE de.decision_id IN ({{ph}}) AND r.deleted = 0 {ev_priv_sql}
                    ORDER BY de.decision_id, r.t_start DESC, r.id ASC""",
                dec_ids,
            )

            mem_ev_map: dict[str, list[sqlite3.Row]] = defaultdict(list)
            dec_ev_map: dict[str, list[sqlite3.Row]] = defaultdict(list)
            all_backing_raw_ids: set[str] = set()
            raw_direct_ep: dict[str, str] = {}

            for r in mem_ev_rows:
                rid = str(r["raw_id"])
                mem_ev_map[str(r["owner_id"])].append(r)
                all_backing_raw_ids.add(rid)
                if r["episode_id"]:
                    raw_direct_ep[rid] = str(r["episode_id"])

            for r in dec_ev_rows:
                rid = str(r["raw_id"])
                dec_ev_map[str(r["owner_id"])].append(r)
                all_backing_raw_ids.add(rid)
                if r["episode_id"]:
                    raw_direct_ep[rid] = str(r["episode_id"])

            # Single batched lookup on idx_ep_events_raw(raw_id)
            ep_ev_rows = _batched_fetch(
                conn,
                "SELECT raw_id, episode_id FROM episode_events WHERE raw_id IN ({ph}) ORDER BY raw_id, episode_id",
                sorted(all_backing_raw_ids),
            )
            raw_to_episodes: dict[str, list[str]] = defaultdict(list)
            for rid, dep in raw_direct_ep.items():
                raw_to_episodes[rid].append(dep)
            for r in ep_ev_rows:
                rid = str(r["raw_id"])
                ep_id = str(r["episode_id"])
                if ep_id not in raw_to_episodes[rid]:
                    raw_to_episodes[rid].append(ep_id)

            if enforce_agent_privacy and raw_to_episodes:
                cand_eps = sorted({ep_id for eps in raw_to_episodes.values() for ep_id in eps})
                allowed_ep_rows = _batched_fetch(
                    conn,
                    "SELECT id FROM episodes WHERE id IN ({ph}) AND privacy_tier != 'local_only'",
                    cand_eps,
                )
                allowed_ep_set = {str(r["id"]) for r in allowed_ep_rows}
                for rid in list(raw_to_episodes.keys()):
                    raw_to_episodes[rid] = [
                        ep_id for ep_id in raw_to_episodes[rid] if ep_id in allowed_ep_set
                    ]

        # In-memory O(E) shared-evidence & shared-episode maps across all kept visible artifacts
        raw_to_owners: dict[str, set[tuple[str, str]]] = defaultdict(set)
        ep_to_owners: dict[str, set[tuple[str, str]]] = defaultdict(set)
        mem_ep_ids: dict[str, list[str]] = {}
        dec_ep_ids: dict[str, list[str]] = {}

        for m in kept_mem_rows:
            mid = str(m["id"])
            owner = ("memory", mid)
            ep_list: list[str] = []
            seen_ep: set[str] = set()
            for r in mem_ev_map.get(mid, []):
                rid = str(r["raw_id"])
                raw_to_owners[rid].add(owner)
                for ep_id in raw_to_episodes.get(rid, []):
                    ep_to_owners[ep_id].add(owner)
                    if ep_id not in seen_ep:
                        seen_ep.add(ep_id)
                        ep_list.append(ep_id)
            mem_ep_ids[mid] = ep_list

        for d in kept_dec_rows:
            did = str(d["id"])
            owner = ("decision", did)
            ep_list = []
            seen_ep = set()
            for r in dec_ev_map.get(did, []):
                rid = str(r["raw_id"])
                raw_to_owners[rid].add(owner)
                for ep_id in raw_to_episodes.get(rid, []):
                    ep_to_owners[ep_id].add(owner)
                    if ep_id not in seen_ep:
                        seen_ep.add(ep_id)
                        ep_list.append(ep_id)
            dec_ep_ids[did] = ep_list

        def _shared_counts(
            owner: tuple[str, str], ev_rows: list[sqlite3.Row], ep_ids: list[str]
        ) -> tuple[int, int]:
            shared_raw = 0
            siblings: set[tuple[str, str]] = set()
            for r in ev_rows:
                owners = raw_to_owners.get(str(r["raw_id"]), set())
                if len(owners) > 1:
                    shared_raw += 1
                    siblings.update(owners)
            for ep_id in ep_ids:
                owners = ep_to_owners.get(ep_id, set())
                if len(owners) > 1:
                    siblings.update(owners)
            siblings.discard(owner)
            return shared_raw, len(siblings)

        def _matches_filters(item: dict[str, Any], haystack: str) -> bool:
            if proj_filter:
                if proj_filter in {"global", "__global__"}:
                    if item["project"] is not None:
                        return False
                elif item["project"] != proj_filter:
                    return False
            if kind_filter:
                if kind_filter == "decision" and item["artifact_type"] != "decision":
                    return False
                if kind_filter == "memory" and item["artifact_type"] != "memory":
                    return False
                if kind_filter not in {"decision", "memory", "all"} and item["kind"] != kind_filter:
                    return False
            if source_filter and source_filter not in item["evidence_sources"]:
                return False
            return not (query_tokens and not all(tok in haystack for tok in query_tokens))

        matched_memories: list[dict[str, Any]] = []
        for m in kept_mem_rows:
            mid = str(m["id"])
            ev_rows = mem_ev_map.get(mid, [])
            ep_ids = mem_ep_ids.get(mid, [])
            shared_ev, shared_art = _shared_counts(("memory", mid), ev_rows, ep_ids)
            item, haystack = _serialize_memory_item(
                m,
                m_cols,
                now=now,
                ev_rows=ev_rows,
                episode_ids=ep_ids,
                shared_evidence_count=shared_ev,
                shared_artifact_count=shared_art,
                feedback=adjs.get(f"memory:{mid}"),
                redact_preview=redact_preview,
            )
            if _matches_filters(item, haystack):
                matched_memories.append(item)

        matched_decisions: list[dict[str, Any]] = []
        for d in kept_dec_rows:
            did = str(d["id"])
            ev_rows = dec_ev_map.get(did, [])
            ep_ids = dec_ep_ids.get(did, [])
            shared_ev, shared_art = _shared_counts(("decision", did), ev_rows, ep_ids)
            item, haystack = _serialize_decision_item(
                d,
                d_cols,
                now=now,
                ev_rows=ev_rows,
                episode_ids=ep_ids,
                shared_evidence_count=shared_ev,
                shared_artifact_count=shared_art,
                supersedes=supersedes_map.get(did, []),
                feedback=adjs.get(f"decision:{did}"),
                redact_preview=redact_preview,
            )
            if _matches_filters(item, haystack):
                matched_decisions.append(item)

        # Compute facets strictly from privacy-safe matched items (before limit truncation)
        by_project: dict[str, int] = {}
        by_kind: dict[str, int] = {}
        by_source: dict[str, int] = {}
        by_privacy: dict[str, int] = {}
        seen_sources: set[str] = set()

        for item in (*matched_memories, *matched_decisions):
            pk = item["project"] or "global"
            by_project[pk] = by_project.get(pk, 0) + 1
            kk = str(item["kind"])
            by_kind[kk] = by_kind.get(kk, 0) + 1
            pt = str(item["privacy_tier"])
            by_privacy[pt] = by_privacy.get(pt, 0) + 1
            for src in item["evidence_sources"]:
                by_source[src] = by_source.get(src, 0) + 1
                seen_sources.add(src)

        total_matched = len(matched_memories) + len(matched_decisions)
        truncated = total_matched > limit
        if truncated:
            combined = sorted(
                (*matched_memories, *matched_decisions),
                key=lambda x: (
                    0 if x["active"] else 1,
                    -int(x.get("updated_at") or x.get("created_at") or 0),
                    str(x["id"]),
                ),
            )[:limit]
            memories_out = [x for x in combined if x["artifact_type"] == "memory"]
            decisions_out = [x for x in combined if x["artifact_type"] == "decision"]
        else:
            memories_out = matched_memories
            decisions_out = matched_decisions

        uniq_ev: set[str] = set()
        uniq_ep: set[str] = set()
        shared_art_total = 0
        for item in (*memories_out, *decisions_out):
            uniq_ev.update(item["evidence_ids"])
            uniq_ep.update(item["episode_ids"])
            if item["shared_evidence_count"] > 0:
                shared_art_total += 1

        source_labels = {**_SOURCE_LABELS}
        for src in seen_sources:
            source_labels.setdefault(src, _label_for_source(src))

        query_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "user_profile": user_profile,
            "project_profiles": project_profiles,
            "memories": memories_out,
            "decisions": decisions_out,
            "facets": {
                "by_project": dict(sorted(by_project.items(), key=lambda kv: (-kv[1], kv[0]))),
                "by_kind": dict(sorted(by_kind.items(), key=lambda kv: (-kv[1], kv[0]))),
                "by_source": dict(sorted(by_source.items(), key=lambda kv: (-kv[1], kv[0]))),
                "by_privacy": dict(sorted(by_privacy.items(), key=lambda kv: (-kv[1], kv[0]))),
            },
            "summary": {
                "total_memories": len(memories_out),
                "total_decisions": len(decisions_out),
                "total_artifacts": len(memories_out) + len(decisions_out),
                "total_matched": total_matched,
                "truncated": truncated,
                "active_memories": active_mem_count,
                "inactive_memories": inactive_mem_count,
                "active_decisions": active_dec_count,
                "inactive_decisions": inactive_dec_count,
                "shared_evidence_artifacts": shared_art_total,
                "unique_evidence_count": len(uniq_ev),
                "unique_episode_count": len(uniq_ep),
                "project_profiles_count": len(project_profiles),
                "has_user_profile": user_profile is not None,
                "privacy": privacy,
                "redact_preview": redact_preview,
                "include_inactive": include_inactive,
                "query_ms": query_ms,
            },
            "kind_meta": _MEM_KIND_META,
            "source_labels": source_labels,
        }

    @router.get("/api/memory/provenance/{target_id}")
    def get_memory_provenance(
        target_id: str,
        target_kind: Literal["memory", "decision", "raw"] = Query(default="memory"),
        privacy: Literal["all", "agent", "local_only"] = Query(default="all"),
        redact_preview: bool = Query(default=False),
        context_window: int = Query(default=1, ge=0, le=3),
        evidence_limit: int = Query(default=20, ge=1, le=50),
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        now = now_ms()
        if privacy == "local_only" and redact_preview:
            detail = (
                "Raw event not found"
                if target_kind == "raw"
                else ("Decision not found" if target_kind == "decision" else "Memory not found")
            )
            raise HTTPException(status_code=404, detail=detail)
        enforce_agent_privacy = privacy == "agent" or bool(redact_preview)
        adjs = _load_adjudications(root_path)

        with store._tx(False) as conn:
            if target_kind == "raw":
                return _provenance_for_raw(
                    conn,
                    target_id=target_id,
                    privacy=privacy,
                    enforce_agent_privacy=enforce_agent_privacy,
                    redact_preview=redact_preview,
                    context_window=context_window,
                    t0=t0,
                    now=now,
                )

            return _provenance_for_artifact(
                conn,
                target_id=target_id,
                target_kind=target_kind,
                privacy=privacy,
                enforce_agent_privacy=enforce_agent_privacy,
                redact_preview=redact_preview,
                context_window=context_window,
                evidence_limit=evidence_limit,
                adjs=adjs,
                t0=t0,
                now=now,
            )

    return router


def _provenance_for_artifact(
    conn: sqlite3.Connection,
    *,
    target_id: str,
    target_kind: Literal["memory", "decision"],
    privacy: str,
    enforce_agent_privacy: bool,
    redact_preview: bool,
    context_window: int,
    evidence_limit: int,
    adjs: dict[str, dict[str, Any]],
    t0: float,
    now: int,
) -> dict[str, Any]:
    if target_kind == "memory":
        row = conn.execute("SELECT * FROM memories WHERE id = ?", (target_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Memory not found")
        if enforce_agent_privacy and (row["privacy_tier"] == "local_only" or bool(row["needs_review"])):
            raise HTTPException(status_code=404, detail="Memory not found")
        if privacy == "local_only" and row["privacy_tier"] != "local_only":
            raise HTTPException(status_code=404, detail="Memory not found")
        ev_table, owner_col = "memory_evidence", "memory_id"
        row_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(memories)").fetchall()}
    else:
        row = conn.execute("SELECT * FROM decisions WHERE id = ?", (target_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Decision not found")
        if enforce_agent_privacy and row["privacy_tier"] == "local_only":
            raise HTTPException(status_code=404, detail="Decision not found")
        if privacy == "local_only" and row["privacy_tier"] != "local_only":
            raise HTTPException(status_code=404, detail="Decision not found")
        ev_table, owner_col = "decision_evidence", "decision_id"
        row_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(decisions)").fetchall()}

    priv_sql = "AND r.privacy_tier != 'local_only'" if enforce_agent_privacy else ""
    all_ev_rows = conn.execute(
        f"""SELECT r.id AS raw_id, r.id, r.source, r.connector, r.kind,
                   r.t_start, r.t_end, r.actor, r.project, r.episode_id,
                   r.privacy_tier, r.title,
                   substr(r.body_text, 1, 1200) AS body_preview,
                   substr(r.body_text, 1, 180) AS snippet,
                   r.body_char_len,
                   CASE WHEN r.body_blob_sha256 IS NOT NULL AND r.body_blob_sha256 != '' THEN 1 ELSE 0 END AS has_blob,
                   r.locator,
                   json_extract(r.event_json, '$.context.session_id') AS session_id,
                   json_extract(r.event_json, '$.context.session_name') AS session_name,
                   json_extract(r.event_json, '$.context.provider') AS provider,
                   json_extract(r.event_json, '$.context.role') AS turn_role,
                   json_extract(r.event_json, '$.content.url') AS url
            FROM {ev_table} ev
            JOIN raw_events r ON r.id = ev.raw_id
            WHERE ev.{owner_col} = ? AND r.deleted = 0 {priv_sql}
            ORDER BY r.t_start ASC, r.id ASC""",
        (target_id,),
    ).fetchall()

    evidence_total = len(all_ev_rows)
    ev_rows = all_ev_rows[:evidence_limit]
    evidence_truncated = evidence_total > evidence_limit

    all_raw_ids = [str(r["raw_id"]) for r in all_ev_rows]
    # Resolve episode_id for every backing raw event (batched on idx_ep_events_raw)
    ep_link_rows = _batched_fetch(
        conn,
        "SELECT raw_id, episode_id FROM episode_events WHERE raw_id IN ({ph}) ORDER BY raw_id, episode_id",
        all_raw_ids,
    )
    raw_primary_ep: dict[str, str | None] = {}
    all_ep_ids_ordered: list[str] = []
    seen_ep_ids: set[str] = set()
    for r in all_ev_rows:
        rid = str(r["raw_id"])
        ep_id = str(r["episode_id"]) if r["episode_id"] else None
        raw_primary_ep[rid] = ep_id
        if ep_id and ep_id not in seen_ep_ids:
            seen_ep_ids.add(ep_id)
            all_ep_ids_ordered.append(ep_id)
    for lr in ep_link_rows:
        rid = str(lr["raw_id"])
        ep_id = str(lr["episode_id"])
        if not raw_primary_ep.get(rid):
            raw_primary_ep[rid] = ep_id
        if ep_id not in seen_ep_ids:
            seen_ep_ids.add(ep_id)
            all_ep_ids_ordered.append(ep_id)

    # Fetch episode metadata (guarding against local_only episodes under Agent privacy)
    ep_priv_sql = "AND privacy_tier != 'local_only'" if enforce_agent_privacy else ""
    ep_rows = _batched_fetch(
        conn,
        f"""SELECT id, title, summary, overview, project, primary_source,
                   t_start, t_end, status, privacy_tier, curated_by
            FROM episodes
            WHERE id IN ({{ph}}) {ep_priv_sql}""",
        all_ep_ids_ordered,
    )
    ep_meta_map: dict[str, sqlite3.Row] = {str(e["id"]): e for e in ep_rows}
    visible_ep_ids: list[str] = (
        [ep_id for ep_id in all_ep_ids_ordered if ep_id in ep_meta_map]
        if enforce_agent_privacy
        else all_ep_ids_ordered
    )

    # Fetch bounded sibling turns in a single batched query for ±context_window
    displayed_ep_ids = list(
        dict.fromkeys(
            ep_id for r in ev_rows if (ep_id := raw_primary_ep.get(str(r["raw_id"])))
        )
    )
    ep_siblings_map = (
        _fetch_episode_siblings_batched(
            conn, displayed_ep_ids, enforce_agent_privacy=enforce_agent_privacy
        )
        if context_window > 0 and displayed_ep_ids
        else {}
    )

    # Detect shared_artifacts (other memories & decisions sharing any raw_id or episode_id)
    shared_raw_by_sibling: dict[tuple[str, str], list[str]] = defaultdict(list)
    shared_ep_by_sibling: dict[tuple[str, str], list[str]] = defaultdict(list)
    raw_shared_siblings: dict[str, set[tuple[str, str]]] = defaultdict(set)

    if all_raw_ids:
        for r in _batched_fetch(
            conn,
            "SELECT memory_id, raw_id FROM memory_evidence WHERE raw_id IN ({ph})",
            all_raw_ids,
        ):
            sib = ("memory", str(r["memory_id"]))
            if sib == (target_kind, target_id):
                continue
            rid = str(r["raw_id"])
            if rid not in shared_raw_by_sibling[sib]:
                shared_raw_by_sibling[sib].append(rid)
            raw_shared_siblings[rid].add(sib)

        for r in _batched_fetch(
            conn,
            "SELECT decision_id, raw_id FROM decision_evidence WHERE raw_id IN ({ph})",
            all_raw_ids,
        ):
            sib = ("decision", str(r["decision_id"]))
            if sib == (target_kind, target_id):
                continue
            rid = str(r["raw_id"])
            if rid not in shared_raw_by_sibling[sib]:
                shared_raw_by_sibling[sib].append(rid)
            raw_shared_siblings[rid].add(sib)

    if visible_ep_ids:
        for r in _batched_fetch(
            conn,
            f"""SELECT DISTINCT me.memory_id AS sib_id, ee.episode_id
                FROM episode_events ee
                JOIN raw_events r ON r.id = ee.raw_id
                JOIN memory_evidence me ON me.raw_id = ee.raw_id
                WHERE ee.episode_id IN ({{ph}}) AND r.deleted = 0 {priv_sql}""",
            visible_ep_ids,
        ):
            sib = ("memory", str(r["sib_id"]))
            if sib == (target_kind, target_id):
                continue
            ep_id = str(r["episode_id"])
            if ep_id not in shared_ep_by_sibling[sib]:
                shared_ep_by_sibling[sib].append(ep_id)

        for r in _batched_fetch(
            conn,
            f"""SELECT DISTINCT de.decision_id AS sib_id, ee.episode_id
                FROM episode_events ee
                JOIN raw_events r ON r.id = ee.raw_id
                JOIN decision_evidence de ON de.raw_id = ee.raw_id
                WHERE ee.episode_id IN ({{ph}}) AND r.deleted = 0 {priv_sql}""",
            visible_ep_ids,
        ):
            sib = ("decision", str(r["sib_id"]))
            if sib == (target_kind, target_id):
                continue
            ep_id = str(r["episode_id"])
            if ep_id not in shared_ep_by_sibling[sib]:
                shared_ep_by_sibling[sib].append(ep_id)

    candidate_keys = set(shared_raw_by_sibling.keys()) | set(shared_ep_by_sibling.keys())
    cand_mem_ids = sorted(k[1] for k in candidate_keys if k[0] == "memory")
    cand_dec_ids = sorted(k[1] for k in candidate_keys if k[0] == "decision")

    visible_sibling_keys: set[tuple[str, str]] = set()
    shared_artifacts: list[dict[str, Any]] = []

    if cand_mem_ids:
        mem_priv_sql = "AND privacy_tier != 'local_only' AND needs_review = 0" if enforce_agent_privacy else ""
        sib_mem_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(memories)").fetchall()}
        for mr in _batched_fetch(
            conn,
            f"SELECT * FROM memories WHERE id IN ({{ph}}) AND deleted = 0 {mem_priv_sql}",
            cand_mem_ids,
        ):
            mid = str(mr["id"])
            key = ("memory", mid)
            visible_sibling_keys.add(key)
            s_raws = shared_raw_by_sibling.get(key, [])
            s_eps = shared_ep_by_sibling.get(key, [])
            match_type = "both" if (s_raws and s_eps) else ("shared_raw" if s_raws else "shared_episode")
            title, _ = _maybe_redact(str(mr["title"] or ""), redact_preview=redact_preview)
            snip, _ = _maybe_redact(
                str(mr["body"] or "").replace("\n", " ").strip()[:200],
                redact_preview=redact_preview,
            )
            mk = str(mr["kind"] or "fact")
            exp_val = _row_val(mr, sib_mem_cols, "expires_at")
            sib_status = (
                "expired"
                if (exp_val is not None and int(exp_val) <= now)
                else (
                    "decayed"
                    if bool(_row_val(mr, sib_mem_cols, "decayed", 0))
                    else ("needs_review" if bool(mr["needs_review"]) else "active")
                )
            )
            shared_artifacts.append(
                {
                    "id": mid,
                    "artifact_type": "memory",
                    "kind": mk,
                    "kind_label": _MEM_KIND_META.get(mk, {"label": mk})["label"],
                    "title": title,
                    "snippet": snip,
                    "project": _norm_project(mr["project"]),
                    "privacy_tier": str(mr["privacy_tier"] or "local_only"),
                    "status": sib_status,
                    "match_type": match_type,
                    "shared_raw_ids": s_raws,
                    "shared_episode_ids": s_eps,
                    "updated_at": int(mr["updated_at"] or mr["created_at"] or 0),
                }
            )

    if cand_dec_ids:
        dec_priv_sql = "AND privacy_tier != 'local_only'" if enforce_agent_privacy else ""
        for dr in _batched_fetch(
            conn,
            f"SELECT * FROM decisions WHERE id IN ({{ph}}) AND status != 'retracted' {dec_priv_sql}",
            cand_dec_ids,
        ):
            did = str(dr["id"])
            key = ("decision", did)
            visible_sibling_keys.add(key)
            s_raws = shared_raw_by_sibling.get(key, [])
            s_eps = shared_ep_by_sibling.get(key, [])
            match_type = "both" if (s_raws and s_eps) else ("shared_raw" if s_raws else "shared_episode")
            topic, _ = _maybe_redact(str(dr["topic"] or ""), redact_preview=redact_preview)
            snip, _ = _maybe_redact(
                str(dr["statement"] or "").replace("\n", " ").strip()[:200],
                redact_preview=redact_preview,
            )
            shared_artifacts.append(
                {
                    "id": did,
                    "artifact_type": "decision",
                    "kind": "decision",
                    "kind_label": _MEM_KIND_META["decision"]["label"],
                    "title": topic,
                    "snippet": snip,
                    "project": _norm_project(dr["project"]),
                    "privacy_tier": str(dr["privacy_tier"] or "local_only"),
                    "status": str(dr["status"] or "active"),
                    "match_type": match_type,
                    "shared_raw_ids": s_raws,
                    "shared_episode_ids": s_eps,
                    "updated_at": int(dr["updated_at"] or dr["created_at"] or dr["valid_at"] or 0),
                }
            )

    shared_artifacts.sort(
        key=lambda x: (-len(x["shared_raw_ids"]), -len(x["shared_episode_ids"]), -x["updated_at"], x["id"])
    )

    # Group displayed backing raw events by episode
    grouped_events: dict[str | None, list[dict[str, Any]]] = defaultdict(list)
    for r in ev_rows:
        rid = str(r["raw_id"])
        raw_ep_id = raw_primary_ep.get(rid)
        public_ep_id = (
            raw_ep_id if (not enforce_agent_privacy or raw_ep_id in ep_meta_map) else None
        )
        src = str(r["source"] or "unknown")
        body_prev_raw = str(r["body_preview"] or "")
        body_prev, ch_b = _maybe_redact(body_prev_raw, redact_preview=redact_preview)
        snip_raw = body_prev_raw.replace("\n", " ").strip()[:480]
        snip, ch_s = _maybe_redact(snip_raw, redact_preview=redact_preview)
        title, ch_t = _maybe_redact(str(r["title"] or ""), redact_preview=redact_preview)
        sess_name, ch_sn = _maybe_redact_opt(r["session_name"], redact_preview=redact_preview)
        locator, ch_loc = _maybe_redact_opt(r["locator"], redact_preview=redact_preview)
        url_val, ch_url = _maybe_redact_opt(r["url"], redact_preview=redact_preview)
        body_char_len = int(r["body_char_len"] or len(body_prev_raw))
        has_blob = bool(r["has_blob"])
        priv_tier = str(r["privacy_tier"] or "local_only")
        visible_other_owners = raw_shared_siblings.get(rid, set()) & visible_sibling_keys

        ex_win = _build_exchange_window(
            r,
            ep_siblings_map.get(raw_ep_id, []) if raw_ep_id else [],
            context_window=context_window,
            redact_preview=redact_preview,
        )

        grouped_events[public_ep_id].append(
            {
                "raw_id": rid,
                "id": rid,
                "source": src,
                "source_label": _label_for_source(src),
                "connector": str(r["connector"] or ""),
                "kind": str(r["kind"] or ""),
                "actor": str(r["actor"] or "unknown"),
                "turn_role": str(r["turn_role"] or ""),
                "project": _norm_project(r["project"]),
                "episode_id": public_ep_id,
                "session_id": str(r["session_id"]) if r["session_id"] else None,
                "session_name": sess_name,
                "provider": str(r["provider"]) if r["provider"] else None,
                "t_start": int(r["t_start"] or 0),
                "t_end": int(r["t_end"] or r["t_start"] or 0),
                "privacy_tier": priv_tier,
                "privacy_label": _PRIVACY_LABELS.get(priv_tier, priv_tier),
                "title": title,
                "snippet": snip,
                "body_preview": body_prev,
                "body_char_len": body_char_len,
                "has_blob": has_blob,
                "truncated": has_blob or body_char_len > len(body_prev_raw),
                "locator": locator,
                "url": url_val,
                "shared_by_count": len(visible_other_owners),
                "exchange_window": ex_win,
                "redacted": ch_b or ch_s or ch_t or ch_sn or ch_loc or ch_url,
            }
        )

    evidence_groups: list[dict[str, Any]] = []
    for ep_id, events in grouped_events.items():
        events.sort(key=lambda e: (e["t_start"], e["raw_id"]))
        ep_row = ep_meta_map.get(ep_id) if ep_id else None
        if ep_row is not None:
            ep_title, _ = _maybe_redact(str(ep_row["title"] or ""), redact_preview=redact_preview)
            ep_summary, _ = _maybe_redact(str(ep_row["summary"] or ""), redact_preview=redact_preview)
            ep_src = str(ep_row["primary_source"] or events[0]["source"])
            ep_status = str(ep_row["status"] or "curated")
            ep_priv = str(ep_row["privacy_tier"] or "shareable")
            ep_t_start = int(ep_row["t_start"] or events[0]["t_start"])
            ep_t_end = int(ep_row["t_end"] or events[-1]["t_end"])
            ep_proj = _norm_project(ep_row["project"])
        else:
            # Either orphan event (ep_id is None) or local_only episode suppressed in Agent view
            ep_title = "未归属情景的原文" if ep_id is None else "受保护情景"
            ep_summary = ""
            ep_src = events[0]["source"]
            ep_status = "orphan" if ep_id is None else "curated"
            ep_priv = events[0]["privacy_tier"]
            ep_t_start = min(e["t_start"] for e in events)
            ep_t_end = max(e["t_end"] for e in events)
            ep_proj = events[0]["project"]

        evidence_groups.append(
            {
                "episode_id": ep_id,
                "title": ep_title or f"{_label_for_source(ep_src)} 情景",
                "summary": ep_summary,
                "project": ep_proj,
                "primary_source": ep_src,
                "primary_source_label": _label_for_source(ep_src),
                "status": ep_status,
                "status_label": _STATUS_LABELS.get(ep_status, ep_status),
                "privacy_tier": ep_priv,
                "t_start": ep_t_start,
                "t_end": ep_t_end,
                "evidence_count": len(events),
                "events": events,
            }
        )

    evidence_groups.sort(key=lambda g: (1 if g["episode_id"] is None else 0, -g["t_end"], g["episode_id"] or ""))

    shared_ev_cnt = sum(
        1 for rid in all_raw_ids if bool(raw_shared_siblings.get(rid, set()) & visible_sibling_keys)
    )

    if target_kind == "memory":
        target_item, _ = _serialize_memory_item(
            row,
            row_cols,
            now=now,
            ev_rows=all_ev_rows,
            episode_ids=visible_ep_ids,
            shared_evidence_count=shared_ev_cnt,
            shared_artifact_count=len(shared_artifacts),
            feedback=adjs.get(f"memory:{target_id}"),
            redact_preview=redact_preview,
        )
        supersession_chain: list[dict[str, Any]] = []
    else:
        supersession_chain = _build_supersession_chain(
            conn,
            row,
            enforce_agent_privacy=enforce_agent_privacy,
            redact_preview=redact_preview,
        )
        supersedes_ids = [
            c["id"] for c in supersession_chain if c["superseded_by"] == target_id
        ]
        target_item, _ = _serialize_decision_item(
            row,
            row_cols,
            now=now,
            ev_rows=all_ev_rows,
            episode_ids=visible_ep_ids,
            shared_evidence_count=shared_ev_cnt,
            shared_artifact_count=len(shared_artifacts),
            supersedes=supersedes_ids,
            feedback=adjs.get(f"decision:{target_id}"),
            redact_preview=redact_preview,
        )

    return {
        "target_kind": target_kind,
        "target_id": target_id,
        "target": target_item,
        "privacy": privacy,
        "redact_preview": redact_preview,
        "context_window": context_window,
        "evidence_total": evidence_total,
        "evidence_returned": len(ev_rows),
        "evidence_truncated": evidence_truncated,
        "evidence_groups": evidence_groups,
        "shared_artifacts": shared_artifacts,
        "supersession_chain": supersession_chain,
        "query_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def _provenance_for_raw(
    conn: sqlite3.Connection,
    *,
    target_id: str,
    privacy: str,
    enforce_agent_privacy: bool,
    redact_preview: bool,
    context_window: int,
    t0: float,
    now: int,
) -> dict[str, Any]:
    raw_row = conn.execute(
        """SELECT id, source, connector, kind, t_start, t_end, actor, project,
                  episode_id, privacy_tier, title,
                  substr(body_text, 1, 1200) AS body_preview,
                  body_char_len,
                  CASE WHEN body_blob_sha256 IS NOT NULL AND body_blob_sha256 != '' THEN 1 ELSE 0 END AS has_blob,
                  locator,
                  json_extract(event_json, '$.context.session_id') AS session_id,
                  json_extract(event_json, '$.context.session_name') AS session_name,
                  json_extract(event_json, '$.context.provider') AS provider,
                  json_extract(event_json, '$.context.role') AS turn_role,
                  json_extract(event_json, '$.content.url') AS url
           FROM raw_events
           WHERE id = ? AND deleted = 0""",
        (target_id,),
    ).fetchone()
    if raw_row is None:
        raise HTTPException(status_code=404, detail="Raw event not found")
    if enforce_agent_privacy and raw_row["privacy_tier"] == "local_only":
        raise HTTPException(status_code=404, detail="Raw event not found")
    if privacy == "local_only" and raw_row["privacy_tier"] != "local_only":
        raise HTTPException(status_code=404, detail="Raw event not found")

    ep_id = str(raw_row["episode_id"]) if raw_row["episode_id"] else None
    if not ep_id:
        ee_row = conn.execute(
            "SELECT episode_id FROM episode_events WHERE raw_id = ? ORDER BY episode_id LIMIT 1",
            (target_id,),
        ).fetchone()
        ep_id = str(ee_row["episode_id"]) if ee_row else None

    episode_out: dict[str, Any] | None = None
    if ep_id:
        ep_priv_sql = "AND privacy_tier != 'local_only'" if enforce_agent_privacy else ""
        ep_row = conn.execute(
            f"""SELECT id, title, summary, overview, project, primary_source,
                       t_start, t_end, status, privacy_tier, curated_by
                FROM episodes WHERE id = ? {ep_priv_sql}""",
            (ep_id,),
        ).fetchone()
        if ep_row is not None:
            ep_title, _ = _maybe_redact(str(ep_row["title"] or ""), redact_preview=redact_preview)
            ep_summary, _ = _maybe_redact(str(ep_row["summary"] or ""), redact_preview=redact_preview)
            ep_src = str(ep_row["primary_source"] or raw_row["source"])
            ep_status = str(ep_row["status"] or "curated")
            episode_out = {
                "episode_id": str(ep_row["id"]),
                "title": ep_title,
                "summary": ep_summary,
                "project": _norm_project(ep_row["project"]),
                "primary_source": ep_src,
                "primary_source_label": _label_for_source(ep_src),
                "status": ep_status,
                "status_label": _STATUS_LABELS.get(ep_status, ep_status),
                "privacy_tier": str(ep_row["privacy_tier"] or "local_only"),
                "t_start": int(ep_row["t_start"] or 0),
                "t_end": int(ep_row["t_end"] or 0),
            }

    ep_siblings_map = (
        _fetch_episode_siblings_batched(
            conn, [ep_id], enforce_agent_privacy=enforce_agent_privacy
        )
        if context_window > 0 and ep_id
        else {}
    )
    exchange_window = _build_exchange_window(
        raw_row,
        ep_siblings_map.get(ep_id, []) if ep_id else [],
        context_window=context_window,
        redact_preview=redact_preview,
    )

    # Reverse provenance via idx_mem_ev_raw and idx_dec_ev_raw
    mem_priv_sql = "AND m.privacy_tier != 'local_only' AND m.needs_review = 0" if enforce_agent_privacy else ""
    m_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(memories)").fetchall()}
    derived_mem_rows = conn.execute(
        f"""SELECT m.*
            FROM memory_evidence me
            JOIN memories m ON m.id = me.memory_id
            WHERE me.raw_id = ? AND m.deleted = 0 {mem_priv_sql}
            ORDER BY COALESCE(m.updated_at, m.created_at, 0) DESC, m.id ASC""",
        (target_id,),
    ).fetchall()

    derived_memories: list[dict[str, Any]] = []
    for mr in derived_mem_rows:
        mk = str(mr["kind"] or "fact")
        title, ch_t = _maybe_redact(str(mr["title"] or ""), redact_preview=redact_preview)
        body, ch_b = _maybe_redact(str(mr["body"] or ""), redact_preview=redact_preview)
        exp_val = _row_val(mr, m_cols, "expires_at")
        is_expired = bool(exp_val is not None and int(exp_val) <= now)
        is_decayed = bool(_row_val(mr, m_cols, "decayed", 0))
        needs_rev = bool(mr["needs_review"])
        status = "expired" if is_expired else ("decayed" if is_decayed else ("needs_review" if needs_rev else "active"))
        derived_memories.append(
            {
                "id": str(mr["id"]),
                "artifact_type": "memory",
                "kind": mk,
                "kind_label": _MEM_KIND_META.get(mk, {"label": mk})["label"],
                "title": title,
                "body": body,
                "project": _norm_project(mr["project"]),
                "scope": str(_row_val(mr, m_cols, "scope") or ("project" if mr["project"] else "global")),
                "privacy_tier": str(mr["privacy_tier"] or "local_only"),
                "status": status,
                "active": status == "active",
                "usage_count": int(_row_val(mr, m_cols, "usage_count", 0) or 0),
                "procedural": bool(_row_val(mr, m_cols, "procedural", 0)) or mk == "procedure",
                "decayed": is_decayed,
                "needs_review": needs_rev,
                "updated_at": int(mr["updated_at"] or mr["created_at"] or 0),
                "redacted": ch_t or ch_b,
            }
        )

    dec_priv_sql = "AND d.privacy_tier != 'local_only'" if enforce_agent_privacy else ""
    derived_dec_rows = conn.execute(
        f"""SELECT d.*
            FROM decision_evidence de
            JOIN decisions d ON d.id = de.decision_id
            WHERE de.raw_id = ? {dec_priv_sql}
            ORDER BY COALESCE(d.updated_at, d.created_at, d.valid_at, 0) DESC, d.id ASC""",
        (target_id,),
    ).fetchall()

    derived_decisions: list[dict[str, Any]] = []
    for dr in derived_dec_rows:
        topic, ch_t = _maybe_redact(str(dr["topic"] or ""), redact_preview=redact_preview)
        stmt, ch_s = _maybe_redact(str(dr["statement"] or ""), redact_preview=redact_preview)
        st = str(dr["status"] or "active")
        derived_decisions.append(
            {
                "id": str(dr["id"]),
                "artifact_type": "decision",
                "kind": "decision",
                "kind_label": _MEM_KIND_META["decision"]["label"],
                "topic": topic,
                "title": topic,
                "statement": stmt,
                "body": stmt,
                "project": _norm_project(dr["project"]),
                "status": st,
                "active": st == "active",
                "authority": str(dr["authority"] or "observed"),
                "confidence": float(dr["confidence"] or 0.0),
                "superseded_by": str(dr["superseded_by"]) if dr["superseded_by"] else None,
                "privacy_tier": str(dr["privacy_tier"] or "local_only"),
                "updated_at": int(dr["updated_at"] or dr["created_at"] or dr["valid_at"] or 0),
                "redacted": ch_t or ch_s,
            }
        )

    # Bounded top L1 links via idx_links_src / idx_links_dst
    link_rows = conn.execute(
        """SELECT id, src_id, dst_id, relation, confidence, evidence, method, created_at
           FROM (
               SELECT id, src_id, dst_id, relation, confidence, evidence, method, created_at
               FROM links WHERE src_id = ?
               UNION ALL
               SELECT id, src_id, dst_id, relation, confidence, evidence, method, created_at
               FROM links WHERE dst_id = ? AND src_id != ?
           )
           ORDER BY confidence DESC, created_at DESC
           LIMIT ?""",
        (target_id, target_id, target_id, _MAX_L1_LINKS),
    ).fetchall()

    peer_ids = list(
        dict.fromkeys(
            str(lr["dst_id"]) if str(lr["src_id"]) == target_id else str(lr["src_id"])
            for lr in link_rows
        )
    )
    peer_priv_sql = "AND privacy_tier != 'local_only'" if enforce_agent_privacy else ""
    peer_rows = _batched_fetch(
        conn,
        f"""SELECT id, source, title, substr(body_text, 1, 200) AS snippet, t_start, privacy_tier
            FROM raw_events
            WHERE id IN ({{ph}}) AND deleted = 0 {peer_priv_sql}""",
        peer_ids,
    )
    peer_map = {str(p["id"]): p for p in peer_rows}

    l1_links: list[dict[str, Any]] = []
    for lr in link_rows:
        outgoing = str(lr["src_id"]) == target_id
        peer_id = str(lr["dst_id"]) if outgoing else str(lr["src_id"])
        peer = peer_map.get(peer_id)
        if peer is None:
            continue
        p_src = str(peer["source"] or "unknown")
        p_title, _ = _maybe_redact(str(peer["title"] or ""), redact_preview=redact_preview)
        p_snip, _ = _maybe_redact(
            str(peer["snippet"] or "").replace("\n", " ").strip()[:200],
            redact_preview=redact_preview,
        )
        ev_note, _ = _maybe_redact(str(lr["evidence"] or ""), redact_preview=redact_preview)
        l1_links.append(
            {
                "link_id": str(lr["id"]),
                "direction": "outgoing" if outgoing else "incoming",
                "relation": str(lr["relation"] or "related"),
                "confidence": float(lr["confidence"] or 0.0),
                "method": str(lr["method"] or ""),
                "evidence": ev_note,
                "peer_raw_id": peer_id,
                "peer_source": p_src,
                "peer_source_label": _label_for_source(p_src),
                "peer_title": p_title,
                "peer_snippet": p_snip,
                "peer_t_start": int(peer["t_start"] or 0),
                "peer_privacy_tier": str(peer["privacy_tier"] or "local_only"),
            }
        )

    src = str(raw_row["source"] or "unknown")
    body_prev_raw = str(raw_row["body_preview"] or "")
    body_prev, ch_b = _maybe_redact(body_prev_raw, redact_preview=redact_preview)
    snip, ch_s = _maybe_redact(body_prev_raw.replace("\n", " ").strip()[:480], redact_preview=redact_preview)
    title, ch_t = _maybe_redact(str(raw_row["title"] or ""), redact_preview=redact_preview)
    sess_name, ch_sn = _maybe_redact_opt(raw_row["session_name"], redact_preview=redact_preview)
    locator, ch_loc = _maybe_redact_opt(raw_row["locator"], redact_preview=redact_preview)
    url_val, ch_url = _maybe_redact_opt(raw_row["url"], redact_preview=redact_preview)
    body_char_len = int(raw_row["body_char_len"] or len(body_prev_raw))
    has_blob = bool(raw_row["has_blob"])
    priv_tier = str(raw_row["privacy_tier"] or "local_only")
    public_ep_id = ep_id if (not enforce_agent_privacy or episode_out is not None) else None

    target_raw = {
        "raw_id": target_id,
        "id": target_id,
        "artifact_type": "raw",
        "source": src,
        "source_label": _label_for_source(src),
        "connector": str(raw_row["connector"] or ""),
        "kind": str(raw_row["kind"] or ""),
        "actor": str(raw_row["actor"] or "unknown"),
        "turn_role": str(raw_row["turn_role"] or ""),
        "project": _norm_project(raw_row["project"]),
        "episode_id": public_ep_id,
        "session_id": str(raw_row["session_id"]) if raw_row["session_id"] else None,
        "session_name": sess_name,
        "provider": str(raw_row["provider"]) if raw_row["provider"] else None,
        "t_start": int(raw_row["t_start"] or 0),
        "t_end": int(raw_row["t_end"] or raw_row["t_start"] or 0),
        "privacy_tier": priv_tier,
        "privacy_label": _PRIVACY_LABELS.get(priv_tier, priv_tier),
        "title": title,
        "snippet": snip,
        "body_preview": body_prev,
        "body_char_len": body_char_len,
        "has_blob": has_blob,
        "truncated": has_blob or body_char_len > len(body_prev_raw),
        "locator": locator,
        "url": url_val,
        "redacted": ch_b or ch_s or ch_t or ch_sn or ch_loc or ch_url,
    }

    return {
        "target_kind": "raw",
        "target_id": target_id,
        "target": target_raw,
        "privacy": privacy,
        "redact_preview": redact_preview,
        "context_window": context_window,
        "episode": episode_out,
        "exchange_window": exchange_window,
        "derived_memories": derived_memories,
        "derived_decisions": derived_decisions,
        "derived_count": len(derived_memories) + len(derived_decisions),
        "l1_links": l1_links,
        "evidence_groups": [],
        "shared_artifacts": [],
        "supersession_chain": [],
        "query_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def register_memory_atlas_routes(
    router_or_app: FastAPI | APIRouter,
    *,
    store: HubStore,
    root: Path,
) -> APIRouter:
    """Register `/api/memory/atlas` and `/api/memory/provenance/{target_id}` on `router_or_app`."""
    router = build_memory_atlas_router(store=store, root=root)
    router_or_app.include_router(router)
    return router
