"""Wiki-First v6 Two-Stage Compiler Support: Stage-1 Multi-Channel Pre-Screener,
Claude-Style Minimalist MEMORY.md Projector, Strict Backstage Linter & Obsidian Conflict Guard.

Design principles (zero personal literals, platform-neutral core):
1. Front-stage readability: flat semantic `.md` cards across 5 types
   (`user`, `insight`, `feedback`, `project`, `reference`), zero bureaucratic serial IDs
   (`UP-01`, `WF-01`, `WM-01`, `PD-01`) and zero raw `ev_...` clutter in human prose.
2. Back-stage rigor: every card carries verified L0 `sources:` in YAML frontmatter,
   covering all `shareable` channels PLUS safe `source='vault' AND privacy_tier='redacted'`
   catalog pointers (never `local_only`).
3. Safety & concurrency: generic structural secret/PII checks on both Wiki prose and cited L0
   payloads, deterministic `MEMORY.md` projection (<=200 lines / <=24KB), and `base_sha256`
   conflict preservation for human Obsidian edits.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import re
import sqlite3
import statistics
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
from typing import Any

from .atomic_io import atomic_write_text
from .audio_narrative import classify_ambient_media_signal
from .markdown_sync import MEMORY_INDEX_MAX_BYTES, MEMORY_INDEX_MAX_LINES
from .models import now_ms
from .privacy import detect_outbound_sensitive
from .project_resolver import _GENERIC_DIRS, normalize_project_slug

TYPE_ORDER_V6: tuple[tuple[str, str], ...] = (
    ("user", "关于你（User）"),
    ("insight", "思考与洞察（Insight）"),
    ("feedback", "协作与工程规则（Feedback）"),
    ("project", "项目与当前进展（Project）"),
    ("reference", "环境、Vault 目录与知识地图（Reference）"),
)

ALLOWED_TYPES_V6 = {t for t, _ in TYPE_ORDER_V6}

EV_VALID_RE = re.compile(r"^ev_[0-9A-Z]{26}$")
DEC_VALID_RE = re.compile(r"^dec_[0-9A-Z]{26}$")
EV_IN_BODY_RE = re.compile(r"\bev_[0-9A-Za-z]+\b")
BUREAUCRATIC_ID_RE = re.compile(r"\b(?:UP|WF|WM|PD|PI|ENV|VI)-[0-9A-Z-]+\b")
MD_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)#]+)(?:#[^)]+)?\)")
RELATIVE_DATE_RE = re.compile(
    r"(昨天|上周|下周|明天|前天|后天|今天|最近|目前|\byesterday\b|\blast week\b|\bnext week\b|\btoday\b)",
    re.I,
)
PLATITUDE_RE = re.compile(
    r"(强实证|反水分|重验证的评估风格|追求卓越|注重代码质量|注重可维护性|善于思考|结果导向|精益求精)",
    re.I,
)

_PSEUDO_SELF_PREFIXES = (
    "<environment_context>",
    "<subagent_notification>",
    "<turn_aborted>",
    "<permissions instructions>",
    "<system-reminder>",
    "<local-command-caveat>",
    "<local-command-stdout>",
    "<CONTEXT_SUMMARY>",
    "<SYSTEM_MESSAGE>",
    "<ADDITIONAL_METADATA>",
    "<context_hub_memory>",
    "<command-name>",
    "<heartbeat>",
    "<external_codex_apps_open_page>",
    "<task-notification>",
    "<raw_memory_headless_dream>",
    "Automation:",
    "A background task",
    "# AGENTS.md instructions",
)

_OCR_NOISE_TOKEN_RE = re.compile(r"[^\u4e00-\u9fffA-Za-z0-9\s,.;:!?，。；：！？()（）\-_/']")


def is_pseudo_self_turn(body: str) -> tuple[bool, str]:
    """Identify injected system/automation messages mistakenly tagged as `actor='self'`."""
    s = (body or "").lstrip()
    if not s:
        return True, "empty"
    if s.startswith("Automation:"):
        return True, "automation_cron"
    if s.startswith(_PSEUDO_SELF_PREFIXES):
        return True, "runtime_envelope"
    return False, "human"


def is_garbled_or_duplicate_ocr(
    text: str,
    recent_normalized: set[str] | None = None,
) -> tuple[bool, str]:
    """Filter low-confidence garbled OCR fragments and near-duplicate scrolling frames."""
    raw = (text or "").strip()
    if not raw:
        return True, "empty"
    norm = re.sub(r"\s+", "", raw).lower()
    if len(norm) < 4:
        return True, "too_short"
    if recent_normalized is not None:
        if norm in recent_normalized:
            return True, "duplicate_frame"
        # Sliding-window suffix/substring duplicate common in scrolling desktop OCR
        for prev in recent_normalized:
            if len(norm) >= 12 and (norm in prev or prev in norm):
                return True, "sliding_duplicate"
    # High symbol/noise density or fragmented single-char CJK tokens (classic low-conf OCR)
    noise_chars = len(_OCR_NOISE_TOKEN_RE.findall(raw))
    if noise_chars / max(1, len(raw)) > 0.25:
        return True, "high_symbol_noise"
    tokens = raw.split()
    if len(tokens) >= 6:
        single_cjk = sum(1 for tok in tokens if len(tok) == 1 and "\u4e00" <= tok <= "\u9fff")
        if single_cjk / len(tokens) >= 0.45:
            return True, "fragmented_ocr"
    return False, "clean"


def _to_tz_dt(val: int | float | str | None, tz_offset_hours: int = 8) -> datetime.datetime | None:
    if val is None:
        return None
    tz = datetime.timezone(datetime.timedelta(hours=tz_offset_hours))
    if isinstance(val, (int, float)):
        ts = val / 1000.0 if val > 10_000_000_000 else float(val)
        return datetime.datetime.fromtimestamp(ts, tz=datetime.UTC).astimezone(tz)
    s = str(val).strip()
    if not s:
        return None
    try:
        dt = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.UTC)
        return dt.astimezone(tz)
    except ValueError:
        return None


def parse_card_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Parse minimal YAML frontmatter (scalars + string lists) and return `(meta, body)`."""
    fm: dict[str, Any] = {}
    if not text.startswith("---\n"):
        return fm, text
    end = text.find("\n---\n", 4)
    if end == -1:
        return fm, text
    raw = text[4:end]
    body = text[end + 5:]
    cur_list_key: str | None = None
    for ln in raw.splitlines():
        if not ln.strip():
            continue
        if ln.startswith("  - ") and cur_list_key:
            fm.setdefault(cur_list_key, []).append(ln[4:].strip().strip('"').strip("'"))
            continue
        cur_list_key = None
        if ":" in ln and not ln.startswith(" "):
            k, v = ln.split(":", 1)
            k = k.strip()
            v = v.strip()
            if not v:
                fm[k] = []
                cur_list_key = k
            else:
                fm[k] = v.strip('"').strip("'")
    return fm, body


