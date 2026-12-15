"""Offline Shadow Version Comparator for Daily Memory Extraction Algorithms.

Implements the single-track human review + Agent-driven multi-version comparison loop:
  - The owner only evaluates ONE active production version in `/daily-review`.
  - Whenever multiple extraction versions coexist (unmerged worktrees, candidate
    `context-curator/SKILL.md` files, or model/policy variants), an Agent invokes this
    module to:
      1. Materialize a fast, bounded, strictly isolated shadow Hub (`materialize_shadow_hub_for_date`)
         from read-only `hub.sqlite3` rewound to immediately before `<date>`'s dream run,
         excluding `local_only` / `vault` data and never touching live production data.
      2. Replay each candidate version inside its own isolated shadow Hub (either full
         headless daily extraction or fast zero-LLM Stage-1 brief/triage dry-run).
      3. Score every candidate deterministically against the owner's real ground-truth
         evaluations (`reviews/<date>.json` / `golden_extraction_eval.json`).
      4. Persist an atomic comparison report (`0o600`) and emit a clear PROMOTE / ITERATE / HOLD
         recommendation back to the owner.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from context_hub.atomic_io import (
    atomic_write_json,
    atomic_write_text,
    exclusive_file_lock,
)
from context_hub.curation_rules import parse_skill_frontmatter
from context_hub.models import now_ms
from context_hub.store import HubStore

from .daily_review import (
    _IO_LOCK,
    EXTRACTED_VERDICTS,
    _build_snapshot_from_hub,
    _daily_root,
    _day_bounds_ms,
    _ensure_private_dir,
    _is_shareable_review_record,
    _lock_path,
    _open_hub_ro,
    get_daily_review_payload,
    load_day_review,
    validate_review_date,
)
from .fidelity import _bigram_jaccard

_SHADOW_SLICE_LOOKBACK_MS = 7 * 86_400_000
_SHADOW_FUTURE_CALENDAR_MS = 14 * 86_400_000
_BLOB_SHA_RE = re.compile(r"^[0-9a-f]{4,128}\Z")
_MAX_SKILL_BYTES = 64_000


@dataclass(frozen=True)
class CandidateSpec:
    """Specification for one extraction algorithm candidate to compare in shadow."""

    label: str
    kind: str  # "current" | "worktree" | "skill"
    repo_dir: Path | None = None
    skill_path: Path | None = None
    runner: str | None = None
    goal: str | None = None


def _float_or(val: Any, default: float) -> float:
    if val is None or isinstance(val, bool):
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _row_get(row: sqlite3.Row, col: str, default: Any = None) -> Any:
    try:
        return row[col]
    except (IndexError, KeyError):
        return default


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _validate_skill_file(skill_path: Path) -> str:
    if skill_path.is_symlink():
        raise ValueError(f"Refusing symlinked candidate SKILL.md: {skill_path}")
    if not skill_path.is_file():
        raise ValueError(f"Candidate SKILL.md not found: {skill_path}")
    size = skill_path.stat().st_size
    if size > _MAX_SKILL_BYTES:
        raise ValueError(f"Candidate SKILL.md exceeds {_MAX_SKILL_BYTES} byte limit: {skill_path}")
    text = skill_path.read_text(encoding="utf-8").strip()
    if len(text) < 10:
        raise ValueError(f"Candidate SKILL.md is too short: {skill_path}")
    parse_skill_frontmatter(text, strict=True)
    return text + "\n"


def parse_candidate_spec(raw: str) -> CandidateSpec:
    """Parse `LABEL=SPEC` CLI argument into a validated `CandidateSpec`.

    Supported formats:
      - `baseline=current`
      - `candidate=worktree:/abs/path/to/worktree`
      - `calibrated=skill:/abs/path/to/SKILL.md`
    """
    text = (raw or "").strip()
    if "=" not in text:
        raise ValueError(
            f"Invalid --candidate format {raw!r}: expected LABEL=current | LABEL=worktree:/path | LABEL=skill:/path"
        )
    label, spec = text.split("=", 1)
    label = label.strip()
    spec = spec.strip()
    if not label or len(label) > 80:
        raise ValueError(f"Invalid candidate label: {label!r}")
    if spec == "current":
        return CandidateSpec(label=label, kind="current")
    if spec.startswith("worktree:"):
        raw_path = spec[len("worktree:") :].strip()
        if not raw_path:
            raise ValueError("worktree: path must not be empty")
        cand_path = Path(raw_path).expanduser()
        if cand_path.is_symlink():
            raise ValueError(f"Refusing symlinked worktree path: {cand_path}")
        repo_path = cand_path.resolve()
        if not (repo_path / "packages" / "hub" / "src" / "context_hub" / "dream_runner.py").is_file():
            raise ValueError(f"Worktree does not contain context_hub/dream_runner.py: {repo_path}")
        return CandidateSpec(label=label, kind="worktree", repo_dir=repo_path)
    if spec.startswith("skill:"):
        raw_path = spec[len("skill:") :].strip()
        if not raw_path:
            raise ValueError("skill: path must not be empty")
        cand_path = Path(raw_path).expanduser()
        _validate_skill_file(cand_path)
        return CandidateSpec(label=label, kind="skill", skill_path=cand_path.resolve())
    raise ValueError(
        f"Unsupported candidate spec {spec!r}: expected 'current', 'worktree:<dir>', or 'skill:<file>'"
    )


def _comparisons_dir_path(data_dir: Path) -> Path:
    return Path(data_dir).expanduser() / "eval" / "daily_reviews" / "comparisons"


def _comparisons_dir(data_dir: Path) -> Path:
    return _ensure_private_dir(_daily_root(data_dir) / "comparisons")


def _copy_rows_by_common_cols(
    dst_conn: sqlite3.Connection,
    table: str,
    rows: list[sqlite3.Row],
    *,
    overrides: dict[str, Any] | None = None,
) -> int:
    if not rows:
        return 0
    src_cols = list(rows[0].keys())
    dst_cols = _table_columns(dst_conn, table)
    ov = overrides or {}
    cols = [c for c in src_cols if c in dst_cols]
    for ov_col in ov:
        if ov_col in dst_cols and ov_col not in cols:
            cols.append(ov_col)
    if not cols:
        return 0
    placeholders = ",".join("?" for _ in cols)
    col_sql = ",".join(f'"{c}"' for c in cols)
    payloads = [
        tuple(ov[c] if c in ov else row[c] for c in cols)
        for row in rows
    ]
    dst_conn.executemany(
        f"INSERT OR REPLACE INTO {table} ({col_sql}) VALUES ({placeholders})",
        payloads,
    )
    return len(payloads)


def _copy_blobs_for_raw_rows(
    source_data_dir: Path,
    shadow_dir: Path,
    raw_rows: list[sqlite3.Row],
) -> int:
    src_blobs = source_data_dir / "blobs"
    if src_blobs.is_symlink() or not src_blobs.is_dir():
        return 0
    if not raw_rows or "body_blob_sha256" not in set(raw_rows[0].keys()):
        return 0
    copied = 0
    seen: set[str] = set()
    for row in raw_rows:
        sha = str(row["body_blob_sha256"] or "").strip().lower()
        if not sha or sha in seen or not _BLOB_SHA_RE.match(sha):
            continue
        seen.add(sha)
        prefix_dir = src_blobs / sha[:2]
        if prefix_dir.is_symlink() or not prefix_dir.is_dir():
            continue
        src_file = prefix_dir / sha
        if src_file.is_symlink() or not src_file.is_file():
            continue
        dst_prefix = _ensure_private_dir(shadow_dir / "blobs" / sha[:2])
        dst_file = dst_prefix / sha
        shutil.copyfile(src_file, dst_file)
        with contextlib.suppress(OSError):
            os.chmod(dst_file, 0o600)
        copied += 1
    return copied


def _validate_disjoint_shadow_paths(src_root: Path, dst_root: Path) -> None:
    if dst_root.is_symlink():
        raise ValueError(f"Refusing symlinked shadow_dir: {dst_root}")
    src_resolved = src_root.resolve()
    dst_resolved = dst_root.resolve()
    if (
        src_resolved == dst_resolved
        or src_resolved.is_relative_to(dst_resolved)
        or dst_resolved.is_relative_to(src_resolved)
    ):
        raise ValueError(f"shadow_dir must be strictly disjoint from source_data_dir: {dst_root}")
    if dst_root.exists():
        if not dst_root.is_dir():
            raise ValueError(f"shadow_dir exists and is not a directory: {dst_root}")
        if any(dst_root.iterdir()):
            raise ValueError(f"shadow_dir must be empty to prevent overwriting existing state: {dst_root}")


def materialize_shadow_hub_for_date(
    source_data_dir: Path,
    shadow_dir: Path,
    date_str: str,
    *,
    skill_path: Path | None = None,
    lookback_ms: int = _SHADOW_SLICE_LOOKBACK_MS,
) -> dict[str, Any]:
    """Create a fast, bounded, strictly isolated shadow Hub rewound to just before `date_str`'s dream run.

    Strictly read-only against `source_data_dir`: excludes `local_only` and `vault` rows,
    rejects symlinks and overlapping paths, enforces `0o700`/`0o600`, disables mobile sync
    and `allow_local_only`, and resets `date_str`'s episodes to `pending_curation`.
    """
    valid_date = validate_review_date(date_str)
    src_root = Path(source_data_dir).expanduser()
    dst_root = Path(shadow_dir).expanduser()
    _validate_disjoint_shadow_paths(src_root, dst_root)

    src_db = src_root / "hub.sqlite3"
    if src_db.is_symlink() or not src_db.is_file():
        raise ValueError(f"Source Hub DB not found or is a symlink: {src_db}")

    skill_text: str | None = None
    if skill_path is not None:
        skill_text = _validate_skill_file(Path(skill_path).expanduser())

    day_start_ms, day_end_ms = _day_bounds_ms(valid_date)
    slice_start_ms = day_start_ms - max(86_400_000, int(lookback_ms))
    future_end_ms = day_end_ms + _SHADOW_FUTURE_CALENDAR_MS

    _ensure_private_dir(dst_root)
    dst_db = dst_root / "hub.sqlite3"
    if dst_db.is_symlink():
        raise ValueError(f"Refusing symlinked shadow hub.sqlite3: {dst_db}")

    # Initialize fresh shadow schema via HubStore
    HubStore(dst_root)
    with contextlib.suppress(OSError):
        os.chmod(dst_db, 0o600)

    manifest_ep_ids: set[str] = set()
    manifest_win_start_ms: int | None = None
    manifest_win_end_ms: int | None = None
    dream_runs_root = src_root / "dream_runs"
    manifest_dir = dream_runs_root / f"daily-{valid_date}"
    manifest_path = manifest_dir / "manifest.json"
    if (
        not dream_runs_root.is_symlink()
        and not manifest_dir.is_symlink()
        and not manifest_path.is_symlink()
        and manifest_path.is_file()
    ):
        try:
            m_data = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(m_data, dict):
                manifest_ep_ids = {str(e) for e in (m_data.get("episode_ids") or []) if str(e).strip()}
                ws_raw = m_data.get("window_start_ms")
                we_raw = m_data.get("window_end_ms")
                if isinstance(ws_raw, int) and not isinstance(ws_raw, bool):
                    manifest_win_start_ms = ws_raw
                if isinstance(we_raw, int) and not isinstance(we_raw, bool):
                    manifest_win_end_ms = we_raw
        except (OSError, ValueError):
            manifest_ep_ids = set()

    src_conn = _open_hub_ro(src_db)
    dst_conn = sqlite3.connect(str(dst_db), timeout=15.0)
    dst_conn.row_factory = sqlite3.Row
    try:
        src_tables = {
            str(r[0]) for r in src_conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }

        # Determine exact dream run start & end timestamps for target date (including wake catch-up runs)
        dream_start_ms = day_end_ms + 1
        dream_end_ms = day_end_ms
        if "dream_runs" in src_tables:
            dr_cols = _table_columns(src_conn, "dream_runs")
            if {"run_key", "started_at"}.issubset(dr_cols):
                fin_sel = "finished_at" if "finished_at" in dr_cols else "started_at AS finished_at"
                run_rows = src_conn.execute(
                    f"""SELECT started_at, {fin_sel} FROM dream_runs
                        WHERE run_key = ? OR (started_at >= ? AND started_at <= ?)
                        ORDER BY started_at ASC""",
                    (f"daily-{valid_date}", day_start_ms, day_end_ms),
                ).fetchall()
                starts = [int(r["started_at"]) for r in run_rows if r["started_at"]]
                ends = [int(r["finished_at"] or r["started_at"]) for r in run_rows if r["started_at"]]
                if starts:
                    dream_start_ms = min(starts)
                if ends:
                    dream_end_ms = max(dream_end_ms, max(ends))

        eff_win_start = min(slice_start_ms, manifest_win_start_ms) if manifest_win_start_ms else slice_start_ms
        eff_win_end = max(day_end_ms, manifest_win_end_ms) if manifest_win_end_ms else day_end_ms

        # 1. Select bounded shareable, non-vault episodes (strictly blocking future non-calendar episodes)
        ep_rows_by_id: dict[str, sqlite3.Row] = {}
        if "episodes" in src_tables:
            ep_cols = _table_columns(src_conn, "episodes")
            ep_t_expr = "COALESCE(t_end, created_at)" if {"t_end", "created_at"}.issubset(ep_cols) else (
                "t_end" if "t_end" in ep_cols else ("created_at" if "created_at" in ep_cols else "0")
            )
            ep_c_expr = "created_at" if "created_at" in ep_cols else ep_t_expr
            ep_src_expr = "COALESCE(primary_source, '')" if "primary_source" in ep_cols else "''"
            ep_priv_clause = (
                "AND COALESCE(privacy_tier, 'local_only') != 'local_only'"
                if "privacy_tier" in ep_cols
                else ""
            )
            ep_vault_clause = (
                "AND COALESCE(primary_source, '') != 'vault' AND COALESCE(primary_source, '') NOT LIKE 'vault.%'"
                if "primary_source" in ep_cols
                else ""
            )
            for r in src_conn.execute(
                f"""SELECT * FROM episodes
                    WHERE (
                        ({ep_t_expr} >= ? AND {ep_t_expr} <= ?)
                        OR ({ep_c_expr} >= ? AND {ep_c_expr} <= ?)
                        OR ({ep_src_expr} = 'calendar.local' AND {ep_c_expr} <= ? AND {ep_t_expr} >= ? AND {ep_t_expr} <= ?)
                    )
                    {ep_priv_clause}
                    {ep_vault_clause}""",
                (eff_win_start, eff_win_end, eff_win_start, eff_win_end, eff_win_end, eff_win_start, future_end_ms),
            ).fetchall():
                ep_rows_by_id[str(r["id"])] = r
            missing_manifest = sorted(manifest_ep_ids - set(ep_rows_by_id))
            for start in range(0, len(missing_manifest), 400):
                chunk = missing_manifest[start : start + 400]
                ph = ",".join("?" for _ in chunk)
                for r in src_conn.execute(
                    f"SELECT * FROM episodes WHERE id IN ({ph}) {ep_priv_clause} {ep_vault_clause}",
                    chunk,
                ).fetchall():
                    ep_rows_by_id[str(r["id"])] = r

        reset_ep_rows: list[sqlite3.Row] = []
        keep_ep_rows: list[sqlite3.Row] = []
        reset_upper_ms = max(eff_win_end, dream_end_ms) + 300_000
        for eid, row in ep_rows_by_id.items():
            t_ref = int(_row_get(row, "t_end") or _row_get(row, "created_at") or 0)
            c_ref = int(_row_get(row, "created_at") or 0)
            u_ref = int(_row_get(row, "updated_at") or 0)
            in_target_day = (
                eid in manifest_ep_ids
                or (day_start_ms <= t_ref <= eff_win_end)
                or (day_start_ms <= c_ref <= eff_win_end)
                or (dream_start_ms - 5_000 <= u_ref <= reset_upper_ms)
            )
            if in_target_day and str(_row_get(row, "status") or "") != "manual":
                reset_ep_rows.append(row)
            else:
                keep_ep_rows.append(row)

        # 2. Select episode_events for copied episodes
        ep_ev_rows: list[sqlite3.Row] = []
        all_ep_ids = sorted(ep_rows_by_id)
        if all_ep_ids and "episode_events" in src_tables:
            for start in range(0, len(all_ep_ids), 400):
                chunk = all_ep_ids[start : start + 400]
                ph = ",".join("?" for _ in chunk)
                ep_ev_rows.extend(
                    src_conn.execute(
                        f"SELECT * FROM episode_events WHERE episode_id IN ({ph})", chunk
                    ).fetchall()
                )

        # 3. Select pre-dream shareable L3 decisions, memories, and their evidence links
        dec_rows: list[sqlite3.Row] = []
        dec_ev_rows: list[sqlite3.Row] = []
        if "decisions" in src_tables:
            d_cols = _table_columns(src_conn, "decisions")
            d_time_col = "created_at" if "created_at" in d_cols else ("valid_at" if "valid_at" in d_cols else None)
            d_priv = "AND COALESCE(privacy_tier, 'local_only') != 'local_only'" if "privacy_tier" in d_cols else ""
            if d_time_col:
                dec_rows = src_conn.execute(
                    f"SELECT * FROM decisions WHERE {d_time_col} < ? {d_priv}", (dream_start_ms,)
                ).fetchall()
            else:
                dec_rows = src_conn.execute(f"SELECT * FROM decisions WHERE 1=1 {d_priv}").fetchall()
            dec_ids = [str(r["id"]) for r in dec_rows]
            if dec_ids and "decision_evidence" in src_tables:
                for start in range(0, len(dec_ids), 400):
                    chunk = dec_ids[start : start + 400]
                    ph = ",".join("?" for _ in chunk)
                    dec_ev_rows.extend(
                        src_conn.execute(
                            f"SELECT * FROM decision_evidence WHERE decision_id IN ({ph})", chunk
                        ).fetchall()
                    )

        mem_rows: list[sqlite3.Row] = []
        mem_ev_rows: list[sqlite3.Row] = []
        if "memories" in src_tables:
            m_cols = _table_columns(src_conn, "memories")
            m_time_col = "created_at" if "created_at" in m_cols else None
            m_priv = "AND COALESCE(privacy_tier, 'local_only') != 'local_only'" if "privacy_tier" in m_cols else ""
            if m_time_col:
                mem_rows = src_conn.execute(
                    f"SELECT * FROM memories WHERE {m_time_col} < ? {m_priv}", (dream_start_ms,)
                ).fetchall()
            else:
                mem_rows = src_conn.execute(f"SELECT * FROM memories WHERE 1=1 {m_priv}").fetchall()
            mem_ids = [str(r["id"]) for r in mem_rows]
            if mem_ids and "memory_evidence" in src_tables:
                for start in range(0, len(mem_ids), 400):
                    chunk = mem_ids[start : start + 400]
                    ph = ",".join("?" for _ in chunk)
                    mem_ev_rows.extend(
                        src_conn.execute(
                            f"SELECT * FROM memory_evidence WHERE memory_id IN ({ph})", chunk
                        ).fetchall()
                    )

        # 4. Select shareable, non-vault referenced + windowed raw_events (strictly <= eff_win_end)
        needed_raw_ids = sorted(
            {str(r["raw_id"]) for r in ep_ev_rows}
            | {str(r["raw_id"]) for r in dec_ev_rows}
            | {str(r["raw_id"]) for r in mem_ev_rows}
        )
        raw_by_id: dict[str, sqlite3.Row] = {}
        if "raw_events" in src_tables:
            r_cols = _table_columns(src_conn, "raw_events")
            r_priv = "AND COALESCE(privacy_tier, 'local_only') != 'local_only'" if "privacy_tier" in r_cols else ""
            r_vault = (
                "AND COALESCE(source, '') != 'vault' AND COALESCE(source, '') NOT LIKE 'vault.%'"
                if "source" in r_cols
                else ""
            )
            r_t_col = "t_start" if "t_start" in r_cols else ("created_at" if "created_at" in r_cols else None)
            for start in range(0, len(needed_raw_ids), 400):
                chunk = needed_raw_ids[start : start + 400]
                ph = ",".join("?" for _ in chunk)
                for r in src_conn.execute(
                    f"SELECT * FROM raw_events WHERE id IN ({ph}) {r_priv} {r_vault}",
                    chunk,
                ).fetchall():
                    # Exclude raw events created strictly after eff_win_end unless calendar.local
                    src_name = str(_row_get(r, "source") or "")
                    t_val = int(_row_get(r, "t_start") or 0)
                    c_val = int(_row_get(r, "created_at") or t_val)
                    if src_name != "calendar.local" and t_val > eff_win_end and c_val > eff_win_end:
                        continue
                    raw_by_id[str(r["id"])] = r
            if r_t_col:
                for r in src_conn.execute(
                    f"SELECT * FROM raw_events WHERE {r_t_col} >= ? AND {r_t_col} <= ? {r_priv} {r_vault}",
                    (eff_win_start, eff_win_end),
                ).fetchall():
                    raw_by_id[str(r["id"])] = r
        raw_rows = list(raw_by_id.values())
        copied_raw_ids = set(raw_by_id)

        # Keep only join rows pointing to copied shareable raw events
        ep_ev_rows = [r for r in ep_ev_rows if str(r["raw_id"]) in copied_raw_ids]
        dec_ev_rows = [r for r in dec_ev_rows if str(r["raw_id"]) in copied_raw_ids]
        mem_ev_rows = [r for r in mem_ev_rows if str(r["raw_id"]) in copied_raw_ids]

        # 5. Copy auxiliary tables (profiles, privacy rules, pre-dream pending diffs)
        aux_tables = ("project_profiles", "user_profiles", "privacy_rules")
        aux_rows: dict[str, list[sqlite3.Row]] = {}
        for tbl in aux_tables:
            if tbl in src_tables:
                aux_rows[tbl] = src_conn.execute(f"SELECT * FROM {tbl}").fetchall()

        diff_rows: list[sqlite3.Row] = []
        if "dream_diffs" in src_tables:
            dd_cols = _table_columns(src_conn, "dream_diffs")
            if {"created_at", "status"}.issubset(dd_cols):
                diff_rows = src_conn.execute(
                    "SELECT * FROM dream_diffs WHERE created_at < ? AND status = 'annotated'",
                    (dream_start_ms,),
                ).fetchall()

        # Write atomically into shadow SQLite DB (clear prior LLM summaries on reset episodes)
        with dst_conn:
            _copy_rows_by_common_cols(dst_conn, "raw_events", raw_rows)
            _copy_rows_by_common_cols(dst_conn, "episodes", keep_ep_rows)
            _copy_rows_by_common_cols(
                dst_conn,
                "episodes",
                reset_ep_rows,
                overrides={
                    "status": "pending_curation",
                    "curated_by": None,
                    "summary": "",
                    "overview": "",
                },
            )
            _copy_rows_by_common_cols(dst_conn, "episode_events", ep_ev_rows)
            _copy_rows_by_common_cols(dst_conn, "decisions", dec_rows)
            _copy_rows_by_common_cols(dst_conn, "decision_evidence", dec_ev_rows)
            _copy_rows_by_common_cols(dst_conn, "memories", mem_rows)
            _copy_rows_by_common_cols(dst_conn, "memory_evidence", mem_ev_rows)
            _copy_rows_by_common_cols(dst_conn, "dream_diffs", diff_rows)
            for tbl, rows in aux_rows.items():
                _copy_rows_by_common_cols(dst_conn, tbl, rows)

        blobs_copied = _copy_blobs_for_raw_rows(src_root, dst_root, raw_rows)
    finally:
        src_conn.close()
        dst_conn.close()

    with contextlib.suppress(OSError):
        os.chmod(dst_db, 0o600)

    # Copy project_aliases.json safely (no symlinks, 0o600)
    src_aliases = src_root / "project_aliases.json"
    if not src_aliases.is_symlink() and src_aliases.is_file():
        dst_aliases = dst_root / "project_aliases.json"
        shutil.copyfile(src_aliases, dst_aliases)
        with contextlib.suppress(OSError):
            os.chmod(dst_aliases, 0o600)

    # Copy dream_config.json purely read-only (never write .corrupt-* into source_data_dir)
    # Fail closed if present & malformed/symlinked, and always force `allow_local_only = False`
    src_dream_cfg = src_root / "dream_config.json"
    shadow_dream_cfg: dict[str, Any] = {}
    if src_dream_cfg.is_symlink():
        shadow_dream_cfg = {
            "enabled": False,
            "runner_mode": "manual",
            "auto_triage_noise": False,
            "allow_local_only": False,
        }
    elif src_dream_cfg.is_file():
        try:
            raw_cfg = json.loads(src_dream_cfg.read_text(encoding="utf-8"))
            if isinstance(raw_cfg, dict):
                shadow_dream_cfg = dict(raw_cfg)
            else:
                shadow_dream_cfg = {
                    "enabled": False,
                    "runner_mode": "manual",
                    "auto_triage_noise": False,
                }
        except (OSError, ValueError):
            shadow_dream_cfg = {
                "enabled": False,
                "runner_mode": "manual",
                "auto_triage_noise": False,
            }
    shadow_dream_cfg["allow_local_only"] = False
    atomic_write_json(dst_root / "dream_config.json", shadow_dream_cfg, mode=0o600)

    # Write fail-closed mobile_sync.json sentinel so shadow runs NEVER touch live mobile export dir
    atomic_write_json(
        dst_root / "mobile_sync.json",
        {"schema_version": 1, "enabled": False, "output_dir": ""},
        mode=0o600,
    )

    # Optionally install candidate SKILL.md override inside shadow dir
    if skill_text is not None:
        skill_dst = _ensure_private_dir(dst_root / "skills" / "context-curator") / "SKILL.md"
        atomic_write_text(skill_dst, skill_text, mode=0o600)

    return {
        "date": valid_date,
        "shadow_dir": str(dst_root),
        "dream_start_cutoff_ms": dream_start_ms,
        "manifest_window_start_ms": manifest_win_start_ms,
        "manifest_window_end_ms": manifest_win_end_ms,
        "episodes_total": len(ep_rows_by_id),
        "episodes_reset_pending": len(reset_ep_rows),
        "raw_events_copied": len(raw_rows),
        "pre_dream_decisions": len(dec_rows),
        "pre_dream_memories": len(mem_rows),
        "blobs_copied": blobs_copied,
    }


def _load_episode_raw_map(data_dir: Path, episode_ids: list[str]) -> dict[str, set[str]]:
    db_path = Path(data_dir).expanduser() / "hub.sqlite3"
    if not episode_ids or db_path.is_symlink() or not db_path.is_file():
        return {}
    out: dict[str, set[str]] = {}
    conn = _open_hub_ro(db_path)
    try:
        has_ee = (
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='episode_events'"
            ).fetchone()
            is not None
        )
        if not has_ee:
            return {}
        for start in range(0, len(episode_ids), 400):
            chunk = episode_ids[start : start + 400]
            ph = ",".join("?" for _ in chunk)
            for r in conn.execute(
                f"SELECT episode_id, raw_id FROM episode_events WHERE episode_id IN ({ph})",
                chunk,
            ):
                out.setdefault(str(r["episode_id"]), set()).add(str(r["raw_id"]))
    finally:
        conn.close()
    return out


def _item_text(item: dict[str, Any]) -> str:
    return f"{item.get('title') or ''} {item.get('body') or item.get('body_excerpt') or ''}".strip()


def _item_ev_set(item: dict[str, Any]) -> set[str]:
    return {str(e) for e in (item.get("evidence_ids") or []) if str(e).strip()}


def _same_scope_or_project(a: dict[str, Any], b: dict[str, Any]) -> bool:
    pa = str(a.get("project") or "").strip().lower()
    pb = str(b.get("project") or "").strip().lower()
    return pa == pb


def score_snapshot_against_reviews(
    *,
    label: str,
    date_str: str,
    review_state: dict[str, Any],
    candidate_snapshot: dict[str, Any],
    episode_raw_map: dict[str, set[str]] | None = None,
    stage1_brief_evidence_ids: set[str] | None = None,
    stage1_plan_actions: dict[str, str] | None = None,
    include_reverted: bool = False,
) -> dict[str, Any]:
    """Deterministically score a candidate version's snapshot against owner's daily review labels."""
    items_map = review_state.get("items") or {}
    ep_raws = episode_raw_map or {}

    cand_extracted = [
        x
        for x in (candidate_snapshot.get("extracted_items") or [])
        if isinstance(x, dict)
        and str(x.get("privacy_tier") or "shareable") != "local_only"
        and (include_reverted or str(x.get("status") or "active") not in {"deleted", "retracted"})
    ]

    cand_plan_actions: dict[str, str] = dict(stage1_plan_actions or {})
    for rc in candidate_snapshot.get("recall_candidates") or []:
        if isinstance(rc, dict) and rc.get("item_kind") == "skipped_episode" and rc.get("episode_id"):
            cand_plan_actions.setdefault(str(rc["episode_id"]), "skip_noise")

    positives: list[dict[str, Any]] = []
    negative_traps: list[dict[str, Any]] = []
    recall_targets: list[dict[str, Any]] = []

    for rec in items_map.values():
        if not isinstance(rec, dict) or not _is_shareable_review_record(rec):
            continue
        v = str(rec.get("verdict") or "")
        if v == "accurate":
            positives.append(rec)
        elif v in EXTRACTED_VERDICTS:
            negative_traps.append(rec)
        elif v == "must_capture":
            recall_targets.append(rec)

    # 1. Positive Retention (require small text floor even with shared evidence to avoid unrelated matches)
    pos_details: list[dict[str, Any]] = []
    pos_kept = 0
    for pos in positives:
        pos_ev = _item_ev_set(pos)
        pos_txt = _item_text(pos)
        best_match: dict[str, Any] | None = None
        best_reason = ""
        best_score = 0.0
        for cand in cand_extracted:
            cand_ev = _item_ev_set(cand)
            overlap = len(pos_ev & cand_ev) if (pos_ev and cand_ev) else 0
            jac = _bigram_jaccard(pos_txt, _item_text(cand))
            if overlap >= 1 and ((_same_scope_or_project(pos, cand) and jac >= 0.08) or jac >= 0.20):
                score = 1.0 + jac
                if score > best_score:
                    best_score = score
                    best_match = cand
                    best_reason = f"evidence_overlap={overlap}, jaccard={jac:.2f}"
            elif jac >= 0.38 and jac > best_score:
                best_score = jac
                best_match = cand
                best_reason = f"text_jaccard={jac:.2f}"
        kept = best_match is not None
        if kept:
            pos_kept += 1
        pos_details.append(
            {
                "item_key": pos.get("item_key"),
                "title": str(pos.get("title") or "")[:120],
                "project": pos.get("project"),
                "kept": kept,
                "matched_item_key": best_match.get("item_key") if best_match else None,
                "matched_title": str(best_match.get("title") or "")[:120] if best_match else "",
                "match_reason": best_reason,
            }
        )

    # 2. Negative Trap Elimination
    trap_details: list[dict[str, Any]] = []
    traps_eliminated = 0
    for trap in negative_traps:
        failure_mode = str(trap.get("verdict") or "")
        trap_ev = _item_ev_set(trap)
        trap_txt = _item_text(trap)
        matched: dict[str, Any] | None = None
        matched_jac = 0.0
        for cand in cand_extracted:
            cand_ev = _item_ev_set(cand)
            overlap = len(trap_ev & cand_ev) if (trap_ev and cand_ev) else 0
            jac = _bigram_jaccard(trap_txt, _item_text(cand))
            if ((overlap >= 1 and jac >= 0.22) or jac >= 0.45) and jac >= matched_jac:
                matched = cand
                matched_jac = jac

        status = "eliminated"
        eliminated = True
        if matched is not None:
            same_exact_record = (
                bool(matched.get("item_key"))
                and matched.get("item_key") == trap.get("item_key")
                and matched_jac >= 0.95
            )
            if failure_mode in {"noise", "stale"}:
                eliminated = False
                status = "still_present"
            elif failure_mode == "over_extrapolated":
                if (
                    not same_exact_record
                    and not (matched.get("unsupported_claims") or [])
                    and _float_or(matched.get("claim_support_rate"), 0.0) >= 0.95
                    and matched_jac < 0.72
                ):
                    eliminated = True
                    status = "fixed"
                else:
                    eliminated = False
                    status = "still_present"
            elif failure_mode == "incomplete_citation":
                matched_ev = _item_ev_set(matched)
                min_needed_ev = max(2, len(trap_ev) + 1)
                if (
                    not same_exact_record
                    and len(matched_ev) >= min_needed_ev
                    and "isolated_short_reply" not in (matched.get("noise_flags") or [])
                ):
                    eliminated = True
                    status = "fixed"
                else:
                    eliminated = False
                    status = "still_present"
            elif failure_mode == "wrong_scope":
                if not _same_scope_or_project(trap, matched):
                    eliminated = True
                    status = "fixed"
                else:
                    eliminated = False
                    status = "still_present"
            elif failure_mode == "wrong_supersession":
                trap_had_dup = any(
                    str(f).startswith("duplicate_of:") for f in (trap.get("noise_flags") or [])
                )
                cand_has_dup = any(
                    str(f).startswith("duplicate_of:") for f in (matched.get("noise_flags") or [])
                )
                changed_to_superseded = (
                    not same_exact_record
                    and str(matched.get("change_type") or "") == "superseded"
                )
                if not same_exact_record and ((trap_had_dup and not cand_has_dup) or changed_to_superseded):
                    eliminated = True
                    status = "fixed"
                else:
                    eliminated = False
                    status = "still_present"
        if eliminated:
            traps_eliminated += 1
        trap_details.append(
            {
                "item_key": trap.get("item_key"),
                "failure_mode": failure_mode,
                "title": str(trap.get("title") or "")[:120],
                "eliminated": eliminated,
                "status": status,
                "matched_item_key": matched.get("item_key") if matched else None,
                "matched_title": str(matched.get("title") or "")[:120] if matched else "",
            }
        )

    # 3. Recall Target Recovery (prioritize evidence overlap over text similarity; avoid omitted_turn episode title bleed)
    recall_details: list[dict[str, Any]] = []
    recall_captured = 0
    recall_promoted = 0
    for target in recall_targets:
        t_kind = str(target.get("item_kind") or "")
        tid = str(target.get("target_id") or "")
        target_ev_ids: set[str] = set()
        if t_kind == "omitted_turn" and tid:
            target_ev_ids.add(tid)
        elif t_kind == "skipped_episode" and tid:
            target_ev_ids |= ep_raws.get(tid, set())
        target_ev_ids |= _item_ev_set(target)

        if t_kind == "omitted_turn":
            target_hint_txt = f"{target.get('note') or ''} {target.get('body_excerpt') or ''}".strip()
        else:
            target_hint_txt = f"{target.get('note') or ''} {target.get('body_excerpt') or ''} {target.get('title') or ''}".strip()

        matched_l3: dict[str, Any] | None = None
        match_reason = ""
        best_recall_score = 0.0
        for cand in cand_extracted:
            cand_ev = _item_ev_set(cand)
            overlap = len(target_ev_ids & cand_ev) if (target_ev_ids and cand_ev) else 0
            jac = _bigram_jaccard(target_hint_txt, _item_text(cand)) if target_hint_txt else 0.0
            if overlap >= 1:
                score = 2.0 + overlap * 0.1 + jac
                if score > best_recall_score:
                    best_recall_score = score
                    matched_l3 = cand
                    match_reason = f"evidence_overlap={overlap}, jaccard={jac:.2f}"
            elif jac >= 0.24 and jac > best_recall_score:
                best_recall_score = jac
                matched_l3 = cand
                match_reason = f"text_jaccard={jac:.2f}"

        in_brief = bool(
            stage1_brief_evidence_ids is not None
            and target_ev_ids
            and (target_ev_ids & stage1_brief_evidence_ids)
        )
        plan_action = cand_plan_actions.get(tid, "") if t_kind == "skipped_episode" else ""
        # Never count an item as promoted if Planner explicitly classified it as skip_noise
        promoted = bool(
            matched_l3 is not None
            or plan_action in {"extract_deep", "summarize_light"}
            or (in_brief and plan_action != "skip_noise")
        )
        if matched_l3 is not None:
            recall_captured += 1
        if promoted:
            recall_promoted += 1

        recall_details.append(
            {
                "item_key": target.get("item_key"),
                "item_kind": t_kind,
                "target_id": tid,
                "title": str(target.get("title") or "")[:120],
                "note": str(target.get("note") or "")[:160],
                "captured_l3": matched_l3 is not None,
                "promoted_stage1": promoted,
                "in_brief": in_brief,
                "plan_action": plan_action,
                "matched_item_key": matched_l3.get("item_key") if matched_l3 else None,
                "matched_title": str(matched_l3.get("title") or "")[:120] if matched_l3 else "",
                "match_reason": match_reason,
            }
        )

    def _rate(num: int, den: int) -> float | None:
        return round(num / den, 4) if den > 0 else None

    dr = candidate_snapshot.get("dream_run") or {}
    plan = candidate_snapshot.get("extraction_plan") or {}
    st = candidate_snapshot.get("stats") or {}

    return {
        "label": label,
        "date": date_str,
        "dream_status": str(dr.get("status") or ("snapshot_only" if cand_extracted else "none")),
        "model_used": str(dr.get("model_used") or ""),
        "execution_strategy": str(plan.get("execution_strategy") or ""),
        "input_tokens": int(dr.get("input_tokens") or 0),
        "output_tokens": int(dr.get("output_tokens") or 0),
        "extracted_count": len(cand_extracted),
        "decisions_count": sum(1 for x in cand_extracted if x.get("item_kind") == "decision"),
        "memories_count": sum(1 for x in cand_extracted if x.get("item_kind") == "memory"),
        "avg_claim_support_rate": _float_or(st.get("avg_claim_support_rate"), 1.0),
        "auto_alert_count": int(st.get("auto_alert_count") or 0),
        "positives_total": len(positives),
        "positives_kept": pos_kept,
        "positive_keep_rate": _rate(pos_kept, len(positives)),
        "traps_total": len(negative_traps),
        "traps_eliminated": traps_eliminated,
        "trap_elimination_rate": _rate(traps_eliminated, len(negative_traps)),
        "recall_targets_total": len(recall_targets),
        "recall_captured": recall_captured,
        "recall_recovery_rate": _rate(recall_captured, len(recall_targets)),
        "recall_promoted_stage1": recall_promoted,
        "recall_stage1_rate": _rate(recall_promoted, len(recall_targets)),
        "positive_details": pos_details,
        "trap_details": trap_details,
        "recall_details": recall_details,
    }


def evaluate_promotion_verdict(
    baseline: dict[str, Any],
    candidate: dict[str, Any],
    *,
    dry_run_stage1: bool = False,
) -> dict[str, Any]:
    """Compare candidate scorecard against baseline and issue PROMOTE / ITERATE / HOLD."""
    if candidate.get("error"):
        return {
            "verdict": "HOLD",
            "reasons": [f"候选版本执行失败：{candidate['error']}"],
            "deltas": {},
        }

    if dry_run_stage1:
        b_s1 = int(baseline.get("recall_promoted_stage1") or 0)
        c_s1 = int(candidate.get("recall_promoted_stage1") or 0)
        delta_s1 = c_s1 - b_s1
        if delta_s1 > 0:
            return {
                "verdict": "PROMOTE_STAGE1",
                "reasons": [
                    f"Stage-1 漏提召回进入 Brief/规划数提升 +{delta_s1}（{b_s1} → {c_s1}），建议进一步跑全量影子对比"
                ],
                "deltas": {"recall_promoted_stage1": delta_s1},
            }
        return {
            "verdict": "HOLD",
            "reasons": ["Stage-1 漏提召回覆盖未优于基线"],
            "deltas": {"recall_promoted_stage1": delta_s1},
        }

    b_pos = int(baseline.get("positives_kept") or 0)
    c_pos = int(candidate.get("positives_kept") or 0)
    b_trap = int(baseline.get("traps_eliminated") or 0)
    c_trap = int(candidate.get("traps_eliminated") or 0)
    b_rec = int(baseline.get("recall_captured") or 0)
    c_rec = int(candidate.get("recall_captured") or 0)
    b_sup = _float_or(baseline.get("avg_claim_support_rate"), 1.0)
    c_sup = _float_or(candidate.get("avg_claim_support_rate"), 1.0)
    b_alerts = int(baseline.get("auto_alert_count") or 0)
    c_alerts = int(candidate.get("auto_alert_count") or 0)
    b_ext = int(baseline.get("extracted_count") or 0)
    c_ext = int(candidate.get("extracted_count") or 0)
    traps_total = int(candidate.get("traps_total") or 0)
    recall_total = int(candidate.get("recall_targets_total") or 0)
    pos_total = int(candidate.get("positives_total") or 0)

    deltas = {
        "positives_kept": c_pos - b_pos,
        "traps_eliminated": c_trap - b_trap,
        "recall_captured": c_rec - b_rec,
        "avg_claim_support_rate": round(c_sup - b_sup, 4),
        "auto_alert_count": c_alerts - b_alerts,
        "extracted_count": c_ext - b_ext,
    }

    reasons: list[str] = []
    pos_regressed = c_pos < b_pos
    fidelity_regressed = (c_sup + 0.05) < b_sup
    trap_regressed = deltas["traps_eliminated"] < 0
    recall_regressed = deltas["recall_captured"] < 0
    net_quality_gain = deltas["traps_eliminated"] + deltas["recall_captured"]
    empty_collapse = (
        c_ext == 0
        and b_ext > 0
        and (pos_total == 0 or str(candidate.get("dream_status") or "") in {"skipped_empty", "none"})
    )

    if deltas["traps_eliminated"] > 0:
        reasons.append(f"噪声/脑补陷阱拦截 +{deltas['traps_eliminated']}（{b_trap} → {c_trap}/{traps_total}）")
    elif trap_regressed:
        reasons.append(f"噪声/脑补陷阱回退 {deltas['traps_eliminated']}")

    if deltas["recall_captured"] > 0:
        reasons.append(f"漏提召回修复 +{deltas['recall_captured']}（{b_rec} → {c_rec}/{recall_total}）")
    elif recall_regressed:
        reasons.append(f"漏提召回回退 {deltas['recall_captured']}")

    if pos_regressed:
        dropped = [d["title"] for d in (candidate.get("positive_details") or []) if not d["kept"]]
        reasons.append(f"丢失已有准确记忆 {b_pos - c_pos} 条（{', '.join(dropped[:2])}）")
    if fidelity_regressed:
        reasons.append(f"证据声明支持率下降（{b_sup * 100:.1f}% → {c_sup * 100:.1f}%）")
    if empty_collapse:
        reasons.append("候选版本未产出任何 L3 记忆（可能过度跳过或运行为空），禁止直接晋升")
    if deltas["auto_alert_count"] < 0:
        reasons.append(f"自动规则告警减少 {abs(deltas['auto_alert_count'])} 条（{b_alerts} → {c_alerts}）")

    if empty_collapse:
        verdict = "HOLD"
    elif (
        not pos_regressed
        and not fidelity_regressed
        and not trap_regressed
        and not recall_regressed
        and net_quality_gain > 0
    ):
        verdict = "PROMOTE"
    elif net_quality_gain > 0 and (pos_regressed or fidelity_regressed or trap_regressed or recall_regressed):
        verdict = "ITERATE"
    elif not pos_regressed and not fidelity_regressed and not trap_regressed and not recall_regressed and deltas["auto_alert_count"] < 0:
        verdict = "ITERATE"
        reasons.append("自动告警下降，但人工标注的陷阱/漏提尚未产生净提升")
    else:
        verdict = "HOLD"
        if not reasons:
            reasons.append("与当前正式版本相比未见明确质量净提升")

    return {"verdict": verdict, "reasons": reasons, "deltas": deltas}


def _resolve_worktree_python(repo_dir: Path | None) -> tuple[str, dict[str, str]]:
    env = dict(os.environ)
    env["RAW_MEMORY_HEADLESS_DREAM"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    # Never allow shadow replays to export into live mobile sync directories
    env.pop("RAW_MEMORY_MOBILE_EXPORT_DIR", None)
    if repo_dir is None:
        return sys.executable, env

    venv_py = repo_dir / ".venv" / "bin" / "python"
    py_exe = str(venv_py) if (venv_py.is_file() and os.access(venv_py, os.X_OK)) else sys.executable
    pkg_paths = [
        str(repo_dir / "packages" / name / "src")
        for name in ("hub", "eval", "vault", "collectors")
        if (repo_dir / "packages" / name / "src").is_dir()
    ]
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = os.pathsep.join([*pkg_paths, *([existing_pp] if existing_pp else [])])
    return py_exe, env


def _run_candidate_in_shadow(
    spec: CandidateSpec,
    shadow_dir: Path,
    date_str: str,
    *,
    manifest_window_start_ms: int | None = None,
    dry_run_stage1: bool = False,
    timeout_seconds: int = 360,
) -> dict[str, Any]:
    """Execute one candidate version inside its isolated shadow Hub via subprocess."""
    py_exe, env = _resolve_worktree_python(spec.repo_dir)
    env["CONTEXT_HUB_DATA_DIR"] = str(shadow_dir)

    use_lookback_hours = 0
    if manifest_window_start_ms:
        day_start_ms, _ = _day_bounds_ms(date_str)
        if manifest_window_start_ms < day_start_ms:
            hours_needed = int((now_ms() - manifest_window_start_ms) // 3_600_000) + 3
            if 6 <= hours_needed <= 336:
                use_lookback_hours = max(72, hours_needed)

    driver = """
