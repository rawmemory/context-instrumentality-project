<p align="center">
  <a href="https://rawmemory.app"><img src="assets/raw-memory-banner.png" alt="Raw Memory — Local-First Personal Memory Engine &amp; macOS App" width="100%" /></a>
</p>

<h1 align="center">Raw Memory</h1>

<p align="center">
  <strong>Local-first personal raw data &amp; evidence-gated memory engine for any AI Agent.</strong><br />
  Keep your raw digital life on your own drive — connect Claude, Cursor, Codex, Antigravity &amp; ChatGPT via local MCP in 1.93 ms with zero cloud upload.
</p>

<p align="center">
  <a href="https://github.com/rawmemory/raw-memory/actions/workflows/ci.yml"><img src="https://github.com/rawmemory/raw-memory/actions/workflows/ci.yml/badge.svg" alt="CI" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-brightgreen.svg" alt="MIT License" /></a>
  <a href="https://github.com/rawmemory/raw-memory/releases"><img src="https://img.shields.io/github/v/release/rawmemory/raw-memory?include_prereleases&label=release" alt="Release" /></a>
  <a href="https://rawmemory.app"><img src="https://img.shields.io/badge/website-rawmemory.app-111111.svg" alt="Website" /></a>
  <a href="https://rawmemory.app/benchmarks"><img src="https://img.shields.io/badge/LongMemEval--S_E2E-89.6%25_($0_cloud)-16a34a.svg" alt="LongMemEval-S 89.6% E2E" /></a>
  <a href="https://rawmemory.app/benchmarks"><img src="https://img.shields.io/badge/LoCoMo_E2E-76.9%25_(All--5_80.6%25)-2563eb.svg" alt="LoCoMo 76.9% E2E" /></a>
  <a href="https://rawmemory.app/mcp"><img src="https://img.shields.io/badge/SQLite_FTS5-1.93ms_p50-0f172a.svg" alt="1.93ms SQLite FTS5" /></a>
</p>

<p align="center">
  <strong>English</strong> · <a href="README.zh-CN.md">简体中文</a> · <a href="https://github.com/rawmemory">Raw Memory Org</a> · <a href="https://github.com/rawmemory/raw-memory/releases">macOS App (.dmg)</a> · <a href="https://rawmemory.app/mcp">CLI &amp; MCP</a> · <a href="https://rawmemory.app/benchmarks">Benchmarks</a> · <a href="https://github.com/rawmemory/awesome-personal-context">Awesome Catalog</a> · <a href="docs/PLUGIN_SDK.md">Plugin SDK</a>
</p>

---

## What's Inside This Repository

