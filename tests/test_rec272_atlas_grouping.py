"""Regression tests for REC-272: Memory Atlas single-row rail grouping, heat ranking & shared About/Projects rail."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from context_eval.workbench import _ASSETS_DIR, _render_workbench_html, create_workbench_app
from context_hub.models import (
    CurationBatchIn,
    DecisionCurationIn,
    MemoryCurationIn,
    Privacy,
    Provenance,
    RawEventIn,
    now_ms,
)
from context_hub.store import HubStore

_REPO_ROOT = Path(__file__).resolve().parent.parent
_CSS_PATH = _ASSETS_DIR / "workbench.css"
_ATLAS_JS_PATH = _ASSETS_DIR / "memory_atlas.js"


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


def _run_jsdom(tmp_path: Path, name: str, payload: dict, script: str) -> dict:
    node_bin = shutil.which("node")
    jsdom_dir = _find_jsdom_node_modules()
    assert node_bin, "node binary required for REC-272 JSDOM test"
    assert jsdom_dir is not None, "jsdom required under extensions/browser/node_modules"

    payload_path = tmp_path / f"{name}_payload.json"
    payload_path.write_text(json.dumps(payload), encoding="utf-8")

    env = os.environ.copy()
    existing_np = env.get("NODE_PATH", "")
    env["NODE_PATH"] = f"{jsdom_dir}{os.pathsep}{existing_np}" if existing_np else str(jsdom_dir)
    proc = subprocess.run(
        [node_bin, "-e", script, str(payload_path)],
        capture_output=True,
        text=True,
        env=env,
        timeout=30.0,
    )
    assert proc.returncode == 0, f"JSDOM {name} failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    lines = [ln for ln in proc.stdout.strip().splitlines() if ln.strip()]
    assert lines, f"Expected JSON summary line from JSDOM {name}"
    return json.loads(lines[-1])


def test_rec272_backend_atlas_preserves_procedural_and_usage_fields_and_ordering(tmp_path: Path) -> None:
    """Backend /api/memory/atlas must preserve procedural/usage ranking (incl. kind=procedure) and emit all ranking fields."""
    hub_dir = tmp_path / "hub_rec272_backend"
    store = HubStore(hub_dir)
    ts = now_ms()
    day = 86_400_000

    ev = store.ingest_event(
        RawEventIn(
            source="ai_chat",
            kind="chat_turn",
            actor="self",
            t_start=ts - 60_000,
            t_end=ts - 59_500,
            content={"title": "REC-272 ranking seed", "text": "Seed raw evidence for atlas grouping and heat ranking."},
            privacy=Privacy(tier="shareable"),
            provenance=Provenance(connector="test", source_id="rec272_ev_1"),
        )
    )["event"]
    ev_id = ev["id"]

    m_kind_proc = store.save_manual_memory(
        MemoryCurationIn(
            kind="procedure",
            title="Manual procedure without explicit procedural flag",
            body="Always verify tests before merging.",
            project=None,
            scope="global",
            evidence_ids=[ev_id],
        )
    )
    m_promoted = store.save_manual_memory(
        MemoryCurationIn(
            kind="preference",
            title="Promoted preference rule",
            body="Keep UI single-layer and minimal.",
            project=None,
            scope="global",
            evidence_ids=[ev_id],
        )
    )
    m_hot = store.save_manual_memory(
        MemoryCurationIn(
            kind="fact",
            title="Frequently recalled fact",
            body="SQLite runs in WAL mode.",
            project=None,
            scope="global",
            evidence_ids=[ev_id],
        )
    )
    m_fresh_unused = store.save_manual_memory(
        MemoryCurationIn(
            kind="fact",
            title="Brand new unused fact",
            body="Just recorded a moment ago with zero recalls.",
            project=None,
            scope="global",
            evidence_ids=[ev_id],
        )
    )
    dec_batch = store.commit_curation_batch(
        CurationBatchIn(
            curator_agent="test-rec272",
            decisions=[
                DecisionCurationIn(
                    topic="Grouping plan B",
                    statement="Use time/kind/heat grouping axes on the rail.",
                    project="proj-rec272",
                    authority="user_confirmed",
                    confidence=0.95,
                    valid_at=ts - 4 * day,
                    evidence_ids=[ev_id],
                )
            ]
        )
    )
    dec_id = dec_batch["committed"]["decisions"][0]

    with store._tx() as conn:
        # kind=procedure with procedural=0, usage=0, oldest timestamp
        conn.execute(
            "UPDATE memories SET procedural=0, usage_count=0, last_used_at=NULL, created_at=?, updated_at=? WHERE id=?",
            (ts - 10 * day, ts - 10 * day, m_kind_proc["id"]),
        )
        # Promoted preference with procedural=1, usage=5, old timestamp
        conn.execute(
            "UPDATE memories SET procedural=1, usage_count=5, last_used_at=?, created_at=?, updated_at=? WHERE id=?",
            (ts - 1 * day, ts - 8 * day, ts - 8 * day, m_promoted["id"]),
        )
        # High-usage non-procedural fact, older than fresh unused fact
        conn.execute(
            "UPDATE memories SET procedural=0, usage_count=9, last_used_at=?, created_at=?, updated_at=? WHERE id=?",
            (ts - 2 * day, ts - 5 * day, ts - 5 * day, m_hot["id"]),
        )
        # Newest timestamp but usage_count=0
        conn.execute(
            "UPDATE memories SET procedural=0, usage_count=0, last_used_at=NULL, created_at=?, updated_at=? WHERE id=?",
            (ts - 1000, ts - 1000, m_fresh_unused["id"]),
        )
        conn.execute(
            "UPDATE decisions SET created_at=?, updated_at=? WHERE id=?",
            (ts - 4 * day, ts - 4 * day, dec_id),
        )

    client = TestClient(create_workbench_app(hub_dir))
    resp = client.get("/api/memory/atlas")
    assert resp.status_code == 200
    data = resp.json()

    mems = data["memories"]
    mem_ids = [m["id"] for m in mems]
    # Procedural items (both procedural=1 and kind='procedure') come first, then usage_count=9, then usage_count=0.
    assert mem_ids == [
        m_promoted["id"],
        m_kind_proc["id"],
        m_hot["id"],
        m_fresh_unused["id"],
    ], f"Unexpected backend memory ranking order: {mem_ids}"

    required_fields = ("procedural", "usage_count", "last_used_at", "updated_at", "created_at", "kind", "evidence_count")
    for item in [*mems, *data["decisions"]]:
        for field in required_fields:
            assert field in item, f"Missing required ranking/grouping field {field!r} on {item.get('id')}"

    by_id = {m["id"]: m for m in mems}
    assert by_id[m_kind_proc["id"]]["procedural"] is True
    assert by_id[m_hot["id"]]["usage_count"] == 9
    assert by_id[m_hot["id"]]["last_used_at"] == ts - 2 * day
    assert by_id[m_fresh_unused["id"]]["usage_count"] == 0

    dec_item = next(d for d in data["decisions"] if d["id"] == dec_id)
    assert dec_item["procedural"] is False
    assert dec_item["usage_count"] == 0
    assert dec_item["last_used_at"] is None
    assert dec_item["kind"] == "decision"
    assert dec_item["evidence_count"] == 1


def test_rec272_css_webkit_narrow_and_m3_guards() -> None:
    """REC-272 CSS must stay token-pure, WebKit-safe (REC-264), single-row, and narrow-viewport safe."""
    css = _CSS_PATH.read_text(encoding="utf-8")
    atlas_js = _ATLAS_JS_PATH.read_text(encoding="utf-8")

    assert css.count("{") == css.count("}"), "Unbalanced CSS braces in workbench.css"
    assert not re.search(
        r"\bon(?:click|change|input|keydown|keyup|submit|dblclick)\s*=",
        atlas_js,
        flags=re.IGNORECASE,
    ), "Zero inline event handlers allowed in memory_atlas.js"

    # Token purity in newly added REC-272 rail grouping CSS block (no hardcoded hex)
    rec272_block_m = re.search(
        r"/\* REC-272: Compact Collapsible Profile Strip[\s\S]*?\.mv2-grp-chev\.is-open\s*\{[^}]*\}",
        css,
    )
    assert rec272_block_m is not None, "Missing REC-272 CSS section"
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", rec272_block_m.group(0)), (
        "REC-272 CSS must use design tokens instead of hardcoded hex colors"
    )
    assert "var(--mono)" not in rec272_block_m.group(0)

    def _rule_body(selector_pattern: str) -> str:
        m = re.search(selector_pattern + r"\s*\{([^}]*)\}", css, re.S)
        assert m is not None, f"Missing CSS rule matching {selector_pattern}"
        return m.group(1)

    toolbar = _rule_body(r"\.mv2-rail-toolbar")
    assert "flex-wrap: nowrap" in toolbar and "flex: 0 0 auto" in toolbar

    grp = _rule_body(r"\.mv2-rail-group")
    assert "flex: 0 0 auto" in grp and "min-width: 0" in grp

    prof_strip = _rule_body(r"\.mv2-prof-strip")
    assert "flex: 0 0 auto" in prof_strip and "box-shadow: none" in prof_strip

    # REC-264 WebKit flex collapse guards remain 100% intact
    item_body = _rule_body(r"\.mv2-rail-item,\s*\.mv2-rail-item\.ma-leaf")
    assert "flex: 0 0 auto;" in item_body and "overflow: visible;" in item_body
    title_body = _rule_body(r"\.mv2-rail-title,\s*\.mv2-rail-item\s+\.ma-leaf-title")
    assert "flex: 0 0 auto;" in title_body and "width: 100%;" in title_body


def test_rec272_jsdom_three_axes_kind_buckets_sort_heat_ranking_and_shared_rail(tmp_path: Path) -> None:
    """Verify all 3 grouping axes, 4 kind buckets, within-group sort toggle, heat ranking, profile strip, collapse persistence, shared rail, History cleanliness & narrow viewport."""
    wb_html = _render_workbench_html()
    now = now_ms()
    day = 86_400_000

    atlas_payload = {
        "user_profile": {
            "profile_key": "self",
            "static_traits": ["后端能力层优先", "本地优先与严格隐私边界"],
            "dynamic_focus": [
                {"project": "proj-alpha", "text": "交付 REC-272 记忆分组改版", "expires_at": now + 5 * day}
            ],
            "updated_at": now,
        },
        "project_profiles": {
            "proj-alpha": {"project": "proj-alpha", "display_name": "Alpha 核心项目", "summary": "核心引擎"},
        },
        "memories": [
            # --- About Me (global) memories spanning time buckets & heat levels ---
            {
                "id": "mem_g_today_fresh",
                "kind": "fact",
                "title": "今天新增的普通背景事实",
                "body": "今天刚写入但尚未被召回。",
                "project": None,
                "scope": "global",
                "privacy_tier": "shareable",
                "procedural": False,
                "usage_count": 0,
                "last_used_at": None,
                "evidence_count": 1,
                "created_at": now - 60_000,
                "updated_at": now - 60_000,
            },
            {
                "id": "mem_g_today_proc",
                "kind": "preference",
                "title": "今天更新的常驻偏好规则",
                "body": "已晋升为常驻规则且高频使用。",
                "project": None,
                "scope": "global",
                "privacy_tier": "shareable",
                "procedural": True,
                "usage_count": 6,
                "last_used_at": now - 120_000,
                "evidence_count": 3,
                "created_at": now - 2 * day,
                "updated_at": now - 300_000,
            },
            {
                "id": "mem_g_week_hot",
                "kind": "workflow",
                "title": "近7天高频工作流",
                "body": "近 7 天内高频被 AI 召回。",
                "project": None,
                "scope": "global",
                "privacy_tier": "shareable",
                "procedural": False,
                "usage_count": 5,
                "last_used_at": now - 1 * day,
                "evidence_count": 2,
                "created_at": now - 4 * day,
                "updated_at": now - 3 * day,
            },
            {
                "id": "mem_g_month_recalled",
                "kind": "manual",
                "title": "近30天被召回一次的备忘",
                "body": "近 30 天内用过 1 次。",
                "project": None,
                "scope": "global",
                "privacy_tier": "shareable",
                "procedural": False,
                "usage_count": 1,
                "last_used_at": now - 12 * day,
                "evidence_count": 1,
                "created_at": now - 16 * day,
                "updated_at": now - 15 * day,
            },
            {
                "id": "mem_g_older_proc",
                "kind": "procedure",
                "title": "更早的常驻核心原则",
                "body": "超过 30 天前写下的常驻原则，永不沉睡。",
                "project": None,
                "scope": "global",
                "privacy_tier": "shareable",
                "procedural": True,
                "usage_count": 11,
                "last_used_at": now - 2 * day,
                "evidence_count": 4,
                "created_at": now - 45 * day,
                "updated_at": now - 45 * day,
            },
            # --- Active Project (proj-alpha): ALL 9 underlying kinds + unknown fallback ---
            {
                "id": "mem_p_proc",
                "kind": "procedure",
                "title": "项目常驻原则条目",
                "body": "发布前运行完整守卫测试。",
                "project": "proj-alpha",
                "scope": "project",
                "privacy_tier": "shareable",
                "procedural": True,
                "usage_count": 2,
                "last_used_at": now - 3 * day,
                "evidence_count": 2,
                "created_at": now - 10 * day,
                "updated_at": now - 10 * day,
            },
            {
                "id": "mem_p_pref",
                "kind": "preference",
                "title": "项目偏好条目",
                "body": "偏好单行紧凑分组控件。",
                "project": "proj-alpha",
                "scope": "project",
                "privacy_tier": "shareable",
                "procedural": False,
                "usage_count": 4,
                "last_used_at": now - 2 * 3600_000,  # more recently used than mem_p_manual!
                "evidence_count": 1,
                "created_at": now - 3 * day,
                "updated_at": now - 3 * day,
            },
            {
                "id": "mem_p_manual",
                "kind": "manual",
                "title": "项目手动备忘条目",
                "body": "手动记录的发布规则。",
                "project": "proj-alpha",
                "scope": "project",
                "privacy_tier": "shareable",
                "procedural": False,
                "usage_count": 4,
                "last_used_at": now - 5 * day,  # older last_used_at than mem_p_pref, newer updated_at!
                "evidence_count": 0,
                "created_at": now - 1 * day,
                "updated_at": now - 1 * day,
            },
            {
                "id": "mem_p_workflow",
                "kind": "workflow",
                "title": "项目工作流条目",
                "body": "标准 Worktree 开发与提交流程。",
                "project": "proj-alpha",
                "scope": "project",
                "privacy_tier": "shareable",
                "procedural": False,
                "usage_count": 2,
                "last_used_at": now - 4 * day,
                "evidence_count": 2,
                "created_at": now - 4 * day,
                "updated_at": now - 4 * day,
            },
            {
                "id": "mem_p_commit",
                "kind": "commitment",
                "title": "项目承诺条目",
                "body": "本周内完成分组回归测试。",
                "project": "proj-alpha",
                "scope": "project",
                "privacy_tier": "shareable",
                "procedural": False,
                "usage_count": 0,
                "last_used_at": now - 2 * day,  # usage_count=0 but recent last_used_at -> 近期被召回!
                "evidence_count": 1,
                "created_at": now - 2 * day,
                "updated_at": now - 2 * day,
            },
            {
                "id": "mem_p_fact",
                "kind": "fact",
                "title": "项目事实条目",
                "body": "前端工作台使用模块化原生 JS。",
                "project": "proj-alpha",
                "scope": "project",
                "privacy_tier": "shareable",
                "procedural": False,
                "usage_count": 0,
                "last_used_at": None,
                "evidence_count": 1,
                "created_at": now - 5 * day,
                "updated_at": now - 5 * day,
            },
            {
                "id": "mem_p_person",
                "kind": "person",
                "title": "项目人物条目",
                "body": "协作伙伴负责设计系统评审。",
                "project": "proj-alpha",
                "scope": "project",
                "privacy_tier": "shareable",
                "procedural": False,
                "usage_count": 1,
                "last_used_at": now - 6 * day,
                "evidence_count": 1,
                "created_at": now - 6 * day,
                "updated_at": now - 6 * day,
            },
            {
                "id": "mem_p_epnote",
                "kind": "episode_note",
                "title": "项目情景要点条目",
                "body": "讨论确定采用 Plan B 单行方案。",
                "project": "proj-alpha",
                "scope": "project",
                "privacy_tier": "shareable",
                "procedural": False,
                "usage_count": 0,
                "last_used_at": None,
                "evidence_count": 1,
                "created_at": now - 20 * day,
                "updated_at": now - 20 * day,
            },
            {
                "id": "mem_p_unknown",
                "kind": "custom_misc",
                "title": "兜底未知类型条目",
                "body": "应自动归入事实与人物分组。",
                "project": "proj-alpha",
                "scope": "project",
                "privacy_tier": "shareable",
                "procedural": False,
                "usage_count": 0,
                "last_used_at": None,
                "evidence_count": 0,
                "created_at": now - 40 * day,
                "updated_at": now - 40 * day,
            },
            # --- Dormant item for History view ---
            {
                "id": "mem_hist_dormant",
                "kind": "fact",
                "title": "已沉睡的历史记录",
                "body": "45 天未用。",
                "project": "proj-alpha",
                "scope": "project",
                "privacy_tier": "shareable",
                "procedural": False,
                "usage_count": 0,
                "days_unused": 45,
                "is_dormant": True,
                "created_at": now - 45 * day,
                "updated_at": now - 45 * day,
            },
        ],
        "decisions": [
            {
                "id": "dec_p_arch",
                "topic": "项目重要决策条目",
                "statement": "坚持按时间/类型/AI热度三轴单行分组。",
                "project": "proj-alpha",
                "scope": "project",
                "status": "active",
                "privacy_tier": "shareable",
                "procedural": False,
                "usage_count": 7,
                "last_used_at": now - 1 * 3600_000,
                "evidence_count": 2,
                "valid_at": now - 12 * day,
                "created_at": now - 12 * day,
                "updated_at": now - 12 * day,
            }
        ],
        "summary": {"active_memories": 14, "active_decisions": 1},
    }

    script = r"""
