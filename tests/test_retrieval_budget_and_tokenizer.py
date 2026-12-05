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
