"""Deterministic ranking of overlapping local audio deliveries."""

from __future__ import annotations

import math
from typing import Any

RECORDING_TRANSPORTS = (
    "record-for-agent/library",
    "record-for-agent/cloudkit-inbox",
    "record-for-agent/icloud-drive",
)


def finite_snr(value: Any) -> float | None:
    if (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and -20 <= value <= 60
        and math.isfinite(value)
    ):
        return round(float(value), 2)
    return None


def capture_score(context: dict[str, Any], text_length: int) -> float:
    """A marked or verified capture is valuable even if the other mic is louder.

    Bound text and speech bonuses to avoid rewarding repeated ASR hallucinations.
    Unknown SNR supplies no evidence of superior audio. Use a small, stable
    iPhone tie break only when the observations are otherwise equivalent.
    """
    if context.get("transcript_status") == "human_verified":
        return 100_000.0
    markers = context.get("markers")
    score = 10_000.0 if isinstance(markers, list) and markers else 0.0
    if (
        not text_length
        or context.get("ambient_media")
        or context.get("speaker_classification") == "ambient_media"
    ):
        score -= 5_000.0
    else:
        score += min(text_length, 120)
        speech = context.get("speech_seconds")
        if (
            isinstance(speech, (int, float))
            and not isinstance(speech, bool)
            and 0 < speech <= 86_400
        ):
            score += min(speech, 90)
        snr = finite_snr(context.get("snr_db"))
        if snr is not None:
            score += snr * 12
    if context.get("source_device") == "iphone":
        score += 0.5
    return round(score, 3)


def covered(start: int, end: int, other_start: int, other_end: int) -> float:
    return max(0, min(end, other_end) - max(start, other_start)) / max(1, end - start)


def coverage_by_windows(start: int, end: int, intervals: list[tuple[int, int]]) -> float:
    """Coverage of [start, end) by the union of all other device intervals."""
    cursor = start
    milliseconds = 0
    for left, right in sorted(intervals):
        left = max(left, cursor)
        right = min(end, right)
        if right > left:
            milliseconds += right - left
            cursor = right
    return milliseconds / max(1, end - start)


def partition_priority(
    capture: dict[str, Any], peers: list[dict[str, Any]], threshold: float
) -> int:
    """Order an entire complete partition before its competitor, or after it.

    A rare louder fragment cannot bias the decision for the rest of a ten-minute
    recording. Prefer a user's correction or marker, then time-weighted quality.
    Incomplete coverage is handled separately so unique speech always survives.
    """
    start = int(capture.get("t_start") or 0)
    end = int(capture.get("t_end") or 0)
    if start <= 0 or end <= start:
        return 0
    fragments = []
    for other in peers:
        if other.get("source_device") == capture.get("source_device") or other.get(
            "recording_id"
        ) == capture.get("recording_id"):
            continue
        left = int(other.get("t_start") or 0)
        right = int(other.get("t_end") or 0)
        if left <= 0 or right <= left or right - left >= threshold * (end - start):
            continue
        if covered(left, right, start, end) >= threshold:
            fragments.append((max(left, start), min(right, end), float(other.get("score") or 0)))
    if (
        len(fragments) < 2
        or coverage_by_windows(start, end, [(a, b) for a, b, _ in fragments]) < threshold
    ):
        return 0
    score = float(capture.get("score") or 0)
    # Keep overlapping fragments from artificially increasing the weight of one minute.
    cursor = start
    total = integral = 0
    for left, right, quality in sorted(fragments):
        length = max(0, right - max(cursor, left))
        total += length
        integral += length * quality
        cursor = max(cursor, right)

    def rank(value: float) -> int:
        if value >= 100_000:
            return 2
        return int(value >= 5000)

    return (
        1
        if (rank(score), score) >= (max(rank(q) for _, _, q in fragments), integral / max(1, total))
        else -1
    )