def compute_file_sha256(path: Path) -> str | None:
    if not path.is_file():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def safe_write_wiki_card(
    path: Path,
    content: str,
    *,
    expected_base_sha256: str | None = None,
) -> dict[str, Any]:
    """Atomically write a Wiki card while preserving concurrent human edits in Obsidian.

    If `expected_base_sha256` is provided and the on-disk file hash differs, the human edit
    is preserved untouched and a conflict result is returned so AutoDream can log it cleanly.
    """
    current_sha = compute_file_sha256(path)
    if expected_base_sha256 is not None and current_sha is not None and current_sha != expected_base_sha256:
        return {
            "written": False,
            "conflict_preserved": True,
            "path": str(path),
            "expected_base_sha256": expected_base_sha256,
            "actual_sha256": current_sha,
        }
    atomic_write_text(path, content)
    return {
        "written": True,
        "conflict_preserved": False,
        "path": str(path),
        "new_sha256": compute_file_sha256(path),
    }


def run_stage1_prescreen(
    db_path: Path,
    *,
    as_of_date: str | None = None,
    tz_offset_hours: int = 8,
    recent_days: int = 14,
    min_project_work_days: int = 2,
    min_project_ai_turns: int = 3,
    min_project_gh_work: int = 1,
    allow_cold_start_single_day: bool = True,
) -> dict[str, Any]:
    """Stage-1 deterministic full-corpus quantitative pre-screener across all 9 channels.

    Includes all `privacy_tier='shareable'` channels PLUS safe `source='vault' AND
    privacy_tier='redacted' AND kind='vault_receipt'` pointers. Strictly excludes `local_only`.
    """
    def iter_rows():
        # Stream one row at a time. Only two source types need the full event JSON.
        with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            fields = {r[1] for r in db.execute("PRAGMA table_info(raw_events)")}
            expiry = "AND (valid_until IS NULL OR valid_until>?)" if "valid_until" in fields else ""
            yield from db.execute(
                f"""SELECT id, source, actor, project, kind, privacy_tier, t_start, title, body_text,
                           CASE WHEN source IN ('voice','dev.github') THEN event_json END
                    FROM raw_events
                    WHERE deleted=0 {expiry} AND (
                        (privacy_tier='shareable' AND source!='vault' AND source NOT LIKE 'vault.%')
                        OR (source='vault' AND privacy_tier='redacted' AND kind='vault_receipt')
                    ) ORDER BY t_start ASC""",
                (now_ms(),) if expiry else (),
            )

    if as_of_date:
        as_of_dt = datetime.date.fromisoformat(as_of_date)
    else:
        as_of_dt = datetime.datetime.now(
            datetime.timezone(datetime.timedelta(hours=tz_offset_hours))
        ).date()
    recent_cutoff = (as_of_dt - datetime.timedelta(days=recent_days)).isoformat()

    source_totals: Counter[str] = Counter()
    source_dates: dict[str, list[str]] = defaultdict(list)
    trunc_4k: Counter[str] = Counter()
    sensitive_hits: Counter[str] = Counter()
    pseudo_counts: Counter[str] = Counter()
    ocr_noise_counts: Counter[str] = Counter()
    voice_noise_counts: Counter[str] = Counter()
    recent_ocr_by_channel: dict[str, set[str]] = defaultdict(set)
    human_ai_turns: list[tuple[str, int | None, int, bool]] = []
    vault_catalog: list[dict[str, str]] = []

    proj_stats: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "work_days": set(),
            "pure_self_ai": 0,
            "total_ai_events": 0,
            "gh_work": 0,
            "gh_star": 0,
            "notes_count": 0,
            "recent_days": set(),
            "recent_self_ai": 0,
            "recent_gh_work": 0,
            "recent_window_browser": 0,
            "last_work_day": "",
        }
    )

    for eid, src, actor, proj, kind, tier, t_start, title, body, ev_json in iter_rows():
        body = body or ""
        title = title or ""
        dt = _to_tz_dt(t_start, tz_offset_hours)
        day = dt.strftime("%Y-%m-%d") if dt else "unknown"
        hour = dt.hour if dt else None

        source_totals[src] += 1
        if day != "unknown":
            source_dates[src].append(day)
        if len(body) >= 4096:
            trunc_4k[src] += 1
        if detect_outbound_sensitive(body) or detect_outbound_sensitive(title):
            sensitive_hits[src] += 1

        if src == "voice":
            try:
                ctx = json.loads(ev_json).get("context", {})
            except (TypeError, ValueError, AttributeError):
                voice_noise_counts["malformed_metadata"] += 1
                continue
            signal = classify_ambient_media_signal({"body_text": body, "context": ctx})
            if signal["is_low_signal"]:
                voice_noise_counts[signal["reason"]] += 1
                continue

        if src == "vault" and tier == "redacted" and kind == "vault_receipt":
            vault_catalog.append({"id": eid, "kind": kind, "title": title})
            continue

        proj_norm = (proj or "unassigned").strip().lower()
        is_generic = proj_norm in _GENERIC_DIRS or proj_norm in {"unassigned", "readme"}

        if src == "ai_chat" and actor == "self":
            is_pseudo, reason = is_pseudo_self_turn(body)
            if is_pseudo:
                pseudo_counts[reason] += 1
                continue
            human_ai_turns.append((day, hour, len(body.strip()), bool(re.search(r"[\u4e00-\u9fff]", body))))
            if not is_generic:
                st = proj_stats[proj_norm]
                st["pure_self_ai"] += 1
                st["total_ai_events"] += 1
                st["work_days"].add(day)
                if day > st["last_work_day"]:
                    st["last_work_day"] = day
                if day >= recent_cutoff:
                    st["recent_days"].add(day)
                    st["recent_self_ai"] += 1
        elif src == "ai_chat":
            if not is_generic:
                proj_stats[proj_norm]["total_ai_events"] += 1
        elif src == "dev.github":
            is_star = (
                title.lower().startswith("star")
                or "starred" in title.lower()
                or '"kind": "github_star"' in (ev_json or "").lower()
            )
            if not is_generic:
                st = proj_stats[proj_norm]
                if is_star:
                    st["gh_star"] += 1
                else:
                    st["gh_work"] += 1
                    st["work_days"].add(day)
                    if day > st["last_work_day"]:
                        st["last_work_day"] = day
                    if day >= recent_cutoff:
                        st["recent_days"].add(day)
                        st["recent_gh_work"] += 1
        elif src.startswith("notes"):
            if not is_generic:
                proj_stats[proj_norm]["notes_count"] += 1
        elif src in ("window", "browser") and day >= recent_cutoff and not is_generic:
            proj_stats[proj_norm]["recent_window_browser"] += 1
        elif src.startswith("im.") or kind in ("ocr", "chat_ocr", "screen_ocr"):
            recent_buf = recent_ocr_by_channel[src]
            is_noise, ocr_reason = is_garbled_or_duplicate_ocr(body, recent_normalized=recent_buf)
            if is_noise:
                ocr_noise_counts[ocr_reason] += 1
            else:
                norm_ocr = re.sub(r"\s+", "", body.strip()).lower()
                if len(recent_buf) >= 200:
                    recent_buf.clear()
                recent_buf.add(norm_ocr)

    # Objective communication & 24h rhythm fingerprint
    lengths = [n for _, _, n, _ in human_ai_turns]
    cn_turns = sum(zh for _, _, _, zh in human_ai_turns)
    hours: Counter[int] = Counter(h for _, h, _, _ in human_ai_turns if h is not None)
    late_night = sum(hours[h] for h in (22, 23, 0, 1, 2, 3))
    short_le_60 = sum(1 for x in lengths if x <= 60)

    comm_fingerprint = {
        "pure_human_ai_turns": len(human_ai_turns),
        "excluded_pseudo_self": dict(pseudo_counts),
        "distinct_active_days": len({d for d, _, _, _ in human_ai_turns}),
        "chinese_ratio": round(cn_turns / max(1, len(human_ai_turns)), 4),
        "median_chars": int(statistics.median(lengths)) if lengths else 0,
        "short_le_60_ratio": round(short_le_60 / max(1, len(human_ai_turns)), 4),
        "late_night_22_03_ratio": round(late_night / max(1, sum(hours.values())), 4),
        "hourly_24": [hours.get(h, 0) for h in range(24)],
    }

    # Zero-blacklist Project Membership Gate with Cold-Start / Small-Corpus Protection (REC-184)
    min_wd_req = max(1, int(min_project_work_days))
    min_ai_req = max(1, int(min_project_ai_turns))
    min_gh_req = max(1, int(min_project_gh_work))
    all_active_days = len(
        {d for d, _, _, _ in human_ai_turns if d != "unknown"}
        | {d for st in proj_stats.values() for d in st["work_days"] if d != "unknown"}
    )

    def _evaluate_project_gate(
        min_wd: int, *, cold_start: bool = False
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
        qual: list[dict[str, Any]] = []
        notes: list[dict[str, Any]] = []
        rejected = 0
        for proj_norm, st in proj_stats.items():
            wd = len(st["work_days"])
            valid_slug = normalize_project_slug(proj_norm, allow_home_username=True) is not None
            has_work_signal = (
                st["pure_self_ai"] >= min_ai_req
                or st["gh_work"] >= min_gh_req
                or (cold_start and st["pure_self_ai"] >= 2 and st["total_ai_events"] >= 6)
            )
            if valid_slug and wd >= min_wd and has_work_signal:
                qual.append(
                    {
                        "project": proj_norm,
                        "work_days": wd,
                        "pure_self_ai": st["pure_self_ai"],
                        "gh_work": st["gh_work"],
                        "last_work_day": st["last_work_day"],
                        "recent_days": len(st["recent_days"]),
                        "recent_self_ai": st["recent_self_ai"],
                        "recent_gh_work": st["recent_gh_work"],
                        "recent_window_browser": st["recent_window_browser"],
                    }
                )
            elif st["notes_count"] >= 2 and st["pure_self_ai"] == 0 and st["gh_work"] == 0:
                notes.append({"topic": proj_norm, "notes_count": st["notes_count"]})
            else:
                rejected += 1
        return qual, notes, rejected

    cold_start_applied = False
    effective_min_work_days = min_wd_req
    if allow_cold_start_single_day and min_wd_req > 1 and all_active_days < min_wd_req:
        effective_min_work_days = 1
        cold_start_applied = True

    qualified_projects, notes_topics, rejected_noise = _evaluate_project_gate(
        effective_min_work_days, cold_start=cold_start_applied
    )
    # Small-corpus fallback: if a fresh multi-day DB (< 40 human AI turns) had zero projects
    # reaching `min_wd_req` (e.g. Day 1 worked on proj-a, Day 2 worked on proj-b), relax to 1 day
    # while preserving strict turn/commit minimums and valid-slug filtering.
    if (
        allow_cold_start_single_day
        and not qualified_projects
        and effective_min_work_days > 1
        and len(human_ai_turns) < 40
    ):
        cand_qual, cand_notes, cand_rej = _evaluate_project_gate(1, cold_start=True)
        if cand_qual:
            qualified_projects, notes_topics, rejected_noise = cand_qual, cand_notes, cand_rej
            effective_min_work_days = 1
            cold_start_applied = True

    qualified_projects.sort(key=lambda x: (-x["work_days"], -(x["pure_self_ai"] + x["gh_work"] * 5)))
    notes_topics.sort(key=lambda x: -x["notes_count"])

    return {
        "as_of": as_of_dt.isoformat(),
        "total_events_scanned": sum(source_totals.values()),
        "channels": {
            src: {
                "total": source_totals[src],
                "span": f"{min(source_dates[src])} ~ {max(source_dates[src])}" if source_dates[src] else "",
                "ge_4096_chars": trunc_4k[src],
                "sensitive_hits": sensitive_hits[src],
            }
            for src in sorted(source_totals, key=lambda k: -source_totals[k])
        },
        "total_sensitive_in_corpus": sum(sensitive_hits.values()),
        "excluded_ocr_noise": dict(ocr_noise_counts),
        "excluded_voice_noise": dict(voice_noise_counts),
        "vault_redacted_pointers": vault_catalog,
        "communication_fingerprint": comm_fingerprint,
        "project_membership_gate": {
            "qualified_projects": qualified_projects,
            "notes_research_topics_separated": len(notes_topics),
            "auto_rejected_noise_slugs": rejected_noise,
            "cold_start_mode": cold_start_applied,
            "effective_min_work_days": effective_min_work_days,
        },
    }


def render_memory_md_v6(wiki_dir: Path) -> str:
    """Deterministically project a Claude-style minimalist `MEMORY.md` TOC from v6 cards."""
    buckets: dict[str, list[tuple[int, str, str]]] = {t: [] for t, _ in TYPE_ORDER_V6}
    as_of = "2026-12-03"
    recipe = "wiki-first-v6-multichannel"

    rank_map = {
        "confirmed": 0,
        "active": 0,
        "candidate": 1,
        "prototype": 2,
        "stale": 3,
        "needs_reconfirm": 4,
    }
    tag_map = {
        "candidate": "（待确认）",
        "needs_reconfirm": "（待复核）",
        "prototype": "（原型/探索）",
        "stale": "（近 14 天静默）",
    }

    for md in sorted(wiki_dir.glob("*.md")):
        if md.name in ("MEMORY.md", "_dream_audit.md"):
            continue
        fm, _ = parse_card_frontmatter(md.read_text(encoding="utf-8"))
        t = str(fm.get("type") or "")
        if t not in buckets:
            continue
        as_of = str(fm.get("as_of") or as_of)
        desc = str(fm.get("description") or fm.get("name") or md.stem)
        status = str(fm.get("status") or "confirmed")
        tag = tag_map.get(status, "")
        buckets[t].append((rank_map.get(status, 2), md.name, f"{desc}{tag}"))

    lines: list[str] = [
        "---",
        "type: memory_index",
        f"recipe: {recipe}",
        f'as_of: "{as_of}"',
        'timezone: "Asia/Shanghai"',
        "generated_by: context_hub.wiki_v6",
        "---",
        "",
        "# Memory",
        "",
        "> 全 9 通道极简索引目录（由幕后脚本自动生成，无需手改）。需要细节按文件名读取对应卡片；需追查原始记录按 frontmatter 的 `sources` 调 `expand_evidence`。",
    ]

    for t_key, heading in TYPE_ORDER_V6:
        items = sorted(buckets[t_key], key=lambda x: (x[0], x[1]))
        if not items:
            continue
        lines += ["", f"## {heading}"]
        for _, fname, desc in items:
            lines.append(f"- [{fname}]({fname}) — {desc}")

    if (wiki_dir / "_dream_audit.md").is_file():
        lines += [
            "",
            "---",
            "_全通道覆盖率遥测、噪音拦截与底层隐患见 [_dream_audit.md](_dream_audit.md)（常规会话无需加载）。_",
        ]
    return "\n".join(lines).rstrip() + "\n"


def lint_wiki_v6(
    wiki_dir: Path,
    db_path: Path,
    *,
    check_projection: bool = True,
) -> dict[str, Any]:
    """Strict Wiki-First v6 linter enforcing front-stage cleanliness and back-stage L0 rigor."""
    errors: list[str] = []
    warnings: list[str] = []

    if not wiki_dir.is_dir():
        return {"ok": False, "errors": [f"MISSING_WIKI_DIR: {wiki_dir}"], "warnings": []}
    if not db_path.is_file():
        return {"ok": False, "errors": [f"MISSING_DATABASE: {db_path}"], "warnings": []}

    md_files = sorted(wiki_dir.glob("*.md"))
    mem_path = wiki_dir / "MEMORY.md"
    if not mem_path.is_file() or mem_path.stat().st_size == 0:
        errors.append("MISSING_MEMORY_MD")

    cards = [f for f in md_files if f.name not in ("MEMORY.md", "_dream_audit.md")]
    if not cards:
        errors.append("NO_MEMORY_CARDS")

    all_evs: set[str] = set()
    all_decs: set[str] = set()
    by_type: Counter[str] = Counter()

    for f in md_files:
        text = f.read_text(encoding="utf-8")
        fm, body = parse_card_frontmatter(text)
        sens_tags = detect_outbound_sensitive(text)
        if sens_tags:
            errors.append(f"SECRET_OR_PII_IN_FILE: {f.name} ({','.join(sens_tags)})")

        for target in MD_LINK_RE.findall(body):
            if target.startswith(("http://", "https://", "mailto:", "file://")):
                continue
            if not (f.parent / target).resolve().exists():
                errors.append(f"BROKEN_LINK: {f.name} -> {target}")

        if f.name in ("MEMORY.md", "_dream_audit.md"):
            continue

        t = str(fm.get("type") or "")
        if t not in ALLOWED_TYPES_V6:
            errors.append(f"INVALID_TYPE: {f.name} ({t})")
        else:
            by_type[t] += 1
        if not fm.get("name") or not fm.get("description"):
            errors.append(f"MISSING_NAME_OR_DESC: {f.name}")

        sources = fm.get("sources")
        if not isinstance(sources, list) or not sources:
            errors.append(f"UNGROUNDED_CARD_NO_SOURCES: {f.name}")
        else:
            for eid in sources:
                if EV_VALID_RE.match(eid):
                    all_evs.add(eid)
                else:
                    errors.append(f"MALFORMED_SOURCE_ID: {f.name}:{eid}")

        dec_refs = fm.get("decision_refs")
        if isinstance(dec_refs, list):
            for did in dec_refs:
                if DEC_VALID_RE.match(did):
                    all_decs.add(did)
                else:
                    errors.append(f"MALFORMED_DECISION_ID: {f.name}:{did}")

        m_id = BUREAUCRATIC_ID_RE.search(body)
        if m_id:
            errors.append(f"BUREAUCRATIC_ID_IN_BODY: {f.name} ({m_id.group(0)})")
        if f.name != "reference_research_reports.md":
            m_ev = EV_IN_BODY_RE.search(body)
            if m_ev:
                errors.append(f"RAW_EVIDENCE_ID_IN_BODY: {f.name} ({m_ev.group(0)})")

        if t == "user" and PLATITUDE_RE.search(body):
            errors.append(f"PLATITUDE_IN_USER_CARD: {f.name}")

        if fm.get("expires_at"):
            exp = datetime.date.fromisoformat(str(fm["expires_at"]))
            as_of = datetime.date.fromisoformat(str(fm.get("as_of") or "2026-12-03"))
            if fm.get("status") == "active" and exp < as_of:
                errors.append(f"EXPIRED_ACTIVE_CARD: {f.name} ({fm['expires_at']})")

        for idx, ln in enumerate(body.splitlines(), 1):
            cleaned = re.sub(r"`[^`]+`", "", ln)
            m_rel = RELATIVE_DATE_RE.search(cleaned)
            if m_rel:
                warnings.append(f"RELATIVE_DATE `{m_rel.group(0)}` in {f.name}:{idx}")

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    verified_clean = 0
    sources_by_channel: Counter[str] = Counter()
    for eid in sorted(all_evs):
        row = conn.execute(
            "SELECT source, privacy_tier, deleted, kind, body_text FROM raw_events WHERE id=?",
            (eid,),
        ).fetchone()
        if row is None:
            errors.append(f"PHANTOM_SOURCE: {eid}")
        elif int(row[2] or 0) != 0:
            errors.append(f"DELETED_SOURCE: {eid}")
        else:
            src, tier, _, kind, body_text = row
            allowed_vault = src == "vault" and tier == "redacted" and kind == "vault_receipt"
            if tier != "shareable" and not allowed_vault:
                errors.append(f"DISALLOWED_PRIVACY_TIER: {eid} ({src}/{tier})")
            elif detect_outbound_sensitive(body_text or ""):
                errors.append(f"SENSITIVE_L0_SOURCE: {eid}")
            else:
                verified_clean += 1
                sources_by_channel[src] += 1

    verified_decs = 0
    for did in sorted(all_decs):
        row = conn.execute("SELECT status FROM decisions WHERE id=?", (did,)).fetchone()
        if row is None or row[0] != "active":
            errors.append(f"INACTIVE_OR_MISSING_DECISION: {did}")
        else:
            verified_decs += 1
    conn.close()

    mem_text = mem_path.read_text(encoding="utf-8") if mem_path.is_file() else ""
    mem_lines = len(mem_text.splitlines())
    mem_bytes = len(mem_text.encode("utf-8"))
    if mem_lines > MEMORY_INDEX_MAX_LINES or mem_bytes > MEMORY_INDEX_MAX_BYTES:
        errors.append(f"MEMORY_MD_TOO_LARGE: {mem_lines} lines / {mem_bytes} bytes")
    if check_projection and mem_path.is_file() and mem_text != render_memory_md_v6(wiki_dir):
        errors.append("MEMORY_MD_PROJECTION_DRIFT")

    return {
        "ok": len(errors) == 0,
        "linter_version": "6.0.0",
        "total_cards": len(cards),
        "by_type": dict(by_type),
        "channels_covered": len(sources_by_channel),
        "sources_by_channel": dict(sources_by_channel.most_common()),
        "memory_md_lines": mem_lines,
        "memory_md_bytes": mem_bytes,
        "total_unique_sources": len(all_evs),
        "verified_clean_sources": verified_clean,
        "verified_active_decisions": verified_decs,
        "errors": errors,
        "warnings": warnings,
    }
