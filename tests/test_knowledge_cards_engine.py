"""Backend engine & API tests for Human-Facing Multi-Context Knowledge Cards (`REC-207` / `REC-208`)."""

from __future__ import annotations

import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from context_eval.workbench import create_workbench_app
from context_hub.knowledge_cards import KnowledgeCardStore
from context_hub.models import Privacy, Provenance, RawEventIn, now_ms
from context_hub.store import HubStore


def _ev(
    *,
    source: str,
    connector: str,
    source_id: str,
    kind: str,
    t_start: int,
    t_end: int | None = None,
    actor: str = "self",
    project: str | None = None,
    title: str = "",
    body_text: str = "",
    context: dict | None = None,
    tier: str = "shareable",
) -> RawEventIn:
    return RawEventIn(
        source=source,
        kind=kind,
        t_start=t_start,
        t_end=t_end if t_end is not None else t_start,
        actor=actor,
        project=project,
        content={"title": title, "text": body_text},
        context=context or {},
        provenance=Provenance(connector=connector, source_id=source_id),
        privacy=Privacy(tier=tier),  # type: ignore[arg-type]
    )


def _ingest_multi_context_fixture(store: HubStore, *, base_ts: int) -> dict[str, str]:
    """Ingest realistic multi-source contexts (AI chat + voice + browser + noise) into `HubStore`."""
    # Episode 1 (old, 120 min ago, project='alpha-core'): AI chat + voice discussing memory architecture
    e1 = store.ingest_event(
        _ev(
            source="ai_chat",
            connector="claude_code",
            source_id="kc_e1_1",
            kind="turn",
            t_start=base_ts - 125 * 60_000,
            t_end=base_ts - 125 * 60_000,
            actor="self",
            project="alpha-core",
            title="面向人的知识图卡讨论",
            body_text="痛点：为什么每次和 AI 聊完一大坨文字拍脸上，结束后根本记不住核心重点？",
            context={"session_id": "sess_alpha_1", "provider": "claude", "turn_index": 1, "role": "user"},
        )
    )
    store.ingest_event(
        _ev(
            source="voice",
            connector="watch_audio",
            source_id="kc_e1_2",
            kind="transcript",
            t_start=base_ts - 122 * 60_000,
            t_end=base_ts - 120 * 60_000,
            actor="self",
            project="alpha-core",
            title="手表录音复盘",
            body_text="核心结论：把知识做成独立的纯矢量重点图卡，先勾选去噪再归档成独立 Markdown 文件。顺便备选讨论了手动写脚本先不做。",
        )
    )
    # Pseudo-self noise inside the same window must be ignored cleanly
    store.ingest_event(
        _ev(
            source="ai_chat",
            connector="claude_code",
            source_id="kc_e1_noise",
            kind="turn",
            t_start=base_ts - 121 * 60_000,
            t_end=base_ts - 121 * 60_000,
            actor="self",
            project="alpha-core",
            title="system",
            body_text="<system-reminder>internal runtime instruction</system-reminder>",
            context={"session_id": "sess_alpha_1", "provider": "claude", "turn_index": 2, "role": "user"},
        )
    )

    # Episode 2 (30 min ago, same project='alpha-core'): revises Episode 1 with 1-Hop ego view instead of whiteboard
    e2 = store.ingest_event(
        _ev(
            source="ai_chat",
            connector="codex",
            source_id="kc_e2_1",
            kind="turn",
            t_start=base_ts - 35 * 60_000,
            t_end=base_ts - 35 * 60_000,
            actor="self",
            project="alpha-core",
            title="知识图卡白板性能修正",
            body_text="问题：担心做无限白板在节点多的时候会有前端性能卡顿问题？",
            context={"session_id": "sess_alpha_2", "provider": "codex", "turn_index": 1, "role": "user"},
        )
    )
    store.ingest_event(
        _ev(
            source="browser",
            connector="mv3",
            source_id="kc_e2_2",
            kind="article",
            t_start=base_ts - 32 * 60_000,
            t_end=base_ts - 30 * 60_000,
            actor="self",
            project="alpha-core",
            title="矢量信息图与 1-Hop 焦点图方案",
            body_text="最终结论：放弃重型白板，改为纯 SVG 贝塞尔思维脉络图加 1-Hop 焦点演化图，保证知识图卡恒定毫秒级渲染。",
        )
    )

    # Episode 3 (28 min ago, different project='beta-design'): weak cross-topic resonance sharing 矢量/可视化/图卡
    e3 = store.ingest_event(
        _ev(
            source="browser",
            connector="mv3",
            source_id="kc_e3_1",
            kind="article",
            t_start=base_ts - 29 * 60_000,
            t_end=base_ts - 28 * 60_000,
            actor="self",
            project="beta-design",
            title="单屏可视化评审台笔记",
            body_text="洞察：单屏可视化快捷键评审台与纯矢量信息图在低认知负荷排版上高度一致，适合快速勾选核验。",
        )
    )
    store.ingest_event(
        _ev(
            source="clipboard",
            connector="clipcontext",
            source_id="kc_e3_2",
            kind="clip",
            t_start=base_ts - 28 * 60_000,
            t_end=base_ts - 28 * 60_000,
            actor="self",
            project="beta-design",
            title="排版摘录",
            body_text="原则：每屏只保留一个核心视觉图表与清晰的勾选确认流。",
        )
    )

    # Episode 4 (active: 3 min ago — MUST be skipped by 20m idle scan, caught by nightly fallback)
    e4 = store.ingest_event(
        _ev(
            source="ai_chat",
            connector="claude_code",
            source_id="kc_e4_1",
            kind="turn",
            t_start=base_ts - 4 * 60_000,
            t_end=base_ts - 3 * 60_000,
            actor="self",
            project="gamma-active",
            title="刚刚开始的活跃讨论",
            body_text="正在讨论一个新的活跃议题，还没聊完，先不要提前打断收口。",
            context={"session_id": "sess_gamma_active", "provider": "claude", "turn_index": 1, "role": "user"},
        )
    )
    store.ingest_event(
        _ev(
            source="ai_chat",
            connector="claude_code",
            source_id="kc_e4_2",
            kind="turn",
            t_start=base_ts - 3 * 60_000,
            t_end=base_ts - 3 * 60_000,
            actor="assistant",
            project="gamma-active",
            title="活跃回复",
            body_text="结论：先收集需求边界，等静默 20 分钟或每晚兜底再整理成知识图卡。",
            context={"session_id": "sess_gamma_active", "provider": "claude", "turn_index": 2, "role": "assistant"},
        )
    )

    return {
        "ep1": str(e1["episode_id"]),
        "ep2": str(e2["episode_id"]),
        "ep3": str(e3["episode_id"]),
        "ep4": str(e4["episode_id"]),
    }


