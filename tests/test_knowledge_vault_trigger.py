"""Tests for User-Owned Karpathy Wiki Vault Manager, 0-Token Linter, Context Staging & Agent Trigger."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from context_eval.workbench import _render_workbench_html, create_workbench_app
from context_hub.knowledge_cards import KnowledgeCardStore
from context_hub.knowledge_vault import KnowledgeVaultManager
from context_hub.models import Privacy, Provenance, RawEventIn, now_ms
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


def _ev_voice(source_id: str, t_start: int, text: str) -> RawEventIn:
    return RawEventIn(
        source="voice",
        kind="transcript",
        t_start=t_start,
        t_end=t_start + 45_000,
        actor="self",
        content={"title": "语音随想", "text": text},
        context={},
        provenance=Provenance(connector="watch_audio", source_id=source_id),
        privacy=Privacy(tier="shareable"),
    )


def test_vault_init_overview_fast_lint_pending_and_path_confinement(tmp_path: Path) -> None:
    hub_dir = tmp_path / "hub"
    vault_dir = tmp_path / "my_wiki_vault"
    kstore = KnowledgeCardStore(hub_dir)
    vm = KnowledgeVaultManager(hub_dir, kstore=kstore)

    init_res = vm.init_vault_skeleton(str(vault_dir))
    assert init_res["ok"] is True
    assert (vault_dir / "AGENTS.md").is_file()
    assert (vault_dir / "wiki" / "_index.md").is_file()
    assert (vault_dir / "wiki" / "log.md").is_file()

    # Seed concepts: 1 healthy (with backticked `[[wiki-link]]` prose that must NOT false-alarm),
    # 1 with a real broken link, and 1 orphan not referenced in _index.md
    (vault_dir / "wiki" / "concepts" / "agent-memory.md").write_text(
        "# Agent 记忆系统（Agent Memory）\n\n"
        "> 跨会话保持状态与按需加载的机制。\n\n"
        "## 核心要点\n"
        "- 文件系统 + 索引比纯向量检索更易审计\n"
        "- 语法说明里提到的 `[[wiki-link]]` 不应被误判为断链\n\n"
        "## 在知识库中的出现\n"
        "| 来源 | 上下文 |\n|---|---|\n| [[raw/articles/mem]] | 对比研究 |\n\n"
        "## 关联概念\n"
        "- [[concepts/context-engineering]]\n\n"
        "---\n*由 LLM 从 raw/ 数据编译，请勿手动编辑*\n",
        encoding="utf-8",
    )
    (vault_dir / "wiki" / "concepts" / "context-engineering.md").write_text(
        "# 上下文工程\n\n"
        "> 决定每轮给模型加载什么信息。\n\n"
        "## 关联概念\n"
        "- [[concepts/missing-target]]\n\n"
        "---\n*由 LLM 从 raw/ 数据编译，请勿手动编辑*\n",
        encoding="utf-8",
    )
    (vault_dir / "wiki" / "concepts" / "orphan-note.md").write_text(
        "# 孤儿概念\n\n> 没有放进总索引的概念。\n",
        encoding="utf-8",
    )
    (vault_dir / "raw" / "articles" / "mem.md").write_text("# 记忆文章\n\n正文内容" * 30, encoding="utf-8")
    (vault_dir / "wiki" / "_index.md").write_text(
        "# 知识库索引\n\n> 最后更新：2026-12-01\n\n"
        "- [[concepts/agent-memory]]\n"
        "- [[concepts/context-engineering]]\n",
        encoding="utf-8",
    )

    # Clippings: 1 real un-indexed article matching `agent-memory` + 1 archived pointer stub (must skip!)
    (vault_dir / "Clippings").mkdir(exist_ok=True)
    (vault_dir / "Clippings" / "new-memory-essay.md").write_text(
        "# Agent Memory 新架构观察\n\n讨论 agent-memory 的分层索引和按需加载策略，非常适合补充进现有概念页。" * 5,
        encoding="utf-8",
    )
    (vault_dir / "Clippings" / "archived-stub.md").write_text(
        "# 已归档（Clippings 指针）\n\n本文已归档至 `raw/articles/mem.md`。" * 5,
        encoding="utf-8",
    )

    ov = vm.get_overview()
    assert ov["configured"] is True
    assert ov["counts"]["concepts"] == 3
    assert ov["last_updated_date"] == "2026-12-01"
    assert ov["pending_vault_total"] == 1
    assert ov["pending_vault_files"][0]["rel_path"] == "Clippings/new-memory-essay.md"
    assert any(m["slug"] == "agent-memory" for m in ov["pending_vault_files"][0]["matched_concepts"])

    # 0-token lint catches ONLY real broken link (`missing-target`), ignores `` `[[wiki-link]]` ``, catches orphan
    lint = ov["lint"]
    assert lint["broken_links_count"] == 1
    assert lint["orphan_pages_count"] == 1
    assert lint["status"] == "needs_attention"
    assert any("missing-target" in iss["detail"] for iss in lint["issues"])
    assert not any("[[wiki-link]]" in iss["detail"] for iss in lint["issues"])

    # Security: path traversal MUST be rejected
    with pytest.raises(ValueError):
        vm.get_page_summary("../../etc/passwd")
    with pytest.raises(ValueError):
        vm.open_vault_file(rel_path="../outside.md", mode="default")


def test_stage_context_to_vault_and_trigger_agent_with_budget_cap(tmp_path: Path, monkeypatch) -> None:
    import context_hub.knowledge_vault as kv_mod

    hub_dir = tmp_path / "hub"
    vault_dir = tmp_path / "vault"
    store = HubStore(hub_dir)
    base = now_ms() - 90 * 60_000
    v1 = store.ingest_event(
        _ev_voice(
            "vt_v1",
            base,
            "关于个人知识库触发器的想法：平时很难主动打开 Obsidian 整理剪藏，需要 Raw Memory 监控新增文件并按定时或手动触发 Agent 增量编译。" * 3,
        )
    )

    kstore = KnowledgeCardStore(hub_dir, hub_store=store)
    vm = KnowledgeVaultManager(hub_dir, kstore=kstore)
    vm.init_vault_skeleton(str(vault_dir))
    vm.update_config({"daily_llm_budget": 1, "runner_mode": "agy"})

    # 1. Stage voice cluster into Vault raw/rawmemory/ (and verify idempotent reuse)
    st1 = vm.stage_context_to_vault(voice_cluster_id=v1["event"]["id"])
    assert st1["ok"] is True and st1["reused"] is False
    assert st1["rel_path"].startswith("raw/rawmemory/")
    staged_file = vault_dir / st1["rel_path"]
    assert staged_file.is_file()
    staged_txt = staged_file.read_text(encoding="utf-8")
    assert v1["event"]["id"] in staged_txt

    st2 = vm.stage_context_to_vault(voice_cluster_id=v1["event"]["id"])
    assert st2["ok"] is True and st2["reused"] is True
    assert st2["rel_path"] == st1["rel_path"]

    # 2. Trigger mocked Agent CLI `ingest` -> verifies file diff audit, 0 raw tampering, budget accounting
    cli_calls: list[list[str]] = []
    monkeypatch.setattr(
        kv_mod,
        "detect_dream_runners",
        lambda _root, config=None: {
            "runners": [{"kind": "agy", "tier": "cli", "ready": True, "executable": "/usr/local/bin/agy"}],
        },
    )

    def _fake_cli(argv, *, stdin_text, cwd, env, timeout_seconds):
        cli_calls.append(argv)
        # Verify active_run is visible while CLI is executing & concurrent triggers are rejected cleanly
        ar = vm.get_active_run()
        assert ar is not None
        assert ar["action"] == "ingest"
        assert ar["runner"] == "agy"
        assert ar["phase"] == "running"
        assert ar["elapsed_seconds"] >= 0
        busy_res = vm.trigger_vault_agent(action="compile", trigger_source="manual")
        assert busy_res["ok"] is False
        assert busy_res["busy"] is True
        assert busy_res["error"] == "trigger_already_running"
        # Simulate Agent creating a wiki concept page & appending log.md without touching raw/
        (Path(cwd) / "wiki" / "concepts" / "agent-trigger.md").write_text(
            "# Agent 触发器\n\n> 按手动或定时调度增量编译知识库。\n\n---\n*由 LLM 从 raw/ 数据编译，请勿手动编辑*\n",
            encoding="utf-8",
        )
        log_p = Path(cwd) / "wiki" / "log.md"
        log_p.write_text(
            log_p.read_text(encoding="utf-8") + "\n## [2026-12-08] ingest | 触发器设计\n- Finding: 新增概念页\n",
            encoding="utf-8",
        )
        return 0, json.dumps({"ok": True, "summary": "已增量新增 agent-trigger 概念页", "touched_pages": ["wiki/concepts/agent-trigger.md"]}), "", False

    monkeypatch.setattr(kv_mod, "_run_subprocess_with_pgkill", _fake_cli)
    monkeypatch.setattr(kv_mod, "_unwrap_cli_response_text", lambda _kind, out: out)

    assert vm.get_active_run() is None
    res = vm.trigger_vault_agent(action="ingest", target_paths=[st1["rel_path"]], trigger_source="manual")
    assert vm.get_active_run() is None
    assert res["ok"] is True
    assert len(cli_calls) == 1
    assert "wiki/concepts/agent-trigger.md" in res["files_added"]
    assert "wiki/log.md" in res["files_modified"]
    assert res["raw_tampered"] == []
    assert res["budget"]["used_today"] == 1
    assert res["budget"]["remaining"] == 0

    # 3. Scheduled trigger respects daily_llm_budget=1 and skips cleanly with 0 extra CLI calls
    res_cap = vm.trigger_vault_agent(action="compile", trigger_source="scheduled")
    assert res_cap["skipped"] is True
    assert res_cap["reason"] == "daily_budget_reached"
    assert len(cli_calls) == 1


def test_vault_api_routes_and_lightweight_overview_jsdom(tmp_path: Path) -> None:
    hub_dir = tmp_path / "hub_api"
    vault_dir = tmp_path / "vault_api"
    HubStore(hub_dir)
    app = create_workbench_app(hub_dir)
    client = TestClient(app)

    # Unconfigured overview returns configured=False cleanly
    r0 = client.get("/api/v1/knowledge/vault/overview")
    assert r0.status_code == 200
    assert r0.json()["configured"] is False

    # Init skeleton via API
    r_init = client.post("/api/v1/knowledge/vault/init", json={"target_dir": str(vault_dir)})
    assert r_init.status_code == 200
    assert r_init.json()["ok"] is True

    # Config update for timer trigger, full-vault MCP recall, and open_mode
    r_cfg = client.post(
        "/api/v1/knowledge/vault/config",
        json={
            "trigger_mode": "daily",
            "schedule_hour": 22,
            "schedule_minute": 15,
            "daily_llm_budget": 5,
            "mcp_recall_enabled": True,
            "open_mode": "default",
        },
    )
    assert r_cfg.status_code == 200
    assert r_cfg.json()["config"]["trigger_mode"] == "daily"
    assert r_cfg.json()["config"]["daily_llm_budget"] == 5
    assert r_cfg.json()["config"]["mcp_recall_enabled"] is True
    assert r_cfg.json()["config"]["open_mode"] == "default"

    # Seed two interlinked wiki pages and verify graph.edges + full-vault MCP recall toggle
    (vault_dir / "wiki" / "concepts" / "agent-memory.md").write_text(
        "# Agent 记忆系统\n\n> 跨会话保持状态与按需加载，关联 [[concepts/harness-engineering]]。\n\n## 核心要点\n- 文件系统载体\n",
        encoding="utf-8",
    )
    (vault_dir / "wiki" / "concepts" / "harness-engineering.md").write_text(
        "# Harness Engineering\n\n> 塑造 Agent 运行环境使其可靠工作的工程实践。\n",
        encoding="utf-8",
    )
    r_ov = client.get("/api/v1/knowledge/vault/overview")
    assert r_ov.status_code == 200
    ov_json = r_ov.json()
    assert ov_json["configured"] is True
    assert ov_json["active_run"] is None
    assert len(ov_json["graph"]["edges"]) == 1

    mgr = KnowledgeVaultManager(hub_dir)
    mcp_hit = mgr.recall_for_mcp("Agent 记忆系统")
    assert mcp_hit is not None
    assert mcp_hit["vault_name"] == vault_dir.name
    assert len(mcp_hit["hits"]) >= 1
    assert mcp_hit["hits"][0]["rel_path"] == "wiki/concepts/agent-memory.md"
    assert Path(mcp_hit["hits"][0]["abs_path"]).is_file()

    # Toggling full-vault MCP recall off stops exposing vault notes immediately
    mgr.update_config({"mcp_recall_enabled": False})
    assert mgr.recall_for_mcp("Agent 记忆系统") is None
    mgr.update_config({"mcp_recall_enabled": True})

    # Verify real MCP server `recall_memory` attaches `knowledge_vault` when enabled
    import asyncio

    from context_hub.mcp_server import build_mcp_server

    mcp_srv = build_mcp_server(HubStore(hub_dir), profile="compact")
    _, tool_res = asyncio.run(mcp_srv.call_tool("recall_memory", {"query": "Agent 记忆系统"}))
    assert isinstance(tool_res, dict)
    assert "knowledge_vault" in tool_res
    assert tool_res["knowledge_vault"]["hits"][0]["rel_path"] == "wiki/concepts/agent-memory.md"

    # Path traversal blocked at API boundary (HTTP 400)
    r_bad = client.get("/api/v1/knowledge/vault/page?path=../../etc/passwd")
    assert r_bad.status_code == 400

    # Verify JSDOM renders the Editorial Monochrome Atlas UI cleanly with strict XSS escaping
    node_bin = shutil.which("node")
    jsdom_dir = _find_jsdom_node_modules()
    assert node_bin and jsdom_dir is not None

    payload_path = tmp_path / "vault_ui_payload.json"
    payload_path.write_text(json.dumps({"html": _render_workbench_html()}), encoding="utf-8")

    script = r"""
