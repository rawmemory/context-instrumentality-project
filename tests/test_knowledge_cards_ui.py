"""Frontend pure-SVG diagram, hygiene, XSS & JSDOM interaction tests for Knowledge Tab (`REC-207` / `REC-209`)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from context_eval.workbench import (
    _ASSETS_DIR,
    _WORKBENCH_JS_MODULES,
    _render_workbench_html,
    create_workbench_app,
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


def test_knowledge_assets_syntax_zero_inline_handlers_and_zero_hex_colors(tmp_path: Path) -> None:
    assert "knowledge_diagram.js" in _WORKBENCH_JS_MODULES
    assert "knowledge.js" in _WORKBENCH_JS_MODULES

    diag_js = _ASSETS_DIR / "knowledge_diagram.js"
    kn_js = _ASSETS_DIR / "knowledge.js"
    css_file = _ASSETS_DIR / "workbench.css"

    assert diag_js.is_file() and kn_js.is_file()
    diag_src = diag_js.read_text(encoding="utf-8")
    kn_src = kn_js.read_text(encoding="utf-8")
    css_src = css_file.read_text(encoding="utf-8")

    inline_re = re.compile(r"\bon(?:click|change|input|keydown|keyup|submit)\s*=", re.IGNORECASE)
    assert inline_re.search(diag_src) is None, "knowledge_diagram.js must not contain inline event handlers"
    assert inline_re.search(kn_src) is None, "knowledge.js must not contain inline event handlers"

    hex_re = re.compile(r"#[0-9a-fA-F]{3,8}\b")
    assert hex_re.search(diag_src) is None, "knowledge_diagram.js must use semantic CSS tokens, zero hardcoded hex"
    assert hex_re.search(kn_src) is None, "knowledge.js must use semantic CSS tokens, zero hardcoded hex"

    # Extract newly appended Knowledge/Pillars CSS section and verify zero hex + balanced braces
    marker = "Three-Pillar Unified Memory Navigation & Knowledge Visual Workbench"
    idx = css_src.find(marker)
    assert idx != -1
    kn_css = css_src[idx:]
    assert hex_re.search(kn_css) is None, "Knowledge CSS rules must use semantic tokens only (zero hardcoded hex)"
    assert css_src.count("{") == css_src.count("}"), "Unbalanced CSS braces in workbench.css"

    node_bin = shutil.which("node")
    assert node_bin
    for mod in ("knowledge_diagram.js", "knowledge.js"):
        subprocess.run([node_bin, "--check", str(_ASSETS_DIR / mod)], check=True, timeout=10.0)

    # Verify assets are served cleanly by FastAPI
    hub_dir = tmp_path / "hub_kn_assets"
    HubStore(hub_dir)
    client = TestClient(create_workbench_app(hub_dir))
    assert client.get("/assets/knowledge_diagram.js").status_code == 200
    assert client.get("/assets/knowledge.js").status_code == 200


def test_knowledge_tab_3view_svg_checkbox_archive_ego_and_xss_jsdom(tmp_path: Path) -> None:
    node_bin = shutil.which("node")
    jsdom_dir = _find_jsdom_node_modules()
    assert node_bin and jsdom_dir is not None

    wb_html = _render_workbench_html()
    payload_path = tmp_path / "kn_ui_payload.json"
    payload_path.write_text(json.dumps({"html": wb_html}), encoding="utf-8")

    script = r"""
const fs = require('fs');
const { JSDOM } = require('jsdom');
const data = JSON.parse(fs.readFileSync(process.argv[1], 'utf-8'));

