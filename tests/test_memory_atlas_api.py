"""Comprehensive unit & API tests for Memory Atlas & Deep Provenance endpoints (REC-149).

Covers:
  1. Unified `/api/memory/atlas` aggregation: `user_profile`, `project_profiles` (keyed by slug),
     `memories` (all kinds including `procedure` + lifecycle flags), `decisions` (including
     `superseded_by` / `supersedes`), `facets`, `summary`, and query filters.
  2. Forward deep provenance (`/api/memory/provenance/{target_id}?target_kind=memory|decision`):
     Episode-grouped raw evidence, bounded `±1` Q&A exchange windows (with session isolation),
     `shared_artifacts` (`shared_raw`, `shared_episode`, `both`), `evidence_limit` truncation,
     and multi-hop decision `supersession_chain`.
  3. Reverse provenance (`target_kind=raw`): parent episode, `±1` exchange turns, all derived
     memories & decisions via `idx_mem_ev_raw`/`idx_dec_ev_raw`, and bounded top L1 `links`.
  4. Strict `privacy=agent` & `redact_preview=true` enforcement across BOTH endpoints:
     zero `local_only` or `needs_review` leaks across items, evidence, exchange windows,
     shared artifacts, supersession chains, L1 links, and profiles; outbound PII redaction;
     zero search-oracle leakage.
  5. Security middleware verification: `/api/memory/*` is NOT in `_EXTENSION_ALLOWED_ENDPOINTS`
     and rejects extension origins, `Origin: null`, external origins, and DNS rebinding hosts.
  6. Performance & architecture guardrails: constant O(1) SQL query count (zero N+1),
     zero `entity_edges` scans, zero L0.5 blob decompression, zero collector/plugin probes,
     and 100% platform neutrality.
"""

from __future__ import annotations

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
    DynamicFocusItem,
    EventLinkInput,
    MemoryCurationIn,
    Privacy,
    ProjectProfileIn,
    Provenance,
    RawEventIn,
    StatusPointerIn,
    UserProfileIn,
    now_ms,
)
from context_hub.store import HubStore


def _ingest_turn(
    store: HubStore,
    *,
    source: str = "ai_chat",
    kind: str = "chat_turn",
    source_id: str,
    t_start: int,
    actor: str = "self",
    role: str = "user",
    project: str | None = "proj-alpha",
    episode_id: str | None = None,
    session_id: str | None = None,
    title: str = "Turn",
    text: str = "Sample body",
    tier: str = "shareable",
    links: list[EventLinkInput] | None = None,
) -> dict[str, Any]:
    ctx: dict[str, Any] = {}
    if session_id:
        ctx["session_id"] = session_id
        ctx["session_name"] = f"Session {session_id}"
        ctx["provider"] = "codex"
    if role:
        ctx["role"] = role
    return store.ingest_event(
        RawEventIn(
            source=source,
            kind=kind,
            t_start=t_start,
            t_end=t_start + 500,
            actor=actor,
            project=project,
            episode_id=episode_id,
            content={"title": title, "text": text},
            context=ctx,
            links=links or [],
            provenance=Provenance(connector=f"test-{source}", source_id=source_id),
            privacy=Privacy(tier=tier),  # type: ignore[arg-type]
        )
    )["event"]


