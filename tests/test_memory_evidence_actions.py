"""Regression tests for Memory Panorama evidence action buttons & exact jump-source navigation.

Covers:
  1. Backend `GET /api/channels/ai_chat/sessions` resolving `focus_session_id` / `focus_event_id`
     and guaranteeing older or cross-project sessions are included beyond `limit`.
  2. Backend `GET /api/channels/ai_chat/session/{session_id}/turns` returning a centered window
     containing `focus_event_id` when its index exceeds `limit`.
  3. Backend `GET /api/channels/source/{source}/events` guaranteeing older / out-of-window
     `focus_event_id` events are included with full serialization and derived counts.
  4. Forward and reverse `/api/memory/provenance/*` endpoints preserving `session_id` on `ai_chat`
     evidence events.
  5. Static UI/CSS hygiene guards: zero `"反查衍生"` jargon, zero broken `▾`/`▴` glyphs in
     `.ma-ev-acts`, tactile monochrome `.ma-ev-btn` styling with zero hardcoded hex colors, and
     zero inline `on*` handlers.
  6. JSDOM interactive flow verification for `展开上下文`, conditional `查看关联 (N)`, and
     `打开来源` jumping directly into exact `ai_chat` sessions/turns and `voice` events.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from context_eval.workbench import _ASSETS_DIR, _render_workbench_html, create_workbench_app
from context_hub.models import (
    MemoryCurationIn,
    Privacy,
    Provenance,
    RawEventIn,
    now_ms,
)
from context_hub.store import HubStore

_REPO_ROOT = Path(__file__).resolve().parent.parent


def _find_jsdom_node_modules() -> Path | None:
    candidates: list[Path] = [_REPO_ROOT / "extensions" / "browser" / "node_modules"]
    try:
        common = subprocess.check_output(
            ["git", "rev-parse", "--git-common-dir"],
            cwd=str(_REPO_ROOT),
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        if common:
            common_path = Path(common)
            if not common_path.is_absolute():
                common_path = (_REPO_ROOT / common_path).resolve()
            candidates.append(common_path.parent / "extensions" / "browser" / "node_modules")
    except Exception:
        pass
    for cand in candidates:
        if (cand / "jsdom").is_dir():
            return cand
    return None


def _ingest_ai_turn(
    store: HubStore,
    *,
    source_id: str,
    session_id: str,
    turn_index: int,
    t_start: int,
    text: str,
    role: str = "user",
    project: str | None = "proj-main",
    episode_id: str | None = None,
) -> dict[str, Any]:
    return store.ingest_event(
        RawEventIn(
            source="ai_chat",
            kind="chat_turn",
            t_start=t_start,
            t_end=t_start + 500,
            actor="self" if role == "user" else "assistant",
            project=project,
            episode_id=episode_id,
            content={"title": text[:48], "text": text, "role": role},
            context={
                "session_id": session_id,
                "session_name": f"Session {session_id}",
                "provider": "codex",
                "role": role,
                "turn_index": turn_index,
            },
            provenance=Provenance(connector="test-ai-chat", source_id=source_id),
            privacy=Privacy(tier="shareable"),
        )
    )["event"]


def _ingest_raw_source_event(
    store: HubStore,
    *,
    source: str,
    kind: str,
    source_id: str,
    t_start: int,
    title: str,
    text: str,
    project: str | None = "proj-main",
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return store.ingest_event(
        RawEventIn(
            source=source,
            kind=kind,
            t_start=t_start,
            t_end=t_start + 15_000,
            actor="owner",
            project=project,
            content={"title": title, "text": text},
            context=context or {},
            provenance=Provenance(connector=f"test-{source}", source_id=source_id),
            privacy=Privacy(tier="shareable"),
        )
    )["event"]


def test_ai_chat_sessions_focus_resolves_older_session_beyond_limit_and_project(
    tmp_path: Path,
) -> None:
    store = HubStore(tmp_path)
    base = now_ms() - 10 * 86_400_000

    # Seed an older target session on a different project
    old_turn = _ingest_ai_turn(
        store,
        source_id="old-t0",
        session_id="sess-target-old",
        turn_index=0,
        t_start=base,
        text="Decided on monochrome micro-buttons for evidence footer",
        project="proj-archive",
    )
    _ingest_ai_turn(
        store,
        source_id="old-t1",
        session_id="sess-target-old",
        turn_index=1,
        t_start=base + 2_000,
        text="Acknowledged, replacing raw accent links with 24px bordered controls.",
        role="assistant",
        project="proj-archive",
    )

    # Seed 5 newer sessions that push sess-target-old past limit=3
    for i in range(5):
        _ingest_ai_turn(
            store,
            source_id=f"new-s{i}-t0",
            session_id=f"sess-new-{i}",
            turn_index=0,
            t_start=base + (i + 1) * 86_400_000,
            text=f"Newer conversation topic #{i}",
            project="proj-recent",
        )

    client = TestClient(create_workbench_app(tmp_path))

    # 1. Without focus, limit=3 returns only the 3 newest sessions
    r_plain = client.get("/api/channels/ai_chat/sessions", params={"limit": 3})
    assert r_plain.status_code == 200
    plain_ids = [s["session_id"] for s in r_plain.json()["sessions"]]
    assert "sess-target-old" not in plain_ids

    # 2. With focus_event_id, backend resolves session_id and includes it beyond limit=3
    r_by_ev = client.get(
        "/api/channels/ai_chat/sessions",
        params={"limit": 3, "focus_event_id": old_turn["id"]},
    )
    assert r_by_ev.status_code == 200
    body_ev = r_by_ev.json()
    assert body_ev["resolved_session_id"] == "sess-target-old"
    ev_ids = [s["session_id"] for s in body_ev["sessions"]]
    assert "sess-target-old" in ev_ids
    assert len(ev_ids) == len(set(ev_ids))

    # 3. With focus_session_id AND an active project filter on another project, still included
    r_by_sid = client.get(
        "/api/channels/ai_chat/sessions",
        params={
            "limit": 3,
            "project": "proj-recent",
            "focus_session_id": "sess-target-old",
        },
    )
    assert r_by_sid.status_code == 200
    body_sid = r_by_sid.json()
    assert body_sid["resolved_session_id"] == "sess-target-old"
    assert any(s["session_id"] == "sess-target-old" for s in body_sid["sessions"])


def test_ai_chat_session_turns_focus_window_beyond_limit(tmp_path: Path) -> None:
    store = HubStore(tmp_path)
    base = now_ms() - 3_600_000
    turn_ids: list[str] = []
    for idx in range(25):
        ev = _ingest_ai_turn(
            store,
            source_id=f"long-t-{idx}",
            session_id="sess-long-thread",
            turn_index=idx,
            t_start=base + idx * 1_000,
            text=f"Turn number {idx} content payload",
            role="user" if idx % 2 == 0 else "assistant",
        )
        turn_ids.append(ev["id"])

    client = TestClient(create_workbench_app(tmp_path))

    # Focus turn #20 with limit=6 -> must return centered window around turn #20
    r_mid = client.get(
        "/api/channels/ai_chat/session/sess-long-thread/turns",
        params={"limit": 6, "focus_event_id": turn_ids[20]},
    )
    assert r_mid.status_code == 200
    mid_turns = r_mid.json()["turns"]
    assert len(mid_turns) == 6
    mid_ids = [t["id"] for t in mid_turns]
    assert turn_ids[20] in mid_ids
    assert turn_ids[19] in mid_ids and turn_ids[21] in mid_ids

    # Focus final turn #24 with limit=6 -> clamps cleanly to last 6 turns
    r_tail = client.get(
        "/api/channels/ai_chat/session/sess-long-thread/turns",
        params={"limit": 6, "focus_event_id": turn_ids[24]},
    )
    assert r_tail.status_code == 200
    tail_ids = [t["id"] for t in r_tail.json()["turns"]]
    assert len(tail_ids) == 6
    assert tail_ids[-1] == turn_ids[24]

    # Focus early turn #2 with limit=6 -> returns first 6 turns starting at #0
    r_head = client.get(
        "/api/channels/ai_chat/session/sess-long-thread/turns",
        params={"limit": 6, "focus_event_id": turn_ids[2]},
    )
    assert r_head.status_code == 200
    head_ids = [t["id"] for t in r_head.json()["turns"]]
    assert head_ids == turn_ids[:6]


def test_source_raw_events_focus_event_beyond_limit_and_days(tmp_path: Path) -> None:
    store = HubStore(tmp_path)
    now = now_ms()
    old_ts = now - 20 * 86_400_000

    old_voice = _ingest_raw_source_event(
        store,
        source="voice",
        kind="transcript_segment",
        source_id="voice-old-1",
        t_start=old_ts,
        title="Older walk-and-talk memo",
        text="We should verify jump-source directly lands on older voice recordings.",
        project="proj-archive",
        context={"asr_engine": "sensevoice-small", "duration_seconds": 42.0},
    )
    for i in range(5):
        _ingest_raw_source_event(
            store,
            source="voice",
            kind="transcript_segment",
            source_id=f"voice-new-{i}",
            t_start=now - (5 - i) * 60_000,
            title=f"Recent memo {i}",
            text=f"Recent voice recording #{i}",
            project="proj-recent",
            context={"asr_engine": "sensevoice-small", "duration_seconds": 15.0},
        )

    old_browser = _ingest_raw_source_event(
        store,
        source="browser",
        kind="page_read",
        source_id="browser-old-1",
        t_start=old_ts,
        title="Archived spec page",
        text="Deep link specification details for older pages.",
        project="proj-archive",
        context={"domain": "docs.example.test", "browser": "Chrome"},
    )
    for i in range(3):
        _ingest_raw_source_event(
            store,
            source="browser",
            kind="page_visit",
            source_id=f"browser-new-{i}",
            t_start=now - (3 - i) * 60_000,
            title=f"Recent page {i}",
            text=f"Recent browse #{i}",
            project="proj-recent",
            context={"domain": "recent.example.test", "browser": "Chrome"},
        )

    client = TestClient(create_workbench_app(tmp_path))

    # Voice: older event outside limit=3 and outside project=proj-recent is returned
    r_v = client.get(
        "/api/channels/source/voice/events",
        params={"limit": 3, "project": "proj-recent", "focus_event_id": old_voice["id"]},
    )
    assert r_v.status_code == 200
    v_items = r_v.json()["items"]
    v_match = next((x for x in v_items if x["id"] == old_voice["id"]), None)
    assert v_match is not None
    assert v_match["title"] == "Older walk-and-talk memo"
    assert v_match["transcript_status"] == "machine_asr"

    # Browser: 20-day-old event outside days=7 and limit=2 is returned
    r_b = client.get(
        "/api/channels/source/browser/events",
        params={"limit": 2, "days": 7, "focus_event_id": old_browser["id"]},
    )
    assert r_b.status_code == 200
    b_items = r_b.json()["items"]
    b_match = next((x for x in b_items if x["id"] == old_browser["id"]), None)
    assert b_match is not None
    assert b_match["domain"] == "docs.example.test"


def test_provenance_includes_session_id_for_ai_chat_evidence(tmp_path: Path) -> None:
    store = HubStore(tmp_path)
    base = now_ms() - 600_000
    ep_id = "ep_prov_sid_01"

    ev = _ingest_ai_turn(
        store,
        source_id="prov-t0",
        session_id="sess-prov-42",
        turn_index=0,
        t_start=base,
        text="Always include session_id on evidence links so jump-source hits the exact thread.",
        episode_id=ep_id,
    )
    mem = store.save_manual_memory(
        MemoryCurationIn(
            kind="preference",
            title="Evidence jump target policy",
            body="Opening source evidence must land directly on the cited session and turn.",
            project="proj-main",
            scope="project",
            evidence_ids=[ev["id"]],
        )
    )
    mem_id = mem["id"]

    client = TestClient(create_workbench_app(tmp_path))

    # Forward provenance includes session_id on the evidence event
    r_fwd = client.get(f"/api/memory/provenance/{mem_id}", params={"target_kind": "memory"})
    assert r_fwd.status_code == 200
    ev_groups = r_fwd.json()["evidence_groups"]
    assert ev_groups and ev_groups[0]["events"]
    assert ev_groups[0]["events"][0]["session_id"] == "sess-prov-42"

    # Reverse provenance includes session_id on target
    r_rev = client.get(f"/api/memory/provenance/{ev['id']}", params={"target_kind": "raw"})
    assert r_rev.status_code == 200
    assert r_rev.json()["target"]["session_id"] == "sess-prov-42"


def test_evidence_action_buttons_static_and_css_guards() -> None:
    atlas_js = (_ASSETS_DIR / "memory_atlas.js").read_text(encoding="utf-8")
    core_js = (_ASSETS_DIR / "core.js").read_text(encoding="utf-8")
    channels_js = (_ASSETS_DIR / "channels.js").read_text(encoding="utf-8")
    css = (_ASSETS_DIR / "workbench.css").read_text(encoding="utf-8")

    # Zero dead-end jargon or inline DOM handlers
    assert "反查衍生" not in atlas_js
    assert not re.search(r"\bon(?:click|change|input|keydown|keyup)\s*=", atlas_js, re.IGNORECASE)

    # Evidence action bar uses tactile monochrome .ma-ev-btn + crisp SVG icons, zero broken ▾/▴ glyphs
    acts_match = re.search(r'<div class="ma-ev-acts">([\s\S]*?)</div>', atlas_js)
    assert acts_match is not None
    acts_block = acts_match.group(1)
    assert "ma-ev-btn" in acts_block
    assert "ma-link-subtle" not in acts_block
    assert "▾" not in acts_block and "▴" not in acts_block and "→" not in acts_block
    assert 'data-session-id="${esc(ev.session_id || "")}"' in acts_block
    assert 'data-session-id="${esc(rawSessionId)}"' in atlas_js

    # Core jump-source wiring & channels focus query wiring
    assert "pendingJumpSessionId" in core_js
    assert "focus_session_id" in channels_js
    assert "focus_event_id" in channels_js
    assert "is-jump-focus" in channels_js

    # CSS rules exist, balanced braces, and zero hardcoded hex colors in added rules
    assert css.count("{") == css.count("}")
    for selector in (
        ".ma-ev-btn {",
        ".ma-ev-btn.is-open {",
        ".ma-ev-ico {",
        ".ai-turn.is-jump-focus {",
        ".mid-item.is-jump-focus {",
        ".feed-row.is-jump-focus {",
    ):
        assert selector in css, f"Missing CSS rule: {selector}"

    ev_btn_start = css.index(".ma-ev-btn {")
    ev_btn_end = css.index(".ma-ev-title {")
    ev_btn_css = css[ev_btn_start:ev_btn_end]
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", ev_btn_css), "Hardcoded hex color in .ma-ev-btn CSS"

    jump_css_match = re.search(
        r"\.ai-turn\.is-jump-focus \{[\s\S]*?@keyframes rmJumpFocusPulse \{[\s\S]*?\}\s*\}",
        css,
    )
    assert jump_css_match is not None
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", jump_css_match.group(0)), (
        "Hardcoded hex color in .is-jump-focus CSS"
    )


def test_evidence_actions_jsdom_ui_behavior_and_jump_source(tmp_path: Path) -> None:
    node_bin = shutil.which("node")
    jsdom_dir = _find_jsdom_node_modules()
    assert node_bin, "node binary required for JSDOM test"
    assert jsdom_dir is not None, "jsdom package required under extensions/browser/node_modules"

    wb_html = _render_workbench_html()
    payload_path = tmp_path / "ev_actions_payload.json"
    payload_path.write_text(json.dumps({"html": wb_html}), encoding="utf-8")

    dom_script = r"""
