<p align="center">
  <a href="https://rawmemory.app/zh/"><img src="assets/raw-memory-banner.png" alt="Raw Memory · 本地优先个人记忆引擎与 macOS 桌面客户端" width="100%" /></a>
</p>

<h1 align="center">Raw Memory · 本地优先个人原始数据与记忆引擎</h1>

<p align="center">
  <a href="https://github.com/rawmemory/raw-memory/actions/workflows/ci.yml"><img src="https://github.com/rawmemory/raw-memory/actions/workflows/ci.yml/badge.svg" alt="CI" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-brightgreen.svg" alt="MIT License" /></a>
  <a href="https://github.com/rawmemory/raw-memory/releases"><img src="https://img.shields.io/github/v/release/rawmemory/raw-memory?include_prereleases&label=release" alt="Release" /></a>
  <a href="https://rawmemory.app/zh/"><img src="https://img.shields.io/badge/website-rawmemory.app%2Fzh-111111.svg" alt="中文官网" /></a>
  <a href="https://rawmemory.app/zh/benchmarks"><img src="https://img.shields.io/badge/LongMemEval--S_E2E-89.6%25_($0_cloud)-16a34a.svg" alt="LongMemEval-S 89.6% E2E" /></a>
  <a href="https://rawmemory.app/zh/benchmarks"><img src="https://img.shields.io/badge/LoCoMo_E2E-76.9%25_(All--5_80.6%25)-2563eb.svg" alt="LoCoMo 76.9% E2E" /></a>
  <a href="https://rawmemory.app/zh/mcp"><img src="https://img.shields.io/badge/SQLite_FTS5-1.93ms_p50-0f172a.svg" alt="1.93ms SQLite FTS5" /></a>
</p>

<p align="center">
  <a href="README.md">English</a> · <strong>简体中文</strong> · <a href="https://github.com/rawmemory">Raw Memory 组织</a> · <a href="https://github.com/rawmemory/raw-memory/releases">macOS 客户端 (.dmg)</a> · <a href="https://rawmemory.app/zh/mcp">CLI &amp; MCP</a> · <a href="https://rawmemory.app/zh/benchmarks">公开评测</a> · <a href="https://github.com/rawmemory/awesome-personal-context/blob/main/README.zh-CN.md">个人上下文图谱</a> · <a href="docs/PLUGIN_SDK.md">插件 SDK</a>
</p>

---

