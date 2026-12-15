"""Daily Memory Review Snapshot Builder, Evaluation Ledger & Extraction Optimization Loop.

Provides the complete precision + recall human-in-the-loop workflow for Raw Memory:
  1. Build/persist a daily review snapshot combining:
     - Past day's AutoDream run telemetry & extraction plan (`dream_runs/daily-YYYY-MM-DD/`)
     - Newly extracted/updated active shareable L3 Decisions & Durable Memories with scoped
       Claim-to-Evidence fidelity checks, Anti-Noise / relative-date alerts, and ±1 Q&A windows
     - Recall audit candidates: planner-skipped episodes (`skip_noise` / triaged noise) and
       high-signal omitted user turns from that day's curated episodes
  2. Persist structured item verdicts & daily reflection atomically (`atomic_io` + cross-process
     file lock + 0o600/0o700 permissions), dual-writing compatible records to
     `human_adjudications.jsonl` and supporting explicit opt-in live Hub sync (`annotate` or
     `revert`).
  3. Aggregate 7/30-day failure-mode analytics by error class, source channel, and model;
     export a versioned Personal Golden Extraction Eval Set; and synthesize a human-gated
     `context-curator/SKILL.md` calibration patch preview with unified diff.
"""

from __future__ import annotations

import contextlib
import datetime
import difflib
import json
import os
import re
import sqlite3
import stat
import threading
from collections import defaultdict
from pathlib import Path
from typing import Any

from context_hub.atomic_io import (
    atomic_write_json,
    backup_corrupt_file,
    exclusive_file_lock,
    read_json_dict_safe,
)
from context_hub.curation_rules import load_curator_skill, save_curator_skill
from context_hub.dream_runner import load_dream_config
from context_hub.models import now_ms
from context_hub.store import HubStore, HubStoreError
from context_hub.temporal import relative_date_phrases

from .fidelity import (
    _VOLATILE_SNAPSHOT_RE,
    _bigram_jaccard,
    _claim_supported_in_text,
    _norm,
    extract_verifiable_claims,
)

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\Z")
_EPOCH_SPAN_RE = re.compile(r"^(\d{10,16})\.\.(\d{10,16})\Z")
_CALIBRATION_START = "<!-- raw-memory:daily-review-calibration:start -->"
_CALIBRATION_END = "<!-- raw-memory:daily-review-calibration:end -->"
_IO_LOCK = threading.Lock()

EXTRACTED_VERDICTS: tuple[str, ...] = (
    "accurate",
    "noise",
    "over_extrapolated",
    "incomplete_citation",
    "wrong_scope",
    "wrong_supersession",
    "stale",
)
RECALL_VERDICTS: tuple[str, ...] = (
    "safe_to_skip",
    "must_capture",
)
ALL_REVIEW_VERDICTS: frozenset[str] = frozenset((*EXTRACTED_VERDICTS, *RECALL_VERDICTS))

VERDICT_META: dict[str, dict[str, str]] = {
    "accurate": {"label": "准确有价值", "group": "extracted", "tone": "ok"},
    "noise": {"label": "噪声·不该提", "group": "extracted", "tone": "error"},
    "over_extrapolated": {"label": "脑补·失真", "group": "extracted", "tone": "error"},
    "incomplete_citation": {"label": "缺上下文引用", "group": "extracted", "tone": "warn"},
    "wrong_scope": {"label": "归属项目/范围错", "group": "extracted", "tone": "warn"},
    "wrong_supersession": {"label": "重复/覆盖关系错", "group": "extracted", "tone": "warn"},
    "stale": {"label": "瞬时状态/过时", "group": "extracted", "tone": "warn"},
    "safe_to_skip": {"label": "跳过合理", "group": "recall", "tone": "ok"},
    "must_capture": {"label": "漏提·应提取", "group": "recall", "tone": "error"},
}

DAY_TAG_OPTIONS: tuple[dict[str, str], ...] = (
    {"id": "spot_on", "label": "整体精准"},
    {"id": "too_noisy", "label": "噪声偏多"},
    {"id": "missed_key_decision", "label": "漏提关键决策"},
    {"id": "hallucinated", "label": "有脑补/失真"},
    {"id": "wrong_project", "label": "项目归属偏差"},
    {"id": "missing_context", "label": "缺问答上下文"},
    {"id": "duplicate_or_stale", "label": "重复/未覆盖旧记忆"},
)

_HUMAN_ACTORS = frozenset({"self", "user", "owner", "me"})


def _ensure_private_dir(path: Path) -> Path:
    if path.is_symlink():
        raise ValueError("评阅目录不能使用符号链接。")
    try:
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(path, 0o700)
    except OSError as exc:
        raise ValueError("无法确认评阅目录的访问权限。") from exc
    return path


def _daily_root(data_dir: Path) -> Path:
    eval_dir = _ensure_private_dir(Path(data_dir).expanduser() / "eval")
    return _ensure_private_dir(eval_dir / "daily_reviews")


def _snapshots_dir(data_dir: Path) -> Path:
    return _ensure_private_dir(_daily_root(data_dir) / "snapshots")


def _reviews_dir(data_dir: Path) -> Path:
    return _ensure_private_dir(_daily_root(data_dir) / "reviews")


def _index_path(data_dir: Path) -> Path:
    return _daily_root(data_dir) / "index.json"


def _lock_path(data_dir: Path) -> Path:
    return _daily_root(data_dir) / ".daily_review.lock"


def _reviews_log_path(data_dir: Path) -> Path:
    return _daily_root(data_dir) / "daily_reviews.jsonl"


def _applied_patches_log_path(data_dir: Path) -> Path:
    return _daily_root(data_dir) / "applied_patches.jsonl"


def _golden_eval_path(data_dir: Path) -> Path:
    return _daily_root(data_dir) / "golden_extraction_eval.json"


