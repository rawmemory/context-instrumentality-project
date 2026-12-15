# 插件分发核对表 / Release record

2026-12-15 · 0.1.1 公开分发与提审记录（公开多端插件仓：`https://github.com/rawmemory/raw-memory-plugins`；统一替换为原生 Raw Memory 品牌图标）。

`dist/agent-plugins/` 顶层是用户安装包。`review/` 是独立插件稿件，清单位于压缩包根目录。
两组内容各有 `SHA256SUMS`。WorkBuddy 技能商店另用 `workbuddy-skill.zip`。
不要将本地市场的外层目录、用户配置、录音、账号或本机测试日志交给审核方。

| 入口 | 候选材料与核对项 | 当前状态 |
|---|---|---|
| [Claude Code](https://code.claude.com/docs/en/plugin-marketplaces) | `review/claude-plugin.zip`、`claude-install.png`、512 像素图标；公开仓 `rawmemory/raw-memory-plugins` 含 `.claude-plugin/marketplace.json` | 已通过 `claude plugin validate --profile directory --strict`；目录提交按要求暂缓（门户需付费套餐） |
| [OpenAI 插件](https://developers.openai.com/plugins/deploy/submission) | 方案 A：公开仓 `rawmemory/raw-memory-plugins`（含完整 `extensions.com.openai.interface` + `requires_local_executor: true`）；方案 B：OAuth 2.1 Streamable HTTP Remote MCP（`https://mcp.rawmemory.app/mcp`，源码见 `packages/remote-mcp-edge/`）+ 通用 Skill ZIP（`--openai-remote-zip`） | 2026-12-14 已完成组织企业认证提审、`mcp.rawmemory.app` 域名校验与 OAuth 2.1 连接，元数据/Skill/4 工具全项 0 告警通过，**Version 0.2.0 已提交审核（In review）** |
| [Antigravity](https://antigravity.google/docs/marketplace/) | `review/antigravity-plugin.zip` + 公开仓 `rawmemory/raw-memory-plugins` | 2026-12-14 已提交 Antigravity Plugin Interest Form；`agy plugin validate --strict` 远端零 findings |
| [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness) | `rawmemory/raw-memory-plugins`（已标记 `dsh-plugin` topic）+ `deepseek-harness.zip` | 2026-12-14 已打通 `github.com/topics/dsh-plugin` 发现并发布 [Show Your Plugins! #15592](https://github.com/deepseek-ai/deepseek-harness/discussions/15592) |
| [WorkBuddy 开放平台](https://open.workbuddy.cn/docs/onboarding) | `workbuddy-skill.zip`（`display_name: Raw Memory 本地记忆`） | 2026-12-15 `v0.1.0` 已过审公开发布；已替换原生 Raw Memory 图标并提交 `v0.1.1` 更新审核（资产 ID `os_01bc8f2637ce9e0c`，审核中） |
| [Cursor](https://cursor.com/marketplace/publish) | `rawmemory/raw-memory-plugins`（`.cursor-plugin/plugin.json`） | 2026-12-14 已提交 Cursor Marketplace Publish 申请（审核中） |
| [Gemini CLI](https://geminicli.com/extensions/) | `rawmemory/raw-memory-plugins`（根级 `gemini-extension.json` + `gemini-cli-extension` topic） | 2026-12-14 已满足每日自动收录条件（`gemini extensions validate` 通过） |
| [OpenCode](https://opencode.ai/docs/skills/) 与 [Windsurf](https://docs.windsurf.com/windsurf/cascade/skills) | `opencode.zip`、`windsurf.zip` + `rawmemory.app/plugins` | 无封闭商店；已随官网与公开仓上线 |
| [Glama MCP Directory](https://glama.ai/mcp/servers/rawmemory/raw-memory) | `rawmemory/raw-memory` + `glama.json` | 2026-12-14 已上线并认证维护者，已配置图标与分类（Knowledge & Memory / Developer Tools / Coding Agents） |
| [Awesome MCP Servers](https://github.com/punkpeye/awesome-mcp-servers/blob/main/CONTRIBUTING.md) | 本地 stdio 介绍 + README Glama 反向链接 | 2026-12-14 已加 README Glama 徽章并提交目录 PR |
| [Awesome Agent Skills](https://github.com/VoltAgent/claude-code-skills) | `rawmemory/raw-memory-plugins/tree/main/skills/raw-memory` | 2026-12-14 已提交 [PR #1729](https://github.com/VoltAgent/claude-code-skills/pull/1729)（Context Engineering） |

## 双语简介 / Directory copy

Raw Memory 让不同助手共用电脑上的记忆。用一个助手记下周报格式，在另一个助手里查原话。
改主意时，告诉助手替换旧偏好。默认按需运行，无启动钩子或插件遥测。
本地 Raw Memory 和 Python 3.9+ 是使用桥接脚本的前提。云端助手可以收到你让它查询的内容。

Keep preferences and project decisions on your computer. Save a report format in one assistant,
verify the original wording in another, then update it when your plans change. The default Skill
runs on demand, with no session hook or plugin telemetry. The bridge requires a local Raw Memory
installation and Python 3.9+. Hosted assistants can receive the results you request.

## 提交前检查

- 用候选分支构建并验证实际 ZIP。在空配置中安装，确认没有改写已有规则、插件或自定义文件。
- 用两条合成偏好测试跨客户端召回、替换和溯源，另测私有记录不可见。
- 在官网核对下载校验和、无跟踪退出和用户主动确认。记录每个投稿返回的 URL、日期、版本及受理结果。
- 真正提交材料、公开帖子、绑定组织身份或发布版本都由相应维护者授权。勿把本次本机通过写成平台背书。