def _seed_rich_atlas_fixture(tmp_path: Path) -> dict[str, Any]:
    """Build a realistic multi-channel, multi-project, overlapping-evidence HubStore."""
    store = HubStore(tmp_path)
    base = now_ms() - 3_600_000

    # Episode 1: AI chat Q&A session (3 turns in sess-1 + interleaved turn in sess-2 + 1 local_only turn)
    ep1 = "ep_atlas_chat_01"
    ev_q_prev = _ingest_turn(
        store,
        source="ai_chat",
        source_id="chat-t0",
        t_start=base + 1_000,
        actor="assistant",
        role="assistant",
        project="proj-alpha",
        episode_id=ep1,
        session_id="sess-1",
        title="Naming options",
        text="Should we use option A or option B for the local engine? Reach owner@example.com if unsure.",
        tier="shareable",
    )
    ev_other_sess = _ingest_turn(
        store,
        source="ai_chat",
        source_id="chat-other-sess",
        t_start=base + 1_500,
        actor="self",
        role="user",
        project="proj-alpha",
        episode_id=ep1,
        session_id="sess-2",
        title="Unrelated session",
        text="This turn belongs to sess-2 and must not bleed into sess-1 exchange windows.",
        tier="shareable",
    )
    ev_q_cited = _ingest_turn(
        store,
        source="ai_chat",
        source_id="chat-t1",
        t_start=base + 2_000,
        actor="self",
        role="user",
        project="proj-alpha",
        episode_id=ep1,
        session_id="sess-1",
        title="Engine decision reply",
        text="Go with local-first SQLite WAL and send summaries to dev.alerts@example.com on 192.168.50.11.",
        tier="shareable",
    )
    ev_q_next = _ingest_turn(
        store,
        source="ai_chat",
        source_id="chat-t2",
        t_start=base + 3_000,
        actor="assistant",
        role="assistant",
        project="proj-alpha",
        episode_id=ep1,
        session_id="sess-1",
        title="Confirmation",
        text="Locked in SQLite WAL local-first storage with zero external sync by default.",
        tier="shareable",
    )
    # A local_only turn right after ev_q_next in the same session to test exchange-window privacy stripping
    ev_q_private_next = _ingest_turn(
        store,
        source="ai_chat",
        source_id="chat-t3-priv",
        t_start=base + 4_000,
        actor="self",
        role="user",
        project="proj-alpha",
        episode_id=ep1,
        session_id="sess-1",
        title="Private secret follow-up",
        text="TOP_SECRET_LOCAL_ONLY_TURN_DO_NOT_LEAK",
        tier="local_only",
    )
    # Another shareable event in ep1 (for shared-episode detection without shared raw_id)
    ev_ep1_extra = _ingest_turn(
        store,
        source="clipboard",
        kind="clip",
        source_id="clip-ep1",
        t_start=base + 5_000,
        actor="self",
        role="",
        project="proj-alpha",
        episode_id=ep1,
        title="Checklist clip",
        text="Always run lint and pytest before committing any backend change.",
        tier="shareable",
    )

    # Episode 2: Voice + Notes + Blob-backed long note
    ep2 = "ep_atlas_voice_02"
    ev_voice = _ingest_turn(
        store,
        source="voice",
        kind="transcript",
        source_id="voice-1",
        t_start=base + 20_000,
        actor="self",
        role="",
        project="proj-beta",
        episode_id=ep2,
        title="Architecture voice memo",
        text="Keep the client UI calm with generous whitespace and tonal layering.",
        tier="shareable",
    )
    long_body = "BLOB_HEAD_MARKER_" + ("A" * 20_000) + "_BLOB_TAIL_MARKER"
    ev_blob = _ingest_turn(
        store,
        source="notes.obsidian",
        kind="note",
        source_id="note-blob-1",
        t_start=base + 21_000,
        actor="self",
        role="",
        project="proj-beta",
        episode_id=ep2,
        title="Long design spec",
        text=long_body,
        tier="shareable",
    )

    # Episode 3: Strictly local_only evidence for privacy leak checks
    ep3 = "ep_atlas_private_03"
    ev_local = _ingest_turn(
        store,
        source="notes.manual",
        kind="note",
        source_id="priv-note-1",
        t_start=base + 30_000,
        actor="self",
        role="",
        project="proj-secret",
        episode_id=ep3,
        title="Private vault recovery note",
        text="LOCAL_ONLY_SECRET_BODY_9911",
        tier="local_only",
    )

    # User Profile + Project Profiles (including synthetic PII to test redact_preview)
    store.upsert_user_profile(
        UserProfileIn(
            profile_key="self",
            static_traits=[
                "Prefers local-first deterministic verification",
                "Alert contact: profile.owner@example.com",
            ],
            dynamic_focus=[
                DynamicFocusItem(
                    text="Ship Memory Atlas Phase 1 on 10.20.30.40",
                    project="proj-alpha",
                    expires_at=now_ms() + 7 * 86_400_000,
                ),
                DynamicFocusItem(
                    text="Expired focus item from last month",
                    project="proj-beta",
                    expires_at=now_ms() - 86_400_000,
                ),
            ],
            evidence_ids=[ev_q_cited["id"], ev_local["id"]],
        )
    )
    store.upsert_project_profile(
        ProjectProfileIn(
            project="proj-alpha",
            display_name="Project Alpha",
            summary="Core local-first engine maintained by alpha.lead@example.com.",
            repos=["org/proj-alpha"],
            domains=["alpha.example.org"],
            status_pointers=[
                StatusPointerIn(label="CI Status", how_to_check="Check 192.168.1.99 runner logs")
            ],
            tech_notes=["SQLite WAL mode enabled"],
            evidence_ids=[ev_q_cited["id"], ev_local["id"]],
        )
    )
    store.upsert_project_profile(
        ProjectProfileIn(
            project="proj-beta",
            display_name="Project Beta",
            summary="Calm editorial reader workspace.",
            repos=["org/proj-beta"],
            domains=[],
            evidence_ids=[ev_voice["id"]],
        )
    )

    # Memories: preference (shared raw), procedure (global), fact (shared episode only),
    # local_only memory, needs_review memory, decayed memory, expired memory, deleted memory.
    mem_pref = store.save_manual_memory(
        MemoryCurationIn(
            title="Local-first storage preference",
            body="Prefer SQLite WAL local-first storage; alert dev.alerts@example.com on migration.",
            kind="preference",
            project="proj-alpha",
            scope="project",
            tags=["storage", "sqlite"],
            evidence_ids=[ev_q_cited["id"], ev_q_next["id"]],
        )
    )
    mem_proc = store.save_manual_memory(
        MemoryCurationIn(
            title="Pre-commit verification procedure",
            body="Always run ruff lint and pytest before committing changes.",
            kind="procedure",
            project=None,
            scope="global",
            tags=["ci", "sop"],
            evidence_ids=[ev_ep1_extra["id"]],
        )
    )
    mem_beta = store.save_manual_memory(
        MemoryCurationIn(
            title="Calm UI aesthetic",
            body="Use generous whitespace and subtle tonal layering without heavy borders.",
            kind="fact",
            project="proj-beta",
            scope="project",
            tags=["design"],
            evidence_ids=[ev_voice["id"], ev_blob["id"]],
        )
    )
    mem_local = store.save_manual_memory(
        MemoryCurationIn(
            title="Private recovery secret",
            body="LOCAL_ONLY_MEMORY_SECRET_XYZ",
            kind="fact",
            project="proj-secret",
            scope="project",
            evidence_ids=[ev_local["id"]],
        ),
        allow_local_only=True,
    )
    # A local_only memory sharing ev_q_cited so we verify shared_artifacts NEVER leaks local_only siblings!
    mem_local_shared = store.save_manual_memory(
        MemoryCurationIn(
            title="Private side note on alpha",
            body="LOCAL_ONLY_SHARED_SIBLING_SECRET",
            kind="manual",
            project="proj-alpha",
            scope="project",
            evidence_ids=[ev_q_cited["id"], ev_local["id"]],
        ),
        allow_local_only=True,
    )
    mem_needs_review = store.save_manual_memory(
        MemoryCurationIn(
            title="Unverified candidate memory",
            body="NEEDS_REVIEW_CANDIDATE_BODY",
            kind="fact",
            project="proj-alpha",
            scope="project",
            evidence_ids=[ev_q_cited["id"]],
        )
    )
    mem_decayed = store.save_manual_memory(
        MemoryCurationIn(
            title="Old decayed note",
            body="Rarely used historical note.",
            kind="fact",
            project="proj-alpha",
            scope="project",
            evidence_ids=[ev_q_next["id"]],
        )
    )
    mem_expired = store.save_manual_memory(
        MemoryCurationIn(
            title="Expired sprint reminder",
            body="Temporary sprint task.",
            kind="commitment",
            project="proj-alpha",
            scope="ephemeral",
            expires_at=now_ms() - 60_000,
            evidence_ids=[ev_q_next["id"]],
        )
    )

    # Set lifecycle flags cleanly in SQLite (usage_count, manual_edited, procedural, needs_review, decayed)
    with store._tx(True) as conn:
        conn.execute(
            "UPDATE memories SET usage_count=7, last_used_at=?, manual_edited=1 WHERE id=?",
            (now_ms() - 5_000, mem_pref["id"]),
        )
        conn.execute(
            "UPDATE memories SET procedural=1, procedural_promoted_at=?, usage_count=12 WHERE id=?",
            (now_ms() - 10_000, mem_proc["id"]),
        )
        conn.execute(
            "UPDATE memories SET needs_review=1 WHERE id=?",
            (mem_needs_review["id"],),
        )
        conn.execute(
            "UPDATE memories SET decayed=1, decay_reason='unused_30d', decayed_at=? WHERE id=?",
            (now_ms() - 2_000, mem_decayed["id"]),
        )

    # Decisions: 3-hop supersession chain (dec_v1 -> dec_v2 -> dec_v3) + 1 local_only decision + 1 L1 link
    batch1 = store.commit_curation_batch(
        CurationBatchIn(
            curator_agent="test-curator",
            decisions=[
                DecisionCurationIn(
                    project="proj-alpha",
                    topic="Storage backend choice",
                    statement="Initial draft: store events in plain JSON files.",
                    authority="observed",
                    confidence=0.7,
                    valid_at=base + 1_000,
                    evidence_ids=[ev_q_cited["id"]],
                )
            ],
            links=[
                CuratedLinkIn(
                    src_id=ev_q_cited["id"],
                    dst_id=ev_voice["id"],
                    relation="related",
                    confidence=0.92,
                    evidence="Shared design principle with contact peer@example.com",
                ),
                CuratedLinkIn(
                    src_id=ev_q_cited["id"],
                    dst_id=ev_local["id"],
                    relation="related",
                    confidence=0.99,
                    evidence="PRIVATE_LINK_EVIDENCE_DO_NOT_LEAK",
                ),
            ],
        ),
        allow_local_only=True,
    )
    dec_v1_id = batch1["committed"]["decisions"][0]
    dec_v2 = store.correct_decision(
        dec_v1_id,
        statement="Updated: use SQLite with default journal mode.",
        evidence_ids=[ev_q_cited["id"]],
        authority="user_confirmed",
    )
    dec_v3 = store.correct_decision(
        dec_v2["id"],
        statement="Final: use SQLite WAL mode for local-first storage; alert ops@example.com.",
        evidence_ids=[ev_q_cited["id"], ev_q_next["id"]],
        authority="user_confirmed",
    )

    # Local-only decision
    batch_priv = store.commit_curation_batch(
        CurationBatchIn(
            curator_agent="test-curator",
            decisions=[
                DecisionCurationIn(
                    project="proj-secret",
                    topic="Private local decision",
                    statement="LOCAL_ONLY_DECISION_STATEMENT_SECRET",
                    authority="user_confirmed",
                    evidence_ids=[ev_local["id"]],
                )
            ],
        ),
        allow_local_only=True,
    )
    dec_local_id = batch_priv["committed"]["decisions"][0]

    # Mark ep1 curated with a meaningful title/summary
    with store._tx(True) as conn:
        conn.execute(
            "UPDATE episodes SET title=?, summary=?, status='curated' WHERE id=?",
            (
                "Storage Engine Architecture Chat",
                "Evaluated local-first storage with owner@example.com.",
                ep1,
            ),
        )
        conn.execute(
            "UPDATE episodes SET title=?, summary=?, status='curated' WHERE id=?",
            ("UI Design Memo", "Discussed calm visual hierarchy.", ep2),
        )
        # Ensure ep1 privacy_tier reflects shareable for non-private test checks unless downgraded
        # (Ingesting ev_q_private_next downgraded ep1 to local_only automatically! Let's keep ep1
        # tested both ways: wait — ep1 actually HAS ev_q_private_next in it, so ep1.privacy_tier is
        # 'local_only' right now! Let's also create a clean shareable ep4 or verify safe ep1 handling.)

    # Create a purely shareable episode (ep4) for clean Q&A exchange window + episode metadata checks
    ep4 = "ep_atlas_clean_qa_04"
    ev_c0 = _ingest_turn(
        store,
        source="ai_chat",
        source_id="clean-t0",
        t_start=base + 40_000,
        actor="assistant",
        role="assistant",
        project="proj-beta",
        episode_id=ep4,
        session_id="sess-clean",
        title="Typography question",
        text="Should headings stay light weight with 1.62 body line-height? Contact ui@example.com.",
        tier="shareable",
    )
    ev_c1 = _ingest_turn(
        store,
        source="ai_chat",
        source_id="clean-t1",
        t_start=base + 41_000,
        actor="self",
        role="user",
        project="proj-beta",
        episode_id=ep4,
        session_id="sess-clean",
        title="Typography confirmation",
        text="Yes, keep headings calm and body at 14px/1.62.",
        tier="shareable",
    )
    ev_c2 = _ingest_turn(
        store,
        source="ai_chat",
        source_id="clean-t2",
        t_start=base + 42_000,
        actor="assistant",
        role="assistant",
        project="proj-beta",
        episode_id=ep4,
        session_id="sess-clean",
        title="Typography ack",
        text="Recorded calm 14px/1.62 typography token spec.",
        tier="shareable",
    )
    with store._tx(True) as conn:
        conn.execute(
            "UPDATE episodes SET title=?, summary=?, status='curated' WHERE id=?",
            ("Typography Spec Discussion", "Aligned typography rhythm with ui@example.com.", ep4),
        )
    mem_typo = store.save_manual_memory(
        MemoryCurationIn(
            title="Calm typography rhythm",
            body="Use 14px/1.62 body line-height with quiet weight contrast.",
            kind="preference",
            project="proj-beta",
            scope="project",
            evidence_ids=[ev_c1["id"]],
        )
    )

    store.close()
    return {
        "hub_dir": tmp_path,
        "ep1": ep1,
        "ep2": ep2,
        "ep3": ep3,
        "ep4": ep4,
        "ev_q_prev": ev_q_prev["id"],
        "ev_other_sess": ev_other_sess["id"],
        "ev_q_cited": ev_q_cited["id"],
        "ev_q_next": ev_q_next["id"],
        "ev_q_private_next": ev_q_private_next["id"],
        "ev_ep1_extra": ev_ep1_extra["id"],
        "ev_voice": ev_voice["id"],
        "ev_blob": ev_blob["id"],
        "ev_local": ev_local["id"],
        "ev_c0": ev_c0["id"],
        "ev_c1": ev_c1["id"],
        "ev_c2": ev_c2["id"],
        "mem_pref": mem_pref["id"],
        "mem_proc": mem_proc["id"],
        "mem_beta": mem_beta["id"],
        "mem_local": mem_local["id"],
        "mem_local_shared": mem_local_shared["id"],
        "mem_needs_review": mem_needs_review["id"],
        "mem_decayed": mem_decayed["id"],
        "mem_expired": mem_expired["id"],
        "mem_typo": mem_typo["id"],
        "dec_v1": dec_v1_id,
        "dec_v2": dec_v2["id"],
        "dec_v3": dec_v3["id"],
        "dec_local": dec_local_id,
    }


