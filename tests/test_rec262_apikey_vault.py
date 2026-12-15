"""End-to-end, unit, security, and UI tests for REC-262: Clip-to-Vault API Key Interception & T3 Intake."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from context_collectors.clipcontext import ClipContextCollector
from context_collectors.runtime import (
    DirectHubSink,
    HttpHubSink,
    HubCheckpointStore,
    run_collector,
)
from context_eval.workbench import _render_workbench_html, create_workbench_app
from context_hub.diagnostics_log import diagnostics_log_path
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
    execute_vault_read,
    mask_api_key_preview,
)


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

    # 1. Record sanitized Active Tab via MV3 extension origin
    ext_origin = "chrome-extension://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    tab_secret_q = _dyn_secret("sk-proj-", "QueryParamSecretMustStrip01234567")
    r_tab = client.post(
        "/api/v2/browser/active-tab",
        json={
            "url": f"https://console.anthropic.com/settings/keys?api_key={tab_secret_q}&tab=prod#hash_secret",
            "title": f"Anthropic Console Keys {tab_secret_q}",
            "observed_at_ms": base_ts - 1800,
        },
        headers={"Origin": ext_origin},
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
        headers={"Origin": ext_origin},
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
    dyn_key = _dyn_secret("AIza", "SySecurityOriginCheck0123456789AbCd")

    # 1. MV3 extension origin allowed on /api/v2/browser/active-tab
    r_ext_tab = client.post(
        "/api/v2/browser/active-tab",
        json={"url": "https://aistudio.google.com/apikey", "title": "Google AI Studio"},
        headers={"Origin": ext_origin},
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

  const dismissBtn2 = win.document.querySelector('[data-v-action="dismiss-api-key-proposal"][data-proposal-id="vprop_ui_test_2"]');
  if (!dismissBtn2) {
    throw new Error('Missing dismiss button for second proposal');
  }
  dismissBtn2.click();
  await new Promise(r => setTimeout(r, 40));

  const cardAfter = win.document.getElementById('vaultApiKeyProposalsCard');
  const confirmCall = calls.find(c => c.url.endsWith('/vprop_ui_test_1/confirm'));
  const dismissCall = calls.find(c => c.url.endsWith('/vprop_ui_test_2/dismiss'));
  if (win._stopVaultPoll) win._stopVaultPoll();
  console.log(JSON.stringify({
    hasMasked,
    modalVisible,
    modalDesc,
    cardRemovedAfterAllResolved: cardAfter === null,
    confirmAction: confirmCall && confirmCall.body && confirmCall.body.action,
    confirmTarget: confirmCall && confirmCall.body && confirmCall.body.target_record_id,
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
    assert summary["modalVisible"] is True
    assert "sk-p...9x2a" in summary["modalDesc"]
    assert summary["cardRemovedAfterAllResolved"] is True
    assert summary["confirmAction"] == "rotate"
    assert summary["confirmTarget"] == "vault_old_1"
    assert summary["dismissCalled"] is True
