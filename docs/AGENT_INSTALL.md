# Raw Memory — Automated Agent Install, First-Time Memory Generation & Ongoing Maintenance Runbook

> Canonical hosted copy: `https://rawmemory.app/agent-install.md`
> Repository: `https://github.com/rawmemory/context-instrumentality-project` (MIT, 100% local-first, `$0` cloud API keys)

You are helping the user download, install, initialize, generate their first real memories, and set up ongoing maintenance for **Raw Memory** on their local machine.

## How to Talk to the User (Friendly Guide Rules)

- **Act like a warm, thoughtful product guide — not a noisy install script**: Reply in the user's language, keep status updates concise, and avoid internal engineering jargon (`L0/L1/L3`, `SQLite WAL`, `FTS5`, `BM25`, `TCC`).
- **Ask, don't overwhelm**: At Step 6, ask **at most 3 short, easy, skippable questions** to personalize their first memory generation and ongoing maintenance rhythm instead of dumping a wall of manual steps.
- **Safety & Non-Destructive Guardrails**:
  - **Never delete or overwrite** existing user data in `~/.local/share/context-hub-v2` (Hub SQLite, raw archives, or encrypted Vault).
  - **Never ask for cloud LLM API keys** — Raw Memory runs 100% locally and reuses the user's existing AI Agent / CLI subscriptions at `$0` extra cost.
  - **Never hang on OS permission prompts or `sudo`** — if macOS permissions (Accessibility, Full Disk Access, Calendar) are needed, skip cleanly and mention them only as optional later steps.
  - **Never blindly edit `~/.zshrc` or `~/.bashrc`** unless the user explicitly asks; use absolute binary paths during setup.

---

## Step 1 · Detect Environment & Install (Idempotent)

Inspect the OS, CPU architecture, and whether Raw Memory is already installed:

```bash
uname -s
uname -m
ls -la "$HOME/.local/share/context-hub-v2/runtime/bin/raw-memory" 2>/dev/null || echo "NOT_INSTALLED"
```

### Path A · macOS Apple Silicon (`Darwin` + `arm64`, Recommended)

Run the official inspectable installer (safe to re-run; installs isolated Python 3.12 runtime under `~/.local/share/context-hub-v2/runtime`, symlinks CLIs into `~/.local/bin`, verifies SHA-256 checksums, stages the `Read for Agent` MV3 extension, installs `Raw Memory.app`, and starts the local Workbench on `http://127.0.0.1:8765`):

```bash
curl -fsSL https://rawmemory.app/install | bash
```

- Set `RM_BIN="$HOME/.local/share/context-hub-v2/runtime/bin"` for all subsequent steps.
- If the user asked to skip the clipboard companion app, append `-s -- --skip-clip`.

### Path B · Linux, Intel Mac, or Source Install Fallback

If `uname -s` is `Linux`, or `uname -m` is not `arm64`, or the user explicitly wants a source checkout:

1. Ensure `uv` is installed (`command -v uv`; if missing, install from `https://docs.astral.sh/uv/`).
2. Clone the repository only if not already present (default target: `$HOME/raw-memory`, or a path specified by the user):
   ```bash
   git clone https://github.com/rawmemory/context-instrumentality-project.git "$HOME/raw-memory"
   cd "$HOME/raw-memory"
   uv sync
   ```
3. In Path B, prefix CLI commands in Steps 2–8 with `uv run --directory "$HOME/raw-memory"` (and run Python fallbacks with `uv run --directory "$HOME/raw-memory" python`).

---

## Step 2 · Verify Engine & Local Workbench Health

Run read-only status checks:

```bash
RM_BIN="$HOME/.local/share/context-hub-v2/runtime/bin"
"$RM_BIN/raw-memory" status
"$RM_BIN/raw-collectors" doctor --collector all --since-days 7
```

Check whether the local Workbench is reachable (confirm `"status": "ok"`):

```bash
curl -fsS --max-time 3 http://127.0.0.1:8765/api/v2/health
```

