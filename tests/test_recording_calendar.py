"""The captured instant, day and clock must agree on the recorder, Mac and phone."""

import datetime

import pytest

from context_collectors.audio.collector import _build_voice_event
from context_hub.audio_narrative import build_fallback_timeline_days
from context_hub.dream_backfill import pack_episode_samples
from context_hub.voice_calendar import supported_dates

STAMP = int(datetime.datetime(2028, 2, 28, 19, tzinfo=datetime.UTC).timestamp() * 1000)


def capture(**metadata):
    data = _build_voice_event(
        recording_id="sample",
        manifest=dict(id="sample", startedAt=STAMP, endedAt=STAMP + 10_000, **metadata),
        text="明天寄样品。",
        spans=[],
        asr_engine="fixture",
        locale="zh",
        connector="record-for-agent/icloud-drive",
        locator="recording",
    )
    return dict(
        id="ev_fixture",
        title=data.content["title"],
        body_text="明天寄样品。",
        source="voice",
        kind="transcript_segment",
        t_start=STAMP,
        t_end=STAMP + 10_000,
        privacy_tier="shareable",
        actor="self",
        context=data.context,
        event_json=data.model_dump_json(),
    )


@pytest.mark.parametrize(
    "metadata,day,local,offset,expected",
    [
        (dict(timeZoneIdentifier="Asia/Shanghai"), "2028-02-29", "03:00", "+08:00", "2028-03-01"),
        (
            dict(timeZoneIdentifier="America/Los_Angeles"),
            "2028-02-28",
            "11:00",
            "-08:00",
            "2028-02-29",
        ),
        (dict(timeZone="Asia/Shanghai"), "2028-02-29", "03:00", "+08:00", "2028-03-01"),
        (dict(timeZoneIdentifier="UTC"), "2028-02-28", "19:00", "+00:00", "2028-02-29"),
        ({}, "2028-02-28", "19:00", "+00:00", None),
        (dict(timeZoneIdentifier="Invalid/Zone"), "2028-02-28", "19:00", "+00:00", None),
        (
            dict(timeZoneIdentifier="UTC", timeZoneSource="utc_fallback"),
            "2028-02-28",
            "19:00",
            "+00:00",
            None,
        ),
        (dict(timeZoneIdentifier={"bad": ["zone"]}), "2028-02-28", "19:00", "+00:00", None),
    ],
)
def test_day_and_clock_follow_actual_source(metadata, day, local, offset, expected):
    event = capture(**metadata)
    assert event["context"]["time_zone_source"] == ("recorded" if expected else "utc_fallback")
    assert (day[5:] + " " + local) in event["title"]
    days = build_fallback_timeline_days([event])
    assert list(days) == [day]
    assert days[day]["scenes"][0]["moments"][0]["time_label"] == (
        local if expected else local + " UTC"
    )
    samples, _ = pack_episode_samples([event])
    assert samples[0]["time"].startswith(day + " " + local + offset)
    assert ("UTC fallback" in samples[0]["time"]) == (expected is None)
    dates = supported_dates(event)
    assert dates == ({"明天", expected} if expected else {"明天"})


def test_daylight_saving_transition_and_different_local_clocks_do_not_merge():
    first = capture(timeZoneIdentifier="America/Los_Angeles")
    second = capture(timeZoneIdentifier="America/Denver")
    second.update(id="ev_second", t_start=STAMP + 30_000, t_end=STAMP + 42_000)
    (day,) = build_fallback_timeline_days([first, second]).values()
    assert [sc["moments"][0]["time_label"] for sc in day["scenes"]] == ["11:00", "12:00"]
    # A 23-hour local day still ends at midnight. Absolute +24h would skip a day.
    first["t_start"] = int(
        datetime.datetime(2026, 3, 8, 7, 30, tzinfo=datetime.UTC).timestamp() * 1000
    )
    first["t_end"] = first["t_start"] + 10_000
    assert "2026-03-08" in supported_dates(first)


def test_unknown_local_time_is_explicit_on_phone():
    event = capture()
    (day,) = build_fallback_timeline_days([event]).values()
    assert day["scenes"][0]["moments"][0]["time_label"] == "19:00 UTC"


def test_clip_spanning_midnight_does_not_ground_an_unlocated_relative_date():
    clip = capture(timeZoneIdentifier="Asia/Shanghai")
    clip["t_start"] = int(
        datetime.datetime(2028, 2, 28, 15, 59, tzinfo=datetime.UTC).timestamp() * 1000
    )
    clip["t_end"] = clip["t_start"] + 120_000
    assert supported_dates(clip) == {"明天"}
