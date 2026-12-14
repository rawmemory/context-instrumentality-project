import { escapeHtml } from "./security.js";

const BASE_STYLES = `
  :root { color-scheme: light dark; --bg: #fafafa; --card: #ffffff; --fg: #111111; --muted: #5b5f66; --border: #e5e7eb; --accent: #111111; --accent-fg: #ffffff; --danger: #b91c1c; --ok: #15803d; }
  @media (prefers-color-scheme: dark) {
    :root { --bg: #0c0d10; --card: #15171c; --fg: #f3f4f6; --muted: #9ca3af; --border: #262a33; --accent: #f3f4f6; --accent-fg: #111111; --danger: #f87171; --ok: #4ade80; }
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: var(--bg); color: var(--fg); line-height: 1.5; }
  .wrap { max-width: 520px; margin: 48px auto; padding: 0 20px; }
  .card { background: var(--card); border: 1px solid var(--border); border-radius: 14px; padding: 28px; box-shadow: 0 2px 12px rgba(0,0,0,0.04); }
  h1 { margin: 0 0 8px; font-size: 22px; font-weight: 650; letter-spacing: -0.02em; }
  h2 { margin: 20px 0 8px; font-size: 15px; font-weight: 600; }
  p { margin: 0 0 14px; color: var(--muted); font-size: 14px; }
  label { display: block; font-size: 13px; font-weight: 500; margin: 12px 0 6px; }
  label.inline { display: flex; align-items: center; gap: 8px; margin-top: 10px; font-weight: 400; color: var(--muted); }
  input[type="email"], input[type="password"], input[type="url"], input[type="text"] {
    width: 100%; padding: 10px 12px; border: 1px solid var(--border); border-radius: 8px;
    background: transparent; color: var(--fg); font-size: 14px;
  }
  button {
    width: 100%; margin-top: 16px; padding: 11px 16px; border-radius: 9px; border: none;
    background: var(--accent); color: var(--accent-fg); font-size: 14px; font-weight: 600; cursor: pointer;
  }
  button.secondary { background: transparent; color: var(--fg); border: 1px solid var(--border); }
  .err { background: rgba(185, 28, 28, 0.1); border: 1px solid rgba(185, 28, 28, 0.35); color: var(--danger); padding: 10px 12px; border-radius: 8px; font-size: 13px; margin-bottom: 14px; }
  .ok { background: rgba(21, 128, 61, 0.1); border: 1px solid rgba(21, 128, 61, 0.35); color: var(--ok); padding: 10px 12px; border-radius: 8px; font-size: 13px; margin-bottom: 14px; }
  .scopes { list-style: none; padding: 0; margin: 12px 0; border: 1px solid var(--border); border-radius: 8px; }
  .scopes li { padding: 10px 12px; border-bottom: 1px solid var(--border); font-size: 13px; }
  .scopes li:last-child { border-bottom: none; }
  .badge { display: inline-block; font-size: 11px; font-weight: 600; padding: 2px 8px; border-radius: 999px; border: 1px solid var(--border); color: var(--muted); margin-bottom: 10px; }
  .tabs { display: flex; gap: 8px; margin: 16px 0 6px; }
  .tabs a { flex: 1; text-align: center; padding: 8px; border-radius: 8px; text-decoration: none; font-size: 13px; font-weight: 600; border: 1px solid var(--border); color: var(--muted); }
  .tabs a.active { background: var(--accent); color: var(--accent-fg); border-color: var(--accent); }
  .foot { margin-top: 18px; text-align: center; font-size: 12px; color: var(--muted); }
  .foot a { color: var(--muted); }
  code { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; }
`;

const SCOPE_LABELS = {
  "memories:read": "Read shareable personal memories, project decisions, and source quotes",
  "knowledge:read": "Search shareable Markdown knowledge notes",
  "memories:write": "Save or update memories only when you explicitly ask",
};

function layout(title, body) {
  return `<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>${escapeHtml(title)}</title>
  <style>${BASE_STYLES}</style>
</head>
<body>
  <div class="wrap">
    <div class="card">${body}</div>
    <div class="foot">
      <a href="https://rawmemory.app">Raw Memory</a> ·
      <a href="https://rawmemory.app/privacy">Privacy Policy</a> ·
      <a href="https://shuxingapp.com/terms">Terms of Service</a> ·
      <a href="/account">Workspace Settings</a>
    </div>
  </div>
</body>
</html>`;
}

