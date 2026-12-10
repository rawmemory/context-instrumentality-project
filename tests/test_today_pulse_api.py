"""Tests for Plan B v2 Homepage pulse API (`GET /api/v1/today/pulse`, REC-192)."""

from __future__ import annotations

import datetime
import gc
import sqlite3
import statistics
import time
from pathlib import Path

from fastapi.testclient import TestClient

from context_eval.workbench import create_workbench_app
from context_eval.workbench_dream import compute_today_pulse
from context_hub.models import CurationBatchIn, MemoryCurationIn, RawEventIn
from context_hub.store import HubStore


def _day_midday_ms(today: datetime.date, days_ago: int, tz: datetime.tzinfo | None) -> int:
    d = today - datetime.timedelta(days=days_ago)
    dt = datetime.datetime(d.year, d.month, d.day, 12, 0, 0, tzinfo=tz)
    return int(dt.timestamp() * 1000)


def test_today_pulse_empty_db_and_legacy_schema_safe(tmp_path: Path) -> None:
    """Empty HubStore and legacy minimal SQLite schema both return clean 200 zeroed payloads."""
    hub_dir = tmp_path / "hub_empty"
    HubStore(hub_dir)
    client = TestClient(create_workbench_app(hub_dir))

    r = client.get("/api/v1/today/pulse")
    assert r.status_code == 200
    body = r.json()

    assert body["recall"] == {
        "total_recalls": 0,
        "used_this_week": 0,
        "used_this_week_memories": 0,
        "new_this_week_memories": 0,
        "active_memories": 0,
        "memories_count": 0,
        "decisions_count": 0,
        "top_memory": None,
    }
    assert body["rhythm"]["streak_days"] == 0
    assert body["rhythm"]["links_total"] == 0
    assert body["rhythm"]["active_sources_count"] == 0
    assert len(body["rhythm"]["days"]) == 7
    assert body["rhythm"]["days"][-1]["is_today"] is True
    assert body["rhythm"]["days"][-1]["label"] == "今"
    assert all(d["is_today"] is False for d in body["rhythm"]["days"][:-1])
    assert all(d["count"] == 0 and d["level"] == 0 for d in body["rhythm"]["days"])
    assert body["echoes"] == []
    assert body["recent_memories"] == []

    # Legacy schema missing optional columns (usage_count, last_used_at, decayed, expires_at) & missing links/decisions
    legacy_db = tmp_path / "legacy.sqlite3"
    conn = sqlite3.connect(legacy_db)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute(
            """CREATE TABLE memories (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                body TEXT NOT NULL,
                kind TEXT NOT NULL,
                deleted INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            )"""
        )
        now_ms = int(time.time() * 1000)
        conn.execute(
            "INSERT INTO memories VALUES ('m1', 'Legacy Rule', 'Keep it simple', 'preference', 0, ?, ?)",
            (now_ms, now_ms),
        )
        conn.commit()
        res = compute_today_pulse(conn)
        assert res["recall"]["memories_count"] == 1
        assert res["recall"]["decisions_count"] == 0
        assert res["recall"]["active_memories"] == 1
        assert res["recall"]["total_recalls"] == 0
        assert res["recall"]["top_memory"]["id"] == "m1"
        assert res["rhythm"]["links_total"] == 0
        assert len(res["echoes"]) == 1
        assert res["echoes"][0]["evidence_count"] == 0
    finally:
        conn.close()


