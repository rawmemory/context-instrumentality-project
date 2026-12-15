"""Tests for Open Skills Library (Markdown Viewer / 1-Click Copy / Custom Import) & 4-Step Onboarding."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from context_eval.workbench import _render_workbench_html, create_workbench_app
from context_hub.curation_rules import BUILTIN_SKILL_IDS


def test_all_builtin_skills_bundled_in_sync() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    for sid in BUILTIN_SKILL_IDS:
        repo_f = repo_root / "skills" / sid / "SKILL.md"
        bundled_f = repo_root / "packages" / "hub" / "src" / "context_hub" / "bundled_skills" / sid / "SKILL.md"
        assert repo_f.is_file(), f"Missing repo skill: {repo_f}"
        assert bundled_f.is_file(), f"Missing bundled skill: {bundled_f}"
        assert repo_f.read_text(encoding="utf-8") == bundled_f.read_text(encoding="utf-8")


def test_open_skills_library_crud_security_and_download(tmp_path: Path) -> None:
    app = create_workbench_app(tmp_path, enable_plugin_scheduler=False)
    client = TestClient(app)

    # 1. List all built-in skills cleanly
    r_list = client.get("/api/v1/skills")
    assert r_list.status_code == 200
    data = r_list.json()
    assert data["ok"] is True
    assert data["builtin_count"] == len(BUILTIN_SKILL_IDS) == 5
    assert "audio-narrative" in BUILTIN_SKILL_IDS
    assert data["custom_count"] == 0
    ids = [it["id"] for it in data["items"]]
    assert ids == list(BUILTIN_SKILL_IDS)
    cur = next(it for it in data["items"] if it["id"] == "context-curator")
    assert "model_policy" in cur and len(cur["frontmatter_props"]) >= 2

    # 2. Create a user custom Skill (zero vendor lock-in)
    custom_md = "---\nname: weekly-digest\ndescription: Custom weekly product review\n---\n\n# Weekly Digest\n\n1. Recall recent decisions.\n"
    r_create = client.post("/api/v1/skills", json={"markdown": custom_md})
    assert r_create.status_code == 200
    assert r_create.json()["skill"]["id"] == "weekly-digest"
    assert r_create.json()["skill"]["kind"] == "custom"

    # Reject duplicate custom slug & built-in overwrite on POST create
    assert client.post("/api/v1/skills", json={"slug": "weekly-digest", "markdown": custom_md}).status_code == 400
    assert client.post("/api/v1/skills", json={"slug": "raw-memory", "markdown": custom_md}).status_code == 400

    # Reject path traversal & flag-like slugs
    assert client.post("/api/v1/skills", json={"slug": "../evil", "markdown": custom_md}).status_code == 400
    assert client.post("/api/v1/skills", json={"slug": "--bad", "markdown": custom_md}).status_code == 400

    # Reject malformed YAML frontmatter before saving (both PUT and slug-less POST)
    bad_yaml = "---\nname: broken\nmodel_policy: [unclosed\n---\n\n# Body\n"
    assert client.put("/api/v1/skills/context-curator", json={"markdown": bad_yaml}).status_code == 400
    assert not (tmp_path / "skills" / "context-curator" / "SKILL.md").exists()
    r_bad_post = client.post("/api/v1/skills", json={"markdown": bad_yaml})
    assert r_bad_post.status_code == 400
    assert "YAML" in r_bad_post.json()["detail"]

    # 3. Edit built-in Skill override + download + reset back to default
    edited_md = "---\nname: raw-memory\nversion: '1.1'\n---\n\n# Custom Recall Guide\n"
    r_put = client.put("/api/v1/skills/raw-memory", json={"markdown": edited_md})
    assert r_put.status_code == 200
    assert r_put.json()["skill"]["is_user_override"] is True

    r_dl = client.get("/api/v1/skills/raw-memory/download")
    assert r_dl.status_code == 200
    assert "text/markdown" in r_dl.headers["content-type"]
    assert r_dl.headers.get("x-content-type-options") == "nosniff"
    assert "raw-memory-SKILL.md" in r_dl.headers["content-disposition"]
    assert "# Custom Recall Guide" in r_dl.text

    # Built-in cannot be deleted, only reset
    assert client.delete("/api/v1/skills/raw-memory").status_code == 400
    r_reset = client.post("/api/v1/skills/raw-memory/reset")
    assert r_reset.status_code == 200
    assert r_reset.json()["skill"]["is_user_override"] is False

    # 4. Delete custom Skill cleanly
    r_del = client.delete("/api/v1/skills/weekly-digest")
    assert r_del.status_code == 200
    assert r_del.json()["deleted"] == "weekly-digest"
    assert client.get("/api/v1/skills").json()["custom_count"] == 0


def test_onboarding_state_existing_user_guard_and_quick_intro(tmp_path: Path, monkeypatch) -> None:
    # Ensure host's own connected agents do not leak into isolated tmp_path test
    monkeypatch.setattr(
        "context_eval.workbench_skills_onboarding.get_agents_connect_status",
        lambda *_a, **_kw: {"connected_count": 0, "installed_count": 1, "clients": []},
    )
    app = create_workbench_app(tmp_path, enable_plugin_scheduler=False)
    client = TestClient(app)

    # 1. Brand-new empty user automatically sees onboarding (`should_auto_show: True`)
    st0 = client.get("/api/v1/onboarding/state").json()
    assert st0["ok"] is True
    assert st0["should_auto_show"] is True
    assert st0["completed"] is False
    assert st0["current_step"] == 1
    assert st0["summary"]["skills_count"] >= 4

    # 2. Progress step persistence
    p2 = client.post("/api/v1/onboarding/state", json={"current_step": 3}).json()
    assert p2["current_step"] == 3
    assert client.get("/api/v1/onboarding/state").json()["current_step"] == 3

    # 3. 20-second quick intro seeds real evidence-backed memories (empty body rejected)
    assert client.post("/api/v1/onboarding/quick-intro", json={}).status_code == 400
    qi = client.post(
        "/api/v1/onboarding/quick-intro",
        json={
            "role": "产品工程师",
            "preferences": "沟通直给结论，UI 改版先看可视化参考稿",
            "projects": "Raw Memory 本地记忆中枢",
        },
    )
    assert qi.status_code == 200
    qi_data = qi.json()
    assert qi_data["ok"] is True
    assert qi_data["created_count"] == 3
    titles = [m["title"] for m in qi_data["memories"]]
    assert titles == ["当前身份与关注方向", "协作与回答偏好", "当前重点推进项目"]
    for m in qi_data["memories"]:
        assert m["title"] != m["body"]

    # 4. Mid-flow fresh user (explicitly_saved=True) keeps should_auto_show=True until completing Step 4
    st1 = client.get("/api/v1/onboarding/state").json()
    assert st1["summary"]["active_memories"] >= 3
    assert st1["should_auto_show"] is True

    # 5. Explicitly marking completed persists cleanly and disables auto-show
    done = client.post("/api/v1/onboarding/state", json={"completed": True, "current_step": 4}).json()
    assert done["completed"] is True
    assert client.get("/api/v1/onboarding/state").json()["should_auto_show"] is False

    # 6. Pre-existing user (never saved onboarding state, already has connected agents) is never auto-interrupted
    existing_dir = tmp_path / "existing_user"
    monkeypatch.setattr(
        "context_eval.workbench_skills_onboarding.get_agents_connect_status",
        lambda *_a, **_kw: {"connected_count": 1, "installed_count": 1, "clients": []},
    )
    existing_client = TestClient(create_workbench_app(existing_dir, enable_plugin_scheduler=False))
    st_existing = existing_client.get("/api/v1/onboarding/state").json()
    assert st_existing["completed"] is True
    assert st_existing["should_auto_show"] is False


def test_skills_tab_structure_map_and_onboarding_ui_jsdom(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    jsdom_dir = repo_root / "extensions" / "browser" / "node_modules"
    if not (jsdom_dir / "jsdom").is_dir():
        common = subprocess.run(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            cwd=repo_root, text=True, capture_output=True, check=True, timeout=5,
        )
        jsdom_dir = Path(common.stdout.strip()).parent / "extensions" / "browser" / "node_modules"
    assert (jsdom_dir / "jsdom").is_dir(), "Install jsdom with npm ci in extensions/browser"

    html = _render_workbench_html()
    html_path = tmp_path / "wb_skills_ob.html"
    html_path.write_text(html, encoding="utf-8")

    script = r"""