const fs = require('fs');
const { JSDOM } = require('jsdom');
const data = JSON.parse(fs.readFileSync(process.argv[1], 'utf-8'));

const dom = new JSDOM(data.html, {
  url: 'http://127.0.0.1:8765/#memory',
  runScripts: 'dangerously',
  pretendToBeVisual: true,
  beforeParse(win) {
    win.__errs = [];
    win.__detailScrolls = 0;
    win.addEventListener('error', (e) => win.__errs.push(String(e.message || e.error || e)));
    win.addEventListener('unhandledrejection', (e) => win.__errs.push(String(e.reason || e)));
    win.matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {} });
    win.requestAnimationFrame = (fn) => setTimeout(fn, 0);
    win.cancelAnimationFrame = (id) => clearTimeout(id);
    win.navigator.clipboard = { writeText: async () => {} };
    win.HTMLElement.prototype.scrollIntoView = function () {
      if (this.classList && this.classList.contains('mv2-detail-wrap')) win.__detailScrolls += 1;
    };
    win.fetch = async (url) => {
      const u = String(url);
      const ok = (obj) => ({ ok: true, status: 200, json: async () => obj });
      if (u.startsWith('/api/memory/atlas')) return ok(data.atlas);
      if (u.startsWith('/api/memory/provenance/')) {
        return ok({ target_kind: 'memory', evidence_groups: [], shared_artifacts: [], supersession_chain: [] });
      }
      if (u.startsWith('/api/timeline/memory')) return ok({ items: [], summary: {} });
      if (u.startsWith('/api/channels/status')) return ok({ channels: [], im_sessions: [], doctors: {} });
      if (u.startsWith('/api/agents/status')) return ok({ clients: [], connected_count: 0, installed_count: 0 });
      if (u.startsWith('/api/plugins')) return ok({ plugins: [] });
      if (u.startsWith('/api/vault/status')) return ok({ initialized: true, unlocked: false, pending_requests: [], pending_requests_count: 0 });
      if (u.startsWith('/api/debug/overview')) return ok({ projects: [] });
      return ok({});
    };
  },
});