def test_today_pulse_populated_metrics_streak_echoes_and_cache_refresh(tmp_path: Path) -> None:
    """Verify exact recall aggregates, top_memory, 7d rhythm levels, >7d streak, links, sources, echoes, and live write freshness."""
    hub_dir = tmp_path / "hub_pop"
    store = HubStore(hub_dir)
    now_local = datetime.datetime.now().astimezone()
    now_ms = int(now_local.timestamp() * 1000)
    today = now_local.date()
    tz = now_local.tzinfo

    # Seed 10 consecutive days of raw_events (days_ago 0..9) + a gap on day 10 + an older event on day 11
    ev_ids: list[str] = []
    counts_by_days_ago = {0: 4, 1: 8, 2: 2, 3: 1, 4: 3, 5: 2, 6: 1, 7: 1, 8: 1, 9: 1, 11: 2}
    sources_cycle = ("ai_chat", "browser", "window", "clipboard")
    seq = 0
    for d_ago, cnt in counts_by_days_ago.items():
        base_ts = _day_midday_ms(today, d_ago, tz)
        for j in range(cnt):
            seq += 1
            src = "old.legacy" if d_ago > 6 else sources_cycle[(d_ago + j) % len(sources_cycle)]
            ev = store.ingest_event(
                RawEventIn(
                    source=src,
                    kind="note",
                    t_start=base_ts + j * 1000,
                    actor="user",
                    project="alpha-proj",
                    content={"title": f"Event {seq}", "text": f"Context payload {seq}"},
                    provenance={"connector": "test", "source_id": f"ev-{seq}"},
                    privacy={"tier": "shareable"},
                )
            )["event"]["id"]
            ev_ids.append(ev)

    # Add a soft-deleted raw_event today with a distinct source to ensure deleted rows are ignored
    ev_del = store.ingest_event(
        RawEventIn(
            source="deleted.only",
            kind="note",
            t_start=_day_midday_ms(today, 0, tz) + 99_000,
            actor="user",
            project="alpha-proj",
            content={"title": "Deleted", "text": "Should be ignored"},
            provenance={"connector": "test", "source_id": "ev-del"},
            privacy={"tier": "shareable"},
        )
    )["event"]["id"]
    with store._tx(True) as conn:
        conn.execute("UPDATE raw_events SET deleted = 1 WHERE id = ?", (ev_del,))
        # Seed 3 explicit links (HubStore also auto-links related events on ingest)
        for idx in range(3):
            conn.execute(
                """INSERT INTO links (id, src_id, dst_id, relation, confidence, evidence, method, created_at)
                   VALUES (?, ?, ?, 'related', 0.9, 'test', 'unit', ?)""",
                (f"lnk_{idx}", ev_ids[idx], ev_ids[idx + 1], now_ms),
            )
        expected_links_total = int(conn.execute("SELECT COUNT(*) FROM links").fetchone()[0])
    assert expected_links_total >= 3

    # Seed 1 active decision + 1 retracted decision
    batch = store.commit_curation_batch(
        CurationBatchIn(
            curator_agent="test-curator",
            decisions=[
                {
                    "project": "alpha-proj",
                    "topic": "architecture",
                    "statement": "Keep UI single-layer and lightweight.",
                    "authority": "user_confirmed",
                    "evidence_ids": [ev_ids[0]],
                },
                {
                    "project": "alpha-proj",
                    "topic": "obsolete",
                    "statement": "Retracted decision should not count.",
                    "authority": "observed",
                    "evidence_ids": [ev_ids[1]],
                },
            ],
        )
    )
    store.retract_decision(batch["committed"]["decisions"][1], reason="obsolete")

    # Seed 6 active memories (plus 1 decayed, 1 deleted, 1 expired) with distinct usage_count & timestamps
    m_top = store.save_manual_memory(
        MemoryCurationIn(
            title="Design alignment preference",
            body="Align real UI mockups before splitting backend architecture.",
            kind="preference",
            project="alpha-proj",
            evidence_ids=[ev_ids[0], ev_ids[1], ev_ids[2]],
        )
    )
    m_second = store.save_manual_memory(
        MemoryCurationIn(
            title="Zero-CDN guardrail",
            body="Never reference external CDN assets in local workbench pages.",
            kind="workflow",
            project="alpha-proj",
            evidence_ids=[ev_ids[1]],
        )
    )
    m_old_used = store.save_manual_memory(
        MemoryCurationIn(
            title="Old recalled fact",
            body="Used 20 days ago, should count in total_recalls but not used_this_week.",
            kind="fact",
            project="alpha-proj",
            evidence_ids=[ev_ids[2]],
        )
    )
    m_unused = store.save_manual_memory(
        MemoryCurationIn(
            title="Fresh un-recalled note",
            body="Created today with zero recalls so far.",
            kind="manual",
            project="alpha-proj",
            evidence_ids=[ev_ids[3]],
        )
    )
    m_decayed = store.save_manual_memory(
        MemoryCurationIn(
            title="Decayed memory",
            body="Must be excluded from active metrics.",
            kind="fact",
            project="alpha-proj",
            evidence_ids=[ev_ids[0]],
        )
    )
    m_expired = store.save_manual_memory(
        MemoryCurationIn(
            title="Expired memory",
            body="Must be excluded from active metrics.",
            kind="fact",
            project="alpha-proj",
            evidence_ids=[ev_ids[0]],
        )
    )
    m_deleted = store.save_manual_memory(
        MemoryCurationIn(
            title="Deleted memory",
            body="Must be excluded.",
            kind="fact",
            project="alpha-proj",
            evidence_ids=[ev_ids[0]],
        )
    )
    store.delete_memory(m_deleted["id"])

    with store._tx(True) as conn:
        conn.execute(
            "UPDATE memories SET usage_count = 15, last_used_at = ?, created_at = ? WHERE id = ?",
            (now_ms - 3_600_000, now_ms - 20 * 86_400_000, m_top["id"]),
        )
        conn.execute(
            "UPDATE memories SET usage_count = 7, last_used_at = ?, created_at = ? WHERE id = ?",
            (now_ms - 7_200_000, now_ms - 2 * 86_400_000, m_second["id"]),
        )
        conn.execute(
            "UPDATE memories SET usage_count = 4, last_used_at = ?, created_at = ? WHERE id = ?",
            (now_ms - 20 * 86_400_000, now_ms - 25 * 86_400_000, m_old_used["id"]),
        )
        conn.execute(
            "UPDATE memories SET usage_count = 0, last_used_at = NULL, created_at = ? WHERE id = ?",
            (now_ms - 1_000, m_unused["id"]),
        )
        conn.execute(
            "UPDATE memories SET decayed = 1, usage_count = 50, last_used_at = ? WHERE id = ?",
            (now_ms, m_decayed["id"]),
        )
        conn.execute(
            "UPDATE memories SET expires_at = ?, usage_count = 40, last_used_at = ? WHERE id = ?",
            (now_ms - 10_000, now_ms, m_expired["id"]),
        )

    client = TestClient(create_workbench_app(hub_dir))
    r = client.get("/api/v1/today/pulse")
    assert r.status_code == 200
    body = r.json()

    # 1. Recall aggregates (4 active memories + 1 active decision = 5)
    rec = body["recall"]
    assert rec["total_recalls"] == 15 + 7 + 4
    assert rec["used_this_week"] == 2
    assert rec["used_this_week_memories"] == 2
    assert rec["new_this_week_memories"] == 2
    assert rec["memories_count"] == 4
    assert rec["decisions_count"] == 1
    assert rec["active_memories"] == 5
    assert rec["top_memory"]["id"] == m_top["id"]
    assert rec["top_memory"]["usage_count"] == 15

    # 2. Rhythm 7-day dot-matrix & >7d streak (days_ago 0..9 = 10 consecutive days)
    rhy = body["rhythm"]
    assert rhy["streak_days"] == 10
    assert rhy["links_total"] == expected_links_total
    assert rhy["active_sources_count"] == 4
    assert len(rhy["days"]) == 7
    assert [d["count"] for d in rhy["days"]] == [1, 2, 3, 1, 2, 8, 4]
    assert rhy["days"][-1]["is_today"] is True
    assert rhy["days"][-1]["label"] == "今"
    assert rhy["days"][5]["level"] == 5  # peak day (count=8)
    assert all(1 <= d["level"] <= 5 for d in rhy["days"])

    # 3. Echoes & Recent Memories with grouped evidence_count (zero N+1)
    echoes = body["echoes"]
    assert len(echoes) == 4
    assert echoes[0]["id"] == m_top["id"]
    assert echoes[0]["evidence_count"] == 3
    assert echoes[1]["id"] == m_second["id"]
    assert echoes[1]["evidence_count"] == 1
    assert {e["id"] for e in echoes}.isdisjoint({m_decayed["id"], m_expired["id"], m_deleted["id"]})

    recent = body["recent_memories"]
    assert len(recent) == 4
    assert recent[0]["id"] == m_unused["id"]
    assert recent[0]["evidence_count"] == 1
    assert "updated_at" in recent[0]

    # 4. Subsequent write via HubStore invalidates RO data_version cache immediately
    m_new = store.save_manual_memory(
        MemoryCurationIn(
            title="Brand new capture",
            body="Captured right after initial pulse read.",
            kind="fact",
            project="alpha-proj",
            evidence_ids=[ev_ids[0]],
        )
    )
    store.record_memory_usage([m_new["id"]])
    r2 = client.get("/api/v1/today/pulse")
    assert r2.status_code == 200
    body2 = r2.json()
    assert body2["recall"]["memories_count"] == 5
    assert body2["recall"]["total_recalls"] == 27
    assert body2["recent_memories"][0]["id"] == m_new["id"]


