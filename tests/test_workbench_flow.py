"""The graph ranker can choose a page without reading any user-authored text."""

import sqlite3

import pytest

from context_eval.workbench_flow import select_flow_page


@pytest.fixture()
def page():
    with sqlite3.connect(":memory:") as db:
        db.executescript("""
            CREATE TABLE memories (
                id TEXT PRIMARY KEY, project, kind, deleted, privacy_tier, needs_review,
                decayed, expires_at, usage_count, created_at, updated_at
            );
            INSERT INTO memories VALUES
                ('m1','alpha','fact',0,'shareable',0,0,NULL,0,100,100),
                ('m2','alpha','fact',0,'shareable',0,0,NULL,2,100,200),
                ('m3','alpha','preference',0,'shareable',0,0,NULL,1,100,150),
                ('expired','alpha','fact',0,'shareable',0,0,200,100,0,301),
                ('decayed','alpha','fact',0,'shareable',0,1,NULL,100,0,302),
                ('review','alpha','fact',0,'shareable',1,0,NULL,100,0,303),
                ('private','alpha','fact',0,'local_only',0,0,NULL,100,0,304),
                ('global','unassigned','fact',0,'shareable',0,0,NULL,0,0,100);
            CREATE TABLE decisions (
                id TEXT PRIMARY KEY, project, status, privacy_tier, superseded_by, valid_at, created_at, updated_at
            );
            INSERT INTO decisions VALUES
                ('current','alpha','active','shareable',NULL,300,300,300),
                ('old','beta','superseded','shareable','current',50,50,50),
                ('old-private','beta','superseded','local_only','current',10,10,10);
            CREATE TABLE memory_evidence (memory_id, raw_id, PRIMARY KEY(memory_id, raw_id));
            CREATE TABLE decision_evidence (decision_id, raw_id, PRIMARY KEY(decision_id, raw_id));
            CREATE TABLE raw_events (id TEXT PRIMARY KEY, deleted, privacy_tier);
            INSERT INTO raw_events VALUES
                ('e1',0,'shareable'),('e2',0,'shareable'),('e3',0,'shareable'),
                ('e4',0,'local_only'),('e5',1,'shareable');
            INSERT INTO memory_evidence VALUES
                ('m1','e1'),('m2','e2'),('m3','e3'),('private','e2'),('review','e2'),
                ('expired','e2'),('decayed','e2'),('m2','e4'),('m3','e4'),('m2','e5'),('m3','e5');
            INSERT INTO decision_evidence VALUES ('current','e1'), ('old','e2');
        """)
        defaults = dict(
            memory_columns={r[1] for r in db.execute("PRAGMA table_info(memories)")},
            focus_id=None,
            project="alpha",
            kind=None,
            agent=True,
            private_only=False,
            include_superseded=False,
            include_dismissed=False,
            dismissed=[],
            now=200,
            limit=2,
        )
        yield lambda **kw: select_flow_page(db, **(defaults | kw))
    db.close()


def test_flow_counts_only_visible_owners_even_just_beyond_the_page(page):
    result = page(limit=1)
    assert result.truncated
    assert result.decision_ids == ["current"] and not result.memory_ids
    assert result.shared == {("decision", "current"): 1}
    assert result.supersedes == {"current": ["old"]}
    assert page(limit=2).memory_ids == ["m1"]
    assert page(focus_id="m3", limit=1).memory_ids == ["m3"]
    assert page(focus_id="review", limit=1).decision_ids == ["current"]
    assert page(agent=False, private_only=True).memory_ids == ["private"]


def test_flow_recalculates_priority_with_filters_and_adjudications(page):
    assert page(kind="memory").memory_ids == ["m2", "m3"]
    assert page(kind="preference").memory_ids == ["m3"]
    assert page(project="global").memory_ids == ["global"]
    assert page(project="__global__").memory_ids == ["global"]
    assert page(project="' OR 1=1 --").memory_ids == []
    hidden = page(dismissed=["decision:current"] + [f"memory:removed{i}" for i in range(1300)])
    assert not hidden.decision_ids and hidden.memory_ids == ["m2", "m3"]
    all_rows = page(limit=None)
    assert not all_rows.truncated and all_rows.shared is None
    assert set(all_rows.memory_ids) == {"m1", "m2", "m3"}
    assert not page(limit=4).truncated
    assert set(page(include_dismissed=True, limit=None).memory_ids) == {
        "m1",
        "m2",
        "m3",
        "expired",
        "decayed",
    }
