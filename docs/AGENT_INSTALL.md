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

## Step 4 · Auto-Connect Your Current AI Agent (4-Layer Compact MCP)

Determine which client you are currently running inside and pick its `client_id`:

| Host AI Client | `client_id` |
| :--- | :--- |
| Antigravity | `antigravity` |
| Claude Code | `claude_code` |
| Codex | `codex` |
| Cursor | `cursor` |
| Windsurf | `windsurf` |
| Claude Desktop | `claude_desktop` |
| Gemini CLI | `gemini_cli` |
| OpenCode | `opencode` |
| Zed | `zed` |

### Option 4A · Workbench `:8765` Is Running (Preferred)

Atomically configure all 4 layers (7-tool Compact stdio MCP + Always-On memory rule + Skills + `<=200`-line `SessionStart` Hook):

```bash
curl -fsS http://127.0.0.1:8765/api/agents/status
curl -fsS -X POST http://127.0.0.1:8765/api/agents/install \
  -H "Content-Type: application/json" \
  -d '{"client_id":"<CLIENT_ID>","profile":"compact","install_rule":true,"install_skills":true,"install_hook":true}'
```

### Option 4B · Headless / No Workbench Running

Invoke the exact same atomic installer directly from the isolated runtime:

```bash
"$HOME/.local/share/context-hub-v2/runtime/bin/python" -c '
from pathlib import Path
from context_eval.agent_connect import install_agent_mcp
res = install_agent_mcp(
    "<CLIENT_ID>",
    data_dir=Path.home() / ".local/share/context-hub-v2",
    profile="compact",
    install_rule=True,
    install_skills=True,
    install_hook=True,
)
print(res)
'
```

### Option 4C · Gemini CLI, OpenCode, or Other MCP-Compatible Clients

- **Gemini CLI**: Read `~/.gemini/settings.json` and **merge** (never overwrite existing keys such as `security`) the `raw-memory` entry under `mcpServers`.
- **OpenCode / Other Clients**: Merge the same stdio MCP server entry into the client's MCP config file (expanding `<HOME>` to the user's actual home directory):

```json
{
  "mcpServers": {
    "raw-memory": {
      "command": "<HOME>/.local/share/context-hub-v2/runtime/bin/raw-memory",
      "args": ["mcp", "--profile", "compact"]
    }
  }
}
```

---

## Step 5 · Verify Live MCP Handshake & Check AutoDream Capability

Verify the stdio MCP server exposes all 7 compact tools (`recall_memory`, `remember`, `expand_evidence`, `find_related`, `consolidate_memory`, `vault_read`, `vault_request`), check consolidation status, and detect whether the installed version supports the headless `raw-memory dream` scheduler CLI:

```bash
RM_BIN="$HOME/.local/share/context-hub-v2/runtime/bin"
curl -fsS -X POST http://127.0.0.1:8765/api/agents/test \
  -H "Content-Type: application/json" \
  -d '{"profile":"compact","include_pack":false}'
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
print(test_mcp_stdio_handshake(Path.home() / ".local/share/context-hub-v2", profile="compact"))
'
```

Confirm `"ok": true` and `tool_count: 7`.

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
