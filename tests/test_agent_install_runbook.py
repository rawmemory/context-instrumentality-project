"""Regression tests for REC-210 Agent copy-paste install runbook & README entrypoints."""

from __future__ import annotations

from pathlib import Path

from context_eval.agent_connect import DEFAULT_AGENT_CLIENTS, MCP_TOOL_CATALOG_COMPACT

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_agent_install_runbook_matches_real_clients_and_compact_tools() -> None:
    runbook = (REPO_ROOT / "docs" / "AGENT_INSTALL.md").read_text(encoding="utf-8")

    # Canonical endpoints & non-destructive guardrails
    assert "https://rawmemory.app/agent-install.md" in runbook
    assert "https://rawmemory.app/install" in runbook
    assert "http://127.0.0.1:8765/api/v2/health" in runbook
    assert "http://127.0.0.1:8765/api/agents/install" in runbook
    assert "http://127.0.0.1:8765/api/agents/test" in runbook
    assert "raw-collectors" in runbook and "ai_chat" in runbook
    assert "Never delete or overwrite" in runbook

    # Every documented client_id matches real agent_connect.DEFAULT_AGENT_CLIENTS
    real_client_ids = {spec.id for spec in DEFAULT_AGENT_CLIENTS}
    for cid in real_client_ids:
        assert f"`{cid}`" in runbook, f"Missing client_id {cid} in docs/AGENT_INSTALL.md"

    # Every documented compact MCP tool matches real MCP_TOOL_CATALOG_COMPACT
    for item in MCP_TOOL_CATALOG_COMPACT:
        tool_name = item["name"]
        assert f"`{tool_name}`" in runbook, f"Missing compact tool {tool_name} in docs/AGENT_INSTALL.md"

    # Platform-neutrality & zero personal PII check
    lowered = runbook.lower()
    for forbidden in ("wechat", "微信", "feishu", "飞书", "lark", "telegram"):
        assert forbidden not in lowered, f"Forbidden third-party name {forbidden} in AGENT_INSTALL.md"


def test_readmes_include_copyable_agent_install_prompt() -> None:
    readme_en = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    readme_zh = (REPO_ROOT / "README.zh-CN.md").read_text(encoding="utf-8")

    assert "https://rawmemory.app/agent-install.md" in readme_en
    assert "docs/AGENT_INSTALL.md" in readme_en
    assert "Paste 1 Prompt to Your AI Agent" in readme_en

    assert "https://rawmemory.app/agent-install.md" in readme_zh
    assert "docs/AGENT_INSTALL.md" in readme_zh
    assert "复制一段话给你的 AI Agent" in readme_zh