def test_atlas_aggregation_profiles_procedures_lifecycle_and_filters(tmp_path: Path) -> None:
    fx = _seed_rich_atlas_fixture(tmp_path)
    client = TestClient(create_workbench_app(tmp_path))

    r = client.get("/api/memory/atlas")
    assert r.status_code == 200
    data = r.json()

    # 1. User Profile + Project Profiles (keyed by slug)
    up = data["user_profile"]
    assert up is not None
    assert len(up["static_traits"]) == 2
    # Default include_inactive=False filters expired dynamic focus item
    assert len(up["dynamic_focus"]) == 1
    assert "Memory Atlas Phase 1" in up["dynamic_focus"][0]["text"]

    pps = data["project_profiles"]
    assert set(pps.keys()) == {"proj-alpha", "proj-beta"}
    assert pps["proj-alpha"]["display_name"] == "Project Alpha"
    assert pps["proj-alpha"]["repos"] == ["org/proj-alpha"]

    # 2. Memories (incl. procedure + lifecycle flags + shared_evidence_count + episode_ids)
    mems = {m["id"]: m for m in data["memories"]}
    assert fx["mem_pref"] in mems
    assert fx["mem_proc"] in mems
    assert fx["mem_beta"] in mems
    assert fx["mem_local"] in mems
    assert fx["mem_needs_review"] in mems
    assert fx["mem_typo"] in mems
    # Inactive memories excluded by default
    assert fx["mem_decayed"] not in mems
    assert fx["mem_expired"] not in mems

    pref = mems[fx["mem_pref"]]
    assert pref["kind"] == "preference"
    assert pref["usage_count"] == 7
    assert pref["manual_edited"] is True
    assert pref["evidence_count"] == 2
    assert pref["evidence_sources"] == ["ai_chat"]
    assert pref["shared_evidence_count"] >= 1  # shared with dec_v3, mem_local_shared, mem_needs_review
    assert fx["ep1"] in pref["episode_ids"]

    proc = mems[fx["mem_proc"]]
    assert proc["kind"] == "procedure"
    assert proc["kind_label"] == "常驻原则"
    assert proc["procedural"] is True
    assert proc["usage_count"] == 12
    assert proc["project"] is None
    assert proc["evidence_sources"] == ["clipboard"]
    assert proc["shared_artifact_count"] >= 1  # shares ep1 with mem_pref/dec_v3

    # 3. Decisions (active by default, includes superseded_by & supersedes)
    decs = {d["id"]: d for d in data["decisions"]}
    assert fx["dec_v3"] in decs
    assert fx["dec_local"] in decs
    assert fx["dec_v1"] not in decs
    assert fx["dec_v2"] not in decs
    assert decs[fx["dec_v3"]]["superseded_by"] is None
    assert fx["dec_v2"] in decs[fx["dec_v3"]]["supersedes"]
    assert decs[fx["dec_v3"]]["shared_evidence_count"] >= 1

    # 4. include_inactive=true reveals decayed, expired, and superseded artifacts + expired focus
    r_all = client.get("/api/memory/atlas", params={"include_inactive": "true"})
    assert r_all.status_code == 200
    all_data = r_all.json()
    all_mems = {m["id"]: m for m in all_data["memories"]}
    all_decs = {d["id"]: d for d in all_data["decisions"]}
    assert all_mems[fx["mem_decayed"]]["decayed"] is True
    assert all_mems[fx["mem_decayed"]]["status"] == "decayed"
    assert all_mems[fx["mem_expired"]]["expired"] is True
    assert all_mems[fx["mem_expired"]]["expires_at"] is not None
    assert all_decs[fx["dec_v1"]]["superseded_by"] == fx["dec_v2"]
    assert all_decs[fx["dec_v2"]]["superseded_by"] == fx["dec_v3"]
    assert len(all_data["user_profile"]["dynamic_focus"]) == 2

    # 5. Facets & Filters (project, kind=procedure, kind=decision, source, q, limit)
    facets = data["facets"]
    assert facets["by_kind"]["procedure"] == 1
    assert facets["by_kind"]["decision"] == 2
    assert facets["by_source"]["voice"] >= 1
    assert facets["by_privacy"]["local_only"] >= 3
    assert data["summary"]["total_artifacts"] == len(data["memories"]) + len(data["decisions"])

    r_proc = client.get("/api/memory/atlas", params={"kind": "procedure"})
    assert [m["id"] for m in r_proc.json()["memories"]] == [fx["mem_proc"]]
    assert r_proc.json()["decisions"] == []

    r_voice = client.get("/api/memory/atlas", params={"source": "voice"})
    assert [m["id"] for m in r_voice.json()["memories"]] == [fx["mem_beta"]]

    r_proj = client.get("/api/memory/atlas", params={"project": "proj-beta"})
    assert all(m["project"] == "proj-beta" for m in r_proj.json()["memories"])
    assert set(r_proj.json()["project_profiles"].keys()) == {"proj-beta"}

    r_global = client.get("/api/memory/atlas", params={"project": "global"})
    assert [m["id"] for m in r_global.json()["memories"]] == [fx["mem_proc"]]

    r_q = client.get("/api/memory/atlas", params={"q": "typography rhythm"})
    assert [m["id"] for m in r_q.json()["memories"]] == [fx["mem_typo"]]

    r_lim = client.get("/api/memory/atlas", params={"limit": 2})
    assert r_lim.json()["summary"]["total_artifacts"] == 2
    assert r_lim.json()["summary"]["truncated"] is True


