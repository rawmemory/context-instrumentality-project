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

from .audio_highlights import marked_turns, offsets, reviewed_words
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


# Evidence of an intentional note or first-person undertaking must appear
# in the quote. Past-tense commentary and "I" alone do not establish it.
# This is a minimum evidence check. The editable skill decides meaning.
_OWNER_INTENT = re.compile(
    r"(?:自[己我]|本人).{0,9}(?:记|記|留|存|录|錄|提醒|提个醒|待办)|"
    r"(?:提醒|留给|留給|记给|記給)(?:我|自己)|"
    r"备忘|備忘|记下来|記下來|记一下|記一下|记个事|记一条|记住|記住|标记一下|"
    r"(?:我|本人|自己).{0,10}(?:提醒|记录|紀錄|記錄|口述|笔记|筆記|待办|待辦|个人安排|收获|教训|想法|习惯|習慣|新决定)|"
    r"我(?:已经|刚|剛|今天|这次|個人|个人)?(?:答应|答應|承诺|承諾|决定|決定|负责|負責|打算|准备|準備|想到|计划|計劃|需要|必须|得|要把|想给|想买|愿意|約好|约好)|"
    r"(?<!让)(?<!讓)我来(?!介绍|讲|给大家|跟大家|展示|演示|分享|带大家|教|读)|"
    r"我(?:在|到|从|打算)?(?:明[天早晚]|后天|後天|今晚|今夜|以后|以後|下次|今后|今後|下个?月|下周|下个?礼拜|"
    r"本周|周[一二三四五六日天末]|星期[一二三四五六日天]|[一二三四五六七八九十\d]{1,3}号)|"
    r"(?:由我|交给我)(?:来|负责|負責|处理|跟进)|"
    r"\b(?:note to (?:my)?self|my (?:own )?(?:reminder|to.do|plan|decision)|remind me|"
    r"i(?:'ve| have)? (?:promised?|decided|agreed|plan|intend|need|must|prefer|commit|want to remember)|"
    r"i(?:'ll| will| am going to)\b.{0,65}\b(?:tomorrow|tonight|next|today|this|before|by|on))\b|"
    r"(?:私[はが]|自分).{0,16}(?:予定|忘れ|メモ|約束|決め)|(?:내가|저는).{0,12}(?:기억|약속|계획)|"
    r"\b(?:yo (?:prometí|decidí)|je (?:dois|promets)|ich (?:muss|werde)|eu (?:vou|prometi))\b",
    re.IGNORECASE,
)


_END_SENTENCE = re.compile(r"[。！？!?;；.\n]")
_NON_ASSERTION = re.compile(
    r"(?:假设|假設|假如|如果|倘若|要是|万一|萬一|是否|是不是|难道|難道|"
    r"有没有|有沒有|据说|據說|转述|轉述|听说|聽說|记不清|記不清)|"
    r"\b(?:if|suppose|assuming|hypothetically|whether|did i|do i|have i|should i|would i)\b",
    re.IGNORECASE,
)
_NEXT_QUESTION = re.compile(r"[,，]\s*(?:你|您|咱们|can you\b|will you\b)", re.IGNORECASE)


def _personal_evidence(text: str, original: str = "") -> bool:
    """Bind intent to an assertion in its original sentence, including omitted punctuation."""
    intent = _OWNER_INTENT.search(text)
    if not intent or not _PERSONAL.search(text):
        return False
    source = original or text
    at = source.find(text)
    if at < 0:
        return False
    point = at + intent.start()
    # Fixed bounds keep even a damaged, unpunctuated day-long transcript cheap.
    around = source[max(0, point - 420) : point]
    prefix = _END_SENTENCE.split(around)[-1]
    after = source[point : point + 421]
    end = _END_SENTENCE.search(after)
    clause = after[: end.start()] if end else after
    if _NON_ASSERTION.search(prefix) or re.search(r"的话[，,]|的話[，,]", clause):
        return False
    if (end and end[0] in "?？") or clause.rstrip().endswith(("吗", "嗎", "么", "麼")):
        # An independent promise can precede a question to the other person.
        return bool(_NEXT_QUESTION.search(clause))
    return True