def test_knowledge_idle_and_nightly_scan_and_incremental_checkbox_preservation(tmp_path: Path) -> None:
    hub_dir = tmp_path / "hub_kc"
    store = HubStore(hub_dir)
    base_ts = now_ms()
    eps = _ingest_multi_context_fixture(store, base_ts=base_ts)

    kstore = KnowledgeCardStore(hub_dir, hub_store=store)

    # 1. 20m idle scan drafts ep1/ep2/ep3 (all >= 28m idle) and skips ep4 (3m ago active!)
    idle_res = kstore.scan_closed_contexts(trigger_reason="idle_timeout", now_ts_ms=base_ts)
    assert idle_res["ok"] is True
    assert len(idle_res["created"]) == 3
    assert idle_res["skipped_active"] >= 1

    # Confirm ep4 was NOT drafted yet
    search_drafts = kstore.search_cards(status="draft")
    assert search_drafts["draft_count"] == 3
    ep_ids_drafted = {kstore.get_card(it["id"])["episode_id"] for it in search_drafts["items"]}
    assert eps["ep4"] not in ep_ids_drafted
    assert {eps["ep1"], eps["ep2"], eps["ep3"]}.issubset(ep_ids_drafted)

    # 2. Customize checkbox state & note on ep1 card, then add a new turn to ep1 -> incremental refresh preserves checkboxes!
    c1_id = next(it["id"] for it in search_drafts["items"] if kstore.get_card(it["id"])["episode_id"] == eps["ep1"])
    c1 = kstore.get_card(c1_id)
    assert c1 is not None
    assert len(c1["items"]) >= 2
    assert "ai_chat" in c1["sources"] and "voice" in c1["sources"]
    # Pseudo-self runtime instruction MUST be filtered out
    assert all("system-reminder" not in it["title"] for it in c1["items"])

    dismissed_id = c1["items"][-1]["id"]
    kept_id = c1["items"][0]["id"]
    kstore.update_card_items(
        c1_id,
        item_states={kept_id: "accepted", dismissed_id: "dismissed"},
        item_notes={kept_id: "这条非常关键"},
        user_note="我的个人复盘批注",
    )

    # Simulate user continuing the same episode later (within 30m window of ep1)
    store.ingest_event(
        _ev(
            source="voice",
            connector="watch_audio",
            source_id="kc_e1_cont",
            kind="transcript",
            t_start=base_ts - 115 * 60_000,
            t_end=base_ts - 115 * 60_000,
            actor="self",
            project="alpha-core",
            title="补充想法",
            body_text="补充结论：导出的图片要支持高分屏清晰阅读，方便随时翻看。",
        )
    )
    refreshed = kstore.generate_card_for_source(episode_id=eps["ep1"], trigger_reason="idle_timeout")
    assert refreshed["ok"] is True and refreshed["was_existing"] is True
    c1_after = refreshed["card"]
    items_by_id = {it["id"]: it for it in c1_after["items"]}
    assert items_by_id[kept_id]["state"] == "accepted"
    assert items_by_id[kept_id]["user_note"] == "这条非常关键"
    assert items_by_id[dismissed_id]["state"] == "dismissed"
    assert c1_after["user_note"] == "我的个人复盘批注"

    # 3. Nightly fallback scan catches ep4 even while recent
    nightly_res = kstore.scan_closed_contexts(trigger_reason="nightly", now_ts_ms=base_ts)
    assert nightly_res["ok"] is True
    assert len(nightly_res["created"]) == 1
    assert kstore.search_cards(status="draft")["draft_count"] == 4