const xss = '<img src=x onerror="window.__xss=1">';
const card1 = {
  id: 'kc_1',
  title: '面向人的知识图卡设计 ' + xss,
  conclusion: '放弃重型无限白板，改为三视图纯 SVG 确定性图卡 ' + xss,
  project: 'alpha-core',
  primary_source: 'ai_chat',
  sources: ['ai_chat', 'voice', 'browser'],
  source_labels: ['AI 对话', '语音录音', '网页阅读'],
  status: 'draft',
  date: '2026-12-08',
  user_note: '',
  markdown_path: null,
  markdown_preview: '',
  synced_to_ai: false,
  branches: [
    { id: 'pain', label: '问题与触发', sub: '痛点' },
    { id: 'core', label: '核心结论与洞察', sub: '结论' },
    { id: 'extra', label: '过程发散', sub: '待滤' },
  ],
  kb_impact: { headline: '修订旧观点「多渠道自动入库实验」' },
  items: [
    { id: 'ki_1', branch_id: 'pain', role: '痛点', title: 'AI 一大坨拍脸上记不住重点 ' + xss, detail: '', state: 'accepted', default_selected: true, source_type: 'voice', source_label: '语音录音 · 01:12', evidence_ids: ['ev_1'], evidence_quote: '原话 ' + xss, user_note: '' },
    { id: 'ki_2', branch_id: 'core', role: '结论', title: '三支柱组织：关于我 · 知识 · 活跃项目', detail: '', state: 'accepted', default_selected: true, source_type: 'ai_chat', source_label: 'AI 对话 · #8', evidence_ids: ['ev_2'], evidence_quote: '三支柱原话', user_note: '' },
    { id: 'ki_3', branch_id: 'extra', role: '发散', title: '临时闲聊备选方案（默认不勾）', detail: '', state: 'pending', default_selected: false, source_type: 'ai_chat', source_label: 'AI 对话 · #5', evidence_ids: ['ev_3'], evidence_quote: '闲聊原话', user_note: '' },
  ],
  links: [
    {
      id: 'kl_1',
      peer_card_id: 'kc_old',
      peer_title: '多渠道自动入库实验 ' + xss,
      peer_conclusion: '以前全自动直接入库噪音偏多',
      peer_date: '2026-12-02',
      is_peer_older: true,
      strength: 'strong',
      relation: 'revises',
      relation_label: '修订旧观点',
      before_summary: '全自动直接写入容易混入废话',
      after_summary: '改为 20 分钟静默草稿 + 图上哒哒哒勾选',
      explanation: '同课题 alpha-core',
    },
    {
      id: 'kl_2',
      peer_card_id: 'kc_weak',
      peer_title: '单屏可视化快捷键评审台',
      peer_conclusion: '单屏图表秒审最降负担',
      peer_date: '2026-11-28',
      is_peer_older: true,
      strength: 'weak',
      relation: 'echoes',
      relation_label: '跨话题呼应',
      before_summary: '单屏可视化评审',
      after_summary: '图上直接点选去噪',
      explanation: '共同关注：可视化',
    },
  ],
};

const cardOld = {
  ...card1,
  id: 'kc_old',
  title: '多渠道自动入库实验',
  conclusion: '以前全自动直接入库噪音偏多',
  status: 'archived',
  date: '2026-12-02',
  items: [card1.items[0]],
  links: [],
};

