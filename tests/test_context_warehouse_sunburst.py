"""Tests for Context Warehouse (2-Ring Morandi Sunburst + 30-Day Heartbeat Trackers) and Debug-in-Settings."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import time
from pathlib import Path

from fastapi.testclient import TestClient

from context_eval.workbench import create_workbench_app
from context_hub.models import RawEventIn
from context_hub.store import HubStore

_REPO_ROOT = Path(__file__).resolve().parents[1]


def _find_jsdom_node_modules() -> Path:
    candidates = [_REPO_ROOT / "extensions" / "browser" / "node_modules"]
    try:
        common = subprocess.check_output(
            ["git", "rev-parse", "--git-common-dir"],
            cwd=str(_REPO_ROOT),
            text=True,
        ).strip()
        if common:
            common_path = Path(common)
            if not common_path.is_absolute():
                common_path = (_REPO_ROOT / common_path).resolve()
            candidates.append(common_path.parent / "extensions" / "browser" / "node_modules")
    except Exception:
        pass
    for c in candidates:
        if (c / "jsdom").exists():
            return c
    raise RuntimeError(f"jsdom not found in {candidates}")


def _make_event(
    *,
    source: str,
    source_id: str,
    text: str,
    privacy_tier: str = "shareable",
    t_start: int | None = None,
    valid_until: int | None = None,
    context: dict | None = None,
) -> RawEventIn:
    now = int(t_start if t_start is not None else time.time() * 1000)
    return RawEventIn.model_validate(
        {
            "source": source,
            "connector": source,
            "source_id": source_id,
            "kind": "note",
            "t_start": now,
            "t_end": now,
            "t_observed": now,
            "title": text[:40],
            "content": {"text": text},
            "privacy": {"tier": privacy_tier},
            "provenance": {"connector": source, "source_id": source_id, "locator": f"{source}:{source_id}"},
            "valid_until": valid_until,
            "context": context or {},
        }
    )


def test_warehouse_index_and_effective_context_api(tmp_path: Path) -> None:
    store = HubStore(tmp_path)
    now_ms = int(time.time() * 1000)
    day_ms = 86_400_000

    # Verify covering partial index exists and is used by SQLite query planner
    conn = sqlite3.connect(str(tmp_path / "hub.sqlite3"))
    idx_names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()}
    plan_rows = conn.execute(
        """EXPLAIN QUERY PLAN
           SELECT source, COUNT(*),
                  SUM(CASE WHEN privacy_tier != 'local_only' THEN 1 ELSE 0 END),
                  SUM(COALESCE(body_char_len, 0))
           FROM raw_events
           WHERE deleted = 0
           GROUP BY source"""
    ).fetchall()
    conn.close()
    assert "idx_raw_warehouse_stats" in idx_names
    assert any("COVERING INDEX idx_raw_warehouse_stats" in str(r) for r in plan_rows)

    # Populate varied sources: substantive shareable, short noise, local_only, expired, and future calendar
    store.ingest_event(_make_event(
        source="ai_chat", source_id="ai-1",
        text="This is a substantive AI engineering conversation turn with enough context.",
        t_start=now_ms - 60_000,
    ))
    store.ingest_event(_make_event(
        source="ai_chat", source_id="ai-short",
        text="ok",
        t_start=now_ms - day_ms,
    ))
    store.ingest_event(_make_event(
        source="clipboard", source_id="clip-1",
        text="Substantive saved architecture notes from clipboard archive.",
        t_start=now_ms - 120_000,
    ))
    store.ingest_event(_make_event(
        source="clipboard", source_id="clip-priv",
        text="Private local-only clipboard text that stays sealed on device.",
        privacy_tier="local_only",
        t_start=now_ms - 180_000,
    ))
    store.ingest_event(_make_event(
        source="dev.github", source_id="gh-live",
        text="PR #101: Add fast covering index for Context Warehouse Sunburst.",
        t_start=now_ms - 300_000,
        valid_until=now_ms + 7 * day_ms,
    ))
    store.ingest_event(_make_event(
        source="dev.github", source_id="gh-expired",
        text="Old expired GitHub pull request snapshot beyond TTL.",
        t_start=now_ms - 20 * day_ms,
        valid_until=now_ms - 10_000,
    ))
    # Future-dated calendar event must not falsely mark "实时"
    store.ingest_event(_make_event(
        source="calendar.local", source_id="cal-future",
        text="Team Sync",
        t_start=now_ms + 5 * day_ms,
        valid_until=now_ms + 6 * day_ms,
    ))

    app = create_workbench_app(tmp_path, enable_plugin_scheduler=False)
    client = TestClient(app)
    resp = client.get("/api/channels/warehouse-summary")
    assert resp.status_code == 200, resp.text
    payload = resp.json()

    by_src = {s["source"]: s for s in payload["sources"]}
    assert "vault" not in by_src
    assert by_src["ai_chat"]["total"] == 2
    assert by_src["ai_chat"]["effective"] == 1
    assert by_src["ai_chat"]["filtered_short"] == 1
    assert len(by_src["ai_chat"]["days_30"]) == 30
    assert len(by_src["ai_chat"]["heartbeats"]["24h"]) == 24
    assert len(by_src["ai_chat"]["heartbeats"]["7d"]) == 28
    assert len(by_src["ai_chat"]["heartbeats"]["30d"]) == 30
    # With only ~2 recent days of data, adaptive window MUST zoom into 24h/7d rather than sparse 30d
    assert payload["recommended_window"] in ("24h", "7d")

    assert by_src["clipboard"]["total"] == 2
    assert by_src["clipboard"]["effective"] == 1
    assert by_src["clipboard"]["local_only"] == 1

    assert by_src["dev.github"]["total"] == 2
    assert by_src["dev.github"]["effective"] == 1
    assert by_src["dev.github"]["expired"] == 1

    assert by_src["calendar.local"]["total"] == 1
    assert by_src["calendar.local"]["effective"] == 1
    assert by_src["calendar.local"]["health_label"] != "实时"

    assert payload["total_events"] == 7
    assert payload["effective_events"] == 4
    assert payload["streak_days"] >= 2
    # Future-dated calendar event (now + 5d) MUST NOT inflate week_new_events (only the 5 past/today items within 7d)
    assert payload["week_new_events"] == 5

    # Pause a built-in module via real /api/channels/builtin-modules endpoint -> must stay visible as "paused"
    r_off = client.post("/api/channels/builtin-modules", json={"source": "dev.github", "enabled": False})
    assert r_off.status_code == 200, r_off.text
    p_paused = client.get("/api/channels/warehouse-summary?refresh=true").json()
    paused_by_src = {s["source"]: s for s in p_paused["sources"]}
    assert "dev.github" in paused_by_src
    assert paused_by_src["dev.github"]["enabled"] is False
    assert paused_by_src["dev.github"]["health_state"] == "paused"
    assert paused_by_src["dev.github"]["health_label"] == "已暂停"

    # Re-enable it -> returns to active state
    r_on = client.post("/api/channels/builtin-modules", json={"source": "dev.github", "enabled": True})
    assert r_on.status_code == 200, r_on.text
    p_resumed = client.get("/api/channels/warehouse-summary?refresh=true").json()
    resumed_by_src = {s["source"]: s for s in p_resumed["sources"]}
    assert resumed_by_src["dev.github"]["enabled"] is True
    assert resumed_by_src["dev.github"]["health_state"] != "paused"

    # Latest collector_status error row wins (ORDER BY updated_at ASC) and sets health_state="warn"
    conn_w = sqlite3.connect(str(tmp_path / "hub.sqlite3"))
    conn_w.execute(
        "INSERT OR REPLACE INTO collector_status (collector, source, status, message, updated_at) VALUES (?, ?, ?, ?, ?)",
        ("clip_old", "clipboard", "ok", "all good", now_ms - 5000),
    )
    conn_w.execute(
        "INSERT OR REPLACE INTO collector_status (collector, source, status, message, updated_at) VALUES (?, ?, ?, ?, ?)",
        ("clip_new", "clipboard", "error", "Accessibility permission missing", now_ms - 1000),
    )
    conn_w.commit()
    conn_w.close()
    p_warn = client.get("/api/channels/warehouse-summary?refresh=true").json()
    warn_by_src = {s["source"]: s for s in p_warn["sources"]}
    assert warn_by_src["clipboard"]["health_state"] == "warn"
    assert "Accessibility permission missing" in warn_by_src["clipboard"]["health_message"]


def test_warehouse_sunburst_settings_debug_isolation_jsdom(tmp_path: Path) -> None:
    """Verify Warehouse Sunburst + 30-day Heartbeats, zero raw text in normal config modal, and Debug tucked inside Settings."""
    app = create_workbench_app(tmp_path, enable_plugin_scheduler=False)
    html = TestClient(app).get("/").text
    data_file = tmp_path / "payload.json"
    data_file.write_text(json.dumps({"html": html}), encoding="utf-8")

    script = r"""
