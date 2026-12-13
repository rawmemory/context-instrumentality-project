"""Live items should match what the health funnel and the next agent see."""

import json

import pytest

from context_hub.models import now_ms
from context_hub.store import HubStore

DAY = 86_400_000


@pytest.fixture
def hub(tmp_path):
    store = HubStore(tmp_path)
    try:
        yield store
    finally:
        store.close()


def ingest(
    hub,
    sid,
    ts,
    *,
    src="dev.github",
    kind="issue",
    state="open",
    until=None,
    project="demo",
    observed=None,
    private=False,
    extra=None,
    digest=None,
):
    ctx = {"state": state, **(extra or {})}
    if until is not None:
        ctx["valid_until"] = until
    return hub.ingest_event(
        dict(
            source=src,
            actor="owner",
            kind=kind,
            t_start=ts,
            t_end=ts + 1000,
            t_observed=observed,
            valid_until=until,
            project=project,
            content={"title": sid, "text": f"Live work item about {sid}."},
            context=ctx,
            privacy={"tier": "local_only" if private else "shareable", "locked": private},
            provenance={"source_id": sid, "connector": "fixture", "content_hash": digest},
        ),
        write_l0=False,
        sync_md=False,
    )


def test_only_actionable_work_consumes_a_slot(hub):
    now = now_ms()
    for kind in ("star", "github_star", "commit"):
        ingest(hub, kind, now, kind=kind)
    ingest(hub, "timed-star", now, kind="star", until=now + 100)
    ingest(hub, "ended", now, until=now)
    ingest(
        hub,
        "future",
        now + 15 * DAY,
        src="calendar.local",
        kind="calendar_event",
        until=now + 16 * DAY,
    )
    ingest(hub, "cancelled", now, src="calendar.local", state="  CaNceled ", until=now + 100)
    ingest(hub, "past", now - 1000, src="calendar.local", kind="calendar_event")
    ingest(
        hub, "closed", now, src="tasks.demo", state=" ", extra={"status": "Done"}, until=now + 100
    )
    ingest(hub, "sensitive", now, private=True, until=now + 500)
    ingest(hub, "inprogress", now - 500, src="calendar.local", kind="calendar_event")
    ingest(
        hub,
        "upcoming",
        now + DAY,
        src="calendar.local",
        kind="calendar_event",
        until=now + DAY + 2000,
    )
    ingest(hub, "soon", now, src="tasks.demo", until=now + 750)
    ingest(hub, "older", now - 33 * DAY, kind="pull_request", until=now + 3 * DAY)
    ingest(hub, "forum", now - DAY, kind="discussion", project="other")
    visible = hub.get_live_working_context(now_ms=now, limit=50)
    assert [r["title"] for r in visible] == ["inprogress", "upcoming", "soon", "older", "forum"]
    assert hub.get_context_health(now_ms=now)["live_active_count"] == len(visible)
    assert [r["title"] for r in hub.get_live_working_context(now_ms=now, project="other")] == [
        "forum"
    ]
    assert len(hub.get_live_working_context(now_ms=now, agent=False)) == len(visible) + 1
    # A bookmark still exists for explicit historical search.
    assert any(row["kind"] == "star" for row in hub.list_raw(limit=50, agent=True))


def test_filtering_precedes_rank_and_limit(hub):
    now = now_ms()
    ingest(hub, "open", now - DAY)
    for i in range(26):
        ingest(hub, f"dead-{i}", now - i, state="merged")
    rows = hub.get_live_working_context(now_ms=now, limit=1)
    assert [r["title"] for r in rows] == ["open"]


def test_health_does_not_count_the_first_fifty_only(hub):
    now = now_ms()
    for i in range(63):
        ingest(hub, f"active-{i}", now - i, until=now + DAY + i)
    ingest(hub, "later", now, src="tasks.demo", until=now + 5 * DAY)
    assert len(hub.get_live_working_context(now_ms=now, limit=1000)) == 50
    report = hub.get_context_health(now_ms=now)
    assert report["live_active_count"] == 64
    assert report["by_source"]["dev.github"]["live_active_count"] == 63
    assert report["by_source"]["tasks.demo"]["live_active_count"] == 1
    assert report["dimensions"]["freshness"]["metrics"]["live_active_count"] == 64


def test_legacy_payload_expiry_does_not_need_a_schema_write(hub):
    now = now_ms()
    ingest(hub, "legacy", now, until=now - 1)
    ingest(hub, "ok", now, until=now + 500)
    with hub._tx(True) as db:
        db.execute("UPDATE raw_events SET valid_until=NULL")
    assert hub.get_context_health(now_ms=now)["live_active_count"] == 1
    assert hub.get_live_working_context(now_ms=now)[0]["valid_until"] == now + 500


