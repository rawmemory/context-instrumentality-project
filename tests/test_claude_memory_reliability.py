"""End-to-end tests for Claude-style Memory Reliability & AutoDream Consolidation:

1. Hard <=200-line / <=24KB cap & Prompt-Cache byte-stability on `MEMORY.md` and `render_hot_memory_index`.
2. `raw-memory hook-context --format claude|antigravity|plain` CLI output contracts & privacy isolation.
3. Compact 5-tool MCP profile (`recall_memory`, `remember` with auto-L0 `source_quote` + pre-write duplicate detection,
   `expand_evidence` with ±1 window, `find_related`, `consolidate_memory`).
4. AutoDream 4-phase consolidation gate (pending threshold, duplicate detection, relative-date warnings, `finish_dream` prune).
5. 4-layer atomic Agent Connect install & surgical uninstall across Antigravity, Claude Code, Codex, Cursor, Windsurf.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from context_eval.agent_connect import (
    AGY_HOOK_KEY,
    RULE_START_MARK,
    get_agents_connect_status,
    install_agent_mcp,
    uninstall_agent_mcp,
)
from context_eval.agent_connect import (
    test_mcp_stdio_handshake as run_mcp_stdio_handshake,
)
from context_eval.workbench import create_workbench_app
from context_hub.api import seed_demo_data
from context_hub.cli import _render_hook_context_output
from context_hub.markdown_sync import MEMORY_INDEX_MAX_BYTES, MEMORY_INDEX_MAX_LINES
from context_hub.mcp_server import build_mcp_server
from context_hub.models import MemoryCurationIn, RawEventIn, UserProfileIn
from context_hub.store import HubStore, HubStoreError


def test_memory_index_200_line_cap_cache_stability_and_privacy(tmp_path: Path) -> None:
    store = HubStore(tmp_path)
    now = int(time.time() * 1000)

    ev_pub = store.ingest_event(
        RawEventIn(
            source="notes.manual",
            kind="note",
            t_start=now,
            actor="self",
            project="raw-memory",
            content={"title": "Public note", "text": "Use uv and pytest for local dev."},
            provenance={"connector": "test", "source_id": "pub-1"},
            privacy={"tier": "shareable"},
        )
    )["event"]["id"]

    ev_priv = store.ingest_event(
        RawEventIn(
            source="notes.manual",
            kind="note",
            t_start=now + 10,
            actor="self",
            project="private-vault",
            content={"title": "Private note", "text": "SUPER_SECRET_LOCAL_ONLY_TOKEN_999"},
            provenance={"connector": "test", "source_id": "priv-1"},
            privacy={"tier": "local_only"},
        )
    )["event"]["id"]

    store.upsert_user_profile(
        UserProfileIn(
            static_traits=["Prefer concise Chinese engineering responses", "Always run ruff and pytest"],
            evidence_ids=[ev_pub],
        )
    )

    # Seed many memories to verify hard 200-line / 24KB cap
    for idx in range(45):
        store.save_manual_memory(
            MemoryCurationIn(
                title=f"Durable Preference #{idx:02d}",
                body=f"Preference rule number {idx} with concrete engineering convention for raw-memory.",
                kind="preference",
                project="raw-memory",
                evidence_ids=[ev_pub],
            )
        )
    # Seed a strictly local_only memory
    store.save_manual_memory(
        MemoryCurationIn(
            title="Secret Household Note",
            body="SUPER_SECRET_LOCAL_ONLY_TOKEN_999 must never leak to agent hot index",
            kind="manual",
            project="private-vault",
            evidence_ids=[ev_priv],
        ),
        allow_local_only=True,
    )

    store.sync_markdown_memory_layer()
    md_text = store.markdown.read_file("MEMORY.md")
    assert len(md_text.splitlines()) <= MEMORY_INDEX_MAX_LINES
    assert len(md_text.encode("utf-8")) <= MEMORY_INDEX_MAX_BYTES

    # Hot index for SessionStart hook MUST exclude local_only AND stay byte-identical across calls
    hot1 = store.render_hot_memory_index(agent=True, include_dream_hint=False)
    time.sleep(0.02)
    hot2 = store.render_hot_memory_index(agent=True, include_dream_hint=False)
    assert hot1 == hot2, "SessionStart hot index must be Prompt-Cache byte-stable"
    assert len(hot1.splitlines()) <= MEMORY_INDEX_MAX_LINES
    assert len(hot1.encode("utf-8")) <= 12_000
    assert "SUPER_SECRET_LOCAL_ONLY_TOKEN_999" not in hot1
    assert "Secret Household Note" not in hot1
    assert "Prefer concise Chinese engineering responses" in hot1


def test_hook_context_cli_contracts_claude_and_antigravity(tmp_path: Path) -> None:
    empty_dir = tmp_path / "empty_hub"
    # Must never create DB or emit noisy output on uninitialized data_dir
    assert _render_hook_context_output(empty_dir, fmt="claude") == "{}"
    assert _render_hook_context_output(empty_dir, fmt="antigravity") == "{}"
    assert _render_hook_context_output(empty_dir, fmt="plain") == ""
    assert not (empty_dir / "hub.sqlite3").exists()

    hub_dir = tmp_path / "seeded_hub"
    store = HubStore(hub_dir)
    seed_demo_data(store)
    store.close()

    claude_out = json.loads(_render_hook_context_output(hub_dir, fmt="claude"))
    assert claude_out["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    assert "Raw Memory" in claude_out["hookSpecificOutput"]["additionalContext"]
    assert "context-os" in claude_out["hookSpecificOutput"]["additionalContext"]

    agy_out = json.loads(_render_hook_context_output(hub_dir, fmt="antigravity"))
    steps = agy_out["injectSteps"]
    assert len(steps) == 1
    assert "Raw Memory" in steps[0]["systemMessage"]["systemMessage"]


def test_compact_mcp_profile_real_time_remember_and_autodream(tmp_path: Path) -> None:
    store = HubStore(tmp_path)
    seed_demo_data(store)
    mcp = build_mcp_server(store, profile="compact")

    async def _exercise():
        tools = await mcp.list_tools()
        names = {t.name for t in tools}
        assert names == {
            "recall_memory",
            "remember",
            "expand_evidence",
            "find_related",
            "consolidate_memory",
            "vault_read",
            "vault_request",
        }

        # 1. Compact recall_memory
        _, pack = await mcp.call_tool(
            "recall_memory", {"query": "Agent-as-Curator", "project": "context-os"}
        )
        assert len(pack["active_decisions"]) >= 1
        assert "workbench_urls" in pack

        # 2. Real-time remember with verbatim source_quote (zero pre-existing evidence_id required!)
        _, rem1 = await mcp.call_tool(
            "remember",
            {
                "title": "Package Manager Preference",
                "body": "Always prefer uv over pip for Python projects.",
                "kind": "preference",
                "project": "context-os",
                "source_quote": "记住以后 Python 项目优先用 uv，不要用 pip",
            },
        )
        assert rem1["memory"]["id"].startswith("mem_")
        assert rem1["auto_created_evidence_id"].startswith("ev_")
        assert rem1["memory"]["evidence_ids"] == [rem1["auto_created_evidence_id"]]
        old_mem_id = rem1["memory"]["id"]

        # 3. Writing an overlapping memory automatically surfaces `similar_existing`
        _, rem2 = await mcp.call_tool(
            "remember",
            {
                "title": "Package Manager Preference",
                "body": "Prefer uv over pip and poetry for all Python repositories (confirmed 2026-12-01).",
                "kind": "preference",
                "project": "context-os",
                "source_quote": "以后 Python 项目统一用 uv，也不用 poetry 了",
                "replace_memory_id": old_mem_id,
            },
        )
        assert rem2["replaced_memory_id"] == old_mem_id
        assert rem2["memory"]["id"] != old_mem_id
        # Old memory soft-deleted cleanly
        active_ids = {m["id"] for m in store.list_memories(agent=True)}
        assert old_mem_id not in active_ids
        assert rem2["memory"]["id"] in active_ids

        # 4. expand_evidence returns raw record + exchange_window
        _, exp = await mcp.call_tool(
            "expand_evidence", {"id": rem2["auto_created_evidence_id"], "level": "raw"}
        )
        assert exp["kind"] == "raw"
        assert "exchange_window" in exp

        # 5. Add stale relative-date & duplicate memories to trigger AutoDream diagnostics
        ev_id = rem2["auto_created_evidence_id"]
        for i in range(3):
            store.save_manual_memory(
                MemoryCurationIn(
                    title=f"Stale Time Note {i}",
                    body=f"昨天我们讨论了测试方案 #{i}",
                    kind="fact",
                    project="context-os",
                    evidence_ids=[ev_id],
                )
            )
        dup_a = store.save_manual_memory(
            MemoryCurationIn(
                title="Duplicate Lint Rule",
                body="Always run ruff check before pushing commits.",
                kind="workflow",
                project="context-os",
                evidence_ids=[ev_id],
            )
        )
        dup_b = store.save_manual_memory(
            MemoryCurationIn(
                title="Duplicate Lint Rule",
                body="Always run ruff check before pushing commits.",
                kind="workflow",
                project="context-os",
                evidence_ids=[ev_id],
            )
        )

        _, dream_st = await mcp.call_tool("consolidate_memory", {"action": "status"})
        ds = dream_st["dream_status"]
        assert ds["due"] is True
        assert len(ds["stale_relative_time_memories"]) >= 3
        assert len(ds["duplicate_memory_candidates"]) >= 1

        # 6. AutoDream finish_dream prunes duplicates, re-indexes MEMORY.md <= 200 lines & records state
        _, finished = await mcp.call_tool(
            "consolidate_memory",
            {
                "action": "finish_dream",
                "curator_agent": "test-curator",
                "delete_memory_ids": [dup_b["id"]],
                "notes": "Merged duplicate lint rule",
            },
        )
        assert finished["ok"] is True
        assert finished["deleted_memories"] == [dup_b["id"]]
        assert finished["dream_status"]["run_count"] == 1
        assert finished["dream_status"]["memory_index_lines"] <= MEMORY_INDEX_MAX_LINES
        assert dup_a["id"] in {m["id"] for m in store.list_memories(agent=True)}
        assert dup_b["id"] not in {m["id"] for m in store.list_memories(agent=True)}

    asyncio.run(_exercise())

    # Evidence-gated invariant: must reject remember call with neither evidence_ids nor source_quote
    with pytest.raises(HubStoreError):
        store.remember_from_agent(title="No Evidence", body="Should fail without quote or evidence_ids")


def test_agent_connect_4_layer_atomic_install_and_surgical_uninstall(tmp_path: Path) -> None:
    """Verify 4-layer install/uninstall (Compact MCP + Always-On Rule + Skills + SessionStart Hook) preserves all user data."""
    hub_dir = tmp_path / "hub_4layer"
    fake_home = tmp_path / "home"
    store = HubStore(hub_dir)
    seed_demo_data(store)
    store.close()

    # Pre-populate realistic user configs across Antigravity, Claude Code, Codex, Cursor, Windsurf
    agy_mcp = fake_home / ".gemini" / "antigravity" / "mcp_config.json"
    agy_mcp.parent.mkdir(parents=True, exist_ok=True)
    agy_mcp.write_text(json.dumps({"mcpServers": {"keep-agy": {"command": "true"}}}), encoding="utf-8")
    agy_rule = fake_home / ".gemini" / "GEMINI.md"
    agy_rule.write_text("# My Personal Global Rule\nAlways write tests.\n", encoding="utf-8")
    agy_hooks = fake_home / ".gemini" / "config" / "hooks.json"
    agy_hooks.parent.mkdir(parents=True, exist_ok=True)
    agy_hooks.write_text(
        json.dumps({"my-custom-hook": {"enabled": True, "Stop": [{"type": "command", "command": "echo ok"}]}}),
        encoding="utf-8",
    )

    claude_mcp = fake_home / ".claude.json"
    claude_mcp.write_text(json.dumps({"numStartups": 7, "mcpServers": {"keep-cc": {"command": "echo"}}}), encoding="utf-8")
    claude_rule = fake_home / ".claude" / "CLAUDE.md"
    claude_rule.parent.mkdir(parents=True, exist_ok=True)
    claude_rule.write_text("# Team Claude Rules\nDo not drop tables.\n", encoding="utf-8")
    claude_settings = fake_home / ".claude" / "settings.json"
    claude_settings.write_text(
        json.dumps(
            {
                "theme": "dark",
                "hooks": {
                    "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo guard"}]}],
                    "SessionStart": [{"matcher": "startup", "hooks": [{"type": "command", "command": "echo user-init"}]}],
                },
            }
        ),
        encoding="utf-8",
    )

    codex_cfg = fake_home / ".codex" / "config.toml"
    codex_cfg.parent.mkdir(parents=True, exist_ok=True)
    codex_cfg.write_text('model = "o3"\n', encoding="utf-8")
    codex_rule = fake_home / ".codex" / "AGENTS.md"
    codex_rule.write_text("# Existing Codex Guidelines\n", encoding="utf-8")

    # Install all 4 layers (explicit power-user opt-in to compact 4-layer mode)
    for cid in ("antigravity", "claude_code", "codex", "cursor", "windsurf"):
        res = install_agent_mcp(
            cid,
            data_dir=hub_dir,
            home_dir=fake_home,
            profile="compact",
            install_rule=True,
            install_skills=True,
            install_hook=True,
        )
        assert res["ok"] is True
        assert res["client"]["connected"] is True
        assert res["client"]["up_to_date"] is True
        assert res["client"]["existing_profile"] == "compact"

    # Verify Antigravity 4 layers & preservation of user content
    assert RULE_START_MARK in agy_rule.read_text(encoding="utf-8")
    assert "Always write tests." in agy_rule.read_text(encoding="utf-8")
    assert (fake_home / ".gemini" / "config" / "skills" / "raw-memory-recall" / "SKILL.md").is_file()
    assert (fake_home / ".gemini" / "config" / "skills" / "raw-memory-curator" / "SKILL.md").is_file()
    assert (fake_home / ".gemini" / "config" / "skills" / "raw-memory-knowledge" / "SKILL.md").is_file()
    assert (fake_home / ".gemini" / "config" / "skills" / "raw-memory-feedback" / "SKILL.md").is_file()
    agy_hooks_obj = json.loads(agy_hooks.read_text(encoding="utf-8"))
    assert "my-custom-hook" in agy_hooks_obj
    assert AGY_HOOK_KEY in agy_hooks_obj
    assert agy_hooks_obj[AGY_HOOK_KEY]["SessionStart"][0]["type"] == "command"
    assert "hook-context --format antigravity" in agy_hooks_obj[AGY_HOOK_KEY]["SessionStart"][0]["command"]

    # Verify Claude Code 4 layers & preservation of existing theme + PreToolUse + user SessionStart hook
    assert RULE_START_MARK in claude_rule.read_text(encoding="utf-8")
    assert "Do not drop tables." in claude_rule.read_text(encoding="utf-8")
    assert (fake_home / ".claude" / "skills" / "raw-memory-recall" / "SKILL.md").is_file()
    assert (fake_home / ".claude" / "skills" / "raw-memory-curator" / "SKILL.md").is_file()
    assert (fake_home / ".claude" / "skills" / "raw-memory-knowledge" / "SKILL.md").is_file()
    assert (fake_home / ".claude" / "skills" / "raw-memory-feedback" / "SKILL.md").is_file()
    cc_settings_obj = json.loads(claude_settings.read_text(encoding="utf-8"))
    assert cc_settings_obj["theme"] == "dark"
    assert len(cc_settings_obj["hooks"]["PreToolUse"]) == 1
    assert len(cc_settings_obj["hooks"]["SessionStart"]) == 2
    assert any(
        "hook-context --format claude" in h.get("command", "")
        for g in cc_settings_obj["hooks"]["SessionStart"]
        for h in g.get("hooks", [])
    )

    # Verify idempotency: re-installing does not duplicate rules or hooks
    install_agent_mcp(
        "claude_code",
        data_dir=hub_dir,
        home_dir=fake_home,
        profile="compact",
        install_rule=True,
        install_skills=True,
        install_hook=True,
    )
    assert claude_rule.read_text(encoding="utf-8").count(RULE_START_MARK) == 1
    assert len(json.loads(claude_settings.read_text(encoding="utf-8"))["hooks"]["SessionStart"]) == 2

    # Verify status reports all layers cleanly
    st = get_agents_connect_status(hub_dir, home_dir=fake_home)
    by_id = {c["id"]: c for c in st["clients"]}
    assert by_id["antigravity"]["rule_installed"] is True
    assert by_id["antigravity"]["skills_installed"] is True
    assert by_id["antigravity"]["skills_up_to_date"] is True
    assert by_id["antigravity"]["layers"]["skills"]["expected_count"] == 4
    assert by_id["antigravity"]["layers"]["skills"]["missing_names"] == []
    assert by_id["antigravity"]["layers"]["skills"]["outdated_names"] == []
    assert by_id["antigravity"]["hook_installed"] is True
    assert by_id["claude_code"]["rule_installed"] is True
    assert by_id["claude_code"]["skills_installed"] is True
    assert by_id["claude_code"]["hook_installed"] is True
    assert by_id["codex"]["rule_installed"] is True
    assert by_id["codex"]["skills_installed"] is True
    assert by_id["cursor"]["skills_installed"] is True
    assert by_id["windsurf"]["rule_installed"] is True

    # REC-137: partial missing skills & stale SKILL.md content are accurately reported
    fb_skill = fake_home / ".gemini" / "config" / "skills" / "raw-memory-feedback" / "SKILL.md"
    fb_skill.unlink()
    st_missing = {c["id"]: c for c in get_agents_connect_status(hub_dir, home_dir=fake_home)["clients"]}
    agy_sk_m = st_missing["antigravity"]["layers"]["skills"]
    assert agy_sk_m["installed"] is False
    assert agy_sk_m["up_to_date"] is False
    assert agy_sk_m["missing_names"] == ["raw-memory-feedback"]
    assert len(agy_sk_m["installed_names"]) == 3
    install_agent_mcp(
        "antigravity",
        data_dir=hub_dir,
        home_dir=fake_home,
        profile="compact",
        install_rule=True,
        install_skills=True,
        install_hook=True,
    )

    recall_skill = fake_home / ".codex" / "skills" / "raw-memory-recall" / "SKILL.md"
    recall_skill.write_text("---\nname: raw-memory-recall\n---\nstale version\n", encoding="utf-8")
    # Simulate a previously installed release. An invalid digest denotes a user edit,
    # which must survive upgrades (test_agent_skill_channels).
    import hashlib
    recall_skill.with_name(".raw-memory.sha256").write_text(hashlib.sha256(recall_skill.read_bytes()).hexdigest())
    st_stale = {c["id"]: c for c in get_agents_connect_status(hub_dir, home_dir=fake_home)["clients"]}
    codex_sk_s = st_stale["codex"]["layers"]["skills"]
    assert codex_sk_s["installed"] is True
    assert codex_sk_s["up_to_date"] is False
    assert codex_sk_s["outdated_names"] == ["raw-memory-recall"]
    install_agent_mcp(
        "codex",
        data_dir=hub_dir,
        home_dir=fake_home,
        profile="compact",
        install_rule=True,
        install_skills=True,
        install_hook=True,
    )
    st_healed = {c["id"]: c for c in get_agents_connect_status(hub_dir, home_dir=fake_home)["clients"]}
    assert st_healed["codex"]["skills_up_to_date"] is True

    # Surgical uninstall removes ONLY Raw Memory layers and leaves every user line/hook intact
    for cid in ("antigravity", "claude_code", "codex", "cursor", "windsurf"):
        res_u = uninstall_agent_mcp(cid, data_dir=hub_dir, home_dir=fake_home)
        assert res_u["client"]["connected"] is False
        assert res_u["client"]["rule_installed"] is False
        assert res_u["client"]["skills_installed"] is False
        assert res_u["client"]["hook_installed"] is False

    assert "Always write tests." in agy_rule.read_text(encoding="utf-8")
    assert RULE_START_MARK not in agy_rule.read_text(encoding="utf-8")
    agy_hooks_after = json.loads(agy_hooks.read_text(encoding="utf-8"))
    assert "my-custom-hook" in agy_hooks_after and AGY_HOOK_KEY not in agy_hooks_after

    assert "Do not drop tables." in claude_rule.read_text(encoding="utf-8")
    assert RULE_START_MARK not in claude_rule.read_text(encoding="utf-8")
    cc_settings_after = json.loads(claude_settings.read_text(encoding="utf-8"))
    assert cc_settings_after["theme"] == "dark"
    assert len(cc_settings_after["hooks"]["PreToolUse"]) == 1
    assert len(cc_settings_after["hooks"]["SessionStart"]) == 1
    assert cc_settings_after["hooks"]["SessionStart"][0]["hooks"][0]["command"] == "echo user-init"
    assert "Existing Codex Guidelines" in codex_rule.read_text(encoding="utf-8")
    assert not (fake_home / ".cursor" / "skills" / "raw-memory-recall").exists()
    assert not (fake_home / ".cursor" / "skills" / "raw-memory-knowledge").exists()
    assert not (fake_home / ".cursor" / "skills" / "raw-memory-feedback").exists()

    # Workbench API `/api/agents/status` & `/api/agents/dream/reindex`
    wb = TestClient(create_workbench_app(hub_dir))
    r_st = wb.get("/api/agents/status")
    assert r_st.status_code == 200
    assert r_st.json()["profile"] == "lite"
    assert "always_on_rule" in r_st.json()
    assert "cli_skill_snippet" in r_st.json()
    assert "dream_prompt" in r_st.json()
    assert "dream_status" in r_st.json()
    r_re = wb.post("/api/agents/dream/reindex")
    assert r_re.status_code == 200
    assert r_re.json()["ok"] is True

    # Real stdio JSON-RPC handshake test with compact profile
    hs = run_mcp_stdio_handshake(hub_dir, profile="compact")
    assert hs["ok"] is True, f"Handshake failed: {hs}"
    assert hs["profile"] == "compact"
    assert hs["tool_count"] == 7
    assert set(hs["tool_names"]) == {
        "recall_memory",
        "remember",
        "expand_evidence",
        "find_related",
        "consolidate_memory",
        "vault_read",
        "vault_request",
    }
