"""Comprehensive unit, privacy, security & latency tests for `GET /api/memory/graph` (REC-150).

Covers:
  1. Flow mode (`mode=flow`): 3-column layered DAG (`0=episode/source_cluster`, `1=raw`,
     `2=memory|decision`), strong edges ON by default (`in_episode`, `grounded_by`,
     `supersedes`, `shared_evidence`), weak edges OFF by default (`shared_entity`, `l1_link`),
     filters (`project`, `kind`, `include_superseded`, `include_dismissed`, `q`), determinism,
     and additive `idx_decisions_superseded` index verification.
  2. Deterministic bounding & truncation: auto-cap at <= 60 L3 artifacts in Flow mode,
     server hard cap `max_nodes <= 120` (clamped safely), zero dangling edges.
  3. Focused Ego mode (`mode=ego`): all 4 focus target kinds (`memory`, `decision`, `raw`,
     `episode`), symmetric column assignment, `supersession_chain` neighbors, shared-evidence
     siblings, `400` on missing `focus_id`, and `404` on unknown/hidden focus.
  4. Opt-in semantic edges: `shared_entity` strictly `WHERE item_kind IN ('memory','decision')`
     (NEVER scanning `item_kind='raw'`), and `l1_link` strictly capped at <= 10 incident links.
  5. Full privacy & redaction parity with `REC-149`: `privacy=agent` + `shareable` alias +
     `local_only` 404 consistency + `redact_preview=true` across node `label`, `sublabel`,
     `meta` (`tags`, `session_name`, `locator`, `url`, `snippet`, `summary`), edge labels,
     and masking of suppressed `local_only` `episode_id`s behind synthetic `src:*` clusters.
  6. Localhost security middleware rejection + zero blob decompression + zero plugin probes +
     live-scale latency verification (`< 20ms` even with thousands of `raw` `entity_edges`).
"""

from __future__ import annotations

import gc
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from context_eval import plugin_manager as plugin_manager_mod
from context_eval.security import _EXTENSION_ALLOWED_ENDPOINTS
from context_eval.workbench import create_workbench_app
from context_hub.blob_store import BlobStore
from context_hub.models import (
    CuratedLinkIn,
    CurationBatchIn,
    DecisionCurationIn,
    MemoryCurationIn,
    Privacy,
    Provenance,
    RawEventIn,
    now_ms,
)
from context_hub.store import HubStore


def _ingest_raw(
    store: HubStore,
    *,
    source: str = "ai_chat",
    kind: str = "chat_turn",
    source_id: str,
    t_start: int,
    actor: str = "self",
    project: str | None = "proj-alpha",
    episode_id: str | None = None,
    session_id: str | None = None,
    session_name: str | None = None,
    title: str = "Turn",
    text: str = "Sample event body",
    url: str | None = None,
    locator: str | None = None,
    tier: str = "shareable",
) -> dict[str, Any]:
    content: dict[str, Any] = {"title": title, "text": text}
    if url:
        content["url"] = url
    ctx: dict[str, Any] = {}
    if session_id:
        ctx["session_id"] = session_id
        ctx["session_name"] = session_name or f"Session {session_id}"
        ctx["role"] = "user" if actor == "self" else "assistant"
    return store.ingest_event(
        RawEventIn(
            source=source,
            kind=kind,
            t_start=t_start,
            t_end=t_start + 500,
            actor=actor,
            project=project,
            episode_id=episode_id,
            content=content,
            context=ctx,
            provenance=Provenance(
                connector=f"test-{source}", source_id=source_id, locator=locator
            ),
            privacy=Privacy(tier=tier),  # type: ignore[arg-type]
        )
    )["event"]


