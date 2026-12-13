"""A recording's location is not part of the evidence an Agent needs to quote."""

import json
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from context_collectors.audio.collector import _build_voice_event
from context_hub.api import create_app
from context_hub.audio_narrative import (
    build_fallback_timeline_days,
    validate_and_filter_timeline_day,
)
from context_hub.mcp_server import execute_expand
from context_hub.models import RawEventIn
from context_hub.store import HubStore

PLACE = {"latitude": 12.345678, "longitude": 76.543219, "horizontalAccuracy": 22}
TEXT = "I will bring the Meadowgate documents to our meeting."
START = 1_797_000_000_000


def event(label="区域 1"):
    return RawEventIn(
        id="ev_place",
        source="voice",
        kind="transcript_segment",
        t_start=START,
        t_end=START + 60_000,
        context={"location": dict(PLACE), "coarse_location_label": label, "time_zone": "UTC"},
        content={"text": TEXT},
        provenance={"connector": "watch", "source_id": "fixture"},
        privacy={"tier": "shareable"},
    )


def assert_private(data):
    wire = json.dumps(data, ensure_ascii=False)
    for value in ("12.345678", "76.543219", "3918号", "BAD_LOCATION"):
        assert value not in wire, "Precise place leaked"
    assert TEXT in wire


@pytest.mark.parametrize("action", ["get", "list", "search", "mcp", "episode", "mcp_episode"])
def test_agent_expansion_omits_raw_locations_owner_preserves_them(tmp_path, action):
    with closing(HubStore(tmp_path)) as store:
        raw = store.ingest_event(event())["event"]
        owner = store.get_raw(raw["id"])
        assert owner["context"]["location"]["latitude"] == PLACE["latitude"]
        result = {
            "get": lambda: store.get_raw(raw["id"], agent=True),
            "list": lambda: store.list_raw(agent=True),
            "search": lambda: store.list_raw(q="Meadowgate", agent=True),
            "mcp": lambda: execute_expand(store, item_id=raw["id"]),
            "episode": lambda: store.get_episode(owner["episode_id"], agent=True),
            "mcp_episode": lambda: execute_expand(store, item_id=owner["episode_id"], level="raw"),
        }[action]()
        assert_private(result)
        assert store.get_raw(raw["id"]) == owner


def test_http_expansion_removes_precise_and_disguised_coordinates(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app) as client:
        headers = {"Authorization": "Bearer " + app.state.agent_token}
        raw = event("BAD_LOCATION 12.345678,76.543219")
        raw.context.update({"Location": PLACE, "coarseLocationLabel": "示范路3918号"})
        assert client.post("/api/v2/events", json=raw.model_dump()).status_code == 201
        for path in ("events/ev_place", "events", "search?q=Meadowgate"):
            url = "/api/v2/" + path
            owner = client.get(url)
            assert owner.status_code == 200 and "Meadowgate" in owner.text
            if path.startswith("events"):
                assert "12.345678" in owner.text
            assert_private(client.get(url, headers=headers).json())


@pytest.mark.parametrize(
    "label", ["12.345678,76.543219", "示范路3918号", PLACE, "BAD_LOCATION\n区域 1"]
)
def test_automatic_phone_does_not_archive_coordinates_or_arbitrary_scene_text(label):
    raw = _build_voice_event(
        recording_id="fixture",
        manifest={
            "startedAt": START,
            "sourceDevice": "iPhone",
            "captureMode": "always_on",
            "coarseLocationLabel": label,
            "location": PLACE,
        },
        text=TEXT,
        spans=[],
        asr_engine="fixture",
        locale="en",
        connector="phone",
        locator="test",
    )
    assert not raw.context.get("coarse_location_label")
    assert "location" not in raw.context


def test_reexport_old_bad_labels_and_keep_real_scene_boundaries():
    rows = [
        {
            "id": f"ev_{i}",
            "source_id": f"seg-{i}",
            "t_start": START + i * 60_000,
            "t_end": START + (i + 1) * 60_000,
            "body_text": TEXT,
            "privacy_tier": "shareable",
            "context": {"coarse_location_label": label, "time_zone": "UTC"},
        }
        for i, label in enumerate([None, "区域 1", "区域 1", "示范路3918号", "区域 2", None])
    ]
    (doc,) = build_fallback_timeline_days(rows).values()
    assert [s["location_hint"] for s in doc["scenes"]] == [None, "区域 1", None, "区域 2", None]
    assert [len(s["moments"]) for s in doc["scenes"]] == [1, 2, 1, 1, 1]
    assert all("区域" not in s["title"] for s in doc["scenes"] if s["location_hint"] is None)
    assert_private(doc)
    doc["scenes"][0]["location_hint"] = "BAD_LOCATION 12.345678,76.543219"
    clean, _ = validate_and_filter_timeline_day(doc, {row["id"]: TEXT for row in rows})
    assert clean["scenes"][0]["location_hint"] is None
    assert_private(clean)


def test_outbound_guard_also_covers_unhydrated_voice_receipts():
    from context_hub.privacy import redact_agent_payload

    sample = {
        "source": "voice",
        "body_text": TEXT,
        "device": {"LoCation": PLACE, "cOaRsE_locationLabel": "BAD_LOCATION"},
        "items": [{"locAtion": PLACE, "geometry": {"coordinates": [12.345678, 76.543219]}}],
    }
    response = redact_agent_payload(
        {"evidence": [sample], "calendar": {"location": "Meeting room"}}
    )
    assert_private(response)
    assert response["calendar"]["location"] == "Meeting room"
    assert sample["device"]["LoCation"] == PLACE
