"""A real recording ID cannot justify inventing a due date in an otherwise accurate promise."""

import datetime
import json

import pytest

from context_hub.audio_curation import save_audio_moments, transcript_hash
from context_hub.dream_runner import _apply_structured_dream_payload, prepare_daily_dream_brief
from context_hub.mobile_export import export_mobile_snapshot
from context_hub.models import now_ms
from context_hub.store import HubStore, HubStoreError

ORIGINAL = "我会寄出这份样品。"


@pytest.fixture
def hub(tmp_path):
    store = HubStore(tmp_path / "hub")
    try:
        yield store
    finally:
        store.close()


def add(hub, text=ORIGINAL, *, zone="Asia/Shanghai", when=None):
    t = when or now_ms() - 30_000
    return hub.ingest_event(
        dict(
            source="voice",
            kind="transcript_segment",
            actor="self",
            t_start=t,
            t_end=t + 12_000,
            context={"capture_mode": "manual", "time_zone": zone},
            content={"text": text, "spans": [{"text": text, "start": 0, "end": 5}]},
            provenance={"connector": "voice-test", "source_id": "sample"},
            privacy={"tier": "shareable"},
        )
    )["event"]["id"]


def task(eid, body=ORIGINAL, title="寄样品"):
    return dict(kind="commitment", title=title, body=body, evidence_ids=[eid])


@pytest.mark.parametrize(
    "source,claim",
    [
        (ORIGINAL, "明天寄出样品"),
        ("周二寄样品。", "周四寄样品"),
        ("星期二寄样品。", "下星期二寄样品"),
        ("我明早寄样品。", "后天寄样品"),
        ("周三八点寄样品。", "周三九点寄样品"),
        ("下午三点寄样品。", "上午三点寄样品"),
        ("我定在3月1号出发。", "3月11号出发"),
        ("I will send the samples.", "Send the samples by tomorrow"),
        ("I will send samples next Tuesday.", "Send samples next Friday"),
        ("I will send samples at 13:00.", "Send samples at 14:00"),
        ("Ship by 2026-01-03.", "Ship by 2026-01-04"),
    ],
)
def test_ungrounded_dates_remain_proposals_even_with_a_real_id(hub, source, claim):
    eid = add(hub, source)
    result = hub.commit_curation_batch(dict(curator_agent="local", memories=[task(eid, claim)]))
    assert not hub.list_memories(agent=True)
    assert len(result["committed"]["pending_review"]) == 1
    assert hub.get_raw(eid)["body_text"] == source


def test_daily_prompt_cannot_rewrite_date_via_metadata(hub, tmp_path):
    key = add(hub)
    brief = prepare_daily_dream_brief(hub, allow_local_only=False, expand_on_empty=False)
    _apply_structured_dream_payload(
        hub,
        brief=brief,
        curator_agent="autodream:test",
        allow_local_only=False,
        parsed=dict(
            memories=[task(key, title="下周六寄样品")],
            decisions=[
                dict(topic="交付", project="test", statement="周一交付", evidence_ids=[key])
            ],
            user_profile=dict(static_traits=["周三寄出样品"], evidence_ids=[key]),
            audio_moments=[dict(evidence_id=key, verbatim_quote=ORIGINAL, headline="明天寄出")],
        ),
    )
    assert brief["pending_review"] == 1
    assert not hub.list_memories(agent=True)
    assert not hub.list_decisions(agent=True)
    assert not hub.get_user_profile(agent=True)
    root = tmp_path / "phone"
    export_mobile_snapshot(hub, root)
    assert not json.loads((root / "memory_v2.json").read_text())["commitments"]
    payload = json.loads(next((root / "timeline").glob("*.json")).read_text())
    assert "明天" not in json.dumps(payload, ensure_ascii=False)
    assert "样品" in json.dumps(payload, ensure_ascii=False)


def test_existing_overlay_with_a_faithful_quote_and_false_calendar_is_ignored(hub, tmp_path):
    key = add(hub)
    output = tmp_path / "phone"
    assert (
        save_audio_moments(
            hub,
            dict(
                audio_moments=[
                    dict(evidence_id=key, verbatim_quote=ORIGINAL, headline="准备寄样品"),
                ]
            ),
            {key},
        )
        == 1
    )
    path = next((hub.data_dir / "mobile_narratives").glob("*.json"))
    doc = json.loads(path.read_text())
    item = doc["scenes"][0]["moments"][0]
    assert item["transcript_hash"] == transcript_hash(ORIGINAL)
    item["summary"] = "下周三去寄出"
    doc["nightly_closing"] = "周四就能送达"
    path.write_text(json.dumps(doc))
    export_mobile_snapshot(hub, output)
    day = json.loads(next((output / "timeline").glob("*.json")).read_text())
    assert "周三" not in json.dumps(day, ensure_ascii=False)
    assert "周四" not in json.dumps(day, ensure_ascii=False)
    assert "寄出" in json.dumps(day, ensure_ascii=False)


@pytest.mark.parametrize(
    "zone,expected", [("Asia/Shanghai", "2028-03-01"), ("America/Los_Angeles", "2028-02-29")]
)
def test_relative_dates_use_recorders_calendar_not_host_or_current_day(hub, zone, expected):
    t = datetime.datetime(2028, 2, 28, 19, tzinfo=datetime.UTC)
    text = "明天我会寄出样品。"
    eid = add(hub, text, zone=zone, when=int(t.timestamp() * 1000))
    wrong = "2028-03-01" if expected == "2028-02-29" else "2028-02-29"
    with pytest.raises(HubStoreError, match="date"):
        hub.remember_from_agent(**task(eid, text, wrong + " 寄样"))
    saved = hub.remember_from_agent(**task(eid, text, expected + " 寄样"))
    assert saved["memory"]["body"] == text
    assert expected in hub.list_memories(agent=True)[0]["title"]


def test_whole_week_does_not_support_a_specific_deadline_or_decision(hub):
    key = add(hub, "下周安排寄样品。")
    with pytest.raises(HubStoreError, match="date"):
        hub.commit_curation_batch(
            dict(
                curator_agent="local",
                decisions=[
                    dict(
                        topic="下周五交付",
                        statement="寄样品",
                        project="shipping",
                        evidence_ids=[key],
                    )
                ],
            )
        )
    assert not hub.list_decisions(agent=True)
    assert (
        hub.save_manual_memory(task(key, "本人已确认周五交付。"))["body"] == "本人已确认周五交付。"
    )