**Local-first 个人原始数据与证据门控记忆引擎（[`rawmemory.app`](https://rawmemory.app) · [`github.com/rawmemory`](https://github.com/rawmemory)）**：把你在 **AI 会话、剪贴板（`Clip for Agent`）、录音（`Record for Agent`）、浏览器（`Read for Agent`）、窗口焦点（`Focus for Agent`）、加密私密库（`Vault for Agent`）以及开放社区连接器插件（`.rmplugin`）** 中散落的真实数字生活沉淀为不可变 `L0` 原档、`L1` 毫秒级混合 BM25 索引与跨源链接、`L2` 人机共读 Markdown / Wiki v6 档案、`Project Profiles` 项目静态档案与 `L3` 双时序决策台账。

> **核心原则**：
> 1. **零内置云端密钥**：引擎不捆绑付费模型 API，通过 **7 工具 Compact MCP（5 核心记忆 + 2 分级 Vault）+ 4 层可靠性机制** 复用你已有的 Agent 算力（Claude Code / Cursor / Codex / Antigravity / Windsurf / Claude Desktop）执行召回与离线整理。
> 2. **存“真相指针”，不存“瞬时外部状态”**：项目静态身份、仓库与实时状态查询入口归入 `Project Profile`，瞬时 Build/PR 快照绝不污染长期个人记忆。
> 3. **一问一答强溯源**：每条决策与记忆都绑定真实 `evidence_ids`，Agent 对话证据自动带出 `±1` 轮问答上下文窗口，并经过 Claim-to-Evidence 忠实度与 Anti-Noise 门禁校验。
> 4. **分级加密私密库（Vault for Agent）**：独立逐条 **AES-256-GCM** 加密存储；T1 基础资料免密直读、T2 敏感字段触发原生 macOS Touch ID 审批、T3 凭据明文永不进入 AI 对话，仅限域名绑定单次 Blind Fill 或脱敏盲执行。

### 公开端到端基准实测（纯本地 CPU · 官方 `openai/gpt-4o` 裁判 · `$0` 入库费）

| 权威基准 | **Raw Memory（纯本地 CPU · `$0` 云端入库）** | 公开竞品参照 | Prompt Token 节省 |
| :--- | :--- | :--- | :---: |
| **[LongMemEval-S 端到端](https://rawmemory.app/zh/benchmarks)** (ICLR 2025 · 500 题) | **`89.6%` (`448/500`)**（`abstention` `100%`、`knowledge-update` `95.8%`） | Supermemory v4 `81.6%` · Zep/Graphiti `71.2%` · Full-Context GPT-4o `~60.6–64.0%` | **`-92.3%`** (`9,630` vs `124,792`) |
| **[LoCoMo Curated 端到端](https://rawmemory.app/zh/benchmarks)** (ACL 2024 · 4 类) | **`76.9%`** (`gemini-2.5-flash`) / **`76.0%`** (`gpt-4o-mini`) · 全 5 类 **`80.6%`** | Zep `75.1%` · Full-Context GPT-4o `72.9%` · Mem0g `68.4%` · Mem0 `66.9%` | **`-94.7%`** (`1,395` vs `26,537`) |
| **纯 SQLite FTS5 Hybrid BM25+RRF** | **LongMemEval-S Sess R@5 `96.6%`** · **过期决策泄漏 `0.0%`** (RFC-0003) | 零 GPU · 零云端向量库 · 零云端 Embedding API | **`1.93 ms` p50** |

> 完整分维度评测、诚实短板披露（LoCoMo Multi-hop 目前为 `48.0%`）与两行复现命令见 **[rawmemory.app/zh/benchmarks](https://rawmemory.app/zh/benchmarks)** · **[`benchmarks/README.md`](benchmarks/README.md)** · **[竞品横评](https://rawmemory.app/compare/)**。

---

## 本仓库包含的核心组件（引擎 + 原生桌面 App 一体仓）

本仓库是 **[Raw Memory](https://github.com/rawmemory)** 组织的官方主仓，统一维护本地记忆引擎与原生桌面客户端（版本与安装包同步发布）：

| 组件 | 路径 | 说明 |
| :--- | :--- | :--- |
| **`Raw Memory.app`（macOS 14+）** | [`native/RawMemoryApp/`](native/RawMemoryApp/README.md) | 原生 SwiftUI 菜单栏客户端、嵌入式工作台与焦点采集，安装包见 [Releases](https://github.com/rawmemory/raw-memory/releases) |
| **核心引擎与 CLI / MCP** | [`packages/hub/`](packages/hub/) · [`packages/collectors/`](packages/collectors/) | `L0–L4` SQLite FTS5 混合检索、Wiki Vault、`~47-token` CLI 与 7 工具 Compact MCP |
| **分级加密私密库** | [`packages/vault/`](packages/vault/README.md) | 逐条 AES-256-GCM 加密存储、Touch ID 审批与域名绑定 Blind Fill |
| **工作台与评测套件** | [`web/`](web/) · [`packages/eval/`](packages/eval/) · [`benchmarks/`](benchmarks/README.md) | 本地 `:8765` Workbench UI、一键接入 Agent Studio 与 LoCoMo / LongMemEval 基准 |
| **`Read for Agent` 浏览器扩展** | [`extensions/browser/`](extensions/browser/README.md) | MV3 扩展，Defuddle 正文提纯、有效停留门控与 Vault 盲填 |

---

## 快速安装（2 分钟开箱 · 本地永久 $0）

### 方式 1 · 复制一段话给你的 AI Agent 自动安装并初始化（推荐）

直接把下面这段话粘贴给 **Claude Code、Cursor、Codex、Antigravity 或 Windsurf**，Agent 会自动完成下载、引擎检查、首次安全增量同步并接入 7 工具 Compact MCP：

```text
请帮我下载、安装并初始化 Raw Memory：先读取 https://rawmemory.app/agent-install.md（如无法联网读取，则按 macOS Apple Silicon 运行 `curl -fsSL https://rawmemory.app/install | bash`，或克隆 https://github.com/rawmemory/raw-memory 用 `uv sync` 安装），完成本地引擎检查、首次安全同步并自动接入当前 Agent 的 7 工具 Compact MCP，然后用两三个简单问题引导我生成首批记忆、配置后续每日维护方式，并告诉我工作台地址。
```

> 审查完整的非破坏性执行步骤：**[`docs/AGENT_INSTALL.md`](docs/AGENT_INSTALL.md)** · **[`rawmemory.app/agent-install.md`](https://rawmemory.app/agent-install.md)**

### 方式 2 · 终端一行命令安装（macOS 14+ Apple Silicon）

```bash
curl -fsSL https://rawmemory.app/install | bash
```

- 自动部署 TCC 安全的隔离 Python 3.12 运行时（`~/.local/share/context-hub-v2/runtime`）、`Raw Memory.app`、`Read for Agent` MV3 扩展、配套组件与一键脱敏诊断工具 `rawmemory-diagnostics`（绝不改动已有记忆库）。
- 完整 6 步核心试用清单、手动下载包与反馈入口见 **[`rawmemory.app/beta`](https://rawmemory.app/beta)**。

---

## 架构一览

详细设计见 **[RFC-0002：Raw Memory & Agent-as-Curator](docs/rfc/0002-hub-v2-agent-curator.md)** 与 **[RFC-0003：Reflexive Meta Memory Benchmark](docs/rfc/0003-meta-memory-benchmark.md)**。

```text
X for Agent 基础采集矩阵 + 开放社区连接器总线
  ├─ AI Sessions (11 端, No-Echo 防回环)     ├─ Record for Agent (iOS/Watch + 本地 SenseVoice Skill)
  ├─ Clip for Agent (macOS 剪贴板, PNG 无损)  ├─ Read for Agent (Chrome/Arc/Safari + MV3 Defuddle + Blind Fill)
  ├─ Focus for Agent (0ms macOS 焦点停留)     ├─ Vault for Agent (AES-256-GCM T1/T2/T3 + Touch ID 审批)
  └─ Community Connectors (.rmplugin 独立插件进程 → 开放总线 POST /api/v2/events/batch)
                       │
                       ▼
Raw Memory 引擎: L0 raw/ (不可变原档) + L0.5 blobs/
              ──► L1 hub.sqlite3 (SQLite WAL + CJK/EN Hybrid BM25 + Episode↔Turn RRF + 跨源链接)
              ──► Project Profiles (项目静态档案 & Live Status Pointers)
              ──► L2 Episodes + Wiki v6 + Feed Diffs + markdown/ (≤200 行 MEMORY.md / projects / daily)
              ──► L3 Bi-Temporal Decisions & Personal Memories (支持 supersede / retract / ±1 问答证据窗)
              ──► L4 7-Tool Compact MCP (`raw-memory mcp --profile compact`) + Debug Workbench (:8765)
```

---

## 产品模块状态

| 渠道 / 模块 | 产品名 | 形态 / 路径 | 状态 | 核心能力 |
| :--- | :--- | :--- | :---: | :--- |
| 🧠 后端引擎 | **`Raw Memory`** | [`packages/hub/`](packages/hub/README.md) · `raw-memory` | ✅ 运行中 | L0–L4 存储、混合 BM25+RRF、Wiki v6、`Project Profiles`、双时序决策、7 工具 Compact MCP |
| 🍏 桌面端 | **`Raw Memory.app`** | [`native/RawMemoryApp/`](native/RawMemoryApp/README.md) | ✅ 已落地 | 原生 macOS 菜单栏健康守护、应用托管引擎（TCC 归属）、EventKit 日历/提醒、Touch ID Vault 审批、资源与低电量降频 |
| 📊 评测与调试 | **`Raw Memory Eval`** | [`packages/eval/`](benchmarks/README.md) · `raw-memory-eval` | ✅ 运行中 | 本地调试工作台（`:8765`）、接入 Agent Studio、Feed Diffs、LoCoMo / LongMemEval / RFC-0003 反身性基准 |
| 🔐 私密库 | **`Vault for Agent`** | [`packages/vault/`](packages/vault/README.md) · `raw-vault` | ✅ 已落地 | 逐条 AES-256-GCM 加密孤岛、T1/T2/T3 分级 Broker、Touch ID 审批、域名绑定 Blind Fill 与脱敏盲执行 |
| 🌐 浏览器 | **`Read for Agent`** | [`extensions/browser/`](extensions/browser/README.md) + `browser.py` | ✅ 已落地 | WAL 无锁浏览历史 + MV3 v0.5.0 Defuddle 正文提纯、3 层有效停留、隐私防火墙与 Vault Blind Fill |
| 🤖 AI 会话 & 焦点 | **`ai_chat` & `Focus`** | [`packages/collectors/`](packages/collectors/src/context_collectors/) | ✅ 已落地 | 11 端 AI 会话断点续传（No-Echo）+ 0ms 原生前台窗口焦点采集 + 剪贴板/音频采集器 |
| 🔌 社区连接器 | **`Connector Plugins`** | [`docs/PLUGIN_SDK.md`](docs/PLUGIN_SDK.md) | ✅ 已落地 | 类似 Magpie 的开放 `.rmplugin` 协议、Zip-Slip 校验、社区 `registry.json` 目录订阅与脚手架工具链 |
| 🎙️ 语音配套 | **[`Record for Agent`](https://apps.apple.com/us/app/record-for-agent/id6831018336)** | iOS/watchOS + [`record-for-agent-skill`](https://github.com/rawmemory/record-for-agent-skill) | ✅ 已上线 (`v1.1.3`) | Watch/iPhone 免费录音（原生 iCloud Drive 直存 + 手表后台 AAC）+ 开源零 API SenseVoice-Small / 3D-Speaker 离线声纹分轨 Skill |

---

## 公开 Memory Benchmark 实测（纯本地 SQLite FTS5，零 Embedding API、零 GPU）

详细方法论、按维度拆解与复现命令见 **[`benchmarks/README.md`](benchmarks/README.md)**：

| Benchmark 套件 | 规模 | `v0.2.0` 旧引擎 | **`v0.3.0+` Hybrid BM25 + RRF** | p50 延迟 |
| :--- | :--- | ---: | ---: | ---: |
| **[LongMemEval-S](benchmarks/results/longmemeval_s.md)** (ICLR 2025) | 500 题 × ~48 会话 (246,750 轮) | Sess R@5 `3.2%` / Turn R@5 `0.0%` | **Sess R@5 `96.6%` · R@10 `98.5%` · Turn R@5 `77.0%`** | `1.93 ms` |
| **[LongMemEval-Oracle](benchmarks/results/longmemeval_oracle.md)** (ICLR 2025) | 500 题（证据会话精确定位） | Sess R@5 `3.2%` / Turn R@5 `0.0%` | **Sess R@1 `100.0%` · Turn R@5 `84.3%` · R@10 `93.0%`** | `0.64 ms` |
| **[LoCoMo Curated](benchmarks/results/locomo10_curated.md)** (ACL 2024) | 10 场长对话 (1,986 QA) | R@5 `0.1%` / R@10 `0.1%` | **R@5 `61.3%` · R@10 `72.5%` · All-R@10 `61.5%`** | `2.04 ms` |
| **[Reflexive Meta](benchmarks/results/reflexive_meta.md)** (RFC-0003) | 18 因果隔离案例 + 5 代防回声 | — | **Recall `100.0%` · Stale `0.0%` · 5-Gen Anti-Echo PASS** | `3.45 ms` |

---

## 源码开发快速开始

```bash
# 1. 安装依赖（Python 3.12 + uv）
uv sync --extra dev

# 2. 检查本机采集通道可用性（只读，不修改数据）
uv run raw-collectors doctor --collector all --since-days 7

# 3. 启动本地调试台（Workbench :8765）
uv run raw-memory-eval workbench --port 8765

# 4. 运行全量 lint、JS 检查、安全/中立性守卫与单测
make check-all
```

---

---

## Raw Memory 生态全景

| 仓库 | 定位 | 说明 |
| :--- | :---: | :--- |
| **[rawmemory/raw-memory](https://github.com/rawmemory/raw-memory)** | 核心引擎 + App | 本地优先个人记忆引擎、`Raw Memory.app`、`Read for Agent`、CLI/MCP 与 Touch ID Vault *（当前仓库）* |
| **[rawmemory/awesome-personal-context](https://github.com/rawmemory/awesome-personal-context)** | 中立研究图谱 | 严格人工审核的 73+ 纯个人上下文系统目录与四阶段闭环看板 |
| **[rawmemory/record-for-agent-skill](https://github.com/rawmemory/record-for-agent-skill)** | 官方语音 Skill | 零 API SenseVoice 离线转写与 3D-Speaker 声纹分轨（配套 [Record for Agent App](https://apps.apple.com/us/app/record-for-agent/id6831018336)） |
| **[BENZEMA216/rawmemory-connectors](https://github.com/BENZEMA216/rawmemory-connectors)** · **[社区目录](https://github.com/BENZEMA216/rawmemory-connectors-registry)** | 独立社区生态 | 与核心物理隔离的 `.rmplugin` 社区连接器与 SHA-256 校验目录 |

## 导航与开源治理

- **架构与协议**：[RFC-0002](docs/rfc/0002-hub-v2-agent-curator.md) · [RFC-0003](docs/rfc/0003-meta-memory-benchmark.md) · [事件 Schema](schema/context-event.schema.json) · [插件 SDK](docs/PLUGIN_SDK.md) · [Roadmap](ROADMAP.md)
- **开源社区**：[贡献指南 (CONTRIBUTING)](CONTRIBUTING.md) · [安全策略 (SECURITY)](SECURITY.md) · [行为准则 (CODE_OF_CONDUCT)](CODE_OF_CONDUCT.md) · [GitHub Discussions](https://github.com/rawmemory/raw-memory/discussions)
- **开源协议**：本项目基于 **[MIT License](LICENSE)** 开源。
