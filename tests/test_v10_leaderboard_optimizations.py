"""Tests for v0.10 Leaderboard Optimizations:
  - Deterministic relative-date anchoring & weekday tagging (`temporal.py`)
  - Zero-leakage LoCoMo `self_curated` Entity-Facet Profile Cards (`self_curator.py`)
  - Multi-hop session-cap diversity & dynamic context packing (`standard_benchmarks.py`, `academic_e2e.py`)
  - Multi-query Agentic Turn-2 retrieval with date anchoring (`academic_e2e.py`)
  - `longmemeval-m` manifest & adapter registration
"""

from __future__ import annotations

import datetime
import json
from pathlib import Path

from context_eval.academic_e2e import (
    _normalize_follow_up_queries,
    fetch_agentic_second_hop_locomo,
    fetch_agentic_second_hop_longmemeval,
    prepare_locomo_e2e_pack,
    prepare_longmemeval_e2e_pack,
)
from context_eval.self_curator import (
    build_self_curated_locomo_artifacts,
    format_entity_profile_for_question,
)
from context_eval.standard_benchmarks import (
    _parse_locomo_datetime_ms,
    evaluate_locomo,
    evaluate_longmemeval,
    iter_json_array,
    load_manifest,
)
from context_hub.temporal import (
    annotate_relative_dates,
    ensure_date_has_weekday,
    extract_event_timestamps_ms,
    format_iso_date_with_weekday,
    parse_temporal_window,
    temporal_proximity_score,
)


def _utc_ms(y: int, m: int, d: int, hh: int = 12) -> int:
    return int(datetime.datetime(y, m, d, hh, 0, tzinfo=datetime.UTC).timestamp() * 1000)


def test_weekday_tagging_and_conv26_q45_friday_before_aug14() -> None:
    """Regression for LoCoMo conv-26#q45: 'last Friday' on Mon 14 Aug 2023 -> 2023-08-11 (Fri), NOT Aug 9."""
    aug14_ms = _parse_locomo_datetime_ms("1:56 pm on 14 August, 2023", 1)
    assert format_iso_date_with_weekday(aug14_ms) == "2023-08-14 (Mon)"
    tagged = ensure_date_has_weekday("1:56 pm on 14 August, 2023", aug14_ms)
    assert tagged == "1:56 pm on 14 August, 2023 (Mon)"
    # Idempotent when weekday already present
    assert ensure_date_has_weekday(tagged, aug14_ms) == tagged

    anchored = annotate_relative_dates(
        "Caroline attended the pride parade last Friday and bought boots yesterday.",
        aug14_ms,
    )
    assert "last Friday [≈ 2023-08-11 (Fri)]" in anchored
    assert "yesterday [≈ 2023-08-13 (Sun)]" in anchored
    # Idempotent: calling twice must not duplicate [≈ ...]
    assert annotate_relative_dates(anchored, aug14_ms) == anchored

    ev_times = extract_event_timestamps_ms("I bought this couch two weeks ago.", aug14_ms)
    assert len(ev_times) == 1
    assert format_iso_date_with_weekday(ev_times[0]) == "2023-07-31 (Mon)"


def test_bilingual_chinese_relative_date_anchoring() -> None:
    ref_ms = _utc_ms(2026, 12, 1)  # Tuesday
    out = annotate_relative_dates("我昨天去看了牙医，3天前买了新键盘。", ref_ms)
    assert "昨天 [≈ 2026-11-30 (Mon)]" in out
    assert "3天前 [≈ 2026-11-28 (Sat)]" in out


