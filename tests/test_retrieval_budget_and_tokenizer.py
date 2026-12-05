"""Unit & regression tests for REC-92 retrieval budgets, particle-bigram filtering, and query speed."""

from __future__ import annotations

from pathlib import Path

from context_hub.models import (
    CurationBatchIn,
    DecisionCurationIn,
    EpisodeCurationIn,
    MemoryCurationIn,
    RawEventIn,
)
from context_hub.store import HubStore
from context_hub.tokenizer import fts_match_query_or, index_tokens


def _raw_ev(
    ev_id: str,
    *,
    title: str,
    text: str,
    source: str = "ai_chat",
    project: str | None = None,
    privacy: str = "shareable",
    t_start: int = 1_765_000_000_000,
) -> RawEventIn:
    return RawEventIn(
        id=ev_id,
        source=source,
        kind="note" if source == "notes.obsidian" else "message",
        t_start=t_start,
        actor="self",
        project=project,
        content={"title": title, "text": text},
        provenance={"connector": f"test-{source}", "source_id": f"src-{ev_id}"},
        privacy={"tier": privacy},
    )


def test_zh_particle_bigram_filtering_strips_noise_keeps_substantive_terms() -> None:
    q = "我知识库里的它们各自的核心定位"
    fts_or = fts_match_query_or(q)
    # Particle-bridging noise bigrams inside 4+ char runs must be stripped
    for noise in ('"库里"', '"的核"', '"它们"', '"们各"', '"自的"', '"我知"'):
        assert noise not in fts_or
    # Substantive bigrams remain intact
    for term in ('"知识"', '"核心"', '"定位"', '"各自"'):
        assert term in fts_or
    # Full indexing still emits complete bigrams so substring hits are never lost
    idx = index_tokens("我知识库")
    assert "知识" in idx
    assert "识库" in idx


def test_get_context_pack_preserves_memories_and_episodes_against_decision_starvation(
    tmp_path: Path,
) -> None:
    store = HubStore(tmp_path)
    try:
        # Ingest three generic raw records + three active decisions sharing common token "agent"
        ev_dec = _raw_ev(
            "ev_dec_1",
            title="General Agent Planning",
            text="Architecture notes for generic agent lifecycle, agent scheduling, and agent policies.",
            project="proj-other",
        )
        ev_mem = _raw_ev(
            "ev_mem_1",
            title="Hardware Eldercare Preference",
            text="Prefer non-visual mattress pressure sensors and radar instead of bedroom cameras.",
            source="voice",
            project="proj-life",
        )
        ev_ep1 = _raw_ev(
            "ev_ep_1",
            title="Signal Beacon Architecture Breakdown",
            text="Signal Beacon uses stateless relay routing and local encryption tunnels.",
            source="notes.obsidian",
            project="proj-research",
        )
        ev_ep2 = _raw_ev(
            "ev_ep_2",
            title="Keystone Worker Runtime",
            text="Keystone Worker compiles TypeScript workflows into durable cloud workers.",
            source="notes.obsidian",
            project="proj-research",
        )
        for ev in (ev_dec, ev_mem, ev_ep1, ev_ep2):
            store.ingest_event(ev, write_l0=False)

        with store._tx(False) as conn:
            ep_map = {
                r["id"]: r["episode_id"]
                for r in conn.execute("SELECT id, episode_id FROM raw_events").fetchall()
            }

        batch_dec = CurationBatchIn(
            curator_agent="test-curator",
            decisions=[
                DecisionCurationIn(
                    project="proj-other",
                    topic=f"generic_agent_rule_{i}",
                    statement=f"Generic agent policy number {i} covering agent routing and Signal comparisons.",
                    authority="user_confirmed",
                    valid_at=1_765_000_000_000 + i,
                    evidence_ids=["ev_dec_1"],
                )
                for i in range(3)
            ],
            memories=[
                MemoryCurationIn(
                    kind="fact",
                    project=None,
                    scope="global",
                    title="Signal Beacon vs Keystone Comparison Summary",
                    body=(
                        "Signal Beacon acts as a local HTTP tunnel to local agents, while Keystone "
                        "focuses on durable workflow workers; both complement standard agent architecture."
                    ),
                    evidence_ids=["ev_mem_1"],
                )
            ],
            episodes=[
                EpisodeCurationIn(
                    episode_id=ep_map["ev_ep_1"],
                    title="Signal Beacon Architecture Breakdown",
                    summary="Detailed breakdown of Signal Beacon tunnel mechanics.",
                    evidence_ids=["ev_ep_1"],
                )
            ],
        )
        res = store.commit_curation_batch(batch_dec)
        mem_id = res["committed"]["memories"][0]

        pack = store.get_context_pack(
            query="Compare Signal Beacon and Keystone Agent Architecture",
            max_tokens=1100,
        )
        assert pack["approx_tokens"] <= 1100
        # Even with 3 matching decisions AND matching memories, neither memories nor episodes starve
        assert any(m["id"] == mem_id for m in pack["memories"])
        assert any(e["id"] == ep_map["ev_ep_1"] for e in pack["episodes"])
    finally:
        store.close()


