# 插件分发核对表 / Release record

2026-12-13 · 0.1.0 候选。以下是投稿目的地，没有已提交记录、审核编号或公开上架链接。

`dist/agent-plugins/` 顶层是用户安装包。`review/` 是独立插件稿件，清单位于压缩包根目录。
两组内容各有 `SHA256SUMS`。WorkBuddy 技能商店另用 `workbuddy-skill.zip`。
不要将本地市场的外层目录、用户配置、录音、账号或本机测试日志交给审核方。

| 入口 | 候选材料与核对项 | 当前状态 |
|---|---|---|
| [Claude Code](https://code.claude.com/docs/en/plugin-marketplaces) | `review/claude-plugin.zip`、`claude-install.png`、512 像素图标。订阅源需保留 `.claude-plugin/marketplace.json` 及两个相对插件路径 | 主包与 lite 通过本地目录校验。待发布可访问的市场源并进行目录审核 |
| [OpenAI 插件](https://developers.openai.com/plugins/deploy/submission) | `review/codex-plugin.zip`，按 [desktop-only 要求](https://developers.openai.com/plugins/deploy/desktop-only) 如实说明依赖本地 CLI。不要把另行申请的本地 MCP 能力默认打入 | CLI 验证通过，待桌面端验收和组织提交资格确认 |
| [Antigravity](https://antigravity.google/docs/marketplace/) | `review/antigravity-plugin.zip`，含本地矢量图标，`agy plugin validate <zip> --strict --json` | 本地零 findings，待确认目录合作渠道 |
| [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness) | `deepseek-harness.zip`，默认 user-dsh Skill，可选 profile 补丁 | 可交付本地技能。未查到承诺可收录的公开商店，待社区维护方指引 |
| [WorkBuddy 开放平台](https://open.workbuddy.cn/docs/onboarding) | [Skill](https://open.workbuddy.cn/docs/skill) 选 `workbuddy-skill.zip`，CLI 本地插件选 `review/workbuddy-plugin.zip` | 安装及连接器演练通过，商店需发布主体及审核 |
| [Cursor](https://cursor.com/docs/plugins/building) | `review/cursor.zip`，先验 IDE 中实际发现 | 待 IDE 确认 |
| [Gemini CLI](https://geminicli.com/docs/extensions/reference/) | `review/gemini-cli.zip` | 本地识别扩展及技能，待发布扩展源 |
| [OpenCode](https://opencode.ai/docs/skills/) 与 [Windsurf](https://docs.windsurf.com/windsurf/cascade/skills) | `opencode.zip`、`windsurf.zip`，社区介绍中列清发现目录 | OpenCode 本地发现通过。Windsurf 需适用版本 |
| [Awesome MCP Servers](https://github.com/punkpeye/awesome-mcp-servers/blob/main/CONTRIBUTING.md) | 只介绍本地 stdio，附三工具配置、授权范围、公开仓库与许可证 | 待公开版本和投稿 |
| [Awesome Agent Skills](https://github.com/VoltAgent/awesome-agent-skills) | 独立 Skill 路径、触发条件、可运行示例，先检查分类、收录要求与重复条目 | 待公开版本和投稿 |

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