def test_knowledge_archive_noise_isolation_markdown_git_and_strong_weak_links(tmp_path: Path) -> None:
    hub_dir = tmp_path / "hub_kc_arch"
    store = HubStore(hub_dir)
    base_ts = now_ms()
    eps = _ingest_multi_context_fixture(store, base_ts=base_ts)
    client = TestClient(create_workbench_app(hub_dir))

    # Generate all 3 closed cards via API (deterministic mode for fast isolated test)
    r1 = client.post("/api/v1/knowledge/generate", json={"episode_id": eps["ep1"], "use_runner": False})
    r2 = client.post("/api/v1/knowledge/generate", json={"episode_id": eps["ep2"], "use_runner": False})
    r3 = client.post("/api/v1/knowledge/generate", json={"episode_id": eps["ep3"], "use_runner": False})
    assert r1.status_code == 200 and r2.status_code == 200 and r3.status_code == 200

    c1 = r1.json()["card"]
    c2 = r2.json()["card"]
    c3 = r3.json()["card"]

    # Pick explicit accepted vs dismissed items on c1 (add a synthetic unique noise token on the dismissed item)
    acc_item = c1["items"][0]
    dis_item = c1["items"][-1]
    assert acc_item["id"] != dis_item["id"]
    client.post(
        f"/api/v1/knowledge/cards/{c1['id']}/items",
        json={"item_titles": {dis_item["id"]: "独一无二噪音标记XYZ999绝不能入库"}},
    )

    # Archive c1 WITHOUT sync_to_ai -> must NOT touch hub.sqlite3 memories/decisions
    arch1 = client.post(
        f"/api/v1/knowledge/cards/{c1['id']}/archive",
        json={
            "accepted_item_ids": [acc_item["id"]],
            "dismissed_item_ids": [dis_item["id"]],
            "user_note": "首版确认沉淀",
            "sync_to_ai": False,
        },
    )
    assert arch1.status_code == 200
    a1_data = arch1.json()
    assert a1_data["markdown"]["written"] is True
    assert a1_data["synced_artifact_ids"] == []

    # Verify hub.sqlite3 remained clean (For 人 != For AI by default!)
    assert store.list_decisions() == []
    assert store.list_memories() == []

    # Verify independent Markdown file exists, excludes dismissed noise, and has Git commit
    md_path = Path(a1_data["markdown"]["absolute_path"])
    assert md_path.is_file()
    md_text = md_path.read_text(encoding="utf-8")
    assert "独一无二噪音标记XYZ999绝不能入库" not in md_text
    assert acc_item["title"] in md_text
    assert "首版确认沉淀" in md_text

    git_log = subprocess.run(
        ["git", "log", "--oneline"],
        cwd=str(hub_dir / "knowledge"),
        capture_output=True,
        text=True,
        check=True,
    )
    assert "archive(knowledge):" in git_log.stdout

    # Verify Search Back NEVER matches dismissed item text!
    s_noise = client.get("/api/v1/knowledge/search", params={"q": "XYZ999", "status": "archived"})
    assert s_noise.status_code == 200
    assert s_noise.json()["total"] == 0

    # Verify Obsidian external-edit conflict protection (`base_sha256`)
    md_path.write_text(md_text + "\n## 我在 Obsidian 手动补充的一段感悟\n", encoding="utf-8")
    rearch = client.post(
        f"/api/v1/knowledge/cards/{c1['id']}/archive",
        json={"accepted_item_ids": [acc_item["id"]], "dismissed_item_ids": [dis_item["id"]]},
    )
    assert rearch.status_code == 200
    assert rearch.json()["markdown"]["conflict_preserved"] is True
    assert "我在 Obsidian 手动补充的一段感悟" in md_path.read_text(encoding="utf-8")

    # Archive c2 WITH sync_to_ai=True -> creates strong link (revises c1) AND promotes decision to hub.sqlite3
    arch2 = client.post(
        f"/api/v1/knowledge/cards/{c2['id']}/archive",
        json={
            "accepted_item_ids": [it["id"] for it in c2["items"]],
            "sync_to_ai": True,
        },
    )
    assert arch2.status_code == 200
    a2_data = arch2.json()
    assert len(a2_data["synced_artifact_ids"]) == 1
    assert len(store.list_decisions(project="alpha-core")) == 1

    # Archive c3 (beta-design) -> creates cross-topic weak link with c2
    arch3 = client.post(
        f"/api/v1/knowledge/cards/{c3['id']}/archive",
        json={"accepted_item_ids": [it["id"] for it in c3["items"]]},
    )
    assert arch3.status_code == 200

    # Verify c2 bounded 1-Hop Ego API has strong link to c1 with revision & before/after summaries
    ego2 = client.get(f"/api/v1/knowledge/cards/{c2['id']}/ego")
    assert ego2.status_code == 200
    ego_json = ego2.json()
    assert ego_json["total_nodes"] <= 9
    strong_peers = {lk["peer_card_id"]: lk for lk in ego_json["strong"]}
    assert c1["id"] in strong_peers
    assert strong_peers[c1["id"]]["relation"] == "revises"
    assert strong_peers[c1["id"]]["before_summary"]
    assert strong_peers[c1["id"]]["after_summary"]

    # Search Back by keyword + strength filter
    sb_strong = client.get("/api/v1/knowledge/search", params={"q": "白板", "status": "archived", "strength": "strong"})
    assert sb_strong.status_code == 200
    assert any(it["id"] == c2["id"] for it in sb_strong.json()["items"])

    # On-demand raw evidence lookup
    ev_res = client.get(f"/api/v1/knowledge/cards/{c1['id']}/evidence/{acc_item['id']}")
    assert ev_res.status_code == 200
    assert len(ev_res.json()["records"]) >= 1

    # Security guard: external origin and browser extension MUST be blocked on /api/v1/knowledge/*
    assert client.get("/api/v1/knowledge/status", headers={"Origin": "https://evil.com"}).status_code == 403
    assert (
        client.get(
            "/api/v1/knowledge/search",
            headers={"Origin": "chrome-extension://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"},
        ).status_code
        == 403
    )
    # Loopback works cleanly
    assert client.get("/api/v1/knowledge/status", headers={"Origin": "http://127.0.0.1:8765"}).status_code == 200