def test_search_context_multi_word_entity_phrase_boosts_named_episode(tmp_path: Path) -> None:
    store = HubStore(tmp_path)
    try:
        # Generic filler note with multiple repeated generic terms ("core", "guide", "architecture")
        ev_filler = _raw_ev(
            "ev_filler",
            title="core guide architecture core architecture guide",
            text="core architecture guide overview design pattern architecture core guide overview.",
            source="notes.obsidian",
            t_start=1_765_100_000_000,
        )
        # Specific named-entity note matching "Signal Beacon"
        ev_named = _raw_ev(
            "ev_named",
            title="Signal Beacon Internal Relay Mechanism",
            text="Signal Beacon establishes loopback relay channels from mobile clients.",
            source="notes.obsidian",
            t_start=1_765_000_000_000,
        )
        store.ingest_event(ev_filler, write_l0=False)
        store.ingest_event(ev_named, write_l0=False)

        res = store.search_context(
            "Compare core guide and Signal Beacon architecture",
            limit=5,
            agent=True,
        )
        ep_titles = [e["title"] for e in res["episodes"]]
        assert "Signal Beacon Internal Relay Mechanism" in ep_titles
        assert ep_titles.index("Signal Beacon Internal Relay Mechanism") == 0
    finally:
        store.close()


def test_query_raw_fts_subquery_respects_filters_and_privacy(tmp_path: Path) -> None:
    store = HubStore(tmp_path)
    try:
        ev_share = _raw_ev(
            "ev_sub_share",
            title="LanternProxy Design",
            text="LanternProxy routes encrypted streams.",
            source="notes.obsidian",
            project="proj-a",
            privacy="shareable",
            t_start=1_765_000_500_000,
        )
        ev_priv = _raw_ev(
            "ev_sub_priv",
            title="LanternProxy Private Key",
            text="LanternProxy root secret credentials.",
            source="notes.obsidian",
            project="proj-a",
            privacy="local_only",
            t_start=1_765_000_600_000,
        )
        ev_other_proj = _raw_ev(
            "ev_sub_other",
            title="LanternProxy Other Project",
            text="LanternProxy unrelated workspace notes.",
            source="ai_chat",
            project="proj-b",
            privacy="shareable",
            t_start=1_765_000_700_000,
        )
        for ev in (ev_share, ev_priv, ev_other_proj):
            store.ingest_event(ev, write_l0=False)

        r1 = store.search_context("LanternProxy", project="proj-a", agent=True)
        assert [r["id"] for r in r1["raw_matches"]] == ["ev_sub_share"]

        r2 = store.search_context("LanternProxy", sources=["ai_chat"], agent=True)
        assert [r["id"] for r in r2["raw_matches"]] == ["ev_sub_other"]

        r3 = store.search_context(
            "LanternProxy",
            since_ms=1_765_000_650_000,
            until_ms=1_765_000_750_000,
            agent=True,
        )
        assert [r["id"] for r in r3["raw_matches"]] == ["ev_sub_other"]
    finally:
        store.close()


