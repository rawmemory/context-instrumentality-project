"""One recorder clock for capture, daily grouping and temporal grounding."""

from __future__ import annotations

import datetime
from typing import Any
from zoneinfo import ZoneInfo


def recording_zone(context: dict[str, Any]) -> ZoneInfo | None:
    """Keep real UTC distinct from a missing time zone displayed as UTC."""
    value = context.get("time_zone")
    if not isinstance(value, str) or not value.strip() or len(value) > 128:
        return None
    if context.get("time_zone_source") == "utc_fallback":
        return None
    try:
        return ZoneInfo(value.strip())
    except (ValueError, OSError, KeyError):
        return None


def recording_time_label(context: dict[str, Any], timestamp_ms: int) -> str:
    if timestamp_ms <= 0:
        return ""
    zone = recording_zone(context)
    local = datetime.datetime.fromtimestamp(timestamp_ms / 1000, zone or datetime.UTC)
    return local.isoformat(sep=" ", timespec="minutes") + ("" if zone else " [UTC fallback]")