def test_ambiguous_last_weekday_covers_both_this_and_previous_week() -> None:
    """Regression for LongMemEval gpt4_468eb064: 'last Tuesday' asked on Thursday must cover BOTH 2d ago and 9d ago."""
    thu_ms = _utc_ms(2023, 5, 25)  # Thursday
    tue_this_week = _utc_ms(2023, 5, 23)  # 2 days ago
    tue_prev_week = _utc_ms(2023, 5, 16)  # 9 days ago
    tw = parse_temporal_window("Who did I meet with during the lunch last Tuesday?", thu_ms)
    assert tw is not None
    assert temporal_proximity_score(tue_this_week, tue_this_week, tw) == 1.0
    assert temporal_proximity_score(tue_prev_week, tue_prev_week, tw) == 1.0


def test_locomo_self_curated_zero_oracle_leakage_and_entity_profile(tmp_path: Path) -> None:
    """`self_curated` must NEVER read dataset `observation` / `session_summary` and must build Entity Profile Cards."""
    sample = {
        "sample_id": "conv-audit",
        "conversation": {
            "session_1_date_time": "1:56 pm on 14 August, 2023",
            "session_1": [
                {
                    "dia_id": "D1:1",
                    "speaker": "Melanie",
                    "text": "I love pottery and camping in the forest. I went swimming last Friday!",
                },
                {
                    "dia_id": "D1:2",
                    "speaker": "Caroline",
                    "text": "That sounds awesome! I painted an abstract sunrise mural yesterday.",
                },
            ],
            "session_2_date_time": "4:00 pm on 20 August, 2023",
            "session_2": [
                {
                    "dia_id": "D2:1",
                    "speaker": "Melanie",
                    "text": "I also finished reading Charlotte's Web and painted a horse with my kids.",
                },
                {
                    "dia_id": "D2:2",
                    "speaker": "Caroline",
                    "text": "I joined a mentoring program for LGBTQ youth.",
                },
            ],
        },
        # Poisoned oracle fields that MUST NOT leak into self_curated mode
        "session_summary": {
            "session_1_summary": "ORACLE_SECRET_SUMMARY_DO_NOT_LEAK",
            "session_2_summary": "ORACLE_SECRET_SUMMARY_2_DO_NOT_LEAK",
        },
        "observation": {
            "session_1_observation": {
                "Melanie": [["ORACLE_SECRET_OBSERVATION_DO_NOT_LEAK", "D1:1"]]
            }
        },
        "qa": [
            {
                "question": "What activities does Melanie partake in?",
                "answer": "pottery, camping, swimming, painting",
                "evidence": ["D1:1", "D2:1"],
                "category": 1,
            },
            {
                "question": "When did Melanie go swimming?",
                "answer": "11 August 2023",
                "evidence": ["D1:1"],
                "category": 2,
            },
        ],
    }

    ds_path = tmp_path / "locomo_audit.json"
    ds_path.write_text(json.dumps([sample]), encoding="utf-8")

    # 1. Direct self-curator artifact check
    dia_to_raw = {"D1:1": "r1", "D1:2": "r2", "D2:1": "r3", "D2:2": "r4"}
    sums, mems, cards = build_self_curated_locomo_artifacts(
        sample,
        conv_idx=0,
        dia_to_raw=dia_to_raw,
        parse_datetime_fn=_parse_locomo_datetime_ms,
        use_llm=False,
        cache_dir=tmp_path / "sc_cache",
    )
    assert len(mems) >= 3
    assert "ORACLE_SECRET" not in json.dumps(sums)
    assert "ORACLE_SECRET" not in json.dumps(mems)
    assert "melanie" in cards
    profile_txt = format_entity_profile_for_question(
        "What activities does Melanie partake in?", cards
    )
    assert "Entity Profile Card: Melanie" in profile_txt
    assert "pottery" in profile_txt.lower()

    # 2. E2E pack check (self_curated, zero oracle leakage + inline date anchor + profile card)
    pack_dir = tmp_path / "pack"
    meta = prepare_locomo_e2e_pack(
        ds_path,
        pack_dir,
        mode="self_curated",
        use_semantic=False,
        use_reranker=False,
        self_curate_cache_dir=tmp_path / "sc_cache",
    )
    assert meta["suite"] == "locomo-self_curated"
    rows = [
        json.loads(line)
        for line in (pack_dir / "reader_inputs.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert len(rows) == 2
    full_blob = "\n".join(r["context_text"] for r in rows)
    assert "ORACLE_SECRET" not in full_blob
    assert "Entity Profile Card: Melanie" in rows[0]["context_text"]
    assert "2023-08-11 (Fri)" in full_blob
    assert "(Mon)" in full_blob

    # 3. Retrieval benchmark adapter supports self_curated
    rep = evaluate_locomo(
        ds_path,
        mode="self_curated",
        use_semantic=False,
        use_reranker=False,
    )
    assert rep.scored_questions == 2
    assert rep.overall["r@5"] == 1.0


def test_agentic_turn2_multi_query_and_longmemeval_m_registration(tmp_path: Path) -> None:
    assert _normalize_follow_up_queries("bookshelf desk") == ["bookshelf desk"]
    assert _normalize_follow_up_queries(["bookshelf", "  Bookshelf ", "sofa", "lamp", "chair"]) == [
        "bookshelf",
        "sofa",
        "lamp",
    ]

    manifest = load_manifest()
    assert "longmemeval-m" in manifest["suites"]
    assert manifest["suites"]["longmemeval-m"]["filename"] == "longmemeval_m_cleaned.json"

    # Run LongMemEval-M adapter & pack + Turn-2 multi-query on bundled smoke fixture
    repo_root = Path(__file__).resolve().parents[1]
    lme_smoke = repo_root / "benchmarks" / "fixtures" / "longmemeval_smoke.json"
    rep = evaluate_longmemeval(
        lme_smoke,
        split_name="longmemeval-m",
        use_semantic=False,
        use_reranker=False,
    )
    assert rep.suite == "longmemeval-m"
    assert rep.scored_questions >= 1

    pack_dir = tmp_path / "lme_pack"
    prepare_longmemeval_e2e_pack(
        lme_smoke,
        pack_dir,
        split_name="longmemeval-m",
        use_semantic=False,
        use_reranker=False,
    )
    rows = [
        json.loads(line)
        for line in (pack_dir / "reader_inputs.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert len(rows) >= 1
    first_row = rows[0]
    assert "(" in first_row["question_date"]

    # Turn-2 multi-query with empty seen list should retrieve unseen sessions cleanly
    extras = fetch_agentic_second_hop_longmemeval(
        lme_smoke,
        {first_row["item_id"]: ([first_row["question"], "session history"], [])},
        use_reranker=False,
        embed_cache_path=tmp_path / "ec.sqlite3",
    )
    assert first_row["item_id"] in extras
    assert "=== Follow-Up Session (" in extras[first_row["item_id"]]

    # LoCoMo Turn-2 multi-query smoke
    locomo_smoke = repo_root / "benchmarks" / "fixtures" / "locomo_smoke.json"
    locomo_data = json.loads(locomo_smoke.read_text(encoding="utf-8"))
    cid = str(locomo_data[0].get("sample_id", 0))
    locomo_extras = fetch_agentic_second_hop_locomo(
        locomo_smoke,
        {f"{cid}#q0": (["pottery camping", "painting horse"], [])},
        mode="self_curated",
        use_reranker=False,
        embed_cache_path=tmp_path / "ec_locomo.sqlite3",
    )
    assert isinstance(locomo_extras, dict)


def test_iter_json_array_limit_and_streaming(tmp_path: Path) -> None:
    arr_path = tmp_path / "arr.json"
    items = [{"id": i, "payload": "x" * 200} for i in range(15)]
    arr_path.write_text(json.dumps(items), encoding="utf-8")
    assert len(list(iter_json_array(arr_path))) == 15
    assert [x["id"] for x in iter_json_array(arr_path, limit=4)] == [0, 1, 2, 3]