def test_knowledge_real_data_hygiene_strips_prefixes_blocks_tool_links_and_drops_thin_tabs(tmp_path: Path) -> None:
    hub_dir = tmp_path / "hub_kc_hygiene"
    store = HubStore(hub_dir)
    base_ts = now_ms()

    # Episode A: prefixed ai_chat with low-signal acks, lead-in colon, substantive conclusion, and unrelated thin browser tab
    ea = store.ingest_event(
        _ev(
            source="ai_chat",
            connector="antigravity",
            source_id="hyg_a1",
            kind="turn",
            t_start=base_ts - 90 * 60_000,
            actor="self",
            project="proj-a",
            title="[antigravity] 听起来是还不错的嘞",
            body_text="[antigravity] 听起来是还不错的嘞\n[antigravity] 好的 请你改动\nhttps://example.invalid/raw",
            context={"session_id": "sess_hyg_a", "provider": "antigravity", "turn_index": 1, "role": "user"},
        )
    )
    store.ingest_event(
        _ev(
            source="ai_chat",
            connector="antigravity",
            source_id="hyg_a2",
            kind="turn",
            t_start=base_ts - 89 * 60_000,
            actor="assistant",
            project="proj-a",
            title="[antigravity] SQLite WAL 架构总结",
            body_text=(
                "[antigravity] 以下是本次排查的核心发现：\n"
                "[antigravity] 核心结论：把索引扫描从全表改为前缀覆盖查询，可将读取延迟从数秒降到十毫秒以内。"
            ),
            context={"session_id": "sess_hyg_a", "provider": "antigravity", "turn_index": 2, "role": "assistant"},
        )
    )
    # Unrelated thin browser tab opened during the same window must not pollute the knowledge card
    store.ingest_event(
        _ev(
            source="browser",
            connector="mv3",
            source_id="hyg_a3_tab",
            kind="visit",
            t_start=base_ts - 88 * 60_000,
            actor="self",
            project="proj-a",
            title="随机休闲视频推荐页",
            body_text="随机休闲视频推荐页",
        )
    )

    # Episode B: completely unrelated topic in another project that ALSO carries [antigravity] prefix
    eb = store.ingest_event(
        _ev(
            source="ai_chat",
            connector="antigravity",
            source_id="hyg_b1",
            kind="turn",
            t_start=base_ts - 40 * 60_000,
            actor="self",
            project="proj-b",
            title="[antigravity] 手冲咖啡研磨参数笔记",
            body_text=(
                "[antigravity] 核心结论：浅烘埃塞豆采用九十二度水温配合中细研磨，能显著提升柑橘风味与甜感。"
            ),
            context={"session_id": "sess_hyg_b", "provider": "antigravity", "turn_index": 1, "role": "user"},
        )
    )

    kstore = KnowledgeCardStore(hub_dir, hub_store=store)
    ra = kstore.generate_card_for_source(episode_id=str(ea["episode_id"]), trigger_reason="manual")
    rb = kstore.generate_card_for_source(episode_id=str(eb["episode_id"]), trigger_reason="manual")
    assert ra["ok"] is True and rb["ok"] is True

    ca = ra["card"]
    cb = rb["card"]

    # 1. No [antigravity] prefix leaks in titles, conclusions, or items
    assert "[antigravity]" not in ca["title"].lower()
    assert "[antigravity]" not in ca["conclusion"].lower()
    assert all("[antigravity]" not in it["title"].lower() for it in ca["items"])
    # 2. Low-signal ack title was replaced by substantive conclusion & no trailing colon on conclusion
    assert "听起来" not in ca["title"]
    assert not ca["conclusion"].endswith(("：", ":"))
    assert "覆盖查询" in ca["conclusion"]
    # 3. Unrelated thin browser tab was excluded
    assert all("休闲视频" not in it["title"] for it in ca["items"])
    assert "browser" not in ca["sources"]
    # 4. Tool/provider names never enter entities or cause fake cross-card links!
    assert "antigravity" not in [e.casefold() for e in ca["entities"]]
    assert "antigravity" not in [e.casefold() for e in cb["entities"]]

    kstore.archive_card(ca["id"], accepted_item_ids=[it["id"] for it in ca["items"]])
    kstore.archive_card(cb["id"], accepted_item_ids=[it["id"] for it in cb["items"]])
    cb_after = kstore.get_card(cb["id"])
    assert cb_after is not None
    assert cb_after["links"] == [], f"Unrelated cards must not link via tool/provider name: {cb_after['links']}"