# Audience addresses, directions to the control room and public sales
# pitches can be spoken in the first person. These patterns only restrict
# automatic promotion. They never remove the underlying observation.
_PUBLIC_ADDRESS = re.compile(
    r"(?:各位|各位亲爱的|亲爱的|屏幕前的|直播间的|感谢这位|感谢各位|收音机前的)"
    r"(?:听众|听友|观众|网友|粉丝|朋友)|"
    r"(?:听众|观众|听友)(?:们|朋友|参与|来电|提问|举手)|"
    r"(?:台下|场内|现场|全场|屏幕前|电视机前|直播间里)的?(?:听众|观众|听友|来宾)|"
    r"(?:(?:本|这次|今天的)访谈|收听.{0,8}栏目|通过电波|评论区.{0,8}(?:留言|都说|点赞|告诉)|镜头一转)|"
    r"(?:全体|所有|各位|每一位)(?:学员|买家|观众|听众|粉丝|听友|来宾)|"
    r"(?:前[一二三四五六七八九十百\d]{1,5}名|第[一二三\d]批).{0,5}(?:下单|付款|抢购)|"
    r"(?:本场|慢镜头|大屏幕|精彩|比赛).{0,8}(?:回放|判罚|比分|解说)|"
    r"\b(?:(?:our|the) (?:listeners|viewers|subscribers)|(?:watch|see|have|roll) (?:a |the )?(?:slow[- ]motion )?replay)\b|"
    r"(?:朋友们|家人们|宝贝们|宝宝们|粉丝们|老铁们|小伙伴们)[，,、\s]*(?:你们|大家|我给|我把|请看|下单|点开)|"
    r"(?:直播间|公屏|店播|弹幕|下期节目|本期节目|本集节目|场外观众|现场观众)|"
    r"(?:嘉宾|主持人)(?:席|朋友|刚才|刚开始|做客|发言|最喜欢|请|您)|"
    r"(?:欢迎|有请|采访|提问|这位|各位|做客|现场的|问问).{0,8}(?:嘉宾|选手|主持人)|"
    r"(?:本场|本轮|今天|本期|直播|节目).{0,12}(?:采访|最佳球员|嘉宾|热线|听众来信)|"
    r"(?:给|跟|带|教|为)大家.{0,10}(?:演示|展示|介绍|讲|试穿|示范|看一看)|"
    r"(?:视频|屏幕|画面)(?:下方|右侧|左侧|上方|中的箭头)|"
    r"\b(?:from (?:a |our |the )?(?:listeners?|viewers?|audience)|on (?:the |our )?show|"
    r"(?:my|our|today's) (?:special )?guests?|studio audience|before we take a break)\b|"
    r"(?:导播|镜头|连线).{0,15}(?:记者|回放|演播室|给到|切到|解说|慢动作)|"
    r"\b(?:dear (?:listeners|viewers)|(?:listeners|viewers|subscribers)(?=[,!])|to our audience|"
    r"back after (?:the|this) break|in this episode|leave (?:a |your )?comment)\b",
    re.IGNORECASE,
)


# At 10 minutes per file a ten-hour day has 60 segments. This cap is shared
# across episodes, independently of the text sampler or paid model tier.
DAILY_REVIEW_LIMIT = 64


def daily_audio_batch(
    rows: list[sqlite3.Row], available: int, retry_order: dict[str, int]
) -> tuple[list[sqlite3.Row], list[sqlite3.Row], int]:
    """Separate unreviewed automatic voice from the regular text sampler.

    Show unseen clips first, preferring intentional notes. Fill remaining
    slots with the oldest unanswered clips. Render in original time order.
    Completed reviews remain available to historical curation.
    """
    pending: list[tuple[int, bool, int]] = []
    other = []
    for index, row in enumerate(rows):
        if row["source"] == "voice":
            ctx = json.loads(row["event_json"]).get("context") or {}
            if automatic(ctx):
                if not ctx.get("speaker_assessment"):
                    pending.append((retry_order.get(row["id"], 0), not _intentional(ctx), index))
                continue
        other.append(index)
    chosen = sorted(index for _, _, index in sorted(pending)[: max(0, available)])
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


def supported_assessment(payload: dict[str, Any], original: str, *, purpose: str) -> bool:
    """Recheck older reviews without trusting a verdict persisted by an older engine."""
    ctx = payload.get("context") or {}
    if not permitted(ctx, purpose=purpose):
        return False
    if not automatic(ctx) or not ctx.get("speaker_assessment"):
        return True
    if _PUBLIC_ADDRESS.search(original):
        return False
    selected = reviewed_words(ctx, original)
    if selected is not None:
        if not selected:
            return False
        if ctx["speaker_assessment"] == "dialogue":
            return _valid_pair(payload, original, selected)
        return (
            _single_voice(payload)
            and _personal_evidence(selected[0], original)
            and _supports_note(payload, original, selected[0])
        )
    if ctx["speaker_assessment"] == "dialogue":
        return _has_exchange(payload, original)
    if ctx["speaker_assessment"] != "personal_note":
        return False
    if not _single_voice(payload):
        return False
    if _verified(ctx):
        return _personal_evidence(original)
    content = payload.get("content") or {}
    spans = content.get("spans") if isinstance(content, dict) else None
    return any(_personal_evidence(t["text"], original) for t in marked_turns(ctx, spans, original))


