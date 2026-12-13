"""Coarse audio scene hints are for the owner's timeline, never evidence of a location."""

from __future__ import annotations

import re
from typing import Any

# Previous clients used a few broad place categories. Do not treat arbitrary
# sidecar text (including coordinates, addresses and names) as a category.
_CATEGORIES = frozenset(
    {
        "家",
        "家里",
        "家裡",
        "公司",
        "办公室",
        "辦公室",
        "学校",
        "學校",
        "工作室",
        "在途",
        "home",
        "work",
        "office",
        "school",
        "travel",
    }
)
_REGION = re.compile(r"(?:区域|區域|Area) [1-9][0-9]{0,2}")


def scene_label(value: Any) -> str | None:
    if not isinstance(value, str) or len(value) > 32:
        return None
    label = value.strip()
    if label.casefold() in _CATEGORIES or _REGION.fullmatch(label):
        return label
    return None


_EXACT_KEYS = frozenset(
    {
        "lat",
        "lng",
        "lon",
        "latitude",
        "longitude",
        "latitudee7",
        "longitudee7",
        "coordinates",
        "coordinate",
        "gps",
        "gpscoordinates",
        "location",
        "preciselocation",
        "locationhint",
        "coarselocation",
        "coarselocationlabel",
        "locationlabel",
        "geolocation",
        "horizontalaccuracy",
        "verticalaccuracy",
        "altitude",
        "geohash",
    }
)


def agent_voice_record(record: dict[str, Any]) -> dict[str, Any]:
    """Exclude device metadata, even from historical rows and nested receipts.

    Work on a copy. A spoken place name in the actual transcript remains
    evidence, subject to the normal visibility and redaction rules.
    """
    if str(record.get("source", "")).strip().casefold() != "voice":
        return record

    def visit(value: Any) -> Any:
        if isinstance(value, list):
            return [visit(item) for item in value]
        if isinstance(value, dict):
            return {
                key: visit(item)
                for key, item in value.items()
                if str(key).casefold().replace("_", "").replace("-", "") not in _EXACT_KEYS
            }
        return value

    return visit(record)
