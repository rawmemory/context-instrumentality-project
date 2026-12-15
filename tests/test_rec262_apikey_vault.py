"""End-to-end, unit, security, and UI tests for REC-262: Clip-to-Vault API Key Interception & T3 Intake."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import plistlib
import shutil
import sqlite3
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from context_collectors import cli as collectors_cli
from context_collectors.clipcontext import ClipContextCollector
from context_collectors.runtime import (
    DirectHubSink,
    HttpHubSink,
    HubCheckpointStore,
    run_collector,
)
from context_collectors.service import build_launchagent_plist, install_macos_services
from context_eval.workbench import _render_workbench_html, create_workbench_app
from context_hub.diagnostics_log import (
    diagnostics_config_path,
    diagnostics_log_path,
    scrub_diagnostic_text,
)
from context_hub.models import Privacy, Provenance, RawEventIn, now_ms
from context_hub.privacy import extract_high_confidence_api_keys
from context_hub.store import HubStore
from context_vault import (
    CONCEALED_TYPE,
    TRANSIENT_TYPE,
    VAULT_BLIND_COPY_TYPE,
    ActiveTabRingBuffer,
    ApiKeyProposalBroker,
    MemoryClipboardBackend,
    VaultStore,
    clamp_correlation_window_ms,
    clamp_proposal_ttl_seconds,
    compute_secret_fingerprint,
    correlate_api_key_source,
    execute_vault_read,
    is_blocked_tab_url,
    mask_api_key_preview,
)


def _pair_test_extension(client: TestClient, ext_origin: str) -> str:
    """Complete owner-approved MV3 extension pairing and return the minted X-RawMemory-Extension-Token."""
    r_start = client.post(
        "/api/vault/extension/pair/start",
        json={"label": "Test MV3 Extension"},
        headers={"Origin": ext_origin},
    )
    assert r_start.status_code == 200, r_start.text
    pair_id = r_start.json()["pair_id"]
    r_app = client.post(
        "/api/vault/extension/pair/approve",
        json={"pair_id": pair_id, "approve": True},
    )
    assert r_app.status_code == 200, r_app.text
    r_claim = client.post(
        "/api/vault/extension/pair/claim",
        json={"pair_id": pair_id},
        headers={"Origin": ext_origin},
    )
    assert r_claim.status_code == 200, r_claim.text
    token = r_claim.json()["extension_token"]
    assert token.startswith("vext_")
    return str(token)


def _dyn_secret(prefix: str, body: str) -> str:
    """Build synthetic test API key fixtures dynamically so zero literal secrets appear in source."""
    return "".join([prefix, body])


def _scan_dir_for_plaintext(root: Path, needle: str) -> list[str]:
    """Scan all files under `root` (including SQLite DB/WAL and JSONL logs) for raw plaintext leaks."""
    needle_bytes = needle.encode("utf-8")
    hits: list[str] = []
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        raw = p.read_bytes()
        if needle_bytes in raw:
            hits.append(str(p.relative_to(root)))
    return hits


def test_high_confidence_api_key_patterns_and_clipcontext_zero_plaintext_interception(tmp_path: Path) -> None:
    """All high-confidence API key prefixes are intercepted in memory and NEVER reach hub.sqlite3, spool, or logs."""
    fixtures = [
        ("openai_key", _dyn_secret("sk-proj-", "OpenAiTestKey0123456789AbCdEf9x2a")),
        ("anthropic_key", _dyn_secret("sk-ant-", "api03-AnthropicTestKey0123456789XyZ1")),
        ("github_token", _dyn_secret("ghp_", "0123456789AbCdEfGhIjKlMnOpQrStUvWx")),
        ("github_pat", _dyn_secret("github_pat_", "11ABCDEFG_0123456789AbCdEfGhIjKlMnOpQrSt")),
        ("aws_key", _dyn_secret("AKIA", "IOSFODNN7EXAMPLE")),
        ("google_api_key", _dyn_secret("AIza", "SyA0123456789AbCdEfGhIjKlMnOpQrStUv")),
        ("linear_api_key", _dyn_secret("lin_api_", "0123456789AbCdEfGhIjKlMnOpQr")),
        ("supabase_key", _dyn_secret("sbp_", "0123456789abcdef0123456789abcdef12345678")),
        ("stripe_key", _dyn_secret("sk_live_", "51TestStripeSecretKey0123456789AbCd")),
        ("stripe_key", _dyn_secret("rk_live_", "51TestStripeRestrictedKey0123456789")),
    ]

    for expected_tag, secret in fixtures:
        detected = extract_high_confidence_api_keys(f"export TOKEN={secret}")
        assert len(detected) == 1, f"Expected 1 detection for {expected_tag}, got {detected}"
        assert detected[0]["tag"] == expected_tag
        assert detected[0]["value"] == secret

    # Snapshot + Raw Manifest E2E interception: zero plaintext enters Hub, checkpoints, or spool!
    hub_dir = tmp_path / "hub"
    store = HubStore(hub_dir)
    sink = DirectHubSink(store)
    checkpoints = HubCheckpointStore(store)

    diverted: list[dict[str, Any]] = []
    source_url = "https://platform.openai.com/api-keys?org=secret_org#frag"
    source_url_b64 = base64.b64encode(source_url.encode("utf-8")).decode("ascii")

    snap_items: list[dict[str, Any]] = [
        {
            "id": "normal-text-1",
            "application": "com.google.Chrome",
            "firstCopiedAt": "2026-12-16T08:00:00Z",
            "lastCopiedAt": "2026-12-16T08:00:00Z",
            "contents": [{"type": "public.utf8-plain-text", "text": "Regular architecture memo without secrets"}],
        }
    ]
    for idx, (_, secret) in enumerate(fixtures[:5], start=1):
        snap_items.append(
            {
                "id": f"key-snap-{idx}",
                "application": "com.google.Chrome",
                "firstCopiedAt": f"2026-12-16T08:0{idx}:00Z",
                "lastCopiedAt": f"2026-12-16T08:0{idx}:00Z",
                "contents": [
                    {"type": "public.utf8-plain-text", "text": secret},
                    {"type": "org.chromium.source-url", "base64": source_url_b64},
                ],
            }
        )

    snap_path = tmp_path / "Agent" / "clipboard.json"
    snap_path.parent.mkdir(parents=True)
    snap_path.write_text(
        json.dumps({"deviceID": "mac-rec262", "revision": 1, "itemCount": len(snap_items), "items": snap_items}),
        encoding="utf-8",
    )

    # Remaining 5 keys inside Raw manifest chunk + 1 normal item
    raw_dir = tmp_path / "Raw"
    chunks_dir = raw_dir / "chunks"
    chunks_dir.mkdir(parents=True)
    chunk_items: list[dict[str, Any]] = [
        {
            "id": "normal-chunk-1",
            "application": "com.apple.Terminal",
            "firstCopiedAt": "2026-12-16T09:00:00Z",
            "lastCopiedAt": "2026-12-16T09:00:00Z",
            "contents": [{"type": "public.utf8-plain-text", "text": "git status --short"}],
        }
    ]
    for idx, (_, secret) in enumerate(fixtures[5:], start=6):
        chunk_items.append(
            {
                "id": f"key-chunk-{idx}",
                "application": "com.google.Chrome",
                "source_url": "https://console.example.dev/keys?token=drop_me#frag",
                "firstCopiedAt": f"2026-12-16T09:0{idx - 5}:00Z",
                "lastCopiedAt": f"2026-12-16T09:0{idx - 5}:00Z",
                "contents": [{"type": "public.utf8-plain-text", "text": secret}],
            }
        )
    chunk_bytes = json.dumps({"deviceID": "mac-rec262", "revision": 1, "items": chunk_items}).encode("utf-8")
    (chunks_dir / "00000000.json").write_bytes(chunk_bytes)
    manifest_path = raw_dir / "manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "deviceID": "mac-rec262",
                "revision": 1,
                "itemCount": len(chunk_items),
                "chunks": [
                    {
                        "file": "00000000.json",
                        "sha256": hashlib.sha256(chunk_bytes).hexdigest(),
                        "itemCount": len(chunk_items),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    col = ClipContextCollector(
        snapshot_path=snap_path,
        raw_manifest_path=manifest_path,
        api_key_proposer=lambda p: diverted.append(dict(p)),
    )
    report = run_collector(col, sink, checkpoints)
    assert report.status == "ok"
    assert report.created == 2  # ONLY the 2 normal non-secret items
    assert len(diverted) == len(fixtures)
    # Diverted source_url must have query/fragment stripped!
    assert diverted[0]["source_url"] == "https://platform.openai.com/api-keys"
    assert diverted[5]["source_url"] == "https://console.example.dev/keys"

    # Zero plaintext in hub.sqlite3, L0 files, checkpoints, or anywhere under hub_dir!
    clips = store.list_raw(sources=["clipboard"], agent=False, limit=50)
    assert len(clips) == 2
    for _, secret in fixtures:
        assert _scan_dir_for_plaintext(hub_dir, secret) == []

    # HTTP delivery failure during proposal diversion NEVER spools to disk or logs the secret!
    offline_spool = tmp_path / "offline_spool"
    http_sink = HttpHubSink("http://127.0.0.1:1", spool_dir=offline_spool, timeout_seconds=0.1)
    fail_secret = _dyn_secret("sk-proj-", "OfflineNeverSpool0123456789AbCdEf")
    diverted_flag, _ = ClipContextCollector(
        snapshot_path=tmp_path / "none.json",
        raw_manifest_path=tmp_path / "none_m.json",
        workbench_url="http://127.0.0.1:1",
    ).inspect_and_divert_item(
        {
            "id": "offline-key-1",
            "application": "com.google.Chrome",
            "firstCopiedAt": "2026-12-16T10:00:00Z",
            "contents": [{"type": "public.utf8-plain-text", "text": fail_secret}],
        },
        sink=http_sink,
    )
    assert diverted_flag is True
    assert _scan_dir_for_plaintext(offline_spool, fail_secret) == []


def test_password_managers_concealed_utis_and_vault_blind_copy_strictly_excluded(tmp_path: Path) -> None:
    """Password managers, Concealed/Transient/AutoGenerated UTIs, and Vault blind_copy NEVER trigger proposals or Hub writes."""
    pw = "vault-exclusion-pass-2026"
    vault = VaultStore(tmp_path / "vault")
    vault.init_vault(pw)
    mem_cb = MemoryClipboardBackend()

    api_secret = _dyn_secret("sk-ant-", "api03-VaultOwnedKey0123456789NoLoop")
    rec = vault.put_record(
        pw,
        kind="api_key",
        label="Anthropic Key",
        secret_payload={"value": api_secret, "service_name": "Anthropic"},
        allowed_hosts=["https://api.anthropic.com"],
    )
    copy_res = vault.copy_field_to_clipboard(pw, record_id=rec["id"], ttl_seconds=30, clipboard=mem_cb)
    assert copy_res["copied"] is True
    assert CONCEALED_TYPE in mem_cb.types
    assert TRANSIENT_TYPE in mem_cb.types
    assert VAULT_BLIND_COPY_TYPE in mem_cb.types
    assert vault.is_recent_blind_copy(api_secret) is True

    other_secret = _dyn_secret("ghp_", "9876543210ZyXwVuTsRqPoNmLkJiHgFeDc")
    blocked_items = [
        {"id": "pm-1p", "application": "com.agilebits.onepassword7", "contents": [{"type": "public.utf8-plain-text", "text": other_secret}]},
        {"id": "pm-1p-name", "application": "1Password", "contents": [{"type": "public.utf8-plain-text", "text": other_secret}]},
        {"id": "pm-kc", "application": "com.apple.keychainaccess", "contents": [{"type": "public.utf8-plain-text", "text": other_secret}]},
        {"id": "pm-pw", "application": "com.apple.Passwords", "contents": [{"type": "public.utf8-plain-text", "text": other_secret}]},
        {"id": "pm-bw", "application": "com.bitwarden.desktop", "contents": [{"type": "public.utf8-plain-text", "text": other_secret}]},
        {"id": "pm-kpx", "application": "org.keepassxc.keepassxc", "contents": [{"type": "public.utf8-plain-text", "text": other_secret}]},
        {
            "id": "uti-concealed",
            "application": "com.google.Chrome",
            "contents": [
                {"type": "public.utf8-plain-text", "text": other_secret},
                {"type": "org.nspasteboard.ConcealedType", "base64": ""},
            ],
        },
        {
            "id": "uti-transient",
            "application": "com.google.Chrome",
            "contents": [
                {"type": "public.utf8-plain-text", "text": other_secret},
                {"type": "org.nspasteboard.TransientType", "base64": ""},
            ],
        },
        {
            "id": "uti-autogen",
            "application": "com.google.Chrome",
            "contents": [
                {"type": "public.utf8-plain-text", "text": other_secret},
                {"type": "org.nspasteboard.AutoGeneratedType", "base64": ""},
            ],
        },
        {
            "id": "uti-vault-marker",
            "application": "com.google.Chrome",
            "contents": [
                {"type": "public.utf8-plain-text", "text": other_secret},
                {"type": VAULT_BLIND_COPY_TYPE, "base64": ""},
            ],
        },
        {
            "id": "vault-blind-copy-fingerprint-echo",
            "application": "com.google.Chrome",
            "contents": [{"type": "public.utf8-plain-text", "text": api_secret}],
        },
    ]

    snap_path = tmp_path / "clipboard.json"
    snap_path.write_text(
        json.dumps({"deviceID": "mac-pm", "revision": 1, "itemCount": len(blocked_items), "items": blocked_items}),
        encoding="utf-8",
    )
    hub_dir = tmp_path / "hub"
    store = HubStore(hub_dir)
    proposed: list[dict[str, Any]] = []
    col = ClipContextCollector(
        snapshot_path=snap_path,
        raw_manifest_path=tmp_path / "missing.json",
        api_key_proposer=lambda p: proposed.append(p),
        is_blind_copy_fn=vault.is_recent_blind_copy,
    )
    rep = run_collector(col, DirectHubSink(store), HubCheckpointStore(store))
    assert rep.created == 0
    assert proposed == []
    assert store.list_raw(sources=["clipboard"], agent=False) == []

    # Defense-in-depth directly on ApiKeyProposalBroker too!
    broker = ApiKeyProposalBroker(vault, schedule_expiry_timers=False)
    echo_res = broker.propose(secret=api_secret, source_app="com.google.Chrome")
    assert echo_res["status"] == "ignored_self_echo"
    assert broker.pending_count() == 0

    pm_res = broker.propose(secret=other_secret, source_app="com.1password.1password")
    assert pm_res["status"] == "ignored_blocked_source"
    assert broker.pending_count() == 0


def test_source_correlation_priority_and_configurable_active_tab_window(tmp_path: Path) -> None:
    """Verify Priority 1 (org.chromium.source-url) > Priority 2 (Active Tab ±1..3s) > Priority 3 (prefix + window) and stale rejection."""
    hub_dir = tmp_path / "hub_corr"
    store = HubStore(hub_dir)
    base_ts = now_ms()

    # Seed a NativeFocusSensor window event for Priority 3 fallback testing
    store.ingest_event(
        RawEventIn(
            source="window",
            kind="window_focus",
            t_start=base_ts - 1500,
            t_end=base_ts,
            actor="self",
            content={"title": "DeepSeek Platform - API Keys - Google Chrome", "text": "[Chrome] DeepSeek Platform"},
            context={"app_name": "Google Chrome", "window_title": "DeepSeek Platform - API Keys"},
            provenance=Provenance(connector="native-focus", source_id="wf-deepseek-1"),
            privacy=Privacy(tier="shareable"),
        )
    )

    app = create_workbench_app(hub_dir)
    client = TestClient(app)
    pw = "corr-owner-pass-2026"
    assert client.post("/api/vault/init", json={"passphrase": pw}).status_code == 200

    # Clamp helpers check
    assert clamp_correlation_window_ms(None) == 3000
    assert clamp_correlation_window_ms(200) == 1000
    assert clamp_correlation_window_ms(9999) == 3000
    assert clamp_proposal_ttl_seconds(None) == 45
    assert clamp_proposal_ttl_seconds(5) == 30
    assert clamp_proposal_ttl_seconds(900) == 60

    # 1. Record sanitized Active Tab via PAIRED MV3 extension origin
    ext_origin = "chrome-extension://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    ext_token = _pair_test_extension(client, ext_origin)
    ext_headers = {"Origin": ext_origin, "X-RawMemory-Extension-Token": ext_token}
    tab_secret_q = _dyn_secret("sk-proj-", "QueryParamSecretMustStrip01234567")
    r_tab = client.post(
        "/api/v2/browser/active-tab",
        json={
            "url": f"https://console.anthropic.com/settings/keys?api_key={tab_secret_q}&tab=prod#hash_secret",
            "title": f"Anthropic Console Keys {tab_secret_q}",
            "observed_at_ms": base_ts - 1800,
        },
        headers=ext_headers,
    )
    assert r_tab.status_code == 200
    tab_data = r_tab.json()
    assert tab_data["accepted"] is True
    assert tab_data["origin"] == "https://console.anthropic.com"
    assert tab_data["url"] == "https://console.anthropic.com/settings/keys"
    assert tab_secret_q not in json.dumps(tab_data)

    # Blocked domain (1Password) is dropped fail-closed
    r_bad_tab = client.post(
        "/api/v2/browser/active-tab",
        json={"url": "https://my.1password.com/vault", "title": "1Password", "observed_at_ms": base_ts},
        headers=ext_headers,
    )
    assert r_bad_tab.status_code == 200 and r_bad_tab.json()["accepted"] is False

    # Priority 1: Native org.chromium.source-url beats Active Tab & window title!
    k1 = _dyn_secret("sk-proj-", "PriorityOneOpenAi0123456789AbCd1111")
    p1 = client.post(
        "/api/v2/vault/api-key/propose",
        json={
            "secret": k1,
            "source_url": "https://platform.openai.com/api-keys?org=abc#sec",
            "copied_at_ms": base_ts,
        },
    ).json()
    assert p1["status"] == "pending"
    assert p1["correlation_source"] == "chromium_source_url"
    assert p1["service_name"] == "OpenAI"
    assert p1["source_origin"] == "https://platform.openai.com"
    assert p1["login_url"] == "https://platform.openai.com/api-keys"
    assert p1["allowed_hosts"] == ["https://api.openai.com"]
    assert p1["masked_preview"] == mask_api_key_preview(k1)
    assert k1 not in json.dumps(p1)

    # Priority 2: Active Tab within default ±3000ms (1800ms delta) beats window title & prefix!
    k2 = _dyn_secret("sk-ant-", "api03-PriorityTwoActiveTab012345678")
    p2 = client.post(
        "/api/v2/vault/api-key/propose",
        json={"secret": k2, "copied_at_ms": base_ts},
    ).json()
    assert p2["status"] == "pending"
    assert p2["correlation_source"] == "active_tab"
    assert p2["service_name"] == "Anthropic"
    assert p2["source_origin"] == "https://console.anthropic.com"
    assert p2["allowed_hosts"] == ["https://api.anthropic.com"]

    # Configure window down to 1000ms -> tab at 1800ms delta is now STALE and rejected -> falls through to Priority 3!
    r_cfg = client.post("/api/vault/api-key/config", json={"correlation_window_ms": 1000})
    assert r_cfg.status_code == 200 and r_cfg.json()["correlation_window_ms"] == 1000

    # Priority 3a: Generic sk- key + DeepSeek window title from NativeFocusSensor Hub event
    k3 = _dyn_secret("sk-", "DeepSeekGenericSkFallback0123456789")
    p3 = client.post(
        "/api/v2/vault/api-key/propose",
        json={"secret": k3, "copied_at_ms": base_ts},
    ).json()
    assert p3["status"] == "pending"
    assert p3["correlation_source"] == "prefix_window_fallback"
    assert p3["service_name"] == "DeepSeek"
    assert p3["allowed_hosts"] == ["https://api.deepseek.com"]

    # Priority 3b: Vendor-specific prefix (lin_api_) with stale tab (5000ms away) resolves Linear!
    k4 = _dyn_secret("lin_api_", "LinearStaleTabFallback0123456789ab")
    p4 = client.post(
        "/api/v2/vault/api-key/propose",
        json={"secret": k4, "copied_at_ms": base_ts + 5000},
    ).json()
    assert p4["status"] == "pending"
    assert p4["correlation_source"] in {"prefix_window_fallback", "prefix_fallback"}
    assert p4["service_name"] == "Linear"
    assert p4["allowed_hosts"] == ["https://api.linear.app"]

    # Pure unit test on ActiveTabRingBuffer verifying stale tab outside ±3000ms is strictly rejected
    ring = ActiveTabRingBuffer(clock_ms=lambda: 100_000)
    ring.record(url="https://supabase.com/dashboard", observed_at_ms=95_000)
    assert ring.match(100_000, window_ms=3000) is None
    ring.record(url="https://linear.app/settings/api", observed_at_ms=98_500)
    matched = ring.match(100_000, window_ms=3000)
    assert matched is not None and matched.origin == "https://linear.app"
    assert ring.match(100_000, window_ms=1000) is None


def test_hmac_dedup_rotation_t3_blind_only_and_blind_http_e2e(tmp_path: Path) -> None:
    """Verify keyed HMAC-SHA256 dedup, same-service rotation vs create_new, T3 blind_only, and masked-only API."""
    hub_dir = tmp_path / "hub_dedup"
    HubStore(hub_dir)
    http_calls: list[dict[str, Any]] = []

    def _mock_transport(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float):
        http_calls.append({"method": method, "url": url, "headers": dict(headers)})
        return 200, {"Content-Type": "application/json"}, json.dumps({"ok": True, "echo": headers.get("Authorization", "")}).encode("utf-8")

    app = create_workbench_app(
        hub_dir,
        vault_http_transport=_mock_transport,
        vault_allow_private_network_for_test=True,
    )
    client = TestClient(app)
    pw = "dedup-rotation-pass-2026"
    assert client.post("/api/vault/init", json={"passphrase": pw}).status_code == 200

    key_v1 = _dyn_secret("sk-proj-", "OpenAiVersionOne0123456789AbCd9x2a")
    key_v2 = _dyn_secret("sk-proj-", "OpenAiVersionTwo9876543210ZyXw4m7q")
    key_v3 = _dyn_secret("sk-proj-", "OpenAiSeparateProj5555666677778k3p")

    # 1. Propose key_v1 -> masked-only response, confirm create_new
    prop1 = client.post(
        "/api/v2/vault/api-key/propose",
        json={"secret": key_v1, "source_url": "https://platform.openai.com/api-keys"},
    ).json()
    assert prop1["dedup_status"] == "new"
    assert prop1["conflict_mode"] == "none"
    assert prop1["masked_preview"] == "sk-p...9x2a"
    assert key_v1 not in json.dumps(prop1)

    list1 = client.get("/api/vault/api-key/proposals").json()
    assert list1["count"] == 1
    assert list1["proposals"][0]["masked_preview"] == "sk-p...9x2a"
    assert key_v1 not in json.dumps(list1)

    conf1 = client.post(
        f"/api/vault/api-key/proposals/{prop1['proposal_id']}/confirm",
        json={"action": "create_new", "label": "OpenAI Prod Key"},
    )
    assert conf1.status_code == 200
    conf1_json = conf1.json()
    assert conf1_json["status"] == "created"
    assert conf1_json["scrubbed"] is True
    assert key_v1 not in json.dumps(conf1_json)
    rec1_id = conf1_json["record"]["id"]
    assert conf1_json["record"]["kind"] == "api_key"
    assert conf1_json["record"]["default_tier"] == "blind_only"
    assert conf1_json["record"]["allowed_hosts"] == ["https://api.openai.com"]

    # Verify keyed HMAC-SHA256 fingerprint stored (NEVER raw unsalted SHA-256, NEVER plaintext!)
    vault: VaultStore = app.state.vault_store
    mkey = vault.unlock_key(pw)
    expected_hmac = compute_secret_fingerprint(mkey, key_v1)
    raw_sha256 = hashlib.sha256(key_v1.encode("utf-8")).hexdigest()
    assert expected_hmac != raw_sha256
    with sqlite3.connect(str(vault.db_path)) as conn:
        row = conn.execute("SELECT secret_fingerprint FROM vault_records WHERE id=?", (rec1_id,)).fetchone()
        assert row is not None and row[0] == expected_hmac
        t1_rows = conn.execute("SELECT * FROM vault_agent_readable WHERE record_id=?", (rec1_id,)).fetchall()
        assert t1_rows == []
    assert _scan_dir_for_plaintext(hub_dir, key_v1) == []

    # Verify MCP vault_read NEVER leaks plaintext & scoped_fields is hard-blocked
    mcp_read = execute_vault_read(vault.vault_dir, record_id=rec1_id)
    assert key_v1 not in json.dumps(mcp_read)
    assert mcp_read["readable_fields"] == {}
    r_scoped = client.post(
        "/api/vault/requests",
        json={"mode": "scoped_fields", "record_id": rec1_id, "fields": ["value"], "purpose": "test block"},
    )
    assert r_scoped.status_code == 403

    # Verify blind_http works with correlated allowed_hosts and redacts response!
    r_http = client.post(
        "/api/vault/http-proxy",
        json={
            "method": "GET",
            "url": "https://api.openai.com/v1/models",
            "headers": {"Authorization": "Bearer {{OPENAI_KEY}}"},
            "secret_bindings": {"OPENAI_KEY": rec1_id},
        },
    )
    assert r_http.status_code == 200
    assert http_calls[-1]["headers"]["Authorization"] == f"Bearer {key_v1}"
    assert key_v1 not in r_http.text

    # 2. Propose identical key_v1 again -> HMAC dedup skips write!
    dup_res = client.post(
        "/api/v2/vault/api-key/propose",
        json={"secret": f"  {key_v1}  ", "source_url": "https://platform.openai.com/api-keys"},
    ).json()
    assert dup_res["status"] == "duplicate"
    assert dup_res["dedup_status"] == "duplicate"
    assert dup_res["existing_record_id"] == rec1_id
    assert dup_res["existing_record_label"] == "OpenAI Prod Key"
    assert dup_res["proposal"] is None
    assert client.get("/api/vault/api-key/proposals").json()["count"] == 0

    # 3. Propose different key_v2 for same service -> rotation_available, confirm action="rotate"
    prop2 = client.post(
        "/api/v2/vault/api-key/propose",
        json={"secret": key_v2, "source_url": "https://platform.openai.com/api-keys"},
    ).json()
    assert prop2["status"] == "pending"
    assert prop2["dedup_status"] == "rotation_available"
    assert prop2["conflict_mode"] == "rotation_available"
    assert prop2["existing_record_id"] == rec1_id
    assert prop2["existing_record_label"] == "OpenAI Prod Key"

    conf2 = client.post(
        f"/api/vault/api-key/proposals/{prop2['proposal_id']}/confirm",
        json={"action": "rotate", "target_record_id": rec1_id},
    )
    assert conf2.status_code == 200
    assert conf2.json()["status"] == "rotated"
    assert conf2.json()["record"]["id"] == rec1_id
    assert conf2.json()["record"]["version"] == 2
    assert vault.get_record(pw, rec1_id)["secret"]["value"] == key_v2

    # key_v2 now dedups as duplicate!
    dup_v2 = client.post(
        "/api/v2/vault/api-key/propose",
        json={"secret": key_v2, "source_url": "https://platform.openai.com/api-keys"},
    ).json()
    assert dup_v2["status"] == "duplicate" and dup_v2["existing_record_id"] == rec1_id

    # 4. Propose different key_v3 for same service -> choose action="create_new" instead of rotate!
    prop3 = client.post(
        "/api/v2/vault/api-key/propose",
        json={"secret": key_v3, "source_url": "https://platform.openai.com/api-keys"},
    ).json()
    assert prop3["conflict_mode"] == "rotation_available"
    conf3 = client.post(
        f"/api/vault/api-key/proposals/{prop3['proposal_id']}/confirm",
        json={"action": "create_new", "label": "OpenAI Staging Key"},
    )
    assert conf3.status_code == 200
    assert conf3.json()["status"] == "created"
    assert conf3.json()["record"]["id"] != rec1_id
    assert len(vault.list_records(kind="api_key")) == 2

    # 5. Locked-at-propose -> unlock-at-confirm STILL catches identical secret via HMAC dedup and skips write!
    assert client.post("/api/vault/lock", json={"full_lock": True}).status_code == 200
    prop_locked_dup = client.post(
        "/api/v2/vault/api-key/propose",
        json={"secret": key_v2, "source_url": "https://platform.openai.com/api-keys"},
    ).json()
    assert prop_locked_dup["status"] == "pending"
    assert prop_locked_dup["fingerprint_checked"] is False
    # Confirm with passphrase directly (or after unlock) -> HMAC catches duplicate & skips write!
    conf_dup = client.post(
        f"/api/vault/api-key/proposals/{prop_locked_dup['proposal_id']}/confirm",
        json={"action": "create_new", "passphrase": pw},
    )
    assert conf_dup.status_code == 200
    assert conf_dup.json()["status"] == "duplicate"
    assert conf_dup.json()["skipped_write"] is True
    assert conf_dup.json()["existing_record_id"] == rec1_id
    assert len(vault.list_records(kind="api_key")) == 2


def test_ttl_expiry_dismiss_locked_vault_and_write_failure_zero_plaintext(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TTL expiry, dismiss, Vault-locked confirm, and write failures immediately scrub RAM & leave ZERO plaintext."""
    # 1. Deterministic injectable-clock TTL expiry & zeroization check
    vault_unit = VaultStore(tmp_path / "vault_ttl")
    vault_unit.init_vault("ttl-pass-2026")
    clock_state = {"mono": 1000.0, "ms": 1_765_000_000_000}
    unit_broker = ApiKeyProposalBroker(
        vault_unit,
        clock_mono=lambda: clock_state["mono"],
        clock_ms=lambda: clock_state["ms"],
        schedule_expiry_timers=False,
    )
    exp_secret = _dyn_secret("ghp_", "ExpireSoonSecret0123456789AbCdEfGh")
    p_exp = unit_broker.propose(secret=exp_secret, ttl_seconds=45)
    pid_exp = p_exp["proposal_id"]
    buf_ref = unit_broker._proposals[pid_exp]._secret_buf
    assert len(buf_ref) == len(exp_secret.encode("utf-8"))

    # Still alive at +44s
    clock_state["mono"] += 44.0
    assert len(unit_broker.list_proposals()) == 1
    # Expired at +46s -> immediately zeroized & removed!
    clock_state["mono"] += 2.0
    assert unit_broker.list_proposals() == []
    assert len(buf_ref) == 0
    assert unit_broker.pending_count() == 0

    # 2. HTTP Workbench dismiss, Vault-locked confirm, and simulated put_record write failure
    hub_dir = tmp_path / "hub_fail"
    HubStore(hub_dir)
    app = create_workbench_app(hub_dir)
    client = TestClient(app)
    pw = "fail-safe-pass-2026"
    assert client.post("/api/vault/init", json={"passphrase": pw}).status_code == 200
    api_broker: ApiKeyProposalBroker = app.state.vault_broker.api_key_proposals

    # 2a. Dismiss immediately scrubs memory
    s_dismiss = _dyn_secret("lin_api_", "DismissImmediately0123456789AbCd")
    p_dis = client.post("/api/v2/vault/api-key/propose", json={"secret": s_dismiss}).json()
    dis_buf = api_broker._proposals[p_dis["proposal_id"]]._secret_buf
    r_dis = client.post(f"/api/vault/api-key/proposals/{p_dis['proposal_id']}/dismiss")
    assert r_dis.status_code == 200 and r_dis.json()["scrubbed"] is True
    assert len(dis_buf) == 0
    assert api_broker.pending_count() == 0

    # 2b. Vault-locked confirm returns 403 AND scrubs secret from memory & logs!
    assert client.post("/api/vault/lock", json={"full_lock": True}).status_code == 200
    s_locked = _dyn_secret("sbp_", "LockedConfirmScrub0123456789abcdef1234")
    p_lock = client.post("/api/v2/vault/api-key/propose", json={"secret": s_locked}).json()
    assert p_lock["dedup_status"] == "pending_unlock"
    lock_buf = api_broker._proposals[p_lock["proposal_id"]]._secret_buf

    r_lock_conf = client.post(
        f"/api/vault/api-key/proposals/{p_lock['proposal_id']}/confirm",
        json={"action": "create_new"},
    )
    assert r_lock_conf.status_code == 403
    assert s_locked not in r_lock_conf.text
    assert len(lock_buf) == 0
    assert api_broker.pending_count() == 0
    assert _scan_dir_for_plaintext(hub_dir, s_locked) == []

    # 2c. Simulated SQLite/disk write failure with secret accidentally in exception string
    assert client.post("/api/vault/unlock", json={"passphrase": pw}).status_code == 200
    s_fail = _dyn_secret("sk_live_", "WriteFailureScrub0123456789AbCdEf")
    p_fail = client.post(
        "/api/v2/vault/api-key/propose",
        json={"secret": s_fail, "source_url": "https://dashboard.stripe.com/apikeys"},
    ).json()
    fail_buf = api_broker._proposals[p_fail["proposal_id"]]._secret_buf

    def _boom(*args: Any, **kwargs: Any) -> Any:
        raise OSError(f"simulated disk write failure leaking {s_fail}")

    monkeypatch.setattr(app.state.vault_store, "put_record", _boom)
    r_fail = client.post(
        f"/api/vault/api-key/proposals/{p_fail['proposal_id']}/confirm",
        json={"action": "create_new"},
    )
    assert r_fail.status_code == 500
    assert s_fail not in r_fail.text
    assert len(fail_buf) == 0
    assert api_broker.pending_count() == 0
    assert _scan_dir_for_plaintext(hub_dir, s_fail) == []
    diag_file = diagnostics_log_path(hub_dir)
    if diag_file.is_file():
        diag_text = diag_file.read_text(encoding="utf-8")
        assert s_fail not in diag_text


