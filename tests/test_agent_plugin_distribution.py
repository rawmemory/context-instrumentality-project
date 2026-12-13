"""Agent distribution never reads the developer's profile, SSH keys, stores or client settings."""

from __future__ import annotations

import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from context_hub.store import HubStore

ROOT = Path(__file__).resolve().parents[1]


def module(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


plugins = module(ROOT / "agent-plugins/build_plugins.py")


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    out = tmp_path_factory.mktemp("built") / "packs"
    return out, plugins.build(out)["channels"]


def run(argv, home, *, hub=None, success=True):
    env = {"HOME": str(home), "PATH": "", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1"}
    if hub:
        env["CONTEXT_HUB_DATA_DIR"] = str(hub)
        env["PYTHONPATH"] = os.pathsep.join(str(p) for p in (ROOT / "packages").glob("*/src"))
    p = subprocess.run(
        [sys.executable, *argv],
        env=env,
        capture_output=True,
        cwd=home,
        text=True,
        timeout=55,
        check=False,
    )
    if success:
        assert p.returncode == 0, (p.stdout, p.stderr)
    else:
        assert p.returncode != 0
    return p.stdout


def test_archives_repeatable_without_generated_user_configuration(tmp_path, built):
    out, records = built
    other = tmp_path / "second"
    assert len(records) == 9
    assert len(list(out.glob("*.zip"))) == 10
    assert len(list((out / "review").glob("*.zip"))) == 6
    for package in (out / "review").glob("*.zip"):
        with zipfile.ZipFile(package) as zf:
            names = set(zf.namelist())
            assert {"LICENSE", "README.md", "skills/raw-memory/SKILL.md"} <= names
            assert not {"install.py", ".mcp.json", "optional/mcp.json"} & names
            if package.stem in ("codex-plugin", "antigravity-plugin"):
                assert "plugin.json" in names
            assert b"install.py" not in zf.read("README.md")
    assert plugins.build(other)["channels"] == records
    assert (other / "SHA256SUMS").read_text() == (out / "SHA256SUMS").read_text()
    assert (other / "review/SHA256SUMS").read_bytes() == (out / "review/SHA256SUMS").read_bytes()
    for record in records:
        root = out / record["channel_id"]
        assert record["max_metadata_tokens_estimate"] <= 100
        assert plugins.sha(out / record["file"]) == record["sha256"]
        assert record["name"] in (root / "README.md").read_text()
        with zipfile.ZipFile(out / record["file"]) as f:
            assert f.testzip() is None
            assert all(
                Path(p).parts[0] == root.name and ".." not in Path(p).parts for p in f.namelist()
            )
        for path in root.rglob("*.py"):
            assert "/Users/" not in path.read_text() and "requests." not in path.read_text()
    with pytest.raises(ValueError, match="new output"):
        plugins.build(out)


def test_offline_mount_guidance_no_host_and_no_request_payload(tmp_path, built, monkeypatch):
    out, records = built
    for record in records:
        base = out / record["channel_id"]
        inst = base / "install.py"
        home = tmp_path / record["client"]
        home.mkdir()
        target = home / record["skills_dir"] / "raw-memory"
        for _ in range(2):
            run([inst], home)
        bridge = module(target / "scripts/bridge.py")
        seen = []

        def unreachable(address, timeout, seen=seen):
            seen.append(address)
            raise OSError

        with monkeypatch.context() as mp:
            mp.setenv("HOME", str(home))
            mp.setenv("PATH", "")
            mp.setattr(bridge.socket, "create_connection", unreachable)
            assert bridge.find_runtime() is None
            assert bridge.main(["check"]) == 0
            assert bridge.main(["recall", "PRIVATE_TEST_INPUT"]) == 3
            assert bridge.main(["hook-context"]) == 2
            assert seen == [("127.0.0.1", 8765)] * 2
            assert plugins.ORIGIN + record["channel_id"] == bridge.INSTALL
            assert not (home / ".local/share/context-hub-v2").exists()
        keep = target / "local-notes.md"
        keep.write_text("retain")
        run([inst, "remove"], home)
        assert keep.read_text() == "retain" and not (target / "SKILL.md").exists()


def test_probes_never_echo_input_or_treat_an_unknown_port_as_the_hub(built, monkeypatch, capsys):
    out, _ = built
    bridge = module(out / "codex-plugin/plugins/raw-memory/skills/raw-memory/scripts/bridge.py")
    monkeypatch.setattr(bridge, "find_runtime", lambda: None)
    for status, expected in [(True, "check_path"), (False, "install_optional")]:
        monkeypatch.setattr(bridge, "listening", lambda status=status: status)
        assert bridge.main(["remember", "PRIVATE_TEST_INPUT"]) == 3
        result = capsys.readouterr().out
        assert "PRIVATE_TEST_INPUT" not in result
        assert json.loads(result)["state"] == expected


def test_reject_tampering_foreign_skills_and_linked_parents(tmp_path, built):
    out, _ = built
    pkg = shutil.copytree(out / "workbuddy-plugin", tmp_path / "plugin")
    inst = pkg / "install.py"
    home = tmp_path / "home"
    home.mkdir()
    mount = home / ".workbuddy/skills/raw-memory"
    outside = tmp_path / "other"
    outside.mkdir()
    (home / ".workbuddy").symlink_to(outside, target_is_directory=True)
    run([inst], home, success=False)
    assert not list(outside.iterdir())
    (home / ".workbuddy").unlink()
    mount.mkdir(parents=True)
    (mount / "SKILL.md").write_text("user override")
    for cmd in ([inst], [inst, "remove"]):
        run(cmd, home, success=False)
        assert (mount / "SKILL.md").read_text() == "user override"
    (mount / "SKILL.md").unlink()
    bridge = pkg / "plugins/raw-memory/skills/raw-memory/scripts/bridge.py"
    bridge.write_text("unexpected")
    run([inst], home, success=False)
    assert not list(mount.iterdir())


def test_budget_and_leakage_gates(tmp_path, built):
    out, channels = built
    channel = channels[0]
    pkg = shutil.copytree(out / channel["channel_id"], tmp_path / "pkg")
    meta = json.loads((plugins.HERE / "catalog.json").read_text())
    skill = pkg / "plugins/raw-memory/skills/raw-memory/SKILL.md"
    original = skill.read_text()
    skill.write_text(original.replace("Local personal", "verbose " * 128))
    with pytest.raises(ValueError, match="tokens"):
        plugins.validate_tree(pkg, channel, meta)
    skill.write_text(original + "\n/Users/synthetic-fixture-home")
    with pytest.raises(ValueError, match="private literal"):
        plugins.validate_tree(pkg, channel, meta)
    meta["channels"][0]["channel_id"] = "../unsafe"
    with pytest.raises(plugins.jsonschema.ValidationError):
        plugins.validate_metadata(meta)


def test_two_clients_share_provenance_and_supersede_a_preference(tmp_path, built):
    out, _ = built
    hub = tmp_path / "my-hub"
    home = tmp_path / "fixture-home"
    cli = home / ".local/bin/raw-memory"
    cli.parent.mkdir(parents=True)
    cli.write_text(
        f"#!/bin/sh\nexec {shlex.quote(sys.executable)} -c "
        "'from context_hub.cli import main; raise SystemExit(main())' \"$@\"\n"
    )
    cli.chmod(0o700)

    def invoke(channel, *args):
        script = out / channel / "plugins/raw-memory/skills/raw-memory/scripts/bridge.py"
        return json.loads(run([script, *args, "--json"], home, hub=hub))

    note = "记住，合成样本的周报先列风险。"
    first = invoke(
        "claude-plugin", "remember", "周报顺序", "--body", "周报先列风险", "--quote", note
    )
    old = first["memory"]["id"]
    assert first["ok"] and first["auto_created_evidence_id"]
    answer = invoke("codex-plugin", "recall", "周报", "--budget", "600")
    assert answer["ok"] and old in json.dumps(answer)
    source = invoke(
        "antigravity-plugin", "expand", first["auto_created_evidence_id"], "--level", "raw"
    )
    assert note in json.dumps(source, ensure_ascii=False)
    new = invoke(
        "workbuddy-plugin",
        "remember",
        "周报顺序",
        "--body",
        "周报先列进度",
        "--quote",
        "修改：周报先列进度。",
        "--replace-memory-id",
        old,
    )
    active = invoke("deepseek-harness", "recall", "周报", "--budget", "600")
    assert new["memory"]["id"] in json.dumps(active)
    store = HubStore(hub)
    try:
        assert {m["id"] for m in store.list_memories(agent=True)} == {new["memory"]["id"]}
    finally:
        store.close()