export function renderLandingPage(origin) {
  return layout(
    "Raw Memory Cloud MCP",
    `
    <span class="badge">Streamable HTTP · OAuth 2.1 + PKCE</span>
    <h1>Raw Memory Remote MCP</h1>
    <p>Evidence-gated personal memory and knowledge recall for ChatGPT, Codex, and MCP clients, protected by Raw Memory's Hard Cloud Privacy Wall.</p>
    <h2>Endpoints</h2>
    <ul class="scopes">
      <li><strong>MCP Endpoint</strong><br/><code>${escapeHtml(origin)}/mcp</code></li>
      <li><strong>OAuth Protected Resource Metadata</strong><br/><code>${escapeHtml(origin)}/.well-known/oauth-protected-resource</code></li>
      <li><strong>OAuth Authorization Server Metadata</strong><br/><code>${escapeHtml(origin)}/.well-known/oauth-authorization-server</code></li>
    </ul>
    <h2>Cloud-Safe Tools</h2>
    <ul class="scopes">
      <li><code>recall_memory</code> — Recall active preferences, decisions, and project context</li>
      <li><code>expand_evidence</code> — Verify verbatim source quotes behind a memory</li>
      <li><code>search_knowledge_vault</code> — Search shareable Markdown notes</li>
      <li><code>remember</code> — Save or supersede a memory when explicitly requested (rejects secrets)</li>
    </ul>
    <p>Private <code>local_only</code> records and encrypted Vault credentials are strictly excluded. Sign in to manage your workspace or connect your self-hosted local Raw Memory tunnel.</p>
    <a href="/account" style="text-decoration:none;"><button type="button">Manage Workspace &amp; Local Bridge</button></a>
    `,
  );
}

export function renderAuthorizePage({
  clientName,
  redirectHost,
  scopes,
  mode,
  error,
  userEmail,
  csrfToken,
  consentId,
  switchModeUrl,
}) {
  const scopeList = scopes
    .map(
      (s) =>
        `<li><code>${escapeHtml(s)}</code> — ${escapeHtml(SCOPE_LABELS[s] || s)}</li>`,
    )
    .join("");
  const errBox = error ? `<div class="err">${escapeHtml(error)}</div>` : "";
  const redirectNotice = redirectHost
    ? `<p>Redirect destination: <code>${escapeHtml(redirectHost)}</code></p>`
    : "";

  if (userEmail) {
    return layout(
      "Authorize Raw Memory MCP",
      `
      <span class="badge">OAuth 2.1 Consent</span>
      <h1>Connect ${escapeHtml(clientName || "AI Assistant")}</h1>
      <p>Signed in as <strong>${escapeHtml(userEmail)}</strong>. Allow this client to access your shareable Raw Memory workspace with these permissions:</p>
      ${redirectNotice}
      ${errBox}
      <ul class="scopes">${scopeList}</ul>
      <p><strong>Privacy boundary:</strong> Encrypted Vault credentials and <code>local_only</code> records are never exposed over Remote MCP.</p>
      <form method="post" action="/oauth/authorize">
        <input type="hidden" name="consent_id" value="${escapeHtml(consentId)}" />
        <input type="hidden" name="csrf_token" value="${escapeHtml(csrfToken)}" />
        <input type="hidden" name="action" value="approve" />
        <button type="submit">Authorize &amp; Connect</button>
      </form>
      <form method="post" action="/oauth/authorize">
        <input type="hidden" name="consent_id" value="${escapeHtml(consentId)}" />
        <input type="hidden" name="csrf_token" value="${escapeHtml(csrfToken)}" />
        <input type="hidden" name="action" value="deny" />
        <button type="submit" class="secondary">Cancel</button>
      </form>
      `,
    );
  }

  const isSignup = mode === "signup";
  return layout(
    isSignup ? "Create Raw Memory Account" : "Sign in to Raw Memory",
    `
    <span class="badge">Raw Memory · OAuth 2.1</span>
    <h1>Connect ${escapeHtml(clientName || "AI Assistant")}</h1>
    <p>${isSignup ? "Create an isolated Raw Memory workspace to sync preferences and decisions across ChatGPT and Codex." : "Sign in to authorize access to your shareable Raw Memory workspace."}</p>
    ${redirectNotice}
    <div class="tabs">
      <a href="${escapeHtml(switchModeUrl.signin)}" class="${!isSignup ? "active" : ""}">Sign In</a>
      <a href="${escapeHtml(switchModeUrl.signup)}" class="${isSignup ? "active" : ""}">Create Account</a>
    </div>
    ${errBox}
    <form method="post" action="/oauth/authorize">
      <input type="hidden" name="consent_id" value="${escapeHtml(consentId)}" />
      <input type="hidden" name="csrf_token" value="${escapeHtml(csrfToken)}" />
      <input type="hidden" name="action" value="${isSignup ? "signup_and_approve" : "signin_and_approve"}" />
      <label for="email">Email</label>
      <input id="email" name="email" type="email" autocomplete="email" required placeholder="you@example.com" />
      <label for="password">Password</label>
      <input id="password" name="password" type="password" autocomplete="${isSignup ? "new-password" : "current-password"}" required minlength="8" placeholder="${isSignup ? "At least 8 characters" : "Your password"}" />
      <h2>Requested Permissions</h2>
      <ul class="scopes">${scopeList}</ul>
      <button type="submit">${isSignup ? "Create Account & Authorize" : "Sign In & Authorize"}</button>
    </form>
    `,
  );
}

