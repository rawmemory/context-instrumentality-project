"""Apply the optional audio-narrative payload. The model never selects files or timestamps."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .atomic_io import atomic_write_json
from .audio_highlights import matches_reviewed_turn
from .audio_narrative import build_fallback_timeline_days, verify_moment_quote_in_l0
from .cloud_files import local_file_stat, safe_directory
from .evidence_visibility import safe_text, voice_event
from .models import now_ms
from .voice_calendar import closing_dates_match, moment_dates_match

if TYPE_CHECKING:
    from .store import HubStore


def transcript_hash(text: str) -> str:
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()


def _prior_doc(path: Path) -> tuple[dict[str, dict[str, Any]], str | None]:
    if local_file_stat(path):
        try:
            doc = json.loads(path.read_text("utf-8"))
            moments = {
                m["evidence_id"]: m
                for s in doc["scenes"]
                for m in s["moments"]
                if isinstance(m.get("evidence_id"), str) and m.get("transcript_hash")
            }
            raw_closing = doc.get("nightly_closing")
            closing = raw_closing if isinstance(raw_closing, str) and raw_closing.strip() else None
            return moments, closing
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
    return {}, None


def save_audio_moments(
    store: HubStore,
    result: dict[str, Any],
    allowed: set[str],
    *,
    expected_revisions: dict[str, int] | None = None,
) -> int:
    proposals = result.get("audio_moments")
    if not isinstance(proposals, list):
        return 0
    candidates = {
        m["evidence_id"]: m
        for m in proposals
        if isinstance(m, dict)
        and isinstance(m.get("evidence_id"), str)
        and m["evidence_id"] in allowed
    }
    if not candidates:
        return 0
    voices = []
    with store._tx(False) as conn:
        for eid in candidates:
            row = conn.execute(
                """SELECT * FROM raw_events WHERE id=? AND source='voice' AND deleted=0
                      AND (valid_until IS NULL OR valid_until>?)""",
                (eid, now_ms()),
            ).fetchone()
            if expected_revisions is not None and (
                not row or expected_revisions.get(eid) != row["revision"]
            ):
                continue
            if row and (event := voice_event(row)):
                voices.append(event)
    days = build_fallback_timeline_days(voices, max_days=len(voices))
    by_id = {e["id"]: e for e in voices}
    transcripts = {e["id"]: e["body_text"] for e in voices}
    target = store.data_dir / "mobile_narratives"
    target.mkdir(mode=0o700, exist_ok=True)
    if not safe_directory(target):
        return 0
    saved = 0
    for date, day in days.items():
        path = target / f"{date}.json"
        if path.is_symlink() or (path.exists() and not local_file_stat(path)):
            continue
        moments, prior_closing = _prior_doc(path)
        prior_hashes = {eid: m.get("transcript_hash") for eid, m in moments.items()}
        accepted: set[str] = set()
        for scene in day["scenes"]:
            for anchor in scene["moments"]:
                eid = anchor["evidence_id"]
                candidate = candidates[eid]
                quote = str(candidate.get("verbatim_quote") or "").strip().strip("“”\"'「」『』")
                ok, reason = verify_moment_quote_in_l0(quote, transcripts[eid])
                if (
                    not ok
                    or reason == "empty_optional"
                    or safe_text(quote) != quote
                    or not matches_reviewed_turn(by_id[eid], quote)
                    or not moment_dates_match(by_id[eid], candidate)
                ):
                    continue
                moments[eid] = {
                    "evidence_id": eid,
                    "transcript_hash": transcript_hash(transcripts[eid]),
                    "headline": safe_text(candidate.get("headline") or anchor["headline"])[:16],
                    "summary": safe_text(candidate.get("summary") or quote)[:320],
                    "scene_title": safe_text(candidate.get("scene_title"))[:36],
                    "verbatim_quote": quote,
                }
                accepted.add(eid)
        if not accepted:
            continue
        closing = None
        closings = result.get("nightly_closings")
        for c in closings if isinstance(closings, list) else []:
            ids = c.get("evidence_ids") if isinstance(c, dict) else None
            if (
                isinstance(ids, list)
                and ids
                and all(isinstance(i, str) and i in accepted for i in ids)
            ):
                text = safe_text(c.get("text"))[:480]
                if closing_dates_match(text, (by_id[i] for i in ids)):
                    closing = text
                    break
        edited_prior = any(
            eid in prior_hashes and prior_hashes[eid] != moments[eid]["transcript_hash"]
            for eid in accepted
        )
        if closing is None and prior_closing is not None and not edited_prior:
            closing = prior_closing
        # Only a description overlay. All audio anchors, dates, IDs and grouping are
        # rebuilt from the current eligible L0 events at export time.
        atomic_write_json(
            path,
            {
                "schema_version": 1,
                "date": date,
                "nightly_closing": closing,
                "scenes": [{"moments": list(moments.values())}],
            },
        )
        saved += len(accepted)
    return saved