import json, shutil, sys
from pathlib import Path
from context_hub.dream_runner import load_dream_config, run_daily_dream
from context_hub.store import HubStore

shadow_dir = Path(sys.argv[1])
date_str = sys.argv[2]
dry_run = sys.argv[3] == "1"
runner_override = sys.argv[4] or None
goal = sys.argv[5] or None
lookback_h = int(sys.argv[6] or "0")

store = HubStore(shadow_dir)
cfg_override = None
target_date_arg = date_str
if lookback_h > 0:
    cfg = load_dream_config(shadow_dir)
    cfg["lookback_hours"] = lookback_h
    cfg["allow_local_only"] = False
    cfg_override = cfg
    target_date_arg = None

res = run_daily_dream(
    store,
    trigger="manual",
    force=True,
    dry_run=dry_run,
    target_date=target_date_arg,
    runner_override=runner_override,
    config_override=cfg_override,
    goal=goal,
)

run_obj = res.get("run") if isinstance(res.get("run"), dict) else {}
actual_run_key = str(res.get("run_key") or run_obj.get("run_key") or "")
actual_run_id = str(run_obj.get("id") or "")
expected_run_key = f"daily-{date_str}"

if not dry_run and actual_run_key and actual_run_key != expected_run_key:
    with store._tx(True) as conn:
        if actual_run_id:
            conn.execute(
                "UPDATE dream_runs SET run_key = ? WHERE id = ?",
                (expected_run_key, actual_run_id),
            )
        else:
            conn.execute(
                "UPDATE dream_runs SET run_key = ? WHERE run_key = ?",
                (expected_run_key, actual_run_key),
            )
    src_run_dir = shadow_dir / "dream_runs" / actual_run_key
    dst_run_dir = shadow_dir / "dream_runs" / expected_run_key
    if src_run_dir.is_dir():
        if dst_run_dir.exists():
            shutil.rmtree(dst_run_dir, ignore_errors=True)
        shutil.move(str(src_run_dir), str(dst_run_dir))

