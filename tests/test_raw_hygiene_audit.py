"""Regression tests for REC-187: Raw Audit Gate hygiene, soft-delete FTS cleanup,
redundant index removal, idempotent `repair_raw_hygiene`, and dynamic `/api/v2/health` version.
"""

from __future__ import annotations

import importlib.metadata
import json
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from context_collectors.ai_chat.parsers import parse_antigravity_records, sanitize_turn_text
from context_eval.raw_audit import audit_raw_data
from context_eval.workbench import create_workbench_app
from context_hub.cli import main as hub_cli_main
from context_hub.models import Provenance, RawEventIn
from context_hub.store import HubStore


def _make_im_event(
    *,
    source_id: str,
    session_id: str,
    session_name: str,
    text: str,
    t_start: int,
    kind: str = "chat_message",
    actor: str = "teammate",
    extra_ctx: dict | None = None,
) -> RawEventIn:
    ctx = {
        "session_id": session_id,
        "session_name": session_name,
        **(extra_ctx or {}),
    }
    return RawEventIn(
        source="im.demo",
        kind=kind,
        t_start=t_start,
        t_end=t_start,
        actor=actor,
        project="demo-proj",
        content={"title": text[:80], "text": text},
        context=ctx,
        provenance=Provenance(
            connector="demo-im-connector",
            source_id=source_id,
            locator=f"im://demo/{session_id}#{source_id}",
        ),
        privacy={"tier": "shareable"},
    )


def test_sanitize_turn_text_unclosed_and_closed_user_request_envelopes(tmp_path: Path) -> None:
    # 1. Closed <USER_REQUEST> preserves pure-unwrap semantics
    closed = "<USER_REQUEST>\nRefactor query planner\n</USER_REQUEST>"
    cleaned, filtered = sanitize_turn_text("user", closed)
    assert cleaned == "Refactor query planner"
    assert filtered is False

    # 2. Unclosed <USER_REQUEST> (truncated transcript) strips opening tag and preserves text
    unclosed_multiline = "<USER_REQUEST>\nAudit storage index coverage across channels\nDetails..."
    cleaned_u, filtered_u = sanitize_turn_text("user", unclosed_multiline)
    assert cleaned_u == "Audit storage index coverage across channels\nDetails..."
    assert filtered_u is True
    assert not cleaned_u.startswith("<USER_REQUEST>")

    # 3. Unclosed inline <USER_REQUEST> without trailing newline
    unclosed_inline = "<USER_REQUEST>Check incremental tailing on large rollouts"
    cleaned_i, filtered_i = sanitize_turn_text("user", unclosed_inline)
    assert cleaned_i == "Check incremental tailing on large rollouts"
    assert filtered_i is True

    # 4. Preceded by <CONTEXT_SUMMARY> + unclosed <USER_REQUEST> + <ADDITIONAL_METADATA>
    mixed = (
        "<CONTEXT_SUMMARY>Previous context</CONTEXT_SUMMARY>\n"
        "<USER_REQUEST>\nKeep SQLite WAL mode\n"
        "<ADDITIONAL_METADATA>tz=UTC</ADDITIONAL_METADATA>"
    )
    cleaned_m, filtered_m = sanitize_turn_text("user", mixed)
    assert cleaned_m == "Keep SQLite WAL mode"
    assert filtered_m is True

    # 5. Empty unclosed <USER_REQUEST> is dropped completely
    assert sanitize_turn_text("user", "<USER_REQUEST>\n   \n") == ("", True)

    # 6. Orphan closing </USER_REQUEST> is stripped cleanly
    cleaned_close, filtered_close = sanitize_turn_text("user", "Fix index drift\n</USER_REQUEST>")
    assert cleaned_close == "Fix index drift"
    assert filtered_close is True

    # 7. Mid-sentence developer prose mentioning <USER_REQUEST> MUST NOT be stripped
    prose = "Please check why <USER_REQUEST> tags leaked on truncated transcripts"
    cleaned_p, filtered_p = sanitize_turn_text("user", prose)
    assert cleaned_p == prose
    assert filtered_p is False

    # 8. Unclosed blocked runtime envelopes are dropped
    for leaked in (
        "<context_pack>\n# Truncated pack without closing tag",
        "<memory_index>\nTruncated index without closing tag",
        "<in-app-browser-context>\nURL: http://localhost:3000",
    ):
        assert sanitize_turn_text("user", leaked) == ("", True)

    # 9. End-to-end Antigravity parse of truncated >4100-char unclosed <USER_REQUEST> passes audit gate
    long_prompt = "Audit detail line for storage gate verification. " * 95
    records = [
        (
            1,
            {
                "step_index": 0,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "created_at": "2026-12-06T10:00:00Z",
                "content": f"<USER_REQUEST>\n{long_prompt}",
            },
        ),
    ]
    events, _ = parse_antigravity_records(
        records, conversation_id="conv-unclosed", path=tmp_path / "transcript.jsonl"
    )
    assert len(events) == 1
    assert not events[0].content["text"].lstrip().startswith("<USER_REQUEST>")
    assert not events[0].content["title"].startswith("[antigravity] <USER_REQUEST>")

    hub_dir = tmp_path / "hub_parsed"
    store = HubStore(hub_dir)
    store.ingest_batch(events)
    report = audit_raw_data(hub_dir, probe_query="Audit")
    checks = {c.name: c for c in report.checks}
    assert checks["zero_leaked_envelopes"].passed is True
    assert checks["fts5_zero_orphans"].passed is True


