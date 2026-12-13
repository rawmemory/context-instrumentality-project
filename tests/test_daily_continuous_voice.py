"""Daily review must reach the entire recording even with a lossy text planner."""

from __future__ import annotations

import pytest

from context_hub.dream_runner import (
    _apply_structured_dream_payload,
    _build_planned_episodes_markdown,
    _build_stage2_synthesis_prompt,
    _validate_extraction_plan,
    _validate_stage1_digest,
    prepare_daily_dream_brief,
)
from context_hub.models import now_ms
from context_hub.store import HubStore


@pytest.fixture
def hub(tmp_path):
    store = HubStore(tmp_path / "hub")
    try:
        yield store
    finally:
        store.close()


def record(store, count, *, marked=(), session="all-day", tier="shareable"):
    start = now_ms() - (count + 2) * 600_000
    result = {}
    with store.batch_write():
        for i in range(count):
            t = start + i * 600_000
            text = f"我来核对第{i + 1}份样品清单。"
            event = store.ingest_event(
                dict(
                    source="voice",
                    kind="transcript_segment",
                    actor="unknown",
                    t_start=t,
                    t_end=t + 599_999,
                    privacy={"tier": tier},
                    provenance={"connector": "test.voice", "source_id": f"{session}-{i}"},
                    context={
                        "session_id": session,
                        "capture_mode": "always_on",
                        "source_device": "iphone",
                        "markers": [{"offset": 1}] if i in marked else [],
                    },
                    content={
                        "text": text,
                        "spans": [{"start": 0, "end": 5, "text": text, "speaker_slot": 1}],
                    },
                )
            )["event"]
            result[event["id"]] = text
    return result


def prepare(store):
    return prepare_daily_dream_brief(store, expand_on_empty=False)


def apply(store, pack, outputs):
    return _apply_structured_dream_payload(
        store, parsed=outputs, brief=pack, curator_agent="autodream:test", allow_local_only=False
    )


def test_ten_hours_reach_one_daily_review_in_clock_order(hub):
    records = record(hub, 60, marked=[17, 33, 58])
    pack = prepare(hub)
    assert len(pack["episode_ids"]) == 1
    samples = pack["episodes_packed"][0]["samples"]
    assert [s["id"] for s in samples] == list(records)
    assert all(s["review_hint"] and s["snippet"] == records[s["id"]] for s in samples)


@pytest.mark.parametrize("action", ["skip_noise", "summarize_light"])
def test_text_planner_cannot_discard_voice_attribution(action, hub):
    records = record(hub, 11, marked=[8])
    pack = prepare(hub)
    (ep,) = pack["episode_ids"]
    requested = {
        "execution_strategy": "skip_low_signal",
        "episode_plan": [{"episode_id": ep, "action": action}],
    }
    plan = _validate_extraction_plan(requested, brief=pack, skill_policy={}, available_models=[])
    assert plan["execution_strategy"] == "single_lightweight"
    extracted = _build_planned_episodes_markdown(pack, plan)
    assert all(k in extracted and text in extracted for k, text in records.items())


def test_digest_does_not_require_model_to_select_voice_as_a_top_four_text_excerpt(hub):
    records = record(hub, 12, marked=[7])
    pack = prepare(hub)
    (ep,) = pack["episode_ids"]
    s1 = _validate_stage1_digest(
        {"episodes": [dict(episode_id=ep, signal_score=1, key_evidence_ids=list(records)[:1])]},
        pack,
    )
    assert s1["pending_voice_review"] and not s1["high_signal_episodes"]
    prompt = _build_stage2_synthesis_prompt(pack, s1)
    assert all(k in prompt and text in prompt for k, text in records.items())
    assert prompt.count("turns=S1[") == len(records)
    assert all(prompt.count(f"Voice excerpt `{k}`") == 1 for k in records)


def test_marked_notes_are_first_in_bounded_batch_and_partial_review_cannot_retire_whole_day(hub):
    records = record(hub, 84, marked=range(84))
    pack = prepare(hub)
    (ep,) = pack["episode_ids"]
    first = set(pack["valid_evidence_ids"])
    assert 0 < len(first) <= 64
    out = dict(
        episodes=[
            dict(episode_id=ep, title="已整理", summary="前半段完成", evidence_ids=list(first))
        ],
        audio_attributions=[
            dict(evidence_id=k, verdict="personal_note", quote=records[k]) for k in first
        ],
    )
    apply(hub, pack, out)
    again = prepare(hub)
    second = set(again["valid_evidence_ids"])
    assert second == set(records) - first
    assert not second.intersection(first)
    assert all(hub.get_raw(k)["context"]["speaker_assessment"] == "personal_note" for k in first)
    assert all("speaker_assessment" not in hub.get_raw(k)["context"] for k in second)