const dom = new JSDOM(data.html, {
  url: 'http://127.0.0.1:8765/#today',
  runScripts: 'dangerously',
  pretendToBeVisual: true,
  beforeParse(win) {
    win.__errs = [];
    win.__xss = 0;
    win.__posts = [];
    win.localStorage.setItem('rawmemory_quickstart_dismissed_v1', '1');
    win.addEventListener('error', (e) => win.__errs.push(String(e.message || e.error || e)));
    win.addEventListener('unhandledrejection', (e) => win.__errs.push(String(e.reason || e)));
    win.matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {} });
    win.requestAnimationFrame = (fn) => setTimeout(fn, 0);
    win.cancelAnimationFrame = (id) => clearTimeout(id);
    win.navigator.clipboard = { writeText: async () => {} };
    win.fetch = async (url, init) => {
      const u = String(url);
      const method = (init && init.method) ? String(init.method).toUpperCase() : 'GET';
      const body = (init && init.body) ? JSON.parse(String(init.body)) : null;
      if (method === 'POST') win.__posts.push({ url: u, body });
      const ok = (obj) => ({ ok: true, status: 200, json: async () => obj });

      if (u.startsWith('/api/v1/knowledge/status')) {
        return ok({ draft_count: card1.status === 'draft' ? 1 : 0, archived_count: card1.status === 'archived' ? 2 : 1, strong_links_count: 1, weak_links_count: 1, config: { idle_minutes: 20, nightly_hour: 23, nightly_minute: 30, git_auto_commit: true, runner_mode: 'auto' } });
      }
      if (u.startsWith('/api/v1/knowledge/search')) {
        return ok({
          total: 2,
          draft_count: card1.status === 'draft' ? 1 : 0,
          archived_count: card1.status === 'archived' ? 2 : 1,
          items: [
            { id: card1.id, title: card1.title, conclusion: card1.conclusion, project: card1.project, source_labels: card1.source_labels, status: card1.status, date: card1.date, strong_count: 1, weak_count: 1 },
            { id: cardOld.id, title: cardOld.title, conclusion: cardOld.conclusion, project: cardOld.project, source_labels: ['AI 对话'], status: 'archived', date: cardOld.date, strong_count: 1, weak_count: 0 },
          ],
        });
      }
      if (u.startsWith('/api/v1/knowledge/cards/kc_1/items')) {
        if (body && body.item_states) {
          Object.entries(body.item_states).forEach(([iid, st]) => {
            const it = card1.items.find((x) => x.id === iid);
            if (it) it.state = st;
          });
        }
        return ok({ ok: true, card: card1 });
      }
      if (u.startsWith('/api/v1/knowledge/cards/kc_1/archive')) {
        card1.status = 'archived';
        card1.markdown_path = '2026/12/2026-12-08-knowledge-kc_1.md';
        card1.markdown_preview = '# ' + card1.title + '\n\n' + card1.conclusion;
        card1.items.forEach((it) => { if (it.state !== 'accepted') it.state = 'dismissed'; });
        return ok({ ok: true, card: card1, markdown: { written: true, git_committed: true } });
      }
      if (u.startsWith('/api/v1/knowledge/cards/kc_1/evidence/')) {
        return ok({ card_id: 'kc_1', item_id: 'ki_1', item_title: card1.items[0].title, source_label: '语音录音 · 01:12', evidence_quote: '原话 ' + xss, records: [{ raw_id: 'ev_1', source: 'voice', source_label: '语音录音', actor: 'self', date: '2026-12-08', time: '01:12', body_text: '完整录音转写内容 ' + xss }] });
      }
      if (u.startsWith('/api/v1/knowledge/cards/kc_1/ego')) {
        return ok({ center: card1, strong: [card1.links[0]], weak: [card1.links[1]], total_nodes: 3 });
      }
      if (u.startsWith('/api/v1/knowledge/cards/kc_old/ego')) {
        return ok({ center: cardOld, strong: [], weak: [], total_nodes: 1 });
      }
      if (u.startsWith('/api/v1/knowledge/cards/kc_old')) return ok({ card: cardOld });
      if (u.startsWith('/api/v1/knowledge/cards/kc_1')) return ok({ card: card1 });
      if (u.startsWith('/api/v1/today/pulse')) return ok({ recall: {}, rhythm: { days: [] }, echoes: [] });
      if (u.startsWith('/api/v1/feed/memory-diffs')) return ok({ batches: [] });
      if (u.startsWith('/api/v1/dream/')) return ok({ config: {}, runs: [], summary: {} });
      if (u.startsWith('/api/memory/atlas')) return ok({ memories: [], decisions: [], summary: {}, user_profile: {}, project_profiles: {} });
      return ok({});
    };
  },
});

