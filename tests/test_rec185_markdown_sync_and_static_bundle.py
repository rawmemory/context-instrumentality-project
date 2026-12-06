"""Regression tests for REC-185: broken MEMORY.md project links and self-contained no-MCP static memory bundle export."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from context_hub.markdown_sync import (
    MEMORY_INDEX_MAX_BYTES,
    MEMORY_INDEX_MAX_LINES,
    MarkdownSync,
    export_static_memory_bundle,
    find_broken_markdown_links,
    verify_static_bundle,
)
from context_hub.models import (
    CurationBatchIn,
    DynamicFocusItem,
    MemoryCurationIn,
    ProjectProfileIn,
    RawEventIn,
    UserProfileIn,
)
from context_hub.store import HubStore, HubStoreError

_FORBIDDEN_MCP_TERMS = (
    "recall_memory",
    "expand_evidence",
    "remember",
    "find_related",
    "consolidate_memory",
    "vault_read",
    "vault_request",
    "Raw Memory MCP",
    "SessionStart",
)


def _read_all_markdown(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in sorted(root.rglob("*.md")):
        out[p.relative_to(root).as_posix()] = p.read_text(encoding="utf-8")
    return out


def test_sync_markdown_memory_layer_materializes_project_docs_with_zero_broken_links(
    tmp_path: Path,
) -> None:
    """Fresh HubStore with project events must materialize projects/<slug>.md with zero broken links in MEMORY.md."""
    store = HubStore(tmp_path / "hub_fresh")
    now = int(time.time() * 1000)

    for idx, proj in enumerate(("letta-code", "context-lab")):
        store.ingest_event(
            RawEventIn(
                source="ai_chat",
                kind="chat_turn",
                t_start=now + idx * 1000,
                actor="user",
                project=proj,
                content={"title": f"Turn {idx}", "text": f"Working on architecture for {proj}."},
                provenance={"connector": "test-cli", "source_id": f"src-{idx}"},
                privacy={"tier": "shareable"},
            )
        )

    written = store.sync_markdown_memory_layer()
    assert "MEMORY.md" in written
    assert "projects/letta-code.md" in written
    assert "projects/context-lab.md" in written

    md_root = store.markdown.root
    assert (md_root / "MEMORY.md").is_file()
    assert (md_root / "projects" / "letta-code.md").is_file()
    assert (md_root / "projects" / "context-lab.md").is_file()

    mem_md = (md_root / "MEMORY.md").read_text(encoding="utf-8")
    assert mem_md.strip()
    assert len(mem_md.splitlines()) <= MEMORY_INDEX_MAX_LINES
    assert len(mem_md.encode("utf-8")) <= MEMORY_INDEX_MAX_BYTES
    assert "`projects/letta-code.md`" in mem_md
    assert "`projects/context-lab.md`" in mem_md

    all_md = _read_all_markdown(md_root)
    assert find_broken_markdown_links(all_md) == []

    # Refresh mode explicitly rewrites project docs cleanly without introducing broken links
    refreshed = store.sync_markdown_memory_layer(refresh_projects=True)
    assert "projects/letta-code.md" in refreshed
    assert find_broken_markdown_links(_read_all_markdown(md_root)) == []


def test_write_memory_index_defensively_omits_missing_project_and_category_links(
    tmp_path: Path,
) -> None:
    """write_memory_index() must never emit relative links for projects/*.md or memories/*.md missing on disk."""
    md_dir = tmp_path / "md_standalone"
    ms = MarkdownSync(md_dir)
    ms.write_project("real-proj", decisions=[], episodes=[], memories=[])

    ms.write_memory_index(
        projects=[
            {
                "project": "real-proj",
                "event_count": 3,
                "episode_count": 1,
                "pending_curation": 1,
                "active_decisions": 0,
            },
            {
                "project": "ghost-proj",
                "event_count": 5,
                "episode_count": 2,
                "pending_curation": 2,
                "active_decisions": 0,
            },
        ],
        active_decisions=[],
        memories=[],
        pending_curation=3,
        generated_at_ms=int(time.time() * 1000),
    )

    mem_md = ms.read_file("MEMORY.md")
    assert "`projects/real-proj.md`" in mem_md
    assert "projects/ghost-proj.md" not in mem_md
    assert "memories/preferences.md" not in mem_md
    assert find_broken_markdown_links(_read_all_markdown(md_dir)) == []


def test_export_static_memory_bundle_full_contract_and_no_mcp_instructions(
    tmp_path: Path,
) -> None:
    """Verify full static bundle contract: no MCP text, zero dotfiles/symlinks, zero broken links, zero local_only/vault leakage."""
    store = HubStore(tmp_path / "hub_bundle")
    now = int(time.time() * 1000)

    ev_pub = store.ingest_event(
        RawEventIn(
            source="ai_chat",
            kind="chat_turn",
            t_start=now,
            actor="user",
            project="alpha-app",
            content={
                "title": "Architecture check",
                "text": "Prefer uv and pytest; inspect [design doc](docs/missing_design.md) before release.",
            },
            provenance={"connector": "test-cli", "source_id": "pub-1"},
            privacy={"tier": "shareable"},
        )
    )["event"]["id"]

    ev_pub_pending = store.ingest_event(
        RawEventIn(
            source="ai_chat",
            kind="chat_turn",
            t_start=now + 3_600_000,
            actor="user",
            project="alpha-app",
            content={
                "title": "Test failure diagnosis",
                "text": "CI failed on missing migration; check [runbook](ops/missing_runbook.md).",
            },
            provenance={"connector": "test-cli", "source_id": "pub-2"},
            privacy={"tier": "shareable"},
        )
    )["event"]["id"]

    ev_priv = store.ingest_event(
        RawEventIn(
            source="notes.manual",
            kind="note",
            t_start=now + 100,
            actor="self",
            project="private-home",
            content={"title": "Private note", "text": "SUPER_SECRET_LOCAL_ONLY_TOKEN_777"},
            provenance={"connector": "test", "source_id": "priv-1"},
            privacy={"tier": "local_only"},
        )
    )["event"]["id"]

    store.ingest_event(
        RawEventIn(
            source="vault",
            kind="vault_entry",
            t_start=now + 200,
            actor="self",
            project="vault",
            content={"title": "Vault card", "text": "PRIVATE_VAULT_SECRET_999"},
            provenance={"connector": "vault", "source_id": "vault-1"},
            privacy={"tier": "local_only"},
        )
    )

    store.upsert_project_profile(
        ProjectProfileIn(
            project="alpha-app",
            display_name="Alpha App",
            summary="Local-first productivity toolkit.",
            repos=["org/alpha-app"],
            domains=["alpha.example.com"],
            tech_notes=["Run pytest before merging."],
            evidence_ids=[ev_pub],
        )
    )
    store.upsert_project_profile(
        ProjectProfileIn(
            project="private-home",
            display_name="Private Home",
            summary="SUPER_SECRET_LOCAL_ONLY_PROFILE",
            evidence_ids=[ev_priv],
        )
    )
    store.upsert_user_profile(
        UserProfileIn(
            static_traits=["Keep engineering summaries concise and evidence-backed"],
            dynamic_focus=[
                DynamicFocusItem(text="Stabilize alpha-app release", project="alpha-app"),
                DynamicFocusItem(text="PRIVATE_FOCUS_SECRET", project="private-home"),
            ],
            evidence_ids=[ev_pub],
        )
    )

    # Active decision + superseded decision on alpha-app, plus a private decision
    c1 = store.commit_curation_batch(
        CurationBatchIn(
            curator_agent="test-curator",
            decisions=[
                {
                    "project": "alpha-app",
                    "topic": "package-manager",
                    "statement": "Use pip with virtualenv.",
                    "authority": "observed",
                    "evidence_ids": [ev_pub],
                }
            ],
            memories=[
                {
                    "title": "Test runner preference",
                    "body": "Always run uv run pytest -q before committing.",
                    "kind": "preference",
                    "project": "alpha-app",
                    "tags": ["testing"],
                    "evidence_ids": [ev_pub],
                },
                {
                    "title": "Deployment fact",
                    "body": "Static bundles mount read-only at /memory.",
                    "kind": "fact",
                    "project": "alpha-app",
                    "evidence_ids": [ev_pub],
                },
            ],
        )
    )
    old_dec_id = c1["committed"]["decisions"][0]
    store.correct_decision(
        old_dec_id,
        statement="Use uv over pip across all Python workspaces.",
        evidence_ids=[ev_pub],
    )
    store.commit_curation_batch(
        CurationBatchIn(
            curator_agent="test-curator",
            decisions=[
                {
                    "project": "private-home",
                    "topic": "private-topic",
                    "statement": "PRIVATE_DECISION_SECRET_888",
                    "authority": "user_confirmed",
                    "evidence_ids": [ev_priv],
                }
            ],
        ),
        allow_local_only=True,
    )

    # Save a manual procedural rule + a local_only manual memory
    proc_mem = store.save_manual_memory(
        MemoryCurationIn(
            title="Mandatory lint guardrail",
            body="Always run ruff check before opening a pull request.",
            kind="workflow",
            project="alpha-app",
            evidence_ids=[ev_pub],
        )
    )
    with store._tx(True) as conn:
        conn.execute("UPDATE memories SET procedural = 1 WHERE id = ?", (proc_mem["id"],))

    store.save_manual_memory(
        MemoryCurationIn(
            title="Pinned release checklist",
            body="Tag releases with semantic versions after CI passes.",
            kind="manual",
            project="alpha-app",
            evidence_ids=[ev_pub_pending],
        )
    )
    store.save_manual_memory(
        MemoryCurationIn(
            title="Private Household Secret",
            body="SUPER_SECRET_LOCAL_ONLY_TOKEN_777 must never appear in static bundle",
            kind="manual",
            project="private-home",
            evidence_ids=[ev_priv],
        ),
        allow_local_only=True,
    )

    # Refuse exporting directly over HubStore.data_dir
    with pytest.raises(HubStoreError, match="data_dir"):
        store.export_static_memory_bundle(store.data_dir)

    # Seed pre-existing dirty entries (dotfiles, dotdir, symlink, stale md) inside out_dir
    out_dir = tmp_path / "static_bundle"
    out_dir.mkdir()
    (out_dir / ".DS_Store").write_bytes(b"\x00\x01junk")
    (out_dir / ".hidden_dir").mkdir()
    (out_dir / ".hidden_dir" / "bad.md").write_text("hidden", encoding="utf-8")
    (out_dir / "stale.md").write_text("stale content", encoding="utf-8")
    outside_file = tmp_path / "outside_secret.txt"
    outside_file.write_text("DO_NOT_FOLLOW", encoding="utf-8")
    os.symlink(outside_file, out_dir / "link.md")

    result = store.export_static_memory_bundle(out_dir)
    assert result["ok"] is True
    assert result["broken_links"] == []
    assert result["trimmed"] is False
    assert result["total_bytes"] <= 8 * 1024 * 1024
    assert "MEMORY.md" in result["files"]
    assert "projects/alpha-app.md" in result["files"]
    assert "memories/procedural.md" in result["files"]
    assert "memories/preferences.md" in result["files"]
    assert "memories/facts.md" in result["files"]
    assert "memories/manual.md" in result["files"]
    assert "episodes/recent.md" in result["files"]
    assert "projects/private-home.md" not in result["files"]

    # Independent bundle verification matches check_memory() invariants
    check = verify_static_bundle(out_dir, max_bytes=8 * 1024 * 1024)
    assert check["ok"] is True, check["issues"]
    assert check["broken_links"] == []

    # Pre-existing dirty entries were completely purged
    assert not (out_dir / ".DS_Store").exists()
    assert not (out_dir / ".hidden_dir").exists()
    assert not (out_dir / "stale.md").exists()
    assert not (out_dir / "link.md").exists()
    assert not (out_dir / "link.md").is_symlink()

    # Check every exported file for UTF-8, zero MCP instructions, zero local_only/vault leakage
    all_files = _read_all_markdown(out_dir)
    assert find_broken_markdown_links(all_files) == []
    joined_all = "\n".join(all_files.values())
    for mcp_term in _FORBIDDEN_MCP_TERMS:
        assert mcp_term not in joined_all, f"Forbidden MCP instruction '{mcp_term}' found in static bundle"
    for secret in (
        "SUPER_SECRET_LOCAL_ONLY_TOKEN_777",
        "SUPER_SECRET_LOCAL_ONLY_PROFILE",
        "PRIVATE_VAULT_SECRET_999",
        "PRIVATE_DECISION_SECRET_888",
        "PRIVATE_FOCUS_SECRET",
        "private-home",
    ):
        assert secret not in joined_all, f"Private data '{secret}' leaked into static bundle"

    # Expected shareable signal is present and navigable
    mem_md = all_files["MEMORY.md"]
    assert "[projects/alpha-app.md](projects/alpha-app.md)" in mem_md
    assert "[Procedural Rules & Guardrails](memories/procedural.md)" in mem_md
    assert "Use uv over pip" in all_files["projects/alpha-app.md"]
    assert "Mandatory lint guardrail" in all_files["memories/procedural.md"]
    assert "CI failed on missing migration" in all_files["episodes/recent.md"]

    # Direct module-level helper with store=... produces identical verified bundle
    out_dir_2 = tmp_path / "static_bundle_via_helper"
    res2 = export_static_memory_bundle(out_dir_2, store=store)
    assert res2["ok"] is True
    assert set(res2["files"]) == set(result["files"])
    assert verify_static_bundle(out_dir_2)["ok"] is True


def test_export_static_memory_bundle_strict_max_bytes_trimming_and_empty_store(
    tmp_path: Path,
) -> None:
    """Verify empty store handling and strict <= max_bytes trimming with zero broken links at every budget tier."""
    # 1. Completely empty HubStore still yields valid, non-empty MEMORY.md
    empty_store = HubStore(tmp_path / "hub_empty")
    empty_out = tmp_path / "bundle_empty"
    res_empty = empty_store.export_static_memory_bundle(empty_out)
    assert res_empty["ok"] is True
    assert res_empty["files"] == ["MEMORY.md"]
    assert verify_static_bundle(empty_out)["ok"] is True
    assert (empty_out / "MEMORY.md").read_text(encoding="utf-8").strip()

    # 2. Populate a larger HubStore (~50KB+ full export) and test tight budgets
    store = HubStore(tmp_path / "hub_large")
    now = int(time.time() * 1000)
    ev_by_proj: dict[str, str] = {}
    for p_idx in range(5):
        pname = f"proj-{p_idx}"
        ev_id = store.ingest_event(
            RawEventIn(
                source="ai_chat",
                kind="chat_turn",
                t_start=now + p_idx * 10_000,
                actor="user",
                project=pname,
                content={
                    "title": f"Architecture session for {pname}",
                    "text": f"Detailed engineering discussion for {pname}. " + ("context detail " * 25),
                },
                provenance={"connector": "test-cli", "source_id": f"lg-{p_idx}"},
                privacy={"tier": "shareable"},
            )
        )["event"]["id"]
        ev_by_proj[pname] = ev_id

    for m_idx in range(30):
        pname = f"proj-{m_idx % 5}"
        kind = ("preference", "workflow", "fact", "manual")[m_idx % 4]
        store.save_manual_memory(
            MemoryCurationIn(
                title=f"Memory Item #{m_idx:02d} for {pname}",
                body=f"Rule {m_idx}: " + ("Keep builds fast, deterministic, and reproducible. " * 12),
                kind=kind,  # type: ignore[arg-type]
                project=pname,
                evidence_ids=[ev_by_proj[pname]],
            )
        )

    full_out = tmp_path / "bundle_full"
    full_res = store.export_static_memory_bundle(full_out)
    assert full_res["total_bytes"] > 10_000
    assert verify_static_bundle(full_out)["ok"] is True

    for budget in (6000, 1500, 300):
        tight_out = tmp_path / f"bundle_{budget}"
        tight_res = store.export_static_memory_bundle(tight_out, max_bytes=budget)
        assert tight_res["ok"] is True
        assert tight_res["trimmed"] is True
        assert tight_res["total_bytes"] <= budget
        assert tight_res["broken_links"] == []
        v = verify_static_bundle(tight_out, max_bytes=budget)
        assert v["ok"] is True, f"Budget {budget} failed verification: {v['issues']}"
        joined = "\n".join(_read_all_markdown(tight_out).values())
        for mcp_term in _FORBIDDEN_MCP_TERMS:
            assert mcp_term not in joined


def test_export_static_memory_bundle_slug_collisions_and_private_user_profile(
    tmp_path: Path,
) -> None:
    """Verify unique project filenames on slug collisions and fail-closed omission of local_only-backed user profile."""
    # 1. Direct export handles distinct project names whose slugs collide
    col_out = tmp_path / "bundle_slug_collision"
    col_res = export_static_memory_bundle(
        col_out,
        projects=[
            {"project": "team/alpha", "event_count": 2, "episode_count": 1, "active_decisions": 0},
            {"project": "team alpha", "event_count": 1, "episode_count": 1, "active_decisions": 0},
        ],
    )
    assert col_res["ok"] is True
    assert "projects/team-alpha.md" in col_res["files"]
    assert "projects/team-alpha-2.md" in col_res["files"]
    assert verify_static_bundle(col_out)["ok"] is True

    # 2. User profile citing local_only evidence is omitted fail-closed from HubStore static bundle
    store = HubStore(tmp_path / "hub_edges")
    now = int(time.time() * 1000)

    store.ingest_event(
        RawEventIn(
            source="ai_chat",
            kind="chat_turn",
            t_start=now,
            actor="user",
            project="public-proj",
            content={"title": "Public", "text": "Public architecture note."},
            provenance={"connector": "test-cli", "source_id": "pub-trait"},
            privacy={"tier": "shareable"},
        )
    )
    ev_priv = store.ingest_event(
        RawEventIn(
            source="notes.manual",
            kind="note",
            t_start=now + 5000,
            actor="self",
            project="secret-box",
            content={"title": "Private", "text": "LOCAL_ONLY_TRAIT_SOURCE"},
            provenance={"connector": "test", "source_id": "priv-trait"},
            privacy={"tier": "local_only"},
        )
    )["event"]["id"]
    store.upsert_user_profile(
        UserProfileIn(
            static_traits=["PRIVATE_TRAIT_SHOULD_NOT_LEAK"],
            evidence_ids=[ev_priv],
        )
    )

    out_dir = tmp_path / "bundle_edges"
    res = store.export_static_memory_bundle(out_dir)
    assert res["ok"] is True
    assert "projects/public-proj.md" in res["files"]
    assert "projects/secret-box.md" not in res["files"]
    assert verify_static_bundle(out_dir)["ok"] is True

    joined = "\n".join(_read_all_markdown(out_dir).values())
    assert "PRIVATE_TRAIT_SHOULD_NOT_LEAK" not in joined
    assert "secret-box" not in joined


def test_export_static_memory_bundle_backtick_paths_ancestor_wipe_guard_and_private_ep_focus(
    tmp_path: Path,
) -> None:
    """Verify backticked md paths in untrusted text never crash export, ancestor/markdown wipe guards hold, and private episode/decision projects strip from dynamic_focus."""
    hub_parent = tmp_path / "workspace_root"
    hub_dir = hub_parent / "hub_live"
    store = HubStore(hub_dir)
    now = int(time.time() * 1000)

    ev_pub = store.ingest_event(
        RawEventIn(
            source="ai_chat",
            kind="chat_turn",
            t_start=now,
            actor="user",
            project="alpha-lab",
            content={
                "title": "Refs to `projects/old-deleted.md`",
                "text": (
                    "Check `projects/old-deleted.md`, `daily/2026-01-01.md`, "
                    "`memories/archive.md`, and ``projects/double-backtick.md`` for historical notes."
                ),
            },
            provenance={"connector": "test-cli", "source_id": "bt-1"},
            privacy={"tier": "shareable"},
        )
    )["event"]["id"]

    store.save_manual_memory(
        MemoryCurationIn(
            title="Legacy doc note about `memories/archive.md`",
            body=(
                "Migrated from `projects/old-deleted.md` and `daily/2026-01-01.md` "
                "plus ``memories/legacy.md`` into the new structure."
            ),
            kind="fact",
            project="alpha-lab",
            evidence_ids=[ev_pub],
        )
    )

    store.commit_curation_batch(
        CurationBatchIn(
            curator_agent="test-curator",
            decisions=[
                {
                    "project": "alpha-lab",
                    "topic": "Retire `projects/old-deleted.md`",
                    "statement": "Stopped writing `daily/2026-01-01.md` and `memories/archive.md`.",
                    "authority": "user_confirmed",
                    "evidence_ids": [ev_pub],
                }
            ],
        )
    )

    # Seed a project that ONLY has a local_only episode row (no local_only raw_events or memories)
    with store._tx(True) as conn:
        conn.execute(
            """INSERT INTO episodes
               (id, title, project, status, privacy_tier, primary_source, t_start, t_end, created_at, updated_at)
               VALUES (?, ?, ?, 'raw', 'local_only', 'notes.manual', ?, ?, ?, ?)""",
            ("ep_priv_only", "Private Episode Only", "ep-secret-proj", now, now + 1000, now, now),
        )
    store.upsert_user_profile(
        UserProfileIn(
            static_traits=["Keep static exports clean"],
            dynamic_focus=[
                DynamicFocusItem(text="Keep alpha-lab green", project="alpha-lab"),
                DynamicFocusItem(text="PRIVATE_EP_ONLY_FOCUS_SECRET", project="ep-secret-proj"),
            ],
            evidence_ids=[ev_pub],
        )
    )

    # Materialize live markdown first so we can prove wipe guards preserve both hub.sqlite3 and live markdown/
    store.sync_markdown_memory_layer()
    assert (hub_dir / "hub.sqlite3").is_file()
    assert (store.markdown.root / "MEMORY.md").is_file()

    # 1. Ancestor of data_dir, data_dir itself, live markdown root, and markdown subdir MUST ALL be rejected without wiping anything
    for forbidden_target in (
        hub_parent,
        hub_dir,
        store.markdown.root,
        store.markdown.root / "projects",
    ):
        with pytest.raises(HubStoreError):
            store.export_static_memory_bundle(forbidden_target)

    assert (hub_dir / "hub.sqlite3").is_file()
    assert (store.markdown.root / "MEMORY.md").is_file()

    # 2. Exporting to a clean sibling directory succeeds with zero broken links & zero private episode focus leak
    out_dir = tmp_path / "safe_bundle_out"
    res = store.export_static_memory_bundle(out_dir)
    assert res["ok"] is True
    assert res["broken_links"] == []
    check = verify_static_bundle(out_dir)
    assert check["ok"] is True, check["issues"]

    all_text = "\n".join(_read_all_markdown(out_dir).values())
    assert "projects/old-deleted.md" in all_text
    assert "`projects/old-deleted.md`" not in all_text
    assert "`daily/2026-01-01.md`" not in all_text
    assert "`memories/archive.md`" not in all_text
    assert "PRIVATE_EP_ONLY_FOCUS_SECRET" not in all_text
    assert "ep-secret-proj" not in all_text
    assert "Keep alpha-lab green" in all_text


def test_export_static_memory_bundle_neutralizes_unclosed_truncated_links(tmp_path: Path) -> None:
    """Pre-truncated or clipped unclosed `[label](file:///...` links in excerpts must not crash static export."""
    store = HubStore(tmp_path / "hub_unclosed_links")
    base_ms = 1_776_300_000_000

    # Long raw turns containing file:// and empty-label links that get truncated mid-URL when excerpted
    store.ingest_event(
        RawEventIn(
            source="ai_chat",
            kind="chat_turn",
            t_start=base_ms,
            actor="user",
            project="alpha-lab",
            content={
                "title": "Inspect [notes.md](file:///workspace/alpha/notes",
                "text": (
                    "Checked [handler.py](file:///workspace/alpha/src/handler.py#L10-L40) and "
                    + ("context padding " * 14)
                    + "see [broken.py](file:///workspace/alpha/deep/path/truncated_without_paren"
                ),
            },
            provenance={"connector": "test-cli", "source_id": "u1"},
            metadata={"session_id": "sess_unclosed_1"},
        )
    )
    store.ingest_event(
        RawEventIn(
            source="ai_chat",
            kind="chat_turn",
            t_start=base_ms + 30_000,
            actor="assistant",
            project="alpha-lab",
            content={
                "title": "Follow-up note (with closing paren)",
                "text": "Also check [](projects/ghost-empty.md) and trailing note (closed here).",
            },
            provenance={"connector": "test-cli", "source_id": "u2"},
            metadata={"session_id": "sess_unclosed_1"},
        )
    )

    out_dir = tmp_path / "bundle_unclosed"
    res = store.export_static_memory_bundle(out_dir)
    assert res["ok"] is True
    assert res["broken_links"] == []

    check = verify_static_bundle(out_dir)
    assert check["ok"] is True, check["issues"]
    assert check["broken_links"] == []