def test_soft_delete_batch_and_workbench_routes_leave_zero_orphans(tmp_path: Path) -> None:
    hub_dir = tmp_path / "hub_softdel"
    store = HubStore(hub_dir)
    base_ts = 1_765_000_000_000

    # 1. Direct store.delete_raw_batch() on a blob-tiered (>4096 char) event cleans every satellite table
    long_body = ("Detailed architecture review note for AlphaProject and BetaService. " * 90).strip()
    long_ev = _make_im_event(
        source_id="long-1",
        session_id="sess-batch",
        session_name="Batch Room",
        text=long_body,
        t_start=base_ts,
    )
    res_ing = store.ingest_event(long_ev)
    long_id = res_ing["event"]["id"]

    with store._tx(False) as conn:
        assert conn.execute("SELECT COUNT(*) FROM raw_fts WHERE raw_id=?", (long_id,)).fetchone()[0] > 0
        assert conn.execute("SELECT COUNT(*) FROM raw_chunks_fts WHERE raw_id=?", (long_id,)).fetchone()[0] > 0
        assert conn.execute("SELECT COUNT(*) FROM entity_edges WHERE item_kind='raw' AND item_id=?", (long_id,)).fetchone()[0] > 0

    del_res = store.delete_raw_batch([long_id])
    assert del_res["deleted"] == 1
    assert del_res["deleted_ids"] == [long_id]
    with store._tx(False) as conn:
        assert conn.execute("SELECT deleted FROM raw_events WHERE id=?", (long_id,)).fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM raw_fts WHERE raw_id=?", (long_id,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM raw_chunks_fts WHERE raw_id=?", (long_id,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM entity_edges WHERE item_kind='raw' AND item_id=?", (long_id,)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM event_anchors WHERE event_id=?", (long_id,)).fetchone()[0] == 0

    # 2. Workbench routes: session merge near-dup, chat dedupe, and feed delete ALL leave zero orphans
    # Seed target + source sessions with a near-duplicate message (<=60s)
    store.ingest_event(
        _make_im_event(
            source_id="m-dst-1",
            session_id="sess-dst",
            session_name="Target Room",
            text="Release checklist finalized for AlphaProject",
            t_start=base_ts + 10_000,
        )
    )
    store.ingest_event(
        _make_im_event(
            source_id="m-src-dup",
            session_id="sess-src",
            session_name="Source Room",
            text="Release checklist finalized for AlphaProject",
            t_start=base_ts + 20_000,
        )
    )
    # Seed duplicate pair for /api/channels/chat/dedupe (visible_message + notification_message echo)
    store.ingest_event(
        _make_im_event(
            source_id="d-1",
            session_id="sess-dedupe",
            session_name="Dedupe Room",
            text="Duplicate capture candidate message for BetaService",
            t_start=base_ts + 100_000,
            kind="visible_message",
        )
    )
    store.ingest_event(
        _make_im_event(
            source_id="d-2",
            session_id="sess-dedupe",
            session_name="Dedupe Room",
            text="Duplicate capture candidate message for BetaService",
            t_start=base_ts + 105_000,
            kind="notification_message",
        )
    )
    # Seed feed article for DELETE /api/channels/chat/feed/{target_id}
    feed_ing = store.ingest_event(
        _make_im_event(
            source_id="feed-1",
            session_id="art_demo_001",
            session_name="Saved Feed Article",
            text="Long saved feed article about GammaPipeline " * 120,
            t_start=base_ts + 200_000,
            kind="saved_article",
            extra_ctx={"article_id": "art_demo_001"},
        )
    )
    feed_id = feed_ing["event"]["id"]

    client = TestClient(create_workbench_app(hub_dir))

    r_merge = client.post(
        "/api/channels/chat/merge",
        json={
            "source_session_id": "sess-src",
            "target_session_id": "sess-dst",
            "source": "im.demo",
        },
    )
    assert r_merge.status_code == 200, r_merge.text
    assert r_merge.json()["deduped_messages"] == 1

    r_dedupe = client.post(
        "/api/channels/chat/dedupe",
        json={"source": "im.demo", "window_minutes": 60, "dry_run": False},
    )
    assert r_dedupe.status_code == 200, r_dedupe.text
    assert r_dedupe.json()["deleted"] >= 1

    r_feed = client.delete(f"/api/channels/chat/feed/{feed_id}")
    assert r_feed.status_code == 200, r_feed.text
    assert r_feed.json()["deleted"] == 1

    # Verify zero orphans remain across raw_fts, raw_chunks_fts, and entity_edges
    with store._tx(False) as conn:
        fts_orphans = conn.execute(
            "SELECT COUNT(*) FROM raw_fts f LEFT JOIN raw_events r ON r.id = f.raw_id WHERE r.id IS NULL OR r.deleted != 0"
        ).fetchone()[0]
        chunks_orphans = conn.execute(
            "SELECT COUNT(*) FROM raw_chunks_fts f LEFT JOIN raw_events r ON r.id = f.raw_id WHERE r.id IS NULL OR r.deleted != 0"
        ).fetchone()[0]
        edge_orphans = conn.execute(
            "SELECT COUNT(*) FROM entity_edges e JOIN raw_events r ON r.id = e.item_id WHERE e.item_kind='raw' AND r.deleted != 0"
        ).fetchone()[0]
        assert fts_orphans == 0
        assert chunks_orphans == 0
        assert edge_orphans == 0

    rep = audit_raw_data(hub_dir, probe_query="AlphaProject")
    checks = {c.name: c for c in rep.checks}
    assert checks["fts5_zero_orphans"].passed is True
    assert checks["fts5_full_coverage"].passed is True


