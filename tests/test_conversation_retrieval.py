"""Synthetic conversations only. Retrieval inputs must stay independent of labels."""

from __future__ import annotations

import json
from pathlib import Path

from context_eval import cli, standard_benchmarks
from context_eval.academic_e2e import prepare_locomo_e2e_pack
from context_eval.self_curator import build_self_curated_locomo_artifacts
from context_hub import semantic
from context_hub.graph import analyze_query_structure
from context_hub.temporal import DAY_MS, parse_temporal_window, turn_time_proximity


def test_short_facts_and_replies_preserve_ownership_and_refresh_cache(tmp_path: Path) -> None:
    turns = [
        {"dia_id": "prompt", "speaker": "Guide", "text": "Which trail was it?"},
        {"dia_id": "reply", "speaker": "Walker", "text": "North Ridge."},
        {"dia_id": "brief", "speaker": "Walker", "text": "I moved."},
        {"dia_id": "other", "speaker": "Guide", "text": "She joined us."},
        {"dia_id": "noise", "speaker": "Walker", "text": "Nice!"},
    ]

    def curate():
        return build_self_curated_locomo_artifacts(
            {"conversation": {"session_1": turns}},
            conv_idx=0,
            dia_to_raw={t["dia_id"]: "raw-" + t["dia_id"] for t in turns},
            parse_datetime_fn=lambda *_: 0,
            cache_dir=tmp_path,
        )[1]

    facts = curate()
    assert [m["evidence_ids"] for m in facts] == [["raw-reply"], ["raw-brief"], ["raw-other"]]
    assert "North Ridge" in facts[0]["body"]
    assert curate() == facts
    turns[1]["text"] = "South Loop."
    assert "South Loop" in curate()[0]["body"]
    turns[0]["speaker"] = "Walker"
    assert all("raw-reply" not in m["evidence_ids"] for m in curate())


def test_no_oracle_reads_and_cli_cache_isolation(tmp_path: Path, monkeypatch) -> None:
    class GuardedSample(dict):
        def get(self, key, default=None):
            assert key not in ("session_summary", "observation")
            return super().get(key, default)

        def __getitem__(self, key):
            assert key not in ("session_summary", "observation")
            return super().__getitem__(key)

    sample = GuardedSample(
        sample_id="synthetic",
        conversation={"session_1": [{"dia_id": "turn", "speaker": "Guide", "text": "I moved."}]},
        qa=[{"question": "Who relocated?", "answer": "Guide", "evidence": ["turn"], "category": 4}],
    )
    dataset = tmp_path / "input.json"
    dataset.write_text(json.dumps([sample]))
    loads = json.loads
    source = dataset.read_text()

    def guarded_loads(text, *args, **kwargs):
        if text == source:
            return [sample]
        return loads(text, *args, **kwargs)

    monkeypatch.setattr(json, "loads", guarded_loads)
    cache = tmp_path / "run"
    monkeypatch.setattr(standard_benchmarks, "DEFAULT_BENCH_CACHE", tmp_path / "unused")
    assert (
        cli.main(
            [
                "bench",
                "run",
                "--suite",
                "locomo",
                "--mode",
                "self_curated",
                "--cache-dir",
                str(cache),
                "--dataset",
                str(dataset),
            ]
        )
        == 0
    )
    assert len(list((cache / "self_curated").glob("*.json"))) == 1
    assert not (tmp_path / "unused").exists()
    prepare_locomo_e2e_pack(
        dataset,
        tmp_path / "pack",
        use_semantic=False,
        use_reranker=False,
        self_curate_cache_dir=tmp_path / "pack-cache",
    )


def test_open_and_recall_intent_are_distinct() -> None:
    assert analyze_query_structure("What are Pilot's goals?").is_open_inference
    assert analyze_query_structure("Can you recommend a trail?").is_open_inference
    assert not analyze_query_structure("When was the pilot hired?").is_open_inference
    assert semantic.query_targets_assistant("Where is the outline you previously created?")
    assert semantic.query_targets_assistant("你之前提到的排期是什么？")
    assert not semantic.query_targets_assistant("你推荐哪种线路？")
    assert not semantic.query_targets_assistant("Remind me when I left the station.")
    assert not semantic.query_targets_assistant("Can you suggest a route like we discussed?")


