# Clip for Agent · 剪贴板通道

macOS 菜单栏剪贴板客户端源码已独立维护于专有仓库，本仓库核心引擎负责快照校验、HTML 清洗与离线撤回对账：

1. **独立客户端仓库**：[**`rawmemory/ClipContext`**](https://github.com/rawmemory/ClipContext)（基于 Maccy 的 MIT 开源菜单栏剪贴板与可控快照导出）。
2. **核心采集器**（[`packages/collectors/src/context_collectors/clipcontext.py`](../../packages/collectors/src/context_collectors/clipcontext.py)）：
   - 读取 ClipContext 导出的 `Agent/clipboard.json` / `Raw/manifest.json`，完成 SHA-256 校验、PNG 压缩、来源 URL 提取、HTML-only 剪贴板清洗及离线撤回对账。
   - 命令：`uv run raw-collectors sync --collector clipcontext`
3. **架构分析文档**：见 [`docs/research/channel-clipboard.md`](../../docs/research/channel-clipboard.md)。
