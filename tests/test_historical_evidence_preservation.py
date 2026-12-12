"""A historical rebuild must not destroy a better existing summary or change private sources."""

import pytest

from context_hub.dream_backfill import run_historical_dream_backfill
from context_hub.store import HubStore


@pytest.fixture
def hub(tmp_path):
    st = HubStore(tmp_path / "shadow")
    try:
        yield st
    finally:
        st.close()


def add(hub, key, episode, source="ai_chat", private=False):
    return hub.ingest_event(
        dict(
            source=source,
            kind="transcript_segment" if source == "voice" else "message",
            t_start=1777000000000 + 1000 * key,
            actor="self",
            episode_id=episode,
            context={"session_id": "s"},
            content={
                "title": "Early discussion",
                "text": f"Version {key} of the amber product release.",
            },
            privacy={"tier": "local_only" if private else "shareable", "locked": True},
            provenance={"connector": "test", "source_id": str(key)},
        )
    )["event"]["id"]


def snapshot(hub, table, key):
    assert table in {"episodes", "raw_events"}
    with hub._tx(False) as c:
        return dict(c.execute(f"SELECT * FROM {table} WHERE id=?", (key,)).fetchone())


@pytest.mark.parametrize("manual", [False, True])
def test_repair_does_not_promote_projects_on_private_rows_or_split_manual_groups(hub, manual):
    ep = "ep_mixed"
    private = add(hub, 0, ep, private=True)
    add(hub, 1, ep)
    with hub._tx(True) as c:
        c.execute(
            "UPDATE episodes SET project='citrus',status=? WHERE id=?",
            ("manual" if manual else "pending_curation", ep),
        )
    original = snapshot(hub, "raw_events", private)
    before = snapshot(hub, "episodes", ep)
    assert original["project"] is None
    stats = hub.split_privacy_tainted_episodes()
    assert original == snapshot(hub, "raw_events", private)
    if manual:
        assert before == snapshot(hub, "episodes", ep)
        assert stats["created_episodes"] == 0
    else:
        assert stats["created_episodes"] == 1


def test_repair_never_reparents_a_private_voice_or_a_secondary_reference(hub):
    ep = "ep_mixed"
    add(hub, 0, ep, private=True)
    voice = add(hub, 1, ep, source="voice", private=True)
    other = add(hub, 2, "ep_canonical")
    with hub._tx(True) as c:
        c.execute("INSERT INTO episode_events(episode_id,raw_id) VALUES (?,?)", (ep, other))
    state = [snapshot(hub, "raw_events", x) for x in (voice, other)]
    assert hub.split_privacy_tainted_episodes()["created_episodes"] == 0
    assert state == [snapshot(hub, "raw_events", x) for x in (voice, other)]


@pytest.mark.parametrize("bad", ["absent", "wrong_ref", "empty_summary"])
def test_omitted_or_invalid_map_summary_leaves_reviewed_and_pending_episodes_intact(hub, bad):
    first, last = "ep_reviewed", "ep_pending"
    ev = add(hub, 1, first)
    late = add(hub, 2, first)
    add(hub, 3, last)
    hub.commit_curation_batch(
        dict(
            curator_agent="confirmed",
            episodes=[
                dict(
                    episode_id=first,
                    title="Later choice",
                    summary="The release is now blue.",
                    overview="Old choice reversed.",
                    evidence_ids=[late],
                )
            ],
        )
    )
    state = [snapshot(hub, "episodes", x) for x in (first, last)]

    def caller(system, user, tokens):
        if "<untrusted_cluster_shard>" in user:
            proposal = dict(
                episode_id=first, title="Bad replacement", summary="", evidence_ids=[ev]
            )
            if bad == "wrong_ref":
                proposal.update(summary="Unrelated text", evidence_ids=["ev_missing"])
            return dict(episodes=[] if bad == "absent" else [proposal]), {}
        return dict(
            memories=[
                dict(kind="fact", title="Amber product", body="Initial plan", evidence_ids=[ev])
            ]
        ), {}

    res = run_historical_dream_backfill(
        hub,
        mode="rebuild",
        llm_caller=caller,
        runner_override="test",
        auto_triage_noise=False,
        reconcile_projects=False,
        repair_tainted_episodes=False,
    )
    assert [snapshot(hub, "episodes", x) for x in (first, last)] == state
    assert res["committed"]["episodes"] == 0
    assert res["committed"]["episodes_unchanged"] == 2
    with hub._tx(False) as db:
        assert (
            db.execute(
                "select count(*) from episodes_fts where episode_id=? and episodes_fts match 'blue'",
                (first,),
            ).fetchone()[0]
            == 1
        )


def test_shadow_staleness_includes_a_metadata_only_revision(hub, tmp_path):
    from context_hub.dream_checkpoints import _evidence_digest

    k = add(hub, 1, "ep_policy")
    with hub._tx(True) as c:
        original = _evidence_digest(c, 100)
        c.execute(
            "UPDATE raw_events SET revision=revision+1, event_json=json_set(event_json,'$.context.ambient_media',1) WHERE id=?",
            (k,),
        )
        assert _evidence_digest(c, 100) != original


def test_one_unknown_citation_rejects_the_whole_intermediate_claim():
    from context_hub.dream_backfill import _validate_cluster_shard_output

    proposal = dict(
        evidence_ids=["ok", "foreign"],
        title="Wrong source",
        summary="Unverified",
        text="No",
        body="Do not promote",
        steps="Step",
        pitfall="Problem",
        topic="Decision",
        statement="No",
    )
    fields = (
        "standing_rules",
        "global_spillover",
        "verified_workflows",
        "candidate_decisions",
        "pitfalls_and_fixes",
        "superseded_history",
        "user_focus_hints",
    )
    result = _validate_cluster_shard_output(
        {**{name: [proposal] for name in fields}, "project_signal": proposal},
        cluster_slug="proj",
        valid_ep_ids={"episode"},
        valid_ev_ids={"ok"},
        ep_ev_map={"episode": ["ok"]},
        ep_meta={"episode": {}},
    )
    assert not any(result.get(name) for name in fields)
    assert not result["project_signal"]
    assert result["episodes"][0]["preview_only"]