def _seed_graph_fixture(tmp_path: Path) -> dict[str, Any]:
    store = HubStore(tmp_path)
    base = now_ms() - 3_600_000

    # Episode 1 (clean shareable): shared raw hub ev_hub + single raw ev_clip
    ep_clean = "ep_graph_clean_01"
    ev_hub = _ingest_raw(
        store,
        source="ai_chat",
        source_id="g-hub-1",
        t_start=base + 1_000,
        project="proj-alpha",
        episode_id=ep_clean,
        session_id="gs-1",
        session_name="Arch sync with lead@example.com",
        title="SQLite WAL storage choice for alpha@example.com",
        text="Adopt SQLite WAL storage and keep query_ms under 20ms on 192.168.12.34.",
        url="https://docs.example.org/spec?owner=url.owner@example.com",
        locator="file:///srv/10.5.6.7/chat.jsonl",
        tier="shareable",
    )
    ev_clip = _ingest_raw(
        store,
        source="clipboard",
        kind="clip",
        source_id="g-clip-1",
        t_start=base + 2_000,
        project="proj-alpha",
        episode_id=ep_clean,
        title="Deterministic SVG checklist",
        text="Use deterministic barycenter ordering and cubic curves for DAG graphs.",
        tier="shareable",
    )

    # Episode 2 (mixed: has shareable ev_mixed_pub + local_only ev_mixed_priv -> episode is local_only!)
    ep_mixed = "ep_graph_mixed_02"
    ev_mixed_pub = _ingest_raw(
        store,
        source="voice",
        kind="transcript",
        source_id="g-mixed-pub",
        t_start=base + 10_000,
        project="proj-beta",
        episode_id=ep_mixed,
        title="Shareable voice insight in mixed episode",
        text="Pure SVG avoids third-party CDN dependencies in local desktop apps.",
        tier="shareable",
    )
    ev_mixed_priv = _ingest_raw(
        store,
        source="voice",
        kind="transcript",
        source_id="g-mixed-priv",
        t_start=base + 11_000,
        project="proj-beta",
        episode_id=ep_mixed,
        title="Private voice fragment",
        text="MIXED_EPISODE_PRIVATE_SECRET_DO_NOT_LEAK",
        tier="local_only",
    )

    # Episode 3 (pure shareable, blob-backed raw + entity bridge target)
    ep_beta = "ep_graph_beta_03"
    ev_beta_blob = _ingest_raw(
        store,
        source="notes.obsidian",
        kind="note",
        source_id="g-blob-1",
        t_start=base + 20_000,
        project="proj-beta",
        episode_id=ep_beta,
        title="Long architecture specification",
        text="BLOB_PREFIX_" + ("B" * 20_000) + "_BLOB_SUFFIX",
        tier="shareable",
    )

    # Episode 4 (strictly local_only)
    ep_local = "ep_graph_local_04"
    ev_local = _ingest_raw(
        store,
        source="notes.manual",
        kind="note",
        source_id="g-local-1",
        t_start=base + 30_000,
        project="proj-secret",
        episode_id=ep_local,
        title="Private vault key note",
        text="LOCAL_ONLY_GRAPH_RAW_SECRET",
        tier="local_only",
    )

    # Extra peer raw events to create > 10 L1 links incident to ev_hub
    l1_peer_ids: list[str] = []
    for idx in range(14):
        ev_p = _ingest_raw(
            store,
            source="browser",
            kind="page",
            source_id=f"g-l1-peer-{idx}",
            t_start=base + 40_000 + idx * 100,
            project="proj-alpha",
            episode_id=ep_beta,
            title=f"Reference doc {idx}",
            text=f"Reference note {idx} mentioning ref{idx}@example.com",
            tier="shareable",
        )
        l1_peer_ids.append(ev_p["id"])

    # Curate episode titles
    with store._tx(True) as conn:
        conn.execute(
            "UPDATE episodes SET title=?, summary=?, status='curated' WHERE id=?",
            ("Alpha Storage & DAG Session", "Aligned WAL storage with lead@example.com.", ep_clean),
        )
        conn.execute(
            "UPDATE episodes SET title=?, summary=?, status='curated' WHERE id=?",
            ("MIXED_LOCAL_EP_TITLE_SECRET", "MIXED_LOCAL_EP_SUMMARY_SECRET", ep_mixed),
        )
        conn.execute(
            "UPDATE episodes SET title=?, summary=?, status='curated' WHERE id=?",
            ("Beta Spec & References", "Collected local-first SVG specifications.", ep_beta),
        )

    # Memories:
    # - mem_alpha: shares ev_hub with dec_v1/v2/v3, shares entity "sqlite_wal_bridge" with mem_entity_sib
    # - mem_proc: global procedure backed by ev_clip (shares ep_clean with mem_alpha)
    # - mem_mixed: backed by ev_mixed_pub (whose parent episode ep_mixed is local_only!)
    # - mem_entity_sib: backed by ev_beta_blob (NO shared raw or episode with mem_alpha, ONLY shared entity!)
    # - mem_local: strictly local_only
    # - mem_needs_review: needs_review=1
    # - mem_decayed: decayed=1
    mem_alpha = store.save_manual_memory(
        MemoryCurationIn(
            title="Prefer SQLite WAL storage",
            body="Use SQLite WAL mode with sqlite_wal_bridge indexing; ping alpha@example.com.",
            kind="preference",
            project="proj-alpha",
            scope="project",
            tags=["sqlite_wal_bridge", "tag.pii@example.com"],
            evidence_ids=[ev_hub["id"]],
        )
    )
    mem_proc = store.save_manual_memory(
        MemoryCurationIn(
            title="Pure SVG layout procedure",
            body="Apply deterministic barycenter layout before rendering SVG edges.",
            kind="procedure",
            project=None,
            scope="global",
            tags=["svg", "sop"],
            evidence_ids=[ev_clip["id"]],
        )
    )
    mem_mixed = store.save_manual_memory(
        MemoryCurationIn(
            title="Zero-CDN desktop policy",
            body="Desktop app avoids external CDN libraries.",
            kind="fact",
            project="proj-beta",
            scope="project",
            tags=["desktop"],
            evidence_ids=[ev_mixed_pub["id"]],
        )
    )
    mem_entity_sib = store.save_manual_memory(
        MemoryCurationIn(
            title="SQLite WAL bridge verification",
            body="Verify sqlite_wal_bridge performance on large local graphs.",
            kind="fact",
            project="proj-beta",
            scope="project",
            tags=["sqlite_wal_bridge"],
            evidence_ids=[ev_beta_blob["id"]],
        )
    )
    mem_local = store.save_manual_memory(
        MemoryCurationIn(
            title="Private local secret memory",
            body="LOCAL_ONLY_GRAPH_MEM_SECRET",
            kind="fact",
            project="proj-secret",
            scope="project",
            evidence_ids=[ev_local["id"]],
        ),
        allow_local_only=True,
    )
    mem_needs_review = store.save_manual_memory(
        MemoryCurationIn(
            title="Unverified graph candidate",
            body="NEEDS_REVIEW_GRAPH_SECRET",
            kind="fact",
            project="proj-alpha",
            scope="project",
            evidence_ids=[ev_hub["id"]],
        )
    )
    mem_decayed = store.save_manual_memory(
        MemoryCurationIn(
            title="Decayed graph memory",
            body="Historical unused memory.",
            kind="fact",
            project="proj-alpha",
            scope="project",
            evidence_ids=[ev_clip["id"]],
        )
    )

    with store._tx(True) as conn:
        conn.execute("UPDATE memories SET needs_review=1 WHERE id=?", (mem_needs_review["id"],))
        conn.execute(
            "UPDATE memories SET decayed=1, decay_reason='unused_30d' WHERE id=?",
            (mem_decayed["id"],),
        )
        # Seed explicit shared entity rows (including a sensitive-looking entity & a local_only decoy + raw rows)
        conn.execute(
            "INSERT OR REPLACE INTO entity_edges(entity, item_kind, item_id, episode_id, weight) VALUES (?, 'memory', ?, '', 2.0)",
            ("sqlite_wal_bridge", mem_alpha["id"]),
        )
        conn.execute(
            "INSERT OR REPLACE INTO entity_edges(entity, item_kind, item_id, episode_id, weight) VALUES (?, 'memory', ?, '', 2.0)",
            ("sqlite_wal_bridge", mem_entity_sib["id"]),
        )
        conn.execute(
            "INSERT OR REPLACE INTO entity_edges(entity, item_kind, item_id, episode_id, weight) VALUES (?, 'memory', ?, '', 1.5)",
            ("ent.pii@example.com", mem_alpha["id"]),
        )
        conn.execute(
            "INSERT OR REPLACE INTO entity_edges(entity, item_kind, item_id, episode_id, weight) VALUES (?, 'memory', ?, '', 1.5)",
            ("ent.pii@example.com", mem_entity_sib["id"]),
        )
        conn.execute(
            "INSERT OR REPLACE INTO entity_edges(entity, item_kind, item_id, episode_id, weight) VALUES (?, 'memory', ?, '', 3.0)",
            ("sqlite_wal_bridge", mem_local["id"]),
        )
        # Seed 500 raw entity_edges rows to verify queries NEVER scan item_kind='raw'
        conn.executemany(
            "INSERT OR REPLACE INTO entity_edges(entity, item_kind, item_id, episode_id, weight) VALUES (?, 'raw', ?, '', 1.0)",
            [(f"raw_ent_{i}", ev_hub["id"]) for i in range(500)],
        )

    # Decisions: 3-hop chain (dec_v1 -> dec_v2 -> dec_v3) + 1 local_only decision + 14 shareable L1 links + 1 local_only L1 link
    links_in = [
        CuratedLinkIn(
            src_id=ev_hub["id"],
            dst_id=pid,
            relation="related",
            confidence=round(0.95 - idx * 0.02, 2),
            evidence=f"L1 link {idx} ref{idx}@example.com",
        )
        for idx, pid in enumerate(l1_peer_ids)
    ]
    links_in.append(
        CuratedLinkIn(
            src_id=ev_hub["id"],
            dst_id=ev_local["id"],
            relation="related",
            confidence=0.99,
            evidence="PRIVATE_L1_LINK_SECRET_DO_NOT_LEAK",
        )
    )
    batch = store.commit_curation_batch(
        CurationBatchIn(
            curator_agent="test-curator",
            decisions=[
                DecisionCurationIn(
                    project="proj-alpha",
                    topic="Engine persistence choice",
                    statement="v1: plain JSON storage.",
                    authority="observed",
                    confidence=0.6,
                    valid_at=base + 500,
                    evidence_ids=[ev_hub["id"]],
                )
            ],
            links=links_in,
        ),
        allow_local_only=True,
    )
    dec_v1_id = batch["committed"]["decisions"][0]
    dec_v2 = store.correct_decision(
        dec_v1_id,
        statement="v2: SQLite default journal.",
        evidence_ids=[ev_hub["id"]],
        authority="user_confirmed",
    )
    dec_v3 = store.correct_decision(
        dec_v2["id"],
        statement="v3: SQLite WAL mode for local-first storage; alert ops@example.com.",
        evidence_ids=[ev_hub["id"], ev_clip["id"]],
        authority="user_confirmed",
    )

    batch_priv = store.commit_curation_batch(
        CurationBatchIn(
            curator_agent="test-curator",
            decisions=[
                DecisionCurationIn(
                    project="proj-secret",
                    topic="Private local decision",
                    statement="LOCAL_ONLY_GRAPH_DEC_SECRET",
                    authority="user_confirmed",
                    evidence_ids=[ev_local["id"]],
                )
            ],
        ),
        allow_local_only=True,
    )
    dec_local_id = batch_priv["committed"]["decisions"][0]
    store.close()

    return {
        "ep_clean": ep_clean,
        "ep_mixed": ep_mixed,
        "ep_beta": ep_beta,
        "ep_local": ep_local,
        "ev_hub": ev_hub["id"],
        "ev_clip": ev_clip["id"],
        "ev_mixed_pub": ev_mixed_pub["id"],
        "ev_mixed_priv": ev_mixed_priv["id"],
        "ev_beta_blob": ev_beta_blob["id"],
        "ev_local": ev_local["id"],
        "l1_peer_ids": l1_peer_ids,
        "mem_alpha": mem_alpha["id"],
        "mem_proc": mem_proc["id"],
        "mem_mixed": mem_mixed["id"],
        "mem_entity_sib": mem_entity_sib["id"],
        "mem_local": mem_local["id"],
        "mem_needs_review": mem_needs_review["id"],
        "mem_decayed": mem_decayed["id"],
        "dec_v1": dec_v1_id,
        "dec_v2": dec_v2["id"],
        "dec_v3": dec_v3["id"],
        "dec_local": dec_local_id,
    }


