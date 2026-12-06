"""Unit tests for REC-113: default ai_chat watch with mtime skip & low-signal browsing gating."""

from __future__ import annotations

import json
import os
import plistlib
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest

from context_collectors.ai_chat import collector as ai_collector_mod
from context_collectors.ai_chat.collector import AIChatCollector, AIChatPaths
from context_collectors.ai_chat.parsers import make_chat_event
from context_collectors.browser import (
    _CHROMIUM_EPOCH_OFFSET_MS,
    BrowserHistoryCollector,
    BrowserProfileSource,
)
from context_collectors.cli import _parse_collector_selection
from context_collectors.runtime import (
    DirectHubSink,
    HubCheckpointStore,
    StandaloneCheckpointStore,
    SyncReport,
    run_collector,
    watch_collectors,
)
from context_collectors.service import (
    COLLECTORS_LABEL,
    DEFAULT_WATCH_COLLECTORS,
    install_macos_services,
)
from context_hub.anchors import is_low_signal_browser_record, is_low_signal_feed_url
from context_hub.models import Provenance, RawEventIn
from context_hub.store import HubStore
from context_hub.tokenizer import (
    extract_salient_query_units,
    fts_match_query_or,
    score_query_salience,
)


def _write_codex_turn(
    path: Path,
    *,
    session_id: str,
    cwd: str,
    user_text: str,
    assistant_text: str,
    append: bool = False,
) -> None:
    lines = []
    if not append:
        lines.append(
            json.dumps(
                {
                    "timestamp": "2026-12-01T10:00:00Z",
                    "type": "session_meta",
                    "payload": {"id": session_id, "cwd": cwd},
                },
                ensure_ascii=False,
            )
        )
    lines.extend(
        [
            json.dumps(
                {
                    "timestamp": "2026-12-01T10:01:00Z",
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "user",
                        "content": [{"type": "input_text", "text": user_text}],
                    },
                },
                ensure_ascii=False,
            ),
            json.dumps(
                {
                    "timestamp": "2026-12-01T10:01:05Z",
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": assistant_text}],
                    },
                },
                ensure_ascii=False,
            ),
        ]
    )
    mode = "a" if append else "w"
    with path.open(mode, encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def test_default_watch_collectors_include_ai_chat_and_plist(tmp_path: Path) -> None:
    assert "ai_chat" in DEFAULT_WATCH_COLLECTORS.split(",")
    parsed = _parse_collector_selection(DEFAULT_WATCH_COLLECTORS)
    assert parsed[0] == "ai_chat"
    assert set(parsed) >= {"ai_chat", "browser", "clipcontext", "audio"}
    assert "window" not in parsed

    agents_dir = tmp_path / "LaunchAgents"
    inst = install_macos_services(
        data_dir=tmp_path / "hub",
        agents_dir=agents_dir,
        interval=30,
        workbench_port=18777,
        load=False,
    )
    assert any(svc["label"] == COLLECTORS_LABEL for svc in inst["services"])
    col_plist = plistlib.loads((agents_dir / f"{COLLECTORS_LABEL}.plist").read_bytes())
    prog_args = col_plist["ProgramArguments"]
    assert DEFAULT_WATCH_COLLECTORS in prog_args
    col_flag_idx = prog_args.index("--collector")
    assert "ai_chat" in prog_args[col_flag_idx + 1]


def test_watch_collectors_ai_chat_incremental_mtime_skip_and_rec114_coordination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    codex_dir = tmp_path / "codex_sessions"
    codex_dir.mkdir(parents=True)
    claude_dir = tmp_path / "claude_projects" / "proj-alpha"
    claude_dir.mkdir(parents=True)
    proj_dir = tmp_path / "workspace" / "proj-alpha"
    proj_dir.mkdir(parents=True)

    uid_1 = "11111111-1111-4111-8111-000000000001"
    uid_auto = "11111111-1111-4111-8111-000000000002"
    session_file = codex_dir / f"rollout-2026-12-01T10-00-00-{uid_1}.jsonl"
    _write_codex_turn(
        session_file,
        session_id=uid_1,
        cwd=str(proj_dir),
        user_text=(
            "<send_user_message_question_reply>\n"
            '[{"question": "Use hybrid ranking?", "answer": "Yes, enable hybrid BM25 and salience gating."}]\n'
            "</send_user_message_question_reply>"
        ),
        assistant_text="Enabled hybrid BM25 and salience gating for proj-alpha.",
    )
    auto_file = codex_dir / f"rollout-2026-12-01T10-02-00-{uid_auto}.jsonl"
    _write_codex_turn(
        auto_file,
        session_id=uid_auto,
        cwd=str(proj_dir),
        user_text="Automation: run scheduled check and do not self-mark.",
        assistant_text="Scheduled check completed cleanly.",
    )

    claude_file = claude_dir / "claude-sess-1.jsonl"
    claude_file.write_text(
        json.dumps(
            {
                "type": "user",
                "uuid": "c-u1",
                "sessionId": "claude-sess-1",
                "cwd": str(proj_dir),
                "timestamp": "2026-12-01T10:03:00Z",
                "message": {"role": "user", "content": "Reviewing collector gating?"},
            }
        )
        + "\n",
        encoding="utf-8",
    )

    data_dir = tmp_path / "hub"
    col = AIChatCollector(
        AIChatPaths(
            codex_sessions=codex_dir,
            claude_projects=tmp_path / "claude_projects",
            enabled_providers={"codex", "claude"},
        )
    )

    codex_parse_calls = 0
    read_inc_calls = 0
    orig_parse_codex = ai_collector_mod.parse_codex_file
    orig_read_inc = ai_collector_mod.read_incremental_jsonl

    def _spy_parse_codex(*args: Any, **kwargs: Any):
        nonlocal codex_parse_calls
        codex_parse_calls += 1
        return orig_parse_codex(*args, **kwargs)

    def _spy_read_inc(*args: Any, **kwargs: Any):
        nonlocal read_inc_calls
        read_inc_calls += 1
        return orig_read_inc(*args, **kwargs)

    monkeypatch.setattr(ai_collector_mod, "parse_codex_file", _spy_parse_codex)
    monkeypatch.setattr(ai_collector_mod, "read_incremental_jsonl", _spy_read_inc)

    store = HubStore(data_dir)
    sink = DirectHubSink(store)
    cps = HubCheckpointStore(store)

    reports_by_tick: list[list[SyncReport]] = []
    tick_counter = 0

    def _on_tick(tick_reps: list[SyncReport]) -> None:
        nonlocal tick_counter
        tick_counter += 1
        reports_by_tick.append(tick_reps)
        if tick_counter == 2:
            # Mutate session_file and claude_file between tick 2 and tick 3; keep auto_file untouched.
            next_ns = session_file.stat().st_mtime_ns + 50_000_000
            _write_codex_turn(
                session_file,
                session_id=uid_1,
                cwd=str(proj_dir),
                user_text="Follow up on rollout status?",
                assistant_text="Rollout verified in stage.",
                append=True,
            )
            os.utime(session_file, ns=(next_ns, next_ns))

            c_next_ns = claude_file.stat().st_mtime_ns + 50_000_000
            with claude_file.open("a", encoding="utf-8") as fh:
                fh.write(
                    json.dumps(
                        {
                            "type": "assistant",
                            "uuid": "c-a1",
                            "sessionId": "claude-sess-1",
                            "cwd": str(proj_dir),
                            "timestamp": "2026-12-01T10:03:10Z",
                            "message": {
                                "role": "assistant",
                                "content": "Claude incremental tick 3 verified.",
                            },
                        }
                    )
                    + "\n"
                )
            os.utime(claude_file, ns=(c_next_ns, c_next_ns))

    history = watch_collectors(
        [col],
        sink,
        cps,
        interval_seconds=0.5,
        max_ticks=3,
        on_tick=_on_tick,
    )
    assert len(history) == 3
    # Tick 1 parses 2 codex + 1 claude. Tick 2 skips all 3 unchanged files (0 new calls!).
    # Tick 3 skips untouched auto_file and parses only modified codex + claude files.
    assert codex_parse_calls == 3
    assert read_inc_calls == 2

    tick1_rep = reports_by_tick[0][0]
    tick2_rep = reports_by_tick[1][0]
    tick3_rep = reports_by_tick[2][0]
    assert tick1_rep.errors == [] and tick2_rep.errors == [] and tick3_rep.errors == []
    assert tick1_rep.created >= 3
    assert tick2_rep.created == 0 and tick2_rep.sources_unchanged == 3
    assert tick3_rep.created == 3
    assert tick3_rep.sources_unchanged == 1

    evs = store.list_raw(sources=["ai_chat"], limit=50, agent=True)
    bodies = [e["body_text"] for e in evs]
    # REC-114 coordination: question-reply unwrapped, Automation: user prompt excluded
    assert any("Q: Use hybrid ranking?\nA: Yes, enable hybrid BM25" in b for b in bodies)
    assert any("Follow up on rollout status?" in b for b in bodies)
    assert any("Claude incremental tick 3 verified." in b for b in bodies)
    assert not any("Automation: run scheduled check" in b for b in bodies)

    # Automation-origin user turns must carry actor='automation' rather than 'self'
    auto_ev = make_chat_event(
        provider="codex",
        session_id="sess-auto-origin",
        message_id="msg-1",
        role="user",
        text="Internal heartbeat check",
        timestamp_ms=1_700_000_000_000,
        origin="automation",
    )
    assert auto_ev is not None
    assert auto_ev.actor == "automation"

    # Both checkpoint backends support get_all() batch loading
    hub_cps = cps.get_all("ai_chat")
    assert len(hub_cps) == 3
    sa_cps = StandaloneCheckpointStore(tmp_path / "standalone_cp.sqlite3")
    sa_cps.put("ai_chat", "k1", mtime_ns=123, file_size=456)
    all_sa = sa_cps.get_all("ai_chat")
    assert all_sa["k1"]["mtime_ns"] == 123 and all_sa["k1"]["file_size"] == 456


def test_ai_chat_wal_change_detection_and_db_skip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cursor_db = tmp_path / "state.vscdb"
    cursor_wal = tmp_path / "state.vscdb-wal"
    opencode_db = tmp_path / "opencode.db"
    opencode_wal = tmp_path / "opencode.db-wal"

    for p, content in (
        (cursor_db, b"cursor-main-1"),
        (cursor_wal, b"cursor-wal-1"),
        (opencode_db, b"opencode-main-1"),
        (opencode_wal, b"opencode-wal-1"),
    ):
        p.write_bytes(content)

    cursor_calls = 0
    opencode_calls = 0

    def _fake_cursor(
        path: Path,
        *,
        workspaces_dir: Path | None = None,
        seen_header_counts: dict[str, int] | None = None,
    ):
        nonlocal cursor_calls
        cursor_calls += 1
        return [], {}

    def _fake_opencode(path: Path, *, after_time_created: int | None = None):
        nonlocal opencode_calls
        opencode_calls += 1
        return [], int(after_time_created or 0)

    monkeypatch.setattr(ai_collector_mod, "parse_cursor_db", _fake_cursor)
    monkeypatch.setattr(ai_collector_mod, "parse_opencode_db", _fake_opencode)

    store = HubStore(tmp_path / "hub")
    col = AIChatCollector(
        AIChatPaths(
            cursor_global_db=cursor_db,
            opencode_db=opencode_db,
            enabled_providers={"cursor", "opencode"},
        )
    )
    cps = HubCheckpointStore(store)
    sink = DirectHubSink(store)

    rep1 = run_collector(col, sink, cps)
    assert rep1.errors == []
    assert cursor_calls == 1 and opencode_calls == 1

    # Unchanged main DB + unchanged -wal -> skipped without opening parser!
    rep2 = run_collector(col, sink, cps)
    assert rep2.errors == []
    assert cursor_calls == 1 and opencode_calls == 1
    assert rep2.sources_unchanged == 2

    # Mutate -wal ONLY -> must trigger re-sync cleanly
    cursor_wal.write_bytes(b"cursor-wal-2-updated")
    opencode_wal.write_bytes(b"opencode-wal-2-updated")
    now_ns = time.time_ns() + 1_000_000_000
    os.utime(cursor_wal, ns=(now_ns, now_ns))
    os.utime(opencode_wal, ns=(now_ns, now_ns))

    rep3 = run_collector(col, sink, cps)
    assert rep3.errors == []
    assert cursor_calls == 2 and opencode_calls == 2


def test_low_signal_feed_url_and_browser_collector_downweighting(tmp_path: Path) -> None:
    for url in (
        "https://forum.example.test/hot",
        "https://forum.example.test/hot/",
        "https://microblog.example.net/home",
        "https://video.example.org/",
        "https://social.example.org/explore?tab=all",
        "https://social.example.org/v/popular/all",
        "https://news.example.test/trending",
    ):
        assert is_low_signal_feed_url(url), url

    for url in (
        "https://docs.example.org/sqlite/fts5",
        "https://git.example.org/org/repo/issues/7",
        "https://search.example.com/?q=memory+bench",
        "https://forum.example.test/question/123456",
        "https://video.example.org/video/vid12345",
        "https://microblog.example.net/dev/status/9999",
    ):
        assert not is_low_signal_feed_url(url), url

    # Build a synthetic Chromium history DB with long-dwell feed homepages and specific pages
    now_ms = int(time.time() * 1000)
    db_path = tmp_path / "History"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE urls (id INTEGER PRIMARY KEY, url TEXT, title TEXT, visit_count INTEGER);
        CREATE TABLE visits (
            id INTEGER PRIMARY KEY, url INTEGER, visit_time INTEGER,
            visit_duration INTEGER, transition INTEGER
        );
        """
    )

    def _us(offset_sec: int) -> int:
        return (now_ms - offset_sec * 1000 + _CHROMIUM_EPOCH_OFFSET_MS) * 1000

    conn.executemany(
        "INSERT INTO urls(id, url, title, visit_count) VALUES (?, ?, ?, ?)",
        [
            (1, "https://forum.example.test/hot", "Hot Topics Feed", 10),
            (2, "https://video.example.org/", "Video Feed Home", 8),
            (3, "https://git.example.org/rawmemory/bench/issues/12", "Issue #12: BM25 Gating", 2),
        ],
    )
    conn.executemany(
        "INSERT INTO visits(id, url, visit_time, visit_duration, transition) VALUES (?, ?, ?, ?, ?)",
        [
            (10, 1, _us(240), 30_000_000, 0),
            (11, 1, _us(200), 35_000_000, 0),  # 65s coalesced dwell on /hot must STAY low_signal
            (12, 2, _us(150), 50_000_000, 0),  # 50s dwell on / must STAY low_signal
            (13, 3, _us(100), 40_000_000, 0),  # specific Git issue -> normal high-signal auto_curated
        ],
    )
    conn.commit()
    conn.close()

    hub_dir = tmp_path / "hub"
    store = HubStore(hub_dir)
    bcol = BrowserHistoryCollector(
        sources=[
            BrowserProfileSource(
                browser="chrome",
                engine="chromium",
                profile="Default",
                db_path=db_path,
            )
        ],
        data_dir=hub_dir,
    )
    rep = run_collector(bcol, DirectHubSink(store), HubCheckpointStore(store))
    assert rep.created == 3

    evs = {e["locator"]: e for e in store.list_raw(sources=["browser"], limit=20, agent=True)}
    hot_ev = evs["https://forum.example.test/hot"]
    home_ev = evs["https://video.example.org/"]
    issue_ev = evs["https://git.example.org/rawmemory/bench/issues/12"]

    assert hot_ev["context"]["curation_tier"] == "low_signal"
    assert hot_ev["context"]["low_signal_reason"] == "feed_homepage"
    assert float(hot_ev["attention"]) <= 0.12
    assert is_low_signal_browser_record(hot_ev) is True

    assert home_ev["context"]["curation_tier"] == "low_signal"
    assert float(home_ev["attention"]) <= 0.12
    assert is_low_signal_browser_record(home_ev) is True

    assert issue_ev["context"]["curation_tier"] == "auto_curated"
    assert float(issue_ev["attention"]) >= 0.4
    assert is_low_signal_browser_record(issue_ev) is False

    # Bare feed URL clipboard copies are also classified as low_signal browser/feed records
    assert is_low_signal_browser_record(
        {
            "source": "clipboard",
            "kind": "copy",
            "content": {
                "clip_type": "url",
                "url": "https://forum.example.test/hot",
                "text": "https://forum.example.test/hot",
            },
        }
    )


def test_tokenizer_particles_and_get_context_pack_gating(tmp_path: Path) -> None:
    # Single-char grammar particles ("了", "用") must not pollute FTS OR fallback when multi-token queries exist
    q_or_21 = fts_match_query_or("我们之前是不是拍板把底层从SQLite迁走了")
    assert '"了"' not in q_or_21

    q_or_22 = fts_match_query_or("我之前写过用Rust重写的报告结论是什么")
    assert '"用"' not in q_or_22
    units_22 = extract_salient_query_units("我之前写过用Rust重写的报告结论是什么")
    assert not any(val == "用" for _, val, _ in units_22)

    store = HubStore(tmp_path / "hub")
    base_ms = 1_700_000_000_000

    # Feed homepages with short titles that accidentally match 1 term or particle
    store.ingest_event(
        RawEventIn(
            source="browser",
            kind="page_visit",
            actor="self",
            t_start=base_ms + 1000,
            provenance=Provenance(
                connector="chrome",
                source_id="feed-hot-1",
                locator="https://forum.example.test/hot",
            ),
            content={
                "title": "热榜发现：今天大家都在聊产品设计",
                "text": "热榜发现：今天大家都在聊产品设计，迁移方案随便聊聊。\nhttps://forum.example.test/hot",
                "url": "https://forum.example.test/hot",
                "url_norm": "https://forum.example.test/hot",
            },
            context={"curation_tier": "auto_curated", "attention": 0.9},
        )
    )
    store.ingest_event(
        RawEventIn(
            source="browser",
            kind="page_visit",
            actor="self",
            t_start=base_ms + 2000,
            provenance=Provenance(
                connector="chrome",
                source_id="feed-home-2",
                locator="https://microblog.example.net/home",
            ),
            content={
                "title": "动态首页：模型与算力讨论",
                "text": "动态首页：模型与算力讨论。\nhttps://microblog.example.net/home",
                "url": "https://microblog.example.net/home",
                "url_norm": "https://microblog.example.net/home",
            },
        )
    )
    # Ingest-time normalization must mark both feed homepages low_signal
    raw_by_src = {r["provenance"]["source_id"]: r for r in store.list_raw(sources=["browser"], limit=10)}
    assert raw_by_src["feed-hot-1"]["context"]["curation_tier"] == "low_signal"
    assert raw_by_src["feed-home-2"]["context"]["curation_tier"] == "low_signal"

    # Weak non-browser 1-term tail noise matching only "产品"
    store.ingest_event(
        RawEventIn(
            source="notes.obsidian",
            kind="note",
            actor="self",
            t_start=base_ms + 3000,
            provenance=Provenance(
                connector="obsidian",
                source_id="weak-note-1",
                locator="obsidian://open?file=shopping.md",
            ),
            content={
                "title": "周末购物清单",
                "text": "买了一款新产品，价格合适。",
            },
        )
    )

    # Strong multi-concept AI chat match (with relevant facts appearing both early and after 400 chars)
    long_prefix = "上下文背景铺垫 " * 45
    store.ingest_event(
        RawEventIn(
            source="ai_chat",
            kind="turn",
            actor="self",
            project="proj-alpha",
            t_start=base_ms + 4000,
            provenance=Provenance(
                connector="codex",
                source_id="strong-chat-1",
                locator="codex://sess-1#turn-4",
            ),
            content={
                "title": "关于记忆整理的大模型算力与成本方案",
                "text": (
                    long_prefix
                    + "关于 proj-alpha 的记忆整理，我们决定先使用本地小模型做摘要，高难推理再走大模型 API Key 预算限额控制算力成本。"
                ),
            },
        )
    )

    # Query 1: multi-concept Q20-like query -> must include strong-chat-1 (even >400 chars!) and EXCLUDE feed-home-2
    pack_cost = store.get_context_pack(
        query="proj-alpha 的记忆整理准备怎么解决大模型算力和 API Key 成本？",
        project="proj-alpha",
        max_tokens=1100,
    )
    ev_locs = [r.get("locator") for r in pack_cost["raw_evidence"]]
    assert "codex://sess-1#turn-4" in ev_locs
    assert "https://microblog.example.net/home" not in ev_locs
    assert "https://forum.example.test/hot" not in ev_locs

    # Query 2: multi-concept abstention query -> only weak OR noise ("产品"/"设计") exists, must return empty raw_evidence!
    pack_abstain = store.get_context_pack(
        query="我们当时给新产品迁移 MongoDB Atlas 数据库定过哪些方案？",
        max_tokens=1100,
    )
    assert pack_abstain["raw_evidence"] == []

    # Query 3: explicit site host query -> feed homepage is intentionally requested and admitted
    pack_explicit = store.get_context_pack(
        query="我在 microblog.example.net 首页看过什么算力讨论",
        max_tokens=1200,
    )
    assert "https://microblog.example.net/home" in [
        r.get("locator") for r in pack_explicit["raw_evidence"]
    ]

    # Salience scorer directly matches full text even for split tokens
    u = extract_salient_query_units("SQLite FTS5 hybrid search")
    sc, tot, cov, exact = score_query_salience(
        u, title="FTS5 Guide", body="Using SQLite FTS5 for hybrid lexical search."
    )
    assert sc >= 3.5 and tot == 4.0 and cov >= 0.85 and exact == 4

    # Relative tail pruning + semantic score admission in _filter_raw_evidence_for_pack
    filtered = store._filter_raw_evidence_for_pack(
        [
            {
                "id": "r-strong",
                "source": "ai_chat",
                "title": "SQLite FTS5 hybrid search",
                "snippet": "Using SQLite FTS5 hybrid search ranking.",
            },
            {
                "id": "r-weak-tail",
                "source": "notes.obsidian",
                "title": "Search note",
                "snippet": "Only mentions search once.",
            },
            {
                "id": "r-sem-zero-overlap",
                "source": "ai_chat",
                "title": "Lexical & Vector Design",
                "snippet": "Paraphrased discussion without exact query keywords.",
            },
            {
                "id": "r-feed-home",
                "source": "browser",
                "title": "Hot Topics",
                "snippet": "SQLite FTS5 hybrid search trending feed",
                "locator": "https://forum.example.test/hot",
            },
        ],
        query="SQLite FTS5 hybrid search",
        sem_raw_scores={"r-sem-zero-overlap": 0.48},
    )
    f_ids = [r["id"] for r in filtered]
    assert "r-strong" in f_ids
    assert "r-sem-zero-overlap" in f_ids
    assert "r-weak-tail" not in f_ids