const tick = (ms = 60) => new Promise((r) => setTimeout(r, ms));

(async () => {
  const w = dom.window;
  const doc = w.document;
  await tick(240);

  const tab = doc.getElementById('tab-memory');
  const getGroupLabels = () => Array.from(tab.querySelectorAll('.mv2-rail-group-toggle .mv2-rail-head-l span:last-child')).map((el) => el.textContent.trim());
  const getGroupIds = (groupKey) => Array.from(tab.querySelectorAll(`.mv2-rail-group[data-group-key="${groupKey}"] .mv2-rail-item`)).map((el) => el.getAttribute('data-id'));

  // 1. _maAllItemsFromAtlas preserves procedural & usage_count ranking instead of flattening to updated_at DESC
  const allItems = w._maAllItemsFromAtlas(data.atlas);
  const rankTop4 = allItems.slice(0, 4).map((x) => x.id);
  const rankFieldsPreserved = allItems.every((x) => (
    typeof x.procedural === 'boolean'
    && typeof x.usage_count === 'number'
    && ('last_used_at' in x)
    && typeof x.updated_at === 'number'
    && typeof x.created_at === 'number'
    && typeof x.kind === 'string'
    && typeof x.evidence_count === 'number'
  ));

  // 2. About Me: compact collapsible profile strip collapsed by default, zero legacy .ma-profile-strip
  const noLegacyProfileStrip = !tab.querySelector('.ma-profile-strip');
  const profToggle = tab.querySelector('[data-ma-action="toggle-about-profile"]');
  const profCollapsedDefault = Boolean(profToggle && profToggle.getAttribute('aria-expanded') === 'false' && !tab.querySelector('.mv2-prof-strip-body'));
  profToggle.click();
  await tick(30);
  const profExpandedCount = tab.querySelectorAll('.mv2-prof-strip-body .mv2-prof-item').length;
  // Click a profile trait -> right sheet shows profile card
  tab.querySelector('.mv2-prof-strip-body [data-ma-action="select-profile-item"]')?.click();
  await tick(30);
  const profileSheetRendered = (tab.querySelector('.mv2-sheet')?.textContent || '').includes('后端能力层优先');
  // Collapse strip back
  tab.querySelector('[data-ma-action="toggle-about-profile"]')?.click();
  await tick(30);
  const profReCollapsed = !tab.querySelector('.mv2-prof-strip-body');

  // 3. Single-row rail toolbar & default Time grouping in About Me
  const toolbarCount = tab.querySelectorAll('.mv2-rail-toolbar').length;
  const segLabels = Array.from(tab.querySelectorAll('.mv2-rail-seg-btn')).map((b) => b.textContent.trim());
  const sortLabelInit = tab.querySelector('[data-ma-action="toggle-sort-by"]')?.textContent?.trim() || '';
  const aboutTimeGroups = getGroupLabels();
  const aboutTodayRecentOrder = getGroupIds('today');

  // Toggle within-group sort -> 组内：高频 (procedural DESC, usage_count DESC, updated_at DESC)
  tab.querySelector('[data-ma-action="toggle-sort-by"]')?.click();
  await tick(30);
  const sortLabelHeat = tab.querySelector('[data-ma-action="toggle-sort-by"]')?.textContent?.trim() || '';
  const aboutTodayHeatOrder = getGroupIds('today');
  const promotedRowEl = tab.querySelector('.mv2-rail-item[data-id="mem_g_today_proc"]');
  const promotedHasProcMarker = Boolean(promotedRowEl?.querySelector('.mv2-rail-proc')?.textContent?.includes('常驻原则'));
  const promotedUsageMeta = promotedRowEl?.querySelector('.mv2-rail-meta')?.textContent?.trim() || '';
  const unusedRowMeta = tab.querySelector('.mv2-rail-item[data-id="mem_g_today_fresh"] .mv2-rail-meta')?.textContent?.trim() || '';
  const procKindNoDupBadge = (() => {
    const row = tab.querySelector('.mv2-rail-item[data-id="mem_g_older_proc"]');
    if (!row) return false;
    return row.querySelector('.mv2-rail-kind')?.textContent?.trim() === '常驻原则' && !row.querySelector('.mv2-rail-proc');
  })();

  // Reset sort to recent before testing collapse persistence
  tab.querySelector('[data-ma-action="toggle-sort-by"]')?.click();
  await tick(30);

  // 4. Collapse state persistence across lens switches & axis switches
  const olderToggle = tab.querySelector('[data-ma-action="toggle-group"][data-bucket-id="about:time:older"]');
  olderToggle?.click();
  await tick(30);
  const olderCollapsedNow = Boolean(
    tab.querySelector('[data-ma-action="toggle-group"][data-bucket-id="about:time:older"]')?.getAttribute('aria-expanded') === 'false'
    && !tab.querySelector('.mv2-rail-group[data-group-bucket="about:time:older"] .mv2-rail-list')
  );

  // Switch to 活跃项目 -> shared toolbar & grouping axes!
  tab.querySelector('[data-ma-action="set-lens"][data-value="projects"]')?.click();
  await tick(80);
  const projToolbarCount = tab.querySelectorAll('.mv2-rail-toolbar').length;
  const projTimeGroups = getGroupLabels();

  // Switch to 按类型 (kind) -> collapse 9 underlying kinds + fallback into exactly 4 natural buckets!
  tab.querySelector('[data-ma-action="set-group-by"][data-value="kind"]')?.click();
  await tick(40);
  const projKindGroups = getGroupLabels();
  const kindBuckets = {
    principles: getGroupIds('principles'),
    decisions: getGroupIds('decisions'),
    workflows: getGroupIds('workflows'),
    facts: getGroupIds('facts'),
  };

  // Toggle within-group sort under kind -> principles should reorder by procedural DESC, usage_count DESC, updated_at DESC
  const principlesRecentOrder = getGroupIds('principles');
  tab.querySelector('[data-ma-action="toggle-sort-by"]')?.click();
  await tick(30);
  const principlesHeatOrder = getGroupIds('principles');

  // Switch to 按 AI 热度 (heat) -> 3 buckets, redundant sort toggle hidden, last_used_at DESC tie-break!
  tab.querySelector('[data-ma-action="set-group-by"][data-value="heat"]')?.click();
  await tick(40);
  const heatSortToggleVisible = Boolean(tab.querySelector('[data-ma-action="toggle-sort-by"]'));
  const projHeatGroups = getGroupLabels();
  const heatBuckets = {
    hot: getGroupIds('hot'),
    recalled: getGroupIds('recalled'),
    unused: getGroupIds('unused'),
  };
  const heatUnusedMeta = tab.querySelector('.mv2-rail-item[data-id="mem_p_fact"] .mv2-rail-meta')?.textContent?.trim() || '';
  const heatDecMeta = tab.querySelector('.mv2-rail-item[data-id="dec_p_arch"] .mv2-rail-meta')?.textContent?.trim() || '';

  // Switch back to 关于我 + 按时间 -> verify collapse state persisted!
  tab.querySelector('[data-ma-action="set-lens"][data-value="about"]')?.click();
  await tick(60);
  tab.querySelector('[data-ma-action="set-group-by"][data-value="time"]')?.click();
  await tick(40);
  const olderStillCollapsedAfterRoundtrip = Boolean(
    tab.querySelector('[data-ma-action="toggle-group"][data-bucket-id="about:time:older"]')?.getAttribute('aria-expanded') === 'false'
    && !tab.querySelector('.mv2-rail-group[data-group-bucket="about:time:older"] .mv2-rail-list')
  );

  // 5. History view stays clean (no multi-axis rail toolbar or profile strip)
  tab.querySelector('[data-ma-action="set-lens"][data-value="history"]')?.click();
  await tick(80);
  const historyClean = !tab.querySelector('.mv2-rail-toolbar') && !tab.querySelector('.mv2-prof-strip') && Boolean(tab.querySelector('.mv2-history-bar'));

  // 6. Narrow viewport <= 980px click in grouped rail still scrolls detail wrap cleanly
  tab.querySelector('[data-ma-action="set-lens"][data-value="projects"]')?.click();
  await tick(60);
  w.eval('STATE.maProvenanceCache = {}');
  Object.defineProperty(w, 'innerWidth', { value: 960, configurable: true });
  tab.querySelector('.mv2-rail-item[data-id="dec_p_arch"]')?.click();
  await tick(100);
  const narrowScrolled = w.__detailScrolls >= 1;

  console.log(JSON.stringify({
    errs: w.__errs,
    rankTop4,
    rankFieldsPreserved,
    noLegacyProfileStrip,
    profCollapsedDefault,
    profExpandedCount,
    profileSheetRendered,
    profReCollapsed,
    toolbarCount,
    segLabels,
    sortLabelInit,
    aboutTimeGroups,
    aboutTodayRecentOrder,
    sortLabelHeat,
    aboutTodayHeatOrder,
    promotedHasProcMarker,
    promotedUsageMeta,
    unusedRowMeta,
    procKindNoDupBadge,
    olderCollapsedNow,
    projToolbarCount,
    projTimeGroups,
    projKindGroups,
    kindBuckets,
    principlesRecentOrder,
    principlesHeatOrder,
    heatSortToggleVisible,
    projHeatGroups,
    heatBuckets,
    heatUnusedMeta,
    heatDecMeta,
    olderStillCollapsedAfterRoundtrip,
    historyClean,
    narrowScrolled,
  }));
  process.exit(0);
})().catch((e) => { console.error(e); process.exit(1); });
"""

    out = _run_jsdom(tmp_path, "rec272_axes", {"html": wb_html, "atlas": atlas_payload}, script)
    assert out["errs"] == [], f"Unexpected JSDOM errors: {out['errs']}"

    # 1. Backend procedural / usage_count ranking preserved in _maAllItemsFromAtlas
    assert out["rankFieldsPreserved"] is True
    assert out["rankTop4"] == ["mem_g_older_proc", "mem_g_today_proc", "mem_p_proc", "dec_p_arch"]

    # 2. Compact collapsible profile strip in About Me
    assert out["noLegacyProfileStrip"] is True
    assert out["profCollapsedDefault"] is True
    assert out["profExpandedCount"] == 3  # 2 traits + 1 focus
    assert out["profileSheetRendered"] is True
    assert out["profReCollapsed"] is True

    # 3. Single-row rail toolbar & time grouping + within-group sort toggle
    assert out["toolbarCount"] == 1
    assert out["segLabels"] == ["按时间", "按类型", "按 AI 热度"]
    assert out["sortLabelInit"] == "组内：最新"
    assert out["aboutTimeGroups"] == ["今天", "近 7 天", "近 30 天", "更早"]
    assert out["aboutTodayRecentOrder"] == ["mem_g_today_fresh", "mem_g_today_proc"]
    assert out["sortLabelHeat"] == "组内：高频"
    assert out["aboutTodayHeatOrder"] == ["mem_g_today_proc", "mem_g_today_fresh"]
    assert out["promotedHasProcMarker"] is True
    assert out["promotedUsageMeta"] == "用过 6 次"
    assert out["unusedRowMeta"] == "0 次"
    assert out["procKindNoDupBadge"] is True

    # 4. Collapse state persistence & shared rail in Active Projects
    assert out["olderCollapsedNow"] is True
    assert out["projToolbarCount"] == 1
    assert out["projTimeGroups"] == ["近 7 天", "近 30 天", "更早"]

    # 5. 4 natural kind buckets collapsing all 9 underlying kinds + fallback
    assert out["projKindGroups"] == ["原则与偏好", "重要决策", "工作流与承诺", "事实与人物"]
    assert set(out["kindBuckets"]["principles"]) == {"mem_p_proc", "mem_p_pref", "mem_p_manual"}
    assert out["kindBuckets"]["decisions"] == ["dec_p_arch"]
    assert set(out["kindBuckets"]["workflows"]) == {"mem_p_workflow", "mem_p_commit"}
    assert set(out["kindBuckets"]["facts"]) == {"mem_p_fact", "mem_p_person", "mem_p_epnote", "mem_p_unknown"}
    # Recent vs Heat sort within 原则与偏好
    assert out["principlesRecentOrder"] == ["mem_p_manual", "mem_p_pref", "mem_p_proc"]
    assert out["principlesHeatOrder"] == ["mem_p_proc", "mem_p_manual", "mem_p_pref"]

    # 6. Heat axis: 3 buckets, redundant sort toggle hidden, last_used_at DESC tie-break!
    assert out["heatSortToggleVisible"] is False
    assert out["projHeatGroups"] == ["高频生效", "近期被召回", "尚未被 AI 用到"]
    # In 高频生效: mem_p_proc (procedural=true) first, then dec_p_arch (usage=7), then mem_p_pref (usage=4, newer last_used_at) before mem_p_manual (usage=4, older last_used_at)!
    assert out["heatBuckets"]["hot"] == ["mem_p_proc", "dec_p_arch", "mem_p_pref", "mem_p_manual"]
    assert out["heatBuckets"]["recalled"] == ["mem_p_workflow", "mem_p_person", "mem_p_commit"]
    assert set(out["heatBuckets"]["unused"]) == {"mem_p_fact", "mem_p_epnote", "mem_p_unknown"}
    assert out["heatDecMeta"] == "用过 7 次"
    assert out["heatUnusedMeta"] == "0 次"

    # Collapse state persisted across lens + axis roundtrip
    assert out["olderStillCollapsedAfterRoundtrip"] is True

    # History clean & narrow viewport scroll intact
    assert out["historyClean"] is True
    assert out["narrowScrolled"] is True


def test_rec272_jsdom_batched_pagination_shared_across_about_and_projects(tmp_path: Path) -> None:
    """Both About Me and Active Projects enforce MA_GROUP_BATCH_SIZE (50) pagination inside grouped rails."""
    wb_html = _render_workbench_html()
    now = now_ms()

    memories = []
    for i in range(65):
        memories.append(
            {
                "id": f"mem_about_{i:03d}",
                "kind": "preference",
                "title": f"个人偏好条目 #{i}",
                "body": f"个人全局记忆正文 #{i}",
                "project": None,
                "scope": "global",
                "privacy_tier": "shareable",
                "procedural": False,
                "usage_count": 0,
                "evidence_count": 1,
                "created_at": now - i * 1000,
                "updated_at": now - i * 1000,
            }
        )
    for i in range(65):
        memories.append(
            {
                "id": f"mem_proj_{i:03d}",
                "kind": "fact",
                "title": f"项目事实条目 #{i}",
                "body": f"项目记忆正文 #{i}",
                "project": "proj-scale",
                "scope": "project",
                "privacy_tier": "shareable",
                "procedural": False,
                "usage_count": 0,
                "evidence_count": 1,
                "created_at": now - i * 1000,
                "updated_at": now - i * 1000,
            }
        )

    atlas_payload = {
        "user_profile": {"profile_key": "self", "static_traits": ["规模分页测试画像"], "dynamic_focus": []},
        "project_profiles": {"proj-scale": {"project": "proj-scale", "display_name": "Scale Project"}},
        "memories": memories,
        "decisions": [],
        "summary": {"active_memories": 130, "active_decisions": 0},
    }

    script = r"""