def test_advice_prefers_user_constraints_and_recall_finds_late_passages(monkeypatch) -> None:
    q = "Any suggestions for this weekend?"
    pref = "I usually avoid steep trails."
    bonus = semantic.conversation_turn_bonus
    assert bonus(q, "self", pref) > bonus(q, "user", "What trails are nearby?")
    assert bonus(q, "user", pref) > bonus(q, "assistant", pref)
    assert bonus("Who won?", "self", pref) == bonus("Who won?", "self", "Another answer.")
    assert bonus("What list did you send?", "unknown", pref) == 0

    def rank(query, pairs, **kwargs):
        assert "glacier" in dict(pairs)["response"]
        assert "Map the ridge" in dict(pairs)["response"]
        return [(rid, 1.0) for rid, _ in pairs]

    monkeypatch.setattr(semantic, "rerank_candidates", rank)
    turns = {
        "prompt": ("user", "", "Map the ridge", ""),
        "response": (
            "assistant",
            "",
            "Details. " * 250 + "The glacier lies east.",
            "Map the ridge",
        ),
    }
    scored = standard_benchmarks._rerank_chat_turns(
        "Where was the glacier you described?",
        list(turns),
        turns,
        dict.fromkeys(turns, 0),
        None,
        None,
    )
    assert scored[0][0] == "response"


def test_event_date_survives_reranking_without_discounting_recording_date() -> None:
    now = 20_000 * DAY_MS + DAY_MS // 2
    window = parse_temporal_window("What did I do two weeks ago?", now)
    assert window is not None
    event = "We went sailing two weeks ago."
    assert turn_time_proximity(event, now, window) == 1
    assert turn_time_proximity("We went sailing.", now - 14 * DAY_MS, window) == 1
    assert turn_time_proximity("We went sailing.", now, window) < 0.2
    bonus = semantic.conversation_turn_bonus
    assert bonus("When?", "self", event, recorded_ms=now, window=window) > bonus(
        "When?", "self", event
    )
    direct = semantic.dialogue_evidence_bonus
    assert (
        direct("When?", event)
        > direct("When?", "We went sailing together.")
        > direct("When?", "Did we sail?")
    )


def test_direct_answers_resist_reactions_and_unrelated_photos() -> None:
    bonus = semantic.dialogue_evidence_bonus
    query = "Which lane was closed?"
    answer = bonus(query, "The left lane was closed.")
    assert answer == bonus(query, "I love it!", has_attachment=True) == 0
    assert answer > bonus(query, "Wow, that's surprising!")
    assert answer > bonus(query, "Was the right lane closed?")
    assert bonus("What did the guide ask?", "Which lane was closed?") == 0
    assert bonus("How did the guide react?", "Wow, that's surprising!") == 0
    assert bonus("What did the photo show?", "Look!", has_attachment=True) > answer
    assert bonus("Which route might suit us?", "We hike every weekend.", open_inference=True) > 0
    assert bonus("Which route might suit us?", "I love it!", open_inference=True) == 0


def test_temporal_order_is_distinct_from_incidental_time_words() -> None:
    bonus = semantic.conversation_turn_bonus
    dated = "I submitted it yesterday."
    plain = "I submitted it."
    for query in ("Which came first?", "How many visits before approval?", "When was it filed?"):
        assert bonus(query, "self", dated) > bonus(query, "self", plain)
    for query in ("Who approved my first drawing?", "What color was the door after painting?"):
        assert bonus(query, "self", dated) == bonus(query, "self", plain)
        assert semantic.dialogue_evidence_bonus(query, dated) == 0