const fs = require('fs');
const { JSDOM } = require('jsdom');
const data = JSON.parse(fs.readFileSync(process.argv[2], 'utf-8'));

const warehousePayload = {
  total_events: 120,
  effective_events: 90,
  effective_rate: 0.75,
  local_only_events: 20,
  total_chars: 180000,
  effective_chars: 145000,
  streak_days: 12,
  week_new_events: 34,
  distilled_memories: 15,
  sources: [
    {
      source: 'ai_chat', product_name: 'AI 对话', icon: 'ai_chat',
      is_plugin: false, builtin_official: true, enabled: true, category: 'core', ui_views: ['ai_chat'],
      total: 80, effective: 76, effective_rate: 0.95, local_only: 0, expired: 0, filtered_short: 4,
      total_chars: 140000, effective_chars: 135000, health_state: 'live', health_label: '实时', health_message: '',
      active_days_30: 25, days_30: Array.from({length: 30}, (_, i) => ({date: `2026-12-${String(i+1).padStart(2,'0')}`, count: 2, level: 2})),
      im_summary: null
    },
    {
      source: 'im_demo', product_name: '即时通讯插件', icon: 'chat',
      is_plugin: true, builtin_official: false, enabled: true, category: 'plugin', ui_views: ['im_threads'],
      total: 40, effective: 14, effective_rate: 0.35, local_only: 20, expired: 0, filtered_short: 6,
      total_chars: 40000, effective_chars: 10000, health_state: 'ok', health_label: '5 分钟前', health_message: '',
      active_days_30: 20, days_30: Array.from({length: 30}, (_, i) => ({date: `2026-12-${String(i+1).padStart(2,'0')}`, count: 1, level: 1})),
      im_summary: { total_sessions: 2, allowed_sessions: 1, local_only_sessions: 1 }
    }
  ]
};

