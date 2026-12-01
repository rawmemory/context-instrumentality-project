"""Engineering & Architecture Guard Tests (modeled on Magpie's invariant guard suite).

Enforces:
  1. Localhost Security Middleware: blocks DNS rebinding (`Host`), `Origin: null`, and cross-origin API calls,
     while permitting loopback and restricting browser extensions strictly to `/api/v2/*` & `/api/channels/browser/*`.
  2. Atomic I/O & Fail-Closed Config Reads: malformed JSON fails closed and preserves a `.corrupt-*` backup.
  3. Core Platform Neutrality & macOS Shell Regression Guards: zero third-party IM strings in core & desktop shell,
     and required AppKit drag/edit hooks remain wired in `RawMemoryApp`.
  4. Modular Workbench Assets: every `.js` module passes `node --check` and serves cleanly via `/assets/*`.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from context_collectors.browser import load_browser_config, save_browser_config
from context_collectors.chat import load_chat_allowlist, save_chat_allowlist
from context_eval.plugin_manager import PluginManager
from context_eval.workbench import _ASSETS_DIR, _WORKBENCH_JS_MODULES, create_workbench_app
from context_hub.atomic_io import atomic_write_json, read_json_dict_safe
from context_hub.store import HubStore

_REPO_ROOT = Path(__file__).resolve().parent.parent


def test_localhost_security_middleware_blocks_dns_rebinding_and_cross_origin(tmp_path: Path) -> None:
    hub_dir = tmp_path / "hub_sec"
    HubStore(hub_dir)
    client = TestClient(create_workbench_app(hub_dir))

    # 1. DNS rebinding Host headers MUST be blocked with 403
    for bad_host in ("evil.com", "evil.com:8765", "127.0.0.1.nip.io:8765", "attacker.localhost:8765"):
        r = client.get("/api/v2/health", headers={"Host": bad_host})
        assert r.status_code == 403, f"Expected 403 for Host={bad_host}, got {r.status_code}"

    # 2. Loopback Host headers MUST pass and expose engine_host_mode
    for ok_host in ("127.0.0.1:8765", "localhost:8765", "[::1]:8765"):
        r = client.get("/api/v2/health", headers={"Host": ok_host})
        assert r.status_code == 200, f"Expected 200 for Host={ok_host}, got {r.status_code}"
        assert r.json().get("engine_host_mode") in {"standalone", "app-owned"}

    # 3. Origin: null (sandboxed iframe / file://) & external Origin MUST be rejected on /api/*
    for bad_origin in ("null", "https://evil.com", "http://sub.localhost:8765"):
        r_pl = client.get("/api/plugins", headers={"Origin": bad_origin})
        assert r_pl.status_code == 403, f"Expected 403 for Origin={bad_origin}"
        r_v = client.get("/api/vault/status", headers={"Origin": bad_origin})
        assert r_v.status_code == 403

    # 4. Browser extension Origin is allowed ONLY on /api/v2/* and /api/channels/browser/*
    ext_origin = "chrome-extension://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    assert client.get("/api/v2/health", headers={"Origin": ext_origin}).status_code == 200
    assert client.get("/api/channels/browser/config", headers={"Origin": ext_origin}).status_code == 200
    assert client.get("/api/vault/status", headers={"Origin": ext_origin}).status_code == 403
    assert client.get("/api/plugins", headers={"Origin": ext_origin}).status_code == 403

    # 5. Loopback Origin works everywhere
    assert client.get("/api/plugins", headers={"Origin": "http://127.0.0.1:8765"}).status_code == 200
    assert client.get("/api/vault/status", headers={"Origin": "http://localhost:8765"}).status_code == 200


def test_atomic_io_and_corrupt_json_fail_closed_backup(tmp_path: Path) -> None:
    # 1. Atomic write leaves zero temp artifacts and round-trips cleanly
    cfg = tmp_path / "sample.json"
    atomic_write_json(cfg, {"k": "v", "num": 42})
    data, corrupt = read_json_dict_safe(cfg)
    assert corrupt is False
    assert data == {"k": "v", "num": 42}
    assert not list(tmp_path.glob("*.tmp"))

    # 2. Malformed chat_allowlist.json MUST fail closed (empty allow_sessions) AND preserve a .corrupt-* backup
    al_path = tmp_path / "chat_allowlist.json"
    al_path.write_text("{broken json!!!", encoding="utf-8")
    loaded_al = load_chat_allowlist(al_path)
    assert loaded_al["allow_sessions"] == []
    backups = list(tmp_path.glob("chat_allowlist.json.corrupt-*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == "{broken json!!!"

    # Saving after recovery writes cleanly atomically
    save_chat_allowlist(al_path, {**loaded_al, "allow_sessions": ["sess_1"]})
    assert load_chat_allowlist(al_path)["allow_sessions"] == ["sess_1"]

    # 3. Malformed browser_config.json & PluginManager state.json also fail closed with backup
    br_path = tmp_path / "browser_config.json"
    br_path.write_text("not-json", encoding="utf-8")
    br_loaded = load_browser_config(br_path)
    assert br_loaded["blocked_domains"] == []
    assert list(tmp_path.glob("browser_config.json.corrupt-*"))
    save_browser_config(br_path, {**br_loaded, "blocked_domains": ["example.com"]})
    assert load_browser_config(br_path)["blocked_domains"] == ["example.com"]

    pm = PluginManager(tmp_path / "pm_root")
    pm._ensure_dirs()
    pm.state_path.write_text("{corrupt", encoding="utf-8")
    st = pm._load_state()
    assert st["enabled"] == {}
    assert list(pm.state_path.parent.glob(f"{pm.state_path.name}.corrupt-*"))


def test_core_platform_neutrality_and_macos_shell_guards() -> None:
    forbidden = re.compile(r"(?:wechat|微信|com\.tencent\.|feishu|飞书|\blark\b|telegram)", re.IGNORECASE)
    files_to_check: list[Path] = [
        _REPO_ROOT / "packages/eval/src/context_eval/workbench.py",
        _REPO_ROOT / "packages/eval/src/context_eval/workbench_channels_vault.py",
        _REPO_ROOT / "packages/eval/src/context_eval/security.py",
        _REPO_ROOT / "packages/eval/src/context_eval/plugin_manager.py",
        *_ASSETS_DIR.iterdir(),
        *(_REPO_ROOT / "native/RawMemoryApp/Sources/RawMemoryApp").glob("*.swift"),
    ]
    for path in files_to_check:
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        m = forbidden.search(text)
        assert m is None, f"Core neutrality violation in {path.relative_to(_REPO_ROOT)}: matched {m.group(0)!r}"

    # macOS Desktop AppKit drag, Edit menu, app-owned TCC lifecycle & native EventKit regression guards
    wb_swift = (_REPO_ROOT / "native/RawMemoryApp/Sources/RawMemoryApp/WorkbenchWebView.swift").read_text(
        encoding="utf-8"
    )
    app_swift = (_REPO_ROOT / "native/RawMemoryApp/Sources/RawMemoryApp/App.swift").read_text(encoding="utf-8")
    eng_swift = (_REPO_ROOT / "native/RawMemoryApp/Sources/RawMemoryApp/EngineManager.swift").read_text(
        encoding="utf-8"
    )
    cal_swift = (_REPO_ROOT / "native/RawMemoryApp/Sources/RawMemoryApp/NativeCalendarSensor.swift").read_text(
        encoding="utf-8"
    )
    build_sh = (_REPO_ROOT / "native/RawMemoryApp/scripts/build_app.sh").read_text(encoding="utf-8")
    assert "TitlebarDragNSView" in wb_swift
    assert "performDrag(with:" in wb_swift
    assert '"windowDrag"' in wb_swift
    assert '"nativeAction"' in wb_swift
    assert "installStandardEditMenuIfNeeded" in app_swift
    assert "rawMemoryReloadWorkbench" in app_swift
    assert "RAW_MEMORY_NATIVE_HOST" in eng_swift
    assert "EKEventStore" in cal_swift
    assert "requestFullAccessToEvents" in cal_swift
    assert "NSCalendarsFullAccessUsageDescription" in build_sh
    assert "NSRemindersFullAccessUsageDescription" in build_sh


def test_workbench_modular_assets_syntax_and_serving(tmp_path: Path) -> None:
    # 1. Every modular JS asset MUST pass `node --check`
    if shutil.which("node"):
        for name in _WORKBENCH_JS_MODULES:
            asset = _ASSETS_DIR / name
            assert asset.is_file(), f"Missing workbench JS module: {name}"
            subprocess.run(["node", "--check", str(asset)], check=True, timeout=10.0)

    # 2. Assets serve cleanly via /assets/* and block path traversal
    hub_dir = tmp_path / "hub_assets"
    HubStore(hub_dir)
    client = TestClient(create_workbench_app(hub_dir))

    r_css = client.get("/assets/workbench.css")
    assert r_css.status_code == 200
    assert "text/css" in r_css.headers["content-type"]

    for name in _WORKBENCH_JS_MODULES:
        r_js = client.get(f"/assets/{name}")
        assert r_js.status_code == 200
        assert "javascript" in r_js.headers["content-type"]

    assert client.get("/assets/nonexistent.js").status_code == 404
    assert client.get("/assets/..%2Fworkbench.py").status_code == 404

    # Modular HTML mode emits external <script src="/assets/..."> references cleanly
    r_mod = client.get("/?modular=1")
    assert r_mod.status_code == 200
    assert '<link rel="stylesheet" href="/assets/workbench.css" />' in r_mod.text
    assert '<script src="/assets/channels.js"></script>' in r_mod.text
