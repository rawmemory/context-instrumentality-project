"""Comprehensive tests for REC-280: Knowledge + Obsidian Unification & Read-Only Lightweight Markdown Reader."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from context_eval.workbench import _render_workbench_html, create_workbench_app
from context_hub.knowledge_vault import (
    SELF_MAINTAINED_WIKI_FILES,
    KnowledgeVaultManager,
    is_excluded_self_maintained_path,
)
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
            candidates.append((_REPO_ROOT / common).resolve().parent / "extensions" / "browser" / "node_modules")
    except Exception:
        pass
    for cand in candidates:
        if (cand / "jsdom").exists():
            return cand
    raise RuntimeError(f"jsdom not found in {candidates}")


def _run_jsdom(tmp_path: Path, name: str, script: str) -> dict[str, Any]:
    node_bin = shutil.which("node")
    assert node_bin, "node is required for JSDOM tests"
    nm = _find_jsdom_node_modules()
    payload_path = tmp_path / f"{name}_payload.json"
    payload_path.write_text(
        json.dumps({"html": _render_workbench_html(modular=False)}),
        encoding="utf-8",
    )
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin:/opt/homebrew/bin", "NODE_PATH": str(nm)}
    proc = subprocess.run(
        [node_bin, "-e", script, str(payload_path)],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    assert proc.returncode == 0, f"JSDOM failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    return json.loads(lines[-1])


def test_rec280_full_markdown_api_caps_and_path_traversal_guards(tmp_path: Path) -> None:
    """Verify GET /api/v1/knowledge/vault/page supports on-demand full body (`full=1`), metadata, safety caps, and traversal rejection."""
    hub_dir = tmp_path / "hub"
    HubStore(hub_dir)
    vault_dir = tmp_path / "vault"
    (vault_dir / "wiki" / "concepts").mkdir(parents=True)
    outside = tmp_path / "secret.md"
    outside.write_text("# Secret\nDo not leak\n", encoding="utf-8")

    # Long note (> 4000 chars, < 200000 chars)
    long_tail = "FINAL_SENTINEL_MARKER_98765"
    long_body = (
        "---\ntitle: Long Architecture Spec\ntags: [arch, memory]\n---\n\n"
        "# Long Architecture Spec\n\n"
        + ("Paragraph about local-first memory indexing and [[wiki/concepts/linked-target|Target Node]].\n\n" * 80)
        + f"\n## Conclusion\n\n{long_tail}\n"
    )
    assert len(long_body) > 5000
    (vault_dir / "wiki" / "concepts" / "long-spec.md").write_text(long_body, encoding="utf-8")

    # Huge note (> 200000 chars) to verify safety cap metadata
    huge_body = "# Huge Log\n\n" + ("A" * 210_000)
    (vault_dir / "wiki" / "concepts" / "huge-spec.md").write_text(huge_body, encoding="utf-8")

    client = TestClient(create_workbench_app(hub_dir))
    r_cfg = client.post("/api/v1/knowledge/vault/config", json={"vault_path": str(vault_dir)})
    assert r_cfg.status_code == 200

    # Default (full=0): truncated at 4000 chars with accurate metadata
    r_preview = client.get("/api/v1/knowledge/vault/page", params={"path": "wiki/concepts/long-spec.md"})
    assert r_preview.status_code == 200
    prev = r_preview.json()
    assert prev["full_loaded"] is False
    assert prev["truncated"] is True
    assert prev["total_chars"] == len(long_body)
    assert len(prev["markdown"]) == 4000
    assert long_tail not in prev["markdown"]
    assert prev["read_only"] is True
    assert prev["obsidian_uri"].startswith("obsidian://open?path=")

    # On-demand full=1: removes 4000-char cap cleanly
    r_full = client.get("/api/v1/knowledge/vault/page", params={"path": "wiki/concepts/long-spec.md", "full": "1"})
    assert r_full.status_code == 200
    full = r_full.json()
    assert full["full_loaded"] is True
    assert full["truncated"] is False
    assert full["total_chars"] == len(long_body)
    assert long_tail in full["markdown"]
    assert full["read_only"] is True

    # Huge file still honors sensible 200k safety cap and flags truncated=True
    r_huge = client.get("/api/v1/knowledge/vault/page", params={"path": "wiki/concepts/huge-spec.md", "full": "1"})
    assert r_huge.status_code == 200
    huge = r_huge.json()
    assert huge["full_loaded"] is True
    assert huge["truncated"] is True
    assert huge["max_chars"] == 200_000
    assert len(huge["markdown"]) == 200_000
    assert huge["total_chars"] == len(huge_body)

    # Path traversal rejected with 400 on primary & attached namespaces
    assert client.get("/api/v1/knowledge/vault/page", params={"path": "../secret.md", "full": "1"}).status_code == 400
    assert client.get("/api/v1/knowledge/vault/page", params={"path": "@ext/ext-0/../../secret.md", "full": "1"}).status_code == 400
    assert client.get("/api/v1/knowledge/vault/page", params={"path": "@ext/unknown/a.md", "full": "1"}).status_code == 400


def test_rec280_single_vault_dedup_anti_loop_and_dual_vault_daily_filtering(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify single-vault dedup + anti-loop exclusion (`wiki/_index.md`/`_summaries.md`/`log.md`) and dual-vault daily note filtering."""
    for self_file in SELF_MAINTAINED_WIKI_FILES:
        assert is_excluded_self_maintained_path(self_file) is True
    assert is_excluded_self_maintained_path("wiki/concepts/real-page.md") is False

    hub_dir = tmp_path / "hub_vault_modes"
    HubStore(hub_dir)

    # Primary Knowledge Vault (with wiki structure + daily notes + self-maintained files)
    primary = tmp_path / "PrimaryVault"
    (primary / "wiki" / "concepts").mkdir(parents=True)
    (primary / "wiki" / "maps").mkdir(parents=True)
    (primary / "Daily").mkdir(parents=True)
    (primary / "Notes").mkdir(parents=True)

    (primary / "wiki" / "_index.md").write_text("# Index\n- [[memory-engine]]\n", encoding="utf-8")
    (primary / "wiki" / "_summaries.md").write_text("# Summaries\n", encoding="utf-8")
    (primary / "wiki" / "log.md").write_text("## [2026-12-15] compile | Initial\n", encoding="utf-8")
    (primary / "wiki" / "concepts" / "memory-engine.md").write_text(
        "# Memory Engine\n\nCore architecture linked to [[retrieval-map]].\n",
        encoding="utf-8",
    )
    (primary / "wiki" / "maps" / "retrieval-map.md").write_text(
        "# Retrieval Map\n\nIndex map for [[memory-engine]].\n",
        encoding="utf-8",
    )
    (primary / "Daily" / "2026-12-15.md").write_text(
        "# 2026-12-15 Daily Log\n\nStandup notes and quick scratchpad.\n",
        encoding="utf-8",
    )
    (primary / "Notes" / "2026-12-14.md").write_text(
        "# 2026-12-14 Journal\n\nAnother dated daily note.\n",
        encoding="utf-8",
    )

    # Separate External Read-Only Obsidian Vault for dual-vault testing
    ext_vault = tmp_path / "ExternalObsidian"
    (ext_vault / "Reading").mkdir(parents=True)
    (ext_vault / "Journal").mkdir(parents=True)
    (ext_vault / "wiki").mkdir(parents=True)
    (ext_vault / "wiki" / "_index.md").write_text("# External Index\n", encoding="utf-8")
    (ext_vault / "Reading" / "distributed-systems.md").write_text(
        "# Distributed Systems Notes\n\nConsensus notes and [[memory-engine]] cross-ref.\n",
        encoding="utf-8",
    )
    (ext_vault / "Journal" / "2026-12-12.md").write_text(
        "# Friday Reflection\n\nQuiet day.\n",
        encoding="utf-8",
    )

    client = TestClient(create_workbench_app(hub_dir))

    # 1. Single-vault unified mode: passing primary path ALSO in extra_note_paths MUST auto-deduplicate cleanly
    r_uni = client.post(
        "/api/v1/knowledge/vault/config",
        json={"vault_path": str(primary), "extra_note_paths": [str(primary), str(primary / "Notes")]},
    )
    assert r_uni.status_code == 200
    ov_uni = client.get("/api/v1/knowledge/vault/overview").json()
    assert ov_uni["vault_mode"] == "unified"
    assert len(ov_uni["mounted_vaults"]) == 1
    assert len(ov_uni["deduplicated_paths"]) >= 1

    # Star graph (`pages`) contains ONLY structured/non-daily pages (NO daily notes, NO self-maintained files!)
    page_rels = {p["rel_path"] for p in ov_uni["pages"]}
    assert page_rels == {"wiki/concepts/memory-engine.md", "wiki/maps/retrieval-map.md"}
    assert ov_uni["counts"]["structured_total"] == 2
    assert ov_uni["counts"]["daily_notes_count"] == 2

    # Local notes list contains structured pages + daily notes, ZERO duplicates, ZERO self-maintained files
    note_rels = [n["rel_path"] for n in ov_uni["local_notes"]]
    assert len(note_rels) == len(set(note_rels))
    assert "Daily/2026-12-15.md" in note_rels
    assert "Notes/2026-12-14.md" in note_rels
    for self_file in SELF_MAINTAINED_WIKI_FILES:
        assert self_file not in page_rels
        assert self_file not in note_rels

    # 2. Dual-vault mode: mount ExternalObsidian alongside PrimaryVault
    r_dual = client.post(
        "/api/v1/knowledge/vault/config",
        json={"vault_path": str(primary), "extra_note_paths": [str(primary), str(ext_vault)]},
    )
    assert r_dual.status_code == 200
    ov_dual = client.get("/api/v1/knowledge/vault/overview").json()
    assert ov_dual["vault_mode"] == "dual"
    assert len(ov_dual["mounted_vaults"]) == 2
    assert ov_dual["mounted_vaults"][1]["read_only"] is True
    assert str(primary.resolve()) in ov_dual["deduplicated_paths"]

    # Star graph stays clean (still 2 structured wiki nodes; external/daily notes do NOT explode the graph)
    assert {p["rel_path"] for p in ov_dual["pages"]} == {
        "wiki/concepts/memory-engine.md",
        "wiki/maps/retrieval-map.md",
    }

    # Attached read-only vault notes appear in local_notes & folders, excluding external wiki/_index.md
    dual_note_rels = {n["rel_path"] for n in ov_dual["local_notes"]}
    assert "@ext/ext-0/Reading/distributed-systems.md" in dual_note_rels
    assert "@ext/ext-0/Journal/2026-12-12.md" in dual_note_rels
    assert "@ext/ext-0/wiki/_index.md" not in dual_note_rels

    # Full Markdown read & safe open on attached read-only vault note
    r_ext_page = client.get(
        "/api/v1/knowledge/vault/page",
        params={"path": "@ext/ext-0/Reading/distributed-systems.md", "full": "1"},
    )
    assert r_ext_page.status_code == 200
    ext_pg = r_ext_page.json()
    assert ext_pg["is_external_vault"] is True
    assert ext_pg["read_only"] is True
    assert "Consensus notes" in ext_pg["markdown"]

    launched: list[list[str]] = []
    monkeypatch.setattr("context_hub.knowledge_vault.subprocess.Popen", lambda cmd, **kw: launched.append(list(cmd)))
    r_open = client.post(
        "/api/v1/knowledge/vault/open",
        json={"rel_path": "@ext/ext-0/Reading/distributed-systems.md", "mode": "default"},
    )
    assert r_open.status_code == 200
    assert r_open.json()["rel_path"] == "@ext/ext-0/Reading/distributed-systems.md"
    assert str((ext_vault / "Reading" / "distributed-systems.md").resolve()) in r_open.json()["path"]
    assert KnowledgeVaultManager(hub_dir).get_config()["extra_note_paths"] == [str(primary.resolve()), str(ext_vault.resolve())]