def _is_real_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _is_real_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def _open_hub_ro(db_path: Path) -> sqlite3.Connection:
    uri = db_path.resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=15.0)
    conn.row_factory = sqlite3.Row
    with contextlib.suppress(sqlite3.Error):
        conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def _check_private_file(path: Path) -> None:
    """Avoid backing up, chmodding or appending to a redirected private file."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    except OSError as exc:
        raise ValueError("无法检查评阅文件。") from exc
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("评阅文件必须是独立的普通文件。")


def _append_jsonl_atomic(path: Path, record: dict[str, Any]) -> None:
    _ensure_private_dir(path.parent)
    _check_private_file(path)
    line = json.dumps(record, ensure_ascii=False) + "\n"
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(path), flags, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        fh.write(line)
        fh.flush()
        os.fsync(fh.fileno())


def validate_review_date(date_str: str) -> str:
    """Validate strict `YYYY-MM-DD` calendar date string (path-traversal safe)."""
    if not isinstance(date_str, str) or not _DATE_RE.match(date_str):
        raise ValueError(f"Invalid date format (expected YYYY-MM-DD): {date_str!r}")
    try:
        parsed = datetime.date.fromisoformat(date_str)
    except ValueError as exc:
        raise ValueError(f"Invalid calendar date: {date_str!r}") from exc
    return parsed.isoformat()


def _local_tz() -> datetime.tzinfo:
    return datetime.datetime.now().astimezone().tzinfo or datetime.UTC


def _day_bounds_ms(date_str: str) -> tuple[int, int]:
    d = datetime.date.fromisoformat(validate_review_date(date_str))
    tz = _local_tz()
    start_dt = datetime.datetime(d.year, d.month, d.day, 0, 0, 0, tzinfo=tz)
    end_dt = start_dt + datetime.timedelta(days=1)
    return int(start_dt.timestamp() * 1000), int(end_dt.timestamp() * 1000) - 1


def _local_today() -> datetime.date:
    return datetime.datetime.now().astimezone().date()


def _format_time_span(raw_span: str) -> str:
    text = str(raw_span or "").strip()
    if not text:
        return ""
    m = _EPOCH_SPAN_RE.match(text)
    if not m:
        return text
    try:
        start_val = int(m.group(1))
        end_val = int(m.group(2))
        if start_val > 10_000_000_000:
            start_val = start_val // 1000
        if end_val > 10_000_000_000:
            end_val = end_val // 1000
        tz = _local_tz()
        s_dt = datetime.datetime.fromtimestamp(start_val, tz=tz)
        e_dt = datetime.datetime.fromtimestamp(end_val, tz=tz)
        return f"{s_dt.strftime('%H:%M')}–{e_dt.strftime('%H:%M')}"
    except (OSError, OverflowError, ValueError):
        return text


def _discover_dream_dates(root: Path, *, limit: int = 90) -> set[str]:
    found: set[str] = set()
    dream_root = root / "dream_runs"
    if dream_root.is_dir():
        for entry in dream_root.iterdir():
            if entry.is_dir() and entry.name.startswith("daily-"):
                cand = entry.name[len("daily-") :]
                if _DATE_RE.match(cand):
                    with contextlib.suppress(ValueError):
                        found.add(validate_review_date(cand))

    db_path = root / "hub.sqlite3"
    if db_path.is_file():
        conn = _open_hub_ro(db_path)
        try:
            has_runs = (
                conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='dream_runs'"
                ).fetchone()
                is not None
            )
            if has_runs:
                for (rk,) in conn.execute(
                    "SELECT run_key FROM dream_runs WHERE run_key LIKE 'daily-%' ORDER BY started_at DESC LIMIT ?",
                    (max(1, min(limit, 90)),),
                ):
                    cand = str(rk or "")[len("daily-") :]
                    if _DATE_RE.match(cand):
                        with contextlib.suppress(ValueError):
                            found.add(validate_review_date(cand))
        except sqlite3.Error:
            pass
        finally:
            conn.close()
    return found


def resolve_default_review_date(data_dir: Path, *, dream_dates: set[str] | None = None) -> str:
    """Resolve the best default review date (latest recent dream run, else yesterday)."""
    root = Path(data_dir).expanduser()
    today = _local_today()
    yesterday = today - datetime.timedelta(days=1)
    all_dream = dream_dates if dream_dates is not None else _discover_dream_dates(root, limit=15)
    recent = [
        d
        for d in all_dream
        if yesterday - datetime.timedelta(days=1) <= datetime.date.fromisoformat(d) <= today
    ]
    if recent:
        return max(recent)
    return yesterday.isoformat()


def _safe_load_json_file(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else None
    except (OSError, ValueError):
        return None


def _valid_review_item(item: Any, key: str, date_str: str) -> bool:
    if not isinstance(item, dict) or item.get("date") != date_str or item.get("item_key") != key:
        return False
    kind, _, target_id = key.partition(":")
    if not target_id or item.get("item_kind") != kind or item.get("target_id") != target_id:
        return False
    if item.get("privacy_tier") not in ("shareable", "redacted", "local_only"):
        return False
    if kind in ("decision", "memory"):
        return item.get("verdict") in EXTRACTED_VERDICTS
    return kind in ("skipped_episode", "omitted_turn") and item.get("verdict") in RECALL_VERDICTS


def _valid_review_state(data: dict[str, Any], date_str: str) -> bool:
    """Validate persisted fields before the display fallback can discard any labels."""
    version = data.get("schema_version")
    if data.get("date") != date_str or not _is_real_int(version) or version != 1:
        return False
    items = data.get("items")
    if not isinstance(items, dict) or not all(
        _valid_review_item(item, key, date_str) for key, item in items.items()
    ):
        return False
    tags = data.get("day_tags", [])
    rating = data.get("day_rating")
    return (
        isinstance(tags, list)
        and all(isinstance(tag, str) for tag in tags)
        and isinstance(data.get("day_note", ""), str)
        and (rating is None or (_is_real_int(rating) and 1 <= rating <= 5))
    )


def _recovery_path(data_dir: Path, date_str: str) -> Path:
    return _ensure_private_dir(_daily_root(data_dir) / "recovery") / f"{date_str}.json"


def _read_review_copy(
    path: Path, date_str: str, *, for_write: bool,
) -> tuple[dict[str, Any] | None, bool]:
    _check_private_file(path)
    try:
        raw, corrupt = read_json_dict_safe(path)
    except RecursionError:
        backup_corrupt_file(path)
        return None, True
    if for_write and raw is not None and not _valid_review_state(raw, date_str):
        backup_corrupt_file(path)
        return None, True
    return raw, corrupt or (raw is None and path.exists())


def _check_review_history(data_dir: Path, date_str: str, state: dict[str, Any] | None) -> None:
    """Under the writer lock, detect rollbacks before replacing either daily copy."""
    mirror, corrupt = _read_review_copy(_recovery_path(data_dir, date_str), date_str, for_write=True)
    if corrupt or (mirror is not None and mirror != state):
        raise ValueError(f"{date_str} 的评阅文件与恢复副本不一致，已停止保存，请先核对两份记录。")
    log_path = _reviews_log_path(data_dir)
    _check_private_file(log_path)
    expected = (state or {}).get("items") or {}
    latest = {}
    # A complete-line truncation preserves the last newline. Check the latest
    # entry per item even if the two daily copies still agree.
    try:
        with log_path.open("rb") as stream:
            for line in stream:
                if not line.endswith(b"\n"):
                    raise ValueError("Truncated daily review log")
                record = json.loads(line.decode("utf-8"))
                if not isinstance(record, dict):
                    raise ValueError("Invalid daily review log entry")
                key = record.get("item_key")
                day = validate_review_date(record.get("date"))
                if not isinstance(key, str) or not _valid_review_item(record, key, day):
                    raise ValueError("Invalid daily review item")
                if day == date_str:
                    latest[key] = record
    except FileNotFoundError:
        pass
    except (OSError, ValueError, RecursionError):
        raise ValueError("无法核对评阅日志，已停止保存，请先检查 daily_reviews.jsonl。") from None
    if latest != expected:
        raise ValueError(f"{date_str} 的评阅日志与日文件不一致，请先核对并恢复备份。")


def _load_day_review_unlocked(
    data_dir: Path, date_str: str, *, for_write: bool = False
) -> dict[str, Any]:
    path = _reviews_dir(data_dir) / f"{date_str}.json"
    raw, corrupt = _read_review_copy(path, date_str, for_write=for_write)
    if for_write:
        if corrupt:
            raise ValueError(f"{date_str} 的评阅文件无法核验，已停止保存，请先检查并恢复备份。")
        _check_review_history(data_dir, date_str, raw)
    data = raw if isinstance(raw, dict) else {}
    items = data.get("items") if isinstance(data.get("items"), dict) else {}
    tags = data.get("day_tags") if isinstance(data.get("day_tags"), list) else []
    rating_raw = data.get("day_rating")
    rating = int(rating_raw) if _is_real_int(rating_raw) and 1 <= int(rating_raw) <= 5 else None
    return {
        "schema_version": 1,
        "date": date_str,
        "items": items,
        "day_rating": rating,
        "day_tags": [str(t) for t in tags if str(t).strip()],
        "day_note": str(data.get("day_note") or ""),
        "completed_at_ms": data.get("completed_at_ms"),
        "updated_at_ms": data.get("updated_at_ms"),
        "corrupt_recovered": bool(corrupt),
    }


def load_day_review(data_dir: Path, date_str: str) -> dict[str, Any]:
    valid_date = validate_review_date(date_str)
    with _IO_LOCK, exclusive_file_lock(_lock_path(data_dir)):
        return _load_day_review_unlocked(data_dir, valid_date)


def _load_day_snapshot_unlocked(data_dir: Path, date_str: str) -> dict[str, Any] | None:
    path = _snapshots_dir(data_dir) / f"{date_str}.json"
    if not path.is_file():
        return None
    raw, corrupt = read_json_dict_safe(path)
    if corrupt or not isinstance(raw, dict) or raw.get("date") != date_str:
        return None
    return raw


def _update_index_unlocked(data_dir: Path, snapshot: dict[str, Any]) -> None:
    idx_path = _index_path(data_dir)
    raw, _corrupt = read_json_dict_safe(idx_path)
    idx = raw if isinstance(raw, dict) else {}
    entries = idx.get("dates") if isinstance(idx.get("dates"), dict) else {}
    st = snapshot.get("stats") or {}
    entries[snapshot["date"]] = {
        "extracted_total": int(st.get("extracted_count") or len(snapshot.get("extracted_items") or [])),
        "recall_total": int(st.get("recall_candidates_count") or len(snapshot.get("recall_candidates") or [])),
        "has_dream_run": bool(snapshot.get("dream_run")),
        "generated_at_ms": snapshot.get("generated_at_ms"),
    }
    atomic_write_json(idx_path, {"schema_version": 1, "dates": entries})


def _extract_dream_artifacts(data_dir: Path, date_str: str) -> tuple[dict[str, Any], dict[str, Any]]:
    run_dir = Path(data_dir).expanduser() / "dream_runs" / f"daily-{date_str}"
    manifest = _safe_load_json_file(run_dir / "manifest.json") or {}
    plan = _safe_load_json_file(run_dir / "plan.json") or {}
    return manifest, plan


def _sanitize_plan_summary(plan: dict[str, Any], manifest: dict[str, Any]) -> dict[str, Any]:
    ep_plan = plan.get("episode_plan") if isinstance(plan.get("episode_plan"), list) else []
    counts = plan.get("counts") if isinstance(plan.get("counts"), dict) else {}
    if not counts and ep_plan:
        c_map: dict[str, int] = defaultdict(int)
        for row in ep_plan:
            if isinstance(row, dict):
                c_map[str(row.get("action") or "unknown")] += 1
        counts = dict(c_map)
    selected_models = plan.get("selected_models") if isinstance(plan.get("selected_models"), dict) else {}
    instructions = (
        plan.get("custom_extraction_instructions")
        if isinstance(plan.get("custom_extraction_instructions"), list)
        else []
    )
    src_dist = (
        manifest.get("source_distribution")
        if isinstance(manifest.get("source_distribution"), dict)
        else {}
    )
    return {
        "has_plan": bool(plan),
        "goal_interpretation": str(plan.get("goal_interpretation") or ""),
        "execution_strategy": str(plan.get("execution_strategy") or ""),
        "selected_models": {str(k): str(v) for k, v in selected_models.items() if str(v or "").strip()},
        "custom_extraction_instructions": [str(x) for x in instructions[:8]],
        "counts": {str(k): int(v) for k, v in counts.items() if _is_real_number(v)},
        "source_distribution": {str(k): int(v) for k, v in src_dist.items() if _is_real_number(v)},
        "triaged_noise_count": int(manifest.get("triaged_noise_count") or 0),
        "episodes_in_manifest": int(manifest.get("episodes_count") or 0),
        "brief_path": str(manifest.get("brief_path") or ""),
    }


def _build_snapshot_from_hub(
    data_dir: Path,
    date_str: str,
    *,
    max_skipped_episodes: int = 20,
    max_omitted_turns: int = 15,
) -> dict[str, Any]:
    root = Path(data_dir).expanduser()
    db_path = root / "hub.sqlite3"
    day_start_ms, day_end_ms = _day_bounds_ms(date_str)
    manifest, plan = _extract_dream_artifacts(root, date_str)
    plan_summary = _sanitize_plan_summary(plan, manifest)

    dream_run_info: dict[str, Any] | None = None
    extracted_items: list[dict[str, Any]] = []
    recall_candidates: list[dict[str, Any]] = []
    stats: dict[str, Any] = {
        "decisions_count": 0,
        "memories_count": 0,
        "extracted_count": 0,
        "auto_alert_count": 0,
        "skipped_episodes_count": 0,
        "omitted_turns_count": 0,
        "recall_candidates_count": 0,
        "avg_claim_support_rate": 1.0,
    }

    if not db_path.is_file():
        return {
            "schema_version": 1,
            "date": date_str,
            "generated_at_ms": now_ms(),
            "window_start_ms": day_start_ms,
            "window_end_ms": day_end_ms,
            "dream_run": None,
            "extraction_plan": plan_summary,
            "extracted_items": [],
            "recall_candidates": [],
            "stats": stats,
        }

    conn = _open_hub_ro(db_path)
    try:
        tables = {
            r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }

        # 1. Locate matching dream_run(s) for this date
        dream_run_rows: list[dict[str, Any]] = []
        if "dream_runs" in tables:
            rows = conn.execute(
                """SELECT * FROM dream_runs
                   WHERE run_key = ? OR (started_at >= ? AND started_at <= ?)
                   ORDER BY started_at DESC""",
                (f"daily-{date_str}", day_start_ms, day_end_ms),
            ).fetchall()
            dream_run_rows = [dict(r) for r in rows]

        if dream_run_rows:
            preferred = next(
                (r for r in dream_run_rows if r.get("status") == "succeeded"),
                dream_run_rows[0],
            )
            dream_run_info = {
                "id": preferred.get("id"),
                "run_key": preferred.get("run_key"),
                "trigger": preferred.get("trigger"),
                "runner_kind": preferred.get("runner_kind"),
                "status": preferred.get("status"),
                "model_tier": preferred.get("model_tier") or "",
                "model_used": preferred.get("model_used") or "",
                "episodes_scanned": int(preferred.get("episodes_scanned") or 0),
                "episodes_triaged_noise": int(preferred.get("episodes_triaged_noise") or 0),
                "episodes_curated": int(preferred.get("episodes_curated") or 0),
                "memories_added": int(preferred.get("memories_added") or 0),
                "decisions_added": int(preferred.get("decisions_added") or 0),
                "diffs_created": int(preferred.get("diffs_created") or 0),
                "annotations_consumed": int(preferred.get("annotations_consumed") or 0),
                "input_tokens": int(preferred.get("input_tokens") or 0),
                "output_tokens": int(preferred.get("output_tokens") or 0),
                "thinking_tokens": int(preferred.get("thinking_tokens") or 0),
                "started_at": preferred.get("started_at"),
                "finished_at": preferred.get("finished_at"),
                "summary": str(preferred.get("summary") or ""),
                "error_code": str(preferred.get("error_code") or ""),
                "error_message": str(preferred.get("error_message") or ""),
                "runs_on_date": len(dream_run_rows),
            }

        win_start = day_start_ms
        win_end = day_end_ms
        if dream_run_rows:
            for r in dream_run_rows:
                ws = r.get("started_at")
                wf = r.get("finished_at")
                if _is_real_int(ws) and ws > 0:
                    win_start = min(win_start, ws)
                if _is_real_int(wf) and wf > 0:
                    win_end = max(win_end, wf + 10_000)

        # 2. Load non-decay/non-expiry dream_diffs created in this day's window
        diff_by_key: dict[str, dict[str, Any]] = {}
        diff_target_dec_ids: set[str] = set()
        diff_target_mem_ids: set[str] = set()
        if "dream_diffs" in tables:
            diff_rows = conn.execute(
                """SELECT * FROM dream_diffs
                   WHERE created_at >= ? AND created_at <= ?
                   ORDER BY created_at DESC""",
                (win_start, win_end),
            ).fetchall()
            for dr in diff_rows:
                d = dict(dr)
                change_type = str(d.get("change_type") or "added")
                tk = str(d.get("target_kind") or "")
                tid = str(d.get("target_id") or "")
                key = f"{tk}:{tid}"
                if key not in diff_by_key:
                    diff_by_key[key] = d
                if change_type in {"added", "updated", "superseded", "procedural_promoted"}:
                    if tk == "decision" and tid:
                        diff_target_dec_ids.add(tid)
                    elif tk == "memory" and tid:
                        diff_target_mem_ids.add(tid)

        # 3. Query active shareable Decisions & Memories created/updated in this day's window
        # Privacy: exclude `local_only` L3 items so private content never leaks into golden exports or SKILL.md.
        # Lifecycle hygiene: exclude retracted/deleted/decayed legacy rows touched by Phase-4/5 sweeps.
        dec_rows_map: dict[str, dict[str, Any]] = {}
        if "decisions" in tables:
            for r in conn.execute(
                """SELECT * FROM decisions
                   WHERE COALESCE(privacy_tier, 'local_only') != 'local_only'
                     AND status != 'retracted'
                     AND (
                       (created_at >= ? AND created_at <= ?)
                       OR (updated_at >= ? AND updated_at <= ? AND status = 'active')
                     )
                   ORDER BY created_at DESC""",
                (win_start, win_end, win_start, win_end),
            ).fetchall():
                d = dict(r)
                dec_rows_map[str(d["id"])] = d
            missing_dec = sorted(diff_target_dec_ids - set(dec_rows_map))
            for start in range(0, len(missing_dec), 400):
                chunk = missing_dec[start : start + 400]
                ph = ",".join("?" for _ in chunk)
                for r in conn.execute(
                    f"""SELECT * FROM decisions
                        WHERE id IN ({ph})
                          AND COALESCE(privacy_tier, 'local_only') != 'local_only'
                          AND status != 'retracted'""",
                    chunk,
                ).fetchall():
                    d = dict(r)
                    dec_rows_map[str(d["id"])] = d

        mem_rows_map: dict[str, dict[str, Any]] = {}
        if "memories" in tables:
            mem_cols = {
                str(r[1]) for r in conn.execute("PRAGMA table_info(memories)").fetchall()
            }
            decayed_clause = "COALESCE(decayed, 0) = 0" if "decayed" in mem_cols else "1 = 1"
            for r in conn.execute(
                f"""SELECT * FROM memories
                    WHERE COALESCE(privacy_tier, 'local_only') != 'local_only'
                      AND deleted = 0
                      AND (
                        (created_at >= ? AND created_at <= ?)
                        OR (updated_at >= ? AND updated_at <= ? AND {decayed_clause})
                      )
                    ORDER BY created_at DESC""",
                (win_start, win_end, win_start, win_end),
            ).fetchall():
                m = dict(r)
                mem_rows_map[str(m["id"])] = m
            missing_mem = sorted(diff_target_mem_ids - set(mem_rows_map))
            for start in range(0, len(missing_mem), 400):
                chunk = missing_mem[start : start + 400]
                ph = ",".join("?" for _ in chunk)
                for r in conn.execute(
                    f"""SELECT * FROM memories
                        WHERE id IN ({ph})
                          AND COALESCE(privacy_tier, 'local_only') != 'local_only'
                          AND deleted = 0
                          AND {decayed_clause}""",
                    chunk,
                ).fetchall():
                    m = dict(r)
                    mem_rows_map[str(m["id"])] = m

        active_dec_pool: list[tuple[str, str]] = []
        if "decisions" in tables:
            for r in conn.execute(
                """SELECT id, statement FROM decisions
                   WHERE status = 'active'
                     AND COALESCE(privacy_tier, 'local_only') != 'local_only'
                   ORDER BY valid_at DESC LIMIT 300"""
            ).fetchall():
                active_dec_pool.append((str(r["id"]), str(r["statement"] or "")))

        # 4. Batch-load evidence IDs for day's decisions & memories
        dec_ev: dict[str, list[str]] = defaultdict(list)
        if dec_rows_map and "decision_evidence" in tables:
            ids = list(dec_rows_map)
            for start in range(0, len(ids), 400):
                chunk = ids[start : start + 400]
                ph = ",".join("?" for _ in chunk)
                for r in conn.execute(
                    f"SELECT decision_id, raw_id FROM decision_evidence WHERE decision_id IN ({ph})",
                    chunk,
                ):
                    dec_ev[str(r["decision_id"])].append(str(r["raw_id"]))

        mem_ev: dict[str, list[str]] = defaultdict(list)
        if mem_rows_map and "memory_evidence" in tables:
            ids = list(mem_rows_map)
            for start in range(0, len(ids), 400):
                chunk = ids[start : start + 400]
                ph = ",".join("?" for _ in chunk)
                for r in conn.execute(
                    f"SELECT memory_id, raw_id FROM memory_evidence WHERE memory_id IN ({ph})",
                    chunk,
                ):
                    mem_ev[str(r["memory_id"])].append(str(r["raw_id"]))

        # 5. Identify curated episodes & skipped episodes for this day (for recall checks)
        plan_by_ep: dict[str, dict[str, Any]] = {}
        for row in plan.get("episode_plan") or []:
            if isinstance(row, dict) and row.get("episode_id"):
                plan_by_ep[str(row["episode_id"])] = row
        catalog_by_ep: dict[str, dict[str, Any]] = {}
        for row in manifest.get("episode_catalog") or []:
            if isinstance(row, dict) and row.get("episode_id"):
                catalog_by_ep[str(row["episode_id"])] = row

        curated_ep_rows: list[dict[str, Any]] = []
        skipped_ep_rows_db: list[dict[str, Any]] = []
        ep_by_id: dict[str, dict[str, Any]] = {}
        if "episodes" in tables:
            referenced_ep_ids = sorted(
                {str(eid) for eid in (manifest.get("episode_ids") or []) if eid}
                | set(plan_by_ep.keys())
                | set(catalog_by_ep.keys())
            )
            for r in conn.execute(
                """SELECT * FROM episodes
                   WHERE (updated_at >= ? AND updated_at <= ?)
                      OR (t_end >= ? AND t_end <= ?)
                   ORDER BY updated_at DESC LIMIT 250""",
                (win_start, win_end, day_start_ms, day_end_ms),
            ).fetchall():
                d = dict(r)
                ep_by_id[str(d["id"])] = d
            missing_ref_eps = [eid for eid in referenced_ep_ids if eid not in ep_by_id]
            for start in range(0, len(missing_ref_eps), 400):
                chunk = missing_ref_eps[start : start + 400]
                ph = ",".join("?" for _ in chunk)
                for r in conn.execute(f"SELECT * FROM episodes WHERE id IN ({ph})", chunk).fetchall():
                    d = dict(r)
                    ep_by_id[str(d["id"])] = d

            for ep in ep_by_id.values():
                st = str(ep.get("status") or "").lower()
                if st in {"curated", "manual"}:
                    curated_ep_rows.append(ep)
                elif st in {"skipped", "noise", "triaged_noise", "low_signal"}:
                    skipped_ep_rows_db.append(ep)

        curated_ep_rows.sort(key=lambda e: int(e.get("updated_at") or e.get("t_end") or 0), reverse=True)
        curated_ep_rows = curated_ep_rows[:40]

        ep_ev: dict[str, list[str]] = defaultdict(list)
        if curated_ep_rows and "episode_events" in tables:
            ep_ids = [str(e["id"]) for e in curated_ep_rows]
            for start in range(0, len(ep_ids), 400):
                chunk = ep_ids[start : start + 400]
                ph = ",".join("?" for _ in chunk)
                for r in conn.execute(
                    f"SELECT episode_id, raw_id FROM episode_events WHERE episode_id IN ({ph})",
                    chunk,
                ):
                    ep_ev[str(r["episode_id"])].append(str(r["raw_id"]))

        # 6. Batch-load referenced raw_events + ±1 ai_chat exchange windows
        def _hydrate_raw(r: sqlite3.Row) -> dict[str, Any]:
            rd = dict(r)
            ctx_raw = rd.pop("ctx_json", None)
            ctx: dict[str, Any] = {}
            if ctx_raw:
                try:
                    parsed = json.loads(ctx_raw)
                    if isinstance(parsed, dict):
                        ctx = parsed
                except (TypeError, ValueError):
                    ctx = {}
            rd["_session_id"] = ctx.get("session_id")
            rd["_signal_hints"] = ctx.get("signal_hints") or []
            return rd

        needed_raw_ids = sorted(
            {rid for rids in dec_ev.values() for rid in rids}
            | {rid for rids in mem_ev.values() for rid in rids}
            | {rid for rids in ep_ev.values() for rid in rids}
        )
        raw_map: dict[str, dict[str, Any]] = {}
        if needed_raw_ids and "raw_events" in tables:
            for start in range(0, len(needed_raw_ids), 400):
                chunk = needed_raw_ids[start : start + 400]
                ph = ",".join("?" for _ in chunk)
                for r in conn.execute(
                    f"SELECT id, source, actor, episode_id, t_start, title, body_text, privacy_tier, "
                    f"json_extract(event_json, '$.context') AS ctx_json "
                    f"FROM raw_events WHERE deleted = 0 AND id IN ({ph})",
                    chunk,
                ):
                    rd = _hydrate_raw(r)
                    raw_map[str(rd["id"])] = rd

        ep_ordered_raws: dict[str, list[dict[str, Any]]] = defaultdict(list)
        needed_ep_ids_for_win = sorted(
            {
                str(rd["episode_id"])
                for rd in raw_map.values()
                if rd.get("episode_id")
                and rd.get("source") == "ai_chat"
                and str(rd.get("privacy_tier") or "local_only") != "local_only"
            }
        )
        if needed_ep_ids_for_win and "raw_events" in tables:
            for start in range(0, len(needed_ep_ids_for_win), 200):
                chunk = needed_ep_ids_for_win[start : start + 200]
                ph = ",".join("?" for _ in chunk)
                for r in conn.execute(
                    f"SELECT id, source, actor, episode_id, t_start, title, body_text, privacy_tier, "
                    f"json_extract(event_json, '$.context') AS ctx_json "
                    f"FROM raw_events "
                    f"WHERE deleted = 0 AND COALESCE(privacy_tier, 'local_only') != 'local_only' "
                    f"AND episode_id IN ({ph}) "
                    f"ORDER BY t_start ASC, id ASC",
                    chunk,
                ):
                    rd = _hydrate_raw(r)
                    ep_ordered_raws[str(rd["episode_id"])].append(rd)

        def _exchange_window(raw_row: dict[str, Any]) -> list[dict[str, str]]:
            ep_id = raw_row.get("episode_id")
            if not ep_id or raw_row.get("source") != "ai_chat":
                return []
            siblings = ep_ordered_raws.get(str(ep_id), [])
            sess_id = raw_row.get("_session_id")
            if sess_id:
                same = [s for s in siblings if s.get("_session_id") == sess_id]
                if any(s["id"] == raw_row["id"] for s in same):
                    siblings = same
            idx = next((i for i, s in enumerate(siblings) if s["id"] == raw_row["id"]), -1)
            if idx < 0:
                return []
            turns: list[dict[str, str]] = []
            for pos in range(max(0, idx - 1), min(len(siblings), idx + 2)):
                sib = siblings[pos]
                role = "cited" if pos == idx else ("prev_context" if pos < idx else "next_context")
                turns.append(
                    {
                        "role": role,
                        "raw_id": str(sib["id"]),
                        "actor": str(sib["actor"]),
                        "source": str(sib["source"]),
                        "quote": str(sib["body_text"] or "").replace("\n", " ").strip()[:320],
                    }
                )
            return turns

        # 7. Assemble Precision review cards (Decisions & Memories)
        def _build_extracted_card(
            *,
            item_kind: str,
            row: dict[str, Any],
            ev_ids: list[str],
        ) -> dict[str, Any]:
            target_id = str(row["id"])
            item_key = f"{item_kind}:{target_id}"
            diff = diff_by_key.get(item_key)
            proj_raw = str(row.get("project") or "").strip()
            proj_is_global = not proj_raw or proj_raw.lower() == "global"
            if item_kind == "decision":
                title = str(row.get("topic") or "")
                body = str(row.get("statement") or "")
                subkind = str(row.get("authority") or "user_confirmed")
                status = str(row.get("status") or "active")
                scope = "global" if proj_is_global else "project"
            else:
                title = str(row.get("title") or "")
                body = str(row.get("body") or "")
                subkind = str(row.get("kind") or "fact")
                status = "deleted" if row.get("deleted") else ("decayed" if row.get("decayed") else "active")
                scope = str(row.get("scope") or ("global" if proj_is_global else "project"))

            ev_texts: list[str] = []
            ev_quotes: list[dict[str, Any]] = []
            source_channels: list[str] = []
            cited_rows: list[dict[str, Any]] = []
            has_local_only = False
            for eid in ev_ids:
                r = raw_map.get(eid)
                if not r:
                    continue
                cited_rows.append(r)
                src = str(r.get("source") or "unknown")
                if src not in source_channels:
                    source_channels.append(src)
                ev_texts.append(f"{r.get('title') or ''}\n{r.get('body_text') or ''}")
                r_tier = str(r.get("privacy_tier") or "local_only")
                if r_tier == "local_only":
                    has_local_only = True
                    ev_quotes.append(
                        {
                            "raw_id": eid,
                            "actor": str(r.get("actor") or ""),
                            "source": src,
                            "t_start": r.get("t_start"),
                            "privacy_tier": "local_only",
                            "masked": True,
                            "quote": "[local_only 原文已隐藏，请在对应渠道页核对]",
                            "exchange_window": [],
                        }
                    )
                else:
                    ev_quotes.append(
                        {
                            "raw_id": eid,
                            "actor": str(r.get("actor") or ""),
                            "source": src,
                            "t_start": r.get("t_start"),
                            "privacy_tier": r_tier,
                            "masked": False,
                            "quote": str(r.get("body_text") or r.get("title") or "").replace("\n", " ").strip()[:360],
                            "exchange_window": _exchange_window(r),
                        }
                    )

            combined_norm = _norm("\n".join(ev_texts))
            claim_source = body if item_kind == "decision" else f"{title} {body}"
            claims = extract_verifiable_claims(claim_source)
            supported = [c for c in claims if _claim_supported_in_text(c, combined_norm)]
            unsupported = [c for c in claims if c not in supported]
            support_rate = round(len(supported) / len(claims), 4) if claims else 1.0

            noise_flags: list[str] = []
            if _VOLATILE_SNAPSHOT_RE.search(f"{title} {body}"):
                noise_flags.append("volatile_status_snapshot")
            if (
                len(cited_rows) == 1
                and cited_rows[0].get("source") == "ai_chat"
                and str(cited_rows[0].get("actor") or "").lower() in _HUMAN_ACTORS
                and len(str(cited_rows[0].get("body_text") or "").strip()) < 28
            ):
                noise_flags.append("isolated_short_reply")
            if item_kind == "memory":
                for dec_id, dec_stmt in active_dec_pool:
                    if _bigram_jaccard(body, dec_stmt) >= 0.42:
                        noise_flags.append(f"duplicate_of:{dec_id}")
                        break
            if not ev_ids:
                noise_flags.append("missing_evidence")

            rel_dates = list(relative_date_phrases(f"{title}\n{body}"))[:6]
            if rel_dates:
                noise_flags.append("relative_date_leak")

            return {
                "item_key": item_key,
                "item_kind": item_kind,
                "target_id": target_id,
                "diff_id": str(diff["id"]) if diff else None,
                "diff_status": str(diff.get("status") or "") if diff else "",
                "change_type": str(diff.get("change_type") or "added") if diff else "added",
                "title": title,
                "body": body,
                "project": None if proj_is_global else proj_raw,
                "scope": scope,
                "subkind": subkind,
                "status": status,
                "curated_by": str(row.get("curated_by") or ""),
                "created_at": row.get("created_at"),
                "updated_at": row.get("updated_at"),
                "privacy_tier": str(row.get("privacy_tier") or "local_only"),
                "has_local_only_evidence": has_local_only,
                "source_channels": source_channels,
                "evidence_ids": ev_ids,
                "evidence_quotes": ev_quotes,
                "claim_support_rate": support_rate,
                "extracted_claims": claims,
                "unsupported_claims": unsupported,
                "noise_flags": noise_flags,
                "relative_date_flags": rel_dates,
                "has_auto_alert": bool(unsupported or noise_flags),
                "existing_diff_annotation": str(diff.get("user_annotation") or "") if diff else "",
            }

        for d in sorted(dec_rows_map.values(), key=lambda x: int(x.get("created_at") or 0), reverse=True):
            extracted_items.append(
                _build_extracted_card(item_kind="decision", row=d, ev_ids=dec_ev.get(str(d["id"]), []))
            )
        for m in sorted(mem_rows_map.values(), key=lambda x: int(x.get("created_at") or 0), reverse=True):
            extracted_items.append(
                _build_extracted_card(item_kind="memory", row=m, ev_ids=mem_ev.get(str(m["id"]), []))
            )

        extracted_items.sort(
            key=lambda x: (
                0 if x["has_auto_alert"] else 1,
                0 if x["item_kind"] == "decision" else 1,
                -(int(x.get("created_at") or 0)),
            )
        )

        # 8. Assemble Recall Audit candidates: (A) Planner/Triage skipped episodes
        seen_skip_ep: set[str] = set()
        skipped_cards: list[dict[str, Any]] = []

        def _append_skipped_ep(
            ep_id: str,
            *,
            source: str,
            project: str | None,
            reason: str,
            focus_lens: str,
            preview: str,
            samples_count: int,
            chars: int,
            time_span: str,
            origin_tag: str,
        ) -> None:
            if not ep_id or ep_id in seen_skip_ep:
                return
            ep_row = ep_by_id.get(ep_id)
            if ep_row is not None and str(ep_row.get("privacy_tier") or "local_only") == "local_only":
                return
            if ep_row is None and origin_tag != "planner_skip_noise":
                return
            seen_skip_ep.add(ep_id)
            eff_source = source or (str(ep_row.get("primary_source") or "") if ep_row else "unknown")
            skipped_cards.append(
                {
                    "item_key": f"skipped_episode:{ep_id}",
                    "item_kind": "skipped_episode",
                    "target_id": ep_id,
                    "episode_id": ep_id,
                    "source": eff_source,
                    "source_channels": [eff_source],
                    "project": project if project is not None else (ep_row.get("project") if ep_row else None),
                    "title": (
                        str(ep_row.get("title") or "").strip()
                        if ep_row and ep_row.get("title")
                        else f"被跳过片段 ({eff_source})"
                    ),
                    "reason": reason or "低信号自动跳过",
                    "focus_lens": focus_lens,
                    "preview": preview[:480],
                    "samples_count": samples_count,
                    "chars": chars,
                    "time_span": _format_time_span(time_span),
                    "origin_tag": origin_tag,
                    "privacy_tier": str(ep_row.get("privacy_tier") or "shareable") if ep_row else "shareable",
                    "exchange_window": [],
                }
            )

        for ep_id, p_row in plan_by_ep.items():
            if str(p_row.get("action") or "") != "skip_noise":
                continue
            cat = catalog_by_ep.get(ep_id, {})
            ep_row = ep_by_id.get(ep_id)
            preview = str(cat.get("preview") or (ep_row.get("summary") if ep_row else "") or "")
            _append_skipped_ep(
                ep_id,
                source=str(cat.get("source") or (ep_row.get("primary_source") if ep_row else "") or "unknown"),
                project=cat.get("project") if "project" in cat else (ep_row.get("project") if ep_row else None),
                reason=str(p_row.get("reason") or "Planner 判定为 skip_noise"),
                focus_lens=str(p_row.get("focus_lens") or ""),
                preview=preview,
                samples_count=int(cat.get("samples_count") or 0),
                chars=int(cat.get("chars") or len(preview)),
                time_span=str(cat.get("time_span") or ""),
                origin_tag="planner_skip_noise",
            )

        for ep in skipped_ep_rows_db:
            ep_id = str(ep["id"])
            preview = str(ep.get("summary") or ep.get("overview") or ep.get("title") or "")
            _append_skipped_ep(
                ep_id,
                source=str(ep.get("primary_source") or "unknown"),
                project=ep.get("project"),
                reason=f"状态={ep.get('status')}（{ep.get('boundary_reason') or '阶段一噪音分流'}）",
                focus_lens="",
                preview=preview,
                samples_count=0,
                chars=len(preview),
                time_span="",
                origin_tag="db_triaged_noise",
            )

        skipped_cards.sort(key=lambda c: (int(c.get("samples_count") or 0), int(c.get("chars") or 0)), reverse=True)
        skipped_cards = skipped_cards[:max_skipped_episodes]

        # 9. Assemble Recall Audit candidates: (B) High-signal omitted user turns from today's curated episodes
        cited_in_day_l3 = {eid for it in extracted_items for eid in it.get("evidence_ids") or []}
        l3_text_by_proj: dict[str, str] = defaultdict(str)
        for it in extracted_items:
            l3_text_by_proj[str(it.get("project") or "")] += f"\n{it['title']} {it['body']}"

        omitted_cards: list[dict[str, Any]] = []
        seen_omitted_raw: set[str] = set()
        for ep in curated_ep_rows:
            if str(ep.get("privacy_tier") or "local_only") == "local_only":
                continue
            ep_id = str(ep["id"])
            ep_bundle_norm = _norm(
                f"{ep.get('title') or ''}\n{ep.get('summary') or ''}\n{ep.get('overview') or ''}\n"
                + l3_text_by_proj.get(str(ep.get("project") or ""), "")
            )
            for eid in ep_ev.get(ep_id, []):
                if eid in seen_omitted_raw or eid in cited_in_day_l3:
                    continue
                r = raw_map.get(eid)
                if not r or str(r.get("privacy_tier") or "local_only") == "local_only":
                    continue
                if str(r.get("actor") or "").lower() not in _HUMAN_ACTORS:
                    continue
                body_str = str(r.get("body_text") or "").strip()
                hints = [str(h) for h in (r.get("_signal_hints") or [])]
                has_strong_hint = bool(set(hints) & {"user_correction", "user_decision"})
                if not has_strong_hint and len(body_str) < 35:
                    continue
                turn_claims = extract_verifiable_claims(body_str)
                if turn_claims and any(_claim_supported_in_text(c, ep_bundle_norm) for c in turn_claims):
                    continue
                seen_omitted_raw.add(eid)
                omitted_cards.append(
                    {
                        "item_key": f"omitted_turn:{eid}",
                        "item_kind": "omitted_turn",
                        "target_id": eid,
                        "episode_id": ep_id,
                        "source": str(r.get("source") or "unknown"),
                        "source_channels": [str(r.get("source") or "unknown")],
                        "project": ep.get("project"),
                        "title": str(ep.get("title") or "未被引用的用户高信号原话"),
                        "reason": (
                            f"含高信号标记 ({', '.join(hints)}) 但未被当日 L3 引用"
                            if hints
                            else "较长用户表达未被当日任何决策/记忆引用"
                        ),
                        "focus_lens": "",
                        "preview": body_str.replace("\n", " ")[:420],
                        "hints": hints,
                        "chars": len(body_str),
                        "samples_count": 1,
                        "time_span": "",
                        "origin_tag": "omitted_high_signal_turn",
                        "privacy_tier": str(r.get("privacy_tier") or "shareable"),
                        "exchange_window": _exchange_window(r),
                        "_priority": (1 if has_strong_hint else 0, min(len(body_str), 600)),
                    }
                )

        omitted_cards.sort(key=lambda c: c.pop("_priority", (0, 0)), reverse=True)
        omitted_cards = omitted_cards[:max_omitted_turns]
        recall_candidates = [*skipped_cards, *omitted_cards]

        dec_count = sum(1 for it in extracted_items if it["item_kind"] == "decision")
        mem_count = sum(1 for it in extracted_items if it["item_kind"] == "memory")
        alert_count = sum(1 for it in extracted_items if it["has_auto_alert"])
        avg_support = (
            round(sum(it["claim_support_rate"] for it in extracted_items) / len(extracted_items), 4)
            if extracted_items
            else 1.0
        )
        stats = {
            "decisions_count": dec_count,
            "memories_count": mem_count,
            "extracted_count": len(extracted_items),
            "auto_alert_count": alert_count,
            "skipped_episodes_count": len(skipped_cards),
            "omitted_turns_count": len(omitted_cards),
            "recall_candidates_count": len(recall_candidates),
            "avg_claim_support_rate": avg_support,
        }
    finally:
        conn.close()

    return {
        "schema_version": 1,
        "date": date_str,
        "generated_at_ms": now_ms(),
        "window_start_ms": day_start_ms,
        "window_end_ms": day_end_ms,
        "dream_run": dream_run_info,
        "extraction_plan": plan_summary,
        "extracted_items": extracted_items,
        "recall_candidates": recall_candidates,
        "stats": stats,
    }


def prepare_daily_review_snapshot(
    data_dir: Path,
    *,
    date: str | None = None,
    force_refresh: bool = False,
    persist: bool = True,
) -> dict[str, Any]:
    """Build or load the daily review snapshot (SQLite build runs outside the file lock)."""
    target_date = validate_review_date(date) if date else resolve_default_review_date(data_dir)
    if not force_refresh:
        with _IO_LOCK, exclusive_file_lock(_lock_path(data_dir)):
            cached = _load_day_snapshot_unlocked(data_dir, target_date)
            if cached is not None:
                return cached

    snapshot = _build_snapshot_from_hub(data_dir, target_date)
    if persist:
        snap_path = _snapshots_dir(data_dir) / f"{target_date}.json"
        with _IO_LOCK, exclusive_file_lock(_lock_path(data_dir)):
            atomic_write_json(snap_path, snapshot)
            _update_index_unlocked(data_dir, snapshot)
    return snapshot


def _compute_progress(snapshot: dict[str, Any], reviews_map: dict[str, Any]) -> dict[str, Any]:
    ext_items = snapshot.get("extracted_items") or []
    rec_items = snapshot.get("recall_candidates") or []
    ext_reviewed = 0
    ext_accurate = 0
    for item in ext_items:
        rev = reviews_map.get(item.get("item_key"))
        if rev and rev.get("verdict") in EXTRACTED_VERDICTS:
            ext_reviewed += 1
            if rev.get("verdict") == "accurate":
                ext_accurate += 1
    rec_reviewed = 0
    rec_missed = 0
    for item in rec_items:
        rev = reviews_map.get(item.get("item_key"))
        if rev and rev.get("verdict") in RECALL_VERDICTS:
            rec_reviewed += 1
            if rev.get("verdict") == "must_capture":
                rec_missed += 1

    total_items = len(ext_items) + len(rec_items)
    total_reviewed = ext_reviewed + rec_reviewed
    return {
        "extracted_total": len(ext_items),
        "extracted_reviewed": ext_reviewed,
        "extracted_accurate": ext_accurate,
        "precision_rate": round(ext_accurate / ext_reviewed, 4) if ext_reviewed else None,
        "recall_total": len(rec_items),
        "recall_reviewed": rec_reviewed,
        "recall_missed": rec_missed,
        "recall_miss_rate": round(rec_missed / rec_reviewed, 4) if rec_reviewed else None,
        "total_items": total_items,
        "total_reviewed": total_reviewed,
        "completion_rate": round(total_reviewed / total_items, 4) if total_items else 0.0,
    }


def _assemble_payload(snapshot: dict[str, Any], review_state: dict[str, Any]) -> dict[str, Any]:
    reviews_map: dict[str, Any] = review_state.get("items") or {}
    extracted = []
    for raw_item in snapshot.get("extracted_items") or []:
        item = dict(raw_item)
        item["review"] = reviews_map.get(item["item_key"])
        extracted.append(item)

    recall = []
    for raw_item in snapshot.get("recall_candidates") or []:
        item = dict(raw_item)
        item["review"] = reviews_map.get(item["item_key"])
        recall.append(item)

    return {
        "date": snapshot["date"],
        "generated_at_ms": snapshot.get("generated_at_ms"),
        "dream_run": snapshot.get("dream_run"),
        "extraction_plan": snapshot.get("extraction_plan"),
        "stats": snapshot.get("stats"),
        "extracted_items": extracted,
        "recall_candidates": recall,
        "day_review": {
            "day_rating": review_state.get("day_rating"),
            "day_tags": review_state.get("day_tags") or [],
            "day_note": review_state.get("day_note") or "",
            "completed_at_ms": review_state.get("completed_at_ms"),
            "updated_at_ms": review_state.get("updated_at_ms"),
            "corrupt_recovered": bool(review_state.get("corrupt_recovered")),
        },
        "progress": _compute_progress(snapshot, reviews_map),
        "verdict_meta": VERDICT_META,
        "day_tag_options": list(DAY_TAG_OPTIONS),
    }


def get_daily_review_payload(
    data_dir: Path,
    *,
    date: str | None = None,
    refresh: bool = False,
    persist_snapshot: bool = True,
) -> dict[str, Any]:
    """Return merged snapshot + review state + live completion counters for UI & CLI."""
    snapshot = prepare_daily_review_snapshot(
        data_dir,
        date=date,
        force_refresh=refresh,
        persist=persist_snapshot,
    )
    review_state = load_day_review(data_dir, snapshot["date"])
    return _assemble_payload(snapshot, review_state)


def list_available_review_dates(data_dir: Path, *, limit: int = 30) -> tuple[list[dict[str, Any]], str]:
    """List recent dates using lightweight index + review metadata (zero N+1 full snapshot parsing)."""
    root = Path(data_dir).expanduser()
    capped = max(1, min(limit, 90))
    dream_dates = _discover_dream_dates(root, limit=capped)
    default_date = resolve_default_review_date(root, dream_dates=dream_dates)

    snap_dates: set[str] = set()
    for p in _snapshots_dir(root).glob("*.json"):
        if _DATE_RE.match(p.stem):
            with contextlib.suppress(ValueError):
                snap_dates.add(validate_review_date(p.stem))

    rev_dates: set[str] = set()
    for p in _reviews_dir(root).glob("*.json"):
        if _DATE_RE.match(p.stem):
            with contextlib.suppress(ValueError):
                rev_dates.add(validate_review_date(p.stem))

    all_dates = sorted({default_date, *dream_dates, *snap_dates, *rev_dates}, reverse=True)[:capped]

    with _IO_LOCK, exclusive_file_lock(_lock_path(root)):
        idx_raw, _corrupt = read_json_dict_safe(_index_path(root))
        idx_dates = idx_raw.get("dates") if isinstance(idx_raw, dict) and isinstance(idx_raw.get("dates"), dict) else {}
        out: list[dict[str, Any]] = []
        for d in all_dates:
            meta = idx_dates.get(d) if isinstance(idx_dates.get(d), dict) else {}
            rev = _load_day_review_unlocked(root, d) if d in rev_dates else None
            rev_items = (rev.get("items") or {}) if rev else {}
            out.append(
                {
                    "date": d,
                    "has_snapshot": d in snap_dates,
                    "has_dream_run": (d in dream_dates) or bool(meta.get("has_dream_run")),
                    "reviewed_count": len(rev_items),
                    "extracted_total": meta.get("extracted_total"),
                    "recall_total": meta.get("recall_total"),
                    "day_rating": rev.get("day_rating") if rev else None,
                    "completed": bool(rev.get("completed_at_ms")) if rev else False,
                }
            )
    return out, default_date


def save_item_review(
    data_dir: Path,
    store: HubStore,
    *,
    date: str,
    item_kind: str,
    target_id: str,
    verdict: str,
    note: str = "",
    ideal_rewrite: str = "",
    quality_score: int | None = None,
    expected_kind: str | None = None,
    sync_live: str = "none",
) -> dict[str, Any]:
    """Persist an item evaluation atomically, dual-write to adjudications, and optionally sync live Hub."""
    valid_date = validate_review_date(date)
    kind = (item_kind or "").strip()
    if kind not in {"decision", "memory", "skipped_episode", "omitted_turn"}:
        raise ValueError(f"Unsupported item_kind: {item_kind!r}")
    tid = (target_id or "").strip()
    if not tid:
        raise ValueError("target_id must not be empty")
    v = (verdict or "").strip()
    if kind in {"decision", "memory"} and v not in EXTRACTED_VERDICTS:
        raise ValueError(f"Verdict {v!r} is not valid for {kind}")
    if kind in {"skipped_episode", "omitted_turn"} and v not in RECALL_VERDICTS:
        raise ValueError(f"Verdict {v!r} is not valid for {kind}")
    if quality_score is not None and (not _is_real_int(quality_score) or not (1 <= int(quality_score) <= 5)):
        raise ValueError("quality_score must be an integer between 1 and 5")
    sync_mode = (sync_live or "none").strip().lower()
    if sync_mode not in {"none", "annotate", "revert"}:
        raise ValueError(f"Invalid sync_live mode: {sync_live!r}")
    if sync_mode != "none" and kind not in {"decision", "memory"}:
        raise ValueError("sync_live is only supported for extracted decisions and memories")

    adj_path = Path(data_dir).expanduser() / "eval" / "human_adjudications.jsonl"
    _check_private_file(adj_path)
    # Reject an unsafe ledger before touching the live Hub. Reload under the
    # write lock below so intervening edits to the same day survive.
    if sync_mode != "none":
        with _IO_LOCK, exclusive_file_lock(_lock_path(data_dir)):
            _load_day_review_unlocked(data_dir, valid_date, for_write=True)

    item_key = f"{kind}:{tid}"
    snapshot = prepare_daily_review_snapshot(data_dir, date=valid_date, force_refresh=False, persist=True)
    snap_item = next(
        (
            x
            for x in (
                *(snapshot.get("extracted_items") or []),
                *(snapshot.get("recall_candidates") or []),
            )
            if x.get("item_key") == item_key
        ),
        None,
    )

    live_result: dict[str, Any] = {"mode": sync_mode, "applied": False, "detail": ""}
    new_item_status: str | None = None
    new_diff_status: str | None = None
    new_diff_annotation: str | None = None

    if sync_mode == "annotate":
        diff_id = snap_item.get("diff_id") if snap_item else None
        ann_text = (note or ideal_rewrite or f"[{VERDICT_META[v]['label']}] 每日评阅标记").strip()
        if not diff_id:
            live_result = {
                "mode": "annotate",
                "applied": False,
                "detail": "该条目未关联 dream_diff，仅保存评阅记录（未修改线上批注）",
            }
        else:
            try:
                store.annotate_dream_diff(str(diff_id), ann_text[:1000])
                new_diff_status = "annotated"
                new_diff_annotation = ann_text[:1000]
                live_result = {
                    "mode": "annotate",
                    "applied": True,
                    "detail": f"已写入每日整理批注 ({diff_id})，下一晚整理将吸收",
                }
            except HubStoreError as exc:
                live_result = {"mode": "annotate", "applied": False, "detail": str(exc)}
    elif sync_mode == "revert":
        diff_id = snap_item.get("diff_id") if snap_item else None
        try:
            if diff_id:
                res = store.revert_dream_diff(str(diff_id))
                new_diff_status = "reverted"
                new_item_status = "retracted" if kind == "decision" else "deleted"
                live_result = {
                    "mode": "revert",
                    "applied": True,
                    "detail": f"已撤销线上记忆 ({res.get('action_taken', 'reverted')})",
                }
            elif kind == "decision":
                store.retract_decision(
                    tid,
                    reason=(note or f"daily-review:{v}")[:300],
                    author="owner",
                )
                new_item_status = "retracted"
                live_result = {"mode": "revert", "applied": True, "detail": "已在线上撤回该 Decision"}
            else:
                store.delete_memory(tid, sync_md=True)
                new_item_status = "deleted"
                live_result = {"mode": "revert", "applied": True, "detail": "已在线上软删除该 Memory"}
        except HubStoreError as exc:
            live_result = {"mode": "revert", "applied": False, "detail": str(exc)}

    ts = now_ms()
    dream_run = snapshot.get("dream_run") or {}
    plan = snapshot.get("extraction_plan") or {}
    privacy_tier = str(snap_item.get("privacy_tier") or "shareable") if snap_item else "local_only"
    has_local_only_ev = bool(snap_item.get("has_local_only_evidence")) if snap_item else False
    record: dict[str, Any] = {
        "date": valid_date,
        "item_key": item_key,
        "item_kind": kind,
        "target_id": tid,
        "verdict": v,
        "note": (note or "").strip()[:1000],
        "ideal_rewrite": (ideal_rewrite or "").strip()[:1000],
        "quality_score": int(quality_score) if quality_score is not None else None,
        "expected_kind": (expected_kind or "").strip() or None,
        "live_action": live_result,
        "privacy_tier": privacy_tier,
        "has_local_only_evidence": has_local_only_ev,
        "project": snap_item.get("project") if snap_item else None,
        "source_channels": list(snap_item.get("source_channels") or []) if snap_item else [],
        "title": str(snap_item.get("title") or "")[:200] if snap_item else "",
        "body_excerpt": str(snap_item.get("body") or snap_item.get("preview") or "")[:420] if snap_item else "",
        "evidence_ids": list(snap_item.get("evidence_ids") or []) if snap_item else [],
        "noise_flags": list(snap_item.get("noise_flags") or []) if snap_item else [],
        "unsupported_claims": list(snap_item.get("unsupported_claims") or []) if snap_item else [],
        "model_used": str(dream_run.get("model_used") or ""),
        "execution_strategy": str(plan.get("execution_strategy") or ""),
        "recorded_at_ms": ts,
    }

    with _IO_LOCK, exclusive_file_lock(_lock_path(data_dir)):
        day_state = _load_day_review_unlocked(data_dir, valid_date, for_write=True)
        day_state["items"][item_key] = record
        day_state["updated_at_ms"] = ts
        atomic_write_json(_reviews_dir(data_dir) / f"{valid_date}.json", day_state)
        _append_jsonl_atomic(_reviews_log_path(data_dir), record)
        atomic_write_json(_recovery_path(data_dir, valid_date), day_state)

        # Keep cached snapshot item status in sync after live revert/annotate
        if live_result["applied"] and snap_item is not None:
            latest_snap = _load_day_snapshot_unlocked(data_dir, valid_date) or snapshot
            for it in latest_snap.get("extracted_items") or []:
                if it.get("item_key") == item_key:
                    if new_item_status:
                        it["status"] = new_item_status
                    if new_diff_status:
                        it["diff_status"] = new_diff_status
                    if new_diff_annotation is not None:
                        it["existing_diff_annotation"] = new_diff_annotation
                    break
            atomic_write_json(_snapshots_dir(data_dir) / f"{valid_date}.json", latest_snap)
            snapshot = latest_snap

        # Dual-write backward-compatible record into human_adjudications.jsonl
        adj_kind = "episode" if kind == "skipped_episode" else kind
        _append_jsonl_atomic(
            adj_path,
            {
                "target_kind": adj_kind,
                "target_id": tid,
                "verdict": v,
                "note": record["note"],
                "project": record["project"],
                "snapshot_summary": record["title"] or record["body_excerpt"][:120],
                "source": "daily_review",
                "review_date": valid_date,
                "recorded_at_ms": ts,
            },
        )
        progress = _compute_progress(snapshot, day_state["items"])

    return {
        "saved": record,
        "live_action": live_result,
        "item_status": new_item_status,
        "diff_status": new_diff_status,
        "progress": progress,
    }


def save_day_summary(
    data_dir: Path,
    *,
    date: str,
    day_rating: int | None = None,
    day_tags: list[str] | None = None,
    day_note: str = "",
    mark_completed: bool = False,
) -> dict[str, Any]:
    """Persist daily reflection score, tags, notes, and optional completion timestamp."""
    valid_date = validate_review_date(date)
    if day_rating is not None and (not _is_real_int(day_rating) or not (1 <= int(day_rating) <= 5)):
        raise ValueError("day_rating must be an integer between 1 and 5")
    allowed_tags = {t["id"] for t in DAY_TAG_OPTIONS}
    clean_tags = [str(t).strip() for t in (day_tags or []) if str(t).strip() in allowed_tags]
    ts = now_ms()
    with _IO_LOCK, exclusive_file_lock(_lock_path(data_dir)):
        state = _load_day_review_unlocked(data_dir, valid_date, for_write=True)
        if day_rating is not None:
            state["day_rating"] = int(day_rating)
        if day_tags is not None:
            state["day_tags"] = clean_tags
        state["day_note"] = (day_note or "").strip()[:2000]
        if mark_completed:
            state["completed_at_ms"] = ts
        state["updated_at_ms"] = ts
        atomic_write_json(_reviews_dir(data_dir) / f"{valid_date}.json", state)
        atomic_write_json(_recovery_path(data_dir, valid_date), state)
        return state


def _iter_review_states(data_dir: Path, *, days: int = 30) -> list[dict[str, Any]]:
    reviews_folder = _reviews_dir(data_dir)
    cutoff: datetime.date | None = None
    if days > 0:
        cutoff = _local_today() - datetime.timedelta(days=days - 1)
    rows: list[dict[str, Any]] = []
    with _IO_LOCK, exclusive_file_lock(_lock_path(data_dir)):
        for path in sorted(reviews_folder.glob("*.json")):
            if not _DATE_RE.match(path.stem):
                continue
            try:
                d = datetime.date.fromisoformat(path.stem)
            except ValueError:
                continue
            if cutoff is not None and d < cutoff:
                continue
            rows.append(_load_day_review_unlocked(data_dir, path.stem))
    rows.sort(key=lambda r: r["date"])
    return rows


def _is_shareable_review_record(rec: dict[str, Any]) -> bool:
    return str(rec.get("privacy_tier") or "shareable") != "local_only"


def compute_review_analytics(data_dir: Path, *, days: int = 30) -> dict[str, Any]:
    """Compute rolling Precision, Recall-miss, failure-mode, source, and model analytics."""
    states = _iter_review_states(data_dir, days=days)
    verdict_counts: dict[str, int] = {v: 0 for v in (*EXTRACTED_VERDICTS, *RECALL_VERDICTS)}
    day_tag_counts: dict[str, int] = defaultdict(int)
    by_source: dict[str, dict[str, int]] = defaultdict(
        lambda: {"extracted": 0, "accurate": 0, "bad": 0, "recall_checked": 0, "recall_missed": 0}
    )
    by_model: dict[str, dict[str, int]] = defaultdict(
        lambda: {"extracted": 0, "accurate": 0, "bad": 0, "recall_checked": 0, "recall_missed": 0}
    )
    failure_examples: dict[str, list[dict[str, Any]]] = defaultdict(list)
    daily_trend: list[dict[str, Any]] = []
    ratings: list[int] = []

    total_ext = 0
    total_acc = 0
    total_rec = 0
    total_miss = 0

    for st in states:
        d = st["date"]
        items = list((st.get("items") or {}).values())
        if st.get("day_rating") is not None:
            ratings.append(int(st["day_rating"]))
        for tag in st.get("day_tags") or []:
            day_tag_counts[tag] += 1

        d_ext = 0
        d_acc = 0
        d_rec = 0
        d_miss = 0

        for rec in items:
            if not isinstance(rec, dict):
                continue
            v = str(rec.get("verdict") or "")
            if v not in ALL_REVIEW_VERDICTS:
                continue
            verdict_counts[v] = verdict_counts.get(v, 0) + 1
            sources = [str(s) for s in (rec.get("source_channels") or []) if str(s).strip()] or ["unknown"]
            model_key = str(rec.get("model_used") or "unknown") or "unknown"

            if v in EXTRACTED_VERDICTS:
                d_ext += 1
                total_ext += 1
                is_acc = v == "accurate"
                if is_acc:
                    d_acc += 1
                    total_acc += 1
                for src in sources:
                    by_source[src]["extracted"] += 1
                    if is_acc:
                        by_source[src]["accurate"] += 1
                    else:
                        by_source[src]["bad"] += 1
                by_model[model_key]["extracted"] += 1
                if is_acc:
                    by_model[model_key]["accurate"] += 1
                else:
                    by_model[model_key]["bad"] += 1
            elif v in RECALL_VERDICTS:
                d_rec += 1
                total_rec += 1
                is_miss = v == "must_capture"
                if is_miss:
                    d_miss += 1
                    total_miss += 1
                for src in sources:
                    by_source[src]["recall_checked"] += 1
                    if is_miss:
                        by_source[src]["recall_missed"] += 1
                by_model[model_key]["recall_checked"] += 1
                if is_miss:
                    by_model[model_key]["recall_missed"] += 1

        if d_ext or d_rec or st.get("day_rating") is not None:
            daily_trend.append(
                {
                    "date": d,
                    "extracted_reviewed": d_ext,
                    "precision_rate": round(d_acc / d_ext, 4) if d_ext else None,
                    "recall_reviewed": d_rec,
                    "recall_miss_rate": round(d_miss / d_rec, 4) if d_rec else None,
                    "day_rating": st.get("day_rating"),
                    "completed": bool(st.get("completed_at_ms")),
                }
            )

    # Collect most recent shareable failure examples first (newest dates first)
    for st in reversed(states):
        d = st["date"]
        recs = sorted(
            (r for r in (st.get("items") or {}).values() if isinstance(r, dict)),
            key=lambda r: int(r.get("recorded_at_ms") or 0),
            reverse=True,
        )
        for rec in recs:
            if not _is_shareable_review_record(rec):
                continue
            v = str(rec.get("verdict") or "")
            if v in {"accurate", "safe_to_skip"} or v not in ALL_REVIEW_VERDICTS:
                continue
            if len(failure_examples[v]) >= 8:
                continue
            sources = [str(s) for s in (rec.get("source_channels") or []) if str(s).strip()] or ["unknown"]
            failure_examples[v].append(
                {
                    "date": d,
                    "item_key": rec.get("item_key"),
                    "title": rec.get("title") or "",
                    "project": rec.get("project"),
                    "sources": sources,
                    "note": rec.get("note") or "",
                    "ideal_rewrite": rec.get("ideal_rewrite") or "",
                }
            )

    def _rate(num: int, den: int) -> float | None:
        return round(num / den, 4) if den > 0 else None

    source_rows = []
    for src, c in sorted(by_source.items(), key=lambda kv: kv[1]["extracted"] + kv[1]["recall_checked"], reverse=True):
        source_rows.append(
            {
                "source": src,
                **c,
                "precision_rate": _rate(c["accurate"], c["extracted"]),
                "recall_miss_rate": _rate(c["recall_missed"], c["recall_checked"]),
            }
        )

    model_rows = []
    for mdl, c in sorted(by_model.items(), key=lambda kv: kv[1]["extracted"] + kv[1]["recall_checked"], reverse=True):
        model_rows.append(
            {
                "model": mdl,
                **c,
                "precision_rate": _rate(c["accurate"], c["extracted"]),
                "recall_miss_rate": _rate(c["recall_missed"], c["recall_checked"]),
            }
        )

    failure_ranking = []
    for v in (
        "noise",
        "over_extrapolated",
        "must_capture",
        "wrong_scope",
        "incomplete_citation",
        "wrong_supersession",
        "stale",
    ):
        cnt = verdict_counts.get(v, 0)
        if cnt > 0:
            den = total_rec if v == "must_capture" else total_ext
            failure_ranking.append(
                {
                    "verdict": v,
                    "label": VERDICT_META[v]["label"],
                    "count": cnt,
                    "rate": _rate(cnt, den),
                    "examples": failure_examples.get(v, [])[:5],
                }
            )
    failure_ranking.sort(key=lambda r: r["count"], reverse=True)

    return {
        "days": days,
        "days_reviewed": len(daily_trend),
        "total_extracted_reviewed": total_ext,
        "total_recall_reviewed": total_rec,
        "total_reviewed": total_ext + total_rec,
        "precision_rate": _rate(total_acc, total_ext),
        "noise_rate": _rate(verdict_counts["noise"], total_ext),
        "over_extrapolated_rate": _rate(verdict_counts["over_extrapolated"], total_ext),
        "incomplete_citation_rate": _rate(verdict_counts["incomplete_citation"], total_ext),
        "wrong_scope_rate": _rate(verdict_counts["wrong_scope"], total_ext),
        "wrong_supersession_rate": _rate(verdict_counts["wrong_supersession"], total_ext),
        "stale_rate": _rate(verdict_counts["stale"], total_ext),
        "recall_miss_rate": _rate(total_miss, total_rec),
        "avg_day_rating": round(sum(ratings) / len(ratings), 2) if ratings else None,
        "verdict_counts": verdict_counts,
        "day_tag_counts": dict(day_tag_counts),
        "failure_ranking": failure_ranking,
        "source_breakdown": source_rows,
        "model_breakdown": model_rows,
        "daily_trend": daily_trend,
    }


def export_golden_extraction_dataset(
    data_dir: Path,
    *,
    days: int = 30,
    write_file: bool = True,
) -> dict[str, Any]:
    """Export shareable human-rated daily reviews into a structured Personal Golden Extraction Eval Set."""
    root = Path(data_dir).expanduser()
    states = _iter_review_states(root, days=days)
    positives: list[dict[str, Any]] = []
    negative_traps: list[dict[str, Any]] = []
    recall_targets: list[dict[str, Any]] = []
    brief_refs: dict[str, str] = {}

    for st in states:
        d = st["date"]
        brief_path = root / "dream_runs" / f"daily-{d}" / "brief.md"
        if brief_path.is_file():
            brief_refs[d] = str(brief_path)
        for rec in (st.get("items") or {}).values():
            if not isinstance(rec, dict) or not _is_shareable_review_record(rec):
                continue
            v = str(rec.get("verdict") or "")
            base = {
                "date": d,
                "item_key": rec.get("item_key"),
                "item_kind": rec.get("item_kind"),
                "target_id": rec.get("target_id"),
                "project": rec.get("project"),
                "source_channels": rec.get("source_channels") or [],
                "title": rec.get("title") or "",
                "body_excerpt": rec.get("body_excerpt") or "",
                "evidence_ids": rec.get("evidence_ids") or [],
                "model_used": rec.get("model_used") or "",
                "note": rec.get("note") or "",
                "recorded_at_ms": rec.get("recorded_at_ms"),
            }
            if v == "accurate":
                positives.append({**base, "expected_action": "keep", "quality_score": rec.get("quality_score")})
            elif v in EXTRACTED_VERDICTS:
                negative_traps.append(
                    {
                        **base,
                        "failure_mode": v,
                        "expected_action": "suppress_or_fix",
                        "ideal_rewrite": rec.get("ideal_rewrite") or "",
                        "auto_noise_flags": rec.get("noise_flags") or [],
                        "auto_unsupported_claims": rec.get("unsupported_claims") or [],
                    }
                )
            elif v == "must_capture":
                recall_targets.append(
                    {
                        **base,
                        "expected_action": "must_capture",
                        "expected_kind": rec.get("expected_kind") or "memory",
                    }
                )

    dataset = {
        "schema_version": 1,
        "exported_at_ms": now_ms(),
        "window_days": days,
        "counts": {
            "positive_extractions": len(positives),
            "negative_traps": len(negative_traps),
            "recall_targets": len(recall_targets),
        },
        "brief_references": brief_refs,
        "positive_extractions": positives,
        "negative_traps": negative_traps,
        "recall_targets": recall_targets,
    }
    if write_file:
        with _IO_LOCK, exclusive_file_lock(_lock_path(root)):
            atomic_write_json(_golden_eval_path(root), dataset)
    return dataset


def _sanitize_inline_example(text: str, max_len: int) -> str:
    cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
    cleaned = cleaned.replace("<!--", "").replace("-->", "").replace("`", "'")
    return cleaned[:max_len]


def _upsert_calibration_block(current_md: str, block_body: str) -> str:
    wrapped = f"{_CALIBRATION_START}\n{block_body.strip()}\n{_CALIBRATION_END}"
    start_idx = current_md.find(_CALIBRATION_START)
    end_idx = current_md.find(_CALIBRATION_END)
    if start_idx != -1 and end_idx != -1 and start_idx < end_idx:
        pattern = re.compile(
            re.escape(_CALIBRATION_START) + r".*?" + re.escape(_CALIBRATION_END),
            re.DOTALL,
        )
        return pattern.sub(lambda _m: wrapped, current_md, count=1).rstrip() + "\n"
    return current_md.rstrip() + "\n\n" + wrapped + "\n"


def generate_optimization_proposal(data_dir: Path, *, days: int = 30) -> dict[str, Any]:
    """Synthesize concrete, human-gated optimization recommendations & SKILL.md diff preview."""
    root = Path(data_dir).expanduser()
    analytics = compute_review_analytics(root, days=days)
    skill_info = load_curator_skill(root)
    current_md = str(skill_info.get("raw_markdown") or "")
    skill_path = str(skill_info.get("source_path") or "")
    skill_is_custom = bool(skill_info.get("is_user_override"))
    dream_cfg = load_dream_config(root)

    vc = analytics["verdict_counts"]
    total_reviewed = analytics["total_reviewed"]
    total_ext = analytics["total_extracted_reviewed"]
    total_rec = analytics["total_recall_reviewed"]
    recommendations: list[dict[str, Any]] = []
    rule_bullets: list[str] = []

    def _examples_for(verdict: str) -> list[str]:
        row = next((r for r in analytics["failure_ranking"] if r["verdict"] == verdict), None)
        if not row:
            return []
        out: list[str] = []
        for ex in row.get("examples") or []:
            note = _sanitize_inline_example(ex.get("note") or ex.get("ideal_rewrite") or "", 80)
            title = _sanitize_inline_example(ex.get("title") or "", 40)
            if note and title:
                out.append(f"「{title}」→ {note}")
            elif note:
                out.append(note)
            elif title:
                out.append(f"「{title}」")
        return out[:3]

    # 1. Noise & Volatile status filter
    noise_cnt = int(vc.get("noise", 0)) + int(vc.get("stale", 0))
    if noise_cnt > 0:
        noisy_sources = [
            f"{s['source']}({s['bad']}/{s['extracted']})"
            for s in analytics["source_breakdown"]
            if s["bad"] > 0 and s["extracted"] > 0 and (s["bad"] / s["extracted"]) >= 0.3
        ][:3]
        src_hint = f"（高噪来源：{', '.join(noisy_sources)}）" if noisy_sources else ""
        ex_list = _examples_for("noise") or _examples_for("stale")
        bullet = (
            f"**收紧去噪与瞬时状态拦截{src_hint}**：若片段仅为一次性操作日志、临时调试状态或无跨会话复用价值的流水账，"
            f"在 Stage-1 分流直接标为 `skip_noise` 或仅留 L2 Episode，严禁升格写入 L3。"
        )
        if ex_list:
            bullet += f" 反例参考：{'；'.join(ex_list[:2])}。"
        rule_bullets.append(bullet)
        recommendations.append(
            {
                "id": "tighten_anti_noise",
                "priority": "high" if noise_cnt >= 3 else "medium",
                "category": "precision",
                "title": f"收紧噪声与瞬时状态过滤（累计 {noise_cnt} 条）",
                "target": "context-curator/SKILL.md",
                "evidence_summary": f"近 {days} 天已评 {total_ext} 条提取记忆中，噪声 {vc.get('noise', 0)} 条、瞬时/过时 {vc.get('stale', 0)} 条{src_hint}。",
                "rule_bullet": bullet,
                "examples": ex_list,
            }
        )

    # 2. Over-extrapolation / hallucination guardrail
    halluc_cnt = int(vc.get("over_extrapolated", 0))
    if halluc_cnt > 0:
        ex_list = _examples_for("over_extrapolated")
        bullet = (
            "**严禁助手提案脑补与过度外推**：每条结论必须逐字对齐用户原话确认范围；"
            "遇到存在歧义或跨项目长期原则改写时，启用 `two_stage_escalate` 复核，禁止把未拍板候选项写入记忆。"
        )
        if ex_list:
            bullet += f" 纠偏案例：{'；'.join(ex_list[:2])}。"
        rule_bullets.append(bullet)
        recommendations.append(
            {
                "id": "guard_over_extrapolation",
                "priority": "high",
                "category": "fidelity",
                "title": f"加固零脑补核验与强模型升级门槛（累计 {halluc_cnt} 条）",
                "target": "context-curator/SKILL.md",
                "evidence_summary": f"近 {days} 天发现 {halluc_cnt} 条脑补/失真记忆（占比 {((halluc_cnt / total_ext) * 100) if total_ext else 0:.1f}%）。",
                "rule_bullet": bullet,
                "examples": ex_list,
            }
        )

    # 3. Recall misses (must_capture)
    miss_cnt = int(vc.get("must_capture", 0))
    if miss_cnt > 0:
        miss_sources = [
            f"{s['source']}({s['recall_missed']}条)"
            for s in analytics["source_breakdown"]
            if s["recall_missed"] > 0
        ][:3]
        src_hint = f"（高漏提来源：{', '.join(miss_sources)}）" if miss_sources else ""
        ex_list = _examples_for("must_capture")
        bullet = (
            f"**提高高信号决策/偏好的召回优先级{src_hint}**：包含用户明确拍板、纠偏、放弃方案或方法论总结的片段，"
            f"在提取规划中优先标为 `extract_deep`，避免被误归为 `skip_noise`。"
        )
        if ex_list:
            bullet += f" 曾漏提样本：{'；'.join(ex_list[:2])}。"
        rule_bullets.append(bullet)
        recommendations.append(
            {
                "id": "improve_recall_triage",
                "priority": "high" if miss_cnt >= 2 else "medium",
                "category": "recall",
                "title": f"修复漏提分流策略（累计 {miss_cnt} 条漏提）",
                "target": "context-curator/SKILL.md",
                "evidence_summary": f"近 {days} 天抽查 {total_rec} 条跳过/未引用片段，发现 {miss_cnt} 条应当提取而漏提{src_hint}。",
                "rule_bullet": bullet,
                "examples": ex_list,
            }
        )

    # 4. Incomplete citation / Exchange-pair enforcement
    cite_cnt = int(vc.get("incomplete_citation", 0))
    if cite_cnt > 0:
        ex_list = _examples_for("incomplete_citation")
        bullet = (
            "**强制补齐一问一答上下文引用（Exchange Pair）**：当引用短确认句或追问句时，"
            "必须同时将前文提问/方案轮纳入 `evidence_ids`，确保脱离原对话也能完整还原上下文。"
        )
        rule_bullets.append(bullet)
        recommendations.append(
            {
                "id": "enforce_exchange_pair",
                "priority": "medium",
                "category": "provenance",
                "title": f"强化问答成对证据引用（累计 {cite_cnt} 条）",
                "target": "context-curator/SKILL.md",
                "evidence_summary": f"近 {days} 天发现 {cite_cnt} 条缺少完整上下文引用的记忆。",
                "rule_bullet": bullet,
                "examples": ex_list,
            }
        )

    # 5. Wrong project / scope attribution
    scope_cnt = int(vc.get("wrong_scope", 0))
    if scope_cnt > 0:
        ex_list = _examples_for("wrong_scope")
        bullet = (
            "**严格校验项目归属（project）与作用域（scope）**：仅在明确针对单一项目时设为 `project` 并核对项目名，"
            "跨项目通用工作流与个人习惯统一归入 `global`，禁止把 A 项目细节错挂到 B 项目。"
        )
        if ex_list:
            bullet += f" 纠偏案例：{'；'.join(ex_list[:2])}。"
        rule_bullets.append(bullet)
        recommendations.append(
            {
                "id": "fix_scope_attribution",
                "priority": "medium",
                "category": "scope",
                "title": f"校准项目与全局作用域归属（累计 {scope_cnt} 条）",
                "target": "context-curator/SKILL.md",
                "evidence_summary": f"近 {days} 天发现 {scope_cnt} 条项目或作用域归属错误的记忆。",
                "rule_bullet": bullet,
                "examples": ex_list,
            }
        )

    # 6. Duplicate or wrong supersession
    sup_cnt = int(vc.get("wrong_supersession", 0))
    if sup_cnt > 0:
        ex_list = _examples_for("wrong_supersession")
        bullet = (
            "**强化写前撞库去重与取代链（`supersedes_decision_id`）**：写入前必查既有活跃决策与记忆；"
            "同义结论禁止在 Decision 与 Memory 中双写，推翻旧决策时必须显式填写 `supersedes_decision_id`。"
        )
        rule_bullets.append(bullet)
        recommendations.append(
            {
                "id": "fix_dedupe_supersession",
                "priority": "medium",
                "category": "lifecycle",
                "title": f"收紧去重与决策取代链检查（累计 {sup_cnt} 条）",
                "target": "context-curator/SKILL.md",
                "evidence_summary": f"近 {days} 天发现 {sup_cnt} 条重复写入或覆盖关系错误。",
                "rule_bullet": bullet,
                "examples": ex_list,
            }
        )

    confidence = "none"
    if total_reviewed >= 15:
        confidence = "high"
    elif total_reviewed >= 5:
        confidence = "medium"
    elif total_reviewed >= 1:
        confidence = "low"

    today_str = _local_today().isoformat()
    proposed_md = current_md
    if rule_bullets:
        prec_str = (
            f"{analytics['precision_rate'] * 100:.1f}%"
            if analytics["precision_rate"] is not None
            else "N/A"
        )
        miss_str = (
            f"{analytics['recall_miss_rate'] * 100:.1f}%"
            if analytics["recall_miss_rate"] is not None
            else "N/A"
        )
        block_lines = [
            f"## 人工评阅反馈校准规则（Daily Review Calibration · {today_str}）",
            "",
            f"> 基于近 {days} 天 {total_reviewed} 条人工每日评阅沉淀（提取精确率 {prec_str} · 漏提率 {miss_str}）。",
            "",
        ]
        for idx, b in enumerate(rule_bullets, start=1):
            block_lines.append(f"{idx}. {b}")
        proposed_md = _upsert_calibration_block(current_md, "\n".join(block_lines))

    diff_lines = list(
        difflib.unified_diff(
            current_md.splitlines(),
            proposed_md.splitlines(),
            fromfile="context-curator/SKILL.md (current)",
            tofile="context-curator/SKILL.md (proposed)",
            lineterm="",
        )
    )
    has_changes = bool(diff_lines)

    golden_path = _golden_eval_path(root)
    reviews_log = _reviews_log_path(root)
    agent_prompt = (
        f"请读取我的每日记忆评阅数据来优化 Raw Memory 提取算法：\n"
        f"1. 黄金评测集：{golden_path}\n"
        f"2. 评阅明细日志：{reviews_log}\n"
        f"3. 当前提取 Skill：{skill_path}\n"
        f"当前近 {days} 天统计：累计评阅 {total_reviewed} 条，"
        f"精确率={analytics['precision_rate']}，漏提率={analytics['recall_miss_rate']}。\n"
        f"工作流约束：日常 `/daily-review` 始终只保留当前单一正式生效版本；如存在多版本耦合或候选改动，"
        f"请先在隔离 worktree / 候选 Skill 中实现，再用 `raw-memory-eval daily-review --compare --date <YYYY-MM-DD> --candidate <label>=worktree:<dir>` "
        f"基于我当前版本的真实评阅离线跑影子对比，把结构化对比报告（正样本保真、陷阱拦截、漏提召回修复与晋升建议）发给我确认后再合并部署。"
    )

    return {
        "days": days,
        "ready": bool(recommendations),
        "confidence": confidence,
        "sample_size": total_reviewed,
        "skill_path": skill_path,
        "skill_is_custom": skill_is_custom,
        "current_extraction_goal": str(dream_cfg.get("extraction_goal") or ""),
        "recommendations": recommendations,
        "has_changes": has_changes,
        "current_markdown": current_md,
        "proposed_markdown": proposed_md,
        "unified_diff": "\n".join(diff_lines),
        "agent_optimization_prompt": agent_prompt,
    }


def apply_optimization_proposal(
    data_dir: Path,
    *,
    markdown: str,
    confirm: bool,
    note: str = "",
) -> dict[str, Any]:
    """Apply an owner-confirmed SKILL.md update and log an immutable patch receipt."""
    if confirm is not True:
        raise ValueError("Explicit owner confirmation (confirm=true) is required before updating context-curator/SKILL.md")
    text = (markdown or "").strip()
    if len(text) < 20:
        raise ValueError("Skill markdown is too short to save safely")
    saved = save_curator_skill(Path(data_dir).expanduser(), text)
    receipt = {
        "applied_at_ms": now_ms(),
        "skill_path": str(saved.get("source_path") or ""),
        "note": (note or "").strip()[:500],
        "char_len": len(text),
    }
    with _IO_LOCK, exclusive_file_lock(_lock_path(data_dir)):
        _append_jsonl_atomic(_applied_patches_log_path(data_dir), receipt)
    return {"ok": True, "skill": saved, "receipt": receipt}


def render_daily_review_summary_markdown(
    data_dir: Path,
    *,
    date: str | None = None,
    workbench_url: str = "http://127.0.0.1:8765",
    refresh: bool = True,
) -> tuple[str, dict[str, Any]]:
    """Prepare the daily review snapshot and render a concise Chinese summary + clickable URL."""
    payload = get_daily_review_payload(
        data_dir,
        date=date,
        refresh=refresh,
        persist_snapshot=True,
    )
    analytics_7d = compute_review_analytics(data_dir, days=7)
    d = payload["date"]
    url = f"{workbench_url.rstrip('/')}/daily-review?date={d}"
    st = payload["stats"] or {}
    dr = payload.get("dream_run") or {}
    plan = payload.get("extraction_plan") or {}
    prog = payload["progress"] or {}

    lines = [
        f"# 每日 Memory 评阅任务（{d}）",
        "",
        f"- **直达评阅网页**：{url}",
        f"- **每日整理状态**：`{dr.get('status') or '无运行记录'}` · 模型 `{dr.get('model_used') or 'N/A'}` · 策略 `{plan.get('execution_strategy') or 'N/A'}`",
        f"- **精度待评（新提取 L3）**：`{st.get('extracted_count', 0)}` 条（决策 `{st.get('decisions_count', 0)}` · 记忆 `{st.get('memories_count', 0)}` · 自动告警 `{st.get('auto_alert_count', 0)}` 条 · 证据支持率 `{st.get('avg_claim_support_rate', 1.0) * 100:.1f}%`）",
        f"- **召回待抽查（跳过与漏提）**：`{st.get('recall_candidates_count', 0)}` 条（被跳过片段 `{st.get('skipped_episodes_count', 0)}` · 未引用高信号原话 `{st.get('omitted_turns_count', 0)}`）",
        f"- **今日评阅进度**：已评 `{prog.get('total_reviewed', 0)}/{prog.get('total_items', 0)}` 条",
    ]
    if analytics_7d["total_reviewed"] > 0:
        prec = (
            f"{analytics_7d['precision_rate'] * 100:.1f}%"
            if analytics_7d["precision_rate"] is not None
            else "N/A"
        )
        miss = (
            f"{analytics_7d['recall_miss_rate'] * 100:.1f}%"
            if analytics_7d["recall_miss_rate"] is not None
            else "N/A"
        )
        top_modes = ", ".join(
            f"{r['label']}×{r['count']}" for r in analytics_7d["failure_ranking"][:3]
        ) or "暂无明显错误"
        lines.append(
            f"- **近 7 天算法趋势**：累计评阅 `{analytics_7d['total_reviewed']}` 条 · 精确率 `{prec}` · 漏提率 `{miss}` · 高频问题：{top_modes}"
        )

    summary_data = {
        "date": d,
        "review_url": url,
        "dream_run_status": dr.get("status") or "none",
        "model_used": dr.get("model_used") or "",
        "execution_strategy": plan.get("execution_strategy") or "",
        "stats": st,
        "progress": prog,
        "analytics_7d": {
            "total_reviewed": analytics_7d["total_reviewed"],
            "precision_rate": analytics_7d["precision_rate"],
            "recall_miss_rate": analytics_7d["recall_miss_rate"],
            "top_failure_modes": [
                {"verdict": r["verdict"], "label": r["label"], "count": r["count"]}
                for r in analytics_7d["failure_ranking"][:3]
            ],
        },
    }
    return "\n".join(lines) + "\n", summary_data