const fs = require('fs');
const { JSDOM } = require('jsdom');
const data = JSON.parse(fs.readFileSync(process.argv[1], 'utf-8'));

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
    win.fetch = async (url) => {
      const u = String(url);
      const ok = (obj) => ({ ok: true, status: 200, json: async () => obj });
      if (u.startsWith('/api/memory/atlas')) return ok(data.atlas);
      if (u.startsWith('/api/memory/provenance/')) return ok({ target_kind: 'memory', evidence_groups: [], shared_artifacts: [] });
      return ok({ items: [], channels: [], plugins: [], clients: [], projects: [], summary: {} });
    };
  },
});

const tick = (ms = 60) => new Promise((r) => setTimeout(r, ms));

(async () => {
  const w = dom.window;
  const doc = w.document;
  await tick(240);

  const tab = doc.getElementById('tab-memory');

  // About Me initial batch: 50 rendered, 显示更多 (剩余 15 条)
  const aboutInitialCount = tab.querySelectorAll('.mv2-rail-group .ma-leaf').length;
  const aboutMoreBtn = tab.querySelector('[data-ma-action="show-more-group"]');
  const aboutMoreText = aboutMoreBtn?.textContent?.trim() || '';
  aboutMoreBtn?.click();
  await tick(40);
  const aboutExpandedCount = tab.querySelectorAll('.mv2-rail-group .ma-leaf').length;
  const aboutMoreGone = !tab.querySelector('[data-ma-action="show-more-group"]');

  // Collapse the 65-item group -> 0 leaves, re-expand -> 65 leaves preserved
  tab.querySelector('[data-ma-action="toggle-group"]')?.click();
  await tick(30);
  const aboutCollapsedLeaves = tab.querySelectorAll('.mv2-rail-group .ma-leaf').length;
  tab.querySelector('[data-ma-action="toggle-group"]')?.click();
  await tick(30);
  const aboutReExpandedLeaves = tab.querySelectorAll('.mv2-rail-group .ma-leaf').length;

  // Switch to Active Projects -> exact same MA_GROUP_BATCH_SIZE (50) batching!
  tab.querySelector('[data-ma-action="set-lens"][data-value="projects"]')?.click();
  await tick(80);
  const projInitialCount = tab.querySelectorAll('.mv2-rail-group .ma-leaf').length;
  const projMoreBtn = tab.querySelector('[data-ma-action="show-more-group"]');
  const projMoreText = projMoreBtn?.textContent?.trim() || '';
  projMoreBtn?.click();
  await tick(40);
  const projExpandedCount = tab.querySelectorAll('.mv2-rail-group .ma-leaf').length;
  const projMoreGone = !tab.querySelector('[data-ma-action="show-more-group"]');

  console.log(JSON.stringify({
    errs: w.__errs,
    aboutInitialCount,
    aboutMoreText,
    aboutExpandedCount,
    aboutMoreGone,
    aboutCollapsedLeaves,
    aboutReExpandedLeaves,
    projInitialCount,
    projMoreText,
    projExpandedCount,
    projMoreGone,
  }));
  process.exit(0);
})().catch((e) => { console.error(e); process.exit(1); });
"""

    out = _run_jsdom(tmp_path, "rec272_batching", {"html": wb_html, "atlas": atlas_payload}, script)
    assert out["errs"] == [], f"Unexpected JSDOM errors: {out['errs']}"
    assert out["aboutInitialCount"] == 50
    assert "显示更多 (剩余 15 条)" in out["aboutMoreText"]
    assert out["aboutExpandedCount"] == 65
    assert out["aboutMoreGone"] is True
    assert out["aboutCollapsedLeaves"] == 0
    assert out["aboutReExpandedLeaves"] == 65
    assert out["projInitialCount"] == 50
    assert "显示更多 (剩余 15 条)" in out["projMoreText"]
    assert out["projExpandedCount"] == 65
    assert out["projMoreGone"] is True