def test_assistant_attribution_and_quantity_evidence() -> None:
    bonus = semantic.conversation_turn_bonus
    shared = bonus("Remind me of our previous chat.", "assistant", "Summary")
    explicit = bonus("What did you explain?", "assistant", "Summary")
    assert 0 < shared < explicit
    for query, value in (
        ("What time did the train arrive?", "At 07:35."),
        ("What percentage was refunded?", "It was 12%."),
        ("What year was the archive opened?", "In 1998."),
        ("How much money did I spend?", "About 20 euros."),
        ("早上几点到的？", "早上8点。"),
    ):
        assert bonus(query, "user", value) > bonus(query, "user", "There were 12 entries.")
        assert bonus(query, "assistant", value) == 0
    assert bonus("How many routes?", "self", "Three.") > bonus("Which route?", "self", "Three.")


def test_partial_turn_metadata_uses_raw_text_without_inventing_authority(monkeypatch) -> None:
    def rank(query, pairs, **kwargs):
        assert "Original note" in dict(pairs)["partial"]
        return [(rid, 1.0) for rid, _ in pairs]

    monkeypatch.setattr(semantic, "rerank_candidates", rank)
    raw = {"partial": "Original note", "known": "Recorded note"}
    metadata = {"known": ("user", "", "Recorded note", "")}
    ranked = standard_benchmarks._rerank_chat_turns(
        "Which note?", ["partial", "known", "absent"], metadata, {}, None, None, raw_to_text=raw
    )
    assert ranked[0][0] == "known"
    reader, _ = standard_benchmarks.pack_longmemeval_e2e_context(
        qid="example",
        question="Which note?",
        q_date="",
        q_date_ms=0,
        answer="",
        qtype="recall",
        is_abs=False,
        ranked_sessions=["session"],
        ranked_turns=["partial"],
        sess_ids=["session"],
        sess_dates=[""],
        sess_to_raw_ids={"session": ["known", "partial", "absent"]},
        raw_to_sess={},
        raw_to_meta=metadata,
        raw_to_text=raw,
        gold_sess_ids=set(),
        gold_turn_ids=set(),
    )
    assert "unknown: Original note" in reader["context_text"]


def test_length_batches_preserve_score_assignment_and_stable_ties(monkeypatch) -> None:
    class Model:
        def rerank(self, query, docs, *, batch_size):
            assert docs == ["a", "bb", "cccc"]
            return [1, 3, 1]

    monkeypatch.setattr(semantic, "reranker_available", lambda: True)
    monkeypatch.setattr(semantic, "get_reranker", lambda *_: Model())
    assert semantic.rerank_candidates(
        "query", [("long", "cccc"), ("short", "a"), ("best", "bb")]
    ) == [("best", 3), ("long", 1), ("short", 1)]


def test_contextual_shortlist_scores_tails_and_keeps_supporting_reply(monkeypatch) -> None:
    ids = [f"raw{i}" for i in range(30)]
    turns = {key: f"Guide: item {key}" for key in ids}
    turns["reply"] = "Guide: I completed the checklist."

    class Store:
        def search_context(self, *args, **kwargs):
            return {"raw_matches": [{"id": key} for key in ids]}

    def rank(query, pairs, **kwargs):
        docs = dict(pairs)
        assert set(ids[:28]) <= docs.keys()
        assert "item raw0" in docs["reply"]
        return [(key, 6.0 if key in ("raw0", "reply") else -6.0) for key in docs]

    monkeypatch.setattr(semantic, "reranker_available", lambda: True)
    monkeypatch.setattr(semantic, "rerank_candidates", rank)
    ranked, _ = standard_benchmarks._retrieve_locomo_ranked(
        Store(),
        question="List completed tasks",
        mode="raw",
        top_k=10,
        raw_to_dia={key: key for key in ids},
        dia_to_text=turns,
        ep_to_dias={"first": ["raw0", "reply"], "second": ids[1:]},
        dia_to_next={"raw0": "reply"},
        dia_to_prev={"reply": "raw0"},
        use_semantic=True,
        use_reranker=True,
    )
    assert set(ranked[:2]) == {"raw0", "reply"}
