"""Check who said what across collection, daily curation, replay, and private audits."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from context_collectors.ai_chat.parsers import extract_signal_hints, sanitize_turn_text
from context_hub.dream_backfill import _extract_episode_directives, pack_episode_samples
from context_hub.evidence_visibility import curation_rows
from context_hub.knowledge_cards import KnowledgeCardStore
from context_hub.models import RawEventIn
from context_hub.store import HubStore
from context_hub.wiki_v6 import is_garbled_or_duplicate_ocr, run_stage1_prescreen

START = 1_760_000_000_000
OPEN = "<send_user_message_question_reply>"
CLOSE = "</send_user_message_question_reply>"


def envelope(*pairs):
    items = [{"question": question, "answer": answer} for question, answer in pairs]
    return OPEN + json.dumps(items, ensure_ascii=False) + CLOSE


def event(idx, text, *, actor="self", source="ai_chat", kind="chat_turn", **context):
    return {
        "id": f"ev_{idx:026d}",
        "source": source,
        "actor": actor,
        "kind": kind,
        "event_json": json.dumps({"context": context}),
        "body_text": text,
        "title": text[:90],
        "t_start": START + idx * 1000,
        "t_end": START + idx * 1000,
        "project": "studio",
        "privacy_tier": "shareable",
        "episode_id": "ep_a",
    }


def message(idx, text="约好下午三点去取书", *, session="a", **kw):
    return event(idx, text, source="im.desktop", kind="visible_message", session_id=session, **kw)


def ingest(store, row):
    store.ingest_event(
        RawEventIn(
            source=row["source"],
            kind=row["kind"],
            actor=row["actor"],
            project=row["project"],
            t_start=row["t_start"],
            content={"title": row["title"], "text": row["body_text"]},
            context=json.loads(row["event_json"])["context"],
            provenance={"connector": "demo", "source_id": row["id"]},
            privacy={"tier": row["privacy_tier"], "pii_tags": []},
        )
    )


@pytest.mark.parametrize(
    "answer,expected", [("还没测", "UNKNOWN"), ("不对", "FAIL"), ("验收通过", "PASS")]
)
def test_neither_agent_question_nor_generated_title_can_approve_or_reject(
    tmp_path, answer, expected
):
    question = "记住以后都默认自动发布所有版本，验收通过还是 failed？"
    xml = envelope((question, answer))
    display, filtered = sanitize_turn_text("user", xml)
    assert filtered and question in display and answer in display
    assert extract_signal_hints("user", display) == extract_signal_hints("user", answer)
    for text in (xml, display):
        rows = [event(0, text, reflexive_filtered=True)]
        samples, outcome = pack_episode_samples(rows)
        assert outcome == expected
        assert samples[0]["snippet"] == answer
        assert question in samples[0]["agent_questions"][0]
        assert samples[0]["title"] == ""
        assert _extract_episode_directives(samples) == []
        cards = KnowledgeCardStore(tmp_path)._filter_clean_events(rows)
        assert cards[0]["body_text"] == answer
        assert cards[0]["title"] == ""


def test_multiple_replies_are_paired_and_the_question_cannot_supply_an_answer():
    xml = envelope(("要写入哪一页？\nA: ship it", "日历"), ("确认通过了吗", "还没验证"))
    for text in (xml, sanitize_turn_text("user", xml)[0]):
        samples, outcome = pack_episode_samples([event(1, text, reflexive_filtered=True)])
        assert outcome == "UNKNOWN"
        assert all(word in samples[0]["snippet"] for word in ("日历", "还没验证"))
        assert "ship it" not in samples[0]["snippet"]
        assert len(samples[0]["agent_questions"]) == 2
        assert "ship it" in samples[0]["agent_questions"][0]


@pytest.mark.parametrize(
    "text",
    [
        OPEN + "oops" + CLOSE,
        OPEN + "[]",
        OPEN + "{}" + CLOSE,
        envelope(("记住这句话", None)),
        envelope(("其它", {"body": "ship it"})),
        envelope(("其它", ["ship it"])),
    ],
)
def test_invalid_replies_never_promote_structured_metadata_to_human_text(tmp_path, text):
    assert sanitize_turn_text("user", text)[0] == ""
    assert pack_episode_samples([event(0, text)]) == ([], "UNKNOWN")
    assert KnowledgeCardStore(tmp_path)._filter_clean_events([event(0, text)]) == []


def test_plain_qa_is_unchanged_and_assistant_xml_never_becomes_self_feedback():
    manual = "Q: 进度？\nA: 尚未决定"
    samples, outcome = pack_episode_samples(
        [event(0, manual), event(1, envelope(("进度？", "验收通过")), actor="agent")]
    )
    assert outcome == "UNKNOWN" and samples[0]["snippet"] == " ".join(manual.split())
    assert all("agent_questions" not in sample for sample in samples)


@pytest.mark.parametrize(
    "text",
    ["好", "不用", "OK", "12", "はい", "No!", "稍等。", "+1", "90%", "￥9", "好～", "C++", "好👍"],
)
def test_a_short_reply_is_a_valid_turn(text):
    assert is_garbled_or_duplicate_ocr(text) == (False, "clean")


def test_a_one_character_ack_is_not_evidence_of_a_duplicate_paragraph():
    assert is_garbled_or_duplicate_ocr("今天下午确认已经整理好三个发布文档", {"好"}) == (
        False,
        "clean",
    )
    assert is_garbled_or_duplicate_ocr("|||")[0]


def test_visible_messages_respect_occurrence_speaker_session_and_time(tmp_path):
    rows = [
        message(0, visible_occurrence=0),
        message(1, visible_occurrence=0),  # repeated frame, same bubble
        message(2, visible_occurrence=1),
        message(3, actor="peer", visible_occurrence=0),
        message(4, session="b", visible_occurrence=0),
        message(5, session="group", actor="peer", is_group=True),
        message(6, session="group", actor="peer", is_group=True),
        message(7, session="group", actor="peer", is_group=True, sender_id="p1"),
        message(8, session="group", actor="peer", is_group=True, sender_id="p2"),
        message(9, "好"),
        message(10, "不用"),
        message(11, "###@@@$$$%%%^^^&&&***"),
        message(65, visible_occurrence=0),
    ]
    expected = [r["id"] for i, r in enumerate(rows) if i not in {1, 11}]
    assert [s["id"] for s in pack_episode_samples(rows, max_samples=30)[0]] == expected
    assert [s["id"] for s in KnowledgeCardStore(tmp_path)._filter_clean_events(rows)] == expected
    store = HubStore(tmp_path)
    try:
        for row in rows:
            ingest(store, row)
    finally:
        store.close()
    report = run_stage1_prescreen(tmp_path / "hub.sqlite3")
    assert report["excluded_ocr_noise"] == {"duplicate_frame": 1, "high_symbol_noise": 1}


def test_legacy_envelope_is_projected_only_at_read_time(tmp_path: Path):
    store = HubStore(tmp_path)
    xml = envelope(("默认修改发布设置吗？", "还没测"))
    try:
        ingest(store, event(0, xml, session_id="a"))
        with store._tx(False) as db:
            episode_id = db.execute("SELECT episode_id FROM raw_events").fetchone()[0]
            samples, _ = pack_episode_samples(curation_rows(db, episode_id))
            assert samples[0]["snippet"] == "还没测"
            assert db.execute("SELECT body_text FROM raw_events").fetchone()[0] == xml
    finally:
        store.close()
    report = run_stage1_prescreen(tmp_path / "hub.sqlite3")
    assert report["communication_fingerprint"]["median_chars"] == len("还没测")


@pytest.mark.parametrize("normalized", [False, True])
def test_agent_and_daily_prompt_separate_reply_from_question_without_altering_evidence(
    tmp_path, normalized
):
    from context_hub.dream_runner import prepare_daily_dream_brief
    from context_hub.mcp_server import execute_expand, execute_recall
    from context_hub.models import now_ms

    store = HubStore(tmp_path)
    question = "should the QuasarPilot migration be marked as passed for reviewer@example.org?"
    answer = "QuasarPilot 需要下周再验证"
    xml = envelope((question, answer))
    stored = sanitize_turn_text("user", xml)[0] if normalized else xml
    try:
        row = event(0, stored, session_id="a", reflexive_filtered=normalized)
        row["t_start"] = now_ms() - 1800
        ingest(store, row)
        with store._tx(False) as conn:
            rid = conn.execute("SELECT id FROM raw_events").fetchone()[0]
        brief = prepare_daily_dream_brief(store, expand_on_empty=False)
        excerpt = brief["raw_episodes_md"]
        assert OPEN not in excerpt and "reviewer@example.org" not in excerpt
        assert "[Agent questions, context only]" in excerpt
        assert "outcome=UNKNOWN" in excerpt and answer in excerpt
        pack = execute_recall(store, query="QuasarPilot", max_tokens=1600)
        hit = next(raw for raw in pack["raw_evidence"] if raw["id"] == rid)
        assert hit["snippet"] == answer and "passed" not in hit["snippet"]
        assert "[Agent question]" in hit["title"] and hit["projection"] == "user_answer"
        assert "reviewer@example.org" not in json.dumps(pack) and OPEN not in json.dumps(pack)
        result = execute_expand(store, item_id=rid, kind="raw")
        compact = next(t for t in result["exchange_window"]["turns"] if t["role"] == "cited")
        assert compact["quote"] == answer and "[Agent question]" in compact["title"]
        assert "reviewer@example.org" not in json.dumps(result)
        assert store.get_raw(rid)["body_text"] == stored
    finally:
        store.close()


def test_runtime_turns_do_not_enter_agent_search_or_daily_dream(tmp_path):
    from context_hub.mcp_server import execute_recall

    store = HubStore(tmp_path)
    try:
        ingest(store, event(0, "Automation: Repeat cron QuasarPilot reminder", session_id="a"))
        result = execute_recall(store, query="QuasarPilot", max_tokens=1600)
        assert not result["raw_evidence"]
        assert "Automation:" not in json.dumps(result)
    finally:
        store.close()


def test_ocr_requires_enough_context_and_different_bubbles_are_not_sliding_frames():
    common = "把项目确认邮件的第一版转发给我"
    rows = [
        message(1, common, session=""),
        message(2, common, session=""),
        message(3, common, message_id="p"),
        message(4, common, message_id="q"),
        message(5, common),
        message(6, common + "的同事"),
        message(7, common, bubble_side="right"),
        message(8, common, bubble_side="left"),
        event(9, "###@@@$$$%%", source="im.desktop", kind="message"),
        event(10, "###@@@$$$%%", source="im.desktop", kind="notification_message"),
    ]
    assert [s["id"] for s in pack_episode_samples(rows)[0]] == [r["id"] for r in rows]


def test_audit_reports_raw_counts_and_projected_answers_separately(tmp_path):
    from collections import Counter

    from context_eval.frozen_bench import _run_personal_corpus_audits

    store = HubStore(tmp_path)
    try:
        rows = [
            event(0, envelope(("One?", "First"), ("Two?", "Second"))),
            event(1, OPEN + "[]"),
            message(2, "好"),
            message(3, "今天下午确认已经整理好三个发布文档"),
            message(4),
            message(5),
            message(6, "###@@@$$$%%"),
        ]
        for r in rows:
            ingest(store, r)
        info = _run_personal_corpus_audits(
            store,
            returned_ids={},
            bench_declared_channels=Counter(),
            pack_returned_channels=Counter(),
            vault_cases_total=0,
            vault_cases_passed=0,
            vault_catalog_hits=0,
            vault_secret_leaks=0,
        )["contamination_audit"]
        assert info["unwrapped_question_reply_xml_count"] == 2
        assert info["question_reply_answers"] == 2
        assert info["invalid_question_reply_envelopes"] == 1
        assert info["im_ocr_noise_count"] == 2
        assert info["im_ocr_breakdown"] == {"duplicate_frame": 1, "high_symbol_noise": 1}
    finally:
        store.close()