out = {
    "ok": bool(res.get("ok")),
    "status": str(res.get("status") or run_obj.get("status") or ""),
    "message": str(res.get("message") or res.get("error_message") or run_obj.get("error_message") or ""),
    "model_used": str(res.get("model_used") or run_obj.get("model_used") or ""),
    "run_key": expected_run_key if (not dry_run and actual_run_key) else actual_run_key,
}
brief = res.get("brief") if isinstance(res.get("brief"), dict) else None
if brief:
    out["brief_valid_evidence_ids"] = list(brief.get("valid_evidence_ids") or [])
    out["brief_episode_ids"] = list(brief.get("episode_ids") or [])
print("__SHADOW_RESULT__" + json.dumps(out, ensure_ascii=False))
"""
    t0 = time.perf_counter()
    try:
        proc = subprocess.run(
            [
                py_exe,
                "-c",
                driver,
                str(shadow_dir),
                date_str,
                "1" if dry_run_stage1 else "0",
                spec.runner or "",
                spec.goal or "",
                str(use_lookback_hours),
            ],
            cwd=str(shadow_dir),
            env=env,
            capture_output=True,
            text=True,
            timeout=max(30, int(timeout_seconds)),
        )
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "error": f"shadow replay timed out after {timeout_seconds}s",
            "duration_s": round(time.perf_counter() - t0, 2),
        }
    except OSError as exc:
        return {
            "ok": False,
            "error": f"failed to launch shadow subprocess ({py_exe}): {exc}",
            "duration_s": round(time.perf_counter() - t0, 2),
        }

    duration_s = round(time.perf_counter() - t0, 2)
    marker = "__SHADOW_RESULT__"
    parsed: dict[str, Any] | None = None
    for line in reversed(proc.stdout.splitlines()):
        if line.startswith(marker):
            try:
                parsed = json.loads(line[len(marker) :])
            except ValueError:
                parsed = None
            break

    if proc.returncode != 0 or parsed is None:
        err_tail = (proc.stderr or proc.stdout or "").strip()[-400:]
        return {
            "ok": False,
            "error": f"exit={proc.returncode}: {err_tail}",
            "duration_s": duration_s,
        }
    return {**parsed, "duration_s": duration_s}


def _extract_shadow_brief_and_plan(shadow_dir: Path, date_str: str) -> tuple[set[str], dict[str, str]]:
    run_dir = shadow_dir / "dream_runs" / f"daily-{date_str}"
    valid_evs: set[str] = set()
    plan_actions: dict[str, str] = {}
    if run_dir.is_symlink() or not run_dir.is_dir():
        return valid_evs, plan_actions
    m_path = run_dir / "manifest.json"
    if not m_path.is_symlink() and m_path.is_file():
        with contextlib.suppress(OSError, ValueError):
            m = json.loads(m_path.read_text(encoding="utf-8"))
            if isinstance(m, dict):
                valid_evs = {str(e) for e in (m.get("valid_evidence_ids") or []) if str(e).strip()}
    p_path = run_dir / "plan.json"
    if not p_path.is_symlink() and p_path.is_file():
        with contextlib.suppress(OSError, ValueError):
            p = json.loads(p_path.read_text(encoding="utf-8"))
            if isinstance(p, dict):
                for row in p.get("episode_plan") or []:
                    if isinstance(row, dict) and row.get("episode_id"):
                        plan_actions[str(row["episode_id"])] = str(row.get("action") or "")
    return valid_evs, plan_actions


def run_shadow_version_comparison(
    data_dir: Path,
    *,
    date: str,
    candidates: list[CandidateSpec],
    rerun_baseline: bool = False,
    dry_run_stage1: bool = False,
    timeout_seconds: int = 360,
    keep_shadow_dir: bool = False,
) -> dict[str, Any]:
    """Run isolated shadow comparison of candidate extraction versions against owner's reviews."""
    valid_date = validate_review_date(date)
    root = Path(data_dir).expanduser()
    review_state = load_day_review(root, valid_date)
    if not (review_state.get("items") or {}):
        raise ValueError(
            f"{valid_date} 尚未有人工评阅标注，请先在 /daily-review?date={valid_date} 评价当前正式版本后再跑多版本对比。"
        )

    recall_ep_ids = [
        str(rec.get("target_id"))
        for rec in (review_state.get("items") or {}).values()
        if isinstance(rec, dict) and rec.get("item_kind") == "skipped_episode" and rec.get("target_id")
    ]
    ep_raw_map = _load_episode_raw_map(root, recall_ep_ids)

    baseline_brief_evs, baseline_plan_actions = _extract_shadow_brief_and_plan(root, valid_date)
    baseline_payload = get_daily_review_payload(root, date=valid_date, refresh=False, persist_snapshot=False)

    all_candidates = list(candidates)
    if rerun_baseline:
        all_candidates.insert(0, CandidateSpec(label="shadow:current", kind="current"))

    results: list[dict[str, Any]] = []
    base_tmp = Path(tempfile.mkdtemp(prefix=f"rm-shadow-cmp-{valid_date}-"))
    try:
        # In dry_run_stage1 when production manifest.json is absent, compute apples-to-apples Stage-1 baseline in shadow
        if dry_run_stage1 and not baseline_brief_evs:
            base_shadow = base_tmp / "00_baseline_stage1"
            base_slice = materialize_shadow_hub_for_date(root, base_shadow, valid_date)
            base_dry = _run_candidate_in_shadow(
                CandidateSpec(label="active:production", kind="current"),
                base_shadow,
                valid_date,
                manifest_window_start_ms=base_slice.get("manifest_window_start_ms"),
                dry_run_stage1=True,
                timeout_seconds=timeout_seconds,
            )
            if base_dry.get("ok"):
                baseline_brief_evs = {
                    str(e) for e in (base_dry.get("brief_valid_evidence_ids") or [])
                }

        # Include reverted items on production baseline so owner-reverted traps still count as baseline failures (H3)
        baseline_score = score_snapshot_against_reviews(
            label="active:production",
            date_str=valid_date,
            review_state=review_state,
            candidate_snapshot=baseline_payload,
            episode_raw_map=ep_raw_map,
            stage1_brief_evidence_ids=baseline_brief_evs or None,
            stage1_plan_actions=baseline_plan_actions,
            include_reverted=True,
        )

        for idx, spec in enumerate(all_candidates):
            safe_slug = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in spec.label)[:40] or f"cand_{idx}"
            cand_shadow = base_tmp / f"{idx + 1:02d}_{safe_slug}"
            slice_info = materialize_shadow_hub_for_date(
                root,
                cand_shadow,
                valid_date,
                skill_path=spec.skill_path,
            )
            run_res = _run_candidate_in_shadow(
                spec,
                cand_shadow,
                valid_date,
                manifest_window_start_ms=slice_info.get("manifest_window_start_ms"),
                dry_run_stage1=dry_run_stage1,
                timeout_seconds=timeout_seconds,
            )
            if not run_res.get("ok"):
                err_card = {
                    "label": spec.label,
                    "kind": spec.kind,
                    "repo_dir": str(spec.repo_dir) if spec.repo_dir else None,
                    "skill_path": str(spec.skill_path) if spec.skill_path else None,
                    "duration_s": run_res.get("duration_s", 0.0),
                    "slice_info": slice_info,
                    "error": run_res.get("error") or run_res.get("message") or "unknown error",
                    "recommendation": evaluate_promotion_verdict(
                        baseline_score,
                        {"error": run_res.get("error") or run_res.get("message") or "run failed"},
                        dry_run_stage1=dry_run_stage1,
                    ),
                }
                results.append(err_card)
                continue

            if dry_run_stage1:
                brief_evs = {str(e) for e in (run_res.get("brief_valid_evidence_ids") or [])}
                plan_actions: dict[str, str] = {}
                cand_snap = _build_snapshot_from_hub(cand_shadow, valid_date)
            else:
                brief_evs, plan_actions = _extract_shadow_brief_and_plan(cand_shadow, valid_date)
                cand_snap = _build_snapshot_from_hub(cand_shadow, valid_date)

            score = score_snapshot_against_reviews(
                label=spec.label,
                date_str=valid_date,
                review_state=review_state,
                candidate_snapshot=cand_snap,
                episode_raw_map=ep_raw_map,
                stage1_brief_evidence_ids=brief_evs or None,
                stage1_plan_actions=plan_actions,
                include_reverted=False,
            )
            rec = evaluate_promotion_verdict(
                baseline_score,
                score,
                dry_run_stage1=dry_run_stage1,
            )
            results.append(
                {
                    **score,
                    "kind": spec.kind,
                    "repo_dir": str(spec.repo_dir) if spec.repo_dir else None,
                    "skill_path": str(spec.skill_path) if spec.skill_path else None,
                    "duration_s": run_res.get("duration_s", 0.0),
                    "slice_info": slice_info,
                    "recommendation": rec,
                }
            )
    finally:
        if not keep_shadow_dir:
            shutil.rmtree(base_tmp, ignore_errors=True)

    ts = now_ms()
    report = {
        "schema_version": 1,
        "date": valid_date,
        "compared_at_ms": ts,
        "mode": "dry_run_stage1" if dry_run_stage1 else "full_shadow_replay",
        "baseline": baseline_score,
        "candidates": results,
    }
    md = render_comparison_markdown(report)
    report_id = f"{valid_date}-{ts}"
    comp_dir = _comparisons_dir(root)
    with _IO_LOCK, exclusive_file_lock(_lock_path(root)):
        atomic_write_json(comp_dir / f"{report_id}.json", report, mode=0o600)
        atomic_write_text(comp_dir / f"{report_id}.md", md, mode=0o600)

    report["report_id"] = report_id
    report["report_json_path"] = str(comp_dir / f"{report_id}.json")
    report["report_md_path"] = str(comp_dir / f"{report_id}.md")
    report["markdown"] = md
    return report