def test_raw_audit_detects_orphans_and_repair_hygiene_is_idempotent(
    tmp_path: Path, capsys
) -> None:
    hub_dir = tmp_path / "hub_repair"
    store = HubStore(hub_dir)
    base_ts = 1_765_100_000_000

    # Seed: (a) inline leaked <USER_REQUEST>, (b) blob-tiered leaked <USER_REQUEST>,
    # (c) normal prose mentioning <USER_REQUEST>, (d) pure empty <USER_REQUEST>,
    # (e) row we will orphan via raw SQL simulating historical soft-delete bug
    inline_ev = RawEventIn(
        source="ai_chat",
        kind="chat_turn",
        t_start=base_ts,
        t_end=base_ts,
        actor="self",
        project="demo-proj",
        content={
            "role": "user",
            "title": "[antigravity] <USER_REQUEST>",
            "text": "<USER_REQUEST>\nVerify inline envelope repair for NebulaEngine",
        },
        context={"provider": "antigravity", "session_id": "s1", "role": "user"},
        provenance=Provenance(connector="chat-history/antigravity", source_id="s1:m1"),
        privacy={"tier": "shareable"},
    )
    long_inner = "Verify blob-tiered envelope repair for PulsarStorage with full text retention. " * 70
    blob_ev = RawEventIn(
        source="ai_chat",
        kind="chat_turn",
        t_start=base_ts + 1000,
        t_end=base_ts + 1000,
        actor="self",
        project="demo-proj",
        content={
            "role": "user",
            "title": "[antigravity] <USER_REQUEST>",
            "text": f"<USER_REQUEST>\n{long_inner}",
        },
        context={"provider": "antigravity", "session_id": "s1", "role": "user"},
        provenance=Provenance(connector="chat-history/antigravity", source_id="s1:m2"),
        privacy={"tier": "shareable"},
    )
    prose_text = "Let us verify why <USER_REQUEST> envelopes failed on truncated logs"
    prose_ev = RawEventIn(
        source="ai_chat",
        kind="chat_turn",
        t_start=base_ts + 2000,
        t_end=base_ts + 2000,
        actor="self",
        project="demo-proj",
        content={
            "role": "user",
            "title": f"[antigravity] {prose_text}",
            "text": prose_text,
        },
        context={"provider": "antigravity", "session_id": "s1", "role": "user"},
        provenance=Provenance(connector="chat-history/antigravity", source_id="s1:m3"),
        privacy={"tier": "shareable"},
    )
    empty_env_ev = RawEventIn(
        source="ai_chat",
        kind="chat_turn",
        t_start=base_ts + 3000,
        t_end=base_ts + 3000,
        actor="self",
        project="demo-proj",
        content={
            "role": "user",
            "title": "[antigravity] <USER_REQUEST>",
            "text": "<USER_REQUEST>\n   ",
        },
        context={"provider": "antigravity", "session_id": "s1", "role": "user"},
        provenance=Provenance(connector="chat-history/antigravity", source_id="s1:m4"),
        privacy={"tier": "shareable"},
    )
    orphan_target_ev = _make_im_event(
        source_id="legacy-del-1",
        session_id="sess-legacy",
        session_name="Legacy Room",
        text="Legacy soft-deleted payload for QuasarIndex " * 130,
        t_start=base_ts + 4000,
    )

    inline_id = store.ingest_event(inline_ev)["event"]["id"]
    blob_id = store.ingest_event(blob_ev)["event"]["id"]
    prose_id = store.ingest_event(prose_ev)["event"]["id"]
    empty_id = store.ingest_event(empty_env_ev)["event"]["id"]
    orphan_id = store.ingest_event(orphan_target_ev)["event"]["id"]

    # Simulate legacy bug: raw SQL soft-delete leaving FTS/chunks/entity_edges orphans,
    # and re-create redundant idx_entity_edges_entity index to test migration/repair drop.
    with store._tx(True) as conn:
        conn.execute("UPDATE raw_events SET deleted = 1 WHERE id = ?", (orphan_id,))
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_entity_edges_entity ON entity_edges(entity, item_kind)"
        )

    # Audit BEFORE repair MUST fail both zero_leaked_envelopes and fts5_zero_orphans
    before_rep = audit_raw_data(hub_dir, probe_query="NebulaEngine")
    before_checks = {c.name: c for c in before_rep.checks}
    assert before_rep.ready_for_curation is False
    assert before_checks["zero_leaked_envelopes"].passed is False
    assert before_checks["fts5_zero_orphans"].passed is False
    assert before_rep.storage["fts_orphan_rows"] > 0
    assert before_rep.storage["chunks_fts_orphan_rows"] > 0

    # Dry-run via CLI reports all findings without mutating DB
    rc_dry = hub_cli_main(["--data-dir", str(hub_dir), "repair-hygiene", "--dry-run"])
    assert rc_dry == 0
    dry_out = json.loads(capsys.readouterr().out)
    assert dry_out["dry_run"] is True
    assert dry_out["fts_orphans_found"] == 1
    assert dry_out["fts_orphans_purged"] == 0
    assert dry_out["chunks_fts_orphans_found"] == 1
    assert dry_out["entity_edge_orphans_found"] == 1
    assert dry_out["leaked_envelopes_found"] == 3  # inline + blob + empty
    assert dry_out["leaked_envelopes_repaired"] == 0
    assert dry_out["empty_envelopes_found"] == 1
    assert dry_out["redundant_indexes_found"] == ["idx_entity_edges_entity"]
    assert dry_out["redundant_indexes_dropped"] == []

    # Live repair via CLI
    rc_run = hub_cli_main(["--data-dir", str(hub_dir), "repair-hygiene"])
    assert rc_run == 0
    run_out = json.loads(capsys.readouterr().out)
    assert run_out["dry_run"] is False
    assert run_out["fts_orphans_purged"] == 1
    assert run_out["chunks_fts_orphans_purged"] == 1
    assert run_out["entity_edge_orphans_purged"] == 1
    assert run_out["leaked_envelopes_repaired"] == 2
    assert run_out["empty_envelopes_removed"] == 1
    assert run_out["redundant_indexes_dropped"] == ["idx_entity_edges_entity"]

    # Verify repaired records + untouched prose + index plan
    with store._tx(False) as conn:
        in_row = conn.execute("SELECT * FROM raw_events WHERE id=?", (inline_id,)).fetchone()
        assert in_row["body_text"] == "Verify inline envelope repair for NebulaEngine"
        assert in_row["title"] == "[antigravity] Verify inline envelope repair for NebulaEngine"
        assert json.loads(in_row["event_json"])["context"]["reflexive_filtered"] is True

        bl_row = conn.execute("SELECT * FROM raw_events WHERE id=?", (blob_id,)).fetchone()
        assert bl_row["body_text"].startswith("Verify blob-tiered envelope repair")
        assert bl_row["title"].startswith("[antigravity] Verify blob-tiered envelope repair")
        assert bl_row["body_blob_sha256"] is not None
        full_repaired = store._resolve_full_body(bl_row)
        assert not full_repaired.lstrip().startswith("<USER_REQUEST>")
        assert full_repaired == long_inner.strip()

        pr_row = conn.execute("SELECT * FROM raw_events WHERE id=?", (prose_id,)).fetchone()
        assert pr_row["body_text"] == prose_text
        assert pr_row["title"] == f"[antigravity] {prose_text}"

        em_row = conn.execute("SELECT deleted FROM raw_events WHERE id=?", (empty_id,)).fetchone()
        assert em_row["deleted"] == 1

        # Verify idx_entity_edges_entity is gone and entity lookups still use covering PK/kind index
        idx_names = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='entity_edges'"
            ).fetchall()
        }
        assert "idx_entity_edges_entity" not in idx_names

        plan_ent = " ".join(
            str(r[3])
            for r in conn.execute(
                "EXPLAIN QUERY PLAN SELECT item_id FROM entity_edges WHERE entity = 'nebulaengine'"
            ).fetchall()
        )
        plan_kind_ent = " ".join(
            str(r[3])
            for r in conn.execute(
                "EXPLAIN QUERY PLAN SELECT item_id FROM entity_edges WHERE entity = 'nebulaengine' AND item_kind = 'raw'"
            ).fetchall()
        )
        assert "USING COVERING INDEX" in plan_ent
        assert "SCAN entity_edges" not in plan_ent
        assert "USING COVERING INDEX" in plan_kind_ent
        assert "SCAN entity_edges" not in plan_kind_ent

    # Search works on repaired turns
    search_res = store.search_context("PulsarStorage", limit=5, agent=True)
    assert any(m["id"] == blob_id for m in search_res["raw_matches"])

    # Audit AFTER repair MUST pass 100%
    after_rep = audit_raw_data(hub_dir, probe_query="NebulaEngine")
    after_checks = {c.name: c for c in after_rep.checks}
    assert after_rep.ready_for_curation is True, [
        (c.name, c.value) for c in after_rep.checks if not c.passed
    ]
    assert after_checks["zero_leaked_envelopes"].passed is True
    assert after_checks["fts5_zero_orphans"].passed is True

    # Second repair pass is strictly idempotent (zero changes)
    second = store.repair_raw_hygiene(dry_run=False)
    assert second["fts_orphans_found"] == 0
    assert second["chunks_fts_orphans_found"] == 0
    assert second["entity_edge_orphans_found"] == 0
    assert second["leaked_envelopes_found"] == 0
    assert second["leaked_envelopes_repaired"] == 0
    assert second["empty_envelopes_removed"] == 0
    assert second["redundant_indexes_found"] == []
    assert second["redundant_indexes_dropped"] == []


