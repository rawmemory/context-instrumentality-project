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
