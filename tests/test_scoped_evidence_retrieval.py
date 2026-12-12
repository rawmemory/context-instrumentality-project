"""Regression tests for visibility, FTS ranking and the final context budget."""

import json

import pytest

from context_hub.models import RawEventIn
from context_hub.store import HubStore
from context_hub.voice_recall import rank_voice_windows


def put_rows(conn, rows):
    conn.executemany(
        """INSERT INTO raw_events (
            id,source,connector,source_id,kind,t_start,t_end,t_observed,
            device_id,project,episode_id,privacy_tier,title,body_text,event_json,deleted,created_at,updated_at
        ) VALUES (?,?,'fixture',?,'text',?,?,?,? ,?,NULL,?,'Fixture',?,?,?,1,1)""",
        [
            (
                key,
                source,
                key,
                ms,
                ms,
                ms,
                device,
                project,
                tier,
                body,
                json.dumps(
                    {
                        "source": source,
                        "kind": "text",
                        "t_start": ms,
                        "context": {"session_id": session},
                    }
                ),
                deleted,
            )
            for key, source, ms, device, project, session, tier, body, deleted in rows
        ],
    )


@pytest.mark.parametrize("chunks", [False, True])
@pytest.mark.parametrize("kind", ["boundary_tie", "sparse_project", "fast"])
def test_ranked_prefix_is_exact_or_retries_the_full_scope(tmp_path, chunks, kind):
    """The top global prefix may be another project, a tie, deleted or revoked."""
    store = HubStore(tmp_path)
    records = []
    texts = []
    for i in range(1120):
        key = f"ev_{i:05d}"
        project = "other" if kind == "sparse_project" and i < 1100 else "target"
        body = "cobalt" if i < 100 and kind == "fast" else "cobalt extra padding"
        tier = "local_only" if i % 17 == 0 else "shareable"
        records.append((key, "notes.mock", i, "one", project, None, tier, body, int(i % 23 == 0)))
        texts.append((key, body))
    with store._tx(True) as conn:
        put_rows(conn, records)
        if chunks:
            conn.executemany(
                "INSERT INTO raw_chunks_fts(raw_id,chunk_offset,chunk_len,tokens) VALUES (?,20,70,?)",
                texts,
            )
        else:
            conn.executemany("INSERT INTO raw_fts(raw_id,tokens) VALUES (?,?)", texts)
    expected = [r for r in records if r[4] == "target" and r[6] == "shareable" and not r[8]]
    expected.sort(key=lambda r: (len(r[7]), -r[2]))
    result = store.list_raw(q="cobalt topaz", project="target", agent=True, limit=7, offset=1)
    assert [r["id"] for r in result] == [r[0] for r in expected[1:8]]
    store.close()


def test_neighbor_support_is_local_to_device_session_scope_and_time(tmp_path):
    store = HubStore(tmp_path)
    base = 1_771_000_000_000
    with store._tx(True) as conn:
        put_rows(
            conn,
            [
                ("ev_c", "voice", base, "one", "garden", "a", "shareable", "cobalt", 0),
                ("ev_t", "voice", base + 60000, "one", "garden", "a", "shareable", "topaz", 0),
                ("ev_device", "voice", base, "two", "garden", "a", "shareable", "topaz", 0),
                ("ev_session", "voice", base, "one", "garden", "b", "shareable", "cobalt", 0),
                (
                    "ev_future",
                    "voice",
                    base + 720000,
                    "one",
                    "garden",
                    "a",
                    "shareable",
                    "cobalt",
                    0,
                ),
                (
                    "ev_revoked",
                    "voice",
                    base + 60000,
                    "one",
                    "garden",
                    "a",
                    "local_only",
                    "cobalt topaz",
                    0,
                ),
                (
                    "ev_deleted",
                    "voice",
                    base + 60000,
                    "one",
                    "garden",
                    "a",
                    "shareable",
                    "cobalt topaz",
                    1,
                ),
                (
                    "ev_other",
                    "voice",
                    base + 60000,
                    "one",
                    "other",
                    "a",
                    "shareable",
                    "cobalt topaz",
                    0,
                ),
                (
                    "ev_note",
                    "notes.mock",
                    base,
                    "one",
                    "garden",
                    "a",
                    "shareable",
                    "cobalt topaz",
                    0,
                ),
            ],
        )
    q = "In my voice notes, when did we discuss cobalt and topaz?"
    with store._tx(False) as conn:

        def matching(query=q, **opts):
            return rank_voice_windows(conn, query, project="garden", **opts)

        assert set(matching()) == {"ev_c", "ev_t"}
        assert not matching(until_ms=base + 50000)
        assert not matching(since_ms=base + 50000)
        assert not matching("How to record cobalt and topaz audio?")
        assert not matching("My voice notes about cobalt")
    result = store.search_context(q, project="garden", agent=True, limit=8)
    assert {r["id"] for r in result["raw_matches"]} == {"ev_c", "ev_t"}
    assert not store.search_context(q, project="garden", sources=["notes.mock"], agent=True)[
        "raw_matches"
    ]
    store.close()


