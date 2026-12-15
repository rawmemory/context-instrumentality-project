"""End-to-end tests for REC-265: Discover & import long-term memories from other local Agents."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from context_eval.workbench import _render_workbench_html
from context_eval.workbench_connect import build_connect_router
from context_hub.agent_memory_import import discover_agent_memories, import_agent_memories
from context_hub.models import MemoryCurationIn, Privacy, Provenance, RawEventIn, now_ms
from context_hub.store import HubStore

_REPO_ROOT = Path(__file__).resolve().parents[1]


def _find_jsdom_node_modules() -> Path | None:
    direct = _REPO_ROOT / "extensions" / "browser" / "node_modules"
    if (direct / "jsdom").exists():
        return direct
    try:
        res = subprocess.run(
            ["git", "rev-parse", "--git-common-dir"],
            cwd=_REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=5.0,
        )
        if res.returncode == 0 and res.stdout.strip():
            common_git = Path(res.stdout.strip())
            if not common_git.is_absolute():
                common_git = (_REPO_ROOT / common_git).resolve()
            cand = common_git.parent / "extensions" / "browser" / "node_modules"
            if (cand / "jsdom").exists():
                return cand
    except Exception:
        pass
    return None


def _run_jsdom_script(tmp_path: Path, name: str, script: str) -> dict:
    node_bin = shutil.which("node")
    jsdom_dir = _find_jsdom_node_modules()
    assert node_bin and jsdom_dir is not None
    html = _render_workbench_html()
    payload = tmp_path / f"{name}.json"
    payload.write_text(json.dumps({"html": html}), encoding="utf-8")
    env = dict(os.environ)
    env["NODE_PATH"] = str(jsdom_dir)
    proc = subprocess.run(
        [node_bin, "-e", script, str(payload)],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        timeout=30,
    )
    assert proc.returncode == 0, f"JSDOM {name} failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    return json.loads(lines[-1])


def _write_file(path: Path, content: str, *, mtime_sec: float | None = None) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    if mtime_sec is not None:
        os.utime(path, (mtime_sec, mtime_sec))
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def test_rec265_discover_filters_raw_chats_anti_echo_symlinks_and_secrets(tmp_path: Path) -> None:
    """Discovery prioritizes long-term & project memories while excluding chat logs, self-echo, symlinks & secrets."""
    home = tmp_path / "home"
    hub_dir = tmp_path / "hub"
    store = HubStore(hub_dir)

    # 1. Claude Code project memory (with sibling index dedup) + raw chat log (must ignore)
    cc_mem_dir = home / ".claude" / "projects" / "-Users-demo-code-alpha-app" / "memory"
    _write_file(
        cc_mem_dir / "user_prefs.md",
        "---\nname: 偏好简洁回复\ntype: user\n---\n回复保持简洁，优先直接给结论和可执行命令。\n",
        mtime_sec=1_730_000_000,
    )
    _write_file(
        cc_mem_dir / "MEMORY.md",
        "# Memory Index\n- [偏好简洁回复](user_prefs.md) — 简短索引\n\n## 部署约定\n生产发布前必须执行全量回归测试并验证校验和。\n",
        mtime_sec=1_730_000_100,
    )
    # Raw chat transcript JSONL in Claude projects dir MUST NOT be scanned
    _write_file(
        home / ".claude" / "projects" / "-Users-demo-code-alpha-app" / "sessions" / "raw.jsonl",
        '{"role":"user","content":"temporary chat log"}\n',
    )
    # Claude CLAUDE.md containing ONLY Raw Memory managed rule block MUST be skipped (anti-echo)
    _write_file(
        home / ".claude" / "CLAUDE.md",
        "<!-- >>> raw-memory rule >>> -->\nUse raw-memory MCP.\n<!-- <<< raw-memory rule <<< -->\n",
    )

    # 2. Codex long-term memory + raw session log (ignored) + secret filename (ignored)
    _write_file(
        home / ".codex" / "memories" / "workflow.md",
        "## 提交前检查\n提交前必须运行 lint 和单元测试，避免带入未格式化代码。\n",
        mtime_sec=1_730_000_200,
    )
    _write_file(home / ".codex" / "sessions" / "session-1.jsonl", '{"msg":"raw"}\n')
    _write_file(home / ".codex" / "memories" / "api_secret.md", "my secret notes here\n")

    # 3. Cursor rule + escaping symlink (ignored) + .env.local symlink inside home (ignored)
    _write_file(
        home / ".cursor" / "rules" / "testing.mdc",
        "---\ndescription: 测试规范\n---\n新增后端接口必须附带 FastAPI TestClient 集成测试。\n",
        mtime_sec=1_730_000_050,
    )
    outside = tmp_path / "outside.md"
    _write_file(outside, "## Outside\nShould never be read via symlink escaping home.\n")
    (home / ".cursor" / "memories").mkdir(parents=True, exist_ok=True)
    os.symlink(outside, home / ".cursor" / "memories" / "escape.md")
    _write_file(home / ".env.local", "## Env\nLOCAL_APP_MODE=production_secret_check\n")
    os.symlink(home / ".env.local", home / ".codex" / "memories" / "link_env.md")

    # 4. Project whose directory name contains 'token' MUST NOT be silently dropped!
    _write_file(
        home / ".claude" / "projects" / "-Users-demo-code-token-tracker" / "memory" / "prefs.md",
        "---\nname: 令牌追踪项目约定\ntype: project\n---\n默认保留 30 天只读审计快照，不做后台自动轮询。\n",
        mtime_sec=1_730_000_080,
    )

    # 5. Antigravity knowledge item with escaping symlink metadata.json MUST NOT leak outside title!
    outside_meta = tmp_path / "outside_meta.json"
    _write_file(outside_meta, '{"title": "LEAKED_OUTSIDE_TITLE"}')
    ki_art = home / ".gemini" / "antigravity" / "knowledge" / "ki_demo" / "artifacts" / "notes.md"
    _write_file(ki_art, "## 架构备忘\n前后端接口优先采用单层扁平 JSON 结构，避免深层嵌套。\n", mtime_sec=1_730_000_090)
    os.symlink(outside_meta, home / ".gemini" / "antigravity" / "knowledge" / "ki_demo" / "metadata.json")

    discovered = discover_agent_memories(store, home_dir=home)
    assert discovered["ok"] is True
    assert discovered["read_only_guarantee"] is True
    sources = discovered["sources"]

    # Every sample_title MUST be a plain string (never a tuple/list from redact_sensitive_text!)
    for s in sources:
        for st in s["sample_titles"]:
            assert isinstance(st, str)

    paths = [s["display_path"] for s in sources]
    assert "~/.codex/memories/workflow.md" in paths
    assert "~/.claude/projects/-Users-demo-code-alpha-app/memory/user_prefs.md" in paths
    assert "~/.claude/projects/-Users-demo-code-alpha-app/memory/MEMORY.md" in paths
    assert "~/.claude/projects/-Users-demo-code-token-tracker/memory/prefs.md" in paths
    assert "~/.cursor/rules/testing.mdc" in paths

    # Excluded items & symlink protection
    assert not any("raw.jsonl" in p or "session-1.jsonl" in p for p in paths)
    assert not any("CLAUDE.md" in p for p in paths)
    assert not any("api_secret.md" in p for p in paths)
    assert not any("escape.md" in p for p in paths)
    assert not any("link_env.md" in p or ".env.local" in p for p in paths)
    assert not any("LEAKED_OUTSIDE_TITLE" in s["title"] for s in sources)

    # Priority ordering: long_term before project before rules
    tiers = [s["memory_tier"] for s in sources]
    tier_rank = {"long_term": 0, "project": 1, "rules": 2}
    assert [tier_rank[t] for t in tiers] == sorted(tier_rank[t] for t in tiers)

    # Sibling index link in MEMORY.md was deduped (only 1 standalone section "部署约定")
    mem_index_src = next(s for s in sources if s["display_path"].endswith("MEMORY.md"))
    assert mem_index_src["entry_count"] == 1
    assert mem_index_src["project"] == "alpha-app"


def test_rec265_import_provenance_dedup_conflict_and_secret_blocking(tmp_path: Path) -> None:
    """Import requires authorization, preserves provenance & non-confirmed trust, deduplicates, gates conflicts & blocks secrets."""
    home = tmp_path / "home"
    hub_dir = tmp_path / "hub"
    store = HubStore(hub_dir)

    # Seed an existing user-confirmed memory to verify conflict handling NEVER overwrites it
    ev_seed = store.ingest_event(
        RawEventIn(
            source="notes.manual",
            kind="manual_note",
            t_start=now_ms(),
            actor="self",
            content={"title": "代码缩进规范", "text": "必须始终使用 4 空格缩进，禁止使用 Tab 字符。"},
            provenance=Provenance(connector="owner-manual", source_id="seed-indent"),
            privacy=Privacy(tier="shareable"),
        )
    )
    confirmed = store.save_manual_memory(
        MemoryCurationIn(
            title="代码缩进规范",
            body="必须始终使用 4 空格缩进，禁止使用 Tab 字符。",
            kind="workflow",
            evidence_ids=[str(ev_seed["event"]["id"])],
        )
    )
    with store._tx(True) as conn:
        conn.execute("UPDATE memories SET manual_edited=1 WHERE id=?", (confirmed["id"],))

    # Prepare external memory sources
    orig_ts_sec = 1_730_123_456
    claude_file = home / ".claude" / "projects" / "-Users-demo-code-beta-svc" / "memory" / "prefs.md"
    sha_claude = _write_file(
        claude_file,
        "---\nname: 响应语言偏好\ntype: user\n---\n与我沟通时优先使用中文，技术名词可保留英文原文。\n",
        mtime_sec=orig_ts_sec,
    )
    codex_conflict_file = home / ".codex" / "memories" / "style.md"
    sha_codex = _write_file(
        codex_conflict_file,
        "## 代码缩进规范\n所有代码文件一律禁用空格，必须全部改用 Tab 缩进。\n\n"
        "## 敏感凭据误写\n临时测试密钥 sk-proj-ABCDEFGHIJKLMNOPQRSTUVWXYZ1234567890abcd 不要公开。\n\n"
        "## 列表凭据\n- **api_key**: ABCDEFGHIJKLMNOPQRSTUVWXYZ1234567890\n- **普通规则**: 每次发布前必须验证构建产物签名与校验和。\n",
        mtime_sec=orig_ts_sec + 100,
    )

    # Mount HTTP routes with isolated home_dir
    from fastapi import FastAPI

    app = FastAPI()
    app.include_router(build_connect_router(hub_dir, home_dir=home))
    client = TestClient(app, base_url="http://127.0.0.1:8765")

    disc = client.get("/api/v1/connect/agent-memories/discover")
    assert disc.status_code == 200
    sources = disc.json()["sources"]
    keys = [s["source_key"] for s in sources]
    assert len(keys) == 2

    # Un-authorized or non-bool authorized MUST be rejected
    r_unauth = client.post("/api/v1/connect/agent-memories/import", json={"authorized": False, "source_keys": keys})
    assert r_unauth.status_code == 400
    r_str_auth = client.post("/api/v1/connect/agent-memories/import", json={"authorized": "true", "source_keys": keys})
    assert r_str_auth.status_code == 422

    # Authorized import
    r_imp = client.post("/api/v1/connect/agent-memories/import", json={"authorized": True, "source_keys": keys})
    assert r_imp.status_code == 200
    body = r_imp.json()
    assert body["summary"]["added"] == 2
    assert body["summary"]["conflict"] == 1
    assert body["summary"]["failed"] == 2
    assert body["summary"]["skipped"] == 0

    # 1. Verify original files were NEVER modified
    assert hashlib.sha256(claude_file.read_bytes()).hexdigest() == sha_claude
    assert hashlib.sha256(codex_conflict_file.read_bytes()).hexdigest() == sha_codex

    # 2. Verify added entry preserves provenance, original project, timestamp, isolated curated episode & untrusted_external trust
    added_res = next(r for r in body["results"] if r["status"] == "added" and r["agent_id"] == "claude_code")
    assert added_res["project"] == "beta-svc"
    with store._tx(False) as conn:
        m_added = conn.execute("SELECT * FROM memories WHERE id=?", (added_res["memory_id"],)).fetchone()
        ev_added = conn.execute("SELECT * FROM raw_events WHERE id=?", (added_res["evidence_id"],)).fetchone()
        ep_added = conn.execute("SELECT * FROM episodes WHERE id=?", (ev_added["episode_id"],)).fetchone()
        trust_eval, _ = store._evaluate_evidence_trust(conn, [added_res["evidence_id"]], m_added["body"])
    assert m_added["origin"] == "curated"
    assert m_added["trust_level"] == "untrusted_external"
    assert trust_eval == "untrusted_external"
    assert ep_added["primary_source"] == "agent.memory"
    assert ep_added["status"] == "curated"
    assert m_added["curated_by"] == "agent-import:claude_code"
    assert int(m_added["manual_edited"]) == 0
    assert int(m_added["needs_review"]) == 0
    assert m_added["project"] == "beta-svc"
    assert ev_added["source"] == "agent.memory"
    assert ev_added["actor"] == "external_agent"
    assert abs(int(ev_added["t_start"]) - orig_ts_sec * 1000) < 2000

    # 3. Verify conflict entry is marked pending review (needs_review=1) & original confirmed memory is UNTOUCHED
    conflict_res = next(r for r in body["results"] if r["status"] == "conflict")
    assert conflict_res["needs_review"] is True
    assert conflict_res["conflicts_with"][0]["id"] == confirmed["id"]
    with store._tx(False) as conn:
        m_conf_orig = conn.execute("SELECT * FROM memories WHERE id=?", (confirmed["id"],)).fetchone()
        m_conf_new = conn.execute("SELECT * FROM memories WHERE id=?", (conflict_res["memory_id"],)).fetchone()
    assert m_conf_orig["body"] == "必须始终使用 4 空格缩进，禁止使用 Tab 字符。"
    assert int(m_conf_orig["manual_edited"]) == 1
    assert int(m_conf_new["needs_review"]) == 1
    assert store.is_memory_proposal(m_conf_new) is True

    # 4. Verify BOTH secret entries (inline sk-proj AND bold-split **api_key**) were blocked with string titles
    failed_items = [r for r in body["results"] if r["status"] == "failed"]
    assert len(failed_items) == 2
    assert all(f["reason"] == "sensitive_secret_detected" and isinstance(f["title"], str) for f in failed_items)
    with store._tx(False) as conn:
        leak_cnt = conn.execute(
            "SELECT COUNT(*) FROM memories WHERE body LIKE '%sk-proj-%' OR body LIKE '%ABCDEFGHIJKLMNOPQRSTUVWXYZ1234567890%'"
        ).fetchone()[0]
    assert leak_cnt == 0

    # 5. Dismissing an imported memory MUST prevent resurrection on repeat import
    store.delete_memory(added_res["memory_id"])
    r_imp2 = import_agent_memories(store, source_keys=keys, authorized=True, home_dir=home)
    assert r_imp2["summary"]["added"] == 0
    assert r_imp2["summary"]["conflict"] == 0
    assert r_imp2["summary"]["skipped"] == 3
    assert r_imp2["summary"]["failed"] == 2
    dismissed_skip = next(r for r in r_imp2["results"] if r["reason"] == "previously_dismissed")
    assert dismissed_skip["title"] == "响应语言偏好"

    # 6. High-priority local_only project rule propagates to L3 without 403 or orphan L0 rows
    from context_hub.models import PrivacyRuleIn

    store.upsert_privacy_rule(
        PrivacyRuleIn(
            scope="project",
            match_value="priv-proj",
            default_tier="local_only",
            priority=10,
            description="Private project",
        )
    )
    priv_file = home / ".claude" / "projects" / "-Users-demo-code-priv-proj" / "memory" / "notes.md"
    _write_file(priv_file, "---\nname: 私有项目约定\ntype: project\n---\n仅在本机保留实验配置与内部压测结果。\n")
    disc_priv = discover_agent_memories(store, home_dir=home)
    priv_src = next(s for s in disc_priv["sources"] if s["project"] == "priv-proj")
    r_priv = import_agent_memories(store, source_keys=[priv_src["source_key"]], authorized=True, home_dir=home)
    assert r_priv["summary"]["added"] == 1
    assert r_priv["summary"]["failed"] == 0
    priv_mem_id = r_priv["results"][0]["memory_id"]
    with store._tx(False) as conn:
        pm_row = conn.execute("SELECT privacy_tier FROM memories WHERE id=?", (priv_mem_id,)).fetchone()
    assert pm_row["privacy_tier"] == "local_only"


def test_rec265_workbench_modal_and_external_badge_jsdom(tmp_path: Path) -> None:
    """JSDOM flow: open import modal from #agents, require explicit auth checkbox, display summary KPIs, render non-verified badge."""
    script = r"""
const fs = require('fs');
const { JSDOM } = require('jsdom');
const data = JSON.parse(fs.readFileSync(process.argv[1], 'utf-8'));

const dom = new JSDOM(data.html, {
  url: 'http://127.0.0.1:8765/#agents',
  runScripts: 'dangerously',
  pretendToBeVisual: true,
  beforeParse(win) {
    win.__errs = [];
    win.__importBodies = [];
    win.localStorage.setItem('rawmemory_quickstart_dismissed_v1', '1');
    win.addEventListener('error', (e) => win.__errs.push(String(e.message || e)));
    win.addEventListener('unhandledrejection', (e) => win.__errs.push(String(e.reason || e)));
    win.matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {} });
    win.fetch = async (url, init) => {
      const u = String(url);
      if (u.startsWith('/api/v1/connect/agent-memories/discover')) {
        return {
          ok: true, status: 200, json: async () => ({
            ok: true,
            agents: [{ agent_id: 'claude_code', agent_name: 'Claude Code', installed: true, source_count: 1, entry_count: 3, new_entry_count: 2 }],
            sources: [{
              source_key: 'agsrc_demo1',
              agent_id: 'claude_code',
              agent_name: 'Claude Code',
              memory_tier: 'project',
              tier_label: '项目记忆',
              project: 'alpha-app',
              display_path: '~/.claude/projects/alpha/memory/prefs.md',
              title: 'alpha-app · prefs',
              entry_count: 3,
              already_imported_count: 1,
              new_entry_count: 2,
              updated_at_ms: Date.now(),
              sample_titles: ['响应语言偏好', '发布流程规范'],
            }],
            totals: { agents_with_memories: 1, sources: 1, entries: 3, new_entries: 2, already_imported: 1 },
          }),
        };
      }
      if (u.startsWith('/api/v1/connect/agent-memories/import')) {
        win.__importBodies.push(JSON.parse(String(init.body || '{}')));
        return {
          ok: true, status: 200, json: async () => ({
            ok: true,
            summary: { added: 2, skipped: 1, conflict: 1, failed: 0, total_entries: 4, sources_processed: 1 },
            results: [
              { status: 'added', agent_id: 'claude_code', agent_name: 'Claude Code', project: 'alpha-app', title: '响应语言偏好', detail: '已导入' },
              { status: 'conflict', agent_id: 'claude_code', agent_name: 'Claude Code', project: 'alpha-app', title: '缩进规范', detail: '冲突待核' },
            ],
          }),
        };
      }
      return { ok: true, status: 200, json: async () => ({ clients: [], tools: [] }) };
    };
  }
});

const w = dom.window;
async function run() {
  const res = await w.eval(`(async () => {
    const tick = (ms = 40) => new Promise((r) => setTimeout(r, ms));
    STATE.agents = { clients: [], tools: [], connected_count: 0, installed_count: 1 };
    renderAgents();
    const openBtn = document.querySelector('[data-ag-action="open-memory-import"]');
    if (!openBtn) throw new Error('missing open-memory-import button');
    openBtn.click();
    await tick(60);

    const modalBefore = document.getElementById('agentMemoryImportModal');
    const runBtnBefore = modalBefore && modalBefore.querySelector('[data-ag-action="run-memory-import"]');
    const disabledBeforeAuth = Boolean(runBtnBefore && runBtnBefore.disabled);

    const authCb = document.getElementById('agImpAuthorizeCb');
    authCb.checked = true;
    authCb.dispatchEvent(new Event('change', { bubbles: true }));
    await tick(20);
    const runBtnAfter = document.querySelector('[data-ag-action="run-memory-import"]');
    const enabledAfterAuth = Boolean(runBtnAfter && !runBtnAfter.disabled);
    runBtnAfter.click();
    await tick(60);

    const modalResultText = (document.getElementById('agentMemoryImportModal') || {}).textContent || '';
    const kpiVals = Array.from(document.querySelectorAll('.ag-imp-kpi strong')).map((el) => el.textContent.trim());

    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    await tick(20);
    const closedByEsc = !document.getElementById('agentMemoryImportModal');

    // Verify Memory Atlas external badge renders as unverified (never "已核验")
    const fakeCur = _maNormalizeArtifact({
      id: 'mem_ext_1',
      artifact_type: 'memory',
      kind: 'preference',
      title: '外部推断偏好',
      body: '优先使用中文回复',
      scope: 'global',
      privacy_tier: 'shareable',
      trust_level: 'untrusted_external',
      curated_by: 'agent-import:claude_code',
      tags: ['agent:claude_code'],
      needs_review: false,
    }, 'memory');
    const drawerHtml = _maRenderArtifactDrawer(fakeCur, {});

    return {
      errs: window.__errs,
      disabledBeforeAuth,
      enabledAfterAuth,
      importBodies: window.__importBodies,
      kpiVals,
      hasConflictLabel: modalResultText.includes('冲突待核'),
      closedByEsc,
      drawerHasExternalChip: drawerHtml.includes('来自 Claude Code · 未核验'),
      drawerMarksVerified: drawerHtml.includes('已核验'),
    };
  })()`);
  console.log(JSON.stringify(res));
}
run().catch((e) => { console.error(e); process.exit(1); });
"""
    out = _run_jsdom_script(tmp_path, "rec265_ui", script)
    assert out["errs"] == [], f"Unexpected JSDOM errors: {out['errs']}"
    assert out["disabledBeforeAuth"] is True
    assert out["enabledAfterAuth"] is True
    assert out["importBodies"] == [{"authorized": True, "source_keys": ["agsrc_demo1"]}]
    assert out["kpiVals"] == ["2", "1", "1", "0"]
    assert out["hasConflictLabel"] is True
    assert out["closedByEsc"] is True
    assert out["drawerHasExternalChip"] is True
    assert out["drawerMarksVerified"] is False


