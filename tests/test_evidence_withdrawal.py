"""One revoked premise must not survive inside a combined summary."""

import pytest

from context_hub.models import now_ms
from context_hub.store import HubStore, HubStoreError

MARK = "FjordBeaconLot"
KEEP = "GraniteTrail"
EP = "ep_report-v1.0"
EV = "ev_first"
OTHER = "ev_second"
PROJECT = "delta-lab"


def raw(store, key, title, episode=EP, *, source="ai_chat", project=PROJECT):
    return store.ingest_event(
        dict(
            id=key, source=source, kind="note", project=project, actor="self",
            t_start=now_ms(), episode_id=episode,
            content={"title": title, "text": f"Inspect {title} on the next visit."},
            privacy={"tier": "shareable"},
            provenance={"connector": "fixture", "source_id": key},
        ),
        write_l0=False, sync_md=False,
    )["event"]["id"]


def episode_data(eid, ids):
    return dict(episode_id=eid, title=MARK, summary=f"Summary {MARK}", overview=f"Overview {MARK}",
                project=PROJECT, entities=[MARK], evidence_ids=ids)


def curate(store, *, sync=True, source="ai_chat"):
    ids = [raw(store, EV, MARK, source=source), raw(store, OTHER, KEEP)]
    batch = dict(
        curator_agent="local-test",
        episodes=[episode_data(EP, ids)],
        decisions=[dict(project=PROJECT, topic="itinerary", statement=f"Visit {MARK}", evidence_ids=ids)],
        memories=[dict(title="Site instruction", body=f"Remember {MARK}", project=PROJECT,
                       kind="fact", evidence_ids=ids)],
    )
    return store.commit_curation_batch(batch, sync_md=sync)["committed"]


def generated(store):
    return "\n".join(p.read_text() for p in store.markdown.root.rglob("*.md") if not p.is_symlink())


def agent_view(store):
    out = [
        store.get_context_pack(query=MARK, project=PROJECT, agent=True, record_usage=False),
        store.get_project_state(PROJECT, agent=True, include_history=True),
        store.list_decisions(agent=True),
        store.list_episodes(agent=True),
        store.list_memories(agent=True),
        store.search_context(MARK, project=PROJECT, agent=True),
    ]
    # Only ignore the literal input echoed by the two query endpoints.
    for answer in (out[0], out[-1]):
        assert answer.pop("query") == MARK
    return str(out)


@pytest.fixture
def hub(tmp_path):
    db = HubStore(tmp_path)
    try:
        yield db
    finally:
        db.close()


def test_partial_delete_reopens_summary_without_losing_the_other_turn(hub):
    curate(hub, sync=False)
    initial = hub.get_episode(EP, agent=True)
    assert MARK in str(initial)
    result = hub.delete_raw(EV)
    current = hub.get_episode(EP, agent=True)
    assert MARK not in str(current)
    assert current["event_ids"] == [OTHER] and KEEP in str(current)
    assert current["status"] == "pending_curation"
    assert not current["summary"] and not current["overview"] and not current["entities"]
    assert current["revision"] > initial["revision"]
    assert result["memories_flagged"] == result["decisions_retracted"] == 1
    assert MARK not in agent_view(hub)


def test_last_delete_cannot_leave_a_ghost_episode_or_export(hub, tmp_path):
    curate(hub)
    result = hub.delete_raw_batch([EV, OTHER, EV])
    assert result["deleted"] == 2
    with pytest.raises(HubStoreError):
        hub.get_episode(EP, agent=True)
    assert MARK not in agent_view(hub)
    assert MARK not in generated(hub)
    bundle = tmp_path / "portable"
    hub.export_static_memory_bundle(bundle)
    assert not any(MARK in f.read_text() for f in bundle.rglob("*.md"))
    assert hub.delete_raw_batch([OTHER, EV])["deleted"] == 0


def test_other_episode_using_the_same_citation_is_withdrawn_too(hub):
    curate(hub, sync=False)
    alt = "ep_curated_elsewhere"
    third = raw(hub, "ev_third", KEEP, alt)
    hub.commit_curation_batch(dict(
        curator_agent="local-test", episodes=[episode_data(alt, [third, EV])],
    ), sync_md=False)
    assert MARK in str(hub.get_episode(alt, agent=True))
    assert hub.delete_raw_batch([EV])["episodes_touched"] == 2
    assert MARK not in str(hub.get_episode(alt, agent=True))
    assert hub.get_episode(alt, agent=True)["event_ids"] == [third]