def _valid_pair(payload: dict[str, Any], original: str, selected: tuple[str, ...]) -> bool:
    """Confirm that the two saved utterances still belong to adjacent, different speakers."""
    first, reply = selected
    a, b = original.index(first), original.index(reply)
    content = payload.get("content")
    spans = content.get("spans") if isinstance(content, dict) else None
    if not isinstance(spans, list):
        return False
    for left, right in pairwise(spans):
        if not isinstance(left, dict) or not isinstance(right, dict):
            continue
        one, two = left.get("speaker_slot"), right.get("speaker_slot")
        if not (
            type(one) is int
            and type(two) is int
            and 1 <= one <= 16
            and 1 <= two <= 16
            and one != two
        ):
            continue
        before, after = left.get("text"), right.get("text")
        if (
            not isinstance(before, str)
            or not isinstance(after, str)
            or first not in before
            or reply not in after
        ):
            continue
        start, end = original.find(before), original.find(after)
        if (
            0 <= start <= a
            and a + len(first) <= start + len(before) <= end <= b
            and b + len(reply) <= end + len(after)
            and not any(ch.isalnum() for ch in original[start + len(before) : end])
        ):
            return True
    return False


def _has_exchange(payload: dict[str, Any], original: str) -> bool:
    """Validate a saved dialogue even when its reviewed excerpt was late in the clip."""
    content = payload.get("content")
    spans = content.get("spans") if isinstance(content, dict) else None
    if not isinstance(spans, list):
        return False
    last_slot = None
    cursor = 0
    for span in spans:
        slot = span.get("speaker_slot") if isinstance(span, dict) else None
        text = span.get("text") if isinstance(span, dict) else None
        if (
            type(slot) is not int
            or not 1 <= slot <= 16
            or not isinstance(text, str)
            or not text.strip()
        ):
            last_slot = None
            continue
        start = original.find(text, cursor)
        if start < 0:
            last_slot = None
            continue
        if (
            last_slot is not None
            and slot != last_slot
            and not any(ch.isalnum() for ch in original[cursor:start])
        ):
            return True
        cursor = start + len(text)
        last_slot = slot
    return False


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
    turns = " ".join(
        f"S{speaker}[{start}:{end}]#{i}" for i, (start, end, speaker) in enumerate(spans, start=1)
    )
    valid = ["uncertain", "ambient_media"]
    exchange = ""
    original = row["body_text"] if "body_text" in set(row.keys()) else excerpt
    marked = _supports_note(payload, original)
    if _PUBLIC_ADDRESS.search(original):
        valid.reverse()
    elif len({slot for _, _, slot in spans}) > 1:
        valid = ["dialogue", "uncertain", "ambient_media"]
        exchange = "; exchange: audience=participants, verdict=dialogue, quote_turn < reply_turn"
        if len(spans) == 2:
            exchange += "; reply_turn must be 2 if present"
    elif marked and _single_voice(payload) and _personal_evidence(excerpt):
        valid.insert(0, "personal_note")
    return (
        f"auto audio, marked={int(marked)}, turns={turns or 'unavailable'}, "
        f"verdict ∈ {' / '.join(valid)}{exchange}"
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


def _resolve_quote(
    j: dict[str, Any],
    turns: list[tuple[int, int, int]],
    excerpt: str,
    original: str,
    *,
    reply: bool = False,
) -> tuple[int, int] | None:
    """Accept an exact quote or an unambiguous turn number in this excerpt only.

    A numbered selection never repairs contradictory text. The same uniqueness
    and ordering checks apply to both representations.
    """
    field = "reply_turn" if reply else "quote_turn"
    text = j.get("reply_quote" if reply else "quote")
    if field not in j:
        return _locate(text, excerpt, original)
    index = j[field]
    if type(index) is not int or not 1 <= index <= len(turns):
        return None
    start, end, _ = turns[index - 1]
    if text in (None, ""):
        text = excerpt[start:end]
    located = _locate(text, excerpt, original)
    if located and start <= located[0] < located[1] <= end:
        return located
    return None


def _judge(
    j: dict[str, Any],
    payload: dict[str, Any],
    excerpt: str,
    original: str,
    *,
    ranges: list[list[int]] | None = None,
) -> str | None:
    def bind(bounds: tuple[int, int]) -> None:
        if ranges is not None:
            quote = excerpt[bounds[0] : bounds[1]]
            offset = original.index(quote)
            ranges.append([offset, offset + len(quote)])

    verdict = j.get("verdict")
    if verdict == "uncertain":
        return verdict
    turns = _turns(payload, excerpt)
    first = _resolve_quote(j, turns, excerpt, original)
    public = bool(_PUBLIC_ADDRESS.search(original))
    if verdict == "ambient_media":
        return "ambient_media" if first else "uncertain"
    if public:
        return "uncertain"
    # Older custom skills only provide a verdict. When a scene or audience
    # is supplied it must agree. Neither field can override the source checks.
    if "scene" in j:
        if verdict == "personal_note" and j["scene"] != "private_task":
            return "uncertain"
        if verdict == "dialogue" and j["scene"] not in ("exchange", "dialogue"):
            return "uncertain"
    if "audience" in j:
        if verdict == "personal_note" and j["audience"] != "self":
            return "uncertain"
        if verdict == "dialogue" and j["audience"] != "participants":
            return "uncertain"
    if first is None:
        return None
    if verdict == "personal_note":
        if (
            _supports_note(payload, original, excerpt[first[0] : first[1]])
            and _single_voice(payload)
            and j.get("reply_quote") in (None, "")
            and j.get("reply_turn") is None
        ):
            if not _personal_evidence(excerpt[first[0] : first[1]], original):
                return "uncertain"
            bind(first)
            return verdict
        return None
    if verdict != "dialogue":
        return None
    reply = _resolve_quote(j, turns, excerpt, original, reply=True)
    if not reply or reply[0] < first[1]:
        return None
    for (a, b, one), (c, d, two) in pairwise(turns):
        if (
            one != two
            and a <= first[0] < first[1] <= b
            and c <= reply[0] < reply[1] <= d
            and not any(ch.isalnum() for ch in excerpt[b:c])
        ):
            if not _valid_pair(
                payload, original, (excerpt[first[0] : first[1]], excerpt[reply[0] : reply[1]])
            ):
                return None
            bind(first)
            bind(reply)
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
    presented = {
        sample["id"]: ep for ep, items in review_episodes(brief).items() for sample in items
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
            ranges: list[list[int]] = []
            verdict = _judge(
                claims[key][0], payload, samples[key], row["body_text"] or "", ranges=ranges
            )
            if verdict:
                ctx["speaker_assessment"] = verdict
                if ranges:
                    ctx["speaker_evidence"] = ranges
                conn.execute(
                    """UPDATE raw_events SET event_json=json_set(event_json,'$.context',json(?)),
                           revision=revision+1,updated_at=? WHERE id=?""",
                    (json.dumps(ctx, ensure_ascii=False), now_ms(), key),
                )
                revisions[key] = row["revision"] + 1
        if key in presented and not ctx.get("speaker_assessment"):
            # Only an applied brief advances the queue. Never manufacture a
            # verdict for malformed, conflicting or missing model responses.
            conn.execute(
                "INSERT OR REPLACE INTO voice_review_retries(raw_id, episode_id) VALUES(?,?)",
                (key, presented[key]),
            )
        if not supported_assessment(payload, row["body_text"] or "", purpose="moment"):
            moments.discard(key)
        if not supported_assessment(payload, row["body_text"] or "", purpose="memory"):
            durable.discard(key)
    return durable, moments, revisions


def spoken_notes(conn: sqlite3.Connection, refs: set[str]) -> dict[str, str]:
    """Return each automatic personal note's single reviewed utterance.

    A recording identifier may cover ten minutes and many bookmarks. Legacy
    records with ambiguous positions require owner review for new paraphrases.
    """
    if not refs:
        return {}
    rows = conn.execute(
        """SELECT r.id, r.event_json, r.body_text FROM json_each(?) x
           CROSS JOIN raw_events r ON r.id=x.value
           WHERE r.source='voice' AND r.deleted=0""",
        (json.dumps(sorted(refs)),),
    )
    notes = {}
    for row in rows:
        payload = json.loads(row["event_json"])
        ctx = payload.get("context") or {}
        if not automatic(ctx) or ctx.get("speaker_assessment") != "personal_note":
            continue
        original = row["body_text"] or ""
        reviewed = reviewed_words(ctx, original)
        if reviewed is None:
            turns = marked_turns(ctx, (payload.get("content") or {}).get("spans"), original)
            reviewed = tuple(t["text"] for t in turns)
        notes[row["id"]] = reviewed[0].strip() if len(reviewed) == 1 else ""
    return notes


def unconfirmed_words(notes: dict[str, str], refs: list[str], body: str) -> set[str]:
    """A matching ID alone cannot establish a date, polarity or completion."""
    return {key for key in refs if key in notes and (not notes[key] or notes[key] != body.strip())}
