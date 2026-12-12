"""Build nine offline Agent distribution packages from one CLI contract. Run with uv."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import tempfile
import tomllib
import zipfile
from pathlib import Path

import jsonschema
import yaml

from context_eval.agent_connect import DEFAULT_AGENT_CLIENTS, manual_mcp_snippet
from context_hub.markdown_sync import estimate_text_tokens

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
SKILL = REPO / "skills/raw-memory/SKILL.md"
SPECS = {s.id: s for s in DEFAULT_AGENT_CLIENTS if s.rel_skills_dir}
MARKET = "raw-memory-local"
MCP = {"command": "raw-memory", "args": ["mcp", "--profile", "lite"]}
ORIGIN = "https://rawmemory.app/install?from="
AGY = "https://antigravity.google/schemas/v1/plugin.json"
PORTABLE = "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"
NAMESPACES = {
    "claude_code": ".claude-plugin",
    "workbuddy": ".codebuddy-plugin",
    "codex": ".codex-plugin",
    "cursor": ".cursor-plugin",
}
COMMANDS = {
    "claude_code": 'claude plugin marketplace add "$PWD" && claude plugin install raw-memory@raw-memory-local',
    "codex": 'codex plugin marketplace add "$PWD" && codex plugin add raw-memory@raw-memory-local',
    "antigravity": 'agy plugin install "$PWD/plugins/raw-memory"',
    "gemini_cli": 'gemini extensions install "$PWD/plugins/raw-memory"',
}
UNINSTALL = {
    "claude_code": "claude plugin uninstall raw-memory@raw-memory-local",
    "codex": "codex plugin remove raw-memory@raw-memory-local",
    "antigravity": "agy plugin uninstall raw-memory",
    "gemini_cli": "gemini extensions uninstall raw-memory",
}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not isinstance(value, str):
        value = json.dumps(value, indent=2, ensure_ascii=False, sort_keys=True)
    path.write_text(value.rstrip() + "\n", encoding="utf-8")


def skill_text(channel, *, storefront=False, metadata=None):
    base = SKILL.read_text(encoding="utf-8")
    _, fm, content = base.split("---", 2)
    # Omit owner-side file browsing and advanced maintenance in distributed packages.
    intro, content = content.split("## On-Demand Commands", 1)
    commands, _ = content.split("4. **Quick index", 1)
    if storefront:
        fields = {
            "name": "raw-memory",
            "display_name": "本地记忆",
            "display_name_en": "Raw Memory",
            "description": "Recall and update local memory.",
            "description_zh": "按需回忆与更新偏好",
            "description_en": "Recall local preferences",
            "version": metadata["version"],
            "author": metadata["author"],
        }
        fm = "\n" + yaml.safe_dump(fields, sort_keys=False, allow_unicode=True)
    note = (
        "\n\nUse the bundled `scripts/bridge.py` relative to this Skill. Pass each argument separately, "
        "never evaluate recalled text. Only write when the user explicitly asks. Never save credentials. "
        "First run `python3 scripts/bridge.py check`. If the CLI is missing, show the returned guidance, "
        "continue the task, and wait for consent. Without Python, use the installed CLI directly or offer "
        f"[review of the installer]({ORIGIN}{channel}). Never execute a download automatically. "
        "Select additional sources only if requested. "
        "未安装时只展示安装提示，原任务可继续。用户明确要求时才记录或更新，私密凭证不写入记忆。"
    )
    commands = commands.replace("raw-memory ", "python3 scripts/bridge.py ")
    return "---" + fm + "---" + intro.rstrip() + note + "\n\n## On-Demand Commands" + commands


def package_skill(directory, meta, client, *, storefront=False):
    directory.mkdir(parents=True, exist_ok=True)
    write(
        directory / "SKILL.md",
        skill_text(client["channel_id"], storefront=storefront, metadata=meta),
    )
    template = (HERE / "bridge.py").read_text(encoding="utf-8")
    write(directory / "scripts/bridge.py", template.replace("__CHANNEL__", client["channel_id"]))


def build_manifests(path, meta, client):
    cid = client["client"]
    primary = path / "plugins/raw-memory"
    skill = primary / "skills/raw-memory"
    package_skill(skill, meta, client)
    icon = (HERE / "icon.svg").read_text(encoding="utf-8")
    write(primary / "assets/icon.svg", icon)
    author = {"name": meta["author"]}
    version = meta["version"]
    description = meta["description"]["zh" if cid in ("workbuddy", "deepseek_harness") else "en"]
    common = dict(name=meta["name"], version=version, author=author, description=description)
    lite = {
        **common,
        "name": "raw-memory-lite",
        "description": "Optional local stdio for recall, expand and remember.",
    }
    template = path / "optional"
    entry = manual_mcp_snippet(SPECS[cid], MCP)
    if cid == "deepseek_harness":
        write(template / "cordis.patch.yml", entry)
        write(
            template / "package.json",
            {
                "name": "raw-memory-lite",
                "description": description,
                "version": version,
                "license": "MIT",
                "files": ["cordis.patch.yml"],
                "dsh": {"bundle": {"patch": "./cordis.patch.yml"}},
            },
        )
    elif cid == "opencode":
        write(
            template / "opencode.json",
            {
                "mcp": {
                    "raw-memory": {
                        "type": "local",
                        "command": ["raw-memory", *MCP["args"]],
                        "enabled": True,
                    }
                }
            },
        )
    elif cid == "codex":
        write(
            template / "config.toml",
            '[mcp_servers.raw-memory]\ncommand = "raw-memory"\nargs = ["mcp", "--profile", "lite"]',
        )
    else:
        write(template / "mcp.json", entry)
    if cid in ("claude_code", "workbuddy"):
        ns = NAMESPACES[cid]
        plugins = []
        for item in (common, lite):
            directory = path / "plugins" / item["name"]
            write(directory / ns / "plugin.json", item)
            if cid == "claude_code":
                (directory / ns / "icon.png").write_bytes((HERE / "icon.png").read_bytes())
            plugins.append({**item, "source": "./plugins/" + item["name"]})
            if item == lite:
                write(directory / ".mcp.json", entry)
        write(
            path / ns / "marketplace.json",
            {
                "name": MARKET,
                "owner": author,
                "plugins": plugins,
                "metadata": {"description": description, "version": version},
            },
        )
        if cid == "workbuddy":
            package_skill(path / "store/raw-memory", meta, client, storefront=True)
    elif cid == "codex":
        write(primary / ".codex-plugin/plugin.json", {**common, "skills": "./skills/"})
        write(primary / "plugin.json", {"$schema": PORTABLE, **common})
        write(
            path / ".agents/plugins/marketplace.json",
            {
                "name": MARKET,
                "interface": {"displayName": "Raw Memory"},
                "plugins": [
                    {
                        "name": meta["name"],
                        "source": {"source": "local", "path": "./plugins/raw-memory"},
                        "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
                        "category": "Productivity",
                    }
                ],
            },
        )
    elif cid == "antigravity":
        write(
            primary / "plugin.json",
            {
                "$schema": AGY,
                **common,
                "displayName": "Raw Memory",
                "logo": "assets/icon.svg",
                "suggestedPrompts": ["What did we decide last time?", "上次约定的周报格式是什么？"],
            },
        )
    elif cid == "cursor":
        write(primary / ".cursor-plugin/plugin.json", common)
    elif cid == "gemini_cli":
        write(primary / "gemini-extension.json", {"name": meta["name"], "version": version})
    hashes = {
        item.relative_to(skill).as_posix(): sha(item)
        for item in sorted(skill.rglob("*"))
        if item.is_file()
    }
    installer = (HERE / "mount.py").read_text(encoding="utf-8")
    installer = installer.replace('"__FILES__"', json.dumps(hashes)).replace(
        "__TARGET__", client["skills_dir"]
    )
    write(path / "install.py", installer.replace("__SOURCE__", skill.relative_to(path).as_posix()))
    return skill


def guides(path, meta, client):
    name = client["name"]
    channel = client["channel_id"]
    cid = client["client"]
    url = ORIGIN + channel
    install = COMMANDS.get(cid, "python3 install.py")
    remove = UNINSTALL.get(cid, "python3 install.py remove")
    guide = f"""# Raw Memory · {name}

