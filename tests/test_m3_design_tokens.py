"""Tests for REC-145: Zero-Build Material Design 3 Tokens, Detached Sidebar, Single-Layer Containers & 4-Type Button Kit."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from context_eval.workbench import _render_workbench_html

_ASSETS_DIR = Path(__file__).resolve().parents[1] / "packages" / "eval" / "src" / "context_eval" / "workbench_assets"
_CSS_PATH = _ASSETS_DIR / "workbench.css"


def _find_jsdom_node_modules() -> Path | None:
    repo_root = Path(__file__).resolve().parents[1]
    direct = repo_root / "extensions" / "browser" / "node_modules"
    if (direct / "jsdom").exists():
        return direct
    try:
        res = subprocess.run(
            ["git", "rev-parse", "--git-common-dir"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            timeout=5.0,
        )
        if res.returncode == 0 and res.stdout.strip():
            common_git = Path(res.stdout.strip())
            if not common_git.is_absolute():
                common_git = (repo_root / common_git).resolve()
            cand = common_git.parent / "extensions" / "browser" / "node_modules"
            if (cand / "jsdom").exists():
                return cand
    except Exception:
        pass
    return None


def _extract_rule_block(css: str, selector: str) -> str:
    pattern = re.compile(rf"(?:^|\n)\s*{re.escape(selector)}\s*\{{([^}}]*)\}}", re.MULTILINE)
    matches = pattern.findall(css)
    assert matches, f"CSS rule block not found for selector: {selector}"
    return "\n".join(matches)


def test_m3_token_layer_light_dark_and_guards() -> None:
    css = _CSS_PATH.read_text(encoding="utf-8")

    # 1. Balanced braces & zero CDN / external assets
    assert css.count("{") == css.count("}"), "Unbalanced CSS braces in workbench.css"
    assert ".hidden { display: none !important; }" in css, "Global .hidden guard must be preserved verbatim"
    assert not re.search(
        r"https?://(?:fonts\.googleapis|fonts\.gstatic|cdn\.|unpkg\.com|cdn\.jsdelivr|cdnjs\.cloudflare|esm\.sh)",
        css,
        flags=re.IGNORECASE,
    ), "External CDN / webfont URLs are forbidden in local-first workbench.css"

    # 2. Core M3 --md-sys-* tokens defined for Light and Dark modes
    required_tokens = (
        "--md-sys-typescale-font-sans",
        "--md-sys-typescale-font-mono",
        "--md-sys-motion-ease-standard",
        "--md-sys-shape-corner-xs",
        "--md-sys-shape-corner-sm",
        "--md-sys-shape-corner-md",
        "--md-sys-shape-corner-lg",
        "--md-sys-shape-corner-xl",
        "--md-sys-shape-corner-full",
        "--md-sys-color-surface-base",
        "--md-sys-color-surface-card",
        "--md-sys-color-surface-sidebar",
        "--md-sys-color-surface-overlay",
        "--md-sys-color-surface-container",
        "--md-sys-color-surface-container-high",
        "--md-sys-color-primary",
        "--md-sys-color-on-primary",
        "--md-sys-color-secondary-container",
        "--md-sys-color-on-secondary-container",
        "--md-sys-color-error",
        "--md-sys-color-error-container",
        "--md-sys-color-error-outline",
        "--md-sys-elevation-1",
        "--md-sys-elevation-sidebar",
        "--md-sys-elevation-3",
        "--md-sys-card-highlight",
    )
    for tok in required_tokens:
        assert f"{tok}:" in css, f"Missing M3 token {tok} in workbench.css"

    # Verify Dark theme override defines core surface/color elevation tokens
    dark_match = re.search(r':root\[data-theme="dark"\]\s*\{([\s\S]*?)\n  \}', css)
    assert dark_match is not None, 'Missing :root[data-theme="dark"] token block'
    dark_block = dark_match.group(1)
    for dark_tok in (
        "--md-sys-color-surface-base: #111216",
        "--md-sys-color-surface-sidebar: #1A1D24",
        "--md-sys-color-surface-card: #1E212B",
        "--md-sys-color-primary: #A8C7FA",
        "--md-sys-card-highlight:",
    ):
        assert dark_tok in dark_block, f"Missing dark-mode M3 token {dark_tok!r}"

    # Verify backward-compatible aliases map cleanly to M3 tokens
    for alias in (
        "--bg: var(--md-sys-color-surface-base)",
        "--sidebar: var(--md-sys-color-surface-sidebar)",
        "--card: var(--md-sys-color-surface-card)",
        "--accent: var(--md-sys-color-primary)",
        "--accent-soft: var(--md-sys-color-secondary-container)",
        "--red: var(--md-sys-color-error)",
    ):
        assert alias in css, f"Missing M3 legacy alias {alias!r}"


def test_m3_four_type_button_primitives_and_harmonized_controls() -> None:
    css = _CSS_PATH.read_text(encoding="utf-8")

    # Type 1: Segmented Control
    seg_block = _extract_rule_block(css, ".md-seg")
    assert "height: 32px" in seg_block
    assert "--md-sys-color-surface-container-high" in seg_block
    assert ".md-seg-btn" in css and ".md-seg__btn" in css
    sub_seg = _extract_rule_block(css, ".sub-seg")
    assert "height: 32px" in sub_seg and "--md-sys-color-surface-container-high" in sub_seg

    # Type 2: Switch & Filter Chips
    sw_block = _extract_rule_block(css, ".md-switch")
    assert "width: 38px" in sw_block and "height: 22px" in sw_block
    chip_block = _extract_rule_block(css, ".md-chip")
    assert "--md-sys-shape-corner-xs" in chip_block and "height: 28px" in chip_block
    kind_flt = _extract_rule_block(css, ".kind-flt")
    assert "--md-sys-shape-corner-xs" in kind_flt
    ma_flt = _extract_rule_block(css, ".ma-filter-pill")
    assert "--md-sys-shape-corner-xs" in ma_flt

    # Type 3: 3-Tier Action Buttons (Filled / Tonal / Outlined / Text / Compact)
    btn_block = _extract_rule_block(css, ".md-btn")
    assert "height: 32px" in btn_block and "--md-sys-shape-corner-full" in btn_block
    for variant in (".md-btn--filled", ".md-btn--tonal", ".md-btn--outlined", ".md-btn--text", ".md-btn--compact"):
        assert variant in css, f"Missing M3 button primitive {variant}"
    pill_block = _extract_rule_block(css, ".pill")
    assert "height: 32px" in pill_block and "--md-sys-shape-corner-full" in pill_block
    act_btn = _extract_rule_block(css, ".act-btn")
    assert "height: 28px" in act_btn and "--md-sys-color-outline" in act_btn

    # Type 4: Isolated Destructive & Icon Button
    danger_block = _extract_rule_block(css, ".md-btn--danger")
    assert "--md-sys-color-error-outline" in danger_block and "--md-sys-color-error" in danger_block
    assert ".md-icon-btn" in css
    pill_danger = _extract_rule_block(css, ".pill.danger")
    assert "--md-sys-color-error-outline" in pill_danger


def test_detached_sidebar_single_layer_containers_and_macos_clearance() -> None:
    css = _CSS_PATH.read_text(encoding="utf-8")

    # 1. Detached Standalone Rounded Sidebar Container on Z0
    shell_block = _extract_rule_block(css, ".app-shell")
    assert "padding: 10px" in shell_block
    assert "column-gap: 10px" in shell_block
    assert "--md-sys-color-surface-base" in shell_block

    sb_block = _extract_rule_block(css, ".sidebar")
    assert "border-radius: var(--md-sys-shape-corner-lg)" in sb_block
    assert "--md-sys-color-surface-sidebar" in sb_block
    assert "--md-sys-elevation-sidebar" in sb_block
    assert "height: 100%" in sb_block

    sb_active = _extract_rule_block(css, ".sb-item.on")
    assert "--md-sys-color-secondary-container" in sb_active
    assert "box-shadow: none" in sb_active

    # 2. macOS Native Traffic-Light Clearance & Drag Region Preservation
    native_sb = _extract_rule_block(css, "body.native-macos .sb-head")
    assert "padding-top: 34px" in native_sb
    assert "-webkit-app-region: drag" in native_sb
    assert "-webkit-app-region: no-drag" in css
    assert "body.native-macos .ma-topbar" in css

    # 3. Strict Single-Layer Containers (ZERO 2-layer box-in-box nesting)
    diff_outer = _extract_rule_block(css, ".feed-diff-card")
    assert "background: transparent" in diff_outer and "border: 0" in diff_outer
    diff_item = _extract_rule_block(css, ".fd-item")
    assert "--md-sys-color-surface-card" in diff_item and "--card-shadow" in diff_item

    qs_step = _extract_rule_block(css, ".qs-step")
    assert "background: transparent" in qs_step and "border: 0" in qs_step

    ma_branch = _extract_rule_block(css, ".ma-branch")
    assert "background: transparent" in ma_branch and "border: 0" in ma_branch
    ma_leaf_list = _extract_rule_block(css, ".ma-leaf-list")
    assert "--md-sys-color-surface-card" in ma_leaf_list and "--card-shadow" in ma_leaf_list

    prov_sec = _extract_rule_block(css, 'section.list[aria-label="原文溯源"]')
    assert "background: transparent" in prov_sec and "border: 0" in prov_sec
    ep_card = _extract_rule_block(css, ".ma-ep-card")
    assert "background: transparent" in ep_card and "border: 0" in ep_card
    ev_card = _extract_rule_block(css, ".ma-ev-card")
    assert "--md-sys-color-surface-card" in ev_card and "--card-shadow" in ev_card


def test_m3_workbench_jsdom_zero_errors_and_theme_rendering(tmp_path: Path) -> None:
    node_bin = shutil.which("node")
    jsdom_dir = _find_jsdom_node_modules()
    assert node_bin, "node binary required for JSDOM M3 smoke test"
    assert jsdom_dir is not None, "jsdom package required under extensions/browser/node_modules"

    wb_html = _render_workbench_html()
    assert "--md-sys-color-surface-base" in wb_html
    assert ".md-btn--filled" in wb_html

    payload_path = tmp_path / "m3_html.json"
    payload_path.write_text(json.dumps({"html": wb_html}), encoding="utf-8")

    script = r"""
