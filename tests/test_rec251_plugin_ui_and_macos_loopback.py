"""Regression tests for REC-251: Plugin marketplace SemVer prerelease comparison,
failed action toast wording, HTTP error handling in registry/verify/validate UI actions,
and macOS RawMemoryApp loopback URLSession proxy bypass.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[1]
_AGENTS_PLUGINS_JS = _REPO_ROOT / "packages/eval/src/context_eval/workbench_assets/agents_plugins.js"
_ENGINE_SWIFT = _REPO_ROOT / "native/RawMemoryApp/Sources/RawMemoryApp/EngineManager.swift"
_VAULT_SWIFT = _REPO_ROOT / "native/RawMemoryApp/Sources/RawMemoryApp/VaultApprovalManager.swift"


@pytest.mark.skipif(shutil.which("node") is None, reason="node binary required for JS behavioral test")
def test_agents_plugins_semver_and_error_handling_in_node() -> None:
    script = r"""
const fs = require("fs");
const vm = require("vm");
const assert = require("assert");

const src = fs.readFileSync(process.argv[1], "utf8");
const toasts = [];
let reloadCalls = 0;
let loadPluginsCalls = 0;
let renderCalls = 0;
let mockFetchImpl = null;

const sandbox = {
  console,
  STATE: {
    plugins: {
      registries: [
        { url: "https://reg-a.example/registry.json", name: "RegA" },
        { url: "https://reg-b.example/registry.json", name: "RegB" },
      ],
      plugins: [],
    },
    pluginRegistryCatalogs: {
      "https://reg-a.example/registry.json": {
        name: "RegA",
        plugins: [{ id: "demo.conn", version: "0.2.0-beta.1", name: "Demo" }],
      },
      "https://reg-b.example/registry.json": {
        name: "RegB",
        plugins: [{ id: "demo.conn", version: "0.2.0", name: "Demo" }],
      },
    },
    pluginRegistryErrors: {},
    pluginVerifyResult: { ok: true, sentinel: "keep-verify" },
    pluginValResult: { ok: true, sentinel: "keep-val" },
  },
  document: {
    getElementById(id) {
      if (id === "plugAuthorDir") return { value: "/tmp/demo-plugin" };
      return null;
    },
    addEventListener() {},
  },
  showToast(msg) { toasts.push(String(msg)); },
  async reloadAll() { reloadCalls += 1; },
  async loadPlugins() { loadPluginsCalls += 1; },
  renderPlugins() { renderCalls += 1; },
  fetch(url, opts) { return mockFetchImpl(url, opts); },
  encodeURIComponent,
};
vm.createContext(sandbox);
vm.runInContext(src, sandbox);

// 1. SemVer 2.0 + PEP 440 prerelease ordering
const cmp = sandbox._cmpSemver;
assert.strictEqual(cmp("0.2.0", "0.2.0-beta.1"), 1);
assert.strictEqual(cmp("0.2.0-beta.1", "0.2.0"), -1);
assert.strictEqual(cmp("0.2.0-beta.2", "0.2.0-beta.1"), 1);
assert.strictEqual(cmp("0.2.0-beta.10", "0.2.0-beta.2"), 1);
assert.strictEqual(cmp("0.2.0-beta10", "0.2.0-beta2"), 1);
assert.strictEqual(cmp("0.2.0-rc.1", "0.2.0-beta.2"), 1);
assert.strictEqual(cmp("0.2.0-beta.1", "0.2.0-alpha.9"), 1);
assert.strictEqual(cmp("0.5.0b8", "0.5.0-beta.8"), 0);
assert.strictEqual(cmp("0.5.0", "0.5.0b8"), 1);
assert.strictEqual(cmp("0.2.0+build.1", "0.2.0+build.2"), 0);
assert.strictEqual(cmp("v1.0.0", "1.0.0"), 0);
assert.strictEqual(cmp("0.2.0-beta.1", "0.2.0-beta"), 1);
assert.strictEqual(cmp("1.0.0-alpha", "1.0.0-alpha.1"), -1);
assert.strictEqual(cmp("0.2.0-0.3.7", "0.2.0-x.7.z.92"), -1);
assert.strictEqual(cmp("0.2.0-dev.1", "0.2.0-alpha.1"), -1);
assert.strictEqual(cmp("0.2.0-dev.1", "0.2.0-beta.9"), -1);
assert.strictEqual(cmp("0.5.0.dev1", "0.5.0"), -1);
assert.strictEqual(cmp("0.5.0.dev2", "0.5.0.dev1"), 1);
assert.strictEqual(cmp("0.5.0.dev1", "0.5.0-rc.1"), -1);
assert.strictEqual(cmp("0.5.0.rc1", "0.5.0"), -1);
assert.strictEqual(cmp("0.5.0.b8", "0.5.0"), -1);
assert.strictEqual(cmp("0.5.0beta", "0.5.0"), -1);
assert.strictEqual(cmp("1.2.3foo", "1.2.3"), -1);
assert.strictEqual(cmp("1.2.3b1-dev", "1.2.3"), -1);
assert.strictEqual(cmp("1.0.0-a", "1.0.0-aa"), -1);
assert.strictEqual(cmp("1.0.0-b", "1.0.0-bar"), -1);
assert.strictEqual(cmp("0.2.0-dev.1", "0.2.0-beta.1"), -1);
assert.strictEqual(cmp("0.2.0-beta.1", "0.2.0-canary.1"), -1);
assert.strictEqual(cmp("0.2.0-dev.1", "0.2.0-canary.1"), -1);
assert.strictEqual(cmp("0.2.0-canary.1", "0.2.0-dev.1"), 1);
assert.strictEqual(cmp(null, ""), 0);
assert.strictEqual(cmp("0.1.0", null), 1);