def test_today_pulse_yesterday_grace_streak_and_top_memory_zero_usage_fallback(
    tmp_path: Path,
) -> None:
    """Verify morning yesterday-grace streak (today=0, yesterday>0) and top_memory fallback when all usage_count=0."""
    hub_dir = tmp_path / "hub_grace"
    store = HubStore(hub_dir)
    now_local = datetime.datetime.now().astimezone()
    today = now_local.date()
    tz = now_local.tzinfo

    # Seed events ONLY for yesterday and 2 days ago (today = 0 events!)
    ev_y = ""
    for d_ago in (1, 2):
        ev_y = store.ingest_event(
            RawEventIn(
                source="ai_chat",
                kind="chat_turn",
                t_start=_day_midday_ms(today, d_ago, tz),
                actor="user",
                project="grace-proj",
                content={"title": f"Day -{d_ago}", "text": "Consistent daily work."},
                provenance={"connector": "test", "source_id": f"grace-{d_ago}"},
                privacy={"tier": "shareable"},
            )
        )["event"]["id"]

    m_zero = store.save_manual_memory(
        MemoryCurationIn(
            title="Zero usage newest memory",
            body="Should appear as top_memory fallback when no recalls exist yet.",
            kind="preference",
            project="grace-proj",
            evidence_ids=[ev_y],
        )
    )

    client = TestClient(create_workbench_app(hub_dir))
    body = client.get("/api/v1/today/pulse").json()
    assert body["rhythm"]["days"][-1]["count"] == 0
    assert body["rhythm"]["days"][-1]["level"] == 0
    assert body["rhythm"]["streak_days"] == 2
    assert body["recall"]["total_recalls"] == 0
    assert body["recall"]["top_memory"]["id"] == m_zero["id"]

    # If yesterday also has 0 events (only 2d ago active), streak drops to 0
    with store._tx(True) as conn:
        y_start = _day_midday_ms(today, 1, tz) - 12 * 3600 * 1000
        y_end = y_start + 24 * 3600 * 1000
        conn.execute("UPDATE raw_events SET deleted = 1 WHERE t_start >= ? AND t_start < ?", (y_start, y_end))
    body_broken = client.get("/api/v1/today/pulse").json()
    assert body_broken["rhythm"]["streak_days"] == 0