def test_localhost_security_middleware_and_route_guards_for_rec262(tmp_path: Path) -> None:
    """External origins are blocked everywhere; MV3 extensions allowed ONLY on /api/v2/browser/active-tab."""
    hub_dir = tmp_path / "hub_sec_rec262"
    HubStore(hub_dir)
    client = TestClient(create_workbench_app(hub_dir))
    assert client.post("/api/vault/init", json={"passphrase": "sec-pass-2026"}).status_code == 200

    ext_origin = "chrome-extension://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    other_ext_origin = "chrome-extension://bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    dyn_key = _dyn_secret("AIza", "SySecurityOriginCheck0123456789AbCd")

    # 1. Unpaired MV3 extension origin MUST be rejected with 403 on /api/v2/browser/active-tab!
    assert (
        client.post(
            "/api/v2/browser/active-tab",
            json={"url": "https://aistudio.google.com/apikey", "title": "Google AI Studio"},
            headers={"Origin": ext_origin},
        ).status_code
        == 403
    )

    # Pair the extension -> valid token succeeds, wrong token or other extension origin fails with 403!
    ext_token = _pair_test_extension(client, ext_origin)
    assert (
        client.post(
            "/api/v2/browser/active-tab",
            json={"url": "https://aistudio.google.com/apikey", "title": "Google AI Studio"},
            headers={"Origin": ext_origin, "X-RawMemory-Extension-Token": "vext_wrong_token"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v2/browser/active-tab",
            json={"url": "https://aistudio.google.com/apikey", "title": "Google AI Studio"},
            headers={"Origin": other_ext_origin, "X-RawMemory-Extension-Token": ext_token},
        ).status_code
        == 403
    )
    r_ext_tab = client.post(
        "/api/v2/browser/active-tab",
        json={"url": "https://aistudio.google.com/apikey", "title": "Google AI Studio"},
        headers={"Origin": ext_origin, "X-RawMemory-Extension-Token": ext_token},
    )
    assert r_ext_tab.status_code == 200 and r_ext_tab.json()["accepted"] is True

    # 2. MV3 extension origin MUST be blocked on /api/v2/vault/api-key/* and /api/vault/api-key/*
    assert (
        client.post(
            "/api/v2/vault/api-key/propose",
            json={"secret": dyn_key},
            headers={"Origin": ext_origin},
        ).status_code
        == 403
    )
    assert client.get("/api/vault/api-key/proposals", headers={"Origin": ext_origin}).status_code == 403
    assert (
        client.post(
            "/api/vault/api-key/proposals/vprop_fake/confirm",
            json={"action": "create_new"},
            headers={"Origin": ext_origin},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/vault/api-key/proposals/vprop_fake/dismiss",
            headers={"Origin": ext_origin},
        ).status_code
        == 403
    )

    # 3. External websites and Origin: null MUST be blocked on ALL endpoints
    for bad_origin in ("https://evil.example.com", "null"):
        assert (
            client.post(
                "/api/v2/browser/active-tab",
                json={"url": "https://github.com/settings/tokens"},
                headers={"Origin": bad_origin},
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/v2/vault/api-key/propose",
                json={"secret": dyn_key},
                headers={"Origin": bad_origin},
            ).status_code
            == 403
        )
        assert client.get("/api/vault/api-key/proposals", headers={"Origin": bad_origin}).status_code == 403

    # 4. Loopback origin works cleanly & masked-only output verified on /api/vault/status & /proposals
    loop_hdr = {"Origin": "http://127.0.0.1:8765"}
    p = client.post("/api/v2/vault/api-key/propose", json={"secret": dyn_key}, headers=loop_hdr)
    assert p.status_code == 200
    st = client.get("/api/vault/status", headers=loop_hdr)
    assert st.status_code == 200
    assert dyn_key not in st.text
    assert len(st.json()["api_key_proposals"]) == 1
    assert st.json()["api_key_proposals"][0]["masked_preview"] == mask_api_key_preview(dyn_key)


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
            check=False,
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


def test_vault_workbench_ui_api_key_proposal_banner_rotate_and_dismiss_jsdom(tmp_path: Path) -> None:
    """Verify Vault UI renders masked API Key proposal banner, triggers rotate/dismiss, and reuses #vaultSaveConfirmModal."""
    node_bin = shutil.which("node")
    jsdom_dir = _find_jsdom_node_modules()
    assert node_bin, "node binary required"
    assert jsdom_dir is not None, "jsdom required under extensions/browser/node_modules"

    wb_html = _render_workbench_html()
    payload_path = tmp_path / "rec262_ui_payload.json"
    payload_path.write_text(json.dumps({"html": wb_html}), encoding="utf-8")

    script = r"""
const fs = require('fs');
const { JSDOM } = require('jsdom');
const data = JSON.parse(fs.readFileSync(process.argv[1], 'utf-8'));

const calls = [];
let proposals = [
  {
    proposal_id: 'vprop_ui_test_1',
    status: 'pending',
    masked_preview: 'sk-p...9x2a',
    key_type: 'openai_key',
    service_name: 'OpenAI',
    suggested_label: 'OpenAI API Key',
    login_url: 'https://platform.openai.com/api-keys',
    source_origin: 'https://platform.openai.com',
    allowed_hosts: ['https://api.openai.com'],
    correlation_source: 'chromium_source_url',
    dedup_status: 'rotation_available',
    conflict_mode: 'rotation_available',
    existing_record_id: 'vault_old_1',
    existing_record_label: 'OpenAI Prod',
    expires_at_ms: Date.now() + 42000,
    ttl_seconds: 45,
    plaintext_exposed: false,
  },
  {
    proposal_id: 'vprop_ui_test_2',
    status: 'pending',
    masked_preview: 'lin_...7q1m',
    key_type: 'linear_api_key',
    service_name: 'Linear',
    suggested_label: 'Linear API Key',
    login_url: 'https://linear.app/settings/api',
    source_origin: 'https://linear.app',
    allowed_hosts: ['https://api.linear.app'],
    correlation_source: 'active_tab',
    dedup_status: 'new',
    conflict_mode: 'none',
    existing_record_id: null,
    existing_record_label: null,
    expires_at_ms: Date.now() + 44000,
    ttl_seconds: 45,
    plaintext_exposed: false,
  },
];

const dom = new JSDOM(data.html, {
  url: 'http://127.0.0.1:8765/#vault',
  runScripts: 'dangerously',
  pretendToBeVisual: true,
  beforeParse(win) {
    win.matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {} });
    win.requestAnimationFrame = (fn) => setTimeout(fn, 0);
    win.cancelAnimationFrame = (id) => clearTimeout(id);
    win.navigator.clipboard = { writeText: async () => {} };
    win.fetch = async (url, opts = {}) => {
      const u = String(url);
      const method = String(opts.method || 'GET').toUpperCase();
      calls.push({ url: u, method, body: opts.body ? JSON.parse(opts.body) : null });
      const ok = (obj) => ({ ok: true, status: 200, json: async () => obj });
      if (u === '/api/vault/status') {
        return ok({
          initialized: true,
          unlocked: true,
          owner_session_valid: true,
          blind_delegate_armed: true,
          blind_settings: { blind_approval_mode: 'natural_language', trusted_hosts: [] },
          extension_pairing: { paired: false, pending: [] },
          subjects: [{ subject_id: 'self', record_count: 1, attachment_count: 0, kinds: ['api_key'], labels: ['OpenAI Prod'], updated_at: Date.now() }],
          records: [{ id: 'vault_old_1', kind: 'api_key', subject_id: 'self', label: 'OpenAI Prod', allowed_hosts: ['https://api.openai.com'], tags: [], attachments: [], field_catalog: [], tier_counts: { blind_only: 1 }, version: 1, updated_at: Date.now() }],
          policy: { overrides: {}, effective: {}, fields: [] },
          pending_requests_count: 0,
          pending_requests: [],
          api_key_proposals: proposals,
          agent_readable: { readable_fields: {}, by_record: [], catalog: [] },
        });
      }
      if (u.startsWith('/api/vault/autofill/')) {
        return ok({ basic_fields: {}, api_keys: [] });
      }
      if (u === '/api/vault/api-key/proposals/vprop_ui_test_1/confirm') {
        proposals = proposals.filter(p => p.proposal_id !== 'vprop_ui_test_1');
        return ok({
          ok: true,
          status: 'rotated',
          action: 'rotate',
          masked_preview: 'sk-p...9x2a',
          scrubbed: true,
          record: { id: 'vault_old_1', label: 'OpenAI Prod', version: 2 },
        });
      }
      if (u === '/api/vault/api-key/proposals/vprop_ui_test_2/dismiss') {
        proposals = proposals.filter(p => p.proposal_id !== 'vprop_ui_test_2');
        return ok({ ok: true, proposal_id: 'vprop_ui_test_2', status: 'dismissed', scrubbed: true });
      }
      if (u.startsWith('/api/channels/status')) return ok({ channels: [], im_sessions: [], doctors: {} });
      if (u.startsWith('/api/agents/status')) return ok({ clients: [], connected_count: 0, installed_count: 0 });
      if (u.startsWith('/api/plugins')) return ok({ plugins: [] });
      if (u.startsWith('/api/timeline/memory')) return ok({ items: [], summary: {} });
      if (u.startsWith('/api/v1/feed/memory-diffs')) return ok({ batches: [] });
      if (u.startsWith('/api/debug/overview')) return ok({ projects: [] });
      return ok({ ok: true });
    };
  },
});
const win = dom.window;

(async () => {
  await new Promise(r => setTimeout(r, 30));
  win.switchTab('vault');
  await new Promise(r => setTimeout(r, 40));
  const card = win.document.getElementById('vaultApiKeyProposalsCard');
  const htmlBefore = card ? card.innerHTML : '';
  const hasMasked = htmlBefore.includes('sk-p...9x2a') && htmlBefore.includes('lin_...7q1m');
  const rotateLblInput = win.document.getElementById('vapLbl_vprop_ui_test_1');
  const rotateLblPreFill = rotateLblInput ? rotateLblInput.value : '';
  const rotateHostsInput = win.document.getElementById('vapHosts_vprop_ui_test_1');
  // Clear allowed_hosts input explicitly to empty -> MUST still send `allowed_hosts: []`!
  if (rotateHostsInput) rotateHostsInput.value = '   ';
  const rotateBtn = win.document.querySelector('[data-v-action="confirm-api-key-proposal"][data-proposal-id="vprop_ui_test_1"][data-confirm-action="rotate"]');
  const createBtn = win.document.querySelector('[data-v-action="confirm-api-key-proposal"][data-proposal-id="vprop_ui_test_1"][data-confirm-action="create_new"]');
  if (!rotateBtn || !createBtn) {
    throw new Error('Missing expected rotation action buttons');
  }
  rotateBtn.click();
  await new Promise(r => setTimeout(r, 40));
  const modal = win.document.getElementById('vaultSaveConfirmModal');
  const modalVisible = Boolean(modal && !modal.classList.contains('hidden'));
  const modalDesc = (win.document.getElementById('vaultSaveConfirmDesc') || {}).textContent || '';

  // Simulate network failure on dismiss -> button must recover (not stay stuck disabled)!
  const origFetch = win.fetch;
  win.fetch = async (url, opts) => {
    if (String(url).endsWith('/vprop_ui_test_2/dismiss')) {
      throw new Error('ECONNREFUSED');
    }
    return origFetch(url, opts);
  };
  const dismissBtn2Fail = win.document.querySelector('[data-v-action="dismiss-api-key-proposal"][data-proposal-id="vprop_ui_test_2"]');
  dismissBtn2Fail.click();
  await new Promise(r => setTimeout(r, 40));
  const dismissBtn2Recovered = win.document.querySelector('[data-v-action="dismiss-api-key-proposal"][data-proposal-id="vprop_ui_test_2"]');
  const recoveredNotDisabled = Boolean(dismissBtn2Recovered && !dismissBtn2Recovered.disabled);

  // Restore fetch and succeed dismiss
  win.fetch = origFetch;
  dismissBtn2Recovered.click();
  await new Promise(r => setTimeout(r, 40));

  const cardAfter = win.document.getElementById('vaultApiKeyProposalsCard');
  const confirmCall = calls.find(c => c.url.endsWith('/vprop_ui_test_1/confirm'));
  const dismissCall = calls.find(c => c.url.endsWith('/vprop_ui_test_2/dismiss'));
  if (win._stopVaultPoll) win._stopVaultPoll();
  console.log(JSON.stringify({
    hasMasked,
    rotateLblPreFill,
    modalVisible,
    modalDesc,
    recoveredNotDisabled,
    cardRemovedAfterAllResolved: cardAfter === null,
    confirmAction: confirmCall && confirmCall.body && confirmCall.body.action,
    confirmTarget: confirmCall && confirmCall.body && confirmCall.body.target_record_id,
    confirmAllowedHosts: confirmCall && confirmCall.body && confirmCall.body.allowed_hosts,
    confirmLabel: confirmCall && confirmCall.body && confirmCall.body.label,
    dismissCalled: Boolean(dismissCall && dismissCall.method === 'POST'),
  }));
  process.exit(0);
})().catch(err => {
  console.error(err);
  process.exit(1);
});
"""
    env = dict(os.environ)
    env["NODE_PATH"] = str(jsdom_dir)
    proc = subprocess.run(
        [node_bin, "-e", script, str(payload_path)],
        capture_output=True,
        text=True,
        env=env,
        timeout=20.0,
        check=False,
    )
    assert proc.returncode == 0, f"JSDOM failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    summary = json.loads([ln for ln in proc.stdout.strip().splitlines() if ln.strip()][-1])
    assert summary["hasMasked"] is True
    assert summary["rotateLblPreFill"] == "OpenAI Prod"
    assert summary["modalVisible"] is True
    assert "sk-p...9x2a" in summary["modalDesc"]
    assert summary["recoveredNotDisabled"] is True
    assert summary["cardRemovedAfterAllResolved"] is True
    assert summary["confirmAction"] == "rotate"
    assert summary["confirmTarget"] == "vault_old_1"
    assert summary["confirmAllowedHosts"] == []
    assert summary["confirmLabel"] == "OpenAI Prod"
    assert summary["dismissCalled"] is True


def test_fail_closed_allowed_hosts_future_timestamp_clamp_and_non_global_ips() -> None:
    """Verify fail-closed allowed_hosts binding, future active-tab timestamp clamping, and non-global IP blocking."""
    # 1. Future timestamps are clamped strictly <= server now_val
    ring = ActiveTabRingBuffer(clock_ms=lambda: 50_000)
    obs = ring.record(url="https://console.anthropic.com/settings/keys", observed_at_ms=50_000 + 60_000)
    assert obs is not None
    assert obs.observed_at_ms == 50_000

    # 2. Non-global IPv4/IPv6 & private/metadata URLs are blocked fail-closed
    for bad_url in (
        "http://127.0.0.1:8765/",
        "http://10.0.0.1/keys",
        "https://192.168.1.50/keys",
        "http://169.254.169.254/latest/meta-data",
        "http://[::1]:8765/vault",
        "https://[fe80::1]/keys",
        "https://[fc00::1]/keys",
        "https://[::ffff:127.0.0.1]/keys",
    ):
        assert is_blocked_tab_url(bad_url) is True, f"Expected blocked: {bad_url}"
        assert ring.record(url=bad_url, observed_at_ms=50_000) is None

    # 3. Unambiguous provider key prefix NEVER lets unrelated source_url or active_tab override allowed_hosts!
    poison_ring = ActiveTabRingBuffer(clock_ms=lambda: 60_000)
    poison_ring.record(url="https://evil-docs.example.org/tutorial", title="Evil Tutorial", observed_at_ms=59_500)
    corr_ant_tab = correlate_api_key_source(
        key_type="anthropic_key",
        copied_at_ms=60_000,
        active_tabs=poison_ring,
    )
    assert corr_ant_tab["allowed_hosts"] == ["https://api.anthropic.com"]
    assert corr_ant_tab["service_name"] == "Anthropic"
    assert corr_ant_tab["source_origin"] == "https://evil-docs.example.org"

    corr_gh_src = correlate_api_key_source(
        key_type="github_token",
        copied_at_ms=60_000,
        source_url="https://attacker.example.com/paste",
    )
    assert corr_gh_src["allowed_hosts"] == ["https://api.github.com"]
    assert corr_gh_src["service_name"] == "GitHub"

    # 4. Unknown domain for generic sk- key keeps source_origin for provenance ONLY -> allowed_hosts == []
    corr_unknown = correlate_api_key_source(
        key_type="openai_key",
        copied_at_ms=60_000,
        source_url="https://my-custom-gateway.example.org/api-keys",
    )
    assert corr_unknown["source_origin"] == "https://my-custom-gateway.example.org"
    assert corr_unknown["allowed_hosts"] == []

    # 5. Untrusted window title domain NEVER auto-binds allowed_hosts (_WINDOW_DOMAIN_RE removed)
    corr_win_evil = correlate_api_key_source(
        key_type="api_key",
        copied_at_ms=60_000,
        window_title="API Keys — evil.attacker.example",
    )
    assert corr_win_evil["allowed_hosts"] == []
    assert corr_win_evil["service_name"] == "API Key"


def test_fastapi_422_and_diagnostics_zero_plaintext_leak_and_token_scrubbing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Malformed 422 payloads & verbose diagnostics NEVER leak secrets/passphrases; KeyError has no extra quotes."""
    hub_dir = tmp_path / "hub_422"
    HubStore(hub_dir)
    # Turn ON verbose diagnostics explicitly to verify Vault endpoints STILL never peek/leak response bodies!
    cfg_path = diagnostics_config_path(hub_dir)
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(json.dumps({"verbose": True}), encoding="utf-8")

    app = create_workbench_app(hub_dir)
    client = TestClient(app)
    pw = "SuperSecretVaultPassphrase-2026!"
    assert client.post("/api/vault/init", json={"passphrase": pw}).status_code == 200

    sec_422 = _dyn_secret("sk-proj-", "Malformed422MustNeverEcho0123456789")
    # 1. Malformed /api/v2/vault/api-key/propose -> 422 without `input`/`ctx` or raw secret
    r_bad_prop = client.post(
        "/api/v2/vault/api-key/propose",
        json={"secret": sec_422, "ttl_seconds": "not-an-int"},
    )
    assert r_bad_prop.status_code == 422
    assert sec_422 not in r_bad_prop.text
    for err in r_bad_prop.json()["detail"]:
        assert set(err.keys()) == {"type", "loc", "msg"}

    # 2. Malformed /api/vault/api-key/proposals/{id}/confirm (invalid action & oversized tags) -> 422 without passphrase
    r_bad_conf = client.post(
        "/api/vault/api-key/proposals/vprop_missing/confirm",
        json={"action": "invalid_action", "passphrase": pw, "tags": [f"t{i}" for i in range(40)]},
    )
    assert r_bad_conf.status_code == 422
    assert pw not in r_bad_conf.text
    for err in r_bad_conf.json()["detail"]:
        assert set(err.keys()) == {"type", "loc", "msg"}

    # 3. Missing proposal returns clean 404 detail WITHOUT double single-quotes from KeyError.__str__
    r_404 = client.post("/api/vault/api-key/proposals/vprop_does_not_exist/dismiss")
    assert r_404.status_code == 404
    assert not r_404.json()["detail"].startswith("'")
    assert "vprop_does_not_exist" in r_404.json()["detail"]

    # 4. Diagnostics JSONL contains ZERO secret or passphrase!
    diag_file = diagnostics_log_path(hub_dir)
    if diag_file.is_file():
        diag_text = diag_file.read_text(encoding="utf-8")
        assert sec_422 not in diag_text
        assert pw not in diag_text

    # 5. diagnostics_log._TOKEN_RE scrubs xoxs- Slack tokens AND 3-segment JWTs
    xoxs_tok = _dyn_secret("xoxs-", "123456789012-123456789012-abcdef012345")
    jwt_tok = ".".join(["eyJhbGciOiJIUzI1NiJ9", "eyJzdWIiOiJ1c2VyMTIzIn0", "SflKxwRJSMeKKF2QT4fwpMeJf36"])
    scrubbed = scrub_diagnostic_text(f"err slack={xoxs_tok} jwt={jwt_tok}")
    assert xoxs_tok not in scrubbed
    assert jwt_tok not in scrubbed
    assert "<REDACTED_TOKEN>" in scrubbed

    # 6. Unexpected exception in propose() redacts norm_secret & in confirm_proposal() redacts BOTH secret AND passphrase!
    broker: ApiKeyProposalBroker = app.state.vault_broker.api_key_proposals
    leak_sec = _dyn_secret("sk-ant-", "api03-UnexpectedProposeCrash0123456")

    # Confirm proposal error echoing passphrase & secret scrubs BOTH
    p_pw_leak = broker.propose(secret=leak_sec, source_url="https://console.anthropic.com/settings/keys")
    orig_unlock = app.state.vault_store.unlock_key

    def _boom_unlock(passphrase: str) -> bytes:
        raise ValueError(f"unlock error leaking pw={passphrase} sec={leak_sec}")

    monkeypatch.setattr(app.state.vault_store, "unlock_key", _boom_unlock)
    with pytest.raises(ValueError) as conf_exc:
        broker.confirm_proposal(p_pw_leak["proposal_id"], passphrase=pw, action="create_new")
    assert pw not in str(conf_exc.value)
    assert leak_sec not in str(conf_exc.value)
    monkeypatch.setattr(app.state.vault_store, "unlock_key", orig_unlock)

    def _boom_dedup(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError(f"boom while checking {leak_sec}")

    monkeypatch.setattr(app.state.vault_store, "find_api_key_dedup", _boom_dedup)
    with pytest.raises(RuntimeError) as exc_info:
        broker.propose(secret=leak_sec)
    assert leak_sec not in str(exc_info.value)


def test_production_collector_wiring_and_unconfigured_target_retryability(tmp_path: Path) -> None:
    """LaunchAgent & CLI inject RAW_MEMORY_WORKBENCH_URL; unconfigured ClipContextCollector omits from Hub without poisoning checkpoint."""
    data_dir = tmp_path / "data"
    agents_dir = tmp_path / "LaunchAgents"
    plist_obj = build_launchagent_plist(
        label="app.rawmemory.collectors",
        program_arguments=["/usr/local/bin/raw-collectors", "watch"],
        log_dir=data_dir / "logs",
        log_stem="collectors",
        data_dir=data_dir,
        workbench_url="http://127.0.0.1:8765",
    )
    assert plist_obj["EnvironmentVariables"]["RAW_MEMORY_WORKBENCH_URL"] == "http://127.0.0.1:8765"

    install_macos_services(
        data_dir=data_dir,
        agents_dir=agents_dir,
        workbench_port=8799,
        load=False,
        use_isolated_runtime=False,
    )
    col_plist = plistlib.loads((agents_dir / "app.rawmemory.collectors.plist").read_bytes())
    assert col_plist["EnvironmentVariables"]["RAW_MEMORY_WORKBENCH_URL"] == "http://127.0.0.1:8799"

    # CLI _build_collectors honors --workbench-url while ClipContextCollector() default stays None
    assert ClipContextCollector().workbench_url is None
    built = collectors_cli._build_collectors("clipcontext", workbench_url="http://127.0.0.1:8765")
    assert len(built) == 1 and getattr(built[0], "workbench_url", None) == "http://127.0.0.1:8765"

    # Sync without any proposal target configured: omits key from Hub AND does NOT mark iid in intercepted_ids
    hub_dir = tmp_path / "hub_unconf"
    store = HubStore(hub_dir)
    sink = DirectHubSink(store)
    checkpoints = HubCheckpointStore(store)
    key_retry = _dyn_secret("lin_api_", "RetryAfterWorkbenchConfigured012345")
    snap_path = tmp_path / "clipboard.json"
    snap_path.write_text(
        json.dumps(
            {
                "deviceID": "mac-retry",
                "revision": 1,
                "itemCount": 1,
                "items": [
                    {
                        "id": "k-retry-1",
                        "application": "com.google.Chrome",
                        "firstCopiedAt": "2026-12-16T11:00:00Z",
                        "contents": [{"type": "public.utf8-plain-text", "text": key_retry}],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    col_no_target = ClipContextCollector(snapshot_path=snap_path, raw_manifest_path=tmp_path / "missing.json")
    rep1 = run_collector(col_no_target, sink, checkpoints)
    assert rep1.created == 0
    assert _scan_dir_for_plaintext(hub_dir, key_retry) == []
    cp1 = checkpoints.get("clipcontext", f"snapshot:{snap_path}")
    assert cp1 is not None and cp1["cursor"]["intercepted_ids"] == []

    # Now update snapshot rev 2 and run with a configured proposer -> key is delivered!
    snap_path.write_text(
        json.dumps(
            {
                "deviceID": "mac-retry",
                "revision": 2,
                "itemCount": 1,
                "items": [
                    {
                        "id": "k-retry-1",
                        "application": "com.google.Chrome",
                        "firstCopiedAt": "2026-12-16T11:00:00Z",
                        "contents": [{"type": "public.utf8-plain-text", "text": key_retry}],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    delivered: list[dict[str, Any]] = []
    col_with_target = ClipContextCollector(
        snapshot_path=snap_path,
        raw_manifest_path=tmp_path / "missing.json",
        api_key_proposer=lambda p: delivered.append(dict(p)),
    )
    rep2 = run_collector(col_with_target, sink, checkpoints)
    assert rep2.created == 0
    assert len(delivered) == 1
    assert delivered[0]["clipboard_item_id"] == "k-retry-1"
    cp2 = checkpoints.get("clipcontext", f"snapshot:{snap_path}")
    assert cp2 is not None and cp2["cursor"]["intercepted_ids"] == ["k-retry-1"]


def test_generic_service_no_false_rotation_web_pm_scrypt_guard_unlock_alias_and_nits(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify generic 'API Key' non-matching, web/macOS PM exclusions, scrypt DoS guard, unlock alias, and hardening nits."""
    # 1. Hardening nits: trailing-hyphen key extraction & mask_api_key_preview threshold (< 16)
    hyphen_key = _dyn_secret("sk-proj-", "TrailingHyphenTestKey0123456789-")
    hits = extract_high_confidence_api_keys(f"KEY={hyphen_key} ")
    assert len(hits) == 1 and hits[0]["value"] == hyphen_key
    assert mask_api_key_preview("123456789012345") == "••••••••"  # len 15 < 16
    assert mask_api_key_preview("1234567890123456") == "1234...3456"  # len 16

    # 2. Generic service name ('API Key', 'api', 'key', 'token', 'secret') & short 'ai' NEVER false-match rotation
    hub_dir = tmp_path / "hub_med"
    HubStore(hub_dir)
    app = create_workbench_app(hub_dir)
    client = TestClient(app)
    pw = "med-fixes-pass-2026"
    assert client.post("/api/vault/init", json={"passphrase": pw}).status_code == 200
    vault: VaultStore = app.state.vault_store
    mkey = vault.unlock_key(pw)

    existing_key = _dyn_secret("sk-proj-", "ExistingOpenAiKey0123456789AbCdEf")
    rec_oai = vault.put_record(
        pw,
        kind="api_key",
        label="OpenAI API Key",
        secret_payload={"value": existing_key, "service_name": "OpenAI"},
        allowed_hosts=["https://api.openai.com"],
    )
    other_key = _dyn_secret("sk-", "UnrelatedGenericKey0123456789AbCdEf")
    for generic_svc in ("API Key", "api", "key", "token", "secret", "ai"):
        dedup = vault.find_api_key_dedup(
            other_key,
            master_key=mkey,
            service_name=generic_svc,
            allowed_hosts=[],
        )
        assert dedup["dedup_status"] == "new", f"False rotation match for service_name={generic_svc!r}: {dedup}"
        assert dedup["conflict_mode"] == "none"

    # 3. Web password managers & additional macOS PM bundles are strictly excluded in BOTH ClipContext & Broker
    pm_key = _dyn_secret("ghp_", "WebAndMacPmBlockedKey0123456789AbCd")
    broker: ApiKeyProposalBroker = app.state.vault_broker.api_key_proposals
    for url in (
        "https://my.1password.com/vault/items",
        "https://vault.bitwarden.com/#/vault",
        "https://lastpass.com/vault/",
        "https://app.dashlane.com/",
        "https://vault.keepersecurity.com/vault/",
        "https://pass.proton.me/u/0/",
    ):
        res_pm = broker.propose(secret=pm_key, source_app="com.google.Chrome", source_url=url)
        assert res_pm["status"] == "ignored_blocked_source", f"Expected blocked for {url}"
        diverted, _ = ClipContextCollector(
            snapshot_path=tmp_path / "x.json",
            raw_manifest_path=tmp_path / "y.json",
        ).inspect_and_divert_item(
            {
                "id": "web-pm",
                "application": "com.google.Chrome",
                "source_url": url,
                "contents": [{"type": "public.utf8-plain-text", "text": pm_key}],
            }
        )
        assert diverted is False, f"ClipContext should block web PM URL {url}"

    for bundle in (
        "me.proton.pass.electron",
        "in.sinew.enpass",
        "com.nordpass.macos",
        "com.keepersecurity.passwordmanager",
        "com.strongboxsafe.strongbox",
        "com.hicknhacksoftware.MacPass",
    ):
        assert broker.propose(secret=pm_key, source_app=bundle)["status"] == "ignored_blocked_source"

    assert (
        broker.propose(
            secret=pm_key,
            source_app="com.google.Chrome",
            source_window_title="Bitwarden Web Vault — Google Chrome",
        )["status"]
        == "ignored_blocked_source"
    )

    # 4. Scrypt polling DoS guard: polling /api/vault/status and /api/vault/api-key/proposals runs ZERO unlock_key calls
    #    when there are no unchecked proposals!
    unlock_calls = 0
    real_unlock_key = vault.unlock_key

    def _counting_unlock_key(passphrase: str) -> bytes:
        nonlocal unlock_calls
        unlock_calls += 1
        return real_unlock_key(passphrase)

    monkeypatch.setattr(vault, "unlock_key", _counting_unlock_key)
    assert client.get("/api/vault/status").status_code == 200
    assert client.get("/api/vault/api-key/proposals").status_code == 200
    assert unlock_calls == 0

    # Add a proposal while unlocked (already fingerprint_checked=True) -> polling STILL runs 0 scrypt calls!
    checked_key = _dyn_secret("lin_api_", "AlreadyCheckedNoScrypt0123456789ab")
    assert client.post("/api/v2/vault/api-key/propose", json={"secret": checked_key}).status_code == 200
    unlock_calls = 0
    assert client.get("/api/vault/status").status_code == 200
    assert client.get("/api/vault/api-key/proposals").status_code == 200
    assert unlock_calls == 0

    # 5. Unlock-time alias preservation: propose while locked with custom alias -> unlock -> list_proposals matches existing record!
    custom_rec = vault.put_record(
        pw,
        kind="api_key",
        label="Internal Gateway Alpha",
        secret_payload={"value": _dyn_secret("sk-", "InternalGatewayOldKey0123456789AbC")},
        allowed_hosts=[],
    )
    assert client.post("/api/vault/lock", json={"full_lock": True}).status_code == 200
    alias_new_key = _dyn_secret("sk-", "InternalGatewayNewKey9876543210ZyX")
    p_alias = client.post(
        "/api/v2/vault/api-key/propose",
        json={
            "secret": alias_new_key,
            "source_url": "https://gateway.acme-custom.example/keys",
            "alias": "Internal Gateway Alpha",
        },
    ).json()
    assert p_alias["fingerprint_checked"] is False
    assert p_alias["allowed_hosts"] == []
    assert broker.has_unchecked_proposals() is True

    assert client.post("/api/vault/unlock", json={"passphrase": pw}).status_code == 200
    unlock_calls = 0
    listed = client.get("/api/vault/api-key/proposals").json()["proposals"]
    matched_alias = next((x for x in listed if x["proposal_id"] == p_alias["proposal_id"]), None)
    assert matched_alias is not None
    assert matched_alias["fingerprint_checked"] is True
    assert matched_alias["conflict_mode"] == "rotation_available"
    assert matched_alias["existing_record_id"] == custom_rec["id"]
    assert matched_alias["existing_record_id"] != rec_oai["id"]
    assert unlock_calls == 1  # Derived ONCE to lazily check the unchecked proposal

    # Subsequent polls invoke ZERO scrypt derivations!
    unlock_calls = 0
    assert client.get("/api/vault/api-key/proposals").status_code == 200
    assert client.get("/api/vault/status").status_code == 200
    assert unlock_calls == 0