def list_recent_comparisons(data_dir: Path, *, limit: int = 10) -> list[dict[str, Any]]:
    """Read-only listing of saved shadow comparison reports (zero directory/lockfile creation on empty hub)."""
    comp_dir = _comparisons_dir_path(data_dir)
    if comp_dir.is_symlink() or not comp_dir.is_dir():
        return []
    out: list[dict[str, Any]] = []
    lock_file = Path(data_dir).expanduser() / "eval" / "daily_reviews" / ".daily_review.lock"
    with _IO_LOCK:
        ctx = exclusive_file_lock(lock_file) if (not lock_file.is_symlink() and lock_file.parent.is_dir()) else contextlib.nullcontext()
        with ctx:
            files = sorted(
                (p for p in comp_dir.glob("*.json") if not p.is_symlink() and p.is_file()),
                key=lambda p: p.name,
                reverse=True,
            )
            for p in files[: max(1, min(limit, 50))]:
                try:
                    raw = json.loads(p.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if not isinstance(raw, dict):
                    continue
                base = raw.get("baseline") if isinstance(raw.get("baseline"), dict) else {}
                cands_raw = raw.get("candidates") if isinstance(raw.get("candidates"), list) else []
                cands_clean: list[dict[str, Any]] = []
                for c in cands_raw:
                    if not isinstance(c, dict):
                        continue
                    rec = c.get("recommendation") if isinstance(c.get("recommendation"), dict) else {}
                    cands_clean.append(
                        {
                            "label": c.get("label"),
                            "verdict": rec.get("verdict"),
                            "reasons": rec.get("reasons") if isinstance(rec.get("reasons"), list) else [],
                            "positive_keep_rate": c.get("positive_keep_rate"),
                            "trap_elimination_rate": c.get("trap_elimination_rate"),
                            "recall_recovery_rate": c.get("recall_recovery_rate"),
                            "avg_claim_support_rate": c.get("avg_claim_support_rate"),
                            "duration_s": c.get("duration_s"),
                            "error": c.get("error"),
                        }
                    )
                out.append(
                    {
                        "report_id": p.stem,
                        "date": raw.get("date"),
                        "compared_at_ms": raw.get("compared_at_ms"),
                        "mode": raw.get("mode"),
                        "baseline": {
                            "label": base.get("label"),
                            "positive_keep_rate": base.get("positive_keep_rate"),
                            "trap_elimination_rate": base.get("trap_elimination_rate"),
                            "recall_recovery_rate": base.get("recall_recovery_rate"),
                        },
                        "candidates": cands_clean,
                    }
                )
    return out


def _md_cell(val: Any) -> str:
    return re.sub(r"\s+", " ", str(val or "")).replace("|", "\\|").replace("`", "'").strip()


def render_comparison_markdown(report: dict[str, Any]) -> str:
    """Render a concise Chinese Markdown scorecard comparing candidate versions vs baseline."""
    date_str = _md_cell(report.get("date") or "")
    mode = str(report.get("mode") or "full_shadow_replay")
    is_stage1 = mode == "dry_run_stage1"
    base = report.get("baseline") if isinstance(report.get("baseline"), dict) else {}
    cands = report.get("candidates") if isinstance(report.get("candidates"), list) else []

    def _fmt_ratio(num: Any, den: Any) -> str:
        n = int(num or 0)
        d = int(den or 0)
        if d <= 0:
            return "—"
        return f"{n}/{d} ({n / d * 100:.0f}%)"

    b_sup_pct = f"{_float_or(base.get('avg_claim_support_rate'), 1.0) * 100:.1f}%"
    lines = [
        f"# Raw Memory 多版本离线影子对比报告（{date_str}）",
        "",
        f"- **基准测试集**：基于用户对当前正式版本 `{date_str}` 的真实评阅（正样本 `{base.get('positives_total', 0)}` · 负样本陷阱 `{base.get('traps_total', 0)}` · 漏提召回目标 `{base.get('recall_targets_total', 0)}`）",
        f"- **对比模式**：`{_md_cell(mode)}`（完全在隔离影子库运行，零污染正式 `hub.sqlite3`）",
        "",
        "| 版本 | 正样本保真 | 陷阱拦截（去噪/防脑补） | 漏提召回修复 | Stage-1 进 Brief | 声明支持率 | 自动告警 | 耗时 | 建议 |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
        f"| **{_md_cell(base.get('label', 'active:production'))}** (基线) | {_fmt_ratio(base.get('positives_kept'), base.get('positives_total'))} | {_fmt_ratio(base.get('traps_eliminated'), base.get('traps_total'))} | {_fmt_ratio(base.get('recall_captured'), base.get('recall_targets_total'))} | {_fmt_ratio(base.get('recall_promoted_stage1'), base.get('recall_targets_total'))} | {b_sup_pct} | {base.get('auto_alert_count', 0)} | — | BASELINE |",
    ]

    for c in cands:
        if not isinstance(c, dict):
            continue
        rec = c.get("recommendation") if isinstance(c.get("recommendation"), dict) else {}
        lbl = _md_cell(c.get("label") or "")
        verdict = _md_cell(rec.get("verdict") or "HOLD")
        if c.get("error"):
            lines.append(
                f"| `{lbl}` | — | — | — | — | — | — | {c.get('duration_s', 0)}s | **HOLD** (失败) |"
            )
            continue
        if is_stage1:
            lines.append(
                f"| `{lbl}` | — | — | — | {_fmt_ratio(c.get('recall_promoted_stage1'), c.get('recall_targets_total'))} | — | — | {c.get('duration_s', 0)}s | **{verdict}** |"
            )
        else:
            c_sup_pct = f"{_float_or(c.get('avg_claim_support_rate'), 1.0) * 100:.1f}%"
            lines.append(
                f"| `{lbl}` | {_fmt_ratio(c.get('positives_kept'), c.get('positives_total'))} | {_fmt_ratio(c.get('traps_eliminated'), c.get('traps_total'))} | {_fmt_ratio(c.get('recall_captured'), c.get('recall_targets_total'))} | {_fmt_ratio(c.get('recall_promoted_stage1'), c.get('recall_targets_total'))} | {c_sup_pct} | {c.get('auto_alert_count', 0)} | {c.get('duration_s', 0)}s | **{verdict}** |"
            )

    lines.append("")
    for c in cands:
        if not isinstance(c, dict):
            continue
        rec = c.get("recommendation") if isinstance(c.get("recommendation"), dict) else {}
        lbl = _md_cell(c.get("label") or "")
        verdict = _md_cell(rec.get("verdict") or "HOLD")
        lines.append(f"## 候选版本：`{lbl}` → **{verdict}**")
        for reason in rec.get("reasons") or []:
            lines.append(f"- {_md_cell(reason)}")
        if c.get("error"):
            lines.append(f"- 错误详情：`{_md_cell(c['error'])}`")
            lines.append("")
            continue
        if not is_stage1:
            dropped = [d for d in (c.get("positive_details") or []) if not d["kept"]]
            if dropped:
                lines.append(
                    f"- **回退正样本（{len(dropped)} 条）**：" + "；".join(_md_cell(d["title"]) for d in dropped)
                )
            fixed_traps = [d for d in (c.get("trap_details") or []) if d["eliminated"]]
            still_traps = [d for d in (c.get("trap_details") or []) if not d["eliminated"]]
            lines.append(
                f"- **陷阱拦截明细**：已消除/修复 `{len(fixed_traps)}` 条，仍残留 `{len(still_traps)}` 条"
            )
        recovered_rec = [d for d in (c.get("recall_details") or []) if d["captured_l3"]]
        stage1_rec = [d for d in (c.get("recall_details") or []) if d["promoted_stage1"] and not d["captured_l3"]]
        missed_rec = [d for d in (c.get("recall_details") or []) if not d["promoted_stage1"]]
        lines.append(
            f"- **漏提召回明细**：已进 L3 `{len(recovered_rec)}` 条，仅进 Stage-1/规划 `{len(stage1_rec)}` 条，仍漏提 `{len(missed_rec)}` 条"
        )
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"