def test_sparse_bookmarks_survive_overflow_and_claims_cannot_reach_the_unsampled(hub):
    records = record(hub, 150, marked=[15, 42, 92, 133])
    pack = prepare(hub)
    chosen = set(pack["valid_evidence_ids"])
    assert len(chosen) <= 64
    assert {list(records)[i] for i in (15, 42, 92, 133)} <= chosen
    hidden = next(k for k in records if k not in chosen)
    apply(
        hub,
        pack,
        dict(
            audio_attributions=[dict(evidence_id=k, verdict="uncertain") for k in records],
            memories=[
                dict(kind="fact", title="不能写", body=records[hidden], evidence_ids=[hidden])
            ],
        ),
    )
    assert not hub.list_memories()
    assert "speaker_assessment" not in hub.get_raw(hidden)["context"]
    seen = chosen.copy()
    for _ in range(4):
        pack = prepare(hub)
        batch = set(pack["valid_evidence_ids"])
        if not batch:
            break
        assert len(batch) <= 64 and not seen.intersection(batch)
        apply(
            hub,
            pack,
            dict(audio_attributions=[dict(evidence_id=k, verdict="uncertain") for k in batch]),
        )
        seen.update(batch)
    assert seen == set(records)


def test_personal_review_is_consumed_once_even_in_mixed_ambient_episode(hub):
    records = record(hub, 4, marked=[2])
    pack = prepare(hub)
    personal = list(records)[2]
    apply(
        hub,
        pack,
        dict(
            audio_attributions=[
                dict(
                    evidence_id=k,
                    verdict="personal_note" if k == personal else "ambient_media",
                    quote=text,
                )
                for k, text in records.items()
            ],
            memories=[
                dict(
                    kind="commitment",
                    title="样品检查",
                    body=records[personal],
                    evidence_ids=[personal],
                )
            ],
        ),
    )
    assert len(hub.list_memories()) == 1
    assert not set(records).intersection(prepare(hub)["valid_evidence_ids"])
    hub.verify_voice_transcript(personal, verified=True, verified_text="我改在周四核对清单。")
    assert personal in prepare(hub)["valid_evidence_ids"]


def test_partial_batch_keeps_deferred_voice_out_of_generated_titles(hub):
    # The first turn is not part of the marked review. Its text cannot be used for the title.
    rows = record(hub, 72, marked=range(1, 72))
    pack = prepare(hub)
    key = next(iter(rows))
    assert key not in pack["valid_evidence_ids"]
    assert rows[key] not in pack["raw_episodes_md"]


def late_note(hub, *, marker, prefix="本次讨论仅供参考。", slot=1):
    t = now_ms() - 3600_000
    note = "我周四把样品送去装订。"
    spans = [
        {"text": f"{i}号资料暂缓处理。", "start": i * 3, "end": i * 3 + 2, "speaker_slot": slot}
        for i in range(125)
    ]
    spans.insert(0, dict(text=prefix, start=0, end=1, speaker_slot=slot))
    spans.append(dict(text=note, start=480.3, end=484.5, speaker_slot=1))
    body = " ".join(s["text"] for s in spans)
    key = hub.ingest_event(
        dict(
            source="voice",
            kind="transcript_segment",
            actor="unknown",
            t_start=t,
            t_end=t + 600_000,
            privacy={"tier": "shareable"},
            provenance={"connector": "record-for-agent/icloud-drive", "source_id": "phone-1"},
            context={
                "session_id": "continuous",
                "capture_mode": "always_on",
                "source_device": "iphone",
                "duration_seconds": 600,
                "markers": [marker],
            },
            content={"title": "标题 " + prefix, "text": body, "spans": spans},
        )
    )["event"]["id"]
    return key, note


