"""Tests for REC-283: Vault Post-Approval UX, Extension Auto-Fill Routing & Plain-Language Fallback."""

from __future__ import annotations

import sys
from pathlib import Path

from fastapi.testclient import TestClient

from context_eval.workbench import create_workbench_app
from context_hub.store import HubStore
from context_vault import VaultStore
from context_vault.entities import field_display_label

_REPO_ROOT = Path(__file__).resolve().parents[1]
_VAULT_SWIFT = _REPO_ROOT / "native" / "RawMemoryApp" / "Sources" / "RawMemoryApp" / "VaultApprovalManager.swift"


def _seed_vault(vault: VaultStore, pw: str) -> dict[str, str]:
    vault.init_vault(pw)
    cred = vault.put_record(
        pw,
        kind="credential",
        subject_id="self",
        label="Example Account",
        secret_payload={
            "service_name": "Example",
            "login_url": "https://example.com/login",
            "username": "user@example.com",
            "password": "TestPassword!2026",
            "totp_secret": "JBSWY3DPEHPK3PXP",
        },
    )
    api_key = vault.put_record(
        pw,
        kind="api_key",
        subject_id="self",
        label="Demo API Key",
        secret_payload={"value": "sk-test-REC283_KEY_VALUE_123456"},
        allowed_commands=[Path(sys.executable).name],
    )
    card = vault.put_record(
        pw,
        kind="payment_card",
        subject_id="self",
        label="Demo Card",
        secret_payload={
            "brand": "Visa",
            "cardholder_name": "DEMO USER",
            "card_number": "4242424242424242",
            "expiry_month": "12",
            "expiry_year": "2030",
            "cvv": "912",
        },
    )
    return {"cred": cred["id"], "api_key": api_key["id"], "card": card["id"]}