def test_deleting_one_premise_and_regranting_another_cannot_republish_the_rule(hub):
    curate(hub, sync=False)
    assert MARK in str(hub.list_decisions(agent=True))
    hub.delete_raw(EV)
    for tier in ("local_only", "shareable"):
        hub.update_raw_privacy(OTHER, tier)
    assert not hub.list_decisions(agent=True)
    owner = hub.list_decisions(agent=False)[0]
    assert owner["status"] == "retracted" and owner["privacy_tier"] == "local_only"
    assert MARK not in agent_view(hub)
    with hub._tx(False) as conn:
        mem = conn.execute("SELECT * FROM memories").fetchone()
        assert mem["needs_review"] and mem["privacy_tier"] == "local_only"


def test_revoke_does_not_leave_search_rows_or_nearby_vectors(hub):
    curate(hub, sync=False)
    peer = EP.replace("_", "X")
    with hub._tx(True) as conn:
        for eid in (EP, peer):
            for kind, item in (("episode", eid), ("episode_chunk", eid + "::s0")):
                conn.execute("INSERT INTO semantic_vectors VALUES(?,?,?,?,?,?,?)",
                             (kind, item, "demo", 1, "fixture", b"1234", 10))
    hub.delete_raw(EV)
    with hub._tx(False) as conn:
        assert {r[0] for r in conn.execute("SELECT item_id FROM semantic_vectors")} == {peer, peer + "::s0"}
        assert not conn.execute("SELECT 1 FROM raw_fts_rowids WHERE raw_id=?", (EV,)).fetchone()
        assert not conn.execute("SELECT 1 FROM decisions_fts").fetchone()
        assert not any(MARK.lower() in r[0].lower() for r in conn.execute("SELECT tokens FROM episodes_fts"))


@pytest.mark.parametrize("mode", ["one", "batch", "private"])
def test_withdrawal_refreshes_existing_markdown_after_commit(hub, mode):
    curate(hub)
    previous = hub.markdown.root / hub.get_episode(EP)["markdown_path"]
    assert MARK in previous.read_text()
    assert MARK in generated(hub)
    if mode == "one":
        hub.delete_raw(EV)
    elif mode == "batch":
        hub.delete_raw_batch([EV])
    else:
        hub.update_raw_privacy(EV, "local_only")
    assert not previous.exists()
    assert MARK not in generated(hub)
    assert MARK not in agent_view(hub)
    assert KEEP in str(hub.get_raw(OTHER, agent=True))


def test_no_artifact_updates_or_tombstones_if_batch_rolls_back(hub):
    curate(hub)
    before = generated(hub)
    with pytest.raises(RuntimeError, match="rollback"), hub.batch_write():
        hub.delete_raw(EV)
        assert MARK in generated(hub)
        raise RuntimeError("rollback")
    assert generated(hub) == before
    assert MARK in str(hub.get_episode(EP, agent=True))
    assert not any(EV in p.read_text() for p in (hub.data_dir / "raw").rglob("*.jsonl"))


def test_corrupt_episode_pointer_never_deletes_an_unrelated_note(hub, tmp_path):
    curate(hub, sync=False)
    outside = tmp_path / "owner.md"
    outside.write_text("Private owner text")
    with hub._tx(True) as conn:
        conn.execute("UPDATE episodes SET markdown_path=? WHERE id=?", ("../owner.md", EP))
    hub.update_raw_privacy(EV, "local_only")
    hub.sync_markdown_for_episode(EP)
    assert outside.is_file() and outside.read_text() == "Private owner text"


def test_generated_path_rollover_removes_only_its_own_file(hub):
    curate(hub)
    before = hub.markdown.root / hub.get_episode(EP)["markdown_path"]
    new = episode_data(EP, [EV, OTHER])
    new["title"] = KEEP
    hub.commit_curation_batch(dict(curator_agent="fixture", episodes=[new]))
    assert not before.exists()
    assert (hub.markdown.root / hub.get_episode(EP)["markdown_path"]).is_file()
    sibling = before.parent / "my-notes.md"
    sibling.write_text("# Unrelated")
    hub.delete_raw(EV)
    assert sibling.read_text() == "# Unrelated"