@pytest.mark.parametrize("with_narrative", [False, True])
def test_late_phone_highlight_reaches_curator_and_exact_replay_position(
    hub, tmp_path, with_narrative
):
    import json

    from context_hub.mobile_export import export_mobile_snapshot

    key, note = late_note(hub, marker={"kind": "highlight", "offsetSeconds": 484.6})
    pack = prepare(hub)
    sample = pack["episodes_packed"][0]["samples"][0]
    assert note in sample["snippet"] and "S1[" in sample["review_hint"]
    assert "本次讨论仅供参考" not in pack["raw_episodes_md"]
    apply(
        hub,
        pack,
        dict(
            audio_attributions=[dict(evidence_id=key, verdict="personal_note", quote=note)],
            audio_moments=[dict(evidence_id=key, headline="装订", verbatim_quote=note)]
            if with_narrative
            else [],
            memories=[dict(kind="commitment", title="送样品", body=note, evidence_ids=[key])],
        ),
    )
    assert len(hub.list_memories()) == 1
    export_mobile_snapshot(hub, tmp_path / "mobile")
    day = json.loads(next((tmp_path / "mobile" / "timeline").glob("*.json")).read_text())
    hit = day["scenes"][0]["moments"][0]
    assert hit["verbatim_quote"] in note and "装订" in hit["verbatim_quote"]
    assert hit["audio_anchor"]["offset_seconds"] == 480.3
    assert hit["audio_anchor"]["duration_seconds"] == 4.2


@pytest.mark.parametrize(
    "marker",
    [
        {},
        {"offsetSeconds": True},
        {"offsetSeconds": -5},
        {"offsetSeconds": 9999},
        {"anything": "highlight"},
        {"offsetSeconds": 450},
    ],
)
def test_invalid_or_distant_marker_cannot_attribute_a_different_sentence(hub, marker):
    key, note = late_note(hub, marker=marker, prefix="我打算换一条路线。")
    pack = prepare(hub)
    sample = pack["episodes_packed"][0]["samples"][0]
    assert "personal_note" not in sample["review_hint"]
    apply(
        hub,
        pack,
        dict(
            audio_attributions=[
                dict(evidence_id=key, verdict="personal_note", quote="我打算换一条路线。")
            ],
            memories=[dict(kind="commitment", title="路线", body="换条路线", evidence_ids=[key])],
        ),
    )
    assert not hub.list_memories()


def test_marker_cannot_hide_broadcast_or_second_speaker_from_an_earlier_part_of_the_clip(hub):
    key, note = late_note(
        hub, marker={"offsetSeconds": 484}, prefix="各位观众好，我给大家演示一下。", slot=2
    )
    pack = prepare(hub)
    if key in pack["valid_evidence_ids"]:
        sample = pack["episodes_packed"][0]["samples"][0]
        assert "personal_note" not in sample["review_hint"]
        apply(
            hub,
            pack,
            dict(
                audio_attributions=[dict(evidence_id=key, verdict="personal_note", quote=note)],
                memories=[dict(kind="commitment", title="装订", body=note, evidence_ids=[key])],
            ),
        )
    assert not hub.list_memories()


def test_an_exact_quote_from_elsewhere_in_the_recording_cannot_override_the_marked_turn(
    hub, tmp_path
):
    import json

    from context_hub.mobile_export import export_mobile_snapshot

    key, note = late_note(hub, marker={"offsetSeconds": 484.1})
    pack = prepare(hub)
    unrelated = "本次讨论仅供参考。"
    apply(
        hub,
        pack,
        dict(
            audio_attributions=[dict(evidence_id=key, verdict="personal_note", quote=note)],
            audio_moments=[dict(evidence_id=key, headline="前言", verbatim_quote=unrelated)],
        ),
    )
    export_mobile_snapshot(hub, tmp_path / "mobile")
    day = json.loads(next((tmp_path / "mobile" / "timeline").glob("*.json")).read_text())
    hit = day["scenes"][0]["moments"][0]
    assert hit["verbatim_quote"] in note
    assert hit["audio_anchor"]["offset_seconds"] == 480.3


@pytest.mark.parametrize("failure", ["missing", "bad_pair", "duplicate"])
def test_a_bad_first_batch_never_starves_unseen_recordings(hub, failure):
    records = record(hub, 150, marked=range(64))
    initial = prepare(hub)
    blocked = set(initial["valid_evidence_ids"])
    assert blocked == set(list(records)[:64])
    assert set(prepare(hub)["valid_evidence_ids"]) == blocked  # A preview is read-only.
    bad = [dict(evidence_id=k, verdict="dialogue", quote_turn=2, reply_turn=1) for k in blocked]
    failures = {"missing": [], "bad_pair": bad, "duplicate": bad * 2}[failure]
    apply(hub, initial, dict(audio_attributions=failures))
    assert not hub.list_memories()

    second = prepare(hub)
    new = set(second["valid_evidence_ids"])
    assert len(new) == 64 and new.isdisjoint(blocked)
    apply(
        hub,
        second,
        dict(audio_attributions=[dict(evidence_id=k, verdict="uncertain") for k in new]),
    )

    third = prepare(hub)
    remaining = set(third["valid_evidence_ids"])
    assert remaining | new | blocked == set(records)
    assert len(remaining) == 64 and new.isdisjoint(remaining)
    assert all("speaker_assessment" not in hub.get_raw(k)["context"] for k in blocked)
    apply(
        hub,
        third,
        dict(audio_attributions=[dict(evidence_id=k, verdict="uncertain") for k in remaining]),
    )
    last = prepare(hub)
    assert set(last["valid_evidence_ids"]) == blocked - remaining
    apply(
        hub,
        last,
        dict(
            audio_attributions=[
                dict(evidence_id=k, verdict="personal_note", quote=records[k])
                for k in blocked - remaining
            ]
        ),
    )
    assert not prepare(hub)["valid_evidence_ids"]