export function renderAccountPage({
  userEmail,
  mode,
  error,
  notice,
  csrfToken,
  bridgeUrl,
  bridgeHasToken,
  memoryCount,
  noteCount,
}) {
  const errBox = error ? `<div class="err">${escapeHtml(error)}</div>` : "";
  const okBox = notice ? `<div class="ok">${escapeHtml(notice)}</div>` : "";
  if (!userEmail) {
    const isSignup = mode === "signup";
    return layout(
      isSignup ? "Create Raw Memory Account" : "Sign in · Raw Memory Cloud MCP",
      `
      <span class="badge">Raw Memory Cloud MCP</span>
      <h1>${isSignup ? "Create Workspace" : "Sign In"}</h1>
      <p>Manage your cloud workspace or bind a self-hosted local Raw Memory Remote MCP tunnel.</p>
      <div class="tabs">
        <a href="/account?mode=signin" class="${!isSignup ? "active" : ""}">Sign In</a>
        <a href="/account?mode=signup" class="${isSignup ? "active" : ""}">Create Account</a>
      </div>
      ${errBox}${okBox}
      <form method="post" action="/account">
        <input type="hidden" name="csrf_token" value="${escapeHtml(csrfToken)}" />
        <input type="hidden" name="action" value="${isSignup ? "signup" : "signin"}" />
        <label for="email">Email</label>
        <input id="email" name="email" type="email" required placeholder="you@example.com" />
        <label for="password">Password</label>
        <input id="password" name="password" type="password" required minlength="8" />
        <button type="submit">${isSignup ? "Create Account" : "Sign In"}</button>
      </form>
      `,
    );
  }

  return layout(
    "Workspace Settings · Raw Memory Cloud MCP",
    `
    <span class="badge">Signed in · ${escapeHtml(userEmail)}</span>
    <h1>Raw Memory Workspace</h1>
    <p>Hosted workspace contains <strong>${Number(memoryCount || 0)}</strong> active memories and <strong>${Number(noteCount || 0)}</strong> shareable knowledge notes.</p>
    ${errBox}${okBox}
    <h2>Optional Local Raw Memory Bridge</h2>
    <p>Run Raw Memory locally on your Mac with Remote MCP enabled (Hard Cloud Privacy Wall active) and bind its public HTTPS <code>/mcp</code> endpoint here to forward tool calls directly to your machine. Changing the URL clears any previously stored token.</p>
    <form method="post" action="/account">
      <input type="hidden" name="csrf_token" value="${escapeHtml(csrfToken)}" />
      <input type="hidden" name="action" value="save_bridge" />
      <label for="bridge_url">Local Remote MCP HTTPS URL (leave blank to use hosted workspace)</label>
      <input id="bridge_url" name="bridge_url" type="url" value="${escapeHtml(bridgeUrl || "")}" placeholder="https://your-tunnel.example.com/mcp" />
      <label for="bridge_token">Remote MCP Bearer Token ${bridgeHasToken ? "(stored — leave blank to keep for the same URL)" : ""}</label>
      <input id="bridge_token" name="bridge_token" type="password" placeholder="Optional bearer token from Raw Memory Workbench" />
      ${bridgeHasToken ? '<label class="inline"><input type="checkbox" name="clear_bridge_token" value="1" /> Clear stored bearer token</label>' : ""}
      <button type="submit">Save Bridge Settings</button>
    </form>
    <form method="post" action="/account">
      <input type="hidden" name="csrf_token" value="${escapeHtml(csrfToken)}" />
      <input type="hidden" name="action" value="signout" />
      <button type="submit" class="secondary">Sign Out</button>
    </form>
    `,
  );
}