def test_provenance_forward_exchange_windows_shared_artifacts_and_supersession(tmp_path: Path) -> None:
    fx = _seed_rich_atlas_fixture(tmp_path)
    client = TestClient(create_workbench_app(tmp_path))

    # 1. Clean Q&A ±1 exchange window on mem_typo
    r_typo = client.get(
        f"/api/memory/provenance/{fx['mem_typo']}",
        params={"target_kind": "memory", "context_window": 1},
    )
    assert r_typo.status_code == 200
    pt = r_typo.json()
    assert pt["target"]["id"] == fx["mem_typo"]
    assert len(pt["evidence_groups"]) == 1
    grp = pt["evidence_groups"][0]
    assert grp["episode_id"] == fx["ep4"]
    assert grp["title"] == "Typography Spec Discussion"
    assert grp["primary_source"] == "ai_chat"
    assert len(grp["events"]) == 1
    win = grp["events"][0]["exchange_window"]
    assert [t["role"] for t in win] == ["prev_context", "cited", "next_context"]
    assert [t["raw_id"] for t in win] == [fx["ev_c0"], fx["ev_c1"], fx["ev_c2"]]

    # context_window=0 omits exchange_window turns
    r_w0 = client.get(
        f"/api/memory/provenance/{fx['mem_typo']}",
        params={"target_kind": "memory", "context_window": 0},
    )
    assert r_w0.json()["evidence_groups"][0]["events"][0]["exchange_window"] == []

    # 2. Session isolation + shared_raw + shared_episode detection on mem_pref
    r_pref = client.get(
        f"/api/memory/provenance/{fx['mem_pref']}",
        params={"target_kind": "memory", "context_window": 1},
    )
    assert r_pref.status_code == 200
    pp = r_pref.json()
    ev_by_id = {e["raw_id"]: e for g in pp["evidence_groups"] for e in g["events"]}
    # Session isolation: sess-2 turn MUST NOT appear in sess-1's ±1 window for ev_q_cited!
    cited_win_ids = [t["raw_id"] for t in ev_by_id[fx["ev_q_cited"]]["exchange_window"]]
    assert fx["ev_other_sess"] not in cited_win_ids
    assert cited_win_ids == [fx["ev_q_prev"], fx["ev_q_cited"], fx["ev_q_next"]]

    shared_by_id = {(s["artifact_type"], s["id"]): s for s in pp["shared_artifacts"]}
    # dec_v3 shares both exact raw_ids AND ep1
    assert ("decision", fx["dec_v3"]) in shared_by_id
    assert shared_by_id[("decision", fx["dec_v3"])]["match_type"] == "both"
    assert fx["ev_q_cited"] in shared_by_id[("decision", fx["dec_v3"])]["shared_raw_ids"]
    # mem_proc shares ep1 (via ev_ep1_extra) without sharing exact raw_ids
    assert ("memory", fx["mem_proc"]) in shared_by_id
    assert shared_by_id[("memory", fx["mem_proc"])]["match_type"] == "shared_episode"
    assert fx["ep1"] in shared_by_id[("memory", fx["mem_proc"])]["shared_episode_ids"]

    # evidence_limit truncation
    r_lim = client.get(
        f"/api/memory/provenance/{fx['mem_pref']}",
        params={"target_kind": "memory", "evidence_limit": 1},
    )
    assert r_lim.status_code == 200
    assert r_lim.json()["evidence_total"] == 2
    assert r_lim.json()["evidence_returned"] == 1
    assert r_lim.json()["evidence_truncated"] is True

    # 3. Decision 3-hop supersession chain (v1 -> v2 -> v3)
    r_dec = client.get(
        f"/api/memory/provenance/{fx['dec_v2']}",
        params={"target_kind": "decision"},
    )
    assert r_dec.status_code == 200
    pd = r_dec.json()
    chain = pd["supersession_chain"]
    assert [c["id"] for c in chain] == [fx["dec_v1"], fx["dec_v2"], fx["dec_v3"]]
    assert [c["relation"] for c in chain] == ["predecessor", "current", "successor"]
    assert chain[1]["is_current"] is True