def test_search_context_high_budget_does_not_starve_episodes_under_verbose_memories(
    tmp_path: Path,
) -> None:
    store = HubStore(tmp_path)
    try:
        evs = [
            _raw_ev(
                f"ev_ep_slot_{i}",
                title=f"AgentRelay Module {i}",
                text=f"AgentRelay module {i} routes deterministic events cleanly.",
                source="notes.obsidian",
                t_start=1_765_000_000_000 + i * 3_600_000,
            )
            for i in range(4)
        ]
        ev_anchor = _raw_ev(
            "ev_mem_anchor",
            title="AgentRelay Anchor",
            text="AgentRelay architectural facts.",
            source="ai_chat",
            t_start=1_765_020_000_000,
        )
        for ev in (*evs, ev_anchor):
            store.ingest_event(ev, write_l0=False)

        verbose_body = "AgentRelay architectural details " * 45
        store.commit_curation_batch(
            CurationBatchIn(
                curator_agent="test-curator",
                memories=[
                    MemoryCurationIn(
                        kind="fact",
                        scope="global",
                        title=f"Verbose AgentRelay Note {i}",
                        body=verbose_body,
                        evidence_ids=["ev_mem_anchor"],
                    )
                    for i in range(8)
                ],
            )
        )
        res = store.search_context("AgentRelay", limit=10, agent=True, max_tokens=4000)
        assert len(res["episodes"]) >= 3
    finally:
        store.close()


def test_get_context_pack_1000_tokens_with_rich_user_profile_does_not_starve_memories(
    tmp_path: Path,
) -> None:
    store = HubStore(tmp_path)
    try:
        # Realistic multi-trait UserProfile (~250 rendered tokens) like real production hubs
        store.upsert_user_profile(
            {
                "profile_key": "self",
                "static_traits": [
                    "Prefer local-first architecture with immutable evidence logs and strict privacy isolation.",
                    "Always verify backend data quality and deterministic regression suites before shipping UI polish.",
                    "Use isolated git worktrees for parallel feature development and clean remote machine testing.",
                    "Keep agent tool interfaces compact with progressive disclosure and low token overhead.",
                    "Require explicit evidence provenance for every durable memory and decision record.",
                ],
                "dynamic_focus": [
                    {
                        "text": "Memory engine retrieval quality, lifecycle decay, and compact context packs",
                        "project": "proj-core",
                    },
                    {
                        "text": "Cross-machine verification workflow and desktop app packaging automation",
                        "project": "proj-ops",
                    },
                ],
            }
        )

        ev_dec = _raw_ev(
            "ev_prof_dec",
            title="Verification Environment Separation",
            text="Keep staging and production verification environments isolated across remote test hosts.",
            project="proj-ops",
        )
        ev_mem = _raw_ev(
            "ev_prof_mem",
            title="Remote Clean Machine Testing Workflow",
            text="Run clean remote SSH verification on a secondary laptop before promoting releases.",
            project="proj-ops",
        )
        for ev in (ev_dec, ev_mem):
            store.ingest_event(ev, write_l0=False)

        batch = store.commit_curation_batch(
            CurationBatchIn(
                curator_agent="test-curator",
                decisions=[
                    DecisionCurationIn(
                        project="proj-ops",
                        topic="verification_env_separation",
                        statement="Separate verification hosts and clean temporary directories before every release.",
                        authority="user_confirmed",
                        valid_at=1_765_000_000_100,
                        evidence_ids=["ev_prof_dec"],
                    )
                ],
                memories=[
                    MemoryCurationIn(
                        kind="workflow",
                        project="proj-ops",
                        scope="project",
                        title="Remote Clean Machine Verification Workflow",
                        body="Always stream commits over SSH to a secondary clean machine and run pytest before shipping.",
                        evidence_ids=["ev_prof_mem"],
                    )
                ],
            )
        )
        mem_id = batch["committed"]["memories"][0]

        pack = store.get_context_pack(
            query="How should we run clean remote machine verification before release?",
            max_tokens=1000,
            agent=True,
        )
        assert pack["approx_tokens"] <= 1000
        assert any(m["id"] == mem_id for m in pack["memories"])
        assert len(pack["active_decisions"]) >= 1
        assert len(pack["episodes"]) >= 1
    finally:
        store.close()