def _assert_graph_invariants(payload: dict[str, Any]) -> None:
    nodes = payload["nodes"]
    edges = payload["edges"]
    node_ids = {n["id"] for n in nodes}
    assert len(node_ids) == len(nodes), "Duplicate node IDs found"

    inc_deg: dict[str, int] = {nid: 0 for nid in node_ids}
    for e in edges:
        assert e["src"] in node_ids, f"Dangling edge src {e['src']}"
        assert e["dst"] in node_ids, f"Dangling edge dst {e['dst']}"
        assert e["src"] != e["dst"], f"Self-loop edge on {e['src']}"
        inc_deg[e["src"]] += 1
        inc_deg[e["dst"]] += 1

    for n in nodes:
        assert n["degree"] == inc_deg[n["id"]], f"Degree mismatch for {n['id']}"

    stats = payload["stats"]
    assert stats["total_nodes"] == len(nodes)
    assert stats["total_edges"] == len(edges)


def test_flow_graph_columns_strong_edges_filters_and_determinism(tmp_path: Path) -> None:
    fx = _seed_graph_fixture(tmp_path)

    # Verify additive idx_decisions_superseded index exists in SQLite
    store = HubStore(tmp_path)
    with store._tx(False) as conn:
        idx_names = {
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
        }
    store.close()
    assert "idx_decisions_superseded" in idx_names

    client = TestClient(create_workbench_app(tmp_path))
    r1 = client.get("/api/memory/graph", params={"mode": "flow"})
    r2 = client.get("/api/memory/graph", params={"mode": "flow"})
    assert r1.status_code == 200
    g = r1.json()
    _assert_graph_invariants(g)

    # Determinism: identical node & edge ordering across calls
    assert [n["id"] for n in g["nodes"]] == [n["id"] for n in r2.json()["nodes"]]
    assert [e["id"] for e in g["edges"]] == [e["id"] for e in r2.json()["edges"]]

    assert g["mode"] == "flow"
    assert g["truncated"] is False

    node_by_id = {n["id"]: n for n in g["nodes"]}
    # Column contract: 0=episode, 1=raw, 2=memory|decision
    for n in g["nodes"]:
        if n["node_kind"] == "episode":
            assert n["column"] == 0
        elif n["node_kind"] == "raw":
            assert n["column"] == 1
        else:
            assert n["column"] == 2

    # Shared raw hub highlighted (ev_hub backs mem_alpha, dec_v1, dec_v2, dec_v3, mem_needs_review)
    assert node_by_id[fx["ev_hub"]]["meta"]["is_shared_hub"] is True
    assert node_by_id[fx["ev_hub"]]["meta"]["derived_count"] >= 4
    assert g["stats"]["shared_raw_hubs"] >= 1

    # Strong edges ON by default; weak edges (shared_entity, l1_link) OFF by default
    edge_kinds = {e["edge_kind"] for e in g["edges"]}
    assert {"in_episode", "grounded_by", "supersedes", "shared_evidence"}.issubset(edge_kinds)
    assert "shared_entity" not in edge_kinds
    assert "l1_link" not in edge_kinds

    # Supersession edges connect v1 -> v2 -> v3 when include_superseded=true (default)
    sup_pairs = {(e["src"], e["dst"]) for e in g["edges"] if e["edge_kind"] == "supersedes"}
    assert (fx["dec_v1"], fx["dec_v2"]) in sup_pairs
    assert (fx["dec_v2"], fx["dec_v3"]) in sup_pairs

    # include_superseded=false drops dec_v1 & dec_v2
    g_nosup = client.get("/api/memory/graph", params={"include_superseded": "false"}).json()
    nosup_ids = {n["id"] for n in g_nosup["nodes"]}
    assert fx["dec_v3"] in nosup_ids
    assert fx["dec_v1"] not in nosup_ids
    assert fx["dec_v2"] not in nosup_ids

    # include_dismissed=false hides decayed memory; include_dismissed=true reveals it
    assert fx["mem_decayed"] not in node_by_id
    g_dis = client.get("/api/memory/graph", params={"include_dismissed": "true"}).json()
    assert fx["mem_decayed"] in {n["id"] for n in g_dis["nodes"]}

    # Filters: kind=procedure, project=global, project=proj-beta, q
    g_proc = client.get("/api/memory/graph", params={"kind": "procedure"}).json()
    art_ids = [n["id"] for n in g_proc["nodes"] if n["node_kind"] in {"memory", "decision"}]
    assert art_ids == [fx["mem_proc"]]

    g_glob = client.get("/api/memory/graph", params={"project": "global"}).json()
    glob_arts = [n["id"] for n in g_glob["nodes"] if n["node_kind"] in {"memory", "decision"}]
    assert glob_arts == [fx["mem_proc"]]

    g_q = client.get("/api/memory/graph", params={"q": "barycenter"}).json()
    assert fx["mem_proc"] in {n["id"] for n in g_q["nodes"]}