const fs = require('fs');
const { JSDOM } = require('jsdom');
const data = JSON.parse(fs.readFileSync(process.argv[1], 'utf-8'));

const dom = new JSDOM(data.html, {
  url: 'http://127.0.0.1:8765/#today',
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
      if (u.startsWith('/api/timeline/memory')) return ok({ items: [], summary: {} });
      if (u.startsWith('/api/memory/atlas')) return ok({ memories: [], decisions: [], summary: {}, user_profile: {}, project_profiles: {} });
      if (u.startsWith('/api/channels/status')) return ok({ channels: [], im_sessions: [], doctors: {} });
      if (u.startsWith('/api/agents/status')) return ok({ clients: [], connected_count: 0, installed_count: 0 });
      if (u.startsWith('/api/plugins')) return ok({ plugins: [] });
      if (u.startsWith('/api/vault/status')) return ok({ unlocked: false, pending_requests: [], pending_requests_count: 0 });
      return ok({});
    };
  },
});

setTimeout(() => {
  const doc = dom.window.document;
  if (!doc.querySelector('.app-shell') || !doc.querySelector('.sidebar') || !doc.querySelector('.app-main')) {
    throw new Error('Core detached sidebar shell elements missing');
  }
  // Toggle light & dark themes via real Workbench applyTheme()
  dom.window.eval('STATE.theme = "dark"; applyTheme();');
  if (doc.documentElement.getAttribute('data-theme') !== 'dark') {
    throw new Error('Expected data-theme="dark" after applyTheme()');
  }
  dom.window.eval('STATE.theme = "light"; applyTheme();');
  if (doc.documentElement.getAttribute('data-theme') !== 'light') {
    throw new Error('Expected data-theme="light" after applyTheme()');
  }
  if (dom.window.__errs.length) {
    console.error('Runtime errors:', dom.window.__errs);
    process.exit(1);
  }
}, 120);
"""

    env = os.environ.copy()
    existing_np = env.get("NODE_PATH", "")
    env["NODE_PATH"] = f"{jsdom_dir}{os.pathsep}{existing_np}" if existing_np else str(jsdom_dir)
    res = subprocess.run(
        [node_bin, "-e", script, str(payload_path)],
        capture_output=True,
        text=True,
        env=env,
        timeout=25.0,
    )
    assert res.returncode == 0, f"M3 JSDOM test failed:\nSTDOUT: {res.stdout}\nSTDERR: {res.stderr}"