def test_bilingual_concept_bridge_recalls_zero_overlap_l3_and_respects_privacy_and_ttl(
    tmp_path: Path,
) -> None:
    from context_hub.models import now_ms

    store = HubStore(tmp_path)
    try:
        ev_pub = _raw_ev(
            "ev_bi_pub",
            title="移动端卡片排版偏好",
            text="分享卡片默认采用竖版 9:16 比例排版，保持画面简洁。",
            project="proj-ux",
            privacy="shareable",
        )
        ev_auth = _raw_ev(
            "ev_bi_auth",
            title="凭据授权方式",
            text="敏感凭据采用自然语言声明授权，避免频繁弹窗打断对话。",
            project="proj-sec",
            privacy="shareable",
        )
        ev_priv = _raw_ev(
            "ev_bi_priv",
            title="私密分享卡片笔记",
            text="仅本机私密的分享卡片比例草稿。",
            project="proj-ux",
            privacy="local_only",
        )
        for ev in (ev_pub, ev_auth, ev_priv):
            store.ingest_event(ev, write_l0=False)

        m_share = store.save_manual_memory(
            MemoryCurationIn(
                kind="preference",
                project="proj-ux",
                scope="project",
                title="移动端分享卡片排版偏好",
                body="分享卡片优先使用竖版比例排版，保持极简体验。",
                evidence_ids=["ev_bi_pub"],
            )
        )
        m_expired = store.save_manual_memory(
            MemoryCurationIn(
                kind="preference",
                project="proj-ux",
                scope="ephemeral",
                title="已过期的分享卡片临时比例",
                body="临时测试的分享卡片竖版比例，现已过期。",
                expires_at=now_ms() - 60_000,
                evidence_ids=["ev_bi_pub"],
            )
        )
        m_priv = store.save_manual_memory(
            MemoryCurationIn(
                kind="preference",
                project="proj-ux",
                scope="project",
                title="仅本机私密分享卡片比例",
                body="严禁暴露给代理的私密分享卡片竖版排版偏好。",
                evidence_ids=["ev_bi_priv"],
            ),
            allow_local_only=True,
        )
        store.commit_curation_batch(
            CurationBatchIn(
                curator_agent="test-curator",
                decisions=[
                    DecisionCurationIn(
                        project="proj-sec",
                        topic="凭据免弹窗授权",
                        statement="用户通过自然语言声明即可放行敏感凭据，不要弹出确认框打断流程。",
                        authority="user_confirmed",
                        valid_at=1_765_000_000_200,
                        evidence_ids=["ev_bi_auth"],
                    )
                ],
            )
        )

        # Pure English query with ZERO literal word overlap recalls Chinese preference memory
        res_ux = store.search_context("share card aspect ratio preference", agent=True, limit=8)
        mem_ids = [m["id"] for m in res_ux["memories"]]
        assert m_share["id"] in mem_ids
        assert m_priv["id"] not in mem_ids
        assert m_expired["id"] not in mem_ids

        # Also surfaces inside compact 1000-token get_context_pack
        pack_ux = store.get_context_pack(
            query="share card aspect ratio preference", max_tokens=1000, agent=True
        )
        assert any(m["id"] == m_share["id"] for m in pack_ux["memories"])
        assert all(m["id"] not in {m_priv["id"], m_expired["id"]} for m in pack_ux["memories"])

        # Pure English query with ZERO literal word overlap recalls Chinese credential decision
        res_sec = store.search_context(
            "authorize credentials without popup interruption", agent=True, limit=8
        )
        assert any(d["topic"] == "凭据免弹窗授权" for d in res_sec["decisions"])
    finally:
        store.close()


