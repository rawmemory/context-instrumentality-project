"""Bind the curator's reading of an automatic recording to anonymous, local speech turns.

Acoustic slots reset for each file. They cannot prove a name or who owns the
recorder. No enrollment, vector or free-form model justification is stored.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from itertools import pairwise
from typing import Any

from .models import now_ms


def automatic(ctx: dict[str, Any]) -> bool:
    mode = str(ctx.get("capture_mode") or "").replace("_", "").replace("-", "").casefold()
    return mode in {"alwayson", "scheduled", "rollingbuffer"}


def permitted(ctx: dict[str, Any], *, purpose: str = "memory") -> bool:
    if not automatic(ctx):
        return True
    verdict = ctx.get("speaker_assessment")
    if verdict == "personal_note":
        return _intentional(ctx)
    if purpose == "review":
        return verdict is None
    return purpose == "moment" and verdict == "dialogue"


def _intentional(ctx: dict[str, Any]) -> bool:
    markers = ctx.get("markers")
    return (isinstance(markers, list) and any(isinstance(m, dict) and m for m in markers)) or (
        ctx.get("transcript_status") == "human_verified" and bool(ctx.get("verified_at_ms"))
    )


def _turns(payload: dict[str, Any], excerpt: str) -> list[tuple[int, int, int]]:
    """Use only unique, ordered spans in the very text shown to the curator."""
    content = payload.get("content")
    spans = content.get("spans") if isinstance(content, dict) else None
    turns = []
    cursor = 0
    for span in spans[:100] if isinstance(spans, list) else []:
        if not isinstance(span, dict):
            continue
        slot = span.get("speaker_slot")
        text = span.get("text")
        if (
            type(slot) is not int
            or not 1 <= slot <= 16
            or not isinstance(text, str)
            or not text.strip()
        ):
            continue
        start = excerpt.find(text)
        if start < cursor or excerpt.find(text, start + 1) != -1:
            continue
        cursor = start + len(text)
        turns.append((start, cursor, slot))
    return turns


def review_hint(row: Any, excerpt: str) -> str:
    """Return only system-generated slot numbers and code point offsets, never a second transcript."""
    if "event_json" not in set(row.keys()):
        return ""
    try:
        payload = json.loads(row["event_json"])
        ctx = payload.get("context") or {}
    except (TypeError, ValueError, AttributeError):
        return ""
    if not isinstance(ctx, dict) or not automatic(ctx):
        return ""
    turns = " ".join(
        f"S{speaker}[{start}:{end}]" for start, end, speaker in _turns(payload, excerpt)
    )
    return f"auto audio, marked={int(_intentional(ctx))}, turns={turns or 'unavailable'}"


def render_sample(sample: dict[str, Any], snippet: str | None = None) -> str:
    text = sample["snippet"] if snippet is None else snippet
    hint = sample.get("review_hint")
    return f"{text}\n  ({hint})" if hint else text


def _locate(quote: Any, excerpt: str, original: str) -> tuple[int, int] | None:
    if not isinstance(quote, str) or len(quote) > 420:
        return None
    quote = quote.strip()
    if (
        sum(ch.isalnum() for ch in quote) < 3
        or excerpt.count(quote) != 1
        or original.count(quote) != 1
    ):
        return None
    start = excerpt.index(quote)
    return start, start + len(quote)


def _judge(j: dict[str, Any], payload: dict[str, Any], excerpt: str, original: str) -> str | None:
    verdict = j.get("verdict")
    if verdict in ("ambient_media", "uncertain"):
        return verdict
    first = _locate(j.get("quote"), excerpt, original)
    if first is None:
        return None
    turns = _turns(payload, excerpt)
    if verdict == "personal_note":
        ctx = payload.get("context") or {}
        if _intentional(ctx) and len({t[2] for t in turns}) <= 1:
            return verdict
        return None
    if verdict != "dialogue":
        return None
    reply = _locate(j.get("reply_quote"), excerpt, original)
    if not reply or reply[0] < first[1]:
        return None
    for (a, b, one), (c, d, two) in pairwise(turns):
        if one != two and a <= first[0] < first[1] <= b and c <= reply[0] < reply[1] <= d:
            return "dialogue"
    return None


def apply_reviews(
    conn: sqlite3.Connection,
    brief: dict[str, Any],
    parsed: dict[str, Any],
) -> tuple[set[str], set[str], dict[str, int]]:
    """Run under the same transaction and revision check as the daily commit.

    Anonymous dialogue can become a moment. Only a grounded, intentional
    personal note may also support a lasting claim about the recorder owner.
    """
    ids = set(brief.get("valid_evidence_ids") or [])
    moments, durable = set(ids), set(ids)
    revisions = dict(brief["evidence_revisions"])
    samples = {
        s["id"]: s.get("snippet", "")
        for ep in brief.get("episodes_packed") or []
        for s in ep.get("samples") or []
        if s.get("source") == "voice"
    }
    claims: dict[str, list[dict[str, Any]]] = defaultdict(list)
    judgments = parsed.get("audio_attributions")
    for j in judgments if isinstance(judgments, list) else []:
        if (
            isinstance(j, dict)
            and isinstance(j.get("evidence_id"), str)
            and j["evidence_id"] in samples
        ):
            claims[j["evidence_id"]].append(j)
    rows = conn.execute(
        """SELECT r.id,r.body_text,r.event_json,r.privacy_tier,r.revision
           FROM json_each(?) ids CROSS JOIN raw_events r WHERE r.id=ids.value AND r.source='voice'""",
        (json.dumps(sorted(ids)),),
    ).fetchall()
    for row in rows:
        key = row["id"]
        if row["privacy_tier"] not in ("shareable", "redacted"):
            moments.discard(key)
            durable.discard(key)
            continue
        payload = json.loads(row["event_json"])
        ctx = payload.get("context") or {}
        if not automatic(ctx):
            continue
        if not ctx.get("speaker_assessment") and len(claims[key]) == 1:
            verdict = _judge(claims[key][0], payload, samples[key], row["body_text"] or "")
            if verdict:
                ctx["speaker_assessment"] = verdict
                conn.execute(
                    """UPDATE raw_events SET event_json=json_set(event_json,'$.context.speaker_assessment',?),
                           revision=revision+1,updated_at=? WHERE id=?""",
                    (verdict, now_ms(), key),
                )
                revisions[key] = row["revision"] + 1
        if not permitted(ctx, purpose="moment"):
            moments.discard(key)
        if not permitted(ctx):
            durable.discard(key)
    return durable, moments, revisions
