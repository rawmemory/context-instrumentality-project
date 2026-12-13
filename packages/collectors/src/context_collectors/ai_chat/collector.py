"""Incremental auto-discovering AI Chat Collector across macOS local Agent stores."""

from __future__ import annotations

import os
import re
import stat
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from context_hub.models import RawEventIn

from ..runtime import (
    CheckpointBackend,
    HubSink,
    SyncReport,
    read_incremental_jsonl,
)
from .parsers import (
    parse_antigravity_records,
    parse_claude_code_records,
    parse_codex_file,
    parse_cursor_db,
    parse_deepseek_records,
    parse_gemini_session_file,
    parse_opencode_db,
    parse_workbuddy_or_qclaw_records,
)

_CODEX_SESSION_UUID_RE = re.compile(r"([0-9a-fA-F-]{36})\.jsonl(?:\.zstd?)?$")


@dataclass
class AIChatPaths:
    antigravity_brain: Path | None = None
    antigravity_extra_brains: tuple[Path, ...] = ()
    antigravity_session_roots: tuple[Path, ...] = ()
    codex_sessions: Path | None = None
    codex_archived: Path | None = None
    claude_projects: Path | None = None
    cursor_global_db: Path | None = None
    cursor_workspaces: Path | None = None
    opencode_db: Path | None = None
    gemini_cli_dir: Path | None = None
    workbuddy_dir: Path | None = None
    qclaw_dir: Path | None = None
    deepseek_dir: Path | None = None
    enabled_providers: set[str] = field(
        default_factory=lambda: {
            "antigravity",
            "codex",
            "claude",
            "cursor",
            "opencode",
            "gemini_cli",
            "workbuddy",
            "qclaw",
            "deepseek",
        }
    )


def discover_default_paths(home: Path | None = None) -> AIChatPaths:
    h = (home or Path.home()).expanduser()
    cursor_user = h / "Library" / "Application Support" / "Cursor" / "User"

    def _env_or(env_key: str, default: Path) -> Path:
        val = os.environ.get(env_key)
        return Path(val).expanduser() if val else default

    antigravity_env = os.environ.get("CONTEXT_ANTIGRAVITY_BRAIN_DIR")
    antigravity_brain = (
        Path(antigravity_env).expanduser()
        if antigravity_env
        else (h / ".gemini" / "antigravity" / "brain")
    )
    extra_brains_env = os.environ.get("CONTEXT_ANTIGRAVITY_EXTRA_BRAIN_DIRS", "").strip()
    antigravity_extra_brains = tuple(
        Path(part.strip()).expanduser()
        for part in extra_brains_env.split(os.pathsep)
        if part.strip()
    )
    session_roots_raw = os.environ.get("CONTEXT_ANTIGRAVITY_SESSION_ROOTS")
    if session_roots_raw is not None:
        antigravity_session_roots = tuple(
            Path(part.strip()).expanduser()
            for part in session_roots_raw.split(os.pathsep)
            if part.strip()
        )
    elif antigravity_env:
        antigravity_session_roots = ()
    else:
        antigravity_session_roots = (
            h / "Library" / "Application Support" / "orca" / "agy-sessions",
            h / ".config" / "orca" / "agy-sessions",
        )
    codex_sessions_env = os.environ.get("CONTEXT_CODEX_SESSIONS_DIR")
    codex_sessions = (
        Path(codex_sessions_env).expanduser()
        if codex_sessions_env
        else (h / ".codex" / "sessions")
    )
    codex_archived_default = codex_sessions.parent / "archived_sessions"

    if antigravity_env:
        if antigravity_brain.name == "brain" and antigravity_brain.parent.name == "antigravity":
            gemini_cli_default = antigravity_brain.parent.parent / "tmp"
        else:
            gemini_cli_default = antigravity_brain.parent / "gemini_tmp"
    else:
        gemini_cli_default = h / ".gemini" / "tmp"

    return AIChatPaths(
        antigravity_brain=antigravity_brain,
        antigravity_extra_brains=antigravity_extra_brains,
        antigravity_session_roots=antigravity_session_roots,
        codex_sessions=codex_sessions,
        codex_archived=_env_or("CONTEXT_CODEX_ARCHIVED_SESSIONS_DIR", codex_archived_default),
        claude_projects=_env_or("CONTEXT_CLAUDE_PROJECTS_DIR", h / ".claude" / "projects"),
        cursor_global_db=_env_or(
            "CONTEXT_CURSOR_GLOBAL_DB", cursor_user / "globalStorage" / "state.vscdb"
        ),
        cursor_workspaces=_env_or(
            "CONTEXT_CURSOR_WORKSPACES_DIR", cursor_user / "workspaceStorage"
        ),
        opencode_db=_env_or(
            "CONTEXT_OPENCODE_DB", h / ".local" / "share" / "opencode" / "opencode.db"
        ),
        gemini_cli_dir=_env_or("CONTEXT_GEMINI_CLI_DIR", gemini_cli_default),
        workbuddy_dir=_env_or("CONTEXT_WORKBUDDY_DIR", h / ".workbuddy"),
        qclaw_dir=_env_or("CONTEXT_QCLAW_DIR", h / ".qclaw" / "agents"),
        deepseek_dir=_env_or("CONTEXT_DEEPSEEK_DIR", h / ".deepseek" / "sessions"),
    )


