# Code Standards (`docs/code-standards.md`)

Engineering and review invariants for Raw Memory, inspired by `yetone/magpie`'s battle-tested agent review standards. Every PR and agent commit is checked against these rules.

## Core Change Discipline

| Rule | What Reviewers & Agents Verify |
| --- | --- |
| **A change does only what its goal needs.** | Keep refactors, feature additions, and policy changes cleanly separated. No drive-by reformatting of untouched files. |
| **A change holds on the whole path.** | Trace end-to-end from user input → API → SQLite/disk persistence → FTS index → live runtime / UI / MCP pack. One unit-tested helper does not prove the live path works. |
| **A fix reaches every sibling of the bug.** | Whenever you fix a pattern (e.g., non-atomic JSON writes, route shadowing, missing FTS refresh after `needs_review=0`), grep for every sibling caller/file and fix all of them in the same commit. |
| **A change re-derives everything built on it.** | If an API contract, layout spacing, or asset path changes, update all callers, tests, wheel builds, and subsystem docs in the same commit. |
| **A failed read, parse, or hash means "unknown".** | Never treat an unreadable or malformed file as "empty" or "allow all". Copy malformed files aside (`*.corrupt-<ts>`) and fail closed (e.g. `local_only` / empty allowlist). |
| **Another app's values come from that app.** | When editing external Agent configs (`agent_connect.py`) or reading external browser/OS databases, verify exact field names/types from the target app rather than guessing, and preserve existing user keys atomically. |
| **Core remains 100% platform-neutral.** | No third-party IM/social brand names, bundle IDs, or proprietary hooks in core Python, Swift, or `workbench_assets/`. Automated guard tests enforce this on every commit. |
| **Evidence-gated memory invariant.** | Every `Decision` and `Memory` committed to `L3` must link real active `evidence_ids` from `raw_events`. Soft-deleting duplicates (`POST /api/channels/chat/dedupe`) must never delete cited evidence rows and must clean `raw_fts`. |
| **Tests isolate state and touch zero network.** | Every test runs against `tmp_path`, stops every subprocess/daemon it launches in `finally`, and never depends on live network or user `~/.local/share/context-hub-v2` data. |
| **Verify at the exact pushed head.** | Never push after a last-minute edit without re-running `make check-all` (lint + pytest + JS syntax + guard tests). |