def test_graph_bridge_search_caps_high_df_bridge_terms_and_preserves_rare_bridges(
    tmp_path: Path,
) -> None:
    store = HubStore(tmp_path)
    try:
        # Ingest real raw_events for visibility verification
        for ev_id, text in [
            ("seed_1", "AnchorProject hubgenericterm quartzpipeline deployment checklist"),
            ("target_rare", "AnchorProject quartzpipeline staging verification steps"),
            ("target_generic_only", "AnchorProject hubgenericterm unrelated daily log"),
        ]:
            store.ingest_event(
                _raw_ev(ev_id, title=ev_id, text=text, source="notes.markdown"),
                write_l0=False,
            )

        # Simulate a large corpus (>2000 docs) so max_q_df cap (min(1500, 15% of total)) is active.
        with store._tx(True) as conn:
            bulk_edges: list[tuple[str, str, str, str, float]] = [
                ("hubgenericterm", "raw", f"bulk_{i}", "", 1.0) for i in range(2100)
            ]
            # Seed & target_rare share rare bridge "quartzpipeline" (df=2 <= max_q_df).
            # target_generic_only shares "anchorproject" + ultra-high-DF "hubgenericterm" (df=2102 > max_q_df):
            # without the max_q_df cap on active_b, target_generic_only would satisfy co-occurrence and leak in.
            bulk_edges.extend(
                [
                    ("anchorproject", "raw", "seed_1", "", 1.0),
                    ("hubgenericterm", "raw", "seed_1", "", 1.0),
                    ("quartzpipeline", "raw", "seed_1", "", 1.0),
                    ("quartzpipeline", "raw", "target_rare", "", 1.0),
                    ("anchorproject", "raw", "target_rare", "", 1.0),
                    ("anchorproject", "raw", "target_generic_only", "", 1.0),
                    ("hubgenericterm", "raw", "target_generic_only", "", 1.0),
                ]
            )
            conn.executemany(
                "INSERT OR IGNORE INTO entity_edges(entity, item_kind, item_id, episode_id, weight) "
                "VALUES (?, ?, ?, ?, ?)",
                bulk_edges,
            )
        store._invalidate_entity_df_cache()
        store._entity_total_cache = {"raw": 2105}

        # Seed mentions both the generic hub term and the rare bridge term.
        hits = store.graph_bridge_search(
            "AnchorProject",
            seed_texts=[
                "AnchorProject hubgenericterm quartzpipeline deployment verification checklist"
            ],
            item_kind="raw",
            top_k=10,
        )
        hit_ids = [item_id for item_id, _ in hits]
        assert "target_rare" in hit_ids
        assert "target_generic_only" not in hit_ids
        # Verify COUNT(*) matches exact row count in df cache
        assert store._entity_df_cache[("raw", "hubgenericterm")] == 2102
        assert store._entity_df_cache[("raw", "quartzpipeline")] == 2
    finally:
        store.close()


def test_chunked_blob_or_fallback_ranks_and_locates_matching_chunk_window(
    tmp_path: Path,
) -> None:
    from context_hub.blob_store import INLINE_BODY_LIMIT

    store = HubStore(tmp_path)
    try:
        filler_para = "Routine system architecture overview and baseline operational notes.\n\n"
        # Ensure document exceeds INLINE_BODY_LIMIT so body is stored in L0.5 compressed blob + raw_chunks_fts
        long_prefix = filler_para * ((INLINE_BODY_LIMIT // len(filler_para)) + 30)
        needle = (
            "Deep verification milestone: CobaltHarbor telemetry shard requires checksum validation."
        )
        long_doc = long_prefix + needle + "\n\n" + (filler_para * 20)
        assert len(long_doc) > INLINE_BODY_LIMIT

        ev_target = _raw_ev(
            "ev_blob_target",
            title="Long Operational Manual",
            text=long_doc,
            source="notes.markdown",
            project="proj-ops",
        )
        ev_decoy = _raw_ev(
            "ev_blob_decoy",
            title="Short Telemetry Note",
            text="Telemetry shard overview without specific milestone identifier.",
            source="notes.markdown",
            project="proj-ops",
        )
        store.ingest_event(ev_target, write_l0=False)
        store.ingest_event(ev_decoy, write_l0=False)

        # Include one unmatched term ("NonExistentSentinelTerm") so Stage-1 AND returns empty
        # and Stage-2 OR fallback + chunk-window salience scoring runs.
        res = store.search_context(
            "CobaltHarbor telemetry NonExistentSentinelTerm",
            agent=True,
            limit=5,
        )
        raw_hits = res["raw_matches"]
        assert raw_hits
        assert raw_hits[0]["id"] == "ev_blob_target"
        assert "CobaltHarbor" in str(raw_hits[0].get("snippet") or "")
        assert int(raw_hits[0].get("offset") or 0) > INLINE_BODY_LIMIT // 2
    finally:
        store.close()


