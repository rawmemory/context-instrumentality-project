"""Integration & security regression guards from 2026-12-05 batch review."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from context_eval.workbench import create_workbench_app
from context_hub.mcp_server import _redact_expanded_payload
from context_hub.models import RawEventIn
from context_hub.store import HubStore
from context_hub.wiki_v6 import run_stage1_prescreen


def test_long_doc_chunk_hit_survives_rec113_pack_gating(tmp_path: Path) -> None:
    """REC-112 x REC-113: long doc matching only beyond 4096 chars must pass pack gating."""
    store = HubStore(tmp_path)
    filler = "Background architecture notes about generic systems.\n" * 120  # > 6000 chars
    tail = "\n## Mobile Capture Comparison\nEvaluate LiveKit Swift SDK and Omi wearable companion.\n"
    store.ingest_event(
        RawEventIn(
            source="notes.obsidian",
            kind="note",
            t_start=1_760_000_000_000,
            actor="self",
            content={"title": "Capture Research", "text": filler + tail},
            provenance={"connector": "obsidian", "source_id": "long-doc-1"},
        )
    )
    store.ingest_event(
        RawEventIn(
            source="browser",
            kind="page_visit",
            t_start=1_760_000_001_000,
            actor="self",
            content={
                "title": "Hot Feed Home",
                "url": "https://example.org/hot",
                "text": "Hot Feed Home LiveKit\nhttps://example.org/hot",
            },
            provenance={"connector": "read-for-agent/chrome", "source_id": "noise-1"},
        )
    )

    pack = store.get_context_pack(
        query="LiveKit Swift SDK Omi companion",
        max_tokens=1200,
        agent=True,
    )
    raw_ev = pack.get("raw_evidence") or []
    assert any(r["title"] == "Capture Research" for r in raw_ev)
    hit = next(r for r in raw_ev if r["title"] == "Capture Research")
    assert hit["offset"] > 4096
    assert "LiveKit" in hit["snippet"]
    assert all(r["title"] != "Hot Feed Home" for r in raw_ev)


def test_read_only_hubstore_handles_legacy_schema_without_raw_chunks_fts(tmp_path: Path) -> None:
    """HubStore(read_only=True) must work on older DBs lacking raw_chunks_fts / decayed cols."""
    store = HubStore(tmp_path)
    store.ingest_event(
        RawEventIn(
            source="notes.obsidian",
            kind="note",
            t_start=1_760_000_000_000,
            actor="self",
            content={"title": "Legacy Note", "text": "Quantum flux capacitor prototype"},
            provenance={"connector": "obsidian", "source_id": "legacy-1"},
        )
    )
    store.close()

    # Simulate pre-REC-112 database by dropping raw_chunks_fts
    conn = sqlite3.connect(str(tmp_path / "hub.sqlite3"))
    conn.execute("DROP TABLE IF EXISTS raw_chunks_fts")
    conn.commit()
    conn.close()

    ro = HubStore(tmp_path, read_only=True)
    hits = ro.list_raw(q="Quantum flux", agent=True)
    assert len(hits) == 1
    assert hits[0]["title"] == "Legacy Note"
    pack = ro.get_context_pack(query="Quantum flux", agent=True)
    assert pack["raw_evidence"]


def test_expand_evidence_redacts_nested_content_anchors_locator_and_turns() -> None:
    """REC-95/REC-114: outbound redaction must cover content.*, anchors, locator, and turns."""
    secret_tok = "sk-proj-abcdefghijklmnopqrstuvwxyz1234567890"
    payload = {
        "record": {
            "id": "ev_1",
            "body_text": f"normal body with {secret_tok}",
            "locator": f"https://api.example.com/?token={secret_tok}",
            "anchors": [f"key:{secret_tok}"],
            "content": {"text": f"nested {secret_tok}", "url": f"https://x.test/{secret_tok}"},
        },
        "exchange_window": {
            "turns": [{"title": f"turn {secret_tok}", "quote": f"quote {secret_tok}"}]
        },
    }
    cleaned = _redact_expanded_payload(payload)
    serialized = str(cleaned)
    assert secret_tok not in serialized
    assert "openai_key" in (cleaned.get("outbound_redacted_tags") or [])


def test_vault_grants_pull_requires_paired_extension(tmp_path: Path) -> None:
    """Security guard (REC-111): only the owner-paired browser extension + secret token can pull blind grants."""
    app = create_workbench_app(tmp_path)
    client = TestClient(app)
    good_ext = "chrome-extension://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    rogue_ext = "chrome-extension://bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"

    # 1. Bare localhost, loopback origin, and unpaired extension all fail closed (403)
    assert client.post("/api/vault/grants/pull", json={"current_origin": "https://checkout.example.com"}).status_code == 403
    assert (
        client.post(
            "/api/vault/grants/pull",
            headers={"Origin": "http://127.0.0.1:8765"},
            json={"current_origin": "https://checkout.example.com"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/vault/grants/pull",
            headers={"Origin": good_ext},
            json={"current_origin": "https://checkout.example.com"},
        ).status_code
        == 403
    )

    # 2. Extension starts pairing; approve_url reflects request host and rogue extension cannot approve or claim it
    r_start = client.post(
        "/api/vault/extension/pair/start",
        headers={"Origin": good_ext, "Host": "127.0.0.1:8741"},
        json={"label": "Read for Agent"},
    )
    assert r_start.status_code == 200
    pair_id = r_start.json()["pair_id"]
    assert r_start.json()["approve_url"].startswith("http://127.0.0.1:8741/#/vault?pair=")
    assert client.post("/api/vault/extension/pair/approve", headers={"Origin": good_ext}, json={"pair_id": pair_id}).status_code == 403
    assert client.post("/api/vault/extension/pair/approve", json={"pair_id": pair_id, "approve": True}).status_code == 200
    assert client.post("/api/vault/extension/pair/claim", headers={"Origin": rogue_ext}, json={"pair_id": pair_id}).status_code == 403

    # 3. Single-use claim succeeds for initiating extension and rejects replay
    r_claim = client.post("/api/vault/extension/pair/claim", headers={"Origin": good_ext}, json={"pair_id": pair_id})
    assert r_claim.status_code == 200
    ext_token = r_claim.json()["extension_token"]
    assert ext_token.startswith("vext_")
    assert client.post("/api/vault/extension/pair/claim", headers={"Origin": good_ext}, json={"pair_id": pair_id}).status_code == 404

    # 4. Paired extension + valid token succeeds (200); rogue extension or bad token fails closed (403)
    assert (
        client.post(
            "/api/vault/grants/pull",
            headers={"Origin": rogue_ext, "X-RawMemory-Extension-Token": ext_token},
            json={"current_origin": "https://checkout.example.com"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/vault/grants/pull",
            headers={"Origin": good_ext, "X-RawMemory-Extension-Token": "vext_wrong"},
            json={"current_origin": "https://checkout.example.com"},
        ).status_code
        == 403
    )
    r_ok = client.post(
        "/api/vault/grants/pull",
        headers={"Origin": good_ext, "X-RawMemory-Extension-Token": ext_token},
        json={"current_origin": "https://checkout.example.com"},
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["has_pending"] is False

    # 5. Revoking pairing immediately blocks further pulls
    assert client.delete("/api/vault/extension/pair").status_code == 200
    assert (
        client.post(
            "/api/vault/grants/pull",
            headers={"Origin": good_ext, "X-RawMemory-Extension-Token": ext_token},
            json={"current_origin": "https://checkout.example.com"},
        ).status_code
        == 403
    )


def test_wiki_v6_stage1_prescreen_filters_im_ocr_noise(tmp_path: Path) -> None:
    """REC-114: run_stage1_prescreen must invoke is_garbled_or_duplicate_ocr on IM OCR streams."""
    store = HubStore(tmp_path)
    for idx, text in enumerate(
        [
            "###@@@$$$%%%^^^&&&***",
            "正常讨论数据库索引优化和发布节奏",
            "正常讨论数据库索引优化和发布节奏",
        ]
    ):
        store.ingest_event(
            RawEventIn(
                source="im.desktop",
                kind="ocr",
                t_start=1_760_000_000_000 + idx * 1000,
                actor="self",
                content={"title": "Chat", "text": text},
                provenance={"connector": "im-ocr", "source_id": f"ocr-{idx}"},
                privacy={"tier": "shareable", "pii_tags": []},
            )
        )
    store.close()

    report = run_stage1_prescreen(tmp_path / "hub.sqlite3", as_of_date="2026-12-05")
    noise = report.get("excluded_ocr_noise") or {}
    assert noise.get("high_symbol_noise", 0) >= 1
    assert noise.get("duplicate_frame", 0) >= 1
