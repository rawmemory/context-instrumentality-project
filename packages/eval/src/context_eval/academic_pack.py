"""Offline integrity checks and resumable, content-bound academic benchmark stages."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any

from context_hub.temporal import ensure_date_has_weekday

from .standard_benchmarks import (
    LOCOMO_CATEGORIES,
    _parse_longmemeval_datetime_ms,
    iter_json_array,
    opaque_reference,
)

READER_FIELDS = frozenset(
    {
        "item_id",
        "question",
        "question_date",
        "context_text",
        "context_tokens",
        "packed_session_ids",
    }
)
SUITES = (
    "longmemeval-s",
    "longmemeval-m",
    "longmemeval-oracle",
    "locomo-self-curated",
    "locomo-curated",
    "locomo-oracle-curated",
    "locomo-raw",
)


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("Duplicate field or item in benchmark JSON")
        obj[key] = value
    return obj


def _object(text: str) -> dict[str, Any]:
    obj = json.loads(text, object_pairs_hook=_unique_object)
    if not isinstance(obj, dict):
        raise ValueError("Expected an object in benchmark JSON")
    return obj


def read_rows(path: Path, *, kind: str) -> dict[str, dict[str, Any]]:
    """Read a single stage without consulting other stages (especially the gold key)."""
    rows: dict[str, dict[str, Any]] = {}
    with path.open(encoding="utf-8") as stream:
        for n, line in enumerate(stream, 1):
            if not line.strip():
                continue
            row = _object(line)
            iid = row.get("item_id")
            if not isinstance(iid, str) or not iid.strip() or iid in rows:
                raise ValueError(f"Duplicate or missing item ID on {kind} line {n}")
            if kind == "reader":
                if set(row) - READER_FIELDS:
                    raise ValueError(f"Unexpected field in blind input on line {n}")
                for key in ("context_text", "question"):
                    if not isinstance(row.get(key), str) or not row[key].strip():
                        raise ValueError(f"Missing reader {key} on line {n}")
                if not isinstance(row.get("question_date", ""), str):
                    raise ValueError("Invalid reader date")
                sessions = row.get("packed_session_ids", [])
                if not isinstance(sessions, list) or any(not isinstance(x, str) for x in sessions):
                    raise ValueError("Invalid packed_session_ids")
                if type(row.get("context_tokens")) is not int or row["context_tokens"] < 1:
                    raise ValueError("Invalid context_tokens")
            elif kind == "answers":
                if not isinstance(row.get("answer"), str) or not row["answer"].strip():
                    raise ValueError(f"Empty reader answer on line {n}")
            elif kind == "judgments":
                if type(row.get("correct")) is not bool:
                    raise ValueError(f"Judge verdict is not a JSON boolean on line {n}")
            else:
                raise ValueError("Unknown academic benchmark stage")
            rows[iid] = row
    if not rows:
        raise ValueError(f"Empty {kind} file")
    return rows


def read_gold(pack: Path) -> dict[str, dict[str, Any]]:
    gold = _object((pack / "gold_key.json").read_text(encoding="utf-8"))
    if not gold:
        raise ValueError("Empty gold key")
    for iid, g in gold.items():
        if not isinstance(g, dict) or g.get("item_id") != iid:
            raise ValueError("Gold item ID mismatch")
        if (
            not isinstance(g.get("gold_answer"), str)
            or not g.get("question")
            or not g.get("category")
        ):
            raise ValueError("Incomplete gold entry")
        for key in ("is_abstention", "retrieval_hit_at_5", "retrieval_hit_at_10"):
            if type(g.get(key)) is not bool:
                raise ValueError(f"Expected boolean {key}")
        if g["retrieval_hit_at_5"] and not g["retrieval_hit_at_10"]:
            raise ValueError("Inconsistent retrieval flags")
    return gold


def require_complete(expected: dict, actual: dict, stage: str) -> None:
    missing = len(expected.keys() - actual.keys())
    extra = len(actual.keys() - expected.keys())
    if missing or extra:
        raise ValueError(f"Incomplete {stage} ({missing} missing, {extra} unexpected)")


def label_counts(rows: dict[str, dict[str, Any]]) -> dict[str, int]:
    return {
        "labeled_item_ids": sum(iid.endswith("_abs") for iid in rows),
        "labeled_session_ids": sum(
            "answer_" in sid.lower()
            for row in rows.values()
            for sid in row.get("packed_session_ids", [])
        ),
    }


def require_blind(rows: dict[str, dict[str, Any]]) -> None:
    if any(label_counts(rows).values()):
        raise ValueError(
            "Input identifiers contain labels. Run preflight --blind-copy in a new directory."
        )


def verify_dataset(dataset: Path, gold: dict, inputs: dict, *, locomo: bool) -> int:
    """Verify public questions and labels one record at a time, including large M histories."""
    seen: set[str] = set()
    for index, entry in enumerate(iter_json_array(dataset)):
        if locomo:
            sample = str(entry.get("sample_id", index))
            for j, qa in enumerate(entry["qa"]):
                iid = f"{sample}#q{j}"
                if iid not in gold:
                    continue
                g = gold[iid]
                category = int(qa["category"])
                label = (
                    f"UNANSWERABLE / FALSE PREMISE (adversarial trap: {qa.get('adversarial_answer', '')})"
                    if category == 5
                    else str(qa.get("answer") or "")
                )
                if (
                    iid in seen
                    or g["question"] != qa["question"]
                    or g["gold_answer"] != label
                    or g["category"] != LOCOMO_CATEGORIES[category]
                    or g["is_abstention"] != (category == 5)
                ):
                    raise ValueError(f"Dataset mismatch in conversation {index}, entry {j}")
                seen.add(iid)
        else:
            original = str(entry["question_id"])
            iid = original if original in gold else opaque_reference(original)
            if iid not in gold:
                continue
            g = gold[iid]
            known_sessions = set(entry.get("haystack_session_ids", []))
            if iid != original:
                known_sessions = {opaque_reference(sid) for sid in known_sessions}
            if (
                g.get("source_item_id", iid) != original
                or set(inputs[iid].get("packed_session_ids", [])) - known_sessions
            ):
                raise ValueError(f"Source item or session ID mismatch on question {index}")
            date = str(entry.get("question_date") or "")
            if (
                iid in seen
                or g["question"] != entry["question"]
                or g["gold_answer"] != str(entry.get("answer") or "")
                or g["category"] != entry["question_type"]
                or g["is_abstention"] != original.endswith("_abs")
                or g.get("question_date", "")
                not in (
                    date,
                    ensure_date_has_weekday(date, _parse_longmemeval_datetime_ms(date, 0)),
                )
            ):
                raise ValueError(f"Dataset mismatch in question {index}")
            seen.add(iid)
    if len(seen) != len(gold):
        raise ValueError(f"{len(gold) - len(seen)} gold items absent from source dataset")
    return len(seen)


def audit_pack(
    pack_dir: Path, *, suite: str, expected_count: int | None = None, dataset: Path | None = None
) -> dict[str, Any]:
    """Validate readiness without contacting a provider or returning questions or answers."""
    pack = Path(pack_dir)
    suite = suite.replace("_", "-")
    if suite not in SUITES:
        raise ValueError("Unknown academic suite")
    locomo = suite.startswith("locomo-")
    inputs = read_rows(pack / "reader_inputs.jsonl", kind="reader")
    gold = read_gold(pack)
    require_complete(gold, inputs, "blind input")
    if expected_count is not None and len(gold) != expected_count:
        raise ValueError(f"Expected {expected_count} questions, found {len(gold)}")
    meta_path = pack / "pack_meta.json"
    if meta_path.exists():
        meta = _object(meta_path.read_text(encoding="utf-8"))
        if meta.get("count") != len(gold) or str(meta.get("suite", "")).replace("_", "-") != suite:
            raise ValueError("Pack metadata does not match suite or item count")
    for n, (iid, g) in enumerate(gold.items(), 1):
        inp = inputs[iid]
        date = g.get("question_date", "")
        if inp.get("question_date", "") not in (
            date,
            ensure_date_has_weekday(date, _parse_longmemeval_datetime_ms(date, 0)),
        ):
            raise ValueError(f"Question date mismatch on item {n}")
        if (
            inp["question"] != g["question"]
            or inp["context_tokens"] != g.get("context_tokens")
            or inp["context_tokens"] != max(1, len(inp["context_text"]) // 4)
        ):
            raise ValueError(f"Question or context metadata mismatch on item {n}")
        original = g.get("source_item_id", iid)
        if original != iid and iid != opaque_reference(original):
            raise ValueError("Incorrect opaque ID mapping")
        if ("#q" in iid) != locomo or (
            not locomo and g["is_abstention"] != original.endswith("_abs")
        ):
            raise ValueError(f"Suite or abstention mismatch on item {n}")
    positive = [g for g in gold.values() if not g["is_abstention"]]
    other = len(gold) - len(positive)
    context = sum(g["context_tokens"] for g in gold.values())
    full = sum(g["full_history_tokens"] for g in gold.values())
    audit = {
        "suite": suite,
        "metadata_present": meta_path.exists(),
        **label_counts(inputs),
        "count": len(gold),
        "positive_count": len(positive),
        "abstention_or_adversarial_count": other,
        "categories": dict(sorted(Counter(g["category"] for g in gold.values()).items())),
        "positive_hits_at_5": sum(g["retrieval_hit_at_5"] for g in positive),
        "positive_hits_at_10": sum(g["retrieval_hit_at_10"] for g in positive),
        "estimated_context_tokens": context,
        "estimated_full_history_tokens": full,
        "context_reduction_pct": round(100 * (1 - context / max(1, full)), 2),
        "reader_inputs_sha256": digest(pack / "reader_inputs.jsonl"),
        "gold_key_sha256": digest(pack / "gold_key.json"),
        "reader_outputs_present": (pack / "reader_outputs.jsonl").is_file(),
        "judge_outputs_present": (pack / "judge_outputs.jsonl").is_file(),
    }
    if dataset is not None:
        audit["verified_against_source"] = verify_dataset(dataset, gold, inputs, locomo=locomo)
        audit["source_sha256"] = digest(dataset)
    return audit


class StageJournal:
    """Keep paid work across restarts, bound to the exact model, prompts and inputs."""

    def __init__(self, output: Path, *, config: dict[str, Any]):
        self.output = output
        self.path = output.with_suffix(output.suffix + ".checkpoint.json")
        if output.name in ("reader_inputs.jsonl", "gold_key.json", "pack_meta.json"):
            raise ValueError("Stage output cannot replace a benchmark input")
        self.signature = hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()
        self.origin = {
            k: config[k]
            for k in ("model", "stage", "suite", "input", "gold", "dataset")
            if k in config
        }
        self.entries: dict[str, dict[str, Any]] = {}
        if self.path.exists():
            state = _object(self.path.read_text(encoding="utf-8"))
            if state.get("signature") != self.signature:
                raise ValueError("Checkpoint does not match this model, protocol or input pack")
            self.entries = state["entries"]
            if output.exists() and digest(output) not in (
                state.get("published_sha256"),
                state.get("pending_sha256"),
            ):
                raise ValueError("Stage output changed outside the checkpoint")
        elif output.exists():
            raise ValueError(
                "Existing stage output has no matching checkpoint. Use a clean output path."
            )

    def record(self, iid: str, value: dict[str, Any], usage: dict[str, int]) -> None:
        previous = self.entries.get(iid, {})
        self.entries[iid] = {
            **value,
            **{
                k: previous.get(k, 0) + int(usage.get(k, 0))
                for k in ("prompt_tokens", "completion_tokens")
            },
        }
        self._save()

    def _save(self, published: str | None = None, pending: str | None = None) -> None:
        from context_hub.atomic_io import atomic_write_json

        atomic_write_json(
            self.path,
            {
                "signature": self.signature,
                "origin": self.origin,
                "complete": published is not None,
                "pending_sha256": pending,
                "entries": self.entries,
                "published_sha256": published
                if published is not None
                else (digest(self.output) if self.output.exists() else None),
            },
        )

    def publish(self, rows: list[dict[str, Any]]) -> None:
        from context_hub.atomic_io import atomic_write_text

        text = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
        if not text:
            raise ValueError("Cannot publish an empty stage")
        self._save(pending=hashlib.sha256(text.encode()).hexdigest())
        atomic_write_text(self.output, text, mode=0o600)
        self._save(digest(self.output))

    def usage(self) -> dict[str, int]:
        return {
            k: sum(x.get(k, 0) for x in self.entries.values())
            for k in ("prompt_tokens", "completion_tokens")
        }


def validate_artifact(path: Path, **required: str) -> None:
    """Also support independently produced files, but never accept edited managed output."""
    sidecar = path.with_suffix(path.suffix + ".checkpoint.json")
    if sidecar.exists():
        obj = _object(sidecar.read_text(encoding="utf-8"))
        if not obj.get("complete") or obj.get("published_sha256") != digest(path):
            raise ValueError("Stage output does not match its checkpoint")
        if any(obj.get("origin", {}).get(k) != v for k, v in required.items()):
            raise ValueError("Stage output does not match requested model, pack or suite")


def blind_copy(pack: Path, destination: Path, *, suite: str) -> None:
    """Convert a prior LongMemEval pack without changing any of its retrieved text."""
    from context_hub.atomic_io import atomic_write_json, atomic_write_text

    if not suite.startswith("longmemeval-"):
        raise ValueError("Only LongMemEval needs the legacy ID conversion")
    audit_pack(pack, suite=suite)
    inputs = read_rows(pack / "reader_inputs.jsonl", kind="reader")
    gold = read_gold(pack)
    rows = []
    key = {}
    for iid, row in inputs.items():
        if gold[iid].get("source_item_id"):
            raise ValueError("Pack already uses opaque identifiers")
        ref = opaque_reference(iid)
        rows.append(
            {
                **row,
                "item_id": ref,
                "packed_session_ids": [
                    opaque_reference(s) for s in row.get("packed_session_ids", [])
                ],
            }
        )
        key[ref] = {**gold[iid], "item_id": ref, "source_item_id": iid}
        if key[ref]["is_abstention"]:
            key[ref].update(retrieval_hit_at_5=False, retrieval_hit_at_10=False)
    destination.mkdir(parents=True, exist_ok=False, mode=0o700)
    atomic_write_text(
        destination / "reader_inputs.jsonl",
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
        mode=0o600,
    )
    atomic_write_json(destination / "gold_key.json", key)
    atomic_write_json(
        destination / "pack_meta.json",
        {
            "suite": suite,
            "count": len(rows),
            "source_reader_sha256": digest(pack / "reader_inputs.jsonl"),
            "source_gold_sha256": digest(pack / "gold_key.json"),
            "opaque_identifiers": True,
        },
    )