def test_today_pulse_performance_under_50ms(tmp_path: Path) -> None:
    """Verify GET /api/v1/today/pulse executes well under 50ms on a populated multi-thousand-row SQLite DB."""
    hub_dir = tmp_path / "hub_perf"
    store = HubStore(hub_dir)
    now_local = datetime.datetime.now().astimezone()
    now_ms = int(now_local.timestamp() * 1000)
    today = now_local.date()
    tz = now_local.tzinfo

    # Bulk-insert 3,000 raw_events across 14 days, 1,000 links, and 60 memories
    with store._tx(True) as conn:
        raw_rows = []
        for idx in range(3000):
            d_ago = idx % 14
            ts = _day_midday_ms(today, d_ago, tz) + (idx % 3600) * 100
            raw_rows.append(
                (
                    f"ev_p_{idx}",
                    ("ai_chat", "browser", "window", "clipboard")[idx % 4],
                    "bench",
                    f"s_{idx}",
                    "note",
                    ts,
                    ts,
                    ts,
                    "dev",
                    "user",
                    "perf-proj",
                    None,
                    "shareable",
                    1.0,
                    None,
                    f"T {idx}",
                    f"Body {idx}",
                    None,
                    10,
                    "",
                    "{}",
                    0,
                    1,
                    ts,
                    ts,
                )
            )
        conn.executemany(
            """INSERT INTO raw_events
               (id, source, connector, source_id, kind, t_start, t_end, t_observed, device_id,
                actor, project, episode_id, privacy_tier, attention, curation_tier, title, body_text,
                body_blob_sha256, body_char_len, locator, event_json, deleted, revision, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            raw_rows,
        )
        conn.executemany(
            """INSERT INTO links (id, src_id, dst_id, relation, confidence, evidence, method, created_at)
               VALUES (?, ?, ?, 'related', 0.8, '', 'bench', ?)""",
            [(f"lp_{i}", f"ev_p_{i}", f"ev_p_{i + 1}", now_ms) for i in range(1000)],
        )
        conn.executemany(
            """INSERT INTO memories
               (id, title, body, kind, project, origin, tags_json, privacy_tier, needs_review,
                deleted, curated_by, revision, created_at, updated_at, usage_count, last_used_at)
               VALUES (?, ?, ?, 'fact', 'perf-proj', 'manual', '[]', 'shareable', 0, 0, 'bench', 1, ?, ?, ?, ?)""",
            [(f"mp_{i}", f"Mem {i}", f"Body {i}", now_ms - i * 1000, now_ms - i * 1000, i % 10, now_ms - i * 1000) for i in range(60)],
        )

    # Direct uncached SQLite computation benchmark
    ro_conn = sqlite3.connect(f"file:{hub_dir / 'hub.sqlite3'}?mode=ro", uri=True)
    ro_conn.row_factory = sqlite3.Row
    try:
        t_sql0 = time.perf_counter()
        direct = compute_today_pulse(ro_conn)
        sql_ms = (time.perf_counter() - t_sql0) * 1000.0
    finally:
        ro_conn.close()
    assert direct["rhythm"]["streak_days"] == 14
    assert direct["rhythm"]["links_total"] == 1000
    assert sql_ms < 25.0, f"Uncached compute_today_pulse took {sql_ms:.2f}ms (expected < 25ms)"

    with TestClient(create_workbench_app(hub_dir)) as client:
        # Warm ASGI stack once, then invalidate DB data_version with a real write to benchmark uncached HTTP route
        assert client.get("/api/v1/today/pulse").status_code == 200
        with store._tx(True) as conn:
            conn.execute(
                """INSERT INTO links (id, src_id, dst_id, relation, confidence, evidence, method, created_at)
                   VALUES ('lp_extra', 'ev_p_0', 'ev_p_2', 'related', 0.8, '', 'bench', ?)""",
                (now_ms,),
            )

        # Flush prior test-suite garbage before micro-benchmarking so an unrelated Gen-2 GC sweep
        # does not skew the < 50ms latency assertion on shared CI runners.
        gc.collect()

        # Uncached HTTP request (fresh DB write forces full recompute)
        t0 = time.perf_counter()
        r_cold = client.get("/api/v1/today/pulse")
        cold_ms = (time.perf_counter() - t0) * 1000.0
        assert r_cold.status_code == 200
        assert r_cold.json()["rhythm"]["streak_days"] == 14
        assert r_cold.json()["rhythm"]["links_total"] == 1001
        assert cold_ms < 50.0, f"Uncached /api/v1/today/pulse took {cold_ms:.2f}ms (expected < 50ms)"

        # Warm requests (data_version cache hit; use median of 3 to guard against single-tick CI scheduler jitter)
        warm_samples: list[float] = []
        for _ in range(3):
            t1 = time.perf_counter()
            r_warm = client.get("/api/v1/today/pulse")
            warm_samples.append((time.perf_counter() - t1) * 1000.0)
            assert r_warm.status_code == 200
        warm_ms = statistics.median(warm_samples)
        assert warm_ms < 50.0, f"Warm /api/v1/today/pulse median took {warm_ms:.2f}ms (samples={warm_samples}, expected < 50ms)"


def test_today_pulse_recent_feed_recalls_and_enriched_diffs(tmp_path: Path) -> None:
    """Verify Plan A+ backend enrichments: merged recent_feed, recent_recalls (+ remote audit), and rich dream diffs."""
    import json

    hub_dir = tmp_path / "hub_plan_a_plus"
    store = HubStore(hub_dir)
    now_ms = int(time.time() * 1000)

    ev_chat = store.ingest_event(
        RawEventIn(
            source="ai_chat",
            kind="chat_turn",
            t_start=now_ms - 60_000,
            actor="user",
            project="proj-a",
            content={"title": "Design review", "text": "Keep cards crisp and single-layer."},
            provenance={"connector": "test", "source_id": "chat-1"},
            privacy={"tier": "shareable"},
        )
    )["event"]["id"]
    ev_browser = store.ingest_event(
        RawEventIn(
            source="browser",
            kind="page_visit",
            t_start=now_ms - 120_000,
            actor="user",
            project="proj-a",
            content={"title": "Spec", "text": "Read typography baseline notes."},
            provenance={"connector": "test", "source_id": "web-1"},
            privacy={"tier": "shareable"},
        )
    )["event"]["id"]

    m_priv = store.save_manual_memory(
        MemoryCurationIn(
            title="Private preference",
            body="Private local-only workflow note for local machine only.",
            kind="preference",
            project="proj-a",
            evidence_ids=[ev_browser],
        )
    )
    with store._tx(True) as conn:
        conn.execute("UPDATE memories SET privacy_tier = 'local_only' WHERE id = ?", (m_priv["id"],))
    store.record_memory_usage([m_priv["id"]])

    batch = store.commit_curation_batch(
        CurationBatchIn(
            curator_agent="test-curator",
            decisions=[
                {
                    "project": "proj-a",
                    "topic": "single_layer_cards",
                    "statement": "All dashboard panels remain single-layer Z1 surfaces without nested gray boxes.",
                    "authority": "user_confirmed",
                    "evidence_ids": [ev_chat],
                }
            ],
        )
    )
    dec_id = batch["committed"]["decisions"][0]

    # Seed dream diffs for both the memory and decision
    store.record_dream_diff_batch(
        dream_run_key="run_plan_a_plus",
        changes=[
            {
                "target_kind": "memory",
                "target_id": m_priv["id"],
                "change_type": "added",
                "title": m_priv["title"],
                "summary": "Short summary",
                "evidence_ids": [ev_browser],
            },
            {
                "target_kind": "decision",
                "target_id": dec_id,
                "change_type": "added",
                "title": "single_layer_cards",
                "summary": "Short decision summary",
                "evidence_ids": [ev_chat],
            },
        ],
    )

    # Seed one remote MCP recall audit entry in remote_mcp_audit.jsonl
    audit_path = hub_dir / "remote_mcp_audit.jsonl"
    audit_path.write_text(
        json.dumps(
            {
                "ts_ms": now_ms + 5000,
                "grant_id": "gr_1",
                "agent_label": "Claude.ai",
                "tool": "recall_memory",
                "status": "ok",
                "latency_ms": 22.0,
                "result_count": 4,
            }
        )
        + "\n",
        encoding="utf-8",
    )

    client = TestClient(create_workbench_app(hub_dir))

    # 1. /api/v1/today/pulse -> recent_feed + recent_recalls
    r_pulse = client.get("/api/v1/today/pulse")
    assert r_pulse.status_code == 200
    pulse = r_pulse.json()

    feed = pulse["recent_feed"]
    by_id = {item["id"]: item for item in feed}
    assert m_priv["id"] in by_id and dec_id in by_id
    assert by_id[m_priv["id"]]["target_type"] == "memory"
    assert by_id[m_priv["id"]]["privacy"] == "local_only"
    assert by_id[m_priv["id"]]["primary_source"] == "browser"
    assert by_id[m_priv["id"]]["project"] == "proj-a"
    assert by_id[m_priv["id"]]["evidence_count"] == 1
    assert by_id[dec_id]["target_type"] == "decision"
    assert by_id[dec_id]["kind"] == "decision"
    assert by_id[dec_id]["privacy"] == "shareable"
    assert by_id[dec_id]["primary_source"] == "ai_chat"
    assert by_id[dec_id]["verified"] is True
    assert "single-layer Z1" in by_id[dec_id]["body"]

    recalls = pulse["recent_recalls"]
    assert len(recalls) == 2
    assert recalls[0]["source"] == "remote_mcp"
    assert recalls[0]["agent"] == "Claude.ai"
    assert recalls[0]["count"] == 4
    assert recalls[1]["source"] == "local"
    assert recalls[1]["memory_id"] == m_priv["id"]

    # 2. /api/v1/feed/memory-diffs -> enriched body, privacy, project, primary_source
    r_diffs = client.get("/api/v1/feed/memory-diffs")
    assert r_diffs.status_code == 200
    diff_items = r_diffs.json()["batches"][0]["items"]
    diff_by_target = {it["target_id"]: it for it in diff_items}
    assert diff_by_target[m_priv["id"]]["body"] == "Private local-only workflow note for local machine only."
    assert diff_by_target[m_priv["id"]]["privacy"] == "local_only"
    assert diff_by_target[m_priv["id"]]["project"] == "proj-a"
    assert diff_by_target[m_priv["id"]]["primary_source"] == "browser"
    assert "single-layer Z1" in diff_by_target[dec_id]["body"]
    assert diff_by_target[dec_id]["privacy"] == "shareable"
    assert diff_by_target[dec_id]["project"] == "proj-a"
    assert diff_by_target[dec_id]["primary_source"] == "ai_chat"
