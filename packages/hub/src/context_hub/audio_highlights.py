"""Resolve a recorder highlight against a nearby, time-aligned L0 speech turn."""

from __future__ import annotations

import math
from typing import Any


def _seconds(value: Any) -> bool:
    return type(value) in (int, float) and 0 <= value <= 86_400 and math.isfinite(value)


def offsets(context: dict[str, Any]) -> list[float]:
    markers = context.get("markers")
    if not isinstance(markers, list):
        return []
    duration = context.get("duration_seconds")
    out = []
    for m in markers[-64:]:
        if not isinstance(m, dict):
            continue
        value = m.get("offsetSeconds", m.get("offset_seconds", m.get("offset")))
        if _seconds(value) and (
            duration is None or (_seconds(duration) and value <= duration + 0.05)
        ):
            out.append(float(value))
    return sorted(set(out), reverse=True)


def marked_turns(context: dict[str, Any], spans: Any, original: str) -> list[dict[str, Any]]:
    """Prefer the utterance just heard. Silence cannot highlight a distant sentence.

    The app stores segment-relative seconds. Never derive text from a marker,
    a free-form label, or an ASR span not actually found in the raw transcript.
    """
    marks = offsets(context)
    if not marks or not isinstance(spans, list):
        return []
    timed = []
    for s in spans:
        if not isinstance(s, dict) or not isinstance(s.get("text"), str) or not s["text"].strip():
            continue
        start, end = s.get("start"), s.get("end")
        if not _seconds(start) or not _seconds(end) or start >= end:
            continue
        timed.append(s)
    found = []
    for mark in marks:
        nearby = (s for s in timed if s["start"] <= mark + 0.05 and mark - s["end"] <= 15)
        best = min(
            nearby, key=lambda s: (max(0, mark - s["end"]), abs(mark - s["start"])), default=None
        )
        if best and best not in found and original.count(best["text"]) == 1:
            found.append(best)
    return found


def highlighted_excerpt(payload: dict[str, Any], body: str, limit: int) -> str | None:
    """Keep adjacent speakers for dialogue, but never truncate away the highlighted turn."""
    context = payload.get("context")
    content = payload.get("content")
    if not isinstance(context, dict) or not isinstance(content, dict):
        return None
    spans = content.get("spans")
    matches = marked_turns(context, spans, body)
    if not matches:
        return None
    hit = matches[0]
    index = spans.index(hit)
    pos = body.index(hit["text"])
    left = pos
    right = pos + len(hit["text"])
    for side in (-1, 1):
        other = index + side
        if other < 0 or other >= len(spans):
            continue
        turn = spans[other]
        if not isinstance(turn, dict) or not isinstance(turn.get("text"), str) or not turn["text"]:
            continue
        if not _seconds(turn.get("start")) or not _seconds(turn.get("end")):
            continue
        gap = hit["start"] - turn["end"] if side < 0 else turn["start"] - hit["end"]
        if not 0 <= gap <= 8:
            continue
        text = turn["text"]
        start = body.rfind(text, 0, pos) if side < 0 else body.find(text, right)
        if start < 0:
            continue
        lo, hi = min(start, left), max(start + len(text), right)
        if hi - lo <= limit:
            left, right = lo, hi
    return body[left:right]


def matches_reviewed_turn(event: dict[str, Any], quote: str) -> bool:
    """A true sentence from a different minute cannot replace a marked personal note."""
    context = event["context"]
    if context.get("speaker_assessment") != "personal_note":
        return True
    if context.get("transcript_status") == "human_verified" and context.get("verified_at_ms"):
        return True
    turns = marked_turns(context, event.get("spans"), event["body_text"])
    return bool(quote) and any(quote in hit["text"] for hit in turns)