- **macOS (`Darwin arm64`)**: If `:8765` is not up yet, wait 3 seconds or run `open -a "Raw Memory" --args --open-workbench` and re-check `http://127.0.0.1:8765/api/v2/health` (up to ~15 seconds on first cold start).
- **Linux / Intel source mode**: If `:8765` is not running, continue via the headless CLI & Python helpers below, and tell the user they can open the Workbench anytime with `uv run raw-memory-eval workbench --port 8765`.

---

## Step 3 · Safe Initial Incremental Sync

Run non-invasive initial collection so Raw Memory immediately has real local context (zero invasive permission dialogs):

```bash
RM_BIN="$HOME/.local/share/context-hub-v2/runtime/bin"
"$RM_BIN/raw-collectors" sync --collector ai_chat --since-days 30
"$RM_BIN/raw-collectors" sync --collector browser --since-days 7 || true
"$RM_BIN/raw-memory" status
```

- **Smart history widening**: If `ai_chat` emitted `0` events with `--since-days 30` **and** Step 2's `doctor` showed any local AI provider with `total_files > 0` (for example on a secondary laptop whose recent sessions are older than 30 days), run once with a wider window:
  ```bash
  "$RM_BIN/raw-collectors" sync --collector ai_chat --since-days 180
  "$RM_BIN/raw-memory" status
  ```
- `browser` gracefully skips any browser database gated by macOS Full Disk Access without failing.

---

## Step 4 · Auto-Connect Your Current AI Agent (Lightweight CLI Skill Default ~50 tok / Lite MCP ≤500 tok)

Determine which client you are currently running inside and pick its `client_id`:

| Host AI Client | `client_id` | Default Channel Mode |
| :--- | :--- | :--- |
| Antigravity | `antigravity` | `cli` — Single `raw-memory` Skill (~50 tok, 0 MCP) |
| Claude Code | `claude_code` | `cli` — Single `raw-memory` Skill (~50 tok, 0 MCP) |
| Codex | `codex` | `cli` — Single `raw-memory` Skill (~50 tok, 0 MCP) |
| Cursor | `cursor` | `cli` — Single `raw-memory` Skill (~50 tok, 0 MCP) |
| Windsurf | `windsurf` | `cli` — Single `raw-memory` Skill (~50 tok, 0 MCP) |
| Claude Desktop | `claude_desktop` | `lite` — 3-tool Lite MCP (≤500 tok) |
| Gemini CLI | `gemini_cli` | `cli` — Single `raw-memory` Skill (~50 tok, 0 MCP) |
| OpenCode | `opencode` | `cli` — Single `raw-memory` Skill (~50 tok, 0 MCP) |
| DeepSeek Harness | `deepseek_harness` | `cli` in `~/.dsh/skills`. Optional Cordis patch for the chosen profile. |
| WorkBuddy | `workbuddy` | `cli` in `~/.workbuddy/skills`. Optional `lite` stdio connector template. |
| Zed | `zed` | `lite` — 3-tool Lite MCP (≤500 tok) |

> **Why Lightweight by Default?** Coding Agents (`antigravity`, `claude_code`, `codex`, `cursor`, `windsurf`, `gemini_cli`, `opencode`, `deepseek_harness`, `workbuddy`) get ONLY a single ultra-thin `raw-memory` Skill (`~50 tokens` startup metadata, zero `mcpServers`, zero `CLAUDE.md`/`GEMINI.md` edits, zero `SessionStart` hooks) and call `raw-memory recall` / `raw-memory expand` / `raw-memory remember` on demand via CLI. Non-terminal desktop/editor clients (`claude_desktop`, `zed`) default to the 3-tool `lite` MCP (`recall`, `expand`, `remember`, `<=500 tokens` total schema). Power users can still opt into the 7-tool `compact` MCP (`recall_memory`, `remember`, `expand_evidence`, `find_related`, `consolidate_memory`, `vault_read`, `vault_request`) or per-project hooks anytime.

### Option 4A · Workbench `:8765` Is Running (Preferred)

Connect with the lightweight default (`profile: "auto"` installs `cli` single skill for coding agents or `lite` 3-tool MCP for non-skill clients):

