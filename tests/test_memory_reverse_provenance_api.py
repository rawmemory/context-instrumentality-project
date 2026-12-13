"""Comprehensive tests for REC-151: Cross-Channel Reverse Provenance & 2,000+ Scale Hardening.

Covers:
  1. `fetch_derived_artifact_counts(conn, raw_ids)` helper:
     - Accurate batched `derived_count`, `derived_memory_count`, `derived_decision_count`
       via `idx_mem_ev_raw` / `idx_dec_ev_raw` (`EXPLAIN QUERY PLAN` verified).
     - Excludes soft-deleted memories (`deleted = 1`) and retracted decisions (`status = 'retracted'`).
  2. Channel API enrichment:
     - `GET /api/channels/source/{source}/events`
     - `GET /api/channels/ai_chat/session/{session_id}/turns`
     - `GET /api/channels/chat/session/{session_id}/messages`
     - `GET /api/channels/browser/recent`
     - `GET /api/channels/source/event/{event_id}/full`
  3. 2,000+ scale benchmark & pagination regression (`2,000 memories + 500 decisions + 2,500 raw events`):
     - `GET /api/memory/atlas?limit=100&offset=0` & `offset=100` & tail page return accurate
       `pagination` (`total`, `limit`, `offset`, `returned`, `has_more`), non-overlapping slices,
       strictly page-bounded `evidence_index` & `episodes_index`, and complete in `< 100ms`.
     - Strict `privacy=agent` & `redact_preview=true` enforcement across paginated items,
       `evidence_index`, `episodes_index`, and `facets`.
     - `GET /api/memory/graph?mode=flow` stays `<= 80` nodes (`truncated=True`), zero dangling
       edges, and completes in `< 100ms`.
     - Batched `fetch_derived_artifact_counts` adds `< 5ms` on 200 events and excludes deleted/retracted.
"""

from __future__ import annotations

import gc
import json
import os
import time
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from context_eval.workbench import create_workbench_app
from context_eval.workbench_memory_atlas import fetch_derived_artifact_counts
from context_hub.models import (
    CurationBatchIn,
    DecisionCurationIn,
    MemoryCurationIn,
    Privacy,
    Provenance,
    RawEventIn,
    now_ms,
)
from context_hub.store import HubStore


def _ingest_event(
    store: HubStore,
    *,
    source: str,
    kind: str,
    source_id: str,
    t_start: int,
    title: str,
    text: str,
    project: str = "proj-rev",
    episode_id: str | None = None,
    context: dict[str, Any] | None = None,
    tier: str = "shareable",
) -> dict[str, Any]:
    return store.ingest_event(
        RawEventIn(
            source=source,
            kind=kind,
            t_start=t_start,
            t_end=t_start + 500,
            actor="self",
            project=project,
            episode_id=episode_id,
            content={"title": title, "text": text},
            context=context or {},
            provenance=Provenance(connector=f"test-{source}", source_id=source_id),
            privacy=Privacy(tier=tier),  # type: ignore[arg-type]
        )
    )["event"]


