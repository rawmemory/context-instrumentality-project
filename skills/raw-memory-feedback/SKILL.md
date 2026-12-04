---
name: raw-memory-feedback
description: Help the user draft, preview, and submit privacy-scrubbed bug reports, UX friction notes, or feature requests for Raw Memory, and look up previously submitted local feedback receipts. Never transmit anything without explicit user confirmation.
---

# Raw Memory Feedback · Privacy-First Agent-Assisted Reporting

Use this skill whenever:
- The user asks to report a Raw Memory bug, confusing UX step, or feature request (e.g., "帮我给 Raw Memory 报个 Bug", "反馈一下这个问题", "report a Raw Memory issue").
- Raw Memory MCP tools fail unexpectedly during a task and the user agrees to report the issue.
- The user asks for the status, ticket ID, or GitHub Issue URL of a bug they previously reported.

## Hard Privacy Rules (Never Violate)

1. **NEVER submit feedback silently in the background.** Always show the exact draft (category, title/summary, and whether scrubbed diagnostics are attached) and wait for the user's explicit confirmation (e.g., "发吧" / "确认发送" / "yes") before sending any HTTP request to `https://rawmemory.app/api/beta-feedback`.
2. **NEVER include raw personal data** in the report: strip private chat transcripts, personal notes, clipboard contents, private URLs, API tokens, passwords, Vault data, and local usernames (`/Users/<name>` → `/Users/<USER>`).
3. **Contact info is strictly optional** and only included if the user explicitly provides it (server-side bridge keeps contact info private and strips it from public GitHub Issues).

## Workflow

### Case A · Look Up Past Feedback Receipts
Fetch local receipts (loopback only, never leaves the machine):
```bash
curl -fsS http://127.0.0.1:8765/api/feedback/history
```
Return the feedback ID (`fb_...`), summary, timestamp, and public `github_issue_url` to the user.

### Case B · Draft & Submit New Feedback

1. **Collect local scrubbed diagnostics** (safe, contains zero memories/chats/URLs/Vault secrets):
   ```bash
   curl -fsS http://127.0.0.1:8765/api/feedback/diagnostics
   ```
   (If Workbench `:8765` is offline, fall back to `~/.local/bin/rawmemory-diagnostics --no-copy`.)

2. **Draft a concise, high-signal report** combining:
   - `category`: `"bug"` | `"ux"` | `"feature"`
   - Clear description of what happened vs. what was expected (plus exact MCP tool name & scrubbed error message if an MCP call failed).
   - Whether scrubbed diagnostics JSON will be attached (recommended: yes).

3. **Present the draft and ask for explicit confirmation**:
   - Show the user the exact summary and category.
   - Give the user two easy choices:
     - Reply **"确认发送"** → you submit directly via Step 4.
     - Or open the pre-filled local Workbench UI modal directly:
       `http://127.0.0.1:8765/#feedback?category=<bug|ux|feature>&message=<URL-encoded summary>`

4. **After explicit confirmation, submit and save local receipt**:
   - Submit to `https://rawmemory.app/api/beta-feedback`:
     ```json
     {
       "source": "agent-skill",
       "category": "bug",
       "releaseTag": "v<package_version>",
       "lang": "zh",
       "agents": ["<current client name>"],
       "blocker": "<scrubbed issue description>",
       "suggestions": "<optional suggestion>",
       "contact": "<optional, only if user provided>",
       "diagnostics": "<text field from /api/feedback/diagnostics>"
     }
     ```
   - Save the returned receipt (`id`, `githubIssueUrl`, `linearIssueId`) locally so future sessions remember it:
     ```bash
     curl -fsS -X POST http://127.0.0.1:8765/api/feedback/history \
       -H "Content-Type: application/json" \
       -d '{"id":"...","category":"bug","summary":"...","github_issue_url":"...","linear_issue_id":"...","source":"agent-skill"}'
     ```
   - Reply to the user with the feedback ID (`fb_...`) and clickable public GitHub Issue link.