def test_successful_sync_without_new_ids_does_not_look_stale(hub):
    now = now_ms()
    ingest(hub, "one", now - 17 * DAY)
    with hub._tx(True) as db:
        db.execute("UPDATE raw_events SET created_at=?", (now - 16 * DAY,))
    for ok in (True, False):
        pl = {"source_namespace": "dev.github", "last_run": {"at_ms": now - 123, "ok": ok}}
        health = hub.get_context_health(now_ms=now, plugins=[pl])
        entry = health["by_source"]["dev.github"]
        assert entry["last_event_at_ms"] == now - 16 * DAY
        assert entry["last_sync_at_ms"] == now - 123
        assert entry["last_sync_ok"] is ok
        assert health["dimensions"]["freshness"]["metrics"]["stale_sources"] == (
            [] if ok else ["dev.github"]
        )


@pytest.mark.parametrize("source", ["dev.github", "calendar.local"])
def test_renewing_a_lease_preserves_evidence_but_a_state_change_does_not(hub, source):
    now = now_ms()
    digest = "a" * 64
    kind = "reminder" if source == "calendar.local" else "issue"

    def renew(until, observed, state="open"):
        return ingest(
            hub,
            "ticket",
            now,
            src=source,
            kind=kind,
            until=until,
            state=state,
            observed=observed,
            digest=digest,
        )

    ref = renew(now + DAY, now - 500)["event"]["id"]
    hub.remember_from_agent(title="Current", body="Live work item", kind="fact", evidence_ids=[ref])
    assert len(hub.list_memories(agent=True)) == 1
    refreshed = renew(now + 2 * DAY, now - 200)
    assert refreshed["status"] == "existing"
    assert refreshed["event"]["id"] == ref
    assert renew(now + 2 * DAY, now - 200)["status"] == "existing"
    assert len(hub.list_memories(agent=True)) == 1
    assert hub.get_live_working_context(now_ms=now + DAY + 1)[0]["valid_until"] == now + 2 * DAY
    with hub._tx(False) as db:
        row = db.execute("SELECT event_json,revision FROM raw_events WHERE id=?", (ref,)).fetchone()
        assert row["revision"] == 1
        assert json.loads(row["event_json"])["context"]["valid_until"] == now + 2 * DAY
    # No expiry or status was included in the connector's content digest.
    assert renew(now + 2 * DAY, now - 100, state="completed")["status"] == "updated"
    assert not hub.get_live_working_context(now_ms=now)
    assert not hub.list_memories(agent=True)


def test_delayed_open_replay_cannot_undo_close_but_restriction_still_wins(hub):
    now = now_ms()
    ingest(hub, "thread", now - 1000, state="open", until=now + DAY, observed=now - 900)
    ingest(hub, "thread", now - 500, state="merged", until=now - 100, observed=now - 200)
    for ts, obs in ((now - 1000, now - 50), (now - 500, now - 900)):
        replay = ingest(hub, "thread", ts, state="open", until=now + DAY, observed=obs)
        assert replay["status"] == "existing"
        assert replay["event"]["context"]["state"] == "merged"
        assert not hub.get_live_working_context(now_ms=now)
    restricted = ingest(
        hub, "thread", now - 1000, until=now + DAY, observed=now - 900, private=True
    )
    assert restricted["event"]["privacy"]["tier"] == "local_only"
    assert restricted["event"]["context"]["state"] == "merged"
    assert not hub.list_raw(agent=True)


def test_calendar_can_be_rescheduled_earlier_without_old_replay_reverting_it(hub):
    now = now_ms()

    def publish(day, observed):
        return ingest(
            hub,
            "schedule",
            now + day * DAY,
            src="calendar.local",
            kind="calendar_event",
            until=now + (day + 1) * DAY,
            observed=observed,
        )

    publish(5, now - 100)
    assert publish(2, now)["status"] == "updated"
    assert publish(5, now - 100)["status"] == "existing"
    assert hub.get_live_working_context(now_ms=now)[0]["t_start"] == now + 2 * DAY


def test_an_identical_poll_also_advances_the_observation_time(hub):
    now = now_ms()

    def poll(obs, state="open", until=now + DAY):
        return ingest(
            hub,
            "plan",
            now,
            kind="reminder",
            src="calendar.local",
            observed=obs,
            state=state,
            until=until,
            digest="b" * 64,
        )

    ref = poll(now - 500)["event"]["id"]
    assert poll(now - 100)["status"] == "existing"
    assert poll(now - 200, state="canceled", until=now - 20)["status"] == "existing"
    assert hub.get_raw(ref)["t_observed"] == now - 100
    assert hub.get_live_working_context(now_ms=now)[0]["state"] == "open"
    assert poll(now, until=now - 20)["status"] == "updated"
    assert not hub.get_live_working_context(now_ms=now)


def test_an_omitted_deadline_does_not_extend_a_bound_record(hub):
    now = now_ms()
    ingest(hub, "plan", now, until=now - 1, observed=now - 100, digest="b" * 64)
    assert ingest(hub, "plan", now, observed=now, digest="b" * 64)["status"] == "existing"
    assert not hub.get_live_working_context(now_ms=now)
    changed = ingest(hub, "plan", now, observed=now + 1, digest="c" * 64)
    assert changed["status"] == "updated"
    assert changed["event"]["valid_until"] == now - 1
    assert changed["event"]["context"]["valid_until"] == now - 1
    assert not hub.get_live_working_context(now_ms=now)