def test_compact_pack_keeps_exact_offsets_for_three_complementary_quotes(tmp_path):
    store = HubStore(tmp_path)
    bodies = {}
    for i in range(6):
        key = f"ev_cite{i}"
        bodies[key] = (
            ("introductory material " * 40)
            + f"ringwood agate delivery milestone {i}."
            + " postscript" * 60
        )
        store.ingest_event(
            RawEventIn(
                id=key,
                source="notes.mock",
                kind="note",
                t_start=1_770_000_000_000 + i,
                actor="self",
                content={"title": "Long title " * 18, "text": bodies[key]},
                provenance={"connector": "fixture", "source_id": key},
                privacy={"tier": "shareable"},
            ),
            write_l0=False,
            sync_md=False,
        )
    result = store.get_context_pack(query="ringwood agate", max_tokens=1100)
    assert result["approx_tokens"] <= 1100
    assert len(result["raw_evidence"]) >= 3
    for record in result["raw_evidence"]:
        text = bodies[record["id"]]
        offset = record["offset"]
        assert offset > 0 and text[offset:].startswith(record["snippet"])
        assert "ringwood agate" in record["snippet"]
    store.close()


def test_short_context_covers_complementary_terms_without_moving_the_leading_hit():
    # Repeating the same pair six times mustn't crowd out an equally strong
    # excerpt about the remaining terms of a comparison.
    rows = [
        dict(id=f"x{i}", source="ai_chat", title="", snippet="Mica gallery and slate source")
        for i in range(6)
    ]
    rows += [
        dict(
            id="comparison",
            source="notes.fixture",
            title="",
            snippet="slate archive and quartz reference",
        ),
        dict(id="unrelated", source="browser", title="", snippet="random homepage"),
    ]
    ranked = HubStore._filter_raw_evidence_for_pack(
        rows, query="mica gallery slate quartz archive reference"
    )
    assert [r["id"] for r in ranked[:2]] == ["x0", "comparison"]
    assert [r["id"] for r in ranked[2:]] == [f"x{i}" for i in range(1, 6)]
    assert [r["id"] for r in rows[:2]] == ["x0", "x1"]


def test_query_diversity_keeps_strong_conjunctive_and_spoken_neighbors_first():
    rows = [
        dict(id="x0", source="ai_chat", snippet="mica gallery"),
        dict(id="voice", source="voice", snippet="a continuation"),
        dict(id="all", source="ai_chat", snippet="excerpt near an exact mention"),
        dict(id="x3", source="notes.fixture", snippet="mica quartz slate gallery"),
    ]
    ranked = HubStore._filter_raw_evidence_for_pack(
        rows, query="mica gallery slate quartz", and_raw_ids={"all"}, voice_window_ids={"voice"}
    )
    assert ranked == rows