const fs = require('fs');
const { JSDOM } = require('jsdom');
const data = JSON.parse(fs.readFileSync(process.argv[1], 'utf-8'));
const xss = '<img src=x onerror="window.__xss=1">';

const dom = new JSDOM(data.html, { url: 'http://127.0.0.1:8765/', runScripts: 'dangerously', pretendToBeVisual: true });
const w = dom.window;
w.__errs = [];
w.__xss = 0;
w.__posts = [];
w.addEventListener('error', (e) => w.__errs.push(String(e.message || e.error || e)));
w.matchMedia = () => ({ matches: true, addEventListener: () => {} });
w.requestAnimationFrame = () => 0;

const overviewPayload = {
  configured: true,
  config: { vault_path: '/tmp/my-vault', trigger_mode: 'daily', schedule_hour: 23, schedule_minute: 30, runner_mode: 'agy', daily_llm_budget: 3, mcp_recall_enabled: true, open_mode: 'default' },
  context_config: { include_voice_clusters: true, include_browser_reads: true, include_ai_chat: false, browser_min_chars: 500, local_only_channels_enabled: false, local_only_title_allowlist: [] },
  budget: { day: '2026-12-08', used_today: 0, daily_limit: 3, remaining: 3 },
  storage: { name: 'BENZEMA', path: '/tmp/my-vault', storage_type: 'github', storage_label: 'GitHub 仓库', git_branch: 'main', git_dirty: 2, has_obsidian: true, kb_skills: ['kb-ingest', 'kb-compile', 'kb-lint'] },
  counts: { concepts: 2, maps: 1, connections: 0, total: 3 },
  last_updated_date: '2026-11-04',
  days_since_update: 34,
  pages: [
    { rel_path: 'wiki/concepts/agent-memory.md', slug: 'agent-memory', category: 'concept', category_label: '概念', title: 'Agent 记忆系统 ' + xss, summary: '跨会话保持状态与按需加载。' + xss, bullets: ['要点一', '要点二', '要点三'], links: ['concepts/harness-engineering'], link_count: 1, degree: 1, source_count: 4, updated_date: '2026-11-04' },
    { rel_path: 'wiki/concepts/harness-engineering.md', slug: 'harness-engineering', category: 'concept', category_label: '概念', title: 'Harness Engineering', summary: '可靠 Agent 工程外壳', bullets: ['前馈与反馈'], links: ['concepts/agent-memory'], link_count: 1, degree: 1, source_count: 6, updated_date: '2026-11-04' }
  ],
  graph: { edges: [[0, 1]] },
  logs: [{ date: '2026-11-04', action: 'query', title: '上下文采集研究', finding: '整理了多渠道方案' }],
  pending_vault_total: 1,
  pending_vault_files: [{ rel_path: 'Clippings/test.md', folder: 'Clippings', title: '新剪藏文章 ' + xss, excerpt: '文章摘要', char_len: 1200, date: '2026-12-08', matched_concepts: [{ slug: 'agent-memory', title: 'Agent 记忆系统' }] }],
  raw_candidates: [{ source_key: 'voice:ev_1', voice_cluster_id: 'ev_1', source_label: '语音录音', title: '手表随想', event_count: 3, idle_ready: true, idle_minutes_ago: 40, matched_concepts: [] }],
  lint: { status: 'healthy', broken_links_count: 0, orphan_pages_count: 0, pending_inbox_count: 1, issues: [] },
  active_run: null,
  trigger_runs: []
};