const fs = require('fs');
const { JSDOM } = require('jsdom');
const data = JSON.parse(fs.readFileSync(process.argv[1], 'utf-8'));

const fetchCalls = [];
const scrolledTargets = [];
const now = Date.now();

const dom = new JSDOM(data.html, {
  url: 'http://127.0.0.1:8765/#memory',
  runScripts: 'dangerously',
  pretendToBeVisual: true,
  beforeParse(win) {
    win.__errs = [];
    win.addEventListener('error', (e) => win.__errs.push(String(e.message || e.error || e)));
    win.addEventListener('unhandledrejection', (e) => win.__errs.push(String(e.reason || e)));
    win.matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {} });
    win.requestAnimationFrame = (fn) => setTimeout(fn, 0);
    win.cancelAnimationFrame = (id) => clearTimeout(id);
    win.navigator.clipboard = { writeText: async () => {} };
    win.HTMLElement.prototype.scrollIntoView = function() {
      scrolledTargets.push(this.dataset.turnId || this.dataset.eventId || this.dataset.sessionId || this.className);
    };
    win.fetch = async (url) => {
      const u = String(url);
      fetchCalls.push(u);
      const ok = (obj) => ({ ok: true, status: 200, json: async () => obj });
      if (u.startsWith('/api/channels/status')) {
        return ok({
          channels: [
            { source: 'ai_chat', product_name: 'AI 对话', counts: { total: 4, shareable: 4, local_only: 0 } },
            { source: 'voice', product_name: '语音记录', counts: { total: 2, shareable: 2, local_only: 0 } },
          ],
          im_sessions: [],
          doctors: {},
        });
      }
      if (u.startsWith('/api/memory/atlas')) {
        return ok({
          user_profile: { static_traits: [], dynamic_focus: [] },
          project_profiles: { 'proj-main': { summary: 'Main project' } },
          memories: [
            {
              id: 'mem_ev_test',
              kind: 'preference',
              title: 'Evidence jump precision',
              body: 'Clicking open source must land on the exact session and turn.',
              project: 'proj-main',
              scope: 'project',
              privacy_tier: 'shareable',
              evidence_count: 2,
              updated_at: now - 10000,
              evidence_sources: ['ai_chat', 'voice'],
            },
          ],
          decisions: [],
          summary: { active_memories: 1, active_decisions: 0 },
        });
      }
      if (u.startsWith('/api/memory/provenance/mem_ev_test')) {
        return ok({
          target: { id: 'mem_ev_test', artifact_type: 'memory', kind: 'preference', title: 'Evidence jump precision', body: 'Body' },
          evidence_groups: [
            {
              episode_id: 'ep_1',
              title: 'Evidence action polish',
              primary_source: 'ai_chat',
              t_start: now - 300000,
              t_end: now - 200000,
              events: [
                {
                  raw_id: 'ev_chat_target',
                  source: 'ai_chat',
                  source_label: 'AI 对话',
                  session_id: 'sess_older_99',
                  actor: 'self',
                  snippet: 'Please jump straight into sess_older_99 turn #2.',
                  t_start: now - 250000,
                  shared_by_count: 0,
                  exchange_window: [
                    { raw_id: 'ev_chat_prev', role: 'prev_context', actor: 'assistant', quote: 'Earlier question in thread' },
                    { raw_id: 'ev_chat_target', role: 'cited', actor: 'self', quote: 'Please jump straight into sess_older_99 turn #2.' },
                  ],
                },
                {
                  raw_id: 'ev_voice_target',
                  source: 'voice',
                  source_label: '语音记录',
                  actor: 'owner',
                  snippet: 'Voice memo confirming jump-source selects exact voice item.',
                  t_start: now - 220000,
                  shared_by_count: 2,
                  exchange_window: [],
                },
              ],
            },
          ],
          shared_artifacts: [],
        });
      }
      if (u.startsWith('/api/channels/ai_chat/sessions')) {
        return ok({
          total_sessions: 2,
          total_turns: 4,
          by_provider: { codex: 2 },
          resolved_session_id: 'sess_older_99',
          sessions: [
            { session_id: 'sess_latest_01', provider: 'codex', project: 'proj-main', title: 'Latest chat', preview: 'Newest', turn_count: 2, user_turns: 1, shareable_count: 2, local_only_count: 0, privacy_tier: 'shareable', last_t_start: now - 1000 },
            { session_id: 'sess_older_99', provider: 'codex', project: 'proj-main', title: 'Older cited chat', preview: 'Please jump straight', turn_count: 2, user_turns: 1, shareable_count: 2, local_only_count: 0, privacy_tier: 'shareable', last_t_start: now - 250000 },
          ],
        });
      }
      if (u.startsWith('/api/channels/ai_chat/session/sess_older_99/turns')) {
        return ok({
          session_id: 'sess_older_99',
          total_turns: 2,
          turns: [
            { id: 'ev_chat_prev', role: 'assistant', actor: 'assistant', provider: 'codex', turn_index: 0, t_start: now - 260000, privacy_tier: 'shareable', body_text: 'Earlier question in thread' },
            { id: 'ev_chat_target', role: 'user', actor: 'self', provider: 'codex', turn_index: 1, t_start: now - 250000, privacy_tier: 'shareable', body_text: 'Please jump straight into sess_older_99 turn #2.' },
          ],
        });
      }
      if (u.startsWith('/api/channels/source/voice/events')) {
        return ok({
          source: 'voice',
          total: 2,
          shareable: 2,
          local_only: 0,
          by_kind: { transcript_segment: 2 },
          by_sub: {},
          stats: { total_duration_seconds: 60, verified_count: 0, asr_count: 2 },
          items: [
            { id: 'ev_voice_latest', source: 'voice', kind: 'transcript_segment', title: 'Latest voice', body_text: 'Most recent voice memo', privacy_tier: 'shareable', t_start: now - 5000, context: {} },
            { id: 'ev_voice_target', source: 'voice', kind: 'transcript_segment', title: 'Older cited voice', body_text: 'Voice memo confirming jump-source selects exact voice item.', privacy_tier: 'shareable', t_start: now - 220000, context: {} },
          ],
        });
      }
      return ok({ items: [], summary: {}, projects: [], clients: [], plugins: [], batches: [], runs: [] });
    };
  },
});