def test_rec265_single_bullet_and_markdown_formatted_secrets_blocked(tmp_path: Path) -> None:
    """Single Markdown bullet, bold/tilde/code/table/CRLF/indented/heading-bullet secrets are blocked with zero preview leaks, zero ReDoS, and zero false positives."""
    import time

    from context_hub.privacy import detect_outbound_sensitive, redact_sensitive_text

    home = tmp_path / "home"
    hub_dir = tmp_path / "hub"
    store = HubStore(hub_dir)

    # Exact Codex real-device Layout A reproducer + all Markdown/JSON/table/indented/truncation/label variants
    codex_file = home / ".codex" / "memories" / "workflow.md"
    _write_file(
        codex_file,
        "## 提交前检查\n每次发布前必须验证构建产物签名与校验和。\n\n"
        "## 列表凭据\n- **api_key**: SYNTHTESTVAL99887766554433221100AABB\n\n"
        "## 粗体内冒号凭据\n- **api_key:** SYNTHTESTVAL11223344556677889900CCDD\n\n"
        "## 代码块凭据\n- `access_token` = `SYNTHTESTVALAABBCCDDEEFF001122334455`\n\n"
        "## JSON 凭据\n{\"client_secret\": \"SYNTHTESTVAL554433221100FFEEDDCCBBAA\"}\n\n"
        "## 表格凭据\n| 字段 | 值 | 环境 |\n|---|---|---|\n| **secret_key** | SYNTHTESTVAL0102030405060708090A0B0C | prod |\n\n"
        "## api_key\n>SYNTHTESTVALHEADINGBULLET1234567890\n\n"
        "## 删除线与下划线\n- ~~api_key~~: SYNTHTEST_A_B_C_D_E_F_G_H_I_J_K_L\n\n"
        "## 破折号凭据\n- **MY_API_KEY** — SYNTHTESTVALEMDASH1234567890ABCDEF\n\n"
        "## 围栏凭据\napi_key:\n```\nSYNTHTESTVALFENCED1234567890ABCDEF\n```\n\n"
        "## 缩进子项凭据\n- **api_key**:\n  - SYNTHTESTVALINDENT1234567890ABCDEF\n\n"
        "## 常见凭据标签\n"
        "- Remember for staging deployment to always pass api_key: SYNTHTESTVALTRUNC1234567890ABCDEF\n"
        "- AWS_SECRET_ACCESS_KEY: SYNTHTESTVALAWS1234567890ABCDEFGHIJ\n"
        "- Authorization: Bearer SYNTHTESTVALBEARER1234567890ABCDEF\n"
        "- **db_password**: SYNTHTESTVALPass9988\n"
        "- REDIS_PASSWORD=SYNTHTESTVALRedis9988\n",
    )

    disc = discover_agent_memories(store, home_dir=home)
    assert len(disc["sources"]) == 1
    src = disc["sources"][0]
    # Discovery previews must NEVER leak full or truncated synthetic credentials
    assert all("SYNTHTEST" not in t for t in src["sample_titles"])

    res = import_agent_memories(
        store,
        source_keys=[src["source_key"]],
        authorized=True,
        home_dir=home,
    )
    assert res["summary"]["added"] == 1
    assert res["summary"]["failed"] == 15
    assert res["summary"]["conflict"] == 0
    assert res["summary"]["skipped"] == 0
    # Blocked result titles must NEVER leak raw or truncated secret prefixes
    assert all("SYNTHTEST" not in str(r.get("title") or "") for r in res["results"])

    # Zero marker leakage anywhere in SQLite, L0 raw JSONL, or Markdown exports
    with store._tx(False) as conn:
        mem_leak = conn.execute(
            "SELECT COUNT(*) FROM memories WHERE title LIKE '%SYNTHTEST%' OR body LIKE '%SYNTHTEST%'"
        ).fetchone()[0]
        raw_leak = conn.execute(
            "SELECT COUNT(*) FROM raw_events WHERE title LIKE '%SYNTHTEST%' OR body_text LIKE '%SYNTHTEST%'"
        ).fetchone()[0]
    assert mem_leak == 0
    assert raw_leak == 0
    for fpath in hub_dir.rglob("*"):
        if fpath.is_file():
            assert b"SYNTHTEST" not in fpath.read_bytes(), f"Leaked secret in {fpath}"

    # Direct privacy.py detector, redactor, CRLF, non-false-positive, and ReDoS verification
    sample = "- **api_key**: SYNTHTESTVAL99887766554433221100AABB"
    assert "labeled_api_key" in detect_outbound_sensitive(sample)
    redacted, tags = redact_sensitive_text(sample)
    assert "SYNTHTESTVAL" not in redacted
    assert "labeled_api_key" in tags
    assert "labeled_api_key" in detect_outbound_sensitive("api_key:\r\nSYNTHTESTVAL99887766554433221100AABB")
    assert "unlock_passcode" in detect_outbound_sensitive("解锁口令:\r\ndemoPass99")
    assert "labeled_api_key" in detect_outbound_sensitive("- ~~api_key~~: SYNTHTESTVAL99887766554433221100AABB")
    assert "labeled_password" in detect_outbound_sensitive("password: SYNTHTESTVALPass9988")

    # False-positive guards: normal prose, Markdown HR, union types, snake_case code assignments
    assert detect_outbound_sensitive("Keep api_key inside encrypted Vault, not plain text.") == []
    assert detect_outbound_sensitive("api_key: [REDACTED:labeled_api_key]") == []
    assert detect_outbound_sensitive("## Vault Secret:\n--------------------------") == []
    assert detect_outbound_sensitive("| secret | authentication_method |") == []
    assert detect_outbound_sensitive('"api_key" | "oauth_client_credentials_flow"') == []
    assert detect_outbound_sensitive("access_token | refresh_token_expiration_ms") == []
    assert detect_outbound_sensitive("client_secret = resolved_client_secret") == []

    # ReDoS guard: pathological whitespace/pipe/quote inputs must complete in milliseconds
    from context_hub.agent_memory_import import _strip_md_for_secret_scan

    t0 = time.perf_counter()
    assert detect_outbound_sensitive("api_key:" + (" " * 50_000) + "!") == []
    assert detect_outbound_sensitive("解锁口令:" + (" " * 50_000) + "!") == []
    assert detect_outbound_sensitive("password:" + (" " * 50_000) + "!") == []
    _strip_md_for_secret_scan("|" + (" " * 50_000) + "\n")
    _strip_md_for_secret_scan((">" * 50_000) + "hello")
    assert (time.perf_counter() - t0) < 0.25
