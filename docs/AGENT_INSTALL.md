# Raw Memory — Automated Agent Install & Initialization Runbook

> Canonical hosted copy: `https://rawmemory.app/agent-install.md`
> Repository: `https://github.com/rawmemory/context-instrumentality-project` (MIT, 100% local-first, `$0` cloud API keys)

You are helping the user download, install, verify, initialize, and connect **Raw Memory** on their local machine. Follow these steps in order.

## Safety & Non-Destructive Guardrails

- **Never delete or overwrite** existing user data in `~/.local/share/context-hub-v2` (Hub SQLite, raw archives, or encrypted Vault).
- **Never request cloud LLM API keys** — Raw Memory runs 100% locally and connects to the user's existing AI Agent over stdio MCP.
- **Never hang on OS permission prompts or `sudo`** — if macOS TCC permissions (Accessibility, Full Disk Access, Calendar) are needed, do not attempt to bypass them; skip cleanly and list them in Step 6.
- **Never blindly edit the user's shell rc files** (`~/.zshrc` / `~/.bashrc`) unless the user explicitly asks; use absolute binary paths during setup.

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
3. In Path B, prefix CLI commands in Steps 2–5 with `uv run --directory "$HOME/raw-memory"` (and run Python fallbacks with `uv run --directory "$HOME/raw-memory" python`).

---

## Step 2 · Verify Engine & Local Workbench Health

Run read-only status checks:

```bash
RM_BIN="$HOME/.local/share/context-hub-v2/runtime/bin"
"$RM_BIN/raw-memory" status
"$RM_BIN/raw-collectors" doctor --collector all --since-days 7
```

Check whether the local Workbench is reachable:

```bash
curl -fsS --max-time 3 http://127.0.0.1:8765/api/v2/health
```

- **macOS (`Darwin arm64`)**: If `:8765` is not up yet, wait 3 seconds or run `open -a "Raw Memory" --args --open-workbench` and re-check `http://127.0.0.1:8765/api/v2/health` (up to ~15 seconds on first cold start).
- **Linux / Intel source mode**: If `:8765` is not running, you can continue Steps 3–5 directly via the headless CLI & Python helpers below, and tell the user they can launch the Workbench anytime with `uv run raw-memory-eval workbench --port 8765`.

---

## Step 3 · Safe Initial Incremental Sync

Run non-invasive initial collection so the user's Workbench immediately has real local context (zero invasive permission dialogs):

```bash
RM_BIN="$HOME/.local/share/context-hub-v2/runtime/bin"
"$RM_BIN/raw-collectors" sync --collector ai_chat --since-days 30
"$RM_BIN/raw-collectors" sync --collector browser --since-days 7 || true
"$RM_BIN/raw-memory" status
```

- `ai_chat` reads local AI session transcripts incrementally (with No-Echo protection).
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

### Option 4A · Workbench `:8765` Is Running (Preferred)

Inspect detected clients and atomically install all 4 layers (7-tool Compact stdio MCP + Always-On memory rule + Skills + `<=200`-line `SessionStart` Hook):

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

### Option 4C · Other MCP-Compatible Clients (e.g., OpenCode / Custom Client)

Merge the following stdio MCP server block into the client's MCP configuration file (expanding `<HOME>` to the user's actual home directory):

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

## Step 5 · Verify Live MCP Handshake

Verify the stdio MCP server boots and exposes all 7 compact tools (`recall_memory`, `remember`, `expand_evidence`, `find_related`, `consolidate_memory`, `vault_read`, `vault_request`):

- **Via Workbench API**:
  ```bash
  curl -fsS -X POST http://127.0.0.1:8765/api/agents/test \
    -H "Content-Type: application/json" \
    -d '{"profile":"compact","include_pack":false}'
  ```
- **Headless fallback**:
  ```bash
  "$HOME/.local/share/context-hub-v2/runtime/bin/python" -c '
  from pathlib import Path
  from context_eval.agent_connect import test_mcp_stdio_handshake
  print(test_mcp_stdio_handshake(Path.home() / ".local/share/context-hub-v2", profile="compact"))
  '
  ```

Confirm `"ok": true` and `tool_count: 7`.

---

## Step 6 · Summarize Clearly for the User

Reply concisely in the user's language with:

1. **Install Status**: Installed version, app/runtime path, and whether `Raw Memory.app` is running.
2. **Workbench URL**: `http://127.0.0.1:8765/` (on macOS, also mention the top-right menu bar icon).
3. **Initial Sync Summary**: How many local events/sessions were indexed during Step 3.
4. **Agent Connection**: Which client was auto-connected (`MCP + Rule + Skills + Hook`), MCP handshake `PASS` (`7` tools), and a reminder to reload or open a fresh chat session if the client loads MCP servers only at startup.
5. **Optional Next Steps (User-Controlled Only)**:
   - **macOS Permissions** (optional, grant only what you want): Accessibility (window focus / clipboard), Full Disk Access (Safari history / local Mail), Calendar & Reminders.
   - **Browser Reader Extension (`Read for Agent` MV3)**: Load unpacked from `~/.local/share/context-hub-v2/extensions/browser/dist` in Chrome / Arc / Edge / Brave.
   - **CLI in PATH** (optional): `export PATH="$HOME/.local/bin:$PATH"` if not already in PATH.
   - **Diagnostics**: Run `rawmemory-diagnostics` anytime to generate a privacy-scrubbed diagnostic snapshot.