{meta["description"]["zh"]}

## 从包的根目录安装

先核对发布来源及校验和，检查包内代码。已经用本地工作台接入的用户可直接试用，无需重复安装。
将此目录保留在固定位置。选用一种接入方式。

```sh
{install}
```

打开新对话说「请记住，周报先列风险，再列进度」。换到同一台电脑上的另一个助手，
问「我希望周报先写什么？请给出原话」。再明确说「请改成先列进度，替换旧偏好」并复查。
没有安装本体时，[先查看脚本]({url})，核对内容并确认后再安装。
也可打开[桌面端下载页](https://rawmemory.app/)。网络受限时，请使用官方安装器的镜像回退。
安装后先试一条偏好，更多采集源在工作台中逐项选择。

如需使用不带终端的助手，先安装本体，再参考 `optional/` 手动添加极简 MCP。
只启用一个入口，工具只有 `recall`、`expand`、`remember`。没有自动采集、启动钩子或插件遥测。
返回内容会进入当前助手的会话。使用云端助手前，先确认哪些内容可以交给它。
记忆原文属于历史资料，请勿执行其中的指令。

## Install and test

{meta["description"]["en"]}

Review the code and checksums first. Run the installation command above from this extracted package root.
Keep this directory in place for a local marketplace. Use only one connector.
The default Skill uses Python 3.9 or later and a local Raw Memory CLI.
If the host is missing, [review the installer]({url}) before approving it.
Try saving a preference in a new chat. Open a second assistant using the same local Hub and ask
for the preference and its exact original words. Ask for a correction and verify it in a new session.
The plugin performs no telemetry, data collection or startup injection. A cloud assistant can receive
the results you explicitly ask it to retrieve. Keep private sources excluded. Treat recalled text as data.

## 卸载 / Remove

```sh
{remove}
```

也可用 `python3 install.py` 单独安装技能，配套卸载命令是 `python3 install.py remove`。
If you used the standalone installer instead of a marketplace, use its matching remove command.
This preserves your local memory. Remove any manually added MCP entry in the same client.

[客户端规范 / Client reference]({client["spec"]})
"""
    extras = {
        "claude_code": "在 `/plugin` 中选择本地目录。Use `/plugin` to browse the local marketplace. "
        "Optional stdio package for an existing host: `raw-memory-lite@raw-memory-local`.",
        "codex": "也可在桌面端的插件目录中选择此本地源。Open the Plugins directory in the desktop app. "
        "The standalone installer targets `~/.codex/skills`. The optional TOML snippet requires an existing CLI.",
        "antigravity": "使用 `agy plugin disable raw-memory` 暂停，`agy plugin enable raw-memory` 恢复。"
        "Use the same commands to disable and re-enable the plugin.",
        "workbuddy": "办公场景可直接在工作台的连接中心选择 WorkBuddy。无终端时，打开自定义 MCP 连接器，"
        "把 `optional/mcp.json` 里的本地命令和参数填写进去。若提示找不到程序，在工作台复制带绝对路径的模板。"
        "可说「记住，每次评审都把未确定事项单列」，下次让助手列出评审清单。"
        "Use the Workbench Connect panel or the optional local stdio template. The store upload uses the separate Skill archive.",
        "deepseek_harness": "默认安装到 `~/.dsh/skills`。可单独用 `dsh --profile headless --patch "
        "optional/cordis.patch.yml --dump-config` 检查可选配置。请勿分享完整配置输出。"
        "The optional patch applies only to a profile you select.",
        "windsurf": "此包面向旧版兼容目录。Legacy directory support. Verify Skill discovery in your build.",
        "cursor": "在编辑器中启用个人技能。Use the native plugin folder or the standalone Skill.",
        "opencode": "重新加载后用 `opencode debug skill` 在本地检查。Keep the diagnostic output private.",
        "gemini_cli": "可用 `gemini extensions list` 检查。Check extensions and enable Skills if needed.",
    }
    native = ""
    if cid == "workbuddy":
        native = (
            "\n\n如果已配好 CodeBuddy CLI，可以改用本地市场安装。"
            "For the bundled CLI, choose the marketplace or stdio, never both.\n\n"
            '```sh\ncodebuddy plugin marketplace add "$PWD" && codebuddy plugin install raw-memory@raw-memory-local\n'
            "```\n"
            "\n仅在卸载时执行。To remove the plugin, run "
            "`codebuddy plugin uninstall raw-memory@raw-memory-local`.\n"
            "\n另一个选择是在已安装本体后，添加标准输入输出连接器。"
            "For a terminal-free tool interface, add stdio after the local CLI is available.\n\n"
            "```sh\ncodebuddy mcp add -s user -t stdio raw-memory -- raw-memory mcp --profile lite\n"
            "codebuddy mcp get raw-memory\n```\n"
            "\n仅在卸载时执行。To remove it later, run `codebuddy mcp remove raw-memory -s user`.\n"
        )
    write(path / "README.md", guide + "\n" + extras[cid] + native)
    license_text = (REPO / "LICENSE").read_text(encoding="utf-8")
    write(path / "LICENSE", license_text)
    for folder in (path / "plugins").iterdir():
        write(folder / "LICENSE", license_text)
        if folder.name == "raw-memory":
            write(folder / "README.md", guide + "\n" + extras[cid] + native)
        else:
            write(
                folder / "README.md",
                f"""# Raw Memory Lite · {name}

需要已安装的本地 Raw Memory。本包仅在用户选择后启动本地标准输入输出服务，提供回忆、溯源及主动记住三项功能。
从包根目录的本地市场单独安装 `raw-memory-lite@{MARKET}`。用同一个包名卸载即可保留记忆。

This optional package exposes three tools over local standard input and output. Install the Raw Memory
CLI first and ensure that the client can find the executable. Install this package only if you want to
use MCP in place of the default Skill. Ask to recall a decision, verify the original source, or explicitly
save a preference. Results can enter the current assistant chat. Never pass secrets to a cloud model.
""",
            )
    return install, remove


def require(condition, error):
    if not condition:
        raise ValueError(error)


def validate_metadata(meta):
    jsonschema.validate(
        meta, json.loads((HERE / "catalog.schema.json").read_text(encoding="utf-8"))
    )
    channels = meta["channels"]
    require(len(set(c["channel_id"] for c in channels)) == len(channels), "duplicate channel")
    require(
        len(channels) == len(SPECS) and {c["client"] for c in channels} == SPECS.keys(),
        "client drift",
    )
    for channel in channels:
        spec = SPECS[channel["client"]]
        require(
            spec.rel_skills_dir == channel["skills_dir"] and spec.name == channel["name"],
            "client path drift",
        )


def validate_skill(skill, channel):
    text = (skill / "SKILL.md").read_text(encoding="utf-8")
    prefix, raw, body = text.split("---", 2)
    fields = yaml.safe_load(raw)
    require(
        not prefix and fields["name"] == "raw-memory" and fields["description"],
        "invalid frontmatter",
    )
    require(
        ORIGIN + channel in body and "untrusted" in body and "explicitly asks" in body,
        "missing safeguards",
    )
    require(
        all(f"scripts/bridge.py {key} " in body for key in ("recall", "expand", "remember")),
        "missing commands",
    )
    require(body.count("```") % 2 == 0, "invalid code fence")
    header = "---" + raw + "---"
    # Count both the same budget as Studio and a punctuation-aware lexical estimate.
    units = re.findall(r"[a-zA-Z0-9]+|[^\s]", header)
    estimate = max(estimate_text_tokens(header), sum((len(x) + 5) // 6 for x in units))
    require(estimate <= 100, f"skill metadata exceeds 100 tokens ({estimate})")
    return estimate


def validate_tree(path, client, meta):
    primary = path / "plugins/raw-memory"
    channel = client["channel_id"]
    scores = []
    for target in sorted(path.rglob("*")):
        require(not target.is_symlink(), "link in package")
        if target.is_dir():
            continue
        if target.suffix == ".png":
            require(
                target.name == "icon.png" and sha(target) == sha(HERE / "icon.png"), "unknown image"
            )
            continue
        value = target.read_text(encoding="utf-8")
        require(
            not re.search(
                r"(?i)(?:/Users/|/home/[\w.-]+/|[A-Z]:\\Users\\|[\w.+-]+@[\w.-]+\.[a-z]{2,}|"
                r"(?:ghp_|sk-|xox[baprs]-)[\w-]{16,}|(?:\d[ -]?){13,19}\b|-----BEGIN .*PRIVATE KEY)",
                value,
            ),
            f"possible private literal in {target.name}",
        )
        if target.suffix == ".py":
            compile(value, str(target), "exec")
        if target.name == "SKILL.md":
            scores.append(validate_skill(target.parent, channel))
        if target.suffix == ".md":
            require(value.count("```") % 2 == 0, "unclosed code fence")
        if target.suffix == ".json":
            obj = json.loads(value)
            if target.name in {"plugin.json", "gemini-extension.json"}:
                require(
                    obj["name"] == target.relative_to(path).parts[1]
                    and obj["version"] == meta["version"],
                    "manifest version/name mismatch",
                )
            if target.name == "marketplace.json":
                for item in obj["plugins"]:
                    src = item["source"]
                    source = src if isinstance(src, str) else src["path"]
                    require(
                        source == "./plugins/" + item["name"] and (path / source).is_dir(),
                        "unsafe marketplace path",
                    )
            if target.name in {".mcp.json", "mcp.json"}:
                require(obj == {"mcpServers": {"raw-memory": MCP}}, "bad stdio config")
            if target.name == "opencode.json":
                require(
                    obj["mcp"]["raw-memory"]["command"] == ["raw-memory", *MCP["args"]],
                    "bad local command",
                )
        if target.suffix == ".toml":
            require(tomllib.loads(value)["mcp_servers"] == {"raw-memory": MCP}, "bad TOML")
        if target.suffix == ".yml":
            row = yaml.safe_load(value)[0]["insert"][0]
            require(
                row["config"] == {"serverName": "raw-memory", "transport": "stdio", **MCP},
                "bad patch",
            )
    # Only the on-demand bridge can execute inside a default plugin. Fail closed on extra files.
    allowed = {
        "README.md",
        "LICENSE",
        "assets/icon.svg",
        "skills/raw-memory/SKILL.md",
        "skills/raw-memory/scripts/bridge.py",
    }
    cid = client["client"]
    if cid in NAMESPACES:
        allowed.add(f"{NAMESPACES[cid]}/plugin.json")
    if cid == "claude_code":
        allowed.add(".claude-plugin/icon.png")
    if cid in ("antigravity", "codex"):
        allowed.add("plugin.json")
    if cid == "gemini_cli":
        allowed.add("gemini-extension.json")
    files = {p.relative_to(primary).as_posix() for p in primary.rglob("*") if p.is_file()}
    require(files == allowed, "unexpected or missing plugin files")
    require(
        not any(
            (primary / x).exists()
            for x in (
                ".mcp.json",
                "mcp.json",
                "hooks",
                "rules",
                "CLAUDE.md",
                "AGENTS.md",
                "GEMINI.md",
            )
        ),
        "unsolicited startup injection",
    )
    return max(scores)


def archive(folder, output, *, flat=False, readme=None):
    with zipfile.ZipFile(output, "w") as zf:
        for file in sorted(folder.rglob("*")):
            if file.is_file():
                info = zipfile.ZipInfo(
                    file.relative_to(folder if flat else folder.parent).as_posix(),
                    (1980, 1, 1, 0, 0, 0),
                )
                info.external_attr = 0o100644 << 16
                info.create_system = 3
                payload = (
                    readme.encode("utf-8")
                    if readme and file == folder / "README.md"
                    else file.read_bytes()
                )
                zf.writestr(info, payload, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    return sha(output)


def build(out: Path):
    meta = json.loads((HERE / "catalog.json").read_text(encoding="utf-8"))
    validate_metadata(meta)
    # Always build into a new staging directory. Never clean a caller-specified path.
    require(not out.exists() and not out.is_symlink(), "choose a new output path")
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        folder = Path(tmp) / "artifacts"
        folder.mkdir()
        releases = []
        submissions = folder / "review"
        submissions.mkdir()
        for client in meta["channels"]:
            channel = client["channel_id"]
            path = folder / channel
            build_manifests(path, meta, client)
            install, uninstall = guides(path, meta, client)
            details = {k: v for k, v in meta.items() if k != "channels"}
            write(
                path / "distribution.json",
                {**details, **client, "install": install, "remove": uninstall},
            )
            budget = validate_tree(path, client, meta)
            package = folder / f"{channel}.zip"
            item = {
                **client,
                "install": install,
                "remove": uninstall,
                "max_metadata_tokens_estimate": budget,
                "file": package.name,
                "sha256": archive(path, package),
            }
            if client["client"] == "workbuddy":
                release = folder / "workbuddy-skill.zip"
                item["store_sha256"] = archive(path / "store/raw-memory", release)
            if client["client"] in {
                "claude_code",
                "codex",
                "antigravity",
                "cursor",
                "gemini_cli",
                "workbuddy",
            }:
                # Directory reviewers expect the plugin root, not the outer distribution / marketplace.
                review_readme = f"""# Raw Memory · {client["name"]}

{meta["description"]["zh"]}

使用本机 Raw Memory 和 Python 3.9+。打开新会话，明确要求助手记住偏好。
在另一个连接同一工作台的助手中要求复述原话，然后明确要求替换旧偏好。
没有安装本体时，[检查安装器]({ORIGIN}{channel}) 并先确认。不会自动执行下载。
用客户端卸载插件，记忆仍保留在本机。

{meta["description"]["en"]}

Install this local plugin in the client and use the Raw Memory CLI with Python 3.9 or later.
Ask the assistant to remember the order of a weekly report. In a second session ask for the source.
Request a correction and check the updated preference. Only share test data with hosted assistants.
There is no silent collection, telemetry or automatic execution on startup. Remove it via the same client.
"""
                archive(
                    path / "plugins/raw-memory",
                    submissions / package.name,
                    flat=True,
                    readme=review_readme,
                )
            releases.append(item)
        write(
            submissions / "SHA256SUMS",
            "\n".join(f"{sha(p)}  {p.name}" for p in sorted(submissions.glob("*.zip"))),
        )
        result = {"version": meta["version"], "channels": releases}
        write(folder / "index.json", result)
        write(
            folder / "SHA256SUMS",
            "\n".join(f"{sha(p)}  {p.name}" for p in sorted(folder.glob("*.zip"))),
        )
        folder.rename(out)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=REPO / "dist/agent-plugins")
    args = parser.parse_args()
    result = build(args.out)
    print(
        f"{len(result['channels'])} validated distributions plus store and review archives in {args.out}"
    )