@pytest.mark.parametrize("failed", ["log", "markdown"])
def test_unfinished_work_is_replayed_only_from_writable_store(hub, monkeypatch, failed):
    curate(hub)
    root = hub.data_dir
    with monkeypatch.context() as scoped:
        def full(*args, **kwargs):
            raise OSError("test filesystem full")

        if failed == "log":
            scoped.setattr(hub.raw_log, "record_tombstone", full)
        else:
            scoped.setattr(hub, "sync_markdown_for_episode", full)
        with pytest.raises(OSError, match="filesystem full"):
            hub.delete_raw(EV)
    with hub._tx(False) as conn:
        assert conn.execute("SELECT COUNT(*) FROM withdrawal_jobs").fetchone()[0] > 0
    ro = HubStore(root, read_only=True)
    assert MARK not in agent_view(ro)
    with ro._tx(False) as conn:
        assert conn.execute("SELECT COUNT(*) FROM withdrawal_jobs").fetchone()[0] > 0
    ro.close()
    db = HubStore(root)
    try:
        assert db.raw_log.deleted_ids() == {EV}
        assert len(db.raw_log.tombstones_path.read_text().splitlines()) == 1
        assert MARK not in generated(db)
        assert MARK not in agent_view(db)
        with db._tx(False) as conn:
            assert conn.execute("SELECT COUNT(*) FROM withdrawal_jobs").fetchone()[0] == 0
    finally:
        db.close()


def test_manual_episode_cannot_be_reshared_by_an_unrelated_grant_or_split(hub):
    curate(hub)
    with hub._tx(True) as conn:
        conn.execute("UPDATE episodes SET status='manual' WHERE id=?", (EP,))
    hub.delete_raw(EV)
    hub.update_raw_privacy(OTHER, "local_only")
    hub.update_raw_privacy(OTHER, "shareable")
    hub.split_privacy_tainted_episodes()
    assert MARK in str(hub.get_episode(EP))
    assert MARK not in agent_view(hub)
    assert MARK not in generated(hub)


def test_batch_can_deliberately_skip_tombstones(hub):
    curate(hub)
    hub.delete_raw_batch([EV], record_tombstones=False)
    assert not hub.raw_log.deleted_ids()
    assert MARK not in generated(hub)


def test_ordinary_privacy_changes_keep_owner_notes_outside_generated_views(hub):
    curate(hub)
    own = hub.markdown.root / "MEMORY.md"
    own.write_text("# Independent owner note")
    other = hub.markdown.root / "memories/manual.md"
    other.write_text("# Local notebook")
    hub.update_raw_privacy(EV, "local_only")
    assert own.read_text() == "# Independent owner note"
    assert other.read_text() == "# Local notebook"
    assert MARK not in generated(hub)



@pytest.mark.parametrize("source", ["ai_chat", "notes.obsidian", "calendar.local"])
def test_correction_of_non_voice_source_also_withdraws_superseded_claims(hub, source):
    curate(hub, source=source)
    assert MARK in agent_view(hub)
    hub.upsert_project_profile(dict(project=PROJECT, summary=MARK, evidence_ids=[EV], updated_by="curator"))
    raw(hub, EV, "RevisedVisitLocation", source=source)
    assert MARK not in agent_view(hub)
    assert MARK not in generated(hub)
    assert hub.get_project_profile(PROJECT, agent=True) is None
    assert hub.get_project_profile(PROJECT)["needs_review"] is True
    assert "RevisedVisitLocation" in str(hub.get_raw(EV, agent=True))
    assert OTHER in hub.get_episode(EP, agent=True)["event_ids"]


def test_cross_episode_citation_is_not_a_second_independent_observation(hub):
    from context_hub.evidence_visibility import curation_rows

    curate(hub, sync=False)
    second = "ep_citation"
    third = raw(hub, "ev_third", KEEP, second)
    hub.commit_curation_batch(dict(
        curator_agent="local-test", episodes=[episode_data(second, [third, EV])],
    ), sync_md=False)
    assert set(hub.get_episode(second)["event_ids"]) == {EV, third}
    with hub._tx(False) as conn:
        assert {r["id"] for r in curation_rows(conn, second)} == {third}
        assert {r["id"] for r in curation_rows(conn, EP)} == {EV, OTHER}
    hub.delete_raw(EV)
    assert MARK not in str(hub.get_episode(second, agent=True))