class AIChatCollector:
    """Incrementally syncs local AI coding & chat transcripts into Context Hub v2."""

    name = "ai_chat"
    source = "ai_chat"

    def __init__(
        self,
        paths: AIChatPaths | None = None,
        *,
        max_files_per_provider: int | None = None,
        since_days: float | None = None,
    ):
        if max_files_per_provider is not None and max_files_per_provider < 0:
            raise ValueError("max_files_per_provider must be >= 0 or None")
        if since_days is not None and since_days < 0:
            raise ValueError("since_days must be >= 0 or None")
        self.paths = paths or discover_default_paths()
        self.max_files_per_provider = max_files_per_provider
        self.since_days = since_days

    def _cutoff_ns(self) -> int | None:
        if self.since_days is None:
            return None
        return time.time_ns() - int(self.since_days * 86_400 * 1_000_000_000)

    @staticmethod
    def _db_freshness(db_path: Path) -> tuple[int, int, int, int, int, int] | None:
        st = db_path.stat()
        wal_ino = 0
        wal_size = 0
        wal_mtime_ns = 0
        wal_path = Path(f"{db_path}-wal")
        try:
            wst = os.stat(wal_path)
            if wst.st_size > 0:
                wal_ino = wst.st_ino
                wal_size = wst.st_size
                wal_mtime_ns = wst.st_mtime_ns
        except FileNotFoundError:
            pass
        except OSError:
            return None
        return st.st_ino, st.st_size, st.st_mtime_ns, wal_ino, wal_size, wal_mtime_ns

    @staticmethod
    def _stat_matches_checkpoint(
        cp: dict[str, Any] | None,
        *,
        inode: int,
        file_size: int,
        mtime_ns: int,
        require_full_offset: bool = False,
        wal_ino: int | None = None,
        wal_size: int | None = None,
        wal_mtime_ns: int | None = None,
    ) -> bool:
        if not cp:
            return False
        if (
            int(cp.get("inode") or 0) != inode
            or int(cp.get("file_size") or 0) != file_size
            or int(cp.get("mtime_ns") or 0) != mtime_ns
        ):
            return False
        if require_full_offset and int(cp.get("byte_offset") or 0) != file_size:
            return False
        if wal_size is not None and wal_mtime_ns is not None:
            cursor = cp.get("cursor") or {}
            if (
                int(cursor.get("wal_size") or 0) != wal_size
                or int(cursor.get("wal_mtime_ns") or 0) != wal_mtime_ns
            ):
                return False
            if wal_ino is not None and int(cursor.get("wal_ino") or 0) != wal_ino:
                return False
        return True

    def _db_within_since_days(self, db_path: Path) -> bool:
        cutoff_ns = self._cutoff_ns()
        if cutoff_ns is None:
            return True
        try:
            fresh = self._db_freshness(db_path)
        except OSError:
            return False
        if fresh is None:
            return True
        _ino, _sz, mtime_ns, _wino, _wsz, wal_mtime_ns = fresh
        return max(mtime_ns, wal_mtime_ns) >= cutoff_ns

    def _iter_antigravity_brain_roots(self) -> list[Path]:
        # User-configured top-level roots may be symlinks (follow_symlinks=True), while all
        # discovered child entries under session roots must be real directories (follow_symlinks=False).
        candidates: list[tuple[Path, bool]] = []
        if self.paths.antigravity_brain:
            candidates.append((self.paths.antigravity_brain, True))
        for extra in self.paths.antigravity_extra_brains:
            candidates.append((extra, True))
        for sroot in self.paths.antigravity_session_roots:
            if not sroot or not sroot.is_dir():
                continue
            try:
                with os.scandir(sroot) as it:
                    children = sorted(
                        (e for e in it if e.is_dir(follow_symlinks=False)),
                        key=lambda e: e.name,
                    )
            except OSError:
                continue
            for entry in children:
                try:
                    brain_dir = Path(entry.path) / "brain"
                    st_b = os.stat(brain_dir, follow_symlinks=False)
                    if stat.S_ISDIR(st_b.st_mode):
                        candidates.append((brain_dir, False))
                except OSError:
                    continue

        roots: list[Path] = []
        seen_dirs: set[tuple[int, int]] = set()
        for root, follow_root_link in candidates:
            try:
                st_r = os.stat(root, follow_symlinks=follow_root_link)
            except OSError:
                continue
            if not stat.S_ISDIR(st_r.st_mode):
                continue
            key = (st_r.st_dev, st_r.st_ino)
            if key in seen_dirs:
                continue
            seen_dirs.add(key)
            roots.append(root)
        return roots

    def _scan_antigravity_entries(self) -> tuple[list[tuple[int, int, int, str, Path]], int]:
        roots = self._iter_antigravity_brain_roots()
        if not roots:
            return [], 0
        entries: list[tuple[int, int, int, str, Path]] = []
        seen_files: set[tuple[int, int]] = set()
        for root in roots:
            try:
                with os.scandir(root) as it:
                    conv_dirs = sorted(
                        (e for e in it if e.is_dir(follow_symlinks=False)),
                        key=lambda e: e.name,
                    )
            except OSError:
                continue
            for conv_entry in conv_dirs:
                sys_gen_dir = os.path.join(conv_entry.path, ".system_generated")
                logs_dir = os.path.join(sys_gen_dir, "logs")
                if os.path.islink(sys_gen_dir) or os.path.islink(logs_dir):
                    continue
                target = os.path.join(logs_dir, "transcript.jsonl")
                try:
                    st = os.stat(target, follow_symlinks=False)
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                fkey = (st.st_dev, st.st_ino)
                if fkey in seen_files:
                    continue
                seen_files.add(fkey)
                entries.append(
                    (st.st_mtime_ns, st.st_ino, st.st_size, conv_entry.name, Path(target))
                )
        total = len(entries)
        entries.sort(key=lambda item: item[0], reverse=True)
        cutoff_ns = self._cutoff_ns()
        if cutoff_ns is not None:
            entries = [item for item in entries if item[0] >= cutoff_ns]
        if self.max_files_per_provider is not None:
            entries = entries[: self.max_files_per_provider]
        return entries, total

    def _discover_antigravity_files(self) -> tuple[list[tuple[str, Path]], int]:
        entries, total = self._scan_antigravity_entries()
        return [(conv_id, p) for _, _, _, conv_id, p in entries], total

    def _list_antigravity_files(self) -> list[tuple[str, Path]]:
        files, _ = self._discover_antigravity_files()
        return files

    def _scan_suffix_entries(
        self, root: Path | None, suffixes: tuple[str, ...]
    ) -> tuple[list[tuple[int, int, int, Path]], int]:
        if not root or not root.is_dir():
            return [], 0
        entries: list[tuple[int, int, int, Path]] = []
        stack: list[str] = [str(root)]
        while stack:
            cur = stack.pop()
            try:
                with os.scandir(cur) as it:
                    for entry in it:
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                stack.append(entry.path)
                            elif entry.name.endswith(suffixes) and entry.is_file(follow_symlinks=False):
                                st = entry.stat(follow_symlinks=False)
                                entries.append((st.st_mtime_ns, st.st_ino, st.st_size, Path(entry.path)))
                        except OSError:
                            continue
            except OSError:
                continue
        total = len(entries)
        entries.sort(key=lambda item: item[0], reverse=True)
        cutoff_ns = self._cutoff_ns()
        if cutoff_ns is not None:
            entries = [item for item in entries if item[0] >= cutoff_ns]
        if self.max_files_per_provider is not None:
            entries = entries[: self.max_files_per_provider]
        return entries, total

    def _discover_glob_files(
        self, root: Path | None, patterns: tuple[str, ...]
    ) -> tuple[list[Path], int]:
        if patterns and all(pat.startswith("**/*.") for pat in patterns):
            suffixes = tuple(pat[4:] for pat in patterns)
            entries, total = self._scan_suffix_entries(root, suffixes)
            return [p for _, _, _, p in entries], total
        if not root or not root.is_dir():
            return [], 0
        seen: set[Path] = set()
        glob_entries: list[tuple[int, Path]] = []
        for pat in patterns:
            for p in root.glob(pat):
                if p in seen or not p.is_file() or p.is_symlink():
                    continue
                seen.add(p)
                try:
                    mtime_ns = p.stat().st_mtime_ns
                except OSError:
                    continue
                glob_entries.append((mtime_ns, p))
        total = len(glob_entries)
        glob_entries.sort(key=lambda item: item[0], reverse=True)
        cutoff_ns = self._cutoff_ns()
        if cutoff_ns is not None:
            glob_entries = [item for item in glob_entries if item[0] >= cutoff_ns]
        if self.max_files_per_provider is not None:
            glob_entries = glob_entries[: self.max_files_per_provider]
        return [p for _, p in glob_entries], total

    def _list_glob_files(self, root: Path | None, patterns: tuple[str, ...]) -> list[Path]:
        files, _ = self._discover_glob_files(root, patterns)
        return files

    def _scan_codex_entries(self) -> tuple[list[tuple[int, int, int, Path]], int, int]:
        """Discover Codex rollouts across both active `sessions` and `archived_sessions`.

        Deduplicates overlapping session UUIDs (preferring active sessions, then newest mtime)
        so archiving a rollout never collides or duplicates turns.
        """
        suffixes = (".jsonl", ".jsonl.zst", ".jsonl.zstd")
        raw_active = self._scan_suffix_entries_unfiltered(self.paths.codex_sessions, suffixes)
        raw_archived = self._scan_suffix_entries_unfiltered(self.paths.codex_archived, suffixes)

        by_key: dict[str, tuple[int, int, int, Path, bool]] = {}
        for is_archived, batch in ((False, raw_active), (True, raw_archived)):
            for mtime_ns, st_ino, st_size, path in batch:
                m = _CODEX_SESSION_UUID_RE.search(path.name)
                dedup_key = f"uuid:{m.group(1).lower()}" if m else f"path:{path}"
                prev = by_key.get(dedup_key)
                if prev is None:
                    by_key[dedup_key] = (mtime_ns, st_ino, st_size, path, is_archived)
                elif prev[4] and not is_archived:
                    # Active session supersedes archived copy
                    by_key[dedup_key] = (mtime_ns, st_ino, st_size, path, is_archived)
                elif prev[4] == is_archived and mtime_ns > prev[0]:
                    by_key[dedup_key] = (mtime_ns, st_ino, st_size, path, is_archived)

        merged = list(by_key.values())
        total = len(merged)
        archived_total = sum(1 for item in merged if item[4])
        merged.sort(key=lambda item: item[0], reverse=True)
        cutoff_ns = self._cutoff_ns()
        if cutoff_ns is not None:
            merged = [item for item in merged if item[0] >= cutoff_ns]
        if self.max_files_per_provider is not None:
            merged = merged[: self.max_files_per_provider]
        return [(m, i, s, p) for m, i, s, p, _ in merged], total, archived_total

    def _scan_suffix_entries_unfiltered(
        self, root: Path | None, suffixes: tuple[str, ...]
    ) -> list[tuple[int, int, int, Path]]:
        if not root or not root.is_dir():
            return []
        entries: list[tuple[int, int, int, Path]] = []
        stack: list[str] = [str(root)]
        while stack:
            cur = stack.pop()
            try:
                with os.scandir(cur) as it:
                    for entry in it:
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                stack.append(entry.path)
                            elif entry.name.endswith(suffixes) and entry.is_file(follow_symlinks=False):
                                st = entry.stat(follow_symlinks=False)
                                entries.append((st.st_mtime_ns, st.st_ino, st.st_size, Path(entry.path)))
                        except OSError:
                            continue
            except OSError:
                continue
        return entries

    def _scan_gemini_cli_entries(self) -> tuple[list[tuple[int, int, int, Path]], int]:
        """Discover local Gemini CLI `chats/session-*.json` files under `~/.gemini/tmp`."""
        root = self.paths.gemini_cli_dir
        if not root or not root.is_dir():
            return [], 0
        entries: list[tuple[int, int, int, Path]] = []
        stack: list[tuple[str, int]] = [(str(root), 0)]
        while stack:
            cur, depth = stack.pop()
            if depth > 4:
                continue
            cur_name = os.path.basename(cur)
            try:
                with os.scandir(cur) as it:
                    for entry in it:
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                stack.append((entry.path, depth + 1))
                            elif (
                                cur_name == "chats"
                                and entry.name.startswith("session-")
                                and entry.name.endswith(".json")
                                and entry.is_file(follow_symlinks=False)
                            ):
                                st = entry.stat(follow_symlinks=False)
                                entries.append((st.st_mtime_ns, st.st_ino, st.st_size, Path(entry.path)))
                        except OSError:
                            continue
            except OSError:
                continue
        total = len(entries)
        entries.sort(key=lambda item: item[0], reverse=True)
        cutoff_ns = self._cutoff_ns()
        if cutoff_ns is not None:
            entries = [item for item in entries if item[0] >= cutoff_ns]
        if self.max_files_per_provider is not None:
            entries = entries[: self.max_files_per_provider]
        return entries, total

    def doctor(self) -> dict[str, Any]:
        checks: dict[str, Any] = {}
        p = self.paths
        ag, ag_total = self._discover_antigravity_files()
        ag_roots = self._iter_antigravity_brain_roots()
        extra_ag_roots = [
            str(r) for r in ag_roots if not p.antigravity_brain or r != p.antigravity_brain
        ]
        ag_check: dict[str, Any] = {
            "path": str(p.antigravity_brain) if p.antigravity_brain else None,
            "available": ag_total > 0,
            "files": len(ag),
            "total_files": ag_total,
        }
        if extra_ag_roots:
            ag_check["extra_paths"] = extra_ag_roots
        checks["antigravity"] = ag_check
        codex_entries, codex_total, codex_archived_total = self._scan_codex_entries()
        checks["codex"] = {
            "path": str(p.codex_sessions) if p.codex_sessions else None,
            "archived_path": str(p.codex_archived) if p.codex_archived else None,
            "available": codex_total > 0,
            "files": len(codex_entries),
            "total_files": codex_total,
            "archived_files": codex_archived_total,
        }
        claude, claude_total = self._discover_glob_files(p.claude_projects, ("**/*.jsonl",))
        checks["claude"] = {
            "path": str(p.claude_projects) if p.claude_projects else None,
            "available": claude_total > 0,
            "files": len(claude),
            "total_files": claude_total,
        }
        cursor_avail = bool(p.cursor_global_db and p.cursor_global_db.is_file())
        checks["cursor"] = {
            "path": str(p.cursor_global_db) if p.cursor_global_db else None,
            "available": cursor_avail,
        }
        if cursor_avail and self.since_days is not None and p.cursor_global_db is not None:
            checks["cursor"]["within_since_days"] = self._db_within_since_days(p.cursor_global_db)
        opencode_avail = bool(p.opencode_db and p.opencode_db.is_file())
        checks["opencode"] = {
            "path": str(p.opencode_db) if p.opencode_db else None,
            "available": opencode_avail,
        }
        if opencode_avail and self.since_days is not None and p.opencode_db is not None:
            checks["opencode"]["within_since_days"] = self._db_within_since_days(p.opencode_db)
        wb, wb_total = self._discover_glob_files(p.workbuddy_dir, ("**/*.jsonl",))
        checks["workbuddy"] = {
            "path": str(p.workbuddy_dir) if p.workbuddy_dir else None,
            "available": wb_total > 0,
            "files": len(wb),
            "total_files": wb_total,
        }
        qc, qc_total = self._discover_glob_files(p.qclaw_dir, ("**/*.jsonl",))
        checks["qclaw"] = {
            "path": str(p.qclaw_dir) if p.qclaw_dir else None,
            "available": qc_total > 0,
            "files": len(qc),
            "total_files": qc_total,
        }
        ds, ds_total = self._discover_glob_files(p.deepseek_dir, ("**/*.jsonl",))
        checks["deepseek"] = {
            "path": str(p.deepseek_dir) if p.deepseek_dir else None,
            "available": ds_total > 0,
            "files": len(ds),
            "total_files": ds_total,
        }
        gem_entries, gem_total = self._scan_gemini_cli_entries()
        checks["gemini_cli"] = {
            "path": str(p.gemini_cli_dir) if p.gemini_cli_dir else None,
            "available": gem_total > 0,
            "files": len(gem_entries),
            "total_files": gem_total,
        }
        return {
            "collector": self.name,
            "filters": {
                "since_days": self.since_days,
                "max_files_per_provider": self.max_files_per_provider,
            },
            "providers": checks,
        }

    def _emit(self, sink: HubSink, events: list[RawEventIn], report: SyncReport) -> bool:
        if not events:
            return True
        report.events_emitted += len(events)
        res = sink.emit_batch(self.name, events)
        report.add_receipt(res)
        # Only advance checkpoint if events were accepted or safely spooled
        return True

    def _sync_incremental_jsonl(
        self,
        *,
        provider: str,
        path: Path,
        source_key: str,
        error_label: str,
        parse_fn: Any,
        sink: HubSink,
        checkpoints: CheckpointBackend,
        report: SyncReport,
        provider_counts: dict[str, int],
        cp_cache: dict[str, dict[str, Any]] | None = None,
        stat_tuple: tuple[int, int, int] | None = None,
    ) -> None:
        report.sources_scanned += 1
        cp = cp_cache.get(source_key) if cp_cache is not None else checkpoints.get(self.name, source_key)
        if stat_tuple is not None:
            st_mtime_ns, st_ino, st_size = stat_tuple
            if self._stat_matches_checkpoint(
                cp,
                inode=st_ino,
                file_size=st_size,
                mtime_ns=st_mtime_ns,
                require_full_offset=True,
            ):
                report.sources_unchanged += 1
                return
        try:
            while True:
                prev_offset = int((cp or {}).get("byte_offset") or 0)
                batch = read_incremental_jsonl(path, cp)
                report.skipped_errors += batch.skipped_errors
                if batch.unchanged:
                    report.sources_unchanged += 1
                    return
                prev_state = {} if batch.rotated else ((cp or {}).get("cursor") or {}).get("state") or {}
                events, next_state = parse_fn(batch.records, prev_state)
                self._emit(sink, events, report)
                provider_counts[provider] = provider_counts.get(provider, 0) + len(events)
                cp = checkpoints.put(
                    self.name,
                    source_key,
                    inode=batch.inode,
                    file_size=batch.file_size,
                    mtime_ns=batch.mtime_ns,
                    byte_offset=batch.next_offset,
                    cursor={"line_no": batch.next_line_no, "state": next_state},
                )
                if cp_cache is not None:
                    cp_cache[source_key] = cp
                # Continue draining within this pass if the file exceeded the per-batch line cap
                if (
                    len(batch.records) < 5000
                    or batch.next_offset >= batch.file_size
                    or batch.next_offset <= prev_offset
                ):
                    return
        except (OSError, ValueError) as exc:
            report.skipped_errors += 1
            report.errors.append(f"{error_label}: {exc}")

    def sync(self, sink: HubSink, checkpoints: CheckpointBackend) -> SyncReport:
        report = SyncReport(collector=self.name, source=self.source)
        enabled = self.paths.enabled_providers
        provider_counts: dict[str, int] = {}
        get_all = getattr(checkpoints, "get_all", None)
        cp_cache: dict[str, dict[str, Any]] | None = (
            dict(get_all(self.name)) if callable(get_all) else None
        )

        # 1. Antigravity (true incremental JSONL tailing)
        if "antigravity" in enabled:
            ag_entries, _ = self._scan_antigravity_entries()
            for mtime_ns, st_ino, st_size, conv_id, path in ag_entries:
                self._sync_incremental_jsonl(
                    provider="antigravity",
                    path=path,
                    source_key=f"antigravity:{path}",
                    error_label=f"antigravity:{conv_id}",
                    parse_fn=lambda recs, st, cid=conv_id, p=path: parse_antigravity_records(
                        recs, conversation_id=cid, path=p, state=st
                    ),
                    sink=sink,
                    checkpoints=checkpoints,
                    report=report,
                    provider_counts=provider_counts,
                    cp_cache=cp_cache,
                    stat_tuple=(mtime_ns, st_ino, st_size),
                )

        # 2. Codex (incremental byte-offset tailing for `.jsonl`, full parse for `.zst`/`.zstd`, active + archived)
        if "codex" in enabled:
            codex_entries, _, _ = self._scan_codex_entries()
            for mtime_ns, st_ino, st_size, path in codex_entries:
                report.sources_scanned += 1
                source_key = f"codex:{path}"
                cp = cp_cache.get(source_key) if cp_cache is not None else checkpoints.get(self.name, source_key)
                is_compressed = path.suffix in {".zst", ".zstd"}
                try:
                    if self._stat_matches_checkpoint(
                        cp,
                        inode=st_ino,
                        file_size=st_size,
                        mtime_ns=mtime_ns,
                        require_full_offset=not is_compressed,
                    ):
                        report.sources_unchanged += 1
                        continue
                    prev_cursor = (cp or {}).get("cursor") or {}
                    prev_state = prev_cursor.get("state") if isinstance(prev_cursor, dict) else None
                    cp_inode = int((cp or {}).get("inode") or 0)
                    cp_offset = int((cp or {}).get("byte_offset") or 0)
                    can_resume = (
                        not is_compressed
                        and cp is not None
                        and cp_inode == st_ino
                        and 0 < cp_offset <= st_size
                        and isinstance(prev_state, dict)
                        and prev_state.get("format_version") == 1
                    )
                    next_state: dict[str, Any] = {}
                    events = parse_codex_file(
                        path,
                        byte_offset=cp_offset if can_resume else 0,
                        state=prev_state if can_resume else None,
                        state_out=next_state,
                    )
                    self._emit(sink, events, report)
                    provider_counts["codex"] = provider_counts.get("codex", 0) + len(events)
                    raw_next_offset = next_state.get("next_offset")
                    saved_offset = (
                        raw_next_offset
                        if isinstance(raw_next_offset, int)
                        and not isinstance(raw_next_offset, bool)
                        and raw_next_offset >= 0
                        else st_size
                    )
                    persisted_state = {
                        k: v for k, v in next_state.items() if k != "next_offset"
                    }
                    saved_cp = checkpoints.put(
                        self.name,
                        source_key,
                        inode=st_ino,
                        file_size=st_size,
                        mtime_ns=mtime_ns,
                        byte_offset=saved_offset,
                        cursor={"state": persisted_state},
                    )
                    if cp_cache is not None:
                        cp_cache[source_key] = saved_cp
                except (OSError, ValueError) as exc:
                    report.skipped_errors += 1
                    report.errors.append(f"codex:{path.name}: {exc}")

        # 3. Claude Code (true incremental JSONL tailing)
        if "claude" in enabled:
            claude_entries, _ = self._scan_suffix_entries(self.paths.claude_projects, (".jsonl",))
            for mtime_ns, st_ino, st_size, path in claude_entries:
                self._sync_incremental_jsonl(
                    provider="claude",
                    path=path,
                    source_key=f"claude:{path}",
                    error_label=f"claude:{path.name}",
                    parse_fn=lambda recs, st, p=path: parse_claude_code_records(
                        recs, path=p, state=st
                    ),
                    sink=sink,
                    checkpoints=checkpoints,
                    report=report,
                    provider_counts=provider_counts,
                    cp_cache=cp_cache,
                    stat_tuple=(mtime_ns, st_ino, st_size),
                )

        # 4. WorkBuddy & QClaw (true incremental JSONL tailing)
        for prov, root in (
            ("workbuddy", self.paths.workbuddy_dir),
            ("qclaw", self.paths.qclaw_dir),
        ):
            if prov not in enabled:
                continue
            prov_entries, _ = self._scan_suffix_entries(root, (".jsonl",))
            for mtime_ns, st_ino, st_size, path in prov_entries:
                self._sync_incremental_jsonl(
                    provider=prov,
                    path=path,
                    source_key=f"{prov}:{path}",
                    error_label=f"{prov}:{path.name}",
                    parse_fn=lambda recs, st, pr=prov, p=path: parse_workbuddy_or_qclaw_records(
                        pr, recs, path=p, state=st
                    ),
                    sink=sink,
                    checkpoints=checkpoints,
                    report=report,
                    provider_counts=provider_counts,
                    cp_cache=cp_cache,
                    stat_tuple=(mtime_ns, st_ino, st_size),
                )

        # 5. DeepSeek Harness (true incremental JSONL tailing)
        if "deepseek" in enabled:
            ds_entries, _ = self._scan_suffix_entries(self.paths.deepseek_dir, (".jsonl",))
            for mtime_ns, st_ino, st_size, path in ds_entries:
                self._sync_incremental_jsonl(
                    provider="deepseek",
                    path=path,
                    source_key=f"deepseek:{path}",
                    error_label=f"deepseek:{path.name}",
                    parse_fn=lambda recs, st, p=path: parse_deepseek_records(
                        recs, path=p, state=st
                    ),
                    sink=sink,
                    checkpoints=checkpoints,
                    report=report,
                    provider_counts=provider_counts,
                    cp_cache=cp_cache,
                    stat_tuple=(mtime_ns, st_ino, st_size),
                )

        # 6. Cursor global state.vscdb (read-only incremental composer cursor + WAL freshness)
        if (
            "cursor" in enabled
            and self.paths.cursor_global_db
            and self.paths.cursor_global_db.is_file()
            and self._db_within_since_days(self.paths.cursor_global_db)
        ):
            db_path = self.paths.cursor_global_db
            report.sources_scanned += 1
            source_key = f"cursor:{db_path}"
            cp = cp_cache.get(source_key) if cp_cache is not None else checkpoints.get(self.name, source_key)
            try:
                fresh = self._db_freshness(db_path)
                if fresh is not None and self._stat_matches_checkpoint(
                    cp,
                    inode=fresh[0],
                    file_size=fresh[1],
                    mtime_ns=fresh[2],
                    wal_ino=fresh[3],
                    wal_size=fresh[4],
                    wal_mtime_ns=fresh[5],
                ):
                    report.sources_unchanged += 1
                else:
                    seen_counts = ((cp or {}).get("cursor") or {}).get("composer_counts") or {}
                    events, next_counts = parse_cursor_db(
                        db_path,
                        workspaces_dir=self.paths.cursor_workspaces,
                        seen_header_counts=seen_counts,
                    )
                    self._emit(sink, events, report)
                    provider_counts["cursor"] = provider_counts.get("cursor", 0) + len(events)
                    if fresh is not None:
                        st_ino, st_size, st_mtime_ns, wal_ino, wal_size, wal_mtime_ns = fresh
                        saved_cp = checkpoints.put(
                            self.name,
                            source_key,
                            inode=st_ino,
                            file_size=st_size,
                            mtime_ns=st_mtime_ns,
                            cursor={
                                "composer_counts": next_counts,
                                "wal_ino": wal_ino,
                                "wal_size": wal_size,
                                "wal_mtime_ns": wal_mtime_ns,
                            },
                        )
                        if cp_cache is not None:
                            cp_cache[source_key] = saved_cp
                    elif next_counts != seen_counts:
                        saved_cp = checkpoints.put(
                            self.name,
                            source_key,
                            inode=0,
                            file_size=0,
                            mtime_ns=0,
                            cursor={
                                "composer_counts": next_counts,
                                "wal_ino": -1,
                                "wal_size": -1,
                                "wal_mtime_ns": -1,
                            },
                        )
                        if cp_cache is not None:
                            cp_cache[source_key] = saved_cp
            except Exception as exc:  # noqa: BLE001
                report.skipped_errors += 1
                report.errors.append(f"cursor: {exc}")

        # 7. OpenCode SQLite DB (read-only incremental time_created cursor + WAL freshness)
        if (
            "opencode" in enabled
            and self.paths.opencode_db
            and self.paths.opencode_db.is_file()
            and self._db_within_since_days(self.paths.opencode_db)
        ):
            db_path = self.paths.opencode_db
            report.sources_scanned += 1
            source_key = f"opencode:{db_path}"
            cp = cp_cache.get(source_key) if cp_cache is not None else checkpoints.get(self.name, source_key)
            try:
                fresh = self._db_freshness(db_path)
                if fresh is not None and self._stat_matches_checkpoint(
                    cp,
                    inode=fresh[0],
                    file_size=fresh[1],
                    mtime_ns=fresh[2],
                    wal_ino=fresh[3],
                    wal_size=fresh[4],
                    wal_mtime_ns=fresh[5],
                ):
                    report.sources_unchanged += 1
                else:
                    after_ts = int(((cp or {}).get("cursor") or {}).get("max_time_created") or 0)
                    events, next_ts = parse_opencode_db(db_path, after_time_created=after_ts)
                    self._emit(sink, events, report)
                    provider_counts["opencode"] = provider_counts.get("opencode", 0) + len(events)
                    if fresh is not None:
                        st_ino, st_size, st_mtime_ns, wal_ino, wal_size, wal_mtime_ns = fresh
                        saved_cp = checkpoints.put(
                            self.name,
                            source_key,
                            inode=st_ino,
                            file_size=st_size,
                            mtime_ns=st_mtime_ns,
                            cursor={
                                "max_time_created": next_ts,
                                "wal_ino": wal_ino,
                                "wal_size": wal_size,
                                "wal_mtime_ns": wal_mtime_ns,
                            },
                        )
                        if cp_cache is not None:
                            cp_cache[source_key] = saved_cp
                    elif next_ts != after_ts:
                        saved_cp = checkpoints.put(
                            self.name,
                            source_key,
                            inode=0,
                            file_size=0,
                            mtime_ns=0,
                            cursor={
                                "max_time_created": next_ts,
                                "wal_ino": -1,
                                "wal_size": -1,
                                "wal_mtime_ns": -1,
                            },
                        )
                        if cp_cache is not None:
                            cp_cache[source_key] = saved_cp
            except Exception as exc:  # noqa: BLE001
                report.skipped_errors += 1
                report.errors.append(f"opencode: {exc}")

        # 8. Gemini CLI local session JSONs (`~/.gemini/tmp/**/chats/session-*.json`)
        if "gemini_cli" in enabled:
            gem_entries, _ = self._scan_gemini_cli_entries()
            for mtime_ns, st_ino, st_size, path in gem_entries:
                report.sources_scanned += 1
                source_key = f"gemini_cli:{path}"
                cp = cp_cache.get(source_key) if cp_cache is not None else checkpoints.get(self.name, source_key)
                try:
                    if self._stat_matches_checkpoint(
                        cp, inode=st_ino, file_size=st_size, mtime_ns=mtime_ns
                    ):
                        report.sources_unchanged += 1
                        continue
                    prev_seen = ((cp or {}).get("cursor") or {}).get("seen_source_ids") or []
                    events, all_source_ids = parse_gemini_session_file(
                        path,
                        seen_source_ids=prev_seen if isinstance(prev_seen, list) else None,
                    )
                    self._emit(sink, events, report)
                    provider_counts["gemini_cli"] = provider_counts.get("gemini_cli", 0) + len(events)
                    saved_cp = checkpoints.put(
                        self.name,
                        source_key,
                        inode=st_ino,
                        file_size=st_size,
                        mtime_ns=mtime_ns,
                        byte_offset=st_size,
                        cursor={"seen_source_ids": all_source_ids},
                    )
                    if cp_cache is not None:
                        cp_cache[source_key] = saved_cp
                except (OSError, ValueError) as exc:
                    report.skipped_errors += 1
                    report.errors.append(f"gemini_cli:{path.name}: {exc}")

        if report.skipped_errors > 0 and report.created == 0 and report.sources_scanned > 0:
            report.status = "degraded"
        summary = ", ".join(f"{k}:{v}" for k, v in sorted(provider_counts.items())) or "no new turns"
        report.watermark = f"scanned={report.sources_scanned},unchanged={report.sources_unchanged}"
        report.message = f"AI chat sync ({summary}); skipped_errors={report.skipped_errors}"
        return report