def test_rec280_markdown_reader_xss_wikilinks_sidebar_and_bridge_jsdom(tmp_path: Path) -> None:
    """Verify frontmatter stripping, GFM tables, XSS-safe [[wiki-links]], read-only reader, hidden Obsidian channel & bridge CTA."""
    script = r"""
const fs = require('fs');
const { JSDOM } = require('jsdom');
const payload = JSON.parse(fs.readFileSync(process.argv[1], 'utf-8'));

const openCalls = [];
const pageCalls = [];

const OVERVIEW = {
  configured: true,
  vault_mode: 'dual',
  mounted_vaults: [
    { id: 'primary', name: 'MyWiki', path: '/tmp/MyWiki', role: 'primary', read_only: false },
    { id: 'ext-0', name: 'PersonalObsidian', path: '/tmp/PersonalObsidian', role: 'attached_notes', read_only: true },
  ],
  deduplicated_paths: [],
  config: { vault_path: '/tmp/MyWiki', extra_note_paths: ['/tmp/PersonalObsidian'], trigger_mode: 'manual', open_mode: 'obsidian', mcp_recall_enabled: true },
  context_config: {},
  storage: { name: 'MyWiki', path: '/tmp/MyWiki' },
  counts: { concepts: 2, maps: 0, connections: 0, total: 2, structured_total: 2, local_notes_total: 4, daily_notes_count: 1 },
  pages: [
    {
      rel_path: 'wiki/concepts/alpha-note.md',
      title: 'Alpha Concept',
      slug: 'alpha-note',
      category: 'concept',
      category_label: '概念',
      summary: 'Alpha concept summary.',
      bullets: ['Key bullet one', 'Key bullet two'],
      links: ['beta-note'],
      updated_date: '2026-12-15',
      mtime_ms: 1765800000000,
      degree: 1,
    },
    {
      rel_path: 'wiki/concepts/beta-note.md',
      title: 'Beta Target',
      slug: 'beta-note',
      category: 'concept',
      category_label: '概念',
      summary: 'Beta target summary.',
      bullets: ['Beta bullet'],
      links: ['alpha-note'],
      updated_date: '2026-12-15',
      mtime_ms: 1765700000000,
      degree: 1,
    },
  ],
  local_notes: [
    {
      rel_path: 'wiki/concepts/alpha-note.md',
      display_path: 'wiki/concepts/alpha-note.md',
      folder: 'wiki/concepts',
      title: 'Alpha Concept',
      slug: 'alpha-note',
      category: 'concept',
      summary: 'Alpha concept summary.',
      bullets: ['Key bullet one'],
      links: ['beta-note'],
      updated_date: '2026-12-15',
      source_vault_id: 'primary',
      source_vault_name: 'MyWiki',
      is_structured_wiki: true,
      is_daily_note: false,
      read_only: true,
    },
    {
      rel_path: 'Daily/2026-12-15.md',
      display_path: 'Daily/2026-12-15.md',
      folder: 'Daily',
      title: '2026-12-15 Daily Log',
      slug: '2026-12-15',
      category: 'daily',
      summary: 'Daily journal entry.',
      bullets: [],
      links: [],
      updated_date: '2026-12-15',
      source_vault_id: 'primary',
      source_vault_name: 'MyWiki',
      is_structured_wiki: false,
      is_daily_note: true,
      read_only: true,
    },
    {
      rel_path: '@ext/ext-0/Reading/book.md',
      display_path: 'Reading/book.md',
      folder: '[PersonalObsidian]/Reading',
      title: 'Book Notes',
      slug: 'book',
      category: 'note',
      summary: 'External read-only Obsidian note.',
      bullets: [],
      links: [],
      updated_date: '2026-12-14',
      source_vault_id: 'ext-0',
      source_vault_name: 'PersonalObsidian',
      is_structured_wiki: false,
      is_daily_note: false,
      read_only: true,
    },
  ],
  folders: [
    { folder: 'wiki/concepts', count: 1, source_vault_id: 'primary', source_vault_name: 'MyWiki', has_daily: false },
    { folder: 'Daily', count: 1, source_vault_id: 'primary', source_vault_name: 'MyWiki', has_daily: true },
    { folder: '[PersonalObsidian]/Reading', count: 1, source_vault_id: 'ext-0', source_vault_name: 'PersonalObsidian', has_daily: false },
  ],
  graph: { edges: [[0, 1]] },
  logs: [],
  pending_vault_total: 0,
  pending_vault_files: [],
  raw_candidates: [],
  trigger_runs: [],
};

const ALPHA_MD = [
  '---',
  'title: Alpha Concept',
  'secret_frontmatter_key: SHOULD_BE_STRIPPED',
  '---',
  '# Alpha Heading',
  '',
  'Cross link to [[beta-note|Jump To Beta]] and plain [[beta-note]].',
  'Dangerous inputs: <script>window.__xss=1</script> <img src=x onerror="window.__xss=2"> [bad](javascript:alert(1)) [[javascript:alert(3)]]',
  '',
  '| ColA | ColB |',
  '| --- | --- |',
  '| V1 | V2 |',
  '',
  '```python',
  'print("read-only")',
  '```',
  '',
  '- [x] Completed item',
].join('\n');

const BETA_MD = '---\ntitle: Beta Target\n---\n# Beta Body\n\nArrived at Beta Target safely.';

const dom = new JSDOM(payload.html, {
  url: 'http://127.0.0.1:8765/#channels/notes.obsidian',
  runScripts: 'dangerously',
  pretendToBeVisual: true,
  beforeParse(win) {
    win.__errs = [];
    win.__xss = 0;
    win.addEventListener('error', (e) => win.__errs.push(String(e.message || e.error || e)));
    win.matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {} });
    win.requestAnimationFrame = (fn) => setTimeout(fn, 0);
    win.cancelAnimationFrame = (id) => clearTimeout(id);
    win.HTMLCanvasElement.prototype.getContext = () => ({
      setTransform() {}, clearRect() {}, beginPath() {}, moveTo() {}, lineTo() {},
      stroke() {}, arc() {}, fill() {}, fillText() {}, measureText: () => ({ width: 40 }),
      save() {}, restore() {},
    });
    win.fetch = async (url, init) => {
      const u = String(url);
      const ok = (obj) => ({ ok: true, status: 200, json: async () => obj });
      if (u.startsWith('/api/channels/status')) {
        return ok({
          channels: [
            { source: 'browser', product_name: '浏览器', category: 'active', is_plugin: false, counts: { total: 5 } },
            { source: 'notes.obsidian', product_name: 'Obsidian / 本地 Markdown 知识库', category: 'builtin_official', unified_into: 'knowledge', is_plugin: false, counts: { total: 42, shareable: 40, local_only: 2 } },
            { source: 'calendar.local', product_name: 'Apple 日历与提醒事项', category: 'builtin_official', is_plugin: false, counts: { total: 3 } },
          ],
          builtin_modules: [
            { source: 'notes.obsidian', enabled: true, unified_into: 'knowledge', counts: { total: 42, shareable: 40, local_only: 2 } },
          ],
          doctors: {},
        });
      }
      if (u.startsWith('/api/v1/knowledge/status')) {
        return ok({ vault: { configured: true, page_count: 2 }, config: {} });
      }
      if (u.startsWith('/api/v1/knowledge/vault/overview')) {
        return ok(OVERVIEW);
      }
      if (u.startsWith('/api/v1/knowledge/vault/page')) {
        pageCalls.push(u);
        const sp = new win.URLSearchParams(u.split('?')[1] || '');
        const p = sp.get('path') || '';
        const isFull = sp.get('full') === '1';
        const md = p.includes('beta-note') ? BETA_MD : ALPHA_MD;
        return ok({
          rel_path: p,
          title: p.includes('beta-note') ? 'Beta Target' : 'Alpha Concept',
          markdown: md,
          excerpt_markdown: md.slice(0, 4000),
          full_loaded: isFull,
          total_chars: md.length,
          max_chars: isFull ? 200000 : 4000,
          truncated: false,
          read_only: true,
          vault_name: 'MyWiki',
        });
      }
      if (u === '/api/v1/knowledge/vault/open') {
        const body = JSON.parse((init && init.body) || '{}');
        openCalls.push(body);
        return ok({ ok: true, mode: body.mode || 'auto', rel_path: body.rel_path || '' });
      }
      if (u.startsWith('/api/onboarding/status')) {
        return ok({ should_show: false, completed: true, step: 2, summary: {}, clients: [] });
      }
      return ok({ items: [], total: 0, stats: {}, plugins: [] });
    };
  },
});

(async () => {
  await new Promise((r) => setTimeout(r, 150));
  const w = dom.window;
  const doc = w.document;

  // 1. Standalone Obsidian entry MUST be hidden from left Channels sidebar
  const sidebarChannels = Array.from(doc.querySelectorAll('#sidebarNav [data-tab="channels"]')).map((b) => b.dataset.channel);
  const obsidianHiddenInSidebar = !sidebarChannels.includes('notes.obsidian');
  const calendarVisibleInSidebar = sidebarChannels.includes('calendar.local');

  // 2. Direct #channels/notes.obsidian visit renders compact bridge card (NOT duplicate dual-pane)
  const bridgeCard = doc.querySelector('#tab-channels [data-obsidian-bridge="1"]');
  const bridgeHasNoDualPane = !doc.querySelector('#tab-channels .split-pane');
  const bridgeBtn = doc.querySelector('#tab-channels [data-ch-action="jump-knowledge-tab"]');
  bridgeBtn.click();
  await new Promise((r) => setTimeout(r, 120));
  const switchedToKnowledge = w.eval('STATE.tab') === 'knowledge';

  // 3. Switch to List view and verify Structured vs All Local Notes / Folder browsing
  doc.querySelector('#tab-knowledge [data-kn-action="vault-mode"][data-view-mode="list"]').click();
  await new Promise((r) => setTimeout(r, 40));
  const structuredScopeBtn = doc.querySelector('#tab-knowledge [data-kn-action="vault-list-scope"][data-scope="structured"]');
  const notesScopeBtn = doc.querySelector('#tab-knowledge [data-kn-action="vault-list-scope"][data-scope="notes"]');
  const modePillText = doc.querySelector('#tab-knowledge .kn-vault-mode-pill')?.textContent?.trim() || '';

  // Select alpha-note in structured list -> Inspector opens in compact mode
  doc.querySelector('#tab-knowledge .kn-atlas-list-row[data-rel-path="wiki/concepts/alpha-note.md"]').click();
  await new Promise((r) => setTimeout(r, 40));
  const toggleReaderBtn = doc.querySelector('#tab-knowledge [data-kn-action="vault-toggle-reader"]');
  toggleReaderBtn.click();
  await new Promise((r) => setTimeout(r, 80));

  const inspector = doc.querySelector('#tab-knowledge .kn-atlas-inspector');
  const readerProse = inspector ? inspector.querySelector('.kn-reader-prose') : null;
  const readerHtml = readerProse ? readerProse.innerHTML : '';
  const readerText = readerProse ? readerProse.textContent : '';
  const hasFrontmatterLeak = readerText.includes('SHOULD_BE_STRIPPED');
  const hasTable = Boolean(readerProse && readerProse.querySelector('table'));
  const hasCodeBlock = Boolean(readerProse && readerProse.querySelector('pre code'));
  const hasScriptEl = Boolean(readerProse && readerProse.querySelector('script'));
  const hasImgOrOnErrorEl = Boolean(readerProse && readerProse.querySelector('img, [onerror], [onload]'));
  const hasJsHref = Boolean(readerProse && Array.from(readerProse.querySelectorAll('a[href]')).some((a) => /^\s*javascript:/i.test(a.getAttribute('href') || '')));
  const hasWikiJsBtn = Boolean(readerProse && readerProse.querySelector('[data-wiki-target*="javascript"]'));
  const isStrictlyReadOnly = Boolean(
    inspector
    && inspector.dataset.readerMode === 'readonly'
    && inspector.querySelectorAll('textarea, [contenteditable="true"]').length === 0
  );

  // 4. Open buttons: Obsidian URI mode & Default editor mode
  inspector.querySelector('[data-kn-action="vault-open"][data-open-mode="obsidian"]').click();
  inspector.querySelector('[data-kn-action="vault-open"][data-open-mode="default"]').click();
  await new Promise((r) => setTimeout(r, 40));

  // 5. Clicking [[beta-note|Jump To Beta]] navigates in-app to Beta Target & loads full markdown
  const wikiBtn = readerProse.querySelector('[data-kn-action="vault-wikilink"][data-wiki-target="beta-note"]');
  const wikiAliasLabel = wikiBtn ? wikiBtn.textContent.trim() : '';
  wikiBtn.click();
  await new Promise((r) => setTimeout(r, 80));
  const navigatedTitle = doc.querySelector('#tab-knowledge .kn-atlas-inspector-title')?.textContent?.trim() || '';
  const navigatedBody = doc.querySelector('#tab-knowledge .kn-reader-prose')?.textContent || '';

  // 6. Switch List scope to "全部本地笔记 / 目录浏览" & filter by external folder
  doc.querySelector('#tab-knowledge [data-kn-action="vault-list-scope"][data-scope="notes"]').click();
  await new Promise((r) => setTimeout(r, 40));
  const allNotesRows = doc.querySelectorAll('#tab-knowledge .kn-note-list-row').length;
  const extFolderBtn = doc.querySelector('#tab-knowledge [data-kn-action="vault-folder-filter"][data-folder="[PersonalObsidian]/Reading"]');
  extFolderBtn.click();
  await new Promise((r) => setTimeout(r, 40));
  const extFilteredTitles = Array.from(doc.querySelectorAll('#tab-knowledge .kn-note-list-row .kn-atlas-list-title')).map((n) => n.textContent.trim());

  console.log(JSON.stringify({
    errs: w.__errs,
    xss: w.__xss,
    obsidianHiddenInSidebar,
    calendarVisibleInSidebar,
    hasBridgeCard: Boolean(bridgeCard),
    bridgeHasNoDualPane,
    switchedToKnowledge,
    hasStructuredScope: Boolean(structuredScopeBtn),
    hasNotesScope: Boolean(notesScopeBtn),
    modePillText,
    pageCalls,
    hasFrontmatterLeak,
    hasTable,
    hasCodeBlock,
    hasScriptEl,
    hasImgOrOnErrorEl,
    hasJsHref,
    hasWikiJsBtn,
    isStrictlyReadOnly,
    openCalls,
    wikiAliasLabel,
    navigatedTitle,
    navigatedBodyHasBeta: navigatedBody.includes('Arrived at Beta Target safely.'),
    allNotesRows,
    extFilteredTitles,
  }));
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    res = _run_jsdom(tmp_path, "rec280_reader", script)
    assert res["errs"] == []
    assert res["xss"] == 0
    assert res["obsidianHiddenInSidebar"] is True
    assert res["calendarVisibleInSidebar"] is True
    assert res["hasBridgeCard"] is True
    assert res["bridgeHasNoDualPane"] is True
    assert res["switchedToKnowledge"] is True
    assert res["hasStructuredScope"] is True
    assert res["hasNotesScope"] is True
    assert "双库挂载模式" in res["modePillText"]
    assert any("full=1" in u for u in res["pageCalls"])
    assert res["hasFrontmatterLeak"] is False
    assert res["hasTable"] is True
    assert res["hasCodeBlock"] is True
    assert res["hasScriptEl"] is False
    assert res["hasImgOrOnErrorEl"] is False
    assert res["hasJsHref"] is False
    assert res["hasWikiJsBtn"] is False
    assert res["isStrictlyReadOnly"] is True
    assert any(c.get("mode") == "obsidian" for c in res["openCalls"])
    assert any(c.get("mode") == "default" for c in res["openCalls"])
    assert res["wikiAliasLabel"] == "Jump To Beta"
    assert res["navigatedTitle"] == "Beta Target"
    assert res["navigatedBodyHasBeta"] is True
    assert res["allNotesRows"] == 3
    assert res["extFilteredTitles"] == ["Book Notes"]
