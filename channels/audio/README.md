# Record for Agent · 音频录音通道

音频采集客户端源码已独立维护于专有仓库，本仓库核心引擎负责本地增量入库、ASR 转写与双端去重：

1. **独立客户端仓库**：[**`rawmemory/record-for-agent`**](https://github.com/rawmemory/record-for-agent)（iPhone + Apple Watch 连续录音、原生 iCloud Drive 交付、移动端四视图与撤回）与 [**`rawmemory/record-for-agent-skill`**](https://github.com/rawmemory/record-for-agent-skill)。
2. **核心采集器与管线**（[`packages/collectors/src/context_collectors/audio/`](../../packages/collectors/src/context_collectors/audio/)）：
   - 增量扫描本地 iCloud Drive / 收件箱音频与转写（WAL 快路径 + 双端重叠去重），支持本地 SenseVoice ASR。
   - 命令：`uv run raw-collectors sync --collector audio`
3. **架构与验收文档**：见 [`docs/AUDIO_EVIDENCE.md`](../../docs/AUDIO_EVIDENCE.md) 与 [`docs/research/channel-audio.md`](../../docs/research/channel-audio.md)。