```bash
curl -fsS http://127.0.0.1:8765/api/agents/status
curl -fsS -X POST http://127.0.0.1:8765/api/agents/install \
  -H "Content-Type: application/json" \
  -d '{"client_id":"<CLIENT_ID>","profile":"auto","install_rule":false,"install_skills":true,"install_hook":false}'
```

*(Need Vault autofill or 7-tool MCP? Pass `"profile":"compact"` or toggle individual layers inside Workbench `#agents` → `查看详情`.)*

### Option 4B · Headless / No Workbench Running

Invoke the exact same atomic installer directly from the isolated runtime (defaults to lightweight `mode="auto"`):

```bash
"$HOME/.local/share/context-hub-v2/runtime/bin/python" -c '
from pathlib import Path
from context_eval.agent_connect import install_agent_mcp
res = install_agent_mcp(
    "<CLIENT_ID>",
    data_dir=Path.home() / ".local/share/context-hub-v2",
)
print(res)
'
```

### Option 4C · Manual Lite MCP Entry (Gemini CLI, OpenCode, or Other MCP-Compatible Clients)

- **Gemini CLI**: If opting into MCP manually, read `~/.gemini/settings.json` and **merge** (never overwrite existing keys such as `security`) the `raw-memory` entry under `mcpServers`.
- **OpenCode / Other Clients**: Merge the `lite` (`<=500 tokens`, 3 tools) or `compact` (7 tools) stdio MCP server entry into the client's MCP config file (expanding `<HOME>` to the user's actual home directory):

```json
{
  "mcpServers": {
    "raw-memory": {
      "command": "<HOME>/.local/share/context-hub-v2/runtime/bin/raw-memory",
      "args": ["mcp", "--profile", "lite"]
    }
  }
}
```

### Option 4D · On-Demand CLI Consumption & Transparent Audit / Clean-Room Pause

Agents and users can consume memory directly via CLI and audit or pause all injections at any time:

```bash
RM_BIN="$HOME/.local/share/context-hub-v2/runtime/bin"
# On-demand CLI memory loop (privacy-filtered + outbound secret redaction):
"$RM_BIN/raw-memory" recall "<query>" --budget 600
"$RM_BIN/raw-memory" expand <record_id> --level raw --budget 800
"$RM_BIN/raw-memory" remember "<title>" --body "<durable fact>" --quote "<user verbatim>" --dry-run

# Transparent token bill audit, 1-click slim-down, and Clean-Room Pause / Resume:
"$RM_BIN/raw-memory" agent audit
"$RM_BIN/raw-memory" agent slim --all
"$RM_BIN/raw-memory" agent pause   # strips all injections; collectors & AutoDream keep running
"$RM_BIN/raw-memory" agent resume  # restores exact pre-pause layers
```

---

## Step 5 · Verify Lightweight CLI / Lite MCP Handshake & Check AutoDream Capability

Verify both CLI recall (`raw-memory recall`) and the lightweight `lite` MCP handshake (`<=500 tokens`, 3 tools: `recall`, `expand`, `remember`), or `compact` (7 tools: `recall_memory`, `remember`, `expand_evidence`, `find_related`, `consolidate_memory`, `vault_read`, `vault_request`) if opted in, check consolidation status, and detect whether headless `raw-memory dream` is ready:

```bash
RM_BIN="$HOME/.local/share/context-hub-v2/runtime/bin"
"$RM_BIN/raw-memory" agent audit
"$RM_BIN/raw-memory" recall --scope recent --budget 400
curl -fsS -X POST http://127.0.0.1:8765/api/agents/test \
  -H "Content-Type: application/json" \
  -d '{"profile":"lite","include_pack":false}'
"$RM_BIN/raw-memory" dream-status
if "$RM_BIN/raw-memory" dream --help >/dev/null 2>&1; then
  "$RM_BIN/raw-memory" dream detect
else
  echo "HEADLESS_DREAM_CLI=unavailable (use interactive MCP consolidate_memory)"
fi
```

Headless MCP handshake fallback (if Workbench is not running):