const fs = require('fs');
const { JSDOM } = require('jsdom');
const html = fs.readFileSync(process.argv[1], 'utf8');
const errs = [];
const dom = new JSDOM(html, {
  url: 'http://127.0.0.1:8765/#agents',
  runScripts: 'dangerously',
  pretendToBeVisual: true,
  beforeParse(win) {
    win.localStorage.setItem('rawmemory_quickstart_dismissed_v1', '1');
    win.addEventListener('error', (e) => errs.push(String(e.message || e)));
    win.addEventListener('unhandledrejection', (e) => errs.push(String(e.reason || e)));
    win.matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {} });
    win.fetch = mockFetch;
  },
});
const w = dom.window;
async function mockFetch(url) {
  const u = String(url);
  if (u.includes('/api/v1/skills')) {
    return {
      ok: true, status: 200,
      json: async () => ({
        ok: true,
        skills_dir: '/tmp/skills',
        builtin_count: 4,
        custom_count: 0,
        connected_clients: [{ id: 'antigravity', name: 'Antigravity' }],
        items: [
          {
            id: 'context-curator', name: 'context-curator', title: '记忆整理', summary: '目标驱动整理',
            version: '3.0', kind: 'builtin', is_user_override: false, can_reset: false, can_delete: false,
            rel_path: 'skills/context-curator/SKILL.md', source_path: '/tmp/skills/context-curator/SKILL.md',
            synced_clients: [{ id: 'antigravity', name: 'Antigravity' }],
            frontmatter_props: [
              { key: 'name', value: 'context-curator' },
              { key: 'description', value: 'Use `raw-memory` CLI (`recall`)' },
            ],
            body_markdown: '# Title\n\n> Safe quote\n\n1. **Rule** with `code` and <img src=x onerror=alert(1)> and [click](https://example.com/`x`)\n\n```bash\nraw-memory recall test\n```',
            raw_markdown: '---\nname: context-curator\n---\n# Title\n',
          },
          {
            id: 'raw-memory', name: 'raw-memory', title: 'AI 召回', summary: 'CLI Skill',
            version: '1.0', kind: 'builtin', is_user_override: false, can_reset: false, can_delete: false,
            rel_path: 'skills/raw-memory/SKILL.md', source_path: '/tmp/skills/raw-memory/SKILL.md',
            synced_clients: [], frontmatter_props: [], body_markdown: '# CLI', raw_markdown: '# CLI',
          },
        ],
      }),
    };
  }
  if (u.includes('/api/v1/onboarding/state')) {
    return {
      ok: true, status: 200,
      json: async () => ({
        ok: true, completed: false, dismissed: false, current_step: 1, should_auto_show: true,
        summary: { active_memories: 0, total_events: 5, ai_chat_events: 5, connected_agents: 0, skills_count: 4, curator_default_goal: '默认目标' },
      }),
    };
  }
  return { ok: true, status: 200, json: async () => ({}), text: async () => '{}' };
}