def test_knowledge_blocks_automated_schedules_isolates_long_browser_tabs_and_falls_back_cli(
    tmp_path: Path,
    monkeypatch,
) -> None:
    import context_hub.knowledge_cards as kc_mod

    hub_dir = tmp_path / "hub_kc_gate"
    store = HubStore(hub_dir)
    base_ts = now_ms()

    # 1. Automated schedule & unattended patrol episodes MUST be rejected automatically
    ebot1 = store.ingest_event(
        _ev(
            source="ai_chat",
            connector="claude_code",
            source_id="bot_1",
            kind="turn",
            t_start=base_ts - 90 * 60_000,
            actor="self",
            project="agent-dev",
            title="[hub:m59 from schedule] [⏰ schedule agent-dev-stops] Stops audit",
            body_text="[hub:m59 from schedule] [⏰ schedule agent-dev-stops] Stops audit of background workers.",
            context={"session_id": "sess_bot_1", "provider": "claude", "turn_index": 1, "role": "user"},
        )
    )
    store.ingest_event(
        _ev(
            source="ai_chat",
            connector="claude_code",
            source_id="bot_1_r",
            kind="turn",
            t_start=base_ts - 89 * 60_000,
            actor="assistant",
            project="agent-dev",
            title="audit reply",
            body_text="Completed routine scheduled audit check with zero pending items.",
            context={"session_id": "sess_bot_1", "provider": "claude", "turn_index": 2, "role": "assistant"},
        )
    )

    ebot2 = store.ingest_event(
        _ev(
            source="ai_chat",
            connector="antigravity",
            source_id="bot_2",
            kind="turn",
            t_start=base_ts - 80 * 60_000,
            actor="self",
            project="automation",
            title="Execute one lightweight unattended daily patrol check",
            body_text="Execute one lightweight unattended daily patrol check and close browser tabs.",
            context={"session_id": "sess_bot_2", "provider": "antigravity", "turn_index": 1, "role": "user"},
        )
    )
    store.ingest_event(
        _ev(
            source="ai_chat",
            connector="antigravity",
            source_id="bot_2_r",
            kind="turn",
            t_start=base_ts - 79 * 60_000,
            actor="assistant",
            project="automation",
            title="done",
            body_text="Patrol finished and closed browser space.",
            context={"session_id": "sess_bot_2", "provider": "antigravity", "turn_index": 2, "role": "assistant"},
        )
    )

    # 2. Real human architecture discussion PLUS a long (>150 chars) unrelated social/news browser tab in the same window
    ehuman = store.ingest_event(
        _ev(
            source="ai_chat",
            connector="antigravity",
            source_id="hum_1",
            kind="turn",
            t_start=base_ts - 60 * 60_000,
            actor="self",
            project="arch-study",
            title="分布式缓存一致性讨论",
            body_text="痛点：为什么多节点写入后缓存经常出现脏读，应该采用先更新数据库再删缓存还是延迟双删？",
            context={"session_id": "sess_hum_1", "provider": "antigravity", "turn_index": 1, "role": "user"},
        )
    )
    store.ingest_event(
        _ev(
            source="ai_chat",
            connector="antigravity",
            source_id="hum_2",
            kind="turn",
            t_start=base_ts - 59 * 60_000,
            actor="assistant",
            project="arch-study",
            title="缓存策略结论",
            body_text="核心结论：高并发场景优先采用先更新主库再异步基于 binlog 淘汰缓存，避免并发读写回填旧值。",
            context={"session_id": "sess_hum_1", "provider": "antigravity", "turn_index": 2, "role": "assistant"},
        )
    )
    # Long unrelated browser tab (>150 chars) co-occurring inside the same 30-min episode MUST NOT hijack the card!
    store.ingest_event(
        _ev(
            source="browser",
            connector="mv3",
            source_id="hum_3_noise_tab",
            kind="article",
            t_start=base_ts - 58 * 60_000,
            actor="self",
            project="arch-study",
            title="(99+ 封私信 / 83 条消息) 某车企宣布全球组织架构调整与门店优化 - 知乎",
            body_text="某车企近期被曝进行大规模研发与销售团队重组，补偿方案引发社区热议，多位员工分享了行业转型背景下的求职与职业规划心得体验。",
        )
    )

    kstore = KnowledgeCardStore(hub_dir, hub_store=store)
    scan_res = kstore.scan_closed_contexts(trigger_reason="idle_timeout", now_ts_ms=base_ts, use_runner=False)
    assert scan_res["ok"] is True
    assert len(scan_res["created"]) == 1, f"Only the real human episode should pass gate: {scan_res}"

    only_card = kstore.get_card(scan_res["created"][0])
    assert only_card is not None
    assert only_card["episode_id"] == str(ehuman["episode_id"])
    assert "车企" not in only_card["conclusion"]
    assert all("车企" not in it["title"] for it in only_card["items"])
    assert "browser" not in only_card["sources"]
    assert ebot1["episode_id"] != only_card["episode_id"]
    assert ebot2["episode_id"] != only_card["episode_id"]

    # 3. Verify multi-runner auto fallback chain: claude fails -> seamlessly falls through to agy!
    kc_mod._RUNNER_COOLDOWN_UNTIL.clear()
    kc_mod._LAST_GOOD_RUNNER = None
    calls: list[str] = []

    monkeypatch.setattr(
        kc_mod,
        "detect_dream_runners",
        lambda *_a, **_kw: {
            "runners": [
                {"kind": "claude", "tier": "cli", "ready": True, "executable": "/bin/claude"},
                {"kind": "agy", "tier": "cli", "ready": True, "executable": "/bin/agy"},
            ]
        },
    )
    monkeypatch.setattr(
        kc_mod,
        "_build_cli_invocation",
        lambda kind, **_kw: ([kind], "prompt"),
    )

    def _fake_run(argv, **_kw):
        kind = argv[0]
        calls.append(kind)
        if kind == "claude":
            return (-2, "", "auth expired", False)
        return (
            0,
            '{"worthy": true, "title": "多节点缓存一致性方案", '
            '"conclusion": "高并发场景优先更新主库并通过 binlog 异步淘汰缓存，彻底避免脏读。", '
            '"tags": ["缓存", "一致性"], "items": ['
            f'{{"branch_id": "core", "role": "结论", "title": "基于 binlog 异步删除缓存比双删更可靠", '
            f'"detail": "避免并发读回填旧值", "default_selected": true, "evidence_ids": ["{only_card["items"][0]["evidence_ids"][0]}"]}}'
            "]}",
            "",
            False,
        )

    monkeypatch.setattr(kc_mod, "_run_subprocess_with_pgkill", _fake_run)
    monkeypatch.setattr(kc_mod, "_unwrap_cli_response_text", lambda _kind, out: out)

    resynth = kstore.resynthesize_card(only_card["id"])
    assert resynth["ok"] is True
    assert calls == ["claude", "agy"]
    assert resynth["card"]["extractor"] == "agy"
    assert resynth["card"]["title"] == "多节点缓存一致性方案"
    assert kc_mod._LAST_GOOD_RUNNER == "agy"
    assert "claude" in kc_mod._RUNNER_COOLDOWN_UNTIL

    # Cleanup global cooldown state after test
    kc_mod._RUNNER_COOLDOWN_UNTIL.clear()
    kc_mod._LAST_GOOD_RUNNER = None


