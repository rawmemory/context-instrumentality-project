"""An old link may still describe history, but may never create a second current version."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from context_eval.workbench import create_workbench_app
from context_hub.models import now_ms
from context_hub.store import HubStore, HubStoreError


@pytest.fixture
def chain(tmp_path):
    store = HubStore(tmp_path / "hub")
    ref = store.ingest_event(
        dict(
            source="ai_chat",
            actor="self",
            kind="chat_turn",
            t_start=now_ms() - 60000,
            project="arc",
            content={"text": "We reviewed the itinerary."},
            privacy={"tier": "shareable"},
            provenance={"connector": "fixture", "source_id": "s"},
        )
    )["event"]["id"]
    first = store.commit_curation_batch(
        dict(
            curator_agent="owner",
            decisions=[
                dict(project="arc", topic="travel", statement="Version one", evidence_ids=[ref])
            ],
        )
    )["committed"]["decisions"][0]
    second = store.correct_decision(first, statement="Version two", evidence_ids=[ref])["id"]
    try:
        with TestClient(
            create_workbench_app(store.data_dir, enable_plugin_scheduler=False)
        ) as client:
            yield store, client, ref, first, second
    finally:
        store.close()


def active(store):
    return {item["id"] for item in store.list_decisions(project="arc", status="active")}


def version(store, key):
    return next(d for d in store.list_decisions(project="arc") if d["id"] == key)


def action(client, route, key):
    if route == "wake":
        return client.post(f"/api/memory/{key}/wake")
    data = dict(artifact_type="decision", target_id=key)
    if route == "feedback":
        data.update(verdict="accurate")
    if route == "annotate":
        data.update(body="Old tab overlay")
    return client.post(f"/api/timeline/memory/{route}", json=data)


@pytest.mark.parametrize("retire", [True, False])
def test_owner_correction_requires_the_original_to_still_be_current(chain, retire):
    store, client, ref, first, second = chain
    target = first
    if retire:
        store.retract_decision(second)
        target = second
    prior = store.list_decisions()
    with pytest.raises(HubStoreError) as error:
        store.correct_decision(target, statement="Stale write", evidence_ids=[ref])
    assert error.value.status == 409
    assert store.list_decisions() == prior


def test_two_replacements_in_one_owner_batch_roll_back_without_publishing(chain):
    store, client, ref, first, second = chain
    before = store.list_decisions()
    with pytest.raises(HubStoreError) as error:
        store.commit_curation_batch(
            dict(
                curator_agent="owner",
                decisions=[
                    dict(
                        project="arc",
                        topic="travel",
                        statement=line,
                        evidence_ids=[ref],
                        supersedes_decision_id=second,
                    )
                    for line in ("Conflicting edit A", "Conflicting edit B")
                ],
            ),
            allow_local_only=True,
        )
    assert error.value.status == 409
    assert before == store.list_decisions()
    assert "Conflicting edit" not in store.render_hot_memory_index()


@pytest.mark.parametrize("route", ["wake", "restore", "feedback", "annotate"])
def test_hiding_an_old_version_does_not_hide_its_successor_from_conflict_checks(chain, route):
    store, client, ref, first, second = chain
    store.retract_decision(first)
    before = store.list_decisions()
    reply = action(client, route, first)
    assert reply.status_code == 409, reply.text
    if route != "annotate":
        assert reply.json()["superseded_by"] == second
    assert active(store) == {second}
    assert store.list_decisions() == before


@pytest.mark.parametrize("route", ["wake", "restore", "feedback"])
def test_version_checks_follow_more_than_twenty_edits(chain, route):
    store, client, ref, first, last = chain
    with store.batch_write():
        for i in range(24):
            last = store.correct_decision(last, statement=f"Revision {i + 3}", evidence_ids=[ref])[
                "id"
            ]
    reply = action(client, route, first)
    assert reply.status_code == 409
    assert reply.json()["superseded_by"] == last
    assert active(store) == {last}


@pytest.mark.parametrize("route", ["wake", "restore"])
def test_restoring_predecessor_after_tip_withdrawal_preserves_a_single_history(chain, route):
    store, client, ref, first, second = chain
    third = store.correct_decision(second, statement="Version three", evidence_ids=[ref])["id"]
    store.retract_decision(third)
    assert action(client, route, first).status_code == 200
    assert active(store) == {first}
    assert version(store, third)["status"] == "retracted"
    assert version(store, third)["superseded_by"] == first
    for key in (second, third):
        for retry in ("wake", "restore", "feedback"):
            resp = action(client, retry, key)
            assert resp.status_code == 409 and resp.json()["superseded_by"] == first
    assert active(store) == {first}


@pytest.mark.parametrize("route", ["wake", "restore", "feedback"])
@pytest.mark.parametrize("corruption", ["cycle", "missing"])
def test_legacy_broken_history_never_silently_activates_a_branch(chain, route, corruption):
    store, client, ref, first, second = chain
    with store._tx(True) as db:
        db.execute(
            "UPDATE decisions SET status='superseded',superseded_by=? WHERE id=?",
            (first if corruption == "cycle" else "gone", second),
        )
    before = store.list_decisions()
    assert action(client, route, first).status_code == 409
    assert store.list_decisions() == before


@pytest.mark.parametrize("route", ["restore", "feedback"])
def test_restore_clears_end_date_and_rebuilds_all_materialized_pages(chain, route):
    store, client, ref, first, second = chain
    episode = store.get_raw(ref)["episode_id"]
    store.sync_markdown_for_episode(episode)
    store.retract_decision(second)
    assert action(client, route, second).status_code == 200
    assert active(store) == {second}
    assert version(store, second)["invalid_at"] is None
    for sub in ("episodes", "daily", "projects"):
        content = "\n".join(p.read_text() for p in (store.markdown.root / sub).rglob("*.md"))
        assert "Version two" in content


def test_rollback_invalidates_both_cached_revisions_and_fresh_correction_can_continue(chain):
    store, client, ref, first, second = chain
    before = {d["id"]: d["revision"] for d in store.list_decisions()}
    resp = client.post(f"/api/memory/{first}/wake", json={"rollback": True})
    assert resp.status_code == 200 and resp.json()["rolled_back_from"] == second
    assert all(d["revision"] > before[d["id"]] for d in store.list_decisions())
    third = store.correct_decision(first, statement="After rollback", evidence_ids=[ref])["id"]
    assert active(store) == {third}
    assert action(client, "restore", second).json()["superseded_by"] == third


def test_concurrent_writers_cannot_both_replace_the_same_decision(chain):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    store, _, ref, first, second = chain
    barrier = Barrier(2)

    def update(line):
        separate = HubStore(store.data_dir)
        try:
            barrier.wait(timeout=10)
            try:
                return separate.correct_decision(second, statement=line, evidence_ids=[ref])["id"]
            except HubStoreError as exc:
                assert exc.status == 409
                return None
        finally:
            separate.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(update, ("North platform", "South platform")))
    assert results.count(None) == 1
    winner = next(v for v in results if v)
    assert active(store) == {winner}
    assert len(store.list_decisions()) == 3
    assert version(store, second)["superseded_by"] == winner
    assert version(store, first)["superseded_by"] == second


def test_owner_can_still_defer_an_opinion_without_reactivating_history(chain):
    store, client, _, first, second = chain
    store.retract_decision(first)
    before = store.list_decisions()
    response = client.post(
        "/api/timeline/memory/feedback",
        json={
            "artifact_type": "decision",
            "target_id": first,
            "verdict": "accurate",
            "apply_action": False,
        },
    )
    assert response.status_code == 200 and response.json()["action_applied"] == "logged"
    assert store.list_decisions() == before
    assert active(store) == {second}


def test_rolling_back_over_multiple_versions_retains_links_across_future_updates(chain):
    store, client, ref, first, second = chain
    third = store.correct_decision(second, statement="Version three", evidence_ids=[ref])["id"]
    assert action(client, "feedback", first).status_code == 409
    response = client.post(f"/api/memory/{first}/wake", json={"rollback": True})
    assert response.json()["rolled_back_from"] == third
    assert version(store, second)["superseded_by"] == third
    assert version(store, third)["superseded_by"] == first
    assert not version(store, first)["superseded_by"]
    assert active(store) == {first}
    assert action(client, "restore", second).json()["superseded_by"] == first
    assert action(client, "annotate", first).status_code == 200
    assert len(active(store)) == 1 and first not in active(store)