let resolveTriggerFetch = null;
w.fetch = async (url, opts) => {
  const u = String(url);
  const method = (opts && opts.method) || 'GET';
  const body = opts && opts.body ? JSON.parse(opts.body) : null;
  if (method !== 'GET') w.__posts.push({ url: u, body });
  const okJson = (obj) => ({ ok: true, status: 200, json: async () => obj });
  if (u.startsWith('/api/v1/knowledge/vault/overview')) return okJson(overviewPayload);
  if (u.startsWith('/api/v1/knowledge/vault/open')) return okJson({ ok: true, mode: body.mode, path: '/tmp/my-vault/' + body.rel_path });
  if (u.startsWith('/api/v1/knowledge/vault/stage')) return okJson({ ok: true, staged: { rel_path: 'raw/rawmemory/staged-1.md' } });
  if (u.startsWith('/api/v1/knowledge/vault/trigger')) {
    return new Promise((resolve) => {
      resolveTriggerFetch = () => resolve(okJson({
        ok: true,
        runner: 'agy',
        files_added: ['wiki/concepts/new-note.md'],
        files_modified: ['wiki/log.md'],
      }));
    });
  }
  if (u.startsWith('/api/v1/knowledge/status')) return okJson({ draft_count: 0, archived_count: 0, config: overviewPayload.context_config, vault: { configured: true } });
  return okJson({ ok: true, items: [], total: 0 });
};