```bash
"$HOME/.local/share/context-hub-v2/runtime/bin/python" -c '
from pathlib import Path
from context_eval.agent_connect import test_mcp_stdio_handshake
print(test_mcp_stdio_handshake(Path.home() / ".local/share/context-hub-v2", profile="lite"))
'
```

Confirm `"ok": true`, `tool_count: 3`, and `total_schema_tokens <= 500` (or `tool_count: 7` for opt-in `compact` profile).

---

## Step 6 · Friendly Guided Onboarding Check-In (Ask Before Curating!)

**Pause and talk warmly to the user** before running heavy curation or changing schedules. Share a clean 4-line status summary first:

- Installed & running (`Raw Memory.app` / Workbench at `http://127.0.0.1:8765/`)
- Synced `<N>` local records & `<E>` pending episodes (mention top detected sources/projects naturally)
- Connected `<current Agent>` with 7-tool Compact MCP (`PASS`)
- Current memory count (e.g., `0` memories yet on a fresh install, or `<M>` existing memories)

Then ask **at most 3 short, low-pressure, skippable questions** in the user's language:

1. **Generate your first memories now?**
   - *"I found `<E>` recent local activity episodes ready to organize. Would you like me to generate your first batch of personal memories & project summaries right now (100% local, zero cloud upload), or would you prefer to share 2–3 quick preferences/active projects first so I save them immediately?"*
   - *(If they already have existing memories, ask whether they'd like a quick refresh of recent sessions instead.)*
2. **How should we keep your memory updated going forward?**
   - If `raw-memory dream detect` found a ready local CLI runner: *"For ongoing maintenance, want me to turn on quiet nightly AutoDream (default `23:30`, using your local `<recommended_runner>` at `$0` extra cost), or keep it manual whenever you ask?"*
   - Otherwise: *"Going forward, whenever you want to organize recent sessions, just tell me '整理一下我的记忆 / organize my memory' — or tell me '记住 / remember' anytime in chat."*
3. **Any optional extra sources you'd like to explore later? (pick 0 or more — totally optional)**
   - Browser reading (`Read for Agent` Chrome/Arc/Edge extension)
   - Mac clipboard archive (`Clip for Agent`)
   - Apple Watch / iPhone voice memos (`Record for Agent`)
   - Local encrypted profile & autofill (`Vault for Agent`)

Wait for the user's reply (if the user already asked you to do everything end-to-end without pausing, proceed directly to Steps 7–8 with safe defaults and summarize clearly in Step 9).

---

## Step 7 · First-Time Memory Generation (Raw History → First Real Memories)

Turn synced raw history and/or onboarding answers into grounded memories so the user's Workbench (`Today` & `Memory`) immediately feels alive and useful.

### Path 7A · Headless Local CLI Runner Ready (`raw-memory dream` available AND `has_automated_runner: true`)

```bash
RM_BIN="$HOME/.local/share/context-hub-v2/runtime/bin"
# Optional quick preview without invoking the model:
"$RM_BIN/raw-memory" dream run --dry-run
# Run the first real curation pass (idempotent, grounded in real evidence_ids):
"$RM_BIN/raw-memory" dream run --force
```

*(Note: if a detected local CLI runner is unauthenticated or times out, do not stall — fall back cleanly to Path 7B below.)*

### Path 7B · Interactive Agent Curation (Works on ALL Versions Including `v0.5.0-beta.4` & GUI Clients)

- **Save onboarding preferences immediately (even before MCP reload)**:
  - If `raw-memory` MCP tools are already loaded in this session, call `remember(title=..., body=..., source_quote="<user's verbatim words>")` directly.
  - If MCP tools require a window reload first and Workbench `:8765` is running, you can save the user's confirmed preferences immediately via the local Workbench API and rebuild `MEMORY.md`:
    ```bash
    curl -fsS -X POST http://127.0.0.1:8765/api/timeline/memory/create \
      -H "Content-Type: application/json" \
      -d '{"target_type":"fact","title":"<short title>","body":"<user confirmed preference>","scope":"global","privacy_tier":"shareable","tags":["onboarding"]}'
    curl -fsS -X POST http://127.0.0.1:8765/api/agents/dream/reindex
    ```
- **Distill synced raw episodes via 4-Phase AutoDream**:
  - Run `"$RM_BIN/raw-memory" dream-prompt --agent <CLIENT_ID> --limit 15` to view the exact 4-phase curation workflow (`consolidate_memory` actions: `status` → `rules` → `queue` → `commit` → `finish_dream`).
  - If MCP tools are loaded now, execute those 4 phases immediately; if the client needs a session reload to load the new MCP server, tell the user to open a fresh chat and say **"帮我生成首批记忆 / generate my first memories"** and you will run it right away.

Check `"$RM_BIN/raw-memory" status` afterward to confirm the new memory & decision counts, and invite the user to inspect them in **`http://127.0.0.1:8765/#today`** and **`http://127.0.0.1:8765/#memory`**.

---

## Step 8 · Configure Ongoing Memory Maintenance (AutoDream + Everyday Habits)

### If Headless `raw-memory dream` CLI Is Available (`$RM_BIN/raw-memory dream --help` succeeds)

Apply the user's preference from Step 6:

- **Enable quiet nightly AutoDream (recommended when a local CLI runner is ready)**:
  ```bash
  "$HOME/.local/share/context-hub-v2/runtime/bin/raw-memory" dream config --enable --hour 23 --minute 30 --runner auto
  ```
- **Or use a local Ollama / LM Studio OpenAI-compatible model (optional)**:
  ```bash
  "$HOME/.local/share/context-hub-v2/runtime/bin/raw-memory" dream config --enable --runner openai_compat --openai-base-url http://127.0.0.1:11434/v1 --openai-model <MODEL_NAME>
  ```
- **Or keep manual-only maintenance**:
  ```bash
  "$HOME/.local/share/context-hub-v2/runtime/bin/raw-memory" dream config --disable --runner manual
  ```

### On All Versions (Always Available)

Check consolidation health anytime via `"$RM_BIN/raw-memory" dream-status`, and explain the **3 effortless ongoing habits** to the user in plain language:

1. **In everyday chats**: Just say *"remember this / 记住"* for lasting habits or decisions, or *"what did we decide last time / 上次我们怎么定的"* — your Agent recalls and updates memory automatically.
2. **30-second daily review (`Today` / `今天`)**: Glance at newly remembered items in `Raw Memory.app` (`http://127.0.0.1:8765/`), approve with 1 click, or edit/forget anything inline.
3. **Zero clutter over time**: Newer decisions cleanly supersede outdated ones, and you can say **"整理一下我的记忆 / consolidate my memory"** anytime to prune duplicates and keep `MEMORY.md` under 200 lines.

---

## Step 9 · Invite the First "Aha!" Test & Friendly Handoff

Finish with a crisp, welcoming handoff in the user's language:

1. **Quick Reload Reminder**: If the client loads MCP configs only on startup, remind them to open a fresh chat / reload window so the 7 `raw-memory` tools activate.
2. **2 Fun First Questions to Try Immediately**:
   - *"What projects have I been focusing on recently, and what habits should you keep in mind?"* / *"我最近主要在忙哪些项目？你平时和我协作要注意哪些习惯？"*
   - *"Remember that I prefer concise replies and always verify changes with tests."* / *"记住：以后回复尽量简洁直接，改完代码前都要先跑测试验证。"*
3. **Workbench Quick Links**:
   - Daily overview & review: `http://127.0.0.1:8765/#today`
   - Personal & project memory: `http://127.0.0.1:8765/#memory`
   - Menu bar shortcut on macOS: top-right **Raw Memory** icon.
4. **Only For Optional Extras They Picked in Step 6** (keep brief):
   - **macOS Permissions**: Accessibility (window focus / clipboard), Full Disk Access (Safari / local Mail), Calendar & Reminders.
   - **Browser Reader (`Read for Agent` MV3)**: Load unpacked from `~/.local/share/context-hub-v2/extensions/browser/dist` in Chrome / Arc / Edge / Brave.
   - **Diagnostics**: Run `"$HOME/.local/bin/rawmemory-diagnostics"` anytime for a privacy-scrubbed diagnostic snapshot.