const channelsPayload = {
  channels: [
    { source: 'ai_chat', product_name: 'AI 对话', enabled: true, toggleable: true, is_plugin: false, builtin_official: true, collector_name: 'ai_chat', ui_views: ['ai_chat'], counts: { total: 80, shareable: 80, local_only: 0 } },
    {
      source: 'im_demo', product_name: '即时通讯插件', enabled: true, is_plugin: true, builtin_official: false,
      plugin_id: 'im-demo', ui_views: ['im_threads'], actions: [{ id: 'sync_now', label: '立即同步' }],
      counts: { total: 40, shareable: 14, local_only: 20 }
    },
    {
      source: 'tool_demo', product_name: '开发工具插件', enabled: true, is_plugin: true, builtin_official: false,
      plugin_id: 'tool-demo', ui_views: ['status_only'], actions: [{ id: 'sync_items', label: '同步' }],
      settings_schema: [
        { key: 'repos', label: '仓库列表', type: 'string_list', default: ['org/a'] },
        { key: 'paths', label: '多行路径', type: 'text', default: ['/tmp/a'] },
        { key: 'mode', label: '模式', type: 'select', options: ['fast', 'full'], default: 'fast' },
        { key: 'api_token', label: '令牌', type: 'text', default: 'tok-init' },
        { key: 'max_days', label: '回溯天数', type: 'integer', default: 14 },
        { key: 'include_drafts', label: '包含草稿', type: 'boolean', default: true }
      ],
      config: { repos: ['org/a', 'org/b'], paths: ['/tmp/a', '/tmp/b'], mode: 'full', api_token: 'tok-init', include_drafts: true },
      counts: { total: 5, shareable: 5, local_only: 0 }
    }
  ],
  builtin_modules: [],
  plugins: [],
  doctors: {},
  chat_allowlist: { allow_sessions: ['sess-1'], project_map: { 'sess-1': 'AlphaProj' } },
  im_sessions: [
    { source: 'im_demo', session_id: 'sess-1', session_name: 'Design Room', is_group: true, message_count: 14, privacy_tier: 'shareable' },
    { source: 'im_demo', session_id: 'sess-2', session_name: 'Private Thread', is_group: false, message_count: 26, privacy_tier: 'local_only' }
  ]
};