def test_flow_graph_auto_truncation_and_max_nodes_hard_cap(tmp_path: Path) -> None:
    store = HubStore(tmp_path)
    base = now_ms() - 60_000
    ev_shared = _ingest_raw(
        store,
        source="ai_chat",
        source_id="trunc-hub",
        t_start=base,
        project="proj-scale",
        episode_id="ep_trunc_hub",
        title="Shared hub event",
        text="High-degree shared raw event.",
        tier="shareable",
    )
    top_hub_mems: list[str] = []
    for i in range(3):
        m = store.save_manual_memory(
            MemoryCurationIn(
                title=f"Hub Memory {i}",
                body=f"High-priority shared hub memory {i}",
                kind="preference",
                project="proj-scale",
                scope="project",
                evidence_ids=[ev_shared["id"]],
            )
        )
        top_hub_mems.append(m["id"])
    for i in range(72):
        ev = _ingest_raw(
            store,
            source="ai_chat",
            source_id=f"trunc-ev-{i}",
            t_start=base + 100 + i * 10,
            project="proj-scale",
            episode_id=f"ep_trunc_{i % 15}",
            title=f"Scale turn {i}",
            text=f"Scale evidence text {i}",
            tier="shareable",
        )
        store.save_manual_memory(
            MemoryCurationIn(
                title=f"Scale Memory {i}",
                body=f"Scale memory body {i}",
                kind="fact",
                project="proj-scale",
                scope="project",
                evidence_ids=[ev["id"]],
            )
        )
    store.close()

    client = TestClient(create_workbench_app(tmp_path))

    # Default max_nodes=80 triggers deterministic truncation and prioritizes shared hubs
    r_def = client.get("/api/memory/graph", params={"mode": "flow"})
    assert r_def.status_code == 200
    gd = r_def.json()
    _assert_graph_invariants(gd)
    assert gd["truncated"] is True
    assert len(gd["nodes"]) <= 80
    kept_ids = {n["id"] for n in gd["nodes"]}
    assert ev_shared["id"] in kept_ids
    assert all(mid in kept_ids for mid in top_hub_mems)

    # Server hard cap <= 120 safely clamps oversized max_nodes=500 (no 422 error)
    r_cap = client.get("/api/memory/graph", params={"mode": "flow", "max_nodes": 500})
    assert r_cap.status_code == 200
    gc = r_cap.json()
    _assert_graph_invariants(gc)
    assert gc["truncated"] is True
    assert len(gc["nodes"]) <= 120

    # Small explicit max_nodes=12 strictly obeyed
    r_small = client.get("/api/memory/graph", params={"mode": "flow", "max_nodes": 12})
    assert r_small.status_code == 200
    gs = r_small.json()
    _assert_graph_invariants(gs)
    assert gs["truncated"] is True
    assert len(gs["nodes"]) <= 12


