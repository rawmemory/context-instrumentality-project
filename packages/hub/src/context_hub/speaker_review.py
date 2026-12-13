"""Bind the curator's reading of an automatic recording to anonymous, local speech turns.

Acoustic slots reset for each file. They cannot prove a name or who owns the
recorder. No enrollment, vector or free-form model justification is stored.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import defaultdict
from itertools import pairwise
from typing import Any

from .audio_highlights import marked_turns, offsets
from .audio_narrative import classify_ambient_media_signal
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


def _verified(ctx: dict[str, Any]) -> bool:
    return ctx.get("transcript_status") == "human_verified" and bool(ctx.get("verified_at_ms"))


def _intentional(ctx: dict[str, Any]) -> bool:
    return _verified(ctx) or bool(offsets(ctx))


def _supports_note(payload: dict[str, Any], original: str, quote: str = "") -> bool:
    ctx = payload.get("context") or {}
    if _verified(ctx):
        return True
    content = payload.get("content")
    spans = content.get("spans") if isinstance(content, dict) else None
    return any(quote in s["text"] for s in marked_turns(ctx, spans, original))


# A bookmark can mean "interesting play" or "save this lecture". Require a
# first-person or deliberate note cue in the cited words as well as the
# curator's interpretation. Missing language support abstains safely.
_PERSONAL = re.compile(
    r"我(?![们們国國方队隊军軍校司])|自己|本人|备忘|備忘|提醒我|私[はがの]|自分|내가|저는|"
    r"\b(?:i|me|my|myself|mine|yo|mi|mí|je|moi|mon|ma|mes|ich|mein|mir|mich|io|mio|mia|eu|meu|minha|я|мой|моя)\b",
    re.IGNORECASE,
)


# Audience addresses, directions to the control room and public sales
# pitches can be spoken in the first person. These patterns only restrict
# automatic promotion. They never remove the underlying observation.
_PUBLIC_ADDRESS = re.compile(
    r"(?:各位|各位亲爱的|亲爱的|屏幕前的|直播间的|感谢这位|感谢各位|收音机前的)"
    r"(?:听众|听友|观众|网友|粉丝|朋友)|"
    r"(?:听众|观众|听友)(?:们|朋友|参与|来电)|"
    r"(?:朋友们|家人们|宝贝们|宝宝们|粉丝们|老铁们|小伙伴们)[，,、\s]*(?:你们|大家|我给|我把|请看|下单|点开)|"
    r"(?:导播|镜头|连线).{0,15}(?:记者|回放|演播室|给到|切到|解说|慢动作)|"
    r"\b(?:dear (?:listeners|viewers)|(?:listeners|viewers|subscribers)(?=[,!])|to our audience|"
    r"back after (?:the|this) break|in this episode|leave (?:a |your )?comment)\b",
    re.IGNORECASE,
)


# At 10 minutes per file a ten-hour day has 60 segments. This cap is shared
# across episodes, independently of the text sampler or paid model tier.
DAILY_REVIEW_LIMIT = 64


def daily_audio_batch(
    rows: list[sqlite3.Row], available: int
) -> tuple[list[sqlite3.Row], list[sqlite3.Row], int]:
    """Separate unreviewed automatic voice from the regular text sampler.

    Pick intentional notes before filling the remainder in chronological order.
    Keep the old order when rendering. Unseen rows stay pending. Already reviewed
    notes remain available to historical curation, not to a second daily review.
    """
    pending: list[tuple[bool, int]] = []
    other = []
    for index, row in enumerate(rows):
        if row["source"] == "voice":
            ctx = json.loads(row["event_json"]).get("context") or {}
            if automatic(ctx):
                if not ctx.get("speaker_assessment"):
                    pending.append((not _intentional(ctx), index))
                continue
        other.append(index)
    chosen = sorted(index for _, index in sorted(pending)[: max(0, available)])
    return [rows[i] for i in other], [rows[i] for i in chosen], len(pending) - len(chosen)


def review_episodes(brief: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """The digest and text planner cannot judge individual unreviewed speakers."""
    pending = {}
    for ep in brief.get("episodes_packed") or []:
        samples = [s for s in ep.get("samples") or [] if s.get("review_hint")]
        if samples:
            pending[ep["id"]] = samples
    return pending


def finish_voice_reviews(conn: sqlite3.Connection, brief: dict[str, Any], curator: str) -> None:
    """Finish purely automatic episodes when every eligible clip has a verdict.

    A mixed media episode cannot safely carry a free-form episode summary.
    Record the completed per-clip review without inventing such a summary or
    changing the episode's search index. Corrections and new clips reopen it.
    """
    now = now_ms()
    for ep in review_episodes(brief):
        if ep in (brief.get("audio_review_deferred") or {}):
            continue
        verdicts: set[str] = set()
        rows = conn.execute(
            """SELECT r.source, r.privacy_tier, r.event_json, r.body_text
               FROM episode_events ee CROSS JOIN raw_events r ON r.id=ee.raw_id
               WHERE ee.episode_id=? AND r.deleted=0
                 AND (r.valid_until IS NULL OR r.valid_until>?)""",
            (ep, now),
        )
        for row in rows:
            if row["source"] != "voice" or row["privacy_tier"] not in {"shareable", "redacted"}:
                break
            ctx = json.loads(row["event_json"]).get("context") or {}
            if not isinstance(ctx, dict) or not automatic(ctx):
                break
            value = ctx.get("speaker_assessment")
            if value in ("personal_note", "dialogue", "ambient_media", "uncertain"):
                verdicts.add(value)
            elif not classify_ambient_media_signal({"body_text": row["body_text"], "context": ctx})[
                "is_low_signal"
            ]:
                break
        else:
            if not verdicts:
                continue
            status = "curated" if verdicts & {"personal_note", "dialogue"} else "skipped_low_signal"
            conn.execute(
                """UPDATE episodes SET status=?,curated_by=?,revision=revision+1,updated_at=?
                   WHERE id=? AND primary_source='voice' AND status='pending_curation'
                     AND privacy_tier IN ('shareable','redacted')""",
                (status, curator, now, ep),
            )


def _single_voice(payload: dict[str, Any]) -> bool:
    # A brief may contain just the first few seconds of a longer recording.
    content = payload.get("content")
    spans = content.get("spans") if isinstance(content, dict) else None
    slots = set()
    for span in spans if isinstance(spans, list) else []:
        if not isinstance(span, dict) or span.get("speaker_slot") is None:
            continue
        slot = span["speaker_slot"]
        if type(slot) is not int or not 1 <= slot <= 16:
            return False
        slots.add(slot)
        if len(slots) > 1:
            return False
    return True


def _turns(payload: dict[str, Any], excerpt: str) -> list[tuple[int, int, int]]:
    """Use only unique, ordered spans in the very text shown to the curator."""
    content = payload.get("content")
    spans = content.get("spans") if isinstance(content, dict) else None
    turns = []
    cursor = 0
    for span in spans if isinstance(spans, list) else []:
        if len(turns) >= 100:
            break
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
    if not isinstance(ctx, dict) or not automatic(ctx) or ctx.get("speaker_assessment"):
        return ""
    spans = _turns(payload, excerpt)
    turns = " ".join(f"S{speaker}[{start}:{end}]" for start, end, speaker in spans)
    valid = ["uncertain", "ambient_media"]
    original = row["body_text"] if "body_text" in set(row.keys()) else excerpt
    marked = _supports_note(payload, original)
    if _PUBLIC_ADDRESS.search(original):
        valid.reverse()
    elif len({slot for _, _, slot in spans}) > 1:
        valid.insert(0, "dialogue")
    elif marked and _single_voice(payload) and _PERSONAL.search(excerpt):
        valid.insert(0, "personal_note")
    return (
        f"auto audio, marked={int(marked)}, turns={turns or 'unavailable'}, "
        f"verdict ∈ {' / '.join(valid)}"
    )


def render_sample(sample: dict[str, Any], snippet: str | None = None) -> str:
    text = sample["snippet"] if snippet is None else snippet
    if questions := sample.get("agent_questions"):
        prompts = " | ".join(q for q in questions if q)
        if prompts:
            return f"[User answers] {text}\n  [Agent questions, context only] {prompts}"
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
    if verdict == "uncertain":
        return verdict
    first = _locate(j.get("quote"), excerpt, original)
    public = bool(_PUBLIC_ADDRESS.search(original))
    if verdict == "ambient_media":
        return "ambient_media" if first else "uncertain"
    if public:
        return "uncertain"
    if first is None:
        return None
    turns = _turns(payload, excerpt)
    if verdict == "personal_note":
        if (
            _supports_note(payload, original, excerpt[first[0] : first[1]])
            and _single_voice(payload)
            and j.get("reply_quote") in (None, "")
            and _PERSONAL.search(excerpt[first[0] : first[1]])
        ):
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