const apiCalls = [];

const dom = new JSDOM(data.html, {
  url: 'http://127.0.0.1:8765/#warehouse',
  runScripts: 'dangerously',
  pretendToBeVisual: true,
  beforeParse(win) {
    win.__errs = [];
    win.addEventListener('error', (e) => win.__errs.push(String(e.message || e.error || e)));
    win.addEventListener('unhandledrejection', (e) => win.__errs.push(String(e.reason || e)));
    win.matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {} });
    win.requestAnimationFrame = (fn) => setTimeout(fn, 0);
    win.cancelAnimationFrame = (id) => clearTimeout(id);
    win.fetch = async (url, init) => {
      const u = String(url);
      const method = (init && init.method) || 'GET';
      let reqBody = null;
      if (init && init.body) {
        try { reqBody = JSON.parse(init.body); } catch (_) { reqBody = init.body; }
      }
      if (method !== 'GET') apiCalls.push({ method, url: u, body: reqBody });
      let body = { ok: true };
      if (u.includes('/api/channels/warehouse-summary')) body = warehousePayload;
      else if (u.includes('/api/channels/status')) body = channelsPayload;
      else if (u.includes('/api/channels/ai-chat/sessions')) body = { sessions: [], providers: {}, total: 0 };
      else if (u.includes('/api/channels/chat/feeds')) body = { items: [] };
      else if (u.includes('/api/plugins')) body = { ok: true, plugins: [], registries: [] };
      else if (u.includes('/api/agents/status')) body = { clients: [] };
      else if (u.includes('/api/vault/status')) body = { unlocked: false };
      else if (u.includes('/api/debug/overview')) body = { projects: [] };
      else if (u.includes('/api/debug/benchmarks')) body = { runs: [] };
      else if (u.includes('/api/v1/app/update')) body = { current_version: '0.5.0', update_available: false };
      else if (u.includes('/api/telemetry/status')) body = { enabled: false, should_show_upgrade_invite: false };
      return { ok: true, status: 200, json: async () => body, text: async () => JSON.stringify(body) };
    };
  }
});

