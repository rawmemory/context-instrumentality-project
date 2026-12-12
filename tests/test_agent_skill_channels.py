"""Offline client mounts. Never probe the actual logged-in user's configuration."""

import json
from pathlib import Path

import pytest
import yaml

from context_eval.agent_connect import (
    get_agents_connect_status,
    install_agent_mcp,
    pause_all_agent_injections,
    resume_all_agent_injections,
    uninstall_agent_mcp,
)
from context_hub.store import HubStore


@pytest.fixture
def dirs(tmp_path):
    home = tmp_path / "client with spaces"
    home.mkdir()
    hub = tmp_path / "fixture"
    HubStore(hub).close()
    return {"home_dir": home, "data_dir": hub}


@pytest.mark.parametrize("cid,rel", [("workbuddy", ".workbuddy"), ("deepseek_harness", ".dsh")])
def test_skill_only_client_lifecycle(cid, rel, dirs):
    home = dirs["home_dir"]
    profile = home / rel / "custom" / "profile.yml"
    profile.parent.mkdir(parents=True)
    profile.write_text("host: keep")
    before = {c["id"]: c for c in get_agents_connect_status(**dirs)["clients"]}
    assert before[cid]["detected"] and not before[cid]["connected"]
    for _ in range(2):
        client = install_agent_mcp(cid, **dirs)["client"]
        assert client["connected"] and client["up_to_date"] and not client["parse_error"]
        assert client["active_layers"] == ["skills:single"]
        assert client["token_bill"]["startup_tokens"] <= 80
        assert client["modified_files"] == [str(home / rel / "skills/raw-memory/SKILL.md")]
    layer = client["layers"]["mcp"]
    assert layer["supported"] is False and not layer["connected"]
    if cid == "workbuddy":
        config = json.loads(layer["manual_snippet"])["mcpServers"]["raw-memory"]
    else:
        config = yaml.safe_load(layer["manual_snippet"])[0]["insert"][0]["config"]
        assert config["transport"] == "stdio"
    assert config["args"][-3:] == ["mcp", "--profile", "lite"]
    skill = Path(client["config_path"])
    original = skill.read_bytes()
    with pytest.raises(ValueError, match="MCP"):
        install_agent_mcp(cid, profile="lite", **dirs)
    assert skill.read_bytes() == original
    extra = skill.parent / "notes.md"
    extra.write_text("local notes")
    assert pause_all_agent_injections(**dirs)["paused_clients"] == [cid]
    assert not skill.exists() and extra.read_text() == "local notes"
    assert resume_all_agent_injections(**dirs)["restored_clients"] == [cid]
    assert skill.read_bytes() == original
    assert uninstall_agent_mcp(cid, **dirs)["removed_layers"] == ["skills"]
    assert uninstall_agent_mcp(cid, **dirs)["removed_layers"] == []
    assert not skill.exists() and extra.read_text() == "local notes"
    assert profile.read_text() == "host: keep"


@pytest.mark.parametrize("cid,rel", [("workbuddy", ".workbuddy"), ("deepseek_harness", ".dsh"), ("codex", ".codex")])
def test_preexisting_skills_and_user_edits_are_never_replaced(cid, rel, dirs):
    home = dirs["home_dir"]
    target = home / rel / "skills/raw-memory/SKILL.md"
    target.parent.mkdir(parents=True)
    for modified in (False, True):
        if modified:
            target.unlink()
            install_agent_mcp(cid, **dirs)
        target.write_text("local skill")
        for action in (install_agent_mcp, uninstall_agent_mcp):
            with pytest.raises(ValueError, match="SKILL.md"):
                action(cid, **dirs)
            assert target.read_text() == "local skill"
        with pytest.raises(ValueError, match="SKILL.md"):
            pause_all_agent_injections(**dirs)
        assert target.read_text() == "local skill"


@pytest.mark.parametrize("part", ("skills", "raw-memory", "SKILL.md", ".raw-memory.sha256"))
def test_skill_mount_wont_follow_links(dirs, part):
    home = dirs["home_dir"]
    outside = home.parent / "other"
    outside.mkdir()
    link = home / ".dsh/skills"
    if part != "skills":
        link = link / "raw-memory"
    if part.endswith(("md", "sha256")):
        link = link / part
    link.parent.mkdir(parents=True)
    link.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="SKILL.md"):
        install_agent_mcp("deepseek_harness", **dirs)
    assert not list(outside.iterdir()) and link.is_symlink()