def test_fetch_derived_artifact_counts_and_channel_endpoints(tmp_path: Path) -> None:
    store = HubStore(tmp_path)
    base = now_ms() - 120_000

    # 1. Seed multi-channel raw events (ai_chat session, voice, clipboard, browser, im.demo)
    ev_chat_grounded = _ingest_event(
        store,
        source="ai_chat",
        kind="turn",
        source_id="rev-ai-0",
        t_start=base + 1_000,
        title="Grounded turn",
        text="Adopt deterministic SQLite indexing across all channels.",
        context={"session_id": "sess_rev_01", "provider": "codex", "turn_index": 0, "role": "user"},
    )
    ev_chat_plain = _ingest_event(
        store,
        source="ai_chat",
        kind="turn",
        source_id="rev-ai-1",
        t_start=base + 2_000,
        title="Unreferenced turn",
        text="Thanks, noted.",
        context={"session_id": "sess_rev_01", "provider": "codex", "turn_index": 1, "role": "assistant"},
    )
    ev_voice_mixed = _ingest_event(
        store,
        source="voice",
        kind="transcript",
        source_id="rev-voice-1",
        t_start=base + 3_000,
        title="Voice note with active + deleted/retracted artifacts",
        text="Voice architecture note kept for reverse provenance verification.",
    )
    ev_voice_unlinked = _ingest_event(
        store,
        source="voice",
        kind="transcript",
        source_id="rev-voice-2",
        t_start=base + 4_000,
        title="Unlinked voice memo",
        text="Short reminder without derived memories.",
    )
    ev_browser = _ingest_event(
        store,
        source="browser",
        kind="page",
        source_id="rev-br-1",
        t_start=base + 5_000,
        title="SQLite Indexing Spec",
        text="B-tree covering indexes keep reverse lookups sub-millisecond.",
        context={"domain": "sqlite.example.org", "browser": "chrome"},
    )
    ev_im = _ingest_event(
        store,
        source="im.demo",
        kind="message",
        source_id="rev-im-1",
        t_start=base + 6_000,
        title="Team check-in",
        text="Confirm weekly build schedule on Fridays.",
        context={"session_id": "room_rev_1", "session_name": "Demo Room"},
    )

    # 2. Create active, deleted, and retracted L3 artifacts
    store.save_manual_memory(
        MemoryCurationIn(
            title="Deterministic SQLite indexing",
            body="Always use covering indexes for channel reverse lookups.",
            kind="preference",
            project="proj-rev",
            scope="project",
            evidence_ids=[ev_chat_grounded["id"], ev_browser["id"]],
        )
    )
    store.save_manual_memory(
        MemoryCurationIn(
            title="Voice derived active memory",
            body="Keep reverse provenance badges calm and quiet.",
            kind="fact",
            project="proj-rev",
            scope="project",
            evidence_ids=[ev_voice_mixed["id"], ev_im["id"]],
        )
    )
    mem_deleted = store.save_manual_memory(
        MemoryCurationIn(
            title="Soft-deleted memory must be excluded",
            body="This memory will be deleted.",
            kind="fact",
            project="proj-rev",
            scope="project",
            evidence_ids=[ev_voice_mixed["id"], ev_chat_plain["id"]],
        )
    )
    store.delete_memory(mem_deleted["id"])

    batch = store.commit_curation_batch(
        CurationBatchIn(
            curator_agent="test-curator",
            decisions=[
                DecisionCurationIn(
                    project="proj-rev",
                    topic="Channel provenance index",
                    statement="Use batched GROUP BY over idx_mem_ev_raw and idx_dec_ev_raw.",
                    authority="user_confirmed",
                    evidence_ids=[ev_chat_grounded["id"]],
                ),
                DecisionCurationIn(
                    project="proj-rev",
                    topic="Retracted decision must be excluded",
                    statement="Deprecated trial decision.",
                    authority="observed",
                    evidence_ids=[ev_voice_mixed["id"], ev_chat_plain["id"]],
                ),
            ],
        )
    )
    dec_retract_id = batch["committed"]["decisions"][1]
    store.retract_decision(dec_retract_id, reason="superseded by test")

    # 3. Direct helper check + EXPLAIN QUERY PLAN check
    with store._tx(False) as conn:
        counts = fetch_derived_artifact_counts(
            conn,
            [
                ev_chat_grounded["id"],
                ev_chat_plain["id"],
                ev_voice_mixed["id"],
                ev_voice_unlinked["id"],
                ev_browser["id"],
                ev_im["id"],
            ],
        )
        assert counts[ev_chat_grounded["id"]] == {
            "derived_count": 2,
            "derived_memory_count": 1,
            "derived_decision_count": 1,
        }
        assert counts[ev_voice_mixed["id"]] == {
            "derived_count": 1,
            "derived_memory_count": 1,
            "derived_decision_count": 0,
        }
        assert ev_chat_plain["id"] not in counts
        assert ev_voice_unlinked["id"] not in counts

        plan_mem = " ".join(
            str(r[3])
            for r in conn.execute(
                "EXPLAIN QUERY PLAN SELECT me.raw_id, COUNT(DISTINCT me.memory_id) "
                "FROM memory_evidence me JOIN memories m ON m.id = me.memory_id "
                "WHERE m.deleted = 0 AND me.raw_id IN (?) GROUP BY me.raw_id",
                (ev_chat_grounded["id"],),
            ).fetchall()
        )
        plan_dec = " ".join(
            str(r[3])
            for r in conn.execute(
                "EXPLAIN QUERY PLAN SELECT de.raw_id, COUNT(DISTINCT de.decision_id) "
                "FROM decision_evidence de JOIN decisions d ON d.id = de.decision_id "
                "WHERE d.status != 'retracted' AND de.raw_id IN (?) GROUP BY de.raw_id",
                (ev_chat_grounded["id"],),
            ).fetchall()
        )
        assert "idx_mem_ev_raw" in plan_mem
        assert "idx_dec_ev_raw" in plan_dec
    store.close()

    client = TestClient(create_workbench_app(tmp_path))

    # 4. GET /api/channels/source/voice/events
    r_voice = client.get("/api/channels/source/voice/events")
    assert r_voice.status_code == 200
    v_items = {it["id"]: it for it in r_voice.json()["items"]}
    assert v_items[ev_voice_mixed["id"]]["derived_count"] == 1
    assert v_items[ev_voice_mixed["id"]]["derived_memory_count"] == 1
    assert v_items[ev_voice_mixed["id"]]["derived_decision_count"] == 0
    assert v_items[ev_voice_unlinked["id"]]["derived_count"] == 0
    assert v_items[ev_voice_unlinked["id"]]["derived_memory_count"] == 0
    assert v_items[ev_voice_unlinked["id"]]["derived_decision_count"] == 0

    # 5. GET /api/channels/ai_chat/session/{session_id}/turns
    r_turns = client.get("/api/channels/ai_chat/session/sess_rev_01/turns")
    assert r_turns.status_code == 200
    t_by_id = {t["id"]: t for t in r_turns.json()["turns"]}
    assert t_by_id[ev_chat_grounded["id"]]["derived_count"] == 2
    assert t_by_id[ev_chat_grounded["id"]]["derived_memory_count"] == 1
    assert t_by_id[ev_chat_grounded["id"]]["derived_decision_count"] == 1
    assert t_by_id[ev_chat_plain["id"]]["derived_count"] == 0

    # 6. GET /api/channels/chat/session/{session_id}/messages
    r_im = client.get("/api/channels/chat/session/room_rev_1/messages", params={"source": "im.demo"})
    assert r_im.status_code == 200
    im_item = r_im.json()["items"][0]
    assert im_item["id"] == ev_im["id"]
    assert im_item["derived_count"] == 1
    assert im_item["derived_memory_count"] == 1
    assert im_item["derived_decision_count"] == 0

    # 7. GET /api/channels/browser/recent
    r_br = client.get("/api/channels/browser/recent")
    assert r_br.status_code == 200
    br_item = next(it for it in r_br.json()["items"] if it["id"] == ev_browser["id"])
    assert br_item["derived_count"] == 1
    assert br_item["derived_memory_count"] == 1
    assert br_item["derived_decision_count"] == 0

    # 8. GET /api/channels/source/event/{event_id}/full
    r_full = client.get(f"/api/channels/source/event/{ev_chat_grounded['id']}/full")
    assert r_full.status_code == 200
    assert r_full.json()["derived_count"] == 2
    assert r_full.json()["derived_memory_count"] == 1
    assert r_full.json()["derived_decision_count"] == 1


