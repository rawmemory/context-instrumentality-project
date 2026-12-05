"""Command-line entry point for Raw Memory Hub (MCP, SessionStart Hook, AutoDream & CLI)."""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
import webbrowser
from pathlib import Path

import uvicorn

from .api import create_app, seed_demo_data
from .curation_rules import build_curator_prompt, build_dream_prompt
from .markdown_sync import MEMORY_INDEX_MAX_LINES
from .mcp_server import default_data_dir, run_stdio_mcp
from .store import HubStore


def _render_hook_context_output(
    data_dir: Path,
    *,
    fmt: str = "plain",
    max_lines: int = MEMORY_INDEX_MAX_LINES,
    max_bytes: int = 12_000,
    include_dream_hint: bool = True,
) -> str:
    """Build SessionStart hook output for Claude Code, Antigravity, or plain stdout.

    Never creates an empty database if not initialized and never raises on empty state,
    ensuring SessionStart hooks are fast (<50ms) and cannot block agent launch.
    """
    root = Path(data_dir).expanduser()
    db_path = root / "hub.sqlite3"
    hot_md = ""
    if db_path.is_file():
        store = HubStore(root)
        try:
            hot_md = store.render_hot_memory_index(
                max_lines=max_lines,
                max_bytes=max_bytes,
                agent=True,
                include_dream_hint=include_dream_hint,
            )
        finally:
            store.close()

    if fmt == "claude":
        if not hot_md.strip():
            return "{}"
        return json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "SessionStart",
                    "additionalContext": hot_md,
                }
            },
            ensure_ascii=False,
        )
    if fmt == "antigravity":
        if not hot_md.strip():
            return "{}"
        return json.dumps(
            {
                "injectSteps": [
                    {
                        "systemMessage": {
                            "systemMessage": hot_md,
                        }
                    }
                ]
            },
            ensure_ascii=False,
        )
    return hot_md


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="raw-memory",
        description="Raw Memory — Local-first personal raw data store, evidence-gated Memory engine & Agent-as-Curator MCP",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=default_data_dir(),
        help="Local Hub data directory (default: ~/.local/share/context-hub-v2)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="Run the HTTP API and Context Workbench UI")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8741)

    mcp = sub.add_parser("mcp", help="Run the stdio MCP server for Antigravity / Claude / Codex / Cursor")
    mcp.add_argument(
        "--profile",
        choices=("compact", "full", "curator"),
        default="compact",
        help="Tool exposure profile: compact (5 Cache-friendly JIT tools, default), full (16 legacy tools), or curator (3 curation tools)",
    )
    mcp.add_argument(
        "--allow-local-only-curation",
        action="store_true",
        help="Permit trusted local Curator Agent to inspect/curate local_only episodes (derived outputs remain local_only)",
    )

    hook_cmd = sub.add_parser(
        "hook-context",
        help="Emit a Prompt-Cache-stable <=200-line SessionStart memory index for Claude Code / Antigravity hooks",
    )
    hook_cmd.add_argument(
        "--format",
        choices=("plain", "claude", "antigravity"),
        default="plain",
        help="Output contract for the host Agent's SessionStart hook",
    )
    hook_cmd.add_argument("--max-lines", type=int, default=MEMORY_INDEX_MAX_LINES)
    hook_cmd.add_argument("--max-bytes", type=int, default=12_000)
    hook_cmd.add_argument(
        "--no-dream-hint",
        action="store_true",
        help="Suppress the static AutoDream consolidation-due notice line",
    )

    dream_st = sub.add_parser(
        "dream-status",
        help="Print AutoDream consolidation gate status, duplicate candidates & stale relative-date warnings",
    )
    dream_st.add_argument("--min-hours", type=float, default=24.0)
    dream_st.add_argument("--min-pending", type=int, default=5)

    dream_pr = sub.add_parser(
        "dream-prompt",
        help="Print a ready-to-paste AutoDream 4-phase consolidation & prune prompt",
    )
    dream_pr.add_argument("--agent", default="antigravity")
    dream_pr.add_argument("--project", default=None)
    dream_pr.add_argument("--limit", type=int, default=5)

    open_cmd = sub.add_parser("open", help="Open Context Workbench in your default browser")
    open_cmd.add_argument("--port", type=int, default=8765)

    sub.add_parser("status", help="Print JSON summary of local Hub data and curation queue")
    sub.add_parser("seed-demo", help="Load a multi-channel synthetic demo dataset")
    sub.add_parser("rebuild", help="Rebuild L1 SQLite index & links from immutable L0 raw/ logs")
    backfill_chunks = sub.add_parser(
        "backfill-chunks",
        help="Incrementally populate `raw_chunks_fts` for existing long/blob raw records",
    )
    backfill_chunks.add_argument(
        "--force",
        action="store_true",
        help="Rebuild all `raw_chunks_fts` chunks from scratch",
    )
    index_graph_cmd = sub.add_parser(
        "index-graph",
        help="Incrementally build or rebuild the local SQLite `entity_edges` bipartite graph",
    )
    index_graph_cmd.add_argument(
        "--kinds",
        default="raw,memory",
        help="Comma-separated kinds to index (default: raw,memory)",
    )
    index_graph_cmd.add_argument(
        "--force",
        action="store_true",
        help="Rebuild selected kinds from scratch instead of incremental backfill",
    )
    index_sem_cmd = sub.add_parser(
        "index-semantic",
        help="Opt-in local ONNX semantic vector backfill into `semantic_vectors` (non-local_only)",
    )
    index_sem_cmd.add_argument(
        "--kinds",
        default="episode,memory",
        help="Comma-separated kinds to index: episode,episode_chunk,memory,raw (default: episode,memory)",
    )
    index_sem_cmd.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Optional max items per kind to bound CPU embedding cost",
    )
    index_sem_cmd.add_argument(
        "--model",
        default=None,
        help="Optional ONNX embedding model override (default: BAAI/bge-small-en-v1.5)",
    )
    index_sem_cmd.add_argument(
        "--use-cache",
        action="store_true",
        help="Reuse `<data_dir>/embed_cache.sqlite3` content-hash vector cache",
    )
    index_sem_cmd.add_argument(
        "--contextualize-turns",
        action="store_true",
        help="Include previous turn preview when indexing `raw` records",
    )
    sub.add_parser(
        "reconcile-projects",
        help="Re-normalize project names across raw_events, episodes, decisions & memories using project_aliases.json",
    )

    prompt_cmd = sub.add_parser(
        "curate-prompt",
        help="Print a ready-to-paste curation prompt for Antigravity, Claude, Codex, or Cursor",
    )
    prompt_cmd.add_argument("--agent", default="antigravity")
    prompt_cmd.add_argument("--project", default=None)
    prompt_cmd.add_argument("--limit", type=int, default=5)

    args = parser.parse_args(argv)

    if args.command == "serve":
        app = create_app(args.data_dir)
        uvicorn.run(app, host=args.host, port=args.port, log_level="info")
        return 0

    if args.command == "mcp":
        run_stdio_mcp(
            args.data_dir,
            profile=args.profile,
            allow_local_only_curation=args.allow_local_only_curation,
        )
        return 0

    if args.command == "hook-context":
        # Drain stdin if piped by Claude Code / Antigravity hooks without failing on non-JSON
        if not sys.stdin.isatty():
            with contextlib.suppress(Exception):
                sys.stdin.read()
        out = _render_hook_context_output(
            args.data_dir,
            fmt=args.format,
            max_lines=max(20, min(args.max_lines, 500)),
            max_bytes=max(512, min(args.max_bytes, 24_000)),
            include_dream_hint=not args.no_dream_hint,
        )
        if out:
            print(out)
        return 0

    if args.command == "open":
        webbrowser.open(f"http://127.0.0.1:{args.port}/")
        return 0

    if args.command == "curate-prompt":
        print(
            build_curator_prompt(
                curator_agent=args.agent, project=args.project, limit=args.limit
            )
        )
        return 0

    if args.command == "dream-prompt":
        print(
            build_dream_prompt(
                curator_agent=args.agent, project=args.project, limit=args.limit
            )
        )
        return 0

    store = HubStore(args.data_dir)
    if args.command == "dream-status":
        print(
            json.dumps(
                store.get_dream_status(
                    min_hours=args.min_hours,
                    min_pending_episodes=args.min_pending,
                    agent=True,
                ),
                ensure_ascii=False,
                indent=2,
            )
        )
    elif args.command == "status":
        print(json.dumps(store.stats(), ensure_ascii=False, indent=2))
    elif args.command == "seed-demo":
        print(json.dumps(seed_demo_data(store), ensure_ascii=False, indent=2))
    elif args.command == "rebuild":
        print(json.dumps(store.rebuild_from_l0(), ensure_ascii=False, indent=2))
    elif args.command == "backfill-chunks":
        print(json.dumps(store.backfill_raw_chunks_fts(force=args.force), ensure_ascii=False, indent=2))
    elif args.command == "index-graph":
        kinds = tuple(k.strip() for k in str(args.kinds).split(",") if k.strip()) or ("raw", "memory")
        print(
            json.dumps(
                store.index_entity_graph(
                    kinds=kinds,
                    agent=True,
                    incremental=not bool(args.force),
                ),
                ensure_ascii=False,
                indent=2,
            )
        )
    elif args.command == "index-semantic":
        from .semantic import PersistentEmbedCache

        kinds = tuple(k.strip() for k in str(args.kinds).split(",") if k.strip()) or ("episode", "memory")
        embed_cache = PersistentEmbedCache(store.data_dir / "embed_cache.sqlite3") if args.use_cache else None
        try:
            res = store.index_semantic(
                kinds=kinds,
                model_name=args.model,
                embed_cache=embed_cache,
                limit_per_kind=args.limit,
                contextualize_turns=bool(args.contextualize_turns),
                agent=True,
            )
        finally:
            if embed_cache is not None:
                embed_cache.close()
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.command == "reconcile-projects":
        print(json.dumps(store.reconcile_projects(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