(async () => {
  const w = dom.window;
  const doc = w.document;
  const tick = (ms = 60) => new Promise((r) => setTimeout(r, ms));
  await tick(200);

  const memTab = doc.getElementById('tab-memory');
  memTab.querySelector('[data-ma-action="set-lens"][data-value="projects"]')?.click();
  await tick(100);
  memTab.querySelector('[data-ma-action="toggle-evidence"][data-item-id="mem_ev_test"]')?.click();
  await tick(80);

  const quotes = memTab.querySelectorAll('.ma-ev-quote');
  if (quotes.length !== 2) throw new Error('Expected 2 evidence quotes, got ' + quotes.length);

  // First quote (shared_by_count=0): MUST NOT render inspect-raw or 反查衍生
  const q0 = quotes[0];
  if (q0.querySelector('[data-ma-action="inspect-raw"]')) {
    throw new Error('Must hide inspect-raw button when shared_by_count === 0');
  }
  if (memTab.innerHTML.includes('反查衍生')) {
    throw new Error('Dead-end jargon 反查衍生 must not appear');
  }
  const winBtn = q0.querySelector('.ma-ev-btn[data-ma-action="toggle-window"]');
  if (!winBtn || winBtn.textContent.includes('▾')) {
    throw new Error('Expected monochrome .ma-ev-btn toggle-window without unicode ▾');
  }

  // Toggle context window open and closed cleanly
  winBtn.click();
  await tick(30);
  const winBtnOpen = memTab.querySelector('.ma-ev-btn[data-ma-action="toggle-window"][data-raw-id="ev_chat_target"]');
  if (!winBtnOpen.classList.contains('is-open') || !memTab.querySelector('.ma-exchange .ma-turn.is-cited')) {
    throw new Error('Context window did not open cleanly with .is-open and .ma-turn.is-cited');
  }
  winBtnOpen.click();
  await tick(30);
  if (memTab.querySelector('.ma-exchange')) {
    throw new Error('Context window did not collapse on second click');
  }

  // Second quote (shared_by_count=2): MUST render 查看关联 (2) with .ma-ev-btn
  const q1 = memTab.querySelectorAll('.ma-ev-quote')[1];
  const assocBtn = q1.querySelector('.ma-ev-btn[data-ma-action="inspect-raw"]');
  if (!assocBtn || !assocBtn.textContent.includes('查看关联 (2)')) {
    throw new Error('Expected 查看关联 (2) button when shared_by_count === 2');
  }

  // Jump to AI chat source -> verify exact session & turn highlight + query params
  const jumpChatBtn = memTab.querySelector('.ma-ev-btn[data-action="jump-source"][data-event-id="ev_chat_target"]');
  if (!jumpChatBtn || jumpChatBtn.dataset.sessionId !== 'sess_older_99') {
    throw new Error('Missing data-session-id on ai_chat jump-source button');
  }
  jumpChatBtn.click();
  await tick(150);

  if (w.eval('STATE.tab') !== 'channels' || w.eval('STATE.selectedChannel') !== 'ai_chat') {
    throw new Error('Did not switch to channels/ai_chat');
  }
  if (w.eval('STATE.aiSelectedSessionId') !== 'sess_older_99') {
    throw new Error('Did not select sess_older_99, got ' + w.eval('STATE.aiSelectedSessionId'));
  }
  const focusedTurn = doc.querySelector('#tab-channels .ai-turn[data-turn-id="ev_chat_target"].is-jump-focus');
  if (!focusedTurn) {
    throw new Error('Expected [data-turn-id="ev_chat_target"].is-jump-focus highlight');
  }
  if (w.eval('STATE.pendingJumpSource') !== null) {
    throw new Error('STATE.pendingJumpSource was not cleared after ai_chat jump');
  }
  const sawSessFocus = fetchCalls.some((u) => u.includes('/api/channels/ai_chat/sessions') && u.includes('focus_session_id=sess_older_99') && u.includes('focus_event_id=ev_chat_target'));
  const sawTurnFocus = fetchCalls.some((u) => u.includes('/api/channels/ai_chat/session/sess_older_99/turns') && u.includes('focus_event_id=ev_chat_target'));
  if (!sawSessFocus || !sawTurnFocus) {
    throw new Error('Expected focus params in ai_chat fetches, got: ' + JSON.stringify(fetchCalls));
  }

  // Switch back to #memory and jump to voice source -> verify exact voice event selected & highlighted
  w.eval('switchTab("memory")');
  await tick(100);
  const jumpVoiceBtn = memTab.querySelector('.ma-ev-btn[data-action="jump-source"][data-event-id="ev_voice_target"]');
  if (!jumpVoiceBtn) throw new Error('Voice jump-source button not found');
  jumpVoiceBtn.click();
  await tick(150);

  if (w.eval('STATE.tab') !== 'channels' || w.eval('STATE.selectedChannel') !== 'voice') {
    throw new Error('Did not switch to channels/voice');
  }
  if (w.eval('STATE.rawStreamSelectedId') !== 'ev_voice_target') {
    throw new Error('Did not preserve/select ev_voice_target, got ' + w.eval('STATE.rawStreamSelectedId'));
  }
  const focusedVoiceRow = doc.querySelector('#tab-channels .mid-item.on.is-jump-focus[data-event-id="ev_voice_target"]');
  if (!focusedVoiceRow) {
    throw new Error('Expected .mid-item.on.is-jump-focus[data-event-id="ev_voice_target"]');
  }
  if (!doc.getElementById('tab-channels').textContent.includes('Older cited voice')) {
    throw new Error('Right detail pane did not render the selected voice item');
  }
  const sawVoiceFocus = fetchCalls.some((u) => u.includes('/api/channels/source/voice/events') && u.includes('focus_event_id=ev_voice_target'));
  if (!sawVoiceFocus) {
    throw new Error('Expected focus_event_id=ev_voice_target in voice fetch');
  }
  if (w.__errs.length) {
    throw new Error('JSDOM runtime errors: ' + JSON.stringify(w.__errs));
  }
  console.log(JSON.stringify({ ok: true, scrolledTargets }));
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
"""

    env = dict(os.environ)
    env["NODE_PATH"] = str(jsdom_dir)
    proc = subprocess.run(
        [node_bin, "-e", dom_script, str(payload_path)],
        capture_output=True,
        text=True,
        env=env,
        timeout=30.0,
    )
    assert proc.returncode == 0, f"JSDOM test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    summary = json.loads(proc.stdout.strip().splitlines()[-1])
    assert summary["ok"] is True
    assert "ev_chat_target" in summary["scrolledTargets"]
    assert "ev_voice_target" in summary["scrolledTargets"]


def test_memory_header_action_bar_and_overflow_menu_static_css_guards() -> None:
    atlas_js = (_ASSETS_DIR / "memory_atlas.js").read_text(encoding="utf-8")
    channels_js = (_ASSETS_DIR / "channels.js").read_text(encoding="utf-8")
    css = (_ASSETS_DIR / "workbench.css").read_text(encoding="utf-8")

    # No legacy oval pill wrapper/button inside overflow menu
    assert "ma-pop-danger-wrap" not in atlas_js
    assert "ma-pop-full-btn" not in atlas_js
    assert ".ma-pop-danger-wrap" not in css
    assert ".ma-pop-full-btn" not in css

    # Crisp SVG trigger instead of unicode ellipsis; iconized left-aligned menu rows
    assert "_MA_SVG.moreDots" in atlas_js
    assert ">⋯</button>" not in atlas_js
    assert 'class="pop-item md-btn--danger ma-pop-danger-item" role="menuitem" data-ma-action="archive-item"' in atlas_js
    assert 'class="pop-item ma-pop-restore-item" role="menuitem" data-ma-action="wake-item"' in atlas_js
    assert "_copyTextExecFallback" in channels_js
    assert 'execCommand("copy")' in channels_js
    assert not re.search(r"\bon(?:click|change|input|keydown|keyup)\s*=", atlas_js, re.IGNORECASE)

    # Scoped CSS rules exist & contain zero hardcoded hex colors
    assert css.count("{") == css.count("}")
    for selector in (
        ".ma-more-btn.is-open {",
        ".ma-more-pop .pop-item {",
        ".ma-more-pop .ma-pop-danger-item {",
        ".ma-more-pop .ma-pop-restore-item {",
        ".mv2-priv-toggle .md-switch {",
        ".mv2-priv-toggle .md-switch.is-on,",
    ):
        assert selector in css, f"Missing CSS rule: {selector}"

    more_start = css.index(".ma-more-btn {")
    more_end = css.index(".ma-detail-scroll {")
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", css[more_start:more_end]), (
        "Hardcoded hex color in .ma-more-btn / .ma-more-pop CSS"
    )

    priv_start = css.index(".mv2-util-btn {")
    priv_end = css.index(".mv2-redact-toggle {")
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", css[priv_start:priv_end]), (
        "Hardcoded hex color in .mv2-util-btn / .mv2-priv-toggle CSS"
    )


def test_memory_header_and_overflow_menu_jsdom_actions(tmp_path: Path) -> None:
    node_bin = shutil.which("node")
    jsdom_dir = _find_jsdom_node_modules()
    assert node_bin, "node binary required for JSDOM test"
    assert jsdom_dir is not None, "jsdom package required under extensions/browser/node_modules"

    wb_html = _render_workbench_html()
    payload_path = tmp_path / "header_menu_payload.json"
    payload_path.write_text(json.dumps({"html": wb_html}), encoding="utf-8")

    dom_script = r"""
const fs = require('fs');
const { JSDOM } = require('jsdom');
const data = JSON.parse(fs.readFileSync(process.argv[1], 'utf-8'));

const now = Date.now();
const postCalls = [];
let execCopyCount = 0;
let copiedFallbackText = '';
let currentPrivacy = 'shareable';

const dom = new JSDOM(data.html, {
  url: 'http://127.0.0.1:8765/#memory',
  runScripts: 'dangerously',
  pretendToBeVisual: true,
  beforeParse(win) {
    win.__errs = [];
    win.addEventListener('error', (e) => win.__errs.push(String(e.message || e.error || e)));
    win.addEventListener('unhandledrejection', (e) => win.__errs.push(String(e.reason || e)));
    win.matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {} });
    win.requestAnimationFrame = (fn) => setTimeout(fn, 0);
    win.cancelAnimationFrame = (id) => clearTimeout(id);
    // Simulate WKWebView / restricted environment where navigator.clipboard.writeText rejects
    win.navigator.clipboard = {
      writeText: () => Promise.reject(new Error('NotAllowedError')),
    };
    win.document.execCommand = (cmd) => {
      if (cmd === 'copy') {
        execCopyCount += 1;
        const active = win.document.activeElement;
        copiedFallbackText = active && typeof active.value === 'string' ? active.value : '';
        return true;
      }
      return false;
    };
    win.fetch = async (url, init) => {
      const u = String(url);
      const method = (init && init.method) || 'GET';
      const body = init && init.body ? JSON.parse(init.body) : null;
      if (method === 'POST') postCalls.push({ url: u, body });
      const ok = (obj) => ({ ok: true, status: 200, json: async () => obj });
      if (u === '/api/timeline/memory/annotate' && body) {
        currentPrivacy = body.privacy_tier || currentPrivacy;
        return ok({ ok: true });
      }
      if (u === '/api/timeline/memory/feedback') {
        return ok({ ok: true });
      }
      if (u.startsWith('/api/memory/atlas')) {
        return ok({
          user_profile: { static_traits: [], dynamic_focus: [] },
          project_profiles: { 'proj-main': { summary: 'Main project' } },
          memories: [
            {
              id: 'mem_hdr_1',
              kind: 'preference',
              title: 'Header menu test memory',
              body: 'Body text for copy and feedback checks.',
              project: 'proj-main',
              scope: 'project',
              privacy_tier: currentPrivacy,
              trust_level: 'user_direct',
              evidence_count: 0,
              updated_at: now - 5000,
              evidence_sources: [],
            },
          ],
          decisions: [],
          summary: { active_memories: 1, active_decisions: 0 },
        });
      }
      if (u.startsWith('/api/memory/provenance/')) {
        return ok({ target: { id: 'mem_hdr_1' }, evidence_groups: [], shared_artifacts: [] });
      }
      return ok({ items: [], channels: [], im_sessions: [], doctors: {}, summary: {}, projects: [], clients: [], plugins: [] });
    };
  },
});