def test_knowledge_context_packer_strips_logs_keeps_deep_prose_and_prioritizes_insights() -> None:
    from context_hub.knowledge_cards import (
        _candidate_knowledge_priority,
        _normalize_branch_id,
        _pack_knowledge_context_snippets,
    )

    deep_explanation = (
        "uv run pytest -q\n"
        "✓ 345 passed\n"
        "diff --git a/foo.py b/foo.py\n"
        "```python\nprint('ignore code block')\n```\n"
        "| 指标 | v1 | v2 |\n"
        "|---|---|---|\n"
        + "这是一段关于背景铺垫的说明文字。" * 26
        + "\n本质原因在于：当上游数据准入没有过滤不可证伪的公关口号时，下游无论怎么调优评测模型都无法提升真实信噪比。"
    )
    packed = _pack_knowledge_context_snippets(
        [
            {"id": "ev_deep", "source": "ai_chat", "role": "assistant", "title": "", "body_text": deep_explanation},
            {"id": "ev_ack", "source": "ai_chat", "role": "user", "title": "", "body_text": "好的 收到"},
        ],
        char_budget=4000,
    )
    assert len(packed) == 1
    assert "uv run pytest" not in packed[0]
    assert "ignore code block" not in packed[0]
    assert "diff --git" not in packed[0]
    # Deep reasoning past the old 320-char cutoff MUST survive!
    assert "不可证伪的公关口号" in packed[0]
    assert len(packed[0]) > 340

    # Knowledge-dense discussions & voice reflections must outrank pure ops/ticket status titles
    p_voice = _candidate_knowledge_priority("关于认知负荷与产品设计原则的思考", "voice", 5)
    p_insight = _candidate_knowledge_priority("评测系统性偏差复盘与原理对比", "ai_chat", 10)
    p_ops = _candidate_knowledge_priority("请你回顾一下现在有哪些单子没解决完", "ai_chat", 10)
    assert p_voice > p_ops
    assert p_insight > p_ops

    assert _normalize_branch_id("why") == "why"
    assert _normalize_branch_id("pain") == "why"
    assert _normalize_branch_id("method") == "method"
    assert _normalize_branch_id("reflect") == "reflect"
    assert _normalize_branch_id("extra") == "reflect"