def test_rec283_backend_autofill_routing_and_semantic_field_labels(tmp_path: Path) -> None:
    """Backend /decide accurately signals extension autofill availability vs manual copy fallback,
    and resolves semantic field labels (e.g. 'API Key' instead of generic '密钥 / 凭据值').
    """
    hub_dir = tmp_path / "hub_rec283"
    HubStore(hub_dir)
    pw = "rec283-vault-pass-2026"
    vault = VaultStore(hub_dir / "vault")
    ids = _seed_vault(vault, pw)

    # 0. Semantic field display labels never emit legacy "密钥 / 凭据值"
    assert field_display_label("value", record_kind="api_key") == "API Key"
    assert field_display_label("value", record_kind="credential") == "登录密码"
    assert field_display_label("value") != "密钥 / 凭据值"
    assert field_display_label("api_key") == "API Key"

    app = create_workbench_app(hub_dir, enable_plugin_scheduler=False)
    client = TestClient(app)

    # 1. No browser extension paired -> blind_grant (auto_dispatch=True) signals needs_manual_copy=True
    r_req1 = client.post(
        "/api/vault/requests",
        json={
            "mode": "blind_grant",
            "agent_name": "codex",
            "record_id": ids["api_key"],
            "fields": ["value"],
            "purpose": "Paste API key into settings",
            "target_origin": "https://example.com/settings",
        },
    )
    assert r_req1.status_code == 200
    req1_id = r_req1.json()["request"]["id"]

    # Pending list already exposes semantic "API Key" label for api_key.value
    r_wait = client.get("/api/vault/requests/wait", params={"since_seq": 0, "timeout_seconds": 0})
    assert r_wait.status_code == 200
    pending_item = next(p for p in r_wait.json()["pending"] if p["id"] == req1_id)
    assert pending_item["requested_field_labels"]["value"] == "API Key"

    r_dec1 = client.post(
        f"/api/vault/requests/{req1_id}/decide",
        json={"approve": True, "passphrase": pw, "decider": "native_macos_owner"},
    )
    assert r_dec1.status_code == 200
    d1 = r_dec1.json()
    assert d1["extension_paired"] is False
    assert d1["extension_online"] is False
    assert d1["autofill_available"] is False
    assert d1["needs_manual_copy"] is True

    # Owner peek returns semantic field_labels + field_kinds (never "密钥 / 凭据值")
    r_peek = client.post(f"/api/vault/grants/{d1['grant_id']}/owner-peek", json={"passphrase": pw})
    assert r_peek.status_code == 200
    peek_data = r_peek.json()
    assert peek_data["field_labels"]["value"] == "API Key"
    assert peek_data["field_kinds"]["value"] == "api_key"
    assert "密钥 / 凭据值" not in str(peek_data)

    # 2. Pair browser extension & claim token (proving extension is live/online) -> autofill_available=True, needs_manual_copy=False!
    ext_origin = "chrome-extension://bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    p_start = client.post(
        "/api/vault/extension/pair/start",
        json={"label": "Read for Agent"},
        headers={"Origin": ext_origin},
    )
    assert p_start.status_code == 200
    pair_id = p_start.json()["pair_id"]
    p_app = client.post(
        "/api/vault/extension/pair/approve",
        json={"pair_id": pair_id, "approve": True, "passphrase": pw},
    )
    assert p_app.status_code == 200
    p_claim = client.post(
        "/api/vault/extension/pair/claim",
        json={"pair_id": pair_id},
        headers={"Origin": ext_origin},
    )
    assert p_claim.status_code == 200
    assert p_claim.json()["status"] == "paired"

    st_online = client.get("/api/vault/status").json()
    assert st_online["extension_pairing"]["paired"] is True
    assert st_online["extension_pairing"]["online"] is True

    r_req2 = client.post(
        "/api/vault/requests",
        json={
            "mode": "blind_grant",
            "agent_name": "antigravity",
            "record_id": ids["cred"],
            "fields": ["username", "password"],
            "purpose": "Sign in to Example",
            "target_origin": "https://example.com/login",
        },
    )
    assert r_req2.status_code == 200
    req2_id = r_req2.json()["request"]["id"]
    r_dec2 = client.post(
        f"/api/vault/requests/{req2_id}/decide",
        json={"approve": True, "passphrase": pw, "decider": "native_macos_owner"},
    )
    assert r_dec2.status_code == 200
    d2 = r_dec2.json()
    assert d2["extension_paired"] is True
    assert d2["extension_online"] is True
    assert d2["autofill_available"] is True
    assert d2["needs_manual_copy"] is False

    # 3. Fresh Workbench instance with pairing file on disk but ZERO live extension activity -> fail-safe manual copy fallback!
    app_restarted = create_workbench_app(hub_dir, enable_plugin_scheduler=False)
    client2 = TestClient(app_restarted)
    r_req3 = client2.post(
        "/api/vault/requests",
        json={
            "mode": "blind_grant",
            "agent_name": "antigravity",
            "record_id": ids["card"],
            "fields": ["card_number", "cvv"],
            "purpose": "Checkout card",
            "target_origin": "https://example.com/checkout",
        },
    )
    req3_id = r_req3.json()["request"]["id"]
    r_dec3 = client2.post(
        f"/api/vault/requests/{req3_id}/decide",
        json={"approve": True, "passphrase": pw, "decider": "native_macos_owner"},
    )
    assert r_dec3.status_code == 200
    d3 = r_dec3.json()
    assert d3["extension_paired"] is True
    assert d3["extension_online"] is False
    assert d3["autofill_available"] is False
    assert d3["needs_manual_copy"] is True

    # Once paired extension pings a real endpoint, online flips back to True!
    assert client2.get("/api/v2/health", headers={"Origin": ext_origin}).status_code == 200
    r_req4 = client2.post(
        "/api/vault/requests",
        json={
            "mode": "blind_grant",
            "agent_name": "antigravity",
            "record_id": ids["cred"],
            "fields": ["password"],
            "purpose": "Login again",
            "target_origin": "https://example.com/login",
        },
    )
    r_dec4 = client2.post(
        f"/api/vault/requests/{r_req4.json()['request']['id']}/decide",
        json={"approve": True, "passphrase": pw, "decider": "native_macos_owner"},
    )
    assert r_dec4.json()["autofill_available"] is True
    assert r_dec4.json()["needs_manual_copy"] is False

    # 4. Re-pairing (same or different extension) BEFORE /pair/claim MUST immediately clear stale online status!
    ext_origin_b = "chrome-extension://cccccccccccccccccccccccccccccccc"
    p_start_b = client2.post(
        "/api/vault/extension/pair/start",
        json={"label": "Read for Agent B"},
        headers={"Origin": ext_origin_b},
    )
    assert p_start_b.status_code == 200
    pair_id_b = p_start_b.json()["pair_id"]
    p_app_b = client2.post(
        "/api/vault/extension/pair/approve",
        json={"pair_id": pair_id_b, "approve": True, "passphrase": pw},
    )
    assert p_app_b.status_code == 200

    # Before Extension B claims, online MUST be False (stale activity from Extension A must NOT leak!)
    st_repair_unclaimed = client2.get("/api/vault/status").json()
    assert st_repair_unclaimed["extension_pairing"]["paired"] is True
    assert st_repair_unclaimed["extension_pairing"]["online"] is False
    # Old Extension A hitting /api/v2/health must NOT mark Extension B online
    assert client2.get("/api/v2/health", headers={"Origin": ext_origin}).status_code == 200
    assert client2.get("/api/vault/status").json()["extension_pairing"]["online"] is False

    r_req_repair = client2.post(
        "/api/vault/requests",
        json={
            "mode": "blind_grant",
            "agent_name": "antigravity",
            "record_id": ids["cred"],
            "fields": ["password"],
            "purpose": "Login before new extension claims",
            "target_origin": "https://example.com/login",
        },
    )
    r_dec_repair = client2.post(
        f"/api/vault/requests/{r_req_repair.json()['request']['id']}/decide",
        json={"approve": True, "passphrase": pw, "decider": "native_macos_owner"},
    )
    assert r_dec_repair.status_code == 200
    assert r_dec_repair.json()["extension_paired"] is True
    assert r_dec_repair.json()["extension_online"] is False
    assert r_dec_repair.json()["autofill_available"] is False
    assert r_dec_repair.json()["needs_manual_copy"] is True

    # Once Extension B claims, it becomes online cleanly
    p_claim_b = client2.post(
        "/api/vault/extension/pair/claim",
        json={"pair_id": pair_id_b},
        headers={"Origin": ext_origin_b},
    )
    assert p_claim_b.status_code == 200
    assert client2.get("/api/vault/status").json()["extension_pairing"]["online"] is True

    # 5. Revoking pairing immediately turns off autofill_available
    assert client2.delete("/api/vault/extension/pair").status_code == 200
    r_req5 = client2.post(
        "/api/vault/requests",
        json={
            "mode": "blind_grant",
            "agent_name": "antigravity",
            "record_id": ids["cred"],
            "fields": ["password"],
            "purpose": "Login after unpair",
            "target_origin": "https://example.com/login",
        },
    )
    r_dec5 = client2.post(
        f"/api/vault/requests/{r_req5.json()['request']['id']}/decide",
        json={"approve": True, "passphrase": pw, "decider": "native_macos_owner"},
    )
    assert r_dec5.json()["extension_paired"] is False
    assert r_dec5.json()["autofill_available"] is False
    assert r_dec5.json()["needs_manual_copy"] is True

    # 6. First-match field_kinds consistency when subject has multiple records sharing "value"
    vault.put_record(
        pw,
        kind="note",
        subject_id="self",
        label="Later Note With Value",
        secret_payload={"value": "some-note-body"},
    )
    r_req_multi = client2.post(
        "/api/vault/requests",
        json={
            "mode": "blind_grant",
            "agent_name": "codex",
            "subject_id": "self",
            "fields": ["value"],
            "purpose": "Use primary value field",
            "target_origin": "https://example.com/api",
        },
    )
    r_dec_multi = client2.post(
        f"/api/vault/requests/{r_req_multi.json()['request']['id']}/decide",
        json={"approve": True, "passphrase": pw, "decider": "native_macos_owner"},
    )
    r_peek_multi = client2.post(
        f"/api/vault/grants/{r_dec_multi.json()['grant_id']}/owner-peek",
        json={"passphrase": pw},
    )
    assert r_peek_multi.status_code == 200
    assert r_peek_multi.json()["field_kinds"]["value"] == "api_key"
    assert r_peek_multi.json()["field_labels"]["value"] == "API Key"

    # 7. Non-manual modes (blind_exec, blind_grant with auto_dispatch=False) report needs_manual_copy=False
    r_exec = client2.post(
        "/api/vault/requests",
        json={
            "mode": "blind_exec",
            "agent_name": "claude_code",
            "purpose": "Run local script",
            "env_bindings": {"DEMO_KEY": ids["api_key"]},
            "command": [sys.executable, "-c", "print('ok')"],
        },
    )
    r_exec_dec = client2.post(
        f"/api/vault/requests/{r_exec.json()['request']['id']}/decide",
        json={"approve": True, "passphrase": pw, "decider": "native_macos_owner"},
    )
    assert r_exec_dec.status_code == 200
    assert r_exec_dec.json()["needs_manual_copy"] is False

    r_cli_grant = client2.post(
        "/api/vault/requests",
        json={
            "mode": "blind_grant",
            "agent_name": "claude_code",
            "record_id": ids["cred"],
            "fields": ["password"],
            "purpose": "Direct CLI redeem",
            "target_origin": "https://example.com/login",
            "auto_dispatch": False,
        },
    )
    r_cli_dec = client2.post(
        f"/api/vault/requests/{r_cli_grant.json()['request']['id']}/decide",
        json={"approve": True, "passphrase": pw, "decider": "native_macos_owner"},
    )
    assert r_cli_dec.status_code == 200
    assert r_cli_dec.json()["needs_manual_copy"] is False