def test_retry_queue_cannot_monopolize_all_recording_sessions(hub):
    earlier = record(hub, 3, session="earlier")
    later = record(hub, 64, session="later", marked=range(64))
    initial = prepare(hub)
    first = set(initial["valid_evidence_ids"])
    assert len(first) == 64
    apply(hub, initial, dict(audio_attributions=[]))
    second = prepare(hub)
    assert set(second["valid_evidence_ids"]) | first == set(earlier) | set(later)


def unanswered(hub):
    with hub._tx(False) as conn:
        return dict(conn.execute("SELECT raw_id, seq FROM voice_review_retries"))


def test_only_live_shown_unchanged_recordings_can_remain_queued(hub):
    records = record(hub, 5, marked=range(5))
    private = set(record(hub, 2, session="never-share", tier="local_only"))
    pack = prepare(hub)
    assert set(pack["valid_evidence_ids"]) == set(records)
    source = [hub.get_raw(k) for k in records]
    apply(
        hub,
        pack,
        dict(audio_attributions=[dict(evidence_id=k, verdict="uncertain") for k in private]),
    )
    assert set(unanswered(hub)) == set(records)
    assert [hub.get_raw(k) for k in records] == source
    changed, hidden, removed, reviewed, omitted = records
    order = unanswered(hub)
    stale = prepare(hub)
    assert unanswered(hub) == order
    hub.verify_voice_transcript(changed, verified_text="我明天要重新核对数量。")
    with pytest.raises(RuntimeError, match="changed"):
        apply(hub, stale, dict(audio_attributions=[]))
    assert unanswered(hub) == {k: v for k, v in order.items() if k != changed}
    hub.update_raw_privacy(hidden, "local_only")
    hub.delete_raw(removed)
    assert unanswered(hub) == {k: order[k] for k in (reviewed, omitted)}
    pack = prepare(hub)
    assert set(pack["valid_evidence_ids"]) == {changed, reviewed, omitted}
    apply(
        hub,
        pack,
        dict(
            audio_attributions=[
                dict(evidence_id=reviewed, verdict="uncertain"),
                dict(evidence_id=changed, verdict="uncertain"),
            ]
        ),
    )
    assert set(unanswered(hub)) == {omitted}
    assert unanswered(hub)[omitted] > order[omitted]
    assert all("speaker_assessment" not in hub.get_raw(k)["context"] for k in private | {hidden})


def test_retry_turn_survives_reopen_and_rolls_back_with_the_curation(hub):
    clips = record(hub, 70, marked=range(70))
    opening = prepare(hub)
    shown = set(opening["valid_evidence_ids"])
    with pytest.raises(RuntimeError, match="simulated crash"), hub.batch_write():
        apply(hub, opening, dict(audio_attributions=[]))
        assert set(unanswered(hub)) == shown
        raise RuntimeError("simulated crash")
    assert not unanswered(hub)
    apply(hub, prepare(hub), dict(audio_attributions=[]))
    db = HubStore(hub.data_dir)
    try:
        after = set(prepare(db)["valid_evidence_ids"])
        assert len(after) == len(shown) == 64
        assert after | shown == set(clips)
        assert set(unanswered(db)) == shown
    finally:
        db.close()


def test_retry_order_applies_before_per_source_session_limit(hub):
    clips = set()
    with hub.batch_write():
        for i in range(86):
            clips.update(record(hub, 1, session=f"separate-{i}"))
    seen = set()
    for _ in range(4):
        pack = prepare(hub)
        batch = set(pack["valid_evidence_ids"])
        assert 0 < len(batch) <= 25
        seen.update(batch)
        apply(hub, pack, dict(audio_attributions=[]))
    assert seen == clips
    assert len(unanswered(hub)) == 86