setTimeout(async () => {
  // 1. Verify Connect Agents hides 3-node structure diagram by default (REC-258), reveals it inside `? 工作原理`, and renders Skills tab cleanly
  w.eval('STATE').agents = { connected_count: 1, installed_count: 1, clients: [{ id: 'antigravity', name: 'Antigravity', installed: true, connected: true }], tools: [], visibility: {}, dream_status: {} };
  await w.loadSkillsLibrary(true);
  w._getChubState().tab = 'skills';
  w.renderAgents();
  const agEl = w.document.getElementById('tab-agents');
  const archHiddenAtRest = !agEl.querySelector('.chub-arch-map');
  agEl.querySelector('[data-ag-action="toggle-how"]')?.click();
  const hasArchMap = archHiddenAtRest && Boolean(agEl.querySelector('.chub-arch-map'));
  const hasCopyBtn = agEl.textContent.includes('复制 Markdown');
  const hasCreateBtn = agEl.textContent.includes('+ 新建 / 导入');
  const hasLocalizedFmKey = agEl.textContent.includes('标识') && agEl.textContent.includes('用途说明');
  const hasInlineCodeInFm = Boolean(agEl.querySelector('.skc-fm-v code.skc-inline-code'));
  const hasXssImg = Boolean(agEl.querySelector('img[onerror]'));
  const hasCorruptAnchor = Boolean(agEl.querySelector('a[href*="<code"]'));
  const hasRenderedCode = Boolean(agEl.querySelector('.skc-code-pre'));

  // 2. Verify Onboarding 4-step overlay opens cleanly, toggles body.has-ob-open, & exposes Skills in Step 1, Step 3, Step 4
  await w.openOnboardingOverlay(1);
  const obEl = w.document.getElementById('onboardingOverlay');
  const obBodyClassOpen = w.document.body.classList.contains('has-ob-open');
  const obHasBrandSvg = Boolean(obEl.querySelector('.ob-brand-pill svg'));
  const obStep1HasSkill = obEl.textContent.includes('SKILL.md');
  w.setOnboardingStep(3);
  const obStep3HasCopySkill = Boolean(obEl.querySelector('[data-ob-action="copy-skill"]'));
  w.setOnboardingStep(4);
  const obStep4HasExtract = Boolean(obEl.querySelector('[data-ob-action="run-first-extract"]'));
  w.closeOnboardingOverlay(false);
  const obBodyClassClosed = !w.document.body.classList.contains('has-ob-open');

  console.log(JSON.stringify({
    errs, hasArchMap, hasCopyBtn, hasCreateBtn, hasLocalizedFmKey, hasInlineCodeInFm,
    hasXssImg, hasCorruptAnchor, hasRenderedCode,
    obBodyClassOpen, obBodyClassClosed, obHasBrandSvg,
    obStep1HasSkill, obStep3HasCopySkill, obStep4HasExtract,
  }));
  process.exit(0);
}, 120);
"""
    env = {**os.environ, "NODE_PATH": str(jsdom_dir)}
    proc = subprocess.run(["node", "-e", script, str(html_path)], capture_output=True, text=True, env=env, timeout=30.0)
    assert proc.returncode == 0, f"JSDOM failed:\n{proc.stdout}\n{proc.stderr}"
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["errs"] == []
    assert out["hasArchMap"] is True
    assert out["hasCopyBtn"] is True
    assert out["hasCreateBtn"] is True
    assert out["hasLocalizedFmKey"] is True
    assert out["hasInlineCodeInFm"] is True
    assert out["hasXssImg"] is False
    assert out["hasCorruptAnchor"] is False
    assert out["hasRenderedCode"] is True
    assert out["obBodyClassOpen"] is True
    assert out["obBodyClassClosed"] is True
    assert out["obHasBrandSvg"] is True
    assert out["obStep1HasSkill"] is True
    assert out["obStep3HasCopySkill"] is True
    assert out["obStep4HasExtract"] is True
