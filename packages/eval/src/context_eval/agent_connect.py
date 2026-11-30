"""In-app Agent MCP Connector manager: detect AI clients, safely install/uninstall MCP configs, and run live MCP handshake tests."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from context_hub.curation_rules import build_curator_prompt
from context_hub.store import HubStore

MCP_SERVER_NAME = "raw-memory"
TOML_START_MARK = "# >>> raw-memory MCP >>>"
TOML_END_MARK = "# <<< raw-memory MCP <<<"


@dataclass(frozen=True)
class AgentClientSpec:
    id: str
    name: str
    vendor: str
    format: str  # "json" | "toml"
    rel_config_path: str  # relative to home_dir
    restart_hint: str
    desc: str


DEFAULT_AGENT_CLIENTS: tuple[AgentClientSpec, ...] = (
    AgentClientSpec(
        id="antigravity",
        name="Antigravity",
        vendor="Google DeepMind",
        format="json",
        rel_config_path=".gemini/antigravity/mcp_config.json",
        restart_hint="刷新 MCP 配置或重启 Antigravity 即可生效",
        desc="在 Antigravity 对话中随时检索本地记忆与沉淀决策",
    ),
    AgentClientSpec(
        id="cursor",
        name="Cursor",
        vendor="Anysphere",
        format="json",
        rel_config_path=".cursor/mcp.json",
        restart_hint="打开 Cursor Settings → MCP 刷新即可生效",
        desc="写代码时自动回忆项目架构决策、偏好与历史上下文",
    ),
    AgentClientSpec(
        id="claude_desktop",
        name="Claude Desktop",
        vendor="Anthropic",
        format="json",
        rel_config_path="Library/Application Support/Claude/claude_desktop_config.json",
        restart_hint="完全退出并重启 Claude Desktop 即可生效",
        desc="在日常对话中调用个人记忆与跨通道放行上下文",
    ),
    AgentClientSpec(
        id="claude_code",
        name="Claude Code",
        vendor="Anthropic",
        format="json",
        rel_config_path=".claude.json",
        restart_hint="新开一个 Claude Code 终端会话即可生效",
        desc="命令行 Agent 直接读取放行记忆与项目状态指针",
    ),
    AgentClientSpec(
        id="codex",
        name="Codex",
        vendor="OpenAI",
        format="toml",
        rel_config_path=".codex/config.toml",
        restart_hint="重启 Codex 会话即可生效",
        desc="为 Codex 提供跨会话长期记忆与证据溯源能力",
    ),
    AgentClientSpec(
        id="windsurf",
        name="Windsurf",
        vendor="Codeium",
        format="json",
        rel_config_path=".codeium/windsurf/mcp_config.json",
        restart_hint="在 Windsurf Cascade MCP 面板刷新即可生效",
        desc="在 Windsurf IDE 中自动同步项目偏好与上下文",
    ),
)

MCP_TOOL_CATALOG: list[dict[str, str]] = [
    {"name": "get_context_pack", "group": "read", "label": "获取上下文记忆包", "desc": "按 Token 预算返回放行的活跃决策、偏好记忆、近期情景与可点击深链接"},
    {"name": "what_was_i_doing", "group": "read", "label": "我刚才在做什么", "desc": "快速汇总最近数小时的跨通道活动与活跃项目"},
    {"name": "search_context", "group": "read", "label": "中英文混合检索", "desc": "跨决策、记忆、情景与放行原始事件进行混合 FTS5 检索"},
    {"name": "get_project_state", "group": "read", "label": "查询项目档案与状态", "desc": "获取项目元数据、代码仓、状态指针与有效决策"},
    {"name": "get_user_profile", "group": "read", "label": "获取用户画像与近期焦点", "desc": "读取长期静态偏好与带 TTL 的当前关注焦点"},
    {"name": "expand", "group": "read", "label": "逐层下钻原文证据", "desc": "按 summary → overview → raw 三级下钻原文摘录"},
    {"name": "related", "group": "read", "label": "跨通道图谱关联", "desc": "通过 URL、锚点或引用关系找跨通道与社区连接器线索"},
    {"name": "get_evidence_context", "group": "read", "label": "查看证据前后文", "desc": "按 raw_id 展开对话或浏览记录的相邻上下文窗口"},
    {"name": "get_curation_queue", "group": "curate", "label": "获取待沉淀情景队列", "desc": "拉取待整理的近期情景片段（严格遵循隐私边界）"},
    {"name": "commit_curation_batch", "group": "curate", "label": "批量提交沉淀记忆", "desc": "经由证据 ID 强校验后提交结构化决策、记忆与关联"},
    {"name": "record_memory", "group": "curate", "label": "写入指定记忆", "desc": "在对话中将用户明确要求记住的偏好/事实带证据入库"},
    {"name": "correct_decision", "group": "curate", "label": "修订已有决策", "desc": "创建新版决策并自动保留历史取代链"},
]


def resolve_mcp_command(data_dir: Path) -> tuple[str, list[str], bool]:
    """Return `(command, args, executable_ready)` preferring the TCC-safe isolated runtime binary."""
    root = Path(data_dir).expanduser()
    candidates = [
        root / "runtime" / "bin" / "raw-memory",
        root / "runtime" / "bin" / "context-hub",
    ]
    for cand in candidates:
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand), ["mcp"], True

    for exe in ("raw-memory", "context-hub"):
        found = shutil.which(exe)
        if found:
            return found, ["mcp"], True

    # Fallback to python -m context_hub.cli mcp
    import sys

    return sys.executable, ["-m", "context_hub.cli", "mcp"], True


def build_mcp_server_entry(data_dir: Path, workbench_url: str = "http://127.0.0.1:8765") -> dict[str, Any]:
    cmd, args, _ = resolve_mcp_command(data_dir)
    return {
        "command": cmd,
        "args": args,
        "env": {
            "CONTEXT_HUB_DATA_DIR": str(Path(data_dir).expanduser()),
            "CONTEXT_HUB_WORKBENCH_URL": workbench_url.rstrip("/"),
        },
    }


def build_universal_json_snippet(data_dir: Path, workbench_url: str = "http://127.0.0.1:8765") -> str:
    return json.dumps(
        {"mcpServers": {MCP_SERVER_NAME: build_mcp_server_entry(data_dir, workbench_url)}},
        ensure_ascii=False,
        indent=2,
    )


def _toml_quote(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


def build_codex_toml_block(data_dir: Path, workbench_url: str = "http://127.0.0.1:8765") -> str:
    entry = build_mcp_server_entry(data_dir, workbench_url)
    args_toml = ", ".join(_toml_quote(a) for a in entry["args"])
    lines = [
        TOML_START_MARK,
        f"[mcp_servers.{MCP_SERVER_NAME}]",
        f"command = {_toml_quote(entry['command'])}",
        f"args = [{args_toml}]",
        "",
        f"[mcp_servers.{MCP_SERVER_NAME}.env]",
        f"CONTEXT_HUB_DATA_DIR = {_toml_quote(entry['env']['CONTEXT_HUB_DATA_DIR'])}",
        f"CONTEXT_HUB_WORKBENCH_URL = {_toml_quote(entry['env']['CONTEXT_HUB_WORKBENCH_URL'])}",
        TOML_END_MARK,
    ]
    return "\n".join(lines) + "\n"


def _strip_codex_raw_memory_sections(text: str) -> str:
    """Remove any managed marker block or `[mcp_servers.raw-memory*]` TOML tables cleanly."""
    cleaned = re.sub(
        re.escape(TOML_START_MARK) + r"[\s\S]*?" + re.escape(TOML_END_MARK) + r"\n?",
        "",
        text,
    )
    out_lines: list[str] = []
    skipping = False
    sec_re = re.compile(r"^\s*\[([^\]]+)\]\s*(?:#.*)?$")
    target_re = re.compile(r'^mcp_servers\.(?:"raw-memory"|raw-memory)(?:\.|$)')
    for line in cleaned.splitlines(keepends=True):
        m = sec_re.match(line)
        if m:
            sec_name = m.group(1).strip()
            skipping = bool(target_re.match(sec_name))
            if skipping:
                continue
        if not skipping:
            out_lines.append(line)
    result = "".join(out_lines).rstrip()
    return (result + "\n") if result else ""


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        bak = path.with_name(path.name + ".rawmemory.bak")
        if not bak.exists():
            shutil.copy2(path, bak)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.replace(tmp_name, path)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def _inspect_client_config(
    spec: AgentClientSpec,
    *,
    home_dir: Path,
    expected_entry: dict[str, Any],
) -> dict[str, Any]:
    cfg_path = home_dir / spec.rel_config_path
    parent_exists = cfg_path.parent.is_dir()
    file_exists = cfg_path.is_file()
    installed = parent_exists or file_exists
    connected = False
    up_to_date = False
    existing_command = ""
    parse_error = ""

    if file_exists:
        try:
            raw = cfg_path.read_text(encoding="utf-8")
            if spec.format == "json":
                obj = json.loads(raw) if raw.strip() else {}
                servers = obj.get("mcpServers") if isinstance(obj, dict) else None
                entry = servers.get(MCP_SERVER_NAME) if isinstance(servers, dict) else None
                if isinstance(entry, dict):
                    connected = True
                    existing_command = str(entry.get("command") or "")
                    up_to_date = (
                        existing_command == expected_entry["command"]
                        and list(entry.get("args") or []) == expected_entry["args"]
                        and (entry.get("env") or {}).get("CONTEXT_HUB_DATA_DIR")
                        == expected_entry["env"]["CONTEXT_HUB_DATA_DIR"]
                        and (entry.get("env") or {}).get("CONTEXT_HUB_WORKBENCH_URL")
                        == expected_entry["env"]["CONTEXT_HUB_WORKBENCH_URL"]
                    )
            else:
                obj = tomllib.loads(raw) if raw.strip() else {}
                servers = obj.get("mcp_servers") if isinstance(obj, dict) else None
                entry = servers.get(MCP_SERVER_NAME) if isinstance(servers, dict) else None
                if isinstance(entry, dict):
                    connected = True
                    existing_command = str(entry.get("command") or "")
                    env_tbl = entry.get("env") if isinstance(entry.get("env"), dict) else {}
                    up_to_date = (
                        existing_command == expected_entry["command"]
                        and list(entry.get("args") or []) == expected_entry["args"]
                        and env_tbl.get("CONTEXT_HUB_DATA_DIR") == expected_entry["env"]["CONTEXT_HUB_DATA_DIR"]
                        and env_tbl.get("CONTEXT_HUB_WORKBENCH_URL")
                        == expected_entry["env"]["CONTEXT_HUB_WORKBENCH_URL"]
                    )
        except Exception as exc:
            parse_error = str(exc)

    return {
        "id": spec.id,
        "name": spec.name,
        "vendor": spec.vendor,
        "format": spec.format,
        "config_path": str(cfg_path),
        "installed": installed,
        "file_exists": file_exists,
        "connected": connected,
        "up_to_date": up_to_date,
        "existing_command": existing_command,
        "restart_hint": spec.restart_hint,
        "desc": spec.desc,
        "parse_error": parse_error,
    }


def _find_client_spec(client_id: str) -> AgentClientSpec:
    for spec in DEFAULT_AGENT_CLIENTS:
        if spec.id == client_id:
            return spec
    raise KeyError(f"Unknown client_id: {client_id}")


def install_agent_mcp(
    client_id: str,
    *,
    data_dir: Path,
    workbench_url: str = "http://127.0.0.1:8765",
    home_dir: Path | None = None,
) -> dict[str, Any]:
    spec = _find_client_spec(client_id)
    home = Path(home_dir).expanduser() if home_dir else Path.home()
    cfg_path = home / spec.rel_config_path
    entry = build_mcp_server_entry(data_dir, workbench_url)

    if spec.format == "json":
        obj: dict[str, Any] = {}
        if cfg_path.is_file():
            raw = cfg_path.read_text(encoding="utf-8").strip()
            if raw:
                loaded = json.loads(raw)
                if not isinstance(loaded, dict):
                    raise ValueError(f"Config {cfg_path} root is not a JSON object")
                obj = loaded
        servers = obj.get("mcpServers")
        if not isinstance(servers, dict):
            servers = {}
            obj["mcpServers"] = servers
        servers[MCP_SERVER_NAME] = entry
        _atomic_write_text(cfg_path, json.dumps(obj, ensure_ascii=False, indent=2) + "\n")
    else:
        existing = cfg_path.read_text(encoding="utf-8") if cfg_path.is_file() else ""
        base = _strip_codex_raw_memory_sections(existing)
        sep = "\n" if base and not base.endswith("\n\n") else ""
        updated = f"{base}{sep}{build_codex_toml_block(data_dir, workbench_url)}"
        # Strictly validate resulting TOML before writing to disk
        parsed = tomllib.loads(updated)
        if MCP_SERVER_NAME not in (parsed.get("mcp_servers") or {}):
            raise ValueError("TOML validation failed after inserting raw-memory MCP server")
        _atomic_write_text(cfg_path, updated)

    return {
        "ok": True,
        "action": "installed",
        "client": _inspect_client_config(spec, home_dir=home, expected_entry=entry),
    }


def uninstall_agent_mcp(
    client_id: str,
    *,
    data_dir: Path,
    workbench_url: str = "http://127.0.0.1:8765",
    home_dir: Path | None = None,
) -> dict[str, Any]:
    spec = _find_client_spec(client_id)
    home = Path(home_dir).expanduser() if home_dir else Path.home()
    cfg_path = home / spec.rel_config_path
    entry = build_mcp_server_entry(data_dir, workbench_url)

    if cfg_path.is_file():
        if spec.format == "json":
            raw = cfg_path.read_text(encoding="utf-8").strip()
            if raw:
                obj = json.loads(raw)
                if isinstance(obj, dict) and isinstance(obj.get("mcpServers"), dict):
                    obj["mcpServers"].pop(MCP_SERVER_NAME, None)
                    _atomic_write_text(cfg_path, json.dumps(obj, ensure_ascii=False, indent=2) + "\n")
        else:
            existing = cfg_path.read_text(encoding="utf-8")
            updated = _strip_codex_raw_memory_sections(existing)
            if updated.strip():
                tomllib.loads(updated)
            _atomic_write_text(cfg_path, updated)

    return {
        "ok": True,
        "action": "uninstalled",
        "client": _inspect_client_config(spec, home_dir=home, expected_entry=entry),
    }


def build_agent_visibility_snapshot(data_dir: Path) -> dict[str, Any]:
    db_path = Path(data_dir).expanduser() / "hub.sqlite3"
    snap = {
        "decisions_shareable": 0,
        "decisions_local_only": 0,
        "memories_shareable": 0,
        "memories_local_only": 0,
        "raw_shareable": 0,
        "raw_local_only": 0,
        "connector_shareable": 0,
        "connector_local_only": 0,
        "episodes_pending": 0,
    }
    if not db_path.is_file():
        return snap
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        snap["decisions_shareable"] = int(
            conn.execute(
                "SELECT COUNT(*) FROM decisions WHERE status='active' AND privacy_tier != 'local_only'"
            ).fetchone()[0]
        )
        snap["decisions_local_only"] = int(
            conn.execute(
                "SELECT COUNT(*) FROM decisions WHERE status='active' AND privacy_tier = 'local_only'"
            ).fetchone()[0]
        )
        snap["memories_shareable"] = int(
            conn.execute(
                "SELECT COUNT(*) FROM memories WHERE deleted=0 AND needs_review=0 AND privacy_tier != 'local_only'"
            ).fetchone()[0]
        )
        snap["memories_local_only"] = int(
            conn.execute(
                "SELECT COUNT(*) FROM memories WHERE deleted=0 AND (privacy_tier = 'local_only' OR needs_review=1)"
            ).fetchone()[0]
        )
        snap["raw_shareable"] = int(
            conn.execute(
                "SELECT COUNT(*) FROM raw_events WHERE deleted=0 AND privacy_tier != 'local_only'"
            ).fetchone()[0]
        )
        snap["raw_local_only"] = int(
            conn.execute(
                "SELECT COUNT(*) FROM raw_events WHERE deleted=0 AND privacy_tier = 'local_only'"
            ).fetchone()[0]
        )
        snap["connector_shareable"] = int(
            conn.execute(
                "SELECT COUNT(*) FROM raw_events WHERE deleted=0 AND source NOT IN ('browser','clipboard','window','ai_chat','audio','vault','notes.manual') AND privacy_tier != 'local_only'"
            ).fetchone()[0]
        )
        snap["connector_local_only"] = int(
            conn.execute(
                "SELECT COUNT(*) FROM raw_events WHERE deleted=0 AND source NOT IN ('browser','clipboard','window','ai_chat','audio','vault','notes.manual') AND privacy_tier = 'local_only'"
            ).fetchone()[0]
        )
        snap["episodes_pending"] = int(
            conn.execute("SELECT COUNT(*) FROM episodes WHERE status='pending_curation'").fetchone()[0]
        )
    finally:
        conn.close()
    return snap


def get_agents_connect_status(
    data_dir: Path,
    *,
    workbench_url: str = "http://127.0.0.1:8765",
    home_dir: Path | None = None,
) -> dict[str, Any]:
    home = Path(home_dir).expanduser() if home_dir else Path.home()
    cmd, args, ready = resolve_mcp_command(data_dir)
    entry = build_mcp_server_entry(data_dir, workbench_url)
    clients = [_inspect_client_config(s, home_dir=home, expected_entry=entry) for s in DEFAULT_AGENT_CLIENTS]
    connected_count = sum(1 for c in clients if c["connected"])
    installed_count = sum(1 for c in clients if c["installed"])

    return {
        "server_name": MCP_SERVER_NAME,
        "command": cmd,
        "args": args,
        "binary_ready": ready,
        "data_dir": str(Path(data_dir).expanduser()),
        "workbench_url": workbench_url.rstrip("/"),
        "connected_count": connected_count,
        "installed_count": installed_count,
        "clients": clients,
        "universal_json": build_universal_json_snippet(data_dir, workbench_url),
        "codex_toml": build_codex_toml_block(data_dir, workbench_url),
        "curator_prompt": build_curator_prompt(curator_agent="my-agent", limit=5),
        "tools": MCP_TOOL_CATALOG,
        "visibility": build_agent_visibility_snapshot(data_dir),
    }


def test_mcp_stdio_handshake(
    data_dir: Path,
    *,
    workbench_url: str = "http://127.0.0.1:8765",
    timeout_s: float = 10.0,
) -> dict[str, Any]:
    """Spawn `raw-memory mcp` and verify a real JSON-RPC 2.0 MCP initialize + tools/list + resources/list handshake."""
    cmd, args, ready = resolve_mcp_command(data_dir)
    if not ready:
        return {"ok": False, "error": "MCP binary not executable", "command": cmd}

    env = {
        **os.environ,
        "CONTEXT_HUB_DATA_DIR": str(Path(data_dir).expanduser()),
        "CONTEXT_HUB_WORKBENCH_URL": workbench_url.rstrip("/"),
        "PYTHONUNBUFFERED": "1",
    }
    requests_payload = "\n".join(
        [
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {},
                        "clientInfo": {"name": "raw-memory-workbench", "version": "0.4.0"},
                    },
                }
            ),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "resources/list", "params": {}}),
        ]
    ) + "\n"

    t0 = time.monotonic()
    responses: dict[int, dict[str, Any]] = {}
    stderr_out = ""
    try:
        proc = subprocess.Popen(
            [cmd, *args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write(requests_payload)
        proc.stdin.flush()
        deadline = time.monotonic() + timeout_s
        import select

        while time.monotonic() < deadline and len(responses) < 3:
            remaining = max(0.05, deadline - time.monotonic())
            ready_r, _, _ = select.select([proc.stdout], [], [], min(0.25, remaining))
            if not ready_r:
                if proc.poll() is not None:
                    break
                continue
            line = proc.stdout.readline()
            if not line:
                break
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(msg, dict) and isinstance(msg.get("id"), int):
                responses[msg["id"]] = msg
        with contextlib.suppress(OSError):
            proc.stdin.close()
        try:
            proc.wait(timeout=1.5)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                proc.kill()
        if proc.stderr is not None:
            stderr_out = (proc.stderr.read() or "").strip()
    except OSError as exc:
        return {"ok": False, "error": str(exc), "command": cmd}

    latency_ms = round((time.monotonic() - t0) * 1000.0, 1)
    init_res = (responses.get(1) or {}).get("result") or {}
    tools_list = ((responses.get(2) or {}).get("result") or {}).get("tools") or []
    res_list = ((responses.get(3) or {}).get("result") or {}).get("resources") or []
    ok = bool(init_res and tools_list)
    return {
        "ok": ok,
        "command": cmd,
        "args": args,
        "latency_ms": latency_ms,
        "server_name": ((init_res.get("serverInfo") or {}).get("name") or MCP_SERVER_NAME),
        "protocol_version": str(init_res.get("protocolVersion") or ""),
        "tool_count": len(tools_list),
        "tool_names": [str(t.get("name") or "") for t in tools_list if isinstance(t, dict)],
        "resource_count": len(res_list),
        "resource_uris": [str(r.get("uri") or "") for r in res_list if isinstance(r, dict)],
        "error": "" if ok else (stderr_out[:400] or "handshake incomplete"),
    }


def preview_agent_context_pack(
    store: HubStore,
    *,
    query: str | None = None,
    project: str | None = None,
    workbench_url: str = "http://127.0.0.1:8765",
) -> dict[str, Any]:
    """Return the exact privacy-filtered Context Pack an MCP Agent would receive."""
    pack = store.get_context_pack(
        query=(query or "").strip() or None,
        project=(project or "").strip() or None,
        minutes=240,
        max_tokens=1600,
        agent=True,
        workbench_base_url=workbench_url.rstrip("/"),
    )
    return {
        "ok": True,
        "query": (query or "").strip(),
        "project": (project or "").strip() or None,
        "pack": pack,
    }