// Marketplace picks stable 0.2.0 over prerelease 0.2.0-beta.1
const items = sandbox._collectMarketplaceItems();
assert.strictEqual(items.length, 1);
assert.strictEqual(items[0].version, "0.2.0");

async function runAsyncChecks() {
  // 2. Failed runPluginAction must NOT say "正常" when status="ok" or empty
  toasts.length = 0;
  mockFetchImpl = async () => ({
    ok: false,
    status: 500,
    async json() { return { ok: false, status: "ok", detail: "" }; },
  });
  await sandbox.runPluginAction("demo.conn", "sync", "立即同步");
  const lastErrToast = toasts[toasts.length - 1];
  assert.ok(lastErrToast.includes("同步异常"), `Expected 同步异常, got: ${lastErrToast}`);
  assert.ok(!lastErrToast.includes("正常"), `Must not show 正常 on failure: ${lastErrToast}`);

  // 2b. Plain HTTP 403 detail without status must NOT get prefixed with "同步异常："
  toasts.length = 0;
  mockFetchImpl = async () => ({
    ok: false,
    status: 403,
    async json() { return { detail: "missing token" }; },
  });
  await sandbox.runPluginAction("demo.conn", "doctor", "检查配置");
  assert.strictEqual(toasts[toasts.length - 1], "检查配置未完成：missing token");

  // 2c. Valid JSON null body & FastAPI 422 array detail do not throw TypeError or render [object Object]
  toasts.length = 0;
  mockFetchImpl = async () => ({
    ok: false,
    status: 422,
    async json() { return { detail: [{ msg: "field required" }] }; },
  });
  await sandbox.verifyPluginDirUi();
  assert.ok(!toasts[toasts.length - 1].includes("[object Object]"));
  assert.ok(toasts[toasts.length - 1].includes("422"));

  toasts.length = 0;
  mockFetchImpl = async () => ({
    ok: false,
    status: 502,
    async json() { return null; },
  });
  await sandbox.validatePluginDirUi();
  assert.strictEqual(sandbox.STATE.pluginValResult.sentinel, "keep-val");
  assert.ok(toasts[toasts.length - 1].includes("502"));

  // 3. removePluginRegistry failure must keep catalog state and show error toast
  toasts.length = 0;
  mockFetchImpl = async () => ({
    ok: false,
    status: 500,
    async json() { return { detail: "disk busy" }; },
  });
  await sandbox.removePluginRegistry("https://reg-a.example/registry.json");
  assert.ok(sandbox.STATE.pluginRegistryCatalogs["https://reg-a.example/registry.json"], "Catalog must remain on failed DELETE");
  assert.ok(toasts[toasts.length - 1].includes("disk busy"));

  // 4. verifyPluginDirUi & validatePluginDirUi HTTP failures must not clobber existing state
  toasts.length = 0;
  await sandbox.verifyPluginDirUi();
  assert.strictEqual(sandbox.STATE.pluginVerifyResult.sentinel, "keep-verify");
  assert.ok(toasts[toasts.length - 1].includes("disk busy"));

  toasts.length = 0;
  await sandbox.validatePluginDirUi();
  assert.strictEqual(sandbox.STATE.pluginValResult.sentinel, "keep-val");
  assert.ok(toasts[toasts.length - 1].includes("disk busy"));

  console.log(JSON.stringify({ ok: true, reloadCalls, loadPluginsCalls, renderCalls }));
}

runAsyncChecks().catch(err => {
  console.error(err);
  process.exit(1);
});
"""
    proc = subprocess.run(
        ["node", "-e", script, str(_AGENTS_PLUGINS_JS)],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    parsed = json.loads(proc.stdout.strip().splitlines()[-1])
    assert parsed["ok"] is True


def test_macos_native_loopback_sessions_disable_system_proxies() -> None:
    eng = _ENGINE_SWIFT.read_text(encoding="utf-8")
    vault = _VAULT_SWIFT.read_text(encoding="utf-8")
    assert eng.count("connectionProxyDictionary = [:]") >= 2
    assert vault.count("connectionProxyDictionary = [:]") >= 1