def test_new_store_schema_omits_redundant_entity_edges_index_and_drops_on_migrate(
    tmp_path: Path,
) -> None:
    hub_dir = tmp_path / "hub_idx"
    store = HubStore(hub_dir)
    with store._tx(False) as conn:
        idx_names = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='entity_edges'"
            ).fetchall()
        }
    assert "idx_entity_edges_entity" not in idx_names
    assert "idx_entity_edges_item" in idx_names
    assert "idx_entity_edges_kind_entity" in idx_names
    store.close()

    # Simulate an older DB carrying the redundant index and reopen HubStore -> migration drops it
    raw_conn = sqlite3.connect(str(hub_dir / "hub.sqlite3"))
    raw_conn.execute("CREATE INDEX idx_entity_edges_entity ON entity_edges(entity, item_kind)")
    raw_conn.commit()
    raw_conn.close()

    reopened = HubStore(hub_dir)
    with reopened._tx(False) as conn:
        idx_after = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='entity_edges'"
            ).fetchall()
        }
    assert "idx_entity_edges_entity" not in idx_after
    reopened.close()


def test_v2_health_reports_dynamic_package_version(tmp_path: Path) -> None:
    hub_dir = tmp_path / "hub_health"
    HubStore(hub_dir)
    client = TestClient(create_workbench_app(hub_dir))
    r = client.get("/api/v2/health")
    assert r.status_code == 200
    payload = r.json()
    expected = importlib.metadata.version("context-instrumentality")
    assert payload["version"] == expected
    assert payload["version"] != "0.4.0"