async function run() {
  const w = dom.window;
  const doc = w.document;
  await new Promise((r) => setTimeout(r, 220));

  // 1. Plan A+ Today page omits redundant 3-pillar bar -> clicking sidebar '知识' jumps to Knowledge tab
  const todayPillars = Array.from(doc.querySelectorAll('#tab-today .rm-pillar-btn .rm-pillar-title')).map((e) => e.textContent.trim());
  doc.querySelector('#sidebarNav [data-sb-tab="knowledge"]')?.click() || w.switchTab('knowledge');
  await new Promise((r) => setTimeout(r, 150));

  const tab = doc.getElementById('tab-knowledge');
  const onKnowledgeTab = w.eval('STATE').tab === 'knowledge' && !tab.classList.contains('hidden');

  // 2. View 1: Pure-SVG Mind Tree renders Cubic Bézier curves + 3 items in draft
  const mindSvg = tab.querySelector('svg[data-kn-svg="mindtree"]');
  const bezierCount = mindSvg ? mindSvg.querySelectorAll('path').length : 0;
  const nodesBefore = tab.querySelectorAll('[data-kn-action="click-node"]').length;

  const clickEl = (el) => {
    if (!el) return;
    if (typeof el.click === 'function') el.click();
    else el.dispatchEvent(new w.MouseEvent('click', { bubbles: true, cancelable: true }));
  };

  // Collapse a branch inside SVG -> node count drops
  clickEl(tab.querySelector('[data-kn-action="toggle-branch"][data-branch-id="extra"]'));
  const nodesAfterCollapse = tab.querySelectorAll('[data-kn-action="click-node"]').length;
  // Re-expand branch
  clickEl(tab.querySelector('[data-kn-action="toggle-branch"][data-branch-id="extra"]'));

  // Click node ki_1 body -> opens floating evidence drawer cleanly without toggling checkbox
  clickEl(tab.querySelector('[data-kn-action="click-node"][data-item-id="ki_1"]'));
  await new Promise((r) => setTimeout(r, 80));
  const evidenceVisible = tab.textContent.includes('完整录音转写内容');
  const drawerInsideCanvas = Boolean(tab.querySelector('.kn-canvas-stage .kn-inspector.is-drawer'));
  const clickNodeDidNotToggle = w.__posts.filter((p) => p.url.includes('/api/v1/knowledge/cards/kc_1/items')).length === 0;

  // Click checkbox ki_1 -> toggles state via POST /items (twice to return to accepted), then archive card!
  clickEl(tab.querySelector('[data-kn-action="toggle-item"][data-item-id="ki_1"]'));
  await new Promise((r) => setTimeout(r, 50));
  const itemPost = w.__posts.find((p) => p.url.includes('/api/v1/knowledge/cards/kc_1/items'));
  clickEl(tab.querySelector('[data-kn-action="toggle-item"][data-item-id="ki_1"]'));
  await new Promise((r) => setTimeout(r, 50));
  clickEl(tab.querySelector('[data-kn-action="archive-card"]'));
  await new Promise((r) => setTimeout(r, 140));

  const archivePost = w.__posts.find((p) => p.url.includes('/api/v1/knowledge/cards/kc_1/archive'));
  const nodesAfterArchive = tab.querySelectorAll('[data-kn-action="click-node"]').length;
  const mdPreviewVisible = tab.textContent.includes('2026-12-08-knowledge-kc_1.md');

  // 3. View 2: Causal Infographic SVG
  clickEl(tab.querySelector('[data-kn-action="set-diagram"][data-diagram="infographic"]'));
  const hasInfographicSvg = Boolean(tab.querySelector('svg[data-kn-svg="infographic"]'));

  // 4. View 3: Bounded 1-Hop Ego SVG -> click strong link -> side-by-side evolution diff -> jump center
  clickEl(tab.querySelector('[data-kn-action="set-diagram"][data-diagram="ego"]'));
  await new Promise((r) => setTimeout(r, 120));
  const hasEgoSvg = Boolean(tab.querySelector('svg[data-kn-svg="ego"]'));
  clickEl(tab.querySelector('[data-kn-action="click-link"][data-peer-id="kc_old"]'));
  const hasEvolutionCompare = tab.textContent.includes('当时观点') && tab.textContent.includes('演进后结论');
  clickEl(tab.querySelector('[data-kn-action="jump-peer-ego"][data-peer-id="kc_old"]'));
  await new Promise((r) => setTimeout(r, 120));
  const recenteredToOld = w.eval('KN_STATE').selectedCardId === 'kc_old';

  // 5. SVG token serialization helper returns valid XML & ASCII word-boundary wrapping preserves words/numbers
  const serialized = w.RawKnowledgeDiagram.serializeResolvedSvg(tab.querySelector('#knSvgViewport svg'));
  const exportXmlOk = Boolean(serialized && serialized.xml.startsWith('<svg'));
  const wrappedMixed = w.RawKnowledgeDiagram._wrapText('27 条问题里 70% (19/27) 集中在 Memory v2 architecture 模块', 22, 4);
  const wrapKeepsAsciiWordsIntact =
    wrappedMixed.some((ln) => ln.includes('(19/27)')) &&
    wrappedMixed.some((ln) => ln.includes('Memory')) &&
    wrappedMixed.some((ln) => ln.includes('architecture')) &&
    !wrappedMixed.some((ln) => ln.endsWith('Mem') || ln.endsWith('19/2'));

  // 6. Knowledge omits redundant 3-pillar bar and sidebar returns cleanly to Memory Atlas
  const hasRedundantPillarJump = Boolean(tab.querySelector('[data-pillar-jump="about"]'));
  doc.querySelector('#sidebarNav [data-sb-tab="memory"]')?.click() || w.switchTab('memory');
  const backToMemoryAbout = !hasRedundantPillarJump && w.eval('STATE').tab === 'memory';

  console.log(JSON.stringify({
    errs: w.__errs,
    xss: w.__xss,
    todayPillars,
    onKnowledgeTab,
    bezierCount,
    nodesBefore,
    nodesAfterCollapse,
    hasItemPost: Boolean(itemPost),
    evidenceVisible,
    drawerInsideCanvas,
    clickNodeDidNotToggle,
    hasArchivePost: Boolean(archivePost),
    nodesAfterArchive,
    mdPreviewVisible,
    hasInfographicSvg,
    hasEgoSvg,
    hasEvolutionCompare,
    recenteredToOld,
    exportXmlOk,
    wrapKeepsAsciiWordsIntact,
    backToMemoryAbout,
  }));
  process.exit(0);
}