def test_ego_graph_all_focus_kinds_memory_decision_raw_episode(tmp_path: Path) -> None:
    fx = _seed_graph_fixture(tmp_path)
    client = TestClient(create_workbench_app(tmp_path))

    # Missing focus_id -> 400; unknown focus_id -> 404
    assert client.get("/api/memory/graph", params={"mode": "ego"}).status_code == 400
    assert client.get("/api/memory/graph", params={"mode": "ego", "focus_id": "mem_nope"}).status_code == 404

    # 1. Ego focus on memory (mem_alpha)
    gm = client.get("/api/memory/graph", params={"mode": "ego", "focus_id": fx["mem_alpha"]}).json()
    _assert_graph_invariants(gm)
    assert gm["mode"] == "ego"
    assert gm["focus_id"] == fx["mem_alpha"]
    m_nodes = {n["id"]: n for n in gm["nodes"]}
    assert m_nodes[fx["mem_alpha"]]["is_focus"] is True
    assert m_nodes[fx["mem_alpha"]]["column"] == 2
    assert m_nodes[fx["ev_hub"]]["column"] == 1
    assert m_nodes[fx["ep_clean"]]["column"] == 0
    assert m_nodes[fx["dec_v3"]]["column"] == 3
    assert any(
        e["edge_kind"] == "shared_evidence" and e["src"] == fx["mem_alpha"] and e["dst"] == fx["dec_v3"]
        for e in gm["edges"]
    )
    # Entity-only sibling mem_entity_sib MUST NOT appear while include_entities=false
    assert fx["mem_entity_sib"] not in m_nodes

    # 2. Ego focus on decision (dec_v2) -> includes supersession chain v1 -> v2 -> v3
    gd = client.get("/api/memory/graph", params={"mode": "ego", "focus_id": fx["dec_v2"]}).json()
    _assert_graph_invariants(gd)
    d_nodes = {n["id"]: n for n in gd["nodes"]}
    assert d_nodes[fx["dec_v2"]]["is_focus"] is True
    assert d_nodes[fx["dec_v2"]]["column"] == 2
    assert d_nodes[fx["dec_v1"]]["column"] == 3
    assert d_nodes[fx["dec_v3"]]["column"] == 3
    sup_edges = {(e["src"], e["dst"]) for e in gd["edges"] if e["edge_kind"] == "supersedes"}
    assert (fx["dec_v1"], fx["dec_v2"]) in sup_edges
    assert (fx["dec_v2"], fx["dec_v3"]) in sup_edges

    # 3. Ego focus on raw event (ev_hub)
    gr = client.get("/api/memory/graph", params={"mode": "ego", "focus_id": fx["ev_hub"]}).json()
    _assert_graph_invariants(gr)
    r_nodes = {n["id"]: n for n in gr["nodes"]}
    assert r_nodes[fx["ev_hub"]]["is_focus"] is True
    assert r_nodes[fx["ev_hub"]]["column"] == 2
    assert r_nodes[fx["ep_clean"]]["column"] == 0
    assert r_nodes[fx["mem_alpha"]]["column"] == 3
    assert r_nodes[fx["dec_v3"]]["column"] == 3

    # 4. Ego focus on episode (ep_clean)
    ge = client.get("/api/memory/graph", params={"mode": "ego", "focus_id": fx["ep_clean"]}).json()
    _assert_graph_invariants(ge)
    e_nodes = {n["id"]: n for n in ge["nodes"]}
    assert e_nodes[fx["ep_clean"]]["is_focus"] is True
    assert e_nodes[fx["ep_clean"]]["column"] == 0
    assert e_nodes[fx["ev_hub"]]["column"] == 1
    assert e_nodes[fx["mem_alpha"]]["column"] == 2
    assert e_nodes[fx["dec_v3"]]["column"] == 2