(async () => {
  await new Promise((r) => setTimeout(r, 260));
  const w = dom.window;
  const doc = w.document;
  const st = w.eval('STATE');
  st.channels = channelsPayload;
  st.warehouse = warehousePayload;
  w.switchTab('warehouse');

  const petals = doc.querySelectorAll('#whSunburstSvg .wh-petal').length;
  const hbTiles = doc.querySelectorAll('#tab-warehouse .wh-row').length;
  const hbBars = doc.querySelectorAll('#tab-warehouse .wh-bar').length;
  const whText = doc.getElementById('tab-warehouse')?.textContent || '';

  // Switch adaptive heartbeat window (24h / 7d / 30d)
  doc.querySelector('#tab-warehouse [data-wh-action="set-win"][data-win="24h"]')?.click();
  const winAfter24h = st.warehouseWindow;
  doc.querySelector('#tab-warehouse [data-wh-action="set-win"][data-win="30d"]')?.click();

  // Hover focus & whitespace reset
  const firstPetal = doc.querySelector('#whSunburstSvg .wh-petal');
  firstPetal.dispatchEvent(new w.MouseEvent('mouseover', { bubbles: true }));
  const dimmedOnHover = doc.querySelectorAll('#tab-warehouse .wh-row.dim').length;
  doc.querySelector('#tab-warehouse .wh-hero-card').dispatchEvent(new w.MouseEvent('mouseover', { bubbles: true }));
  const dimmedAfterEmptyMove = doc.querySelectorAll('#tab-warehouse .wh-row.dim').length;

  // Keyboard Enter on unified row opens config modal
  const imTile = doc.querySelector('#tab-warehouse .wh-row[data-sid="im_demo"]');
  imTile.dispatchEvent(new w.KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
  const cfgHidden = doc.getElementById('whConfigModal')?.classList.contains('hidden');
  const cfgText = doc.getElementById('whConfigModalBody')?.textContent || '';
  const imSwitches = doc.querySelectorAll('#whConfigModalBody [data-wh-cfg-action="toggle-im-session"]').length;

  // Toggle IM session -> must send source, tier, and preserved project
  doc.querySelector('#whConfigModalBody [data-wh-cfg-action="toggle-im-session"][data-session-id="sess-1"]')?.click();
  // Sync IM plugin -> must call /api/plugins/im-demo/action/sync_now (NOT /run)
  doc.querySelector('#whConfigModalBody [data-wh-cfg-action="sync-one"]')?.click();
  await new Promise((r) => setTimeout(r, 40));
  w.closeWarehouseConfig();

  // Built-in toggle calls /api/channels/builtin-modules
  w.openWarehouseConfig('ai_chat');
  doc.querySelector('#whConfigModalBody [data-wh-cfg-action="toggle-builtin"]')?.click();
  await new Promise((r) => setTimeout(r, 40));
  w.closeWarehouseConfig();

  // Plugin schema config modal: password input masked, string_list & text-array preserved as arrays, blank number omitted
  w.openWarehouseConfig('tool_demo');
  const tokenInputType = doc.querySelector('#whConfigModalBody [data-wh-cfg-field="api_token"]')?.getAttribute('type');
  const numInp = doc.querySelector('#whConfigModalBody [data-wh-cfg-field="max_days"]');
  if (numInp) numInp.value = '';
  doc.querySelector('#whConfigModalBody [data-wh-cfg-action="save-plugin-cfg"]')?.click();
  await new Promise((r) => setTimeout(r, 40));
  w.closeWarehouseConfig();

  // Footer must NOT have 调试; clicking 设置 opens Settings modal with Debug L0 Inspector entry
  const footText = doc.getElementById('sidebarFoot')?.textContent || '';
  doc.querySelector('#sidebarFoot [data-sb-action="open-settings"]')?.click();
  const settingsHidden = doc.getElementById('settingsModal')?.classList.contains('hidden');
  const settingsText = doc.getElementById('settingsModalBody')?.textContent || '';

  // Click "打开 L0 检验器 →" inside Settings -> enters #debug with L0 raw sub-tab active
  doc.querySelector('#settingsModal [data-settings-action="open-debug"][data-dsub="raw"]')?.click();
  const tabAfterDebug = st.tab;
  const debugSubAfter = st.debugSub;
  const debugRawHidden = doc.getElementById('tab-debug-raw')?.classList.contains('hidden');
  const debugRawChips = doc.querySelectorAll('#dbgRawBar [data-dbg-raw-src]').length;

  // Switching back to direct #channels clears #tab-debug-raw-stage (symmetric cleanup, no duplicate IDs)
  w.switchTab('channels', 'ai_chat');
  const debugStageAfterChannels = (doc.getElementById('tab-debug-raw-stage')?.innerHTML || '').trim();

  console.log(JSON.stringify({
    errs: w.__errs,
    petals,
    hbTiles,
    hbBars,
    winAfter24h,
    dimmedOnHover,
    dimmedAfterEmptyMove,
    whHasNoRawLink: !whText.includes('查看原文') && !whText.includes('检验 L0'),
    cfgHidden,
    cfgHasAllowlist: cfgText.includes('Design Room') && cfgText.includes('Private Thread'),
    cfgHasNoRawLink: !cfgText.includes('查看原文') && !cfgText.includes('检验 L0'),
    imSwitches,
    tokenInputType,
    apiCalls,
    footHasSettings: footText.includes('设置'),
    footHasNoDebug: !footText.includes('调试'),
    settingsHidden,
    settingsHasDebug: settingsText.includes('L0 原始采集检验器'),
    tabAfterDebug,
    debugSubAfter,
    debugRawHidden,
    debugRawChips,
    debugStageCleared: debugStageAfterChannels === '',
  }));
  process.exit(0);
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    script_file = tmp_path / "run_wh.js"
    script_file.write_text(script, encoding="utf-8")
    env = dict(os.environ)
    env["NODE_PATH"] = str(_find_jsdom_node_modules())
    proc = subprocess.run(
        ["node", str(script_file), str(data_file)],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, f"node failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["errs"] == [], f"JSDOM errors: {out['errs']}"
    assert out["petals"] >= 4
    assert out["hbTiles"] == 2
    assert out["hbBars"] == 60
    assert out["winAfter24h"] == "24h"
    assert out["dimmedOnHover"] >= 1
    assert out["dimmedAfterEmptyMove"] == 0
    assert out["whHasNoRawLink"] is True
    assert out["cfgHidden"] is False
    assert out["cfgHasAllowlist"] is True
    assert out["cfgHasNoRawLink"] is True
    assert out["imSwitches"] == 2
    assert out["tokenInputType"] == "password"

    calls = out["apiCalls"]
    assert not any(c["url"].endswith("/run") for c in calls)
    assert not any("/api/channels/builtin/" in c["url"] for c in calls)
    im_call = next(c for c in calls if c["url"] == "/api/channels/chat/allowlist")
    assert im_call["body"] == {
        "session_id": "sess-1",
        "allow": False,
        "tier": "local_only",
        "source": "im_demo",
        "project": "AlphaProj",
    }
    sync_call = next(c for c in calls if c["url"] == "/api/plugins/im-demo/action/sync_now")
    assert sync_call["method"] == "POST"
    builtin_call = next(c for c in calls if c["url"] == "/api/channels/builtin-modules")
    assert builtin_call["body"] == {"source": "ai_chat", "enabled": False}
    cfg_call = next(c for c in calls if c["url"] == "/api/plugins/tool-demo/config")
    assert cfg_call["body"]["config"]["repos"] == ["org/a", "org/b"]
    assert cfg_call["body"]["config"]["paths"] == ["/tmp/a", "/tmp/b"]
    assert cfg_call["body"]["config"]["mode"] == "full"
    assert cfg_call["body"]["config"]["include_drafts"] is True
    assert "max_days" not in cfg_call["body"]["config"]

    assert out["footHasSettings"] is True
    assert out["footHasNoDebug"] is True
    assert out["settingsHidden"] is False
    assert out["settingsHasDebug"] is True
    assert out["tabAfterDebug"] == "debug"
    assert out["debugSubAfter"] == "raw"
    assert out["debugRawHidden"] is False
    assert out["debugRawChips"] == 3
    assert out["debugStageCleared"] is True
