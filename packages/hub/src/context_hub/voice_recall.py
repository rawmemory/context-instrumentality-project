"""Local transcript retrieval for explicit questions about past recordings."""

from __future__ import annotations

import math
import re
import sqlite3
from collections import Counter

from .tokenizer import extract_salient_query_units, normalize_text

_AUDIO = r"(?:语音|录音|音频|转写|原声)"
_RECALL = re.compile(
    rf"(?:之前|以前|上次|当时|我的|那段|那天|那次|最近|查|找|从|一段|那条|回忆|听).{{0,3}}{_AUDIO}"
    rf"|{_AUDIO}.{{0,4}}(?:中|里|提到|谈到|说过|讲过|聊过)"
    r"|\b(?:my|last|previous|recent|that|in the)\s+(?:voice (?:memo|note)s?|recordings?|transcripts?)\b",
    re.IGNORECASE,
)
_CHANNEL_TERMS = frozenset(
    [
        "语音",
        "录音",
        "音频",
        "转写",
        "原声",
        "之前",
        "最近",
        "查找",
        "里面",
        "上次",
        "记录",
        "voice",
        "memo",
        "memos",
        "note",
        "notes",
        "recording",
        "recordings",
        "transcript",
        "transcripts",
        "recent",
        "previous",
        "last",
    ]
)


def rank_voice_windows(
    conn: sqlite3.Connection,
    query: str,
    *,
    project: str | None = None,
    since_ms: int | None = None,
    until_ms: int | None = None,
) -> list[str]:
    """Rank adjacent evidence without combining speakers, claims or citations.

    Only visible transcript bodies contribute term frequencies. Common auto-generated
    recording titles are deliberately excluded. This supplements full-history FTS,
    which still covers older recordings outside the bounded window.
    """
    if not _RECALL.search(query):
        return []
    units = extract_salient_query_units(query, project=project)
    terms = list(
        dict.fromkeys(
            term
            for kind, surface, grams in units
            for term in (grams if kind == "zh" else (surface,))
            if len(term) >= 2 and term not in _CHANNEL_TERMS
        )
    )[:48]
    if len(terms) < 2:
        return []

    # Prefer the selective (source, time) index over scanning every shareable
    # channel. Unary + disables the privacy index, not the visibility condition.
    filters = ["source='voice'", "deleted=0", "+privacy_tier='shareable'"]
    args: list[object] = []
    for clause, value in (
        ("project=?", project),
        ("t_start>=?", since_ms),
        ("t_start<=?", until_ms),
    ):
        if value is not None:
            filters.append(clause)
            args.append(value)
    rows = conn.execute(
        f"""SELECT id, t_start, body_text, project, connector, device_id, episode_id,
                   json_extract(event_json, '$.context.session_id') AS session
            FROM raw_events WHERE {" AND ".join(filters)}
            ORDER BY t_start DESC, id LIMIT 4096""",
        args,
    ).fetchall()
    matches: list[set[str]] = []
    groups: list[tuple[object, ...]] = []
    counts: Counter[str] = Counter()
    for row in rows:
        text = normalize_text(row["body_text"] or "")
        found = {term for term in terms if term in text}
        matches.append(found)
        counts.update(found)
        groups.append(
            tuple(
                row[key] for key in ("project", "connector", "device_id", "episode_id", "session")
            )
        )

    weights = {term: math.log((len(rows) + 1) / (count + 1)) for term, count in counts.items()}
    scores = [sum(weights[t] for t in sorted(found)) for found in matches]
    ranked: list[tuple[float, str]] = []
    for i, row in enumerate(rows):
        if not matches[i]:
            continue
        joint = matches[i].copy()
        support = scores[i]
        if row["episode_id"] or row["session"]:
            for j in range(max(0, i - 5), min(len(rows), i + 6)):
                if i == j or groups[i] != groups[j]:
                    continue
                if abs(row["t_start"] - rows[j]["t_start"]) <= 10 * 60_000:
                    joint.update(matches[j])
                    support += scores[j]
        if len(joint) < 2:
            continue
        # A repeated word alone cannot qualify an unrelated segment. Keep a direct
        # hit on each cited segment and weight broader contextual support less.
        score = scores[i] + 0.6 * sum(weights[t] for t in sorted(joint)) + 0.15 * support
        ranked.append((score, row["id"]))
    ranked.sort(key=lambda item: -item[0])
    return [raw_id for _, raw_id in ranked[:3]]