This is the **official flagship repository** of the [Raw Memory](https://github.com/rawmemory) organization, housing both the local memory engine and native desktop client in one version-synchronized workspace:

| Component | Path | What it ships |
| :--- | :--- | :--- |
| **`Raw Memory.app` (macOS 14+)** | [`native/RawMemoryApp/`](native/RawMemoryApp/README.md) | Native SwiftUI menu bar shell, embedded Workbench, Focus capture & signed `.dmg` in [Releases](https://github.com/rawmemory/raw-memory/releases) |
| **Core Engine &amp; CLI / MCP** | [`packages/hub/`](packages/hub/) · [`packages/collectors/`](packages/collectors/) | `L0–L4` SQLite FTS5 Hybrid BM25+RRF engine, Wiki Vault, `~47-token` CLI &amp; 7-Tool Compact MCP |
| **Tiered Local Vault** | [`packages/vault/`](packages/vault/README.md) | Per-record AES-256-GCM encrypted vault with Touch ID approval &amp; origin-bound Blind Fill |
| **Web Workbench &amp; Evals** | [`web/`](web/) · [`packages/eval/`](packages/eval/) · [`benchmarks/`](benchmarks/README.md) | Local `:8765` Workbench UI, Connect Agents Studio &amp; LoCoMo / LongMemEval harness |
| **`Read for Agent` Extension** | [`extensions/browser/`](extensions/browser/README.md) | MV3 browser extension with Defuddle extraction, dwell gating &amp; Vault Blind Fill |

---

## Why Raw Memory?

Most AI memory tools upload your life into an opaque cloud vector database and flatten it into lossy, hallucination-prone summaries. **Raw Memory flips the architecture**:

1. **Raw Files First (`L0` → `L4`), 100% Local-First**: Original audio transcripts, lossless clipboard entries, browser reads, window focus, and 11-client AI coding sessions stay on your own disk as immutable `L0` raw records, `L1` pure SQLite FTS5 Hybrid BM25+RRF index (`1.93 ms` p50, zero GPU, zero embedding API bills), `L2` human-readable Markdown (`MEMORY.md`, projects, daily wiki), and `L3` bi-temporal decisions.
2. **Evidence-Gated, Zero Hallucination**: Every memory and decision binds to real `evidence_ids` with automatic `±1` Q&A exchange windows, claim-to-evidence fidelity audits, anti-noise gates, and `0.0%` stale decision leakage via explicit supersession chains.
3. **Zero Built-in Cloud LLM Keys**: Raw Memory never bundles paid LLM APIs. Through **7-tool Compact MCP + 4-layer reliability** (MCP + Prompt-Cache-safe Always-On rules + Skills + `<=200`-line `SessionStart` Hook), your existing Agent (Claude Code, Cursor, Codex, Antigravity, Windsurf, Claude Desktop) curates and recalls memory directly.
4. **Tiered Local Vault + Touch ID + Browser Blind Fill**: Sensitive personal data lives in an isolated per-record **AES-256-GCM** local Vault (`vault.sqlite3`): **T1** non-sensitive profile fields are directly readable, **T2** fields require native macOS Touch ID / Workbench approval, and **T3** credentials (cards, passwords, API keys) **never enter AI chat plaintext** — delivered strictly via single-use, origin-bound Blind Fill or redacted subprocess execution.
5. **Platform-Neutral Core + Open Connector Ecosystem**: Inspired by Magpie/Obsidian, third-party sources run out-of-process as isolated `.rmplugin` community connectors pushing to the local open bus (`POST /api/v2/events/batch`).

### Verified End-to-End Benchmarks (100% Local CPU · Official `openai/gpt-4o` Judge · `$0` Ingestion)

| Benchmark Suite | **Raw Memory (Local CPU · `$0` Cloud Ingestion)** | Published Baselines | Prompt Tokens |
| :--- | :--- | :--- | :---: |
| **[LongMemEval-S E2E](https://rawmemory.app/benchmarks)** (ICLR 2025 · 500 QA) | **`89.6%` (`448/500`)** (`abstention` `100%`, `knowledge-update` `95.8%`) | Supermemory v4 `81.6%` · Zep/Graphiti `71.2%` · Full-Context GPT-4o `~60.6–64.0%` | **`-92.3%`** (`9,630` vs `124,792`) |
| **[LoCoMo Curated E2E](https://rawmemory.app/benchmarks)** (ACL 2024 · 4-Cat) | **`76.9%`** (`gemini-2.5-flash`) / **`76.0%`** (`gpt-4o-mini`) · All-5 **`80.6%`** | Zep `75.1%` · Full-Context GPT-4o `72.9%` · Mem0g `68.4%` · Mem0 `66.9%` | **`-94.7%`** (`1,395` vs `26,537`) |
| **Pure SQLite FTS5 Hybrid BM25+RRF** | **LongMemEval-S Sess R@5 `96.6%`** · **Stale Leakage `0.0%`** (RFC-0003) | Zero GPU · Zero cloud vector DB · Zero cloud embedding APIs | **`1.93 ms` p50** |

> Full per-pillar results, honest limitation disclosure (LoCoMo multi-hop is currently `48.0%`), and 2-command reproduction: **[rawmemory.app/benchmarks](https://rawmemory.app/benchmarks)** · **[`benchmarks/README.md`](benchmarks/README.md)** · **[Compare vs Mem0 / Zep / Supermemory / Limitless / Screenpipe](https://rawmemory.app/compare/)**.

---

## Quick Install (2 Minutes · $0 Local)

### Option 1 · Paste 1 Prompt to Your AI Agent (Recommended)

Copy and paste this single paragraph into **Claude Code, Cursor, Codex, Antigravity, or Windsurf** — your agent downloads Raw Memory, verifies the local engine, runs a safe initial sync, and auto-connects the 7-tool Compact MCP:

```text
Please download, install, and initialize Raw Memory for me: follow https://rawmemory.app/agent-install.md (or if web fetch is unavailable, run `curl -fsSL https://rawmemory.app/install | bash` on Apple Silicon macOS, or clone https://github.com/rawmemory/raw-memory and run `uv sync`), verify the local engine, run a safe initial sync, auto-connect Raw Memory's 7-tool Compact MCP to your current agent, and then guide me with 2–3 quick questions to generate my first memories, set up ongoing maintenance, and open the local Workbench.
```

> Inspect the exact non-destructive step-by-step runbook: **[`docs/AGENT_INSTALL.md`](docs/AGENT_INSTALL.md)** · **[`rawmemory.app/agent-install.md`](https://rawmemory.app/agent-install.md)**

### Option 2 · One-Line Terminal Command (macOS 14+ Apple Silicon)

Install the isolated Python 3.12 runtime, `Raw Memory.app`, `Read for Agent` MV3 browser extension, companion tools, and privacy-scrubbed diagnostics in one command:

```bash
curl -fsSL https://rawmemory.app/install | bash
```

> - **Zero side effects on existing data**: installs cleanly into `~/.local/share/context-hub-v2/runtime` and `/Applications`.
> - **Interactive 6-step trial checklist & manual downloads**: **[rawmemory.app/beta](https://rawmemory.app/beta)**
> - **Diagnostics exporter** (strictly privacy-scrubbed, zero chat/clipboard/Vault plaintext): `rawmemory-diagnostics`

### From Source (macOS / Linux / Contributors)

```bash
# 1. Install Python 3.12 + dev dependencies via uv
uv sync --extra dev

# 2. Check available local collectors (read-only)
uv run raw-collectors doctor --collector all --since-days 7

# 3. Run incremental sync (AI sessions / clipboard / browser / window)
uv run raw-collectors sync --collector ai_chat --since-days 30
uv run raw-collectors sync --collector browser --since-days 7

# 4. Launch the local Human-in-the-Loop Workbench & Connect Agents Studio
uv run raw-memory-eval workbench --port 8765

# 5. Run all lints, JS syntax checks, security/neutrality guards & tests
make check-all
```

---

## Architecture Overview

See **[RFC-0002: Raw Memory & Agent-as-Curator](docs/rfc/0002-hub-v2-agent-curator.md)** and **[RFC-0003: Reflexive Meta Memory Benchmark](docs/rfc/0003-meta-memory-benchmark.md)** for full design specs.

```text
Multi-Channel Capture Matrix + Open Community Connector Bus (.rmplugin)
  ├─ AI Sessions (11 clients, No-Echo)       ├─ Record for Agent (iOS/Watch + local SenseVoice skill)
  ├─ Clip for Agent (macOS lossless PNG)     ├─ Read for Agent (Chrome/Arc/Safari + MV3 Defuddle + Blind Fill)
  ├─ Focus for Agent (0ms macOS focus dwell) ├─ Vault for Agent (AES-256-GCM T1/T2/T3 + Touch ID Broker)
  └─ Community Connectors (.rmplugin isolated daemons -> local bus POST /api/v2/events/batch)
                       │
                       ▼
Raw Memory Engine:
  L0 raw/ (immutable archive) + L0.5 blobs/
  ──► L1 hub.sqlite3 (SQLite WAL + CJK/EN Hybrid BM25 + Episode↔Turn RRF + Cross-Channel Links)
  ──► Project Profiles (static project identity & live status pointers)
  ──► L2 Episodes + Wiki v6 + Feed Diffs + markdown/ (MEMORY.md <= 200 lines / projects / daily)
  ──► L3 Bi-Temporal Decisions & Typed Personal Memories (supersede / retract / ±1 Q&A windows)
  ──► L4 7-Tool Compact MCP (`raw-memory mcp --profile compact`) + Eval & Debug Workbench (:8765)
```

---

## Core Modules & Product Family

| Layer / Module | Path / Entry | Status | Core Capabilities |
| :--- | :--- | :---: | :--- |
| **Raw Memory Hub** | [`packages/hub/`](packages/hub/README.md) · `raw-memory` | ✅ Active | L0–L4 storage, Hybrid BM25+RRF, Project Profiles, Wiki v6, bi-temporal decisions, 7-tool Compact MCP |
| **Raw Memory.app** | [`native/RawMemoryApp/`](native/RawMemoryApp/README.md) | ✅ Active | Lightweight native macOS menu bar guardian, app-owned engine lifecycle (TCC attribution), EventKit Calendar/Reminders, Touch ID Vault approvals, CPU/RSS/Low Power Mode monitor |
| **Eval & Workbench** | [`packages/eval/`](benchmarks/README.md) · `raw-memory-eval` | ✅ Active | Local HITL Workbench (`:8765`), Connect Agents Studio, Today Timeline, Feed Diffs, LoCoMo / LongMemEval / RFC-0003 Meta Benchmarks |
| **Vault for Agent** | [`packages/vault/`](packages/vault/README.md) · `raw-vault` | ✅ Active | Isolated per-record AES-256-GCM SQLite vault, T1/T2/T3 broker, native Touch ID approval, origin-bound Blind Fill & redacted `raw-vault run` |
| **Read for Agent** | [`extensions/browser/`](extensions/browser/README.md) + `browser.py` | ✅ Active | WAL lock-free browser history + MV3 v0.5.0 Defuddle reader, 3-layer dwell tracker, banking/incognito firewall & origin-bound Blind Fill |
| **AI Sessions & Focus** | [`packages/collectors/`](packages/collectors/src/context_collectors/) | ✅ Active | 11-client incremental AI chat collector (No-Echo) + native macOS 0ms foreground focus sensor + Clip & Audio collectors |
| **Connector Plugins** | [`docs/PLUGIN_SDK.md`](docs/PLUGIN_SDK.md) | ✅ Active | Open `.rmplugin` protocol, Zip-Slip hardened installer, optional community `registry.json` catalogs, `scaffold`/`validate`/`pack` CLI |
| **Companion Apps** | [`Record for Agent`](https://apps.apple.com/us/app/record-for-agent/id6831018336) · [`record-for-agent-skill`](https://github.com/rawmemory/record-for-agent-skill) | ✅ Live (`v1.1.3`) | Free Apple Watch/iPhone voice capture (native iCloud Drive sync + Watch-side AAC) + MIT zero-API SenseVoice-Small & 3D-Speaker diarization skill |

---

## Public Memory Benchmarks (Pure Local SQLite FTS5 — Zero GPU, Zero Embedding API)

Full E2E + retrieval methodology, per-category breakdowns, and architecture deep dive in **[rawmemory.app/benchmarks](https://rawmemory.app/benchmarks)**, **[SQLite Architecture Guide](https://rawmemory.app/guides/local-sqlite-ai-memory-architecture)**, and **[`benchmarks/README.md`](benchmarks/README.md)**:

| Benchmark Suite | Scale | `v0.2.0` Baseline | **`v0.3.0+` Hybrid BM25 + RRF** | p50 Latency |
| :--- | :--- | ---: | ---: | ---: |
| **[LongMemEval-S](benchmarks/results/longmemeval_s.md)** (ICLR 2025) | 500 QAs × ~48 sessions (246,750 turns) | Sess R@5 `3.2%` / Turn R@5 `0.0%` | **Sess R@5 `96.6%` · R@10 `98.5%` · Turn R@5 `77.0%`** | `1.93 ms` |
| **[LongMemEval-Oracle](benchmarks/results/longmemeval_oracle.md)** (ICLR 2025) | 500 QAs (oracle evidence session) | Sess R@5 `3.2%` / Turn R@5 `0.0%` | **Sess R@1 `100.0%` · Turn R@5 `84.3%` · R@10 `93.0%`** | `0.64 ms` |
| **[LoCoMo Curated](benchmarks/results/locomo10_curated.md)** (ACL 2024) | 10 long dialogues (1,986 QAs) | R@5 `0.1%` / R@10 `0.1%` | **R@5 `61.3%` · R@10 `72.5%` · All-R@10 `61.5%`** | `2.04 ms` |
| **[Reflexive Meta](benchmarks/results/reflexive_meta.md)** (RFC-0003) | 18 causal isolation + 5-gen anti-echo | — | **Recall `100.0%` · Stale `0.0%` · 5-Gen Anti-Echo PASS** | `3.45 ms` |

```bash
uv run raw-memory-eval bench download --suite all
uv run raw-memory-eval bench run --suite longmemeval-s
```

---

## Connect Your AI Agent (1-Click Studio or Standard MCP)

Open **Workbench → Connect Agents (`http://127.0.0.1:8765/`)** to atomically configure **Antigravity, Claude Code, Cursor, Codex, Windsurf, or Claude Desktop** with backup protection and live stdio handshake verification, or paste the standard stdio config directly:

```json
{
  "mcpServers": {
    "raw-memory": {
      "command": "~/.local/share/context-hub-v2/runtime/bin/raw-memory",
      "args": ["mcp", "--profile", "compact"]
    }
  }
}
```

Compact profile exposes **7 high-signal tools** designed to prevent context rot ([full MCP guide & client configs](https://rawmemory.app/mcp)):
`recall_memory` · `remember` · `expand_evidence` · `find_related` · `consolidate_memory` · `vault_read` · `vault_request`

---

## Documentation, Community & Security

- **RFCs & Specs**: [RFC-0002 (Hub & Agent-as-Curator)](docs/rfc/0002-hub-v2-agent-curator.md) · [RFC-0003 (Reflexive Meta Benchmark)](docs/rfc/0003-meta-memory-benchmark.md) · [Event Schema](schema/context-event.schema.json) · [Connector Plugin SDK](docs/PLUGIN_SDK.md) · [Roadmap](ROADMAP.md)
- [Rehearse a historical rebuild on an isolated snapshot](docs/HISTORICAL_DREAM.md) and review the evidence before applying changes.
- **Research Library**: [Research Index](docs/research/README.md) · [28 Open-Source Projects Digest](docs/research/projects-digest.md) · [22 Papers & Blogs Digest](docs/research/papers-blogs-digest.md)
- **Community & Governance**: [Contributing Guide](CONTRIBUTING.md) · [Security Policy](SECURITY.md) · [Code of Conduct](CODE_OF_CONDUCT.md) · [GitHub Discussions](https://github.com/rawmemory/raw-memory/discussions)

---

## Raw Memory Ecosystem

| Repository | Scope | Description |
| :--- | :---: | :--- |
| **[rawmemory/raw-memory](https://github.com/rawmemory/raw-memory)** | Core + App | Flagship local-first memory engine, `Raw Memory.app`, `Read for Agent`, CLI/MCP &amp; Touch ID Vault *(you are here)* |
| **[rawmemory/awesome-personal-context](https://github.com/rawmemory/awesome-personal-context)** | Open Research | Strictly curated, human-reviewed catalog of 73+ Personal Context systems across the 4-stage loop |
| **[rawmemory/record-for-agent-skill](https://github.com/rawmemory/record-for-agent-skill)** | Official Skill | Zero-API SenseVoice transcription &amp; 3D-Speaker diarization skill for [Record for Agent (iOS/Watch)](https://apps.apple.com/us/app/record-for-agent/id6831018336) |
| **[BENZEMA216/rawmemory-connectors](https://github.com/BENZEMA216/rawmemory-connectors)** · **[Registry](https://github.com/BENZEMA216/rawmemory-connectors-registry)** | Community | Independent `.rmplugin` connectors &amp; SHA-256 verified directory (isolated outside core for neutrality) |

## License

Released under the **[MIT License](LICENSE)**. Copyright © 2026 Raw Memory Contributors (Shenzhen Shuxing Technology Co., Ltd.).