def test_opt_in_semantic_edges_entities_strict_kind_guard_and_l1_links_cap(
    tmp_path: Path, monkeypatch
) -> None:
    fx = _seed_graph_fixture(tmp_path)

    sql_log: list[str] = []
    orig_tx = HubStore._tx

    @contextmanager
    def _traced_tx(self: HubStore, write: bool = False):
        with orig_tx(self, write=write) as conn:
            conn.set_trace_callback(sql_log.append)
            try:
                yield conn
            finally:
                conn.set_trace_callback(None)

    monkeypatch.setattr(HubStore, "_tx", _traced_tx)
    client = TestClient(create_workbench_app(tmp_path))

    # 1. Default (include_entities=false, include_l1_links=false): ZERO entity_edges or links queries!
    sql_log.clear()
    r_def = client.get("/api/memory/graph", params={"mode": "flow"})
    assert r_def.status_code == 200
    assert all("entity_edges" not in s.lower() for s in sql_log)
    assert all("from links" not in s.lower() for s in sql_log)

    # 2. include_entities=true in Flow & Ego: surfaces shared_entity & NEVER scans item_kind='raw'
    sql_log.clear()
    r_ent_flow = client.get(
        "/api/memory/graph",
        params={"mode": "flow", "privacy": "agent", "include_entities": "true"},
    )
    assert r_ent_flow.status_code == 200
    gf = r_ent_flow.json()
    _assert_graph_invariants(gf)
    ent_edges = [e for e in gf["edges"] if e["edge_kind"] == "shared_entity"]
    assert any(
        {e["src"], e["dst"]} == {fx["mem_alpha"], fx["mem_entity_sib"]} for e in ent_edges
    )
    # Local-only entity sibling MUST NOT appear under privacy=agent
    assert fx["mem_local"] not in {n["id"] for n in gf["nodes"]}
    ent_queries = [s for s in sql_log if "entity_edges" in s.lower()]
    assert ent_queries
    for qsql in ent_queries:
        assert "item_kind = 'raw'" not in qsql.lower()
        assert "item_kind = 'memory'" in qsql.lower() or "item_kind = 'decision'" in qsql.lower()

    sql_log.clear()
    r_ent_ego = client.get(
        "/api/memory/graph",
        params={
            "mode": "ego",
            "focus_id": fx["mem_alpha"],
            "privacy": "agent",
            "include_entities": "true",
        },
    )
    assert r_ent_ego.status_code == 200
    ge = r_ent_ego.json()
    _assert_graph_invariants(ge)
    assert fx["mem_entity_sib"] in {n["id"] for n in ge["nodes"]}
    assert fx["mem_local"] not in {n["id"] for n in ge["nodes"]}
    ego_ent_queries = [s for s in sql_log if "entity_edges" in s.lower()]
    assert ego_ent_queries
    for qsql in ego_ent_queries:
        assert "item_kind = 'raw'" not in qsql.lower()

    # 3. include_l1_links=true: capped strictly at <= 10 incident links (we seeded 14 shareable + 1 local_only!)
    r_l1 = client.get(
        "/api/memory/graph",
        params={
            "mode": "ego",
            "focus_id": fx["ev_hub"],
            "privacy": "agent",
            "include_l1_links": "true",
        },
    )
    assert r_l1.status_code == 200
    gl1 = r_l1.json()
    _assert_graph_invariants(gl1)
    l1_edges = [e for e in gl1["edges"] if e["edge_kind"] == "l1_link"]
    assert 1 <= len(l1_edges) <= 10
    assert fx["ev_local"] not in {n["id"] for n in gl1["nodes"]}
    assert "PRIVATE_L1_LINK_SECRET_DO_NOT_LEAK" not in r_l1.text


