"""Zero-Leakage Self-Curator & Entity-Facet Profile Card Builder for Raw Memory (v0.10).

Addresses the two biggest structural gaps in public memory benchmarks (LoCoMo `multi_hop` /
`open_domain` and LongMemEval `single-session-preference`):
  1. **Audit-Clean Curation**: Generates L2 episode summaries, L3 atomic observations (with
     verbatim `dia_id` evidence provenance), and per-speaker Entity-Facet Profile Cards
     strictly from RAW dialogue turns — NEVER touching dataset-supplied oracle annotations
     (`sample["observation"]` / `sample["session_summary"]`).
  2. **Entity-Facet Profile Aggregation**: Rolls up scattered facts across sessions into
     compact, facet-grouped profile cards (`activities_hobbies`, `creative_works_media`,
     `relationships_community`, `career_education`, `events_places`, `preferences_identity`)
     so global aggregation & counterfactual inference queries see all key facets in ~400 tokens.

Supports both:
  - **Deterministic Local Mode (`use_llm=False`)**: 100% local CPU, zero API cost.
  - **LLM Curator Mode (`use_llm=True`)**: Calls an OpenAI-compatible / Gemini endpoint per
    session with strict JSON extraction + on-disk caching so repeated runs cost $0.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from context_hub.atomic_io import atomic_write_json
from context_hub.graph import extract_query_entities
from context_hub.temporal import annotate_relative_dates, ensure_date_has_weekday

_FACET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "activities_hobbies",
        re.compile(
            r"\b(?:pottery|painting|painted|paint|camping|hiking|swimming|running|jogging|yoga|"
            r"violin|piano|guitar|music|concert|museum|park|garden|gardening|cooking|baking|"
            r"cycling|biking|dancing|photography|knitting|sewing|chess|gaming|travel|fishing|"
            r"surfing|skiing|climbing|volunteer|volunteering|mentoring|hobby|hobbies|sport|sports)\b",
            re.I,
        ),
    ),
    (
        "creative_works_media",
        re.compile(
            r"\b(?:book|books|read|reading|novel|author|movie|film|show|series|song|album|"
            r"band|artist|painted|painting|drawing|sketch|art|artwork|abstract|mural|sunrise|"
            r"sunset|horse|sculpture|exhibit|gallery|poem|writing|blog|podcast)\b",
            re.I,
        ),
    ),
    (
        "relationships_community",
        re.compile(
            r"\b(?:husband|wife|partner|boyfriend|girlfriend|single|married|divorced|breakup|"
            r"kids|children|son|daughter|mom|mother|dad|father|sister|brother|grandmother|"
            r"friend|family|adoption|adopt|lgbtq|transgender|trans|pride|support group|"
            r"activist|community|counseling|mentor|mentoring|youth|church|charity)\b",
            re.I,
        ),
    ),
    (
        "career_education",
        re.compile(
            r"\b(?:career|job|work|working|company|office|degree|college|university|school|"
            r"class|course|study|studying|major|psychology|counseling|teacher|professor|"
            r"engineer|designer|writer|business|startup|interview|promotion|research|conference)\b",
            re.I,
        ),
    ),
    (
        "events_places",
        re.compile(
            r"\b(?:parade|conference|speech|picnic|wedding|trip|vacation|beach|forest|mountain|"
            r"lake|national park|theme park|festival|party|dinner|lunch|workshop|seminar|"
            r"retreat|camp|visit|visited|attended|went to|going to|moved|live in|city|country)\b",
            re.I,
        ),
    ),
    (
        "preferences_identity",
        re.compile(
            r"\b(?:love|loved|enjoy|prefer|favorite|favourite|hate|dislike|passionate|"
            r"inspired|grateful|symbol|rainbow|flag|necklace|identity|values|dream|goal|"
            r"want to|hope to|looking forward|vegetarian|vegan|allergic|allergy)\b",
            re.I,
        ),
    ),
]

_FIRST_PERSON_FACT_RE = re.compile(
    r"\b(?:i|i'm|i've|i'd|my|me|we|we're|we've|our)\b",
    re.I,
)
_SENT_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")
_PERSONAL_STATEMENT = re.compile(
    r"\b(?:I|we|he|she|they|you|[A-Z][a-z]+)\s+"
    r"(?:(?:live|work|play|own|use|need|prefer|love|like|enjoy)s?|teach(?:es)?|stud(?:y|ies)|"
    r"moved|joined|started|finished|bought|built|visited|won|met|graduated|have|has|had)\b"
    r"|\b(?:I['’]m|I am|[Hh]e is|[Ss]he is|[Tt]hey are|[Yy]ou are|[Ii]t was)\s+"
    r"(?:an?\s+\w+|[A-Z][a-z]+|\d+)",
)
_ANSWER_DETAIL = re.compile(r"\b(?:\d+|[A-Z][a-z]+ [A-Z][a-z]+)\b")
_REFERENTIAL_ANSWER = re.compile(r"\b(?:he|she|they|it|that|those)\b", re.I)


def _classify_facets(text: str) -> list[str]:
    matched = [name for name, pat in _FACET_PATTERNS if pat.search(text)]
    return matched or ["general"]


def _is_salient_fact_sentence(sent: str, *, answering: bool = False) -> bool:
    s = sent.strip()
    if not s or s.endswith(("?", "？")):
        return False
    if _PERSONAL_STATEMENT.search(s):
        return True
    if answering and _ANSWER_DETAIL.search(s):
        return True
    if len(s) < 18:
        return False
    if _FIRST_PERSON_FACT_RE.search(s) or (answering and _REFERENTIAL_ANSWER.search(s)):
        return True
    return any(pat.search(s) for _, pat in _FACET_PATTERNS)


def build_self_curated_locomo_artifacts(
    sample: dict[str, Any],
    *,
    conv_idx: int,
    dia_to_raw: dict[str, str],
    parse_datetime_fn: Any,
    use_llm: bool = False,
    llm_cfg: dict[str, str] | None = None,
    llm_call_fn: Any | None = None,
    cache_dir: Path | None = None,
) -> tuple[dict[int, str], list[dict[str, Any]], dict[str, str]]:
    """Build zero-leakage L2 summaries, L3 memories, and Entity-Facet Profile Cards from raw turns.

    Strictly ignores `sample["observation"]` and `sample["session_summary"]`.
    Returns:
      - `session_summaries`: `{session_num -> summary_text}`
      - `memories_payload`: list of HubStore L3 memory dicts with `evidence_ids`
      - `entity_profile_cards`: `{speaker_lower -> formatted_profile_card}`
    """
    conv = sample["conversation"]
    cache_file: Path | None = None
    if cache_dir is not None:
        try:
            cache_dir = Path(cache_dir).expanduser()
            cache_dir.mkdir(parents=True, exist_ok=True)
            # Key only on raw input, never on questions, labels or supplied summaries.
            tag = "llm" if (use_llm and llm_cfg is not None) else "local_v2"
            raw = json.dumps(conv, ensure_ascii=False, sort_keys=True).encode()
            digest = hashlib.sha256(raw).hexdigest()
            cache_file = cache_dir / f"locomo_self_curated_{tag}_{conv_idx}_{digest}.json"
            if cache_file.is_file():
                cached = json.loads(cache_file.read_text(encoding="utf-8"))
                hydrated_mems: list[dict[str, Any]] = []
                for m_item in cached.get("memories_payload") or []:
                    dia_ids = list(m_item.get("evidence_dia_ids") or [])
                    ev_rids = [dia_to_raw[d] for d in dia_ids if d in dia_to_raw]
                    if not ev_rids:
                        ev_rids = [e for e in (m_item.get("evidence_ids") or []) if e in dia_to_raw.values()]
                    if not ev_rids:
                        continue
                    hydrated_mems.append({**m_item, "evidence_ids": ev_rids})
                return (
                    {int(k): str(v) for k, v in cached["session_summaries"].items()},
                    hydrated_mems,
                    dict(cached["entity_profile_cards"]),
                )
        except Exception:
            cache_file = None

    session_nums = sorted(
        int(k.split("_")[1])
        for k in conv
        if k.startswith("session_")
        and not k.endswith("_date_time")
        and isinstance(conv[k], list)
    )

    session_summaries: dict[int, str] = {}
    memories_payload: list[dict[str, Any]] = []
    # speaker_display -> facet -> list[str]
    profile_buckets: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    seen_facts_per_speaker: dict[str, set[str]] = defaultdict(set)

    for snum in session_nums:
        date_raw = str(conv.get(f"session_{snum}_date_time") or "")
        t_sess = parse_datetime_fn(date_raw, snum)
        date_disp = ensure_date_has_weekday(date_raw, t_sess)
        turns_in = conv[f"session_{snum}"]

        session_highlights: list[str] = []
        extracted_items: list[tuple[str, str, str, list[str]]] = []  # (speaker, fact, dia_id, facets)

        if use_llm and llm_cfg is not None and llm_call_fn is not None:
            transcript_lines: list[str] = []
            for tidx, turn in enumerate(turns_in):
                dia_id = str(turn.get("dia_id") or f"D{snum}:{tidx + 1}")
                speaker = str(turn.get("speaker") or "speaker")
                text = annotate_relative_dates(str(turn.get("text") or ""), t_sess)
                caption = str(turn.get("blip_caption") or "").strip()
                cap_s = f" (shared photo: {caption})" if caption else ""
                transcript_lines.append(f"[{dia_id}] {speaker}: {text}{cap_s}")
            prompt = (
                f"Session {snum} ({date_disp}):\n"
                + "\n".join(transcript_lines)[:12_000]
                + "\n\nExtract ALL concrete personal facts, hobbies, creative works, books, "
                "paintings, events, dates, relationships, career goals, and preferences mentioned "
                "in this session. Return strict JSON:\n"
                '{"summary": "1-2 sentence session summary", '
                '"facts": [{"speaker": "Name", "fact": "atomic dated fact", '
                '"dia_id": "D1:3", "facet": "activities_hobbies|creative_works_media|'
                'relationships_community|career_education|events_places|preferences_identity"}]}'
            )
            try:
                raw_out, _ = llm_call_fn(
                    llm_cfg,
                    "You are a precision memory curator. Extract only grounded facts with exact dia_id citations.",
                    prompt,
                    max_tokens=1400,
                )
                m = re.search(r"\{.*\}", raw_out, re.DOTALL)
                if m:
                    parsed = json.loads(m.group(0))
                    if parsed.get("summary"):
                        session_summaries[snum] = str(parsed["summary"]).strip()
                    for fobj in parsed.get("facts") or []:
                        sp = str(fobj.get("speaker") or "").strip()
                        ft = str(fobj.get("fact") or "").strip()
                        did = str(fobj.get("dia_id") or "").strip()
                        fac = str(fobj.get("facet") or "general").strip()
                        if sp and ft and did in dia_to_raw:
                            extracted_items.append((sp, ft, did, [fac]))
            except Exception:
                extracted_items = []

        # Deterministic zero-LLM extraction (primary in local mode, fallback if LLM failed)
        if not extracted_items:
            for tidx, turn in enumerate(turns_in):
                dia_id = str(turn.get("dia_id") or f"D{snum}:{tidx + 1}")
                speaker = str(turn.get("speaker") or "speaker").strip()
                text = str(turn.get("text") or "").strip()
                caption = str(turn.get("blip_caption") or "").strip()
                if caption:
                    cap_fact = f"{speaker} shared a photo: {caption}"
                    extracted_items.append(
                        (speaker, cap_fact, dia_id, _classify_facets(cap_fact))
                    )
                if not text:
                    continue
                anchored = annotate_relative_dates(text, t_sess)
                prev = turns_in[tidx - 1] if tidx else {}
                answering = (
                    prev.get("speaker") != speaker
                    and str(prev.get("text") or "").rstrip().endswith(("?", "？"))
                )
                for sent in _SENT_SPLIT_RE.split(anchored):
                    sent_c = sent.strip()
                    if not _is_salient_fact_sentence(sent_c, answering=answering):
                        continue
                    facets = _classify_facets(sent_c)
                    # Keep concise atomic snippet
                    fact_txt = f"{speaker}: {sent_c[:240]}"
                    extracted_items.append((speaker, fact_txt, dia_id, facets))

        for oidx, (speaker, fact_txt, dia_id, facets) in enumerate(extracted_items):
            ev_rid = dia_to_raw.get(dia_id)
            if not ev_rid:
                continue
            body_dated = f"[{date_disp}] {fact_txt}" if date_disp else fact_txt
            memories_payload.append(
                {
                    "id": f"selfmem_c{conv_idx}_s{snum}_{oidx}",
                    "title": f"{speaker} self-curated ({date_disp})" if date_disp else speaker,
                    "body": body_dated,
                    "kind": "fact",
                    "tags": [speaker, f"session_{snum}", *facets[:2]],
                    "evidence_dia_ids": [dia_id],
                    "evidence_ids": [ev_rid],
                }
            )
            if len(session_highlights) < 4:
                session_highlights.append(fact_txt[:140])

            norm_key = re.sub(r"\W+", " ", fact_txt.casefold()).strip()[:90]
            if norm_key and norm_key not in seen_facts_per_speaker[speaker]:
                seen_facts_per_speaker[speaker].add(norm_key)
                primary_facet = facets[0] if facets else "general"
                if primary_facet != "general" and len(profile_buckets[speaker][primary_facet]) < 14:
                    profile_buckets[speaker][primary_facet].append(
                        f"[{date_disp} | {dia_id}] {fact_txt[:180]}"
                    )

        if snum not in session_summaries:
            session_summaries[snum] = (
                f"Session {snum} ({date_disp}): " + " ; ".join(session_highlights)
                if session_highlights
                else f"Session {snum} ({date_disp})"
            )

    entity_profile_cards: dict[str, str] = {}
    for speaker, facet_map in profile_buckets.items():
        lines = [f"=== Entity Profile Card: {speaker} (Self-Curated from Raw Dialogue) ==="]
        for facet_name, _ in _FACET_PATTERNS:
            entries = facet_map.get(facet_name) or []
            if entries:
                lines.append(f"[{facet_name}]")
                for e in entries[:10]:
                    lines.append(f"  - {e}")
        if len(lines) > 1:
            entity_profile_cards[speaker.casefold()] = "\n".join(lines)[:2800]

    if cache_file is not None:
        with contextlib.suppress(Exception):
            atomic_write_json(
                cache_file,
                {
                    "session_summaries": {str(k): v for k, v in session_summaries.items()},
                    "memories_payload": memories_payload,
                    "entity_profile_cards": entity_profile_cards,
                },
            )

    return session_summaries, memories_payload, entity_profile_cards


def format_entity_profile_for_question(
    question: str,
    entity_profile_cards: dict[str, str],
    *,
    max_chars: int = 2400,
) -> str:
    """Return compact Entity-Facet Profile Card(s) for speakers referenced in `question`."""
    if not entity_profile_cards:
        return ""
    q_low = (question or "").casefold()
    q_ents = set(extract_query_entities(question))
    matched_cards: list[str] = []
    for sp_low, card in entity_profile_cards.items():
        if sp_low in q_low or sp_low in q_ents:
            matched_cards.append(card)
    if not matched_cards:
        return ""
    return "\n\n".join(matched_cards)[:max_chars]
