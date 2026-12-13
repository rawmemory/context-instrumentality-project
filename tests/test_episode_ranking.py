"""Ranking must not skip a visible page behind a long run of restricted matches."""

import json

import pytest

from context_hub.episode_ranking import visible_page
from context_hub.models import now_ms
from context_hub.store import HubStore


@pytest.fixture
def ranked(tmp_path):
    store = HubStore(tmp_path)
    now = now_ms()
    episodes = []
    with store.batch_write():
        for index in range(145):
            event = store.ingest_event(
                dict(
                    source="notes.demo",
                    actor="self",
                    kind="note",
                    t_start=now - 86_400_000 * index,
                    privacy={"tier": "shareable"},
                    project="orchid",
                    content={"title": "Orchidmarker", "text": "Orchidmarker private history"},
                    provenance={"connector": "fixture", "source_id": str(index)},
                ),
                write_l0=False,
                sync_md=False,
            )
            episodes.append(event["episode_id"])
    assert len(set(episodes)) == len(episodes)
    try:
        yield store, episodes
    finally:
        store.close()


def test_long_hidden_prefix_does_not_consume_offset_or_fts_slots(ranked):
    store, episodes = ranked
    with store._tx(True) as db:
        # Simulate stale shareable episode summaries on top of old private or vault rows.
        db.execute(
            "UPDATE raw_events SET privacy_tier='local_only' WHERE CAST(source_id AS INTEGER)<120"
        )
        db.execute(
            "UPDATE raw_events SET source='vault.test' WHERE CAST(source_id AS INTEGER) BETWEEN 120 AND 131"
        )
    matches = store.list_episodes(agent=True, limit=6, offset=3)
    assert [e["id"] for e in matches] == episodes[135:141]
    assert not store.list_episodes(agent=True, status="curated")
    assert store.list_episodes(agent=False, limit=1)[0]["id"] == episodes[0]
    assert not store.list_episodes(project="other", agent=True)
    found = store.search_context(
        query="Orchidmarker", project="orchid", agent=True, limit=2, use_semantic=False
    )
    ids = [e["id"] for e in found["episodes"]]
    assert len(ids) == 2 and set(ids) <= set(episodes[132:])
    assert not set(episodes[:132]).intersection(json.dumps(found).split('"'))


def test_authorization_work_is_bounded_for_broad_queries_and_rechecked(ranked):
    store, episodes = ranked
    # A periodic re-sync can restrict a source between identical calls.
    for i in range(2):
        with store._tx(False) as db:
            checks = []
            db.set_trace_callback(
                lambda sql, log=checks: log.append(sql) if "episode_events" in sql else None
            )
            page = visible_page(db, "SELECT id FROM episodes ORDER BY t_end DESC", [], 5)
            db.set_trace_callback(None)
        assert [e["id"] for e in page] == episodes[i : i + 5]
        assert len(checks) == 1 + i
        assert all(episodes[20] not in s for s in checks)
        with store._tx(True) as db:
            db.execute(
                "UPDATE raw_events SET privacy_tier='local_only' WHERE episode_id=?", (episodes[0],)
            )