run().catch((err) => { console.error(err); process.exit(1); });
"""
    env = dict(os.environ)
    env["NODE_PATH"] = str(jsdom_dir)
    proc = subprocess.run(
        [node_bin, "-e", script, str(payload_path)],
        capture_output=True,
        text=True,
        env=env,
        timeout=30.0,
    )
    assert proc.returncode == 0, f"JSDOM failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    out = json.loads([ln for ln in proc.stdout.strip().splitlines() if ln.strip()][-1])

    assert out["errs"] == []
    assert out["xss"] == 0
    assert out["todayPillars"] == [], "Plan A+ Today page must omit redundant 3-pillar tabs"
    assert out["onKnowledgeTab"] is True
    assert out["bezierCount"] >= 4
    assert out["nodesBefore"] == 3
    assert out["nodesAfterCollapse"] == 2
    assert out["hasItemPost"] is True
    assert out["evidenceVisible"] is True
    assert out["drawerInsideCanvas"] is True
    assert out["clickNodeDidNotToggle"] is True
    assert out["hasArchivePost"] is True
    assert out["nodesAfterArchive"] == 2, "Dismissed item must vanish from archived final SVG"
    assert out["mdPreviewVisible"] is True
    assert out["hasInfographicSvg"] is True
    assert out["hasEgoSvg"] is True
    assert out["hasEvolutionCompare"] is True
    assert out["recenteredToOld"] is True
    assert out["exportXmlOk"] is True
    assert out["wrapKeepsAsciiWordsIntact"] is True
    assert out["backToMemoryAbout"] is True