async function run() {
  await new Promise((r) => setTimeout(r, 120));
  w.switchTab('knowledge');
  await new Promise((r) => setTimeout(r, 150));

  const tab = w.document.getElementById('tab-knowledge');
  const hasAtlasCanvas = Boolean(tab.querySelector('#knAtlasCanvas'));
  const hasNoSearchInput = !tab.querySelector('input[type="search"]');
  const hasGraphListToggle = Boolean(
    tab.querySelector('[data-kn-action="vault-mode"][data-view-mode="graph"]') &&
    tab.querySelector('[data-kn-action="vault-mode"][data-view-mode="list"]')
  );

  // Open Pending Inbox popover -> verify ONE unified list with BOTH directory sections and ZERO tab switcher
  tab.querySelector('[data-kn-action="vault-toggle-inbox"]')?.click();
  const hasNoInboxTabs = !tab.querySelector('.kn-inbox-pop .md-seg');
  const hasBothInboxSections = Boolean(
    tab.querySelector('[data-kn-inbox-sec="vault"]') &&
    tab.querySelector('[data-kn-inbox-sec="raw"]')
  );
  const hasBothPendingItemsInOneList = Boolean(
    tab.textContent.includes('新剪藏文章') &&
    tab.textContent.includes('手表随想')
  );
  const organizeBtnBefore = tab.querySelector('[data-kn-action="vault-organize-inbox"]');
  const hasOrganizeBtn = Boolean(organizeBtnBefore);

  // Check 1 Vault item + 1 Raw item across BOTH directories
  const vaultChk = tab.querySelector('[data-kn-vault-target="Clippings/test.md"]');
  vaultChk.checked = true;
  vaultChk.dispatchEvent(new w.Event('change', { bubbles: true }));
  const rawChk = tab.querySelector('[data-kn-raw-target="voice:ev_1"]');
  rawChk.checked = true;
  rawChk.dispatchEvent(new w.Event('change', { bubbles: true }));
  const organizeBtnSelectedText = tab.querySelector('[data-kn-action="vault-organize-inbox"]')?.textContent || '';

  // Click organize -> verify live organizing state mid-flight
  tab.querySelector('[data-kn-action="vault-organize-inbox"]')?.click();
  await new Promise((r) => setTimeout(r, 40));

  const liveBtnActive = Boolean(tab.querySelector('.kn-btn-organizing'));
  const liveHudActive = Boolean(tab.querySelector('.kn-atlas-meta-live'));
  const liveBannerActive = Boolean(tab.querySelector('.kn-org-banner') && tab.querySelector('.kn-live-bar'));
  const liveItemsCount = tab.querySelectorAll('.kn-stage-item.is-organizing').length;
  const liveBtnDisabled = Boolean(tab.querySelector('[data-kn-action="vault-organize-inbox"]')?.disabled);

  // Finish trigger fetch -> verify completion banner and batched targets
  if (resolveTriggerFetch) resolveTriggerFetch();
  await new Promise((r) => setTimeout(r, 80));

  const stagePost = w.__posts.find((p) => p.url.includes('/api/v1/knowledge/vault/stage'));
  const triggerPost = w.__posts.find((p) => p.url.includes('/api/v1/knowledge/vault/trigger'));
  const liveClearedAfter = !tab.querySelector('.kn-btn-organizing') && !tab.querySelector('.kn-org-banner');
  const resultBannerText = tab.querySelector('.kn-org-result.is-ok')?.textContent || '';

  // Also verify backend active_run hydration renders live organizing state on reload
  overviewPayload.active_run = {
    action: 'ingest',
    runner: 'claude',
    started_at: Date.now() - 4000,
    target_paths: ['Clippings/test.md'],
    phase: 'running',
  };
  await w.loadKnowledgeVaultOverview();
  const serverActiveHydrated = Boolean(tab.querySelector('.kn-btn-organizing') && tab.querySelector('.kn-org-banner'));
  overviewPayload.active_run = null;
  await w.loadKnowledgeVaultOverview();

  // Open Settings popover -> verify full-vault MCP toggle & open_mode selector
  tab.querySelector('[data-kn-action="toggle-settings"]')?.click();
  const hasMcpToggle = Boolean(tab.querySelector('#knVaultCfgMcp'));
  const hasOpenModeSelect = Boolean(tab.querySelector('#knVaultCfgOpenMode'));
  tab.querySelector('[data-kn-action="toggle-settings"]')?.click();

  // Switch to List view -> click row -> open clean editorial inspector (no per-note permission box) -> click 打开原文件
  tab.querySelector('[data-kn-action="vault-mode"][data-view-mode="list"]')?.click();
  tab.querySelector('.kn-atlas-list-row')?.click();
  const inspectorEl = tab.querySelector('.kn-atlas-inspector');
  const inspectorHasThirdBullet = Boolean(inspectorEl && inspectorEl.textContent.includes('要点三'));
  const inspectorNoPerNotePerm = Boolean(inspectorEl && !inspectorEl.textContent.includes('不给 AI 看'));

  inspectorEl?.querySelector('[data-kn-action="vault-open"]')?.click();
  await new Promise((r) => setTimeout(r, 60));
  const openPost = w.__posts.find((p) => p.url.includes('/api/v1/knowledge/vault/open'));

  // Switch to Logs tab inside list view
  tab.querySelector('[data-kn-action="vault-cat"][data-cat="logs"]')?.click();
  const hasLogEntry = tab.textContent.includes('上下文采集研究');

  console.log(JSON.stringify({
    errs: w.__errs,
    xss: w.__xss,
    hasAtlasCanvas,
    hasNoSearchInput,
    hasGraphListToggle,
    hasNoInboxTabs,
    hasBothInboxSections,
    hasBothPendingItemsInOneList,
    hasOrganizeBtn,
    organizeBtnSelectedText,
    liveBtnActive,
    liveHudActive,
    liveBannerActive,
    liveItemsCount,
    liveBtnDisabled,
    stagePostOk: Boolean(stagePost && stagePost.body.trigger_ingest === false && stagePost.body.voice_cluster_id === 'ev_1'),
    triggerPostTargets: triggerPost ? triggerPost.body.target_paths : [],
    liveClearedAfter,
    resultBannerText,
    serverActiveHydrated,
    hasMcpToggle,
    hasOpenModeSelect,
    inspectorHasThirdBullet,
    inspectorNoPerNotePerm,
    openPostOk: Boolean(openPost && openPost.body.rel_path === 'wiki/concepts/agent-memory.md' && openPost.body.mode === 'auto'),
    hasLogEntry,
  }));
  process.exit(0);
}
run().catch((e) => { console.error(e); process.exit(1); });
"""
    env = dict(os.environ)
    env["NODE_PATH"] = str(jsdom_dir)
    proc = subprocess.run([node_bin, "-e", script, str(payload_path)], capture_output=True, text=True, env=env, timeout=30.0)
    assert proc.returncode == 0, f"JSDOM failed:\n{proc.stdout}\n{proc.stderr}"
    out = json.loads([ln for ln in proc.stdout.strip().splitlines() if ln.strip()][-1])
    assert out["errs"] == []
    assert out["xss"] == 0
    assert out["hasAtlasCanvas"] is True
    assert out["hasNoSearchInput"] is True
    assert out["hasGraphListToggle"] is True
    assert out["hasNoInboxTabs"] is True
    assert out["hasBothInboxSections"] is True
    assert out["hasBothPendingItemsInOneList"] is True
    assert out["hasOrganizeBtn"] is True
    assert "整理已选 (2)" in out["organizeBtnSelectedText"]
    assert out["liveBtnActive"] is True
    assert out["liveHudActive"] is True
    assert out["liveBannerActive"] is True
    assert out["liveItemsCount"] == 2
    assert out["liveBtnDisabled"] is True
    assert out["stagePostOk"] is True
    assert out["triggerPostTargets"] == ["Clippings/test.md", "raw/rawmemory/staged-1.md"]
    assert out["liveClearedAfter"] is True
    assert "+1 / ~1 文件" in out["resultBannerText"]
    assert out["serverActiveHydrated"] is True
    assert out["hasMcpToggle"] is True
    assert out["hasOpenModeSelect"] is True
    assert out["inspectorHasThirdBullet"] is True
    assert out["inspectorNoPerNotePerm"] is True
    assert out["openPostOk"] is True
    assert out["hasLogEntry"] is True