def _seed_2k_scale_db(hub_dir: Path) -> dict[str, Any]:
    """Bulk-seed 2,000 memories + 500 decisions + 2,500 raw events in a single fast SQLite tx."""
    store = HubStore(hub_dir)
    base_ts = now_ms() - 10_000_000
    projects = [f"proj-scale-{i}" for i in range(10)]
    mem_kinds = ["preference", "fact", "workflow", "procedure", "commitment", "manual"]
    sources = ["ai_chat", "voice", "clipboard", "browser", "notes.obsidian"]

    ep_rows: list[tuple[Any, ...]] = []
    raw_rows: list[tuple[Any, ...]] = []
    ep_ev_rows: list[tuple[Any, ...]] = []
    mem_rows: list[tuple[Any, ...]] = []
    mem_ev_rows: list[tuple[Any, ...]] = []
    dec_rows: list[tuple[Any, ...]] = []
    dec_ev_rows: list[tuple[Any, ...]] = []

    # 100 episodes (5 of them local_only)
    for e_idx in range(100):
        ep_id = f"ep_scale_{e_idx:04d}"
        is_priv = e_idx >= 95
        ep_rows.append(
            (
                ep_id,
                f"Scale Episode {e_idx} contact ep{e_idx}@example.com",
                f"Episode summary {e_idx} on 10.1.2.{e_idx % 250}",
                "",
                projects[e_idx % len(projects)],
                sources[e_idx % len(sources)],
                base_ts + e_idx * 1000,
                base_ts + e_idx * 1000 + 500,
                "curated",
                "",
                "[]",
                "local_only" if is_priv else "shareable",
                None,
                "owner",
                1,
                base_ts + e_idx * 1000,
                base_ts + e_idx * 1000,
            )
        )

    # 2,500 raw events (last 50 local_only; first 2,450 shareable)
    for r_idx in range(2500):
        raw_id = f"ev_scale_{r_idx:05d}"
        is_priv = r_idx >= 2450
        ep_id = f"ep_scale_{95 + (r_idx % 5):04d}" if is_priv else f"ep_scale_{r_idx % 95:04d}"
        src = sources[r_idx % len(sources)]
        t_val = base_ts + r_idx * 100
        body = (
            f"LOCAL_2K_RAW_SECRET_{r_idx}"
            if is_priv
            else f"Scale raw event {r_idx} for scale{r_idx % 50}@example.com via 192.168.9.{r_idx % 200}"
        )
        ev_json = json.dumps(
            {
                "content": {"title": f"Raw title {r_idx}", "text": body},
                "context": {"session_id": f"sess_{r_idx % 40}", "role": "user"},
            },
            ensure_ascii=False,
        )
        raw_rows.append(
            (
                raw_id,
                src,
                f"test-{src}",
                f"src-{r_idx}",
                "turn",
                t_val,
                t_val + 50,
                t_val + 50,
                None,
                "self",
                projects[r_idx % len(projects)],
                ep_id,
                "local_only" if is_priv else "shareable",
                0.8,
                None,
                f"Raw title {r_idx} raw{r_idx % 20}@example.com",
                body,
                None,
                len(body),
                None,
                ev_json,
                0,
                1,
                t_val,
                t_val,
            )
        )
        ep_ev_rows.append((ep_id, raw_id))

    # 2,000 active memories (30 local_only + 20 needs_review=1 + 1,950 agent-visible)
    # Plus 10 soft-deleted memories referencing ev_scale_00000..00009 for exclusion checks
    for m_idx in range(2000):
        mem_id = f"mem_scale_{m_idx:05d}"
        is_priv = m_idx >= 1970
        needs_rev = 1 if (1950 <= m_idx < 1970) else 0
        raw_id = f"ev_scale_{2450 + (m_idx % 50):05d}" if is_priv else f"ev_scale_{m_idx % 2000:05d}"
        t_val = base_ts + 500_000 + m_idx * 100
        title = (
            f"LOCAL_2K_MEM_SECRET_{m_idx}"
            if is_priv
            else f"Scaled memory {m_idx} owner{m_idx % 10}@example.com"
        )
        body = f"Body for scaled memory {m_idx} at 10.20.30.{m_idx % 250}"
        mem_rows.append(
            (
                mem_id,
                title,
                body,
                mem_kinds[m_idx % len(mem_kinds)],
                None if m_idx % 10 == 0 else projects[m_idx % len(projects)],
                "curated",
                json.dumps([f"tag-{m_idx % 8}"]),
                "local_only" if is_priv else "shareable",
                needs_rev,
                0,
                "owner",
                1,
                t_val,
                t_val,
                "global" if m_idx % 10 == 0 else "project",
                None,
                "user_direct",
                m_idx % 12,
                t_val,
                0,
                0,
                "",
                None,
                1 if mem_kinds[m_idx % len(mem_kinds)] == "procedure" else 0,
                None,
            )
        )
        mem_ev_rows.append((mem_id, raw_id))
        # Create shared hubs on the first 50 raw events
        if not is_priv and m_idx < 150:
            mem_ev_rows.append((mem_id, f"ev_scale_{m_idx % 25:05d}"))

    # 10 soft-deleted memories pointing to ev_scale_00000..00009
    for del_i in range(10):
        mem_id = f"mem_scale_deleted_{del_i:02d}"
        mem_rows.append(
            (
                mem_id,
                f"Deleted memory {del_i}",
                "Should never count in derived_count",
                "fact",
                "proj-scale-0",
                "curated",
                "[]",
                "shareable",
                0,
                1,
                "owner",
                1,
                base_ts,
                base_ts,
                "project",
                None,
                "user_direct",
                0,
                None,
                0,
                0,
                "",
                None,
                0,
                None,
            )
        )
        mem_ev_rows.append((mem_id, f"ev_scale_{del_i:05d}"))

    # 500 active decisions (20 local_only + 480 agent-visible) + 5 retracted decisions
    for d_idx in range(500):
        dec_id = f"dec_scale_{d_idx:05d}"
        is_priv = d_idx >= 480
        raw_id = f"ev_scale_{2450 + (d_idx % 50):05d}" if is_priv else f"ev_scale_{2000 + (d_idx % 450):05d}"
        t_val = base_ts + 800_000 + d_idx * 100
        topic = (
            f"LOCAL_2K_DEC_SECRET_{d_idx}"
            if is_priv
            else f"Scaled decision {d_idx} dec{d_idx % 10}@example.com"
        )
        stmt = f"Decision statement {d_idx} on 172.16.1.{d_idx % 200}"
        dec_rows.append(
            (
                dec_id,
                projects[d_idx % len(projects)],
                topic,
                stmt,
                "active",
                "user_confirmed",
                0.9,
                t_val,
                None,
                None,
                "local_only" if is_priv else "shareable",
                "owner",
                1,
                t_val,
                t_val,
                "user_direct",
            )
        )
        dec_ev_rows.append((dec_id, raw_id))
        if not is_priv and d_idx < 50:
            dec_ev_rows.append((dec_id, f"ev_scale_{d_idx % 25:05d}"))

    for ret_i in range(5):
        dec_id = f"dec_scale_retracted_{ret_i:02d}"
        dec_rows.append(
            (
                dec_id,
                "proj-scale-0",
                f"Retracted decision {ret_i}",
                "Retracted statement",
                "retracted",
                "observed",
                0.5,
                base_ts,
                base_ts + 10,
                None,
                "shareable",
                "owner",
                1,
                base_ts,
                base_ts,
                "user_direct",
            )
        )
        dec_ev_rows.append((dec_id, f"ev_scale_{ret_i:05d}"))

    with store._tx(True) as conn:
        conn.executemany(
            """INSERT INTO episodes
               (id, title, summary, overview, project, primary_source, t_start, t_end, status,
                boundary_reason, entities_json, privacy_tier, markdown_path, curated_by,
                revision, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            ep_rows,
        )
        conn.executemany(
            """INSERT INTO raw_events
               (id, source, connector, source_id, kind, t_start, t_end, t_observed, device_id,
                actor, project, episode_id, privacy_tier, attention, curation_tier, title,
                body_text, body_blob_sha256, body_char_len, locator, event_json, deleted,
                revision, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            raw_rows,
        )
        conn.executemany(
            "INSERT OR IGNORE INTO episode_events(episode_id, raw_id) VALUES (?, ?)",
            ep_ev_rows,
        )
        conn.executemany(
            """INSERT INTO memories
               (id, title, body, kind, project, origin, tags_json, privacy_tier, needs_review,
                deleted, curated_by, revision, created_at, updated_at, scope, expires_at,
                trust_level, usage_count, last_used_at, manual_edited, decayed, decay_reason,
                decayed_at, procedural, procedural_promoted_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            mem_rows,
        )
        conn.executemany(
            "INSERT OR IGNORE INTO memory_evidence(memory_id, raw_id) VALUES (?, ?)",
            mem_ev_rows,
        )
        conn.executemany(
            """INSERT INTO decisions
               (id, project, topic, statement, status, authority, confidence, valid_at,
                invalid_at, superseded_by, privacy_tier, curated_by, revision, created_at,
                updated_at, trust_level)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            dec_rows,
        )
        conn.executemany(
            "INSERT OR IGNORE INTO decision_evidence(decision_id, raw_id) VALUES (?, ?)",
            dec_ev_rows,
        )
    store.close()
    return {
        "total_active": 2500,
        "agent_visible_active": 1950 + 480,
    }


def test_atlas_source_facets_and_shared_counts_recheck_off_page_evidence(tmp_path: Path) -> None:
    """Exercise multiple former 500-ID batches, duplicate sources and a mid-walk revocation."""
    _seed_2k_scale_db(tmp_path)
    store = HubStore(tmp_path)
    ts = now_ms()
    with store._tx(True) as conn:
        conn.execute("UPDATE decisions SET updated_at=? WHERE id='dec_scale_00479'", (ts,))
        conn.execute(
            "UPDATE memories SET updated_at=? WHERE id IN ('mem_scale_01948','mem_scale_01949')",
            (ts,),
        )
        conn.executemany(
            "INSERT INTO memory_evidence(memory_id,raw_id) VALUES ('mem_scale_01949',?)",
            [("ev_scale_01944",), ("ev_scale_01948",)],
        )
    with TestClient(create_workbench_app(tmp_path, enable_plugin_scheduler=False)) as client:
        def page(offset: int) -> dict[str, Any]:
            response = client.get(
                "/api/memory/atlas",
                params={"privacy": "agent", "redact_preview": "true", "limit": 1, "offset": offset},
            )
            assert response.status_code == 200
            return response.json()

        # At equal timestamps IDs sort across families. Each of the five sources
        # starts with 390 memories and 96 decisions. Only the browser link adds a source.
        first, second, third = page(0), page(1), page(2)
        assert first["decisions"][0]["id"] == "dec_scale_00479"
        assert second["memories"][0]["id"] == "mem_scale_01948"
        assert third["memories"][0]["id"] == "mem_scale_01949"
        assert third["memories"][0]["shared_evidence_count"] == 2
        assert first["facets"] == second["facets"] == third["facets"]
        assert first["facets"]["by_source"] == {
            "ai_chat": 486,
            "voice": 486,
            "clipboard": 486,
            "browser": 487,
            "notes.obsidian": 486,
        }
        with store._tx(True) as conn:
            conn.execute("UPDATE raw_events SET privacy_tier='local_only' WHERE id='ev_scale_01944'")
        refreshed = page(1)
        assert refreshed["pagination"]["total"] == 2428
        assert refreshed["memories"][0]["shared_evidence_count"] == 0
        assert refreshed["facets"]["by_source"] == {
            **first["facets"]["by_source"],
            "browser": 486,
            "notes.obsidian": 484,
        }
        assert page(2)["decisions"][0]["id"] == "dec_scale_00478"
    store.close()


def test_2k_scale_atlas_pagination_graph_cap_and_channel_overhead(tmp_path: Path) -> None:
    meta = _seed_2k_scale_db(tmp_path)
    client = TestClient(create_workbench_app(tmp_path, enable_plugin_scheduler=False))
    try:
        _run_2k_scale_atlas_checks(tmp_path, meta, client)
    finally:
        client.close()


def _run_2k_scale_atlas_checks(tmp_path: Path, meta: dict[str, Any], client: TestClient) -> None:
    # Warm SQLite page cache and flush heap garbage accumulated from prior tests
    # so unrelated Gen-2 GC sweeps don't distort the strict <100ms microbenchmark.
    _ = client.get("/api/memory/atlas", params={"limit": 100, "offset": 0})
    gc.collect()

    # Shared GitHub Actions 2-vCPU VMs occasionally see ~110–165ms CPU steal spikes on 2.5k-row queries;
    # keep strict < 100ms / < 5ms budgets locally while avoiding noisy shared-VM CI flakes.
    is_ci = bool(os.environ.get("CI"))
    scale_budget_ms = 250.0 if is_ci else 100.0
    derived_budget_ms = 15.0 if is_ci else 5.0

    # 1. Atlas page 0 (`limit=100, offset=0`): accurate pagination, bounded evidence_index/episodes_index, < 100ms
    t0 = time.perf_counter()
    r_p0 = client.get("/api/memory/atlas", params={"limit": 100, "offset": 0})
    wall_p0_ms = (time.perf_counter() - t0) * 1000.0
    assert r_p0.status_code == 200
    d0 = r_p0.json()
    assert d0["pagination"] == {
        "total": meta["total_active"],
        "limit": 100,
        "offset": 0,
        "returned": 100,
        "has_more": True,
    }
    p0_items = d0["memories"] + d0["decisions"]
    assert len(p0_items) == 100
    p0_ids = {it["id"] for it in p0_items}
    p0_raw_ids = {rid for it in p0_items for rid in it["evidence_ids"]}
    p0_ep_ids = {eid for it in p0_items for eid in it["episode_ids"]}
    # Strictly bounded to returned page items (never all 2,500 raw events!)
    assert set(d0["evidence_index"].keys()) == p0_raw_ids
    assert set(d0["episodes_index"].keys()) == p0_ep_ids
    assert len(d0["evidence_index"]) <= 200
    assert d0["summary"]["query_ms"] < scale_budget_ms
    assert wall_p0_ms < scale_budget_ms

    # 2. Atlas page 1 (`limit=100, offset=100`): disjoint slice, bounded indexes, < 100ms
    t1 = time.perf_counter()
    r_p1 = client.get("/api/memory/atlas", params={"limit": 100, "offset": 100})
    wall_p1_ms = (time.perf_counter() - t1) * 1000.0
    assert r_p1.status_code == 200
    d1 = r_p1.json()
    assert d1["pagination"] == {
        "total": meta["total_active"],
        "limit": 100,
        "offset": 100,
        "returned": 100,
        "has_more": True,
    }
    p1_items = d1["memories"] + d1["decisions"]
    p1_ids = {it["id"] for it in p1_items}
    assert len(p1_ids) == 100
    assert p0_ids.isdisjoint(p1_ids)
    assert set(d1["evidence_index"].keys()) == {rid for it in p1_items for rid in it["evidence_ids"]}
    assert d1["summary"]["query_ms"] < scale_budget_ms
    assert wall_p1_ms < scale_budget_ms

    # Tail page & past-end offset
    r_tail = client.get("/api/memory/atlas", params={"limit": 100, "offset": 2400})
    assert r_tail.status_code == 200
    assert r_tail.json()["pagination"]["returned"] == 100
    assert r_tail.json()["pagination"]["has_more"] is False

    r_past = client.get("/api/memory/atlas", params={"limit": 100, "offset": 3000})
    assert r_past.status_code == 200
    assert r_past.json()["pagination"]["returned"] == 0
    assert r_past.json()["pagination"]["has_more"] is False
    assert r_past.json()["evidence_index"] == {}
    assert r_past.json()["episodes_index"] == {}

    # 3. Strict privacy=agent & redact_preview=true on 2k DB (paginated)
    r_red = client.get(
        "/api/memory/atlas",
        params={"privacy": "agent", "redact_preview": "true", "limit": 100, "offset": 0},
    )
    assert r_red.status_code == 200
    d_red = r_red.json()
    assert d_red["pagination"]["total"] == meta["agent_visible_active"]
    assert "local_only" not in d_red["facets"]["by_privacy"]
    for leaked in ("LOCAL_2K_RAW_SECRET", "LOCAL_2K_MEM_SECRET", "LOCAL_2K_DEC_SECRET", "@example.com"):
        assert leaked not in r_red.text
    assert "[REDACTED:email]" in r_red.text
    assert "[REDACTED:private_ip]" in r_red.text
    assert all(ev["privacy_tier"] != "local_only" for ev in d_red["evidence_index"].values())
    assert all(ep["privacy_tier"] != "local_only" for ep in d_red["episodes_index"].values())

    # 4. Graph Flow mode at 2,500 artifacts: strictly <= 80 nodes, truncated=True, < 100ms
    _ = client.get("/api/memory/graph", params={"mode": "flow"})
    gc.collect()
    tg = time.perf_counter()
    r_graph = client.get("/api/memory/graph", params={"mode": "flow"})
    wall_graph_ms = (time.perf_counter() - tg) * 1000.0
    assert r_graph.status_code == 200
    g = r_graph.json()
    assert g["truncated"] is True
    assert len(g["nodes"]) <= 80
    node_ids = {n["id"] for n in g["nodes"]}
    assert all(e["src"] in node_ids and e["dst"] in node_ids for e in g["edges"])
    assert g["stats"]["query_ms"] < scale_budget_ms
    assert wall_graph_ms < scale_budget_ms

    # 5. Batched channel derived_count overhead < 5ms on 200 raw_ids & excludes deleted/retracted
    store = HubStore(tmp_path, read_only=True)
    with store._tx(False) as conn:
        sample_200 = [f"ev_scale_{i:05d}" for i in range(200)]
        _ = fetch_derived_artifact_counts(conn, sample_200)
        td0 = time.perf_counter()
        dc_map = fetch_derived_artifact_counts(conn, sample_200)
        derived_ms = (time.perf_counter() - td0) * 1000.0
    assert derived_ms < derived_budget_ms, (
        f"Batched fetch_derived_artifact_counts took {derived_ms:.2f}ms (expected < {derived_budget_ms:.0f}ms)"
    )
    # ev_scale_00000 backs 6 active memories (0, 25, 50, 75, 100, 125) + 2 active decisions (0, 25);
    # deleted mem_scale_deleted_00 & retracted dec_scale_retracted_00 MUST be excluded!
    assert dc_map["ev_scale_00000"] == {
        "derived_count": 8,
        "derived_memory_count": 6,
        "derived_decision_count": 2,
    }

    r_ch = client.get("/api/channels/source/ai_chat/events", params={"limit": 200})
    assert r_ch.status_code == 200
    assert len(r_ch.json()["items"]) == 200
    assert all(
        isinstance(it["derived_count"], int)
        and isinstance(it["derived_memory_count"], int)
        and isinstance(it["derived_decision_count"], int)
        and it["derived_count"] == it["derived_memory_count"] + it["derived_decision_count"]
        for it in r_ch.json()["items"]
    )