def test_graph_privacy_shareable_alias_local_only_404_and_redaction_parity(tmp_path: Path) -> None:
    fx = _seed_graph_fixture(tmp_path)
    client = TestClient(create_workbench_app(tmp_path))

    # 1. privacy=shareable alias matches privacy=agent identically
    r_agent = client.get("/api/memory/graph", params={"privacy": "agent"})
    r_share = client.get("/api/memory/graph", params={"privacy": "shareable"})
    assert r_agent.status_code == 200 and r_share.status_code == 200
    assert [n["id"] for n in r_agent.json()["nodes"]] == [n["id"] for n in r_share.json()["nodes"]]
    assert [e["id"] for e in r_agent.json()["edges"]] == [e["id"] for e in r_share.json()["edges"]]

    # Suppressed mixed local_only episode ID MUST NOT leak; ev_mixed_pub groups under synthetic src:voice!
    assert fx["ep_mixed"] not in r_agent.text
    assert fx["mem_local"] not in r_agent.text
    assert fx["mem_needs_review"] not in r_agent.text
    assert fx["dec_local"] not in r_agent.text
    assert "MIXED_LOCAL_EP_TITLE_SECRET" not in r_agent.text
    nodes_agent = {n["id"]: n for n in r_agent.json()["nodes"]}
    assert "src:voice" in nodes_agent
    assert nodes_agent["src:voice"]["meta"]["synthetic"] is True
    assert nodes_agent[fx["ev_mixed_pub"]]["meta"]["episode_id"] is None

    # 2. redact_preview=true (even when privacy=all + include_entities + include_l1_links)
    r_red = client.get(
        "/api/memory/graph",
        params={
            "mode": "flow",
            "privacy": "all",
            "redact_preview": "true",
            "include_entities": "true",
            "include_l1_links": "true",
        },
    )
    assert r_red.status_code == 200
    red_text = r_red.text
    for secret in (
        fx["ep_mixed"],
        "MIXED_EPISODE_PRIVATE_SECRET_DO_NOT_LEAK",
        "MIXED_LOCAL_EP_TITLE_SECRET",
        "LOCAL_ONLY_GRAPH_RAW_SECRET",
        "LOCAL_ONLY_GRAPH_MEM_SECRET",
        "LOCAL_ONLY_GRAPH_DEC_SECRET",
        "NEEDS_REVIEW_GRAPH_SECRET",
        "PRIVATE_L1_LINK_SECRET_DO_NOT_LEAK",
        "lead@example.com",
        "alpha@example.com",
        "ops@example.com",
        "tag.pii@example.com",
        "ent.pii@example.com",
        "url.owner@example.com",
        "192.168.12.34",
        "10.5.6.7",
        "ref0@example.com",
    ):
        assert secret not in red_text, f"Leaked {secret!r} under redact_preview=true"
    assert "[REDACTED:email]" in red_text
    assert "[REDACTED:private_ip]" in red_text

    # Search oracle guard: searching by redacted email returns empty graph
    r_oracle = client.get(
        "/api/memory/graph",
        params={"privacy": "agent", "redact_preview": "true", "q": "alpha@example.com"},
    )
    assert r_oracle.status_code == 200
    assert r_oracle.json()["nodes"] == []

    # 3. privacy=local_only + redact_preview=true -> empty Flow graph & 404 Ego
    r_lo_red = client.get("/api/memory/graph", params={"privacy": "local_only", "redact_preview": "true"})
    assert r_lo_red.status_code == 200
    assert r_lo_red.json()["nodes"] == []

    # 4. Ego 404 consistency when focus_id is hidden under active privacy
    for hidden_id in (
        fx["mem_local"],
        fx["mem_needs_review"],
        fx["dec_local"],
        fx["ev_local"],
        fx["ep_local"],
        fx["ep_mixed"],
    ):
        assert (
            client.get(
                "/api/memory/graph",
                params={"mode": "ego", "focus_id": hidden_id, "privacy": "agent"},
            ).status_code
            == 404
        )
        assert (
            client.get(
                "/api/memory/graph",
                params={"mode": "ego", "focus_id": hidden_id, "privacy": "shareable"},
            ).status_code
            == 404
        )
        assert (
            client.get(
                "/api/memory/graph",
                params={"mode": "ego", "focus_id": hidden_id, "privacy": "all", "redact_preview": "true"},
            ).status_code
            == 404
        )

    # Requesting shareable focus under privacy=local_only -> 404; local_only focus -> 200 (when not redact_preview)
    for pub_id in (fx["mem_alpha"], fx["dec_v3"], fx["ev_hub"], fx["ep_clean"]):
        assert (
            client.get(
                "/api/memory/graph",
                params={"mode": "ego", "focus_id": pub_id, "privacy": "local_only"},
            ).status_code
            == 404
        )
    for priv_id in (fx["mem_local"], fx["dec_local"], fx["ev_local"], fx["ep_local"]):
        assert (
            client.get(
                "/api/memory/graph",
                params={"mode": "ego", "focus_id": priv_id, "privacy": "local_only", "redact_preview": "true"},
            ).status_code
            == 404
        )
        r_ok = client.get(
            "/api/memory/graph",
            params={"mode": "ego", "focus_id": priv_id, "privacy": "local_only"},
        )
        assert r_ok.status_code == 200
        _assert_graph_invariants(r_ok.json())


