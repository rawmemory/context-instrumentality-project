# AI 对话历史

| 接入方式 | 支持的来源 |
| --- | --- |
| [本地增量采集](../../packages/collectors/src/context_collectors/ai_chat/collector.py)（9 个） | Antigravity、Codex、Claude Code、Cursor、OpenCode、Gemini CLI、WorkBuddy、QClaw、DeepSeek |
| [网页会话归档文件导入](../../packages/collectors/src/context_collectors/ai_chat/parsers.py)（2 种） | ChatGPT、Claude Web。需要用户提供导出文件，不会持续同步网页会话。 |

采集负责读取历史对话。要让助手主动召回记忆，请看 [Agent 接入指南](../../docs/AGENT_INSTALL.md)。`main` 上的 11 个预设中，9 个默认用 CLI Skill，2 个默认用 Lite MCP。其中 9 个支持自动写入 MCP 配置，DeepSeek Harness 和 WorkBuddy 需手动配置 MCP。