def test_provenance_reverse_raw_target(tmp_path: Path) -> None:
    fx = _seed_rich_atlas_fixture(tmp_path)
    client = TestClient(create_workbench_app(tmp_path))

    r = client.get(
        f"/api/memory/provenance/{fx['ev_q_cited']}",
        params={"target_kind": "raw", "context_window": 1},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["target_kind"] == "raw"
    assert body["target"]["raw_id"] == fx["ev_q_cited"]
    assert body["episode"] is not None
    assert body["episode"]["episode_id"] == fx["ep1"]
    assert [t["raw_id"] for t in body["exchange_window"]] == [
        fx["ev_q_prev"],
        fx["ev_q_cited"],
        fx["ev_q_next"],
    ]

    derived_mem_ids = {m["id"] for m in body["derived_memories"]}
    derived_dec_ids = {d["id"] for d in body["derived_decisions"]}
    assert fx["mem_pref"] in derived_mem_ids
    assert fx["mem_local_shared"] in derived_mem_ids
    assert fx["dec_v3"] in derived_dec_ids
    assert body["derived_count"] == len(body["derived_memories"]) + len(body["derived_decisions"])

    # Bounded L1 links returned (including both shareable and local_only peers in owner privacy=all)
    peer_ids = {lnk["peer_raw_id"] for lnk in body["l1_links"]}
    assert fx["ev_voice"] in peer_ids
    assert fx["ev_local"] in peer_ids


def test_strict_privacy_agent_and_redact_preview_zero_leaks(tmp_path: Path) -> None:
    fx = _seed_rich_atlas_fixture(tmp_path)
    client = TestClient(create_workbench_app(tmp_path))

    # 1. /api/memory/atlas with privacy=agent: ZERO local_only and ZERO needs_review
    r_agent = client.get("/api/memory/atlas", params={"privacy": "agent", "include_inactive": "true"})
    assert r_agent.status_code == 200
    d_agent = r_agent.json()
    mem_ids = {m["id"] for m in d_agent["memories"]}
    dec_ids = {d["id"] for d in d_agent["decisions"]}
    assert fx["mem_local"] not in mem_ids
    assert fx["mem_local_shared"] not in mem_ids
    assert fx["mem_needs_review"] not in mem_ids
    assert fx["dec_local"] not in dec_ids
    assert all(m["privacy_tier"] != "local_only" and not m["needs_review"] for m in d_agent["memories"])
    assert all(d["privacy_tier"] != "local_only" for d in d_agent["decisions"])
    assert "local_only" not in d_agent["facets"]["by_privacy"]
    # The text cannot be partitioned by citation. Mixed profiles are withheld in full.
    assert d_agent["user_profile"] is None
    assert "proj-alpha" not in d_agent["project_profiles"]
    assert "proj-beta" in d_agent["project_profiles"]
    assert fx["ev_local"] not in r_agent.text

    # 2. /api/memory/atlas with redact_preview=true (even if privacy=all!): zero local_only + PII redacted
    r_red = client.get("/api/memory/atlas", params={"privacy": "all", "redact_preview": "true"})
    assert r_red.status_code == 200
    raw_json = r_red.text
    for forbidden in (
        "LOCAL_ONLY_SECRET_BODY_9911",
        "LOCAL_ONLY_MEMORY_SECRET_XYZ",
        "LOCAL_ONLY_SHARED_SIBLING_SECRET",
        "LOCAL_ONLY_DECISION_STATEMENT_SECRET",
        "NEEDS_REVIEW_CANDIDATE_BODY",
        "dev.alerts@example.com",
        "ops@example.com",
        "profile.owner@example.com",
        "alpha.lead@example.com",
        "10.20.30.40",
        "192.168.1.99",
    ):
        assert forbidden not in raw_json, f"Leaked forbidden string {forbidden!r} under redact_preview=true"
    assert "[REDACTED:email]" in raw_json
    assert "[REDACTED:private_ip]" in raw_json

    # Search oracle guard: searching by redacted email under redact_preview=true returns 0 matches!
    r_oracle = client.get(
        "/api/memory/atlas",
        params={"privacy": "agent", "redact_preview": "true", "q": "dev.alerts@example.com"},
    )
    assert r_oracle.status_code == 200
    assert r_oracle.json()["memories"] == []
    assert r_oracle.json()["decisions"] == []

    # privacy=local_only + redact_preview=false returns ONLY local_only items; + redact_preview=true returns 0
    r_lo = client.get("/api/memory/atlas", params={"privacy": "local_only"})
    assert r_lo.status_code == 200
    assert len(r_lo.json()["memories"]) >= 2
    assert all(m["privacy_tier"] == "local_only" for m in r_lo.json()["memories"])
    assert all(d["privacy_tier"] == "local_only" for d in r_lo.json()["decisions"])

    r_lo_red = client.get("/api/memory/atlas", params={"privacy": "local_only", "redact_preview": "true"})
    assert r_lo_red.status_code == 200
    assert r_lo_red.json()["memories"] == []
    assert r_lo_red.json()["decisions"] == []

    # 3. /api/memory/provenance/{target_id}: 404 on local_only or needs_review under agent/redact_preview
    for target_id, t_kind in (
        (fx["mem_local"], "memory"),
        (fx["mem_needs_review"], "memory"),
        (fx["dec_local"], "decision"),
        (fx["ev_local"], "raw"),
    ):
        assert (
            client.get(
                f"/api/memory/provenance/{target_id}",
                params={"target_kind": t_kind, "privacy": "agent"},
            ).status_code
            == 404
        )
        assert (
            client.get(
                f"/api/memory/provenance/{target_id}",
                params={"target_kind": t_kind, "privacy": "all", "redact_preview": "true"},
            ).status_code
            == 404
        )

    # 4. Forward provenance under redact_preview=true strips local_only next_context turn,
    #    local_only shared sibling, local_only episode summary, and redacts PII in snippets/turns!
    r_p_red = client.get(
        f"/api/memory/provenance/{fx['mem_pref']}",
        params={"target_kind": "memory", "privacy": "agent", "redact_preview": "true", "context_window": 2},
    )
    assert r_p_red.status_code == 200
    p_text = r_p_red.text
    for secret in (
        "TOP_SECRET_LOCAL_ONLY_TURN_DO_NOT_LEAK",
        "LOCAL_ONLY_SHARED_SIBLING_SECRET",
        "NEEDS_REVIEW_CANDIDATE_BODY",
        "dev.alerts@example.com",
        "owner@example.com",
        "ops@example.com",
        "192.168.50.11",
    ):
        assert secret not in p_text, f"Provenance leaked {secret!r} under agent+redact_preview"
    assert "[REDACTED:email]" in p_text
    assert "[REDACTED:private_ip]" in p_text

    # 5. Reverse provenance under agent+redact_preview strips local_only derived items & local_only L1 links
    r_raw_red = client.get(
        f"/api/memory/provenance/{fx['ev_q_cited']}",
        params={"target_kind": "raw", "privacy": "agent", "redact_preview": "true"},
    )
    assert r_raw_red.status_code == 200
    raw_p = r_raw_red.json()
    assert fx["mem_local_shared"] not in {m["id"] for m in raw_p["derived_memories"]}
    assert fx["mem_needs_review"] not in {m["id"] for m in raw_p["derived_memories"]}
    assert fx["ev_local"] not in {lnk["peer_raw_id"] for lnk in raw_p["l1_links"]}
    assert "PRIVATE_LINK_EVIDENCE_DO_NOT_LEAK" not in r_raw_red.text
    assert "peer@example.com" not in r_raw_red.text
    assert "[REDACTED:email]" in r_raw_red.text


def test_security_middleware_rejects_extension_and_cross_origin_on_memory_atlas(tmp_path: Path) -> None:
    fx = _seed_rich_atlas_fixture(tmp_path)
    client = TestClient(create_workbench_app(tmp_path))

    # Verify /api/memory/* is NOT in _EXTENSION_ALLOWED_ENDPOINTS
    assert all(not path.startswith("/api/memory") for _, path in _EXTENSION_ALLOWED_ENDPOINTS)

    endpoints = (
        "/api/memory/atlas",
        f"/api/memory/provenance/{fx['mem_pref']}",
    )
    ext_origin = "chrome-extension://aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    moz_origin = "moz-extension://12345678-1234-1234-1234-1234567890ab"

    for ep in endpoints:
        assert client.get(ep, headers={"Origin": ext_origin}).status_code == 403
        assert client.get(ep, headers={"Origin": moz_origin}).status_code == 403
        assert client.get(ep, headers={"Origin": "null"}).status_code == 403
        assert client.get(ep, headers={"Origin": "https://evil.example"}).status_code == 403
        assert client.get(ep, headers={"Host": "evil.example:8765"}).status_code == 403
        assert client.get(ep, headers={"Origin": "http://127.0.0.1:8765"}).status_code == 200

    # Static route ordering check: /api/memory/atlas never shadowed, unknown provenance returns 404
    assert client.get("/api/memory/provenance/atlas").status_code == 404


def test_performance_guardrails_no_n_plus_1_no_entity_edges_no_blobs_no_plugin_probes(
    tmp_path: Path, monkeypatch
) -> None:
    fx = _seed_rich_atlas_fixture(tmp_path)

    # 1. Fail loudly if BlobStore reads from disk or PluginManager is ever instantiated
    def _forbid_blob_read(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("L0.5 BlobStore decompression is forbidden inside /api/memory/*")

    def _forbid_plugin_probe(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Plugin/collector probes are forbidden inside /api/memory/*")

    monkeypatch.setattr(BlobStore, "get_text", _forbid_blob_read, raising=False)
    monkeypatch.setattr(BlobStore, "read_text", _forbid_blob_read, raising=False)
    monkeypatch.setattr(BlobStore, "read_bytes", _forbid_blob_read, raising=False)
    monkeypatch.setattr(plugin_manager_mod.PluginManager, "source_label_map", _forbid_plugin_probe)
    monkeypatch.setattr(plugin_manager_mod.PluginManager, "list_plugins", _forbid_plugin_probe)

    # 2. Trace every SQL statement executed through HubStore._tx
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

    app = create_workbench_app(tmp_path)
    client = TestClient(app)

    def _run_and_count(path: str, params: dict[str, Any] | None = None) -> tuple[int, list[str]]:
        sql_log.clear()
        resp = client.get(path, params=params or {})
        assert resp.status_code == 200
        selects = [s for s in sql_log if s.lstrip().upper().startswith("SELECT")]
        return len(selects), list(selects)

    n_small, stmts_small = _run_and_count("/api/memory/atlas")
    # Also exercise provenance on blob-backed memory & raw event
    _, stmts_prov = _run_and_count(f"/api/memory/provenance/{fx['mem_beta']}", {"target_kind": "memory"})
    _, stmts_raw = _run_and_count(f"/api/memory/provenance/{fx['ev_blob']}", {"target_kind": "raw"})

    for stmts in (stmts_small, stmts_prov, stmts_raw):
        for sql in stmts:
            assert "entity_edges" not in sql.lower(), f"Forbidden entity_edges scan detected: {sql}"

    # 3. Scale memories by +35 items and verify SQL SELECT count stays strictly constant (ZERO N+1!)
    monkeypatch.setattr(HubStore, "_tx", orig_tx)
    store = HubStore(tmp_path)
    base_ts = now_ms() - 10_000
    for i in range(35):
        ev = _ingest_turn(
            store,
            source="ai_chat",
            source_id=f"scale-ev-{i}",
            t_start=base_ts + i * 100,
            project=f"proj-scale-{i % 4}",
            episode_id=f"ep_scale_{i % 5}",
            title=f"Scale turn {i}",
            text=f"Scalable memory evidence item {i}",
            tier="shareable",
        )
        store.save_manual_memory(
            MemoryCurationIn(
                title=f"Scaled memory {i}",
                body=f"Scaled memory body {i}",
                kind="fact",
                project=f"proj-scale-{i % 4}",
                scope="project",
                evidence_ids=[ev["id"]],
            )
        )
    store.close()

    monkeypatch.setattr(HubStore, "_tx", _traced_tx)
    n_large, stmts_large = _run_and_count("/api/memory/atlas")
    assert n_large == n_small, (
        f"Expected constant O(1) SQL queries on /api/memory/atlas, got {n_small} -> {n_large}"
    )
    assert all("entity_edges" not in s.lower() for s in stmts_large)

    # Even when a kind spans multiple pages, fetch payloads only for returned IDs.
    for kind, table in (("memory", "memories"), ("decision", "decisions")):
        page = {"kind": kind, "limit": 1, "offset": 0, "privacy": "agent"}
        _, statements = _run_and_count("/api/memory/atlas", page)
        reads = [
            " ".join(sql.lower().split())
            for sql in statements
            if f" from {table} " in " ".join(sql.lower().split())
        ]
        bodies = [sql for sql in reads if sql.startswith("select * ")]
        assert len(bodies) == 1 and " where id in (" in bodies[0]
        assert "," not in bodies[0].split(" in (", 1)[1]
        # Voice consent considers the cited transcript inside a predicate. The
        # paged query must never project text or touch a parent payload there.
        metadata = [sql for sql in reads if sql not in bodies]
        assert metadata
        for sql in metadata:
            projection, _, predicate = sql.partition(f" from {table} ")
            assert not any(field in projection for field in ("*", "body", "statement", "event_json"))
            non_voice = predicate.replace(
                "rm_voice_allowed(premise.event_json,premise.body_text,premise.privacy_tier)", ""
            )
            assert not any(field in non_voice for field in ("body", "statement", "event_json"))
        _, empty_page = _run_and_count("/api/memory/atlas", {**page, "offset": 1_000})
        assert not any(f"select * from {table} " in sql.lower() for sql in empty_page)

    # 4. Also assert blob-backed raw event exposes has_blob=True & truncated=True without reading blobs
    prov_beta_resp = client.get(
        f"/api/memory/provenance/{fx['mem_beta']}",
        params={"target_kind": "memory"},
    )
    assert prov_beta_resp.status_code == 200
    beta_evs = {
        e["raw_id"]: e
        for g in prov_beta_resp.json()["evidence_groups"]
        for e in g["events"]
    }
    assert beta_evs[fx["ev_blob"]]["has_blob"] is True
    assert beta_evs[fx["ev_blob"]]["truncated"] is True


def test_empty_hub_and_adjudication_feedback_redaction(tmp_path: Path) -> None:
    empty_dir = tmp_path / "empty_hub"
    HubStore(empty_dir)
    empty_client = TestClient(create_workbench_app(empty_dir))

    r_empty = empty_client.get("/api/memory/atlas")
    assert r_empty.status_code == 200
    eb = r_empty.json()
    assert eb["user_profile"] is None
    assert eb["project_profiles"] == {}
    assert eb["memories"] == []
    assert eb["decisions"] == []
    assert eb["facets"] == {"by_project": {}, "by_kind": {}, "by_source": {}, "by_privacy": {}}
    assert eb["summary"]["total_artifacts"] == 0
    assert empty_client.get("/api/memory/provenance/mem_missing").status_code == 404

    # Verify feedback notes from human_adjudications.jsonl surface and redact cleanly
    fx_dir = tmp_path / "fb_hub"
    fx = _seed_rich_atlas_fixture(fx_dir)
    client = TestClient(create_workbench_app(fx_dir))
    r_fb = client.post(
        "/api/timeline/memory/feedback",
        json={
            "artifact_type": "memory",
            "target_id": fx["mem_pref"],
            "verdict": "accurate",
            "note": "Verified by reviewer@example.com",
            "apply_action": True,
        },
    )
    assert r_fb.status_code == 200

    p_owner = client.get(f"/api/memory/provenance/{fx['mem_pref']}", params={"target_kind": "memory"}).json()
    assert p_owner["target"]["feedback"]["verdict"] == "accurate"
    assert "reviewer@example.com" in p_owner["target"]["feedback"]["note"]

    p_red = client.get(
        f"/api/memory/provenance/{fx['mem_pref']}",
        params={"target_kind": "memory", "privacy": "agent", "redact_preview": "true"},
    ).json()
    assert "reviewer@example.com" not in p_red["target"]["feedback"]["note"]
    assert "[REDACTED:email]" in p_red["target"]["feedback"]["note"]


def test_review_hardening_redaction_local_only_and_episode_masking(tmp_path: Path) -> None:
    """Targeted regression tests for review items:
    1. Redaction of memory tags, session_name, locator, and url under redact_preview=true.
    2. Consistent 404 on /api/memory/provenance/{id}?privacy=local_only for non-local_only or redact_preview=true.
    3. Zero leakage of suppressed local_only episode IDs under privacy=agent / redact_preview=true.
    """
    fx = _seed_rich_atlas_fixture(tmp_path)
    store = HubStore(tmp_path)
    ev_meta = store.ingest_event(
        RawEventIn(
            source="ai_chat",
            kind="chat_turn",
            t_start=now_ms() - 5_000,
            t_end=now_ms() - 4_500,
            actor="self",
            project="proj-meta",
            episode_id="ep_meta_shareable",
            content={
                "title": "Clean metadata title",
                "text": "Clean metadata body without inline PII.",
                "url": "https://docs.example.org/view?owner=url.leak@example.com&host=10.8.7.6",
            },
            context={
                "session_id": "sess-meta",
                "session_name": "Sync with sess.owner@example.com",
                "role": "user",
            },
            provenance=Provenance(
                connector="test-ai",
                source_id="meta-ev-1",
                locator="file:///srv/192.168.42.10/export.json",
            ),
            privacy=Privacy(tier="shareable"),
        )
    )["event"]
    mem_meta = store.save_manual_memory(
        MemoryCurationIn(
            title="Clean title",
            body="Clean body",
            kind="fact",
            project="proj-meta",
            scope="project",
            tags=["clean-tag", "tag.secret@example.com"],
            evidence_ids=[ev_meta["id"]],
        )
    )
    store.close()

    client = TestClient(create_workbench_app(tmp_path))

    # 1. Tags, session_name, locator, and url are redacted under redact_preview=true
    r_atlas_red = client.get(
        "/api/memory/atlas",
        params={"privacy": "agent", "redact_preview": "true", "project": "proj-meta"},
    )
    assert r_atlas_red.status_code == 200
    m_meta = next(m for m in r_atlas_red.json()["memories"] if m["id"] == mem_meta["id"])
    assert "tag.secret@example.com" not in r_atlas_red.text
    assert "[REDACTED:email]" in m_meta["tags"]
    assert m_meta["redacted"] is True

    # Search oracle guard on redacted tag
    r_tag_oracle = client.get(
        "/api/memory/atlas",
        params={"privacy": "agent", "redact_preview": "true", "q": "tag.secret@example.com"},
    )
    assert r_tag_oracle.status_code == 200
    assert r_tag_oracle.json()["memories"] == []

    # Forward provenance redacts session_name, locator, url & tags and sets redacted=True
    r_prov_meta = client.get(
        f"/api/memory/provenance/{mem_meta['id']}",
        params={"target_kind": "memory", "privacy": "agent", "redact_preview": "true"},
    )
    assert r_prov_meta.status_code == 200
    for leaked in ("tag.secret@example.com", "sess.owner@example.com", "192.168.42.10", "url.leak@example.com", "10.8.7.6"):
        assert leaked not in r_prov_meta.text
    ev_out = r_prov_meta.json()["evidence_groups"][0]["events"][0]
    assert "[REDACTED:email]" in (ev_out["session_name"] or "")
    assert "[REDACTED:private_ip]" in (ev_out["locator"] or "")
    assert "[REDACTED:email]" in (ev_out["url"] or "")
    assert "[REDACTED:private_ip]" in (ev_out["url"] or "")
    assert ev_out["redacted"] is True

    # Reverse provenance (target_kind=raw) also redacts session_name, locator, url & sets redacted=True
    r_raw_meta = client.get(
        f"/api/memory/provenance/{ev_meta['id']}",
        params={"target_kind": "raw", "privacy": "agent", "redact_preview": "true"},
    )
    assert r_raw_meta.status_code == 200
    for leaked in ("sess.owner@example.com", "192.168.42.10", "url.leak@example.com", "10.8.7.6"):
        assert leaked not in r_raw_meta.text
    raw_target = r_raw_meta.json()["target"]
    assert "[REDACTED:email]" in (raw_target["session_name"] or "")
    assert "[REDACTED:private_ip]" in (raw_target["locator"] or "")
    assert "[REDACTED:email]" in (raw_target["url"] or "")
    assert raw_target["redacted"] is True

    # 2. Consistent 404 for privacy=local_only on non-local_only targets OR combined with redact_preview=true
    for tid, tkind in (
        (fx["mem_pref"], "memory"),
        (fx["dec_v3"], "decision"),
        (fx["ev_q_cited"], "raw"),
    ):
        assert (
            client.get(
                f"/api/memory/provenance/{tid}",
                params={"target_kind": tkind, "privacy": "local_only"},
            ).status_code
            == 404
        )
    for tid, tkind in (
        (fx["mem_local"], "memory"),
        (fx["dec_local"], "decision"),
        (fx["ev_local"], "raw"),
    ):
        assert (
            client.get(
                f"/api/memory/provenance/{tid}",
                params={"target_kind": tkind, "privacy": "local_only", "redact_preview": "true"},
            ).status_code
            == 404
        )
        assert (
            client.get(
                f"/api/memory/provenance/{tid}",
                params={"target_kind": tkind, "privacy": "local_only", "redact_preview": "false"},
            ).status_code
            == 200
        )

    # 3. Suppressed local_only episode ID (ep1) MUST NOT leak under privacy=agent / redact_preview=true
    r_atlas_agent = client.get("/api/memory/atlas", params={"privacy": "agent"})
    assert r_atlas_agent.status_code == 200
    assert fx["ep1"] not in r_atlas_agent.text
    m_typo = next(m for m in r_atlas_agent.json()["memories"] if m["id"] == fx["mem_typo"])
    assert fx["ep4"] in m_typo["episode_ids"]

    r_prov_agent = client.get(
        f"/api/memory/provenance/{fx['mem_pref']}",
        params={"target_kind": "memory", "privacy": "agent"},
    )
    assert r_prov_agent.status_code == 200
    assert fx["ep1"] not in r_prov_agent.text
    pa = r_prov_agent.json()
    assert pa["target"]["episode_ids"] == []
    assert all(g["episode_id"] is None for g in pa["evidence_groups"])
    assert all(e["episode_id"] is None for g in pa["evidence_groups"] for e in g["events"])
    assert all(fx["ep1"] not in s["shared_episode_ids"] for s in pa["shared_artifacts"])
    # mem_proc only shared suppressed ep1, so it must not leak as a shared-episode sibling under Agent privacy
    assert fx["mem_proc"] not in {s["id"] for s in pa["shared_artifacts"]}

    r_raw_agent = client.get(
        f"/api/memory/provenance/{fx['ev_q_cited']}",
        params={"target_kind": "raw", "privacy": "agent"},
    )
    assert r_raw_agent.status_code == 200
    assert fx["ep1"] not in r_raw_agent.text
    assert r_raw_agent.json()["episode"] is None
    assert r_raw_agent.json()["target"]["episode_id"] is None


def test_atlas_pages_keep_stable_order_and_facets_for_agent_and_owner(tmp_path: Path) -> None:
    fx = _seed_rich_atlas_fixture(tmp_path)
    with TestClient(create_workbench_app(tmp_path)) as client:
        for privacy in ("agent", "all"):
            params = {"privacy": privacy, "include_inactive": "true"}
            whole = client.get("/api/memory/atlas", params=params).json()
            expected = sorted(
                whole["memories"] + whole["decisions"],
                key=lambda item: (not item["active"], -item["updated_at"], item["id"]),
            )
            assert len(expected) >= 3
            walked = []
            for i in range(len(expected) + 1):
                response = client.get(
                    "/api/memory/atlas", params={**params, "limit": 1, "offset": i}
                )
                assert response.status_code == 200
                if privacy == "agent":
                    assert all(fx[k] not in response.text for k in ("ev_local", "mem_needs_review"))
                data = response.json()
                assert data["facets"] == whole["facets"]
                assert data["pagination"]["total"] == len(expected)
                assert data["pagination"]["has_more"] == (i + 1 < len(expected))
                walked.extend(item["id"] for item in data["memories"] + data["decisions"])
            assert walked == [item["id"] for item in expected]