def test_graph_security_middleware_and_performance_live_scale_latency(
    tmp_path: Path, monkeypatch
) -> None:
    fx = _seed_graph_fixture(tmp_path)

    # 1. Verify /api/memory/graph is NOT in _EXTENSION_ALLOWED_ENDPOINTS and rejects cross-origin/extensions
    assert all(not path.startswith("/api/memory") for _, path in _EXTENSION_ALLOWED_ENDPOINTS)

    # 2. Forbid BlobStore decompression and PluginManager probes
    def _forbid(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Forbidden blob read or plugin probe inside /api/memory/graph")

    monkeypatch.setattr(BlobStore, "get_text", _forbid, raising=False)
    monkeypatch.setattr(BlobStore, "read_text", _forbid, raising=False)
    monkeypatch.setattr(BlobStore, "read_bytes", _forbid, raising=False)
    monkeypatch.setattr(plugin_manager_mod.PluginManager, "source_label_map", _forbid)
    monkeypatch.setattr(plugin_manager_mod.PluginManager, "list_plugins", _forbid)

    client = TestClient(create_workbench_app(tmp_path))
    ext_origin = "chrome-extension://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    assert client.get("/api/memory/graph", headers={"Origin": ext_origin}).status_code == 403
    assert client.get("/api/memory/graph", headers={"Origin": "null"}).status_code == 403
    assert client.get("/api/memory/graph", headers={"Origin": "https://evil.example"}).status_code == 403
    assert client.get("/api/memory/graph", headers={"Host": "evil.example:8765"}).status_code == 403
    assert client.get("/api/memory/graph", headers={"Origin": "http://127.0.0.1:8765"}).status_code == 200

    # 3. Live-like latency check (< 20ms server query_ms) with 2,500 raw entity_edges decoys
    store = HubStore(tmp_path)
    with store._tx(True) as conn:
        conn.executemany(
            "INSERT OR REPLACE INTO entity_edges(entity, item_kind, item_id, episode_id, weight) VALUES (?, 'raw', ?, '', 1.0)",
            [(f"bulk_raw_ent_{i}", fx["ev_hub"]) for i in range(2_500)],
        )
    store.close()

    # Warm call + timed calls
    _ = client.get("/api/memory/graph", params={"mode": "flow"})
    # Collect cycles left by prior Workbench fixtures before starting the
    # timer, as in the atlas benchmark. GC stays enabled during both queries.
    gc.collect()
    t0 = time.perf_counter()
    r_flow = client.get(
        "/api/memory/graph",
        params={"mode": "flow", "privacy": "agent", "include_entities": "true", "include_l1_links": "true"},
    )
    flow_ms = (time.perf_counter() - t0) * 1000.0
    assert r_flow.status_code == 200
    assert r_flow.json()["stats"]["query_ms"] < 20.0
    assert flow_ms < 100.0

    r_ego = client.get(
        "/api/memory/graph",
        params={
            "mode": "ego",
            "focus_id": fx["mem_alpha"],
            "privacy": "agent",
            "include_entities": "true",
            "include_l1_links": "true",
        },
    )
    assert r_ego.status_code == 200
    assert r_ego.json()["stats"]["query_ms"] < 20.0


def test_flow_rechecks_consent_on_every_request(tmp_path: Path) -> None:
    store = HubStore(tmp_path)
    try:
        event = _ingest_raw(
            store, source_id="dynamic-visibility", t_start=now_ms() - 5000,
            title="Visible source", text="Current rule for the graph withdrawal example.",
        )
        memory = store.save_manual_memory(MemoryCurationIn(
            title="Current graph rule", body="Use the proposed review rule.",
            kind="preference", evidence_ids=[event["id"]],
        ))
        client = TestClient(create_workbench_app(tmp_path))
        uri = "/api/memory/graph?mode=flow&privacy=agent"
        for _ in range(2):
            visible = client.get(uri)
            assert visible.status_code == 200
            assert {event["id"], memory["id"]} <= {node["id"] for node in visible.json()["nodes"]}
        store.update_raw_privacy(event["id"], "local_only")
        after = client.get(uri)
        assert after.status_code == 200
        for marker in (event["id"], memory["id"], "Current graph rule", "Visible source"):
            assert marker not in after.text
        assert store.get_raw(event["id"])["privacy"]["tier"] == "local_only"
    finally:
        store.close()