(async () => {
  const w = dom.window;
  const doc = w.document;
  const tick = (ms = 60) => new Promise((r) => setTimeout(r, ms));
  await tick(200);

  const memTab = doc.getElementById('tab-memory');
  memTab.querySelector('[data-ma-action="set-lens"][data-value="projects"]')?.click();
  await tick(100);

  // 1. Open overflow menu & verify left-aligned .pop-item rows + iconized SVG + non-pill danger 归档
  const moreBtn = memTab.querySelector('[data-ma-action="toggle-more-menu"]');
  if (!moreBtn || !moreBtn.querySelector('svg.ma-more-ico')) {
    throw new Error('Expected .ma-more-btn with inline SVG .ma-more-ico');
  }
  moreBtn.click();
  await tick(30);

  const moreBtnOpen = memTab.querySelector('[data-ma-action="toggle-more-menu"]');
  if (!moreBtnOpen || !moreBtnOpen.classList.contains('is-open')) {
    throw new Error('Expected .ma-more-btn.is-open when menu is open');
  }
  const pop = memTab.querySelector('.ma-more-pop');
  if (!pop) throw new Error('Expected .ma-more-pop to open');
  const menuItems = Array.from(pop.querySelectorAll('[role="menuitem"]'));
  if (menuItems.length < 3) throw new Error('Expected >=3 menuitem rows, got ' + menuItems.length);
  for (const item of menuItems) {
    if (!item.classList.contains('pop-item')) {
      throw new Error('Every menuitem must use .pop-item: ' + item.outerHTML);
    }
    if (!item.querySelector('svg.ma-pop-ico')) {
      throw new Error('Every menuitem must include svg.ma-pop-ico: ' + item.outerHTML);
    }
  }
  const archiveBtn = pop.querySelector('[data-ma-action="archive-item"]');
  if (
    !archiveBtn
    || !archiveBtn.classList.contains('md-btn--danger')
    || !archiveBtn.classList.contains('ma-pop-danger-item')
    || archiveBtn.classList.contains('ma-pop-full-btn')
    || archiveBtn.classList.contains('md-btn')
    || pop.querySelector('.ma-pop-danger-wrap')
  ) {
    throw new Error('Archive menuitem must be a left-aligned .pop-item.md-btn--danger.ma-pop-danger-item without oval pill wrapper');
  }

  // 2. Click 复制给 AI -> clipboard rejects -> execCommand('copy') fallback succeeds + closes menu + zero leaked textarea
  pop.querySelector('[data-ma-action="copy-artifact"]').click();
  await tick(60);
  if (memTab.querySelector('.ma-more-pop')) {
    throw new Error('Menu did not close after copy-artifact');
  }
  if (execCopyCount !== 1 || !copiedFallbackText.includes('Header menu test memory')) {
    throw new Error('Expected copyTextVal execCommand fallback with memory content, got count=' + execCopyCount + ' text=' + copiedFallbackText);
  }
  if (doc.querySelectorAll('body > textarea').length !== 0) {
    throw new Error('Temporary copy textarea was not removed from DOM');
  }

  // 3. Click 批注或标记过时 -> opens inline feedback panel and focuses #ma_fb_note
  memTab.querySelector('[data-ma-action="toggle-more-menu"]').click();
  await tick(30);
  memTab.querySelector('.ma-more-pop [data-ma-action="toggle-feedback-box"]').click();
  await tick(60);
  const fbInput = doc.getElementById('ma_fb_note');
  if (!fbInput || doc.activeElement !== fbInput) {
    throw new Error('Expected #ma_fb_note to open and receive focus');
  }

  // 4. Toggle privacy switch -> switches to local_only and back to shareable cleanly
  memTab.querySelector('[data-ma-action="toggle-privacy"]').click();
  await tick(100);
  const swAfterOff = memTab.querySelector('[data-ma-action="toggle-privacy"]');
  if (!swAfterOff || swAfterOff.getAttribute('aria-checked') !== 'false') {
    throw new Error('Expected privacy switch aria-checked="false" after toggling off');
  }
  swAfterOff.click();
  await tick(100);
  const swAfterOn = memTab.querySelector('[data-ma-action="toggle-privacy"]');
  if (!swAfterOn || swAfterOn.getAttribute('aria-checked') !== 'true') {
    throw new Error('Expected privacy switch aria-checked="true" after toggling back on');
  }

  // 5. Click 归档 -> closes menu immediately and posts feedback verdict=noise
  memTab.querySelector('[data-ma-action="toggle-more-menu"]').click();
  await tick(30);
  memTab.querySelector('.ma-more-pop [data-ma-action="archive-item"]').click();
  if (memTab.querySelector('.ma-more-pop')) {
    throw new Error('Expected menu to close immediately on archive-item click');
  }
  await tick(100);

  const sawAnnotateOff = postCalls.some((c) => c.url === '/api/timeline/memory/annotate' && c.body?.privacy_tier === 'local_only');
  const sawAnnotateOn = postCalls.some((c) => c.url === '/api/timeline/memory/annotate' && c.body?.privacy_tier === 'shareable');
  const sawArchive = postCalls.some((c) => c.url === '/api/timeline/memory/feedback' && c.body?.verdict === 'noise');
  if (!sawAnnotateOff || !sawAnnotateOn || !sawArchive) {
    throw new Error('Missing expected POST calls: ' + JSON.stringify(postCalls));
  }
  if (w.__errs.length) {
    throw new Error('JSDOM runtime errors: ' + JSON.stringify(w.__errs));
  }
  console.log(JSON.stringify({ ok: true, execCopyCount, postCount: postCalls.length }));
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
"""

    env = dict(os.environ)
    env["NODE_PATH"] = str(jsdom_dir)
    proc = subprocess.run(
        [node_bin, "-e", dom_script, str(payload_path)],
        capture_output=True,
        text=True,
        env=env,
        timeout=30.0,
    )
    assert proc.returncode == 0, f"JSDOM test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    summary = json.loads(proc.stdout.strip().splitlines()[-1])
    assert summary["ok"] is True
    assert summary["execCopyCount"] == 1
