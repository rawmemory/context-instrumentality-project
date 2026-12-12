# Raw Memory · 同一份本地记忆 / One local memory for nine assistants

让第一个助手记住「周报先写风险」。在第二个助手中问「上次说的周报格式是什么？请给出原话」。
改成「先写进展」后，新会话应以修正后的版本为准。两次明确说过的话都可独立核对。
以下为本地候选包及核验记录。尚未提交市场，使用合成内容演练，客户端对话中的模型表现需要单独验证。

Ask one assistant to save a weekly report format. Check the original words in another assistant using the same Hub.
Request an update, then verify the active preference. The default plugin is a single on-demand Skill.
It adds no session hooks, collection, telemetry or default MCP connection. A hosted assistant can receive
the retrieved results. Select what you share before using it. Use the optional lite connector only when needed.

## 构建并选择一个包 / Build and choose one package

```sh
uv run python agent-plugins/build_plugins.py --out dist/agent-plugins
uv run pytest tests/test_agent_plugin_distribution.py tests/test_agent_skill_channels.py
```

构建使用 [Skill](../skills/raw-memory/SKILL.md)、[分发元数据](catalog.json) 和客户端注册表。
输出目录必须是新路径，脚本不清理旧发布包。`index.json` 是官网入口及渠道的构建输入。
比对独立可信渠道发布的 `SHA256SUMS`，解压并进入对应目录后选一种接入方式。
有现成工作台连接的用户可以直接试用。默认 Python 桥接需要 3.9 或更新版本。
请将本地市场目录保留在原处。独立技能用 `python3 install.py remove` 卸载，不会删除本地记忆。

Build into a fresh directory. Verify checksums from a trusted source, extract the selected ZIP and
run its command from the extracted package root. Retain the local marketplace folder.
Read the bilingual README inside the archive for removal, alternative desktop setup and a walkthrough.
If no host is installed, the bridge displays a channel-specific link for review and waits for permission.
It never fetches the installer. A local TCP probe sends no user data to a listening service.

| 客户端 / reference | 安装 / install | 2026-12-13 本机校验 / local check |
|---|---|---|
| [Claude Code](https://code.claude.com/docs/en/plugin-marketplaces) | `claude plugin marketplace add "$PWD" && claude plugin install raw-memory@raw-memory-local` | 2.1.316，`--profile directory`、两个 manifest、安装、列表、启停及卸载 |
| [Codex](https://developers.openai.com/codex/plugins/build) | `codex plugin marketplace add "$PWD" && codex plugin add raw-memory@raw-memory-local` | 0.142.5，本地市场、启用、卸载、[标准清单](https://agent-plugins.org/schemas/1.0.0/plugin.schema.json)校验。桌面交互待验 |
| [Antigravity](https://antigravity.google/docs/build-plugins/) | `agy plugin install "$PWD/plugins/raw-memory"` | 1.5.30，严格验证无告警，安装、启停、卸载，[清单](https://antigravity.google/schemas/v1/plugin.json)校验 |
| [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness/blob/47f943859b/docs/subsystems/skills.md) | `python3 install.py` | 0.2.0-rc.2 的 headless profile 成功载入可选补丁。47f943859b 的原生文件读取器识别 `user-dsh` 并在移除后不再发现 |
| [WorkBuddy](https://open.workbuddy.cn/docs/skill) | `python3 install.py` 或工作台连接中心 | 5.2.7 随附 CodeBuddy 2.106.4，市场、安装、启停、卸载。可选 MCP 有本体时连接成功。桌面会话待验 |
| [Cursor](https://cursor.com/docs/plugins/building) | `python3 install.py` | 目录安装和卸载。CLI 接受 `--plugin-dir` 参数，未验证 IDE 发现 |
| [Gemini CLI](https://geminicli.com/docs/extensions/reference/) | `gemini extensions install "$PWD/plugins/raw-memory"` | 0.29.5，隔离的离线认证方式配置，校验、安装、启用、列表及卸载 |
| [OpenCode](https://opencode.ai/docs/skills/) | `python3 install.py` | 1.2.27，`opencode debug skill` 发现与移除均已验证 |
| [Windsurf](https://docs.windsurf.com/windsurf/cascade/skills) | `python3 install.py` | 兼容旧版目录，安装与移除已测，客户端不可用 |

![Claude Code 验证和安装命令的实际输出节选](claude-install.png)

## 验证范围 / Evidence and limits

- 9 个实际落盘入口在没有本体时都显示了正确的安装渠道。联网被禁用。WorkBuddy 自带 CLI 需要本机回环服务。
- 对同一个隔离的 `hub.sqlite3`，通过 Claude 包的脚本写入，经 Codex 包召回、Antigravity 包查原文，
  WorkBuddy 包显式替换。9 个包依次调用真实 CLI，全都召回新版本并能展开来源。仅一条生效偏好，两个原始事件。
  测试执行的是安装后的桥接脚本，未给九个云模型发对话。测试覆盖的客户端发现层级见上表。
- 启动元数据上限 100 tokens。构建时做确定性估算，同时对本版用 `cl100k_base`、`o200k_base` 和 Qwen3 tokenizer
  分别复核，普通 Skill 为 42、43、42，WorkBuddy 独立商店包为 70、65、63。实际窗口还取决于客户端封装。
- 发布前用官方校验工具复查实际提交物。默认包不含 `CLAUDE.md`、`AGENTS.md`、`GEMINI.md` 或启动钩子。
  无终端用户可用 [WorkBuddy 配置说明](../plugins/context-hub/README.md) 或对应的 `optional/`。
  仅 lite 三工具可选接入，已有手工配置只在原客户端管理。旧个人配置和额外文件需要保留。
- [分发与投稿核对表](SUBMISSION.md) 记录渠道、可提交物及明确的外部动作。