def test_rec283_swift_post_approval_ux_zero_jargon_auto_dismiss_and_semantic_copy() -> None:
    """REC-283: VaultApprovalManager.swift contains ZERO crypto/engineering jargon, auto-dismisses
    with a non-blocking HUD when auto-fill/direct execution is available, and shows plain-language
    semantic copy buttons with smooth post-copy auto-dismiss in manual fallback mode.
    """
    src = _VAULT_SWIFT.read_text(encoding="utf-8")

    # 1. Strictly ZERO banned jargon in VaultApprovalManager.swift
    for forbidden in (
        "已签发单次绑定盲填令牌",
        "单次绑定盲填令牌",
        "盲填",
        "盲用",
        "密钥 / 凭据值",
        "完成并关闭",
    ):
        assert forbidden not in src, f"Forbidden jargon `{forbidden}` found in VaultApprovalManager.swift"

    # 2. Smart post-approval routing, watcher race guard & bounded non-blocking HUD
    assert "!isDeciding && res.pending.isEmpty && approvedGrantFields.isEmpty && panel != nil" in src
    assert "guard panel != nil else { return }" in src
    assert "res.needsManualCopy" in src
    assert "res.autofillAvailable" in src
    assert '"已授权，正在自动填入"' in src
    assert "private func showBriefApprovalHud(" in src
    assert "p.ignoresMouseEvents = true" in src
    assert "styleMask: [.borderless, .nonactivatingPanel]" in src
    assert "struct VaultApprovalHudView: View" in src
    hud_start = src.index("private struct VaultApprovalHudView: View")
    hud_src = src[hud_start:]
    assert ".frame(maxWidth: 340" in hud_src
    assert ".fixedSize(horizontal: true, vertical: true)" not in hud_src
    assert ".fixedSize(horizontal: false, vertical: true)" in hud_src

    # 3. Plain-language manual copy fallback title, subtitle, and semantic copy buttons
    assert '"已授权，请粘贴到 \\(host)"' in src
    assert '"点击复制后直接粘贴即可，20 秒后自动从剪贴板清除（明文不会提供给 AI）"' in src
    assert '"已复制，粘贴后可继续复制其余字段"' in src
    assert '"已复制，正在切换至下一条请求…"' in src
    for semantic_btn in (
        '"复制登录密码"',
        '"复制登录账号"',
        '"复制 API Key"',
        '"复制验证码/密钥"',
        '"复制卡号"',
        '"复制安全码"',
    ):
        assert semantic_btn in src, f"Missing semantic copy label {semantic_btn} in VaultApprovalManager.swift"

    # 4. Copy action preserves 20s concealed clipboard auto-clear, yields focus without auto-dismissing mid multi-field copy,
    #    and advances queued requests via finishApprovedGrantFallback()
    assert "VaultConcealedClipboard.copyConcealed(f.value, clearAfterSeconds: 20.0)" in src
    assert "copyAutoDismissWorkItem" in src
    assert "func finishApprovedGrantFallback()" in src
    assert "coordinator.finishApprovedGrantFallback()" in src
    assert "if !allCopied {" in src
    assert "func cancelCopyAutoDismiss()" in src
    assert "self.finishApprovedGrantFallback()" in src
