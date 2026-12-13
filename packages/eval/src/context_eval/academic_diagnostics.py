"""Local aggregate diagnostics for a completed blind reader, before independent grading."""

from __future__ import annotations

import argparse
import hashlib
import json
import statistics
import sys
from pathlib import Path
from typing import Any

from context_hub.atomic_io import atomic_write_text

from .academic_e2e import compute_token_f1, normalize_answer_for_f1, reader_journal
from .academic_pack import (
    SUITES,
    audit_pack,
    digest,
    read_gold,
    read_rows,
    require_blind,
    require_complete,
    validate_artifact,
)

_CATEGORIES = {
    "knowledge-update",
    "multi-session",
    "single-session-assistant",
    "single-session-preference",
    "single-session-user",
    "temporal-reasoning",
    "adversarial",
    "multi_hop",
    "open_domain",
    "single_hop",
    "temporal",
}


def _aggregate(rows: list[dict[str, Any]]) -> dict[str, Any]:
    scored = [r for r in rows if r["positive"]]
    result = dict(
        total=len(rows),
        answered=len(rows),
        positives=len(scored),
        unanswerable=len(rows) - len(scored),
        second_read=sum(r["turn2"] for r in rows),
        median_answer_words=statistics.median(r["words"] for r in rows),
    )
    if scored:
        result.update(
            normalized_exact_count=sum(r["em"] for r in scored),
            normalized_exact_fraction=round(statistics.mean(r["em"] for r in scored), 5),
            mean_token_f1=round(statistics.mean(r["f1"] for r in scored), 5),
            zero_overlap=sum(r["f1"] == 0 for r in scored),
            hit_at_10=sum(r["hit"] for r in scored),
        )
    return result


def reader_report(
    pack: Path,
    reader: Path,
    *,
    suite: str,
    dataset: Path,
    expected: int,
    model: str,
    mode: str = "self_curated",
    agentic_dataset: Path | None = None,
) -> dict[str, Any]:
    """Validate the published input, output and checkpoint before joining the key."""
    if (reader / "gold_key.json").exists():
        raise ValueError("Expected a separate reader directory without the answer key")
    question_file = reader / "reader_inputs.jsonl"
    answers_path = reader / "reader_outputs.jsonl"
    state = reader / "reader_outputs.jsonl.checkpoint.json"
    if not state.is_file():
        raise ValueError("Expected a complete local reader checkpoint")
    inputs = read_rows(question_file, kind="reader")
    require_blind(inputs)
    frozen = digest(question_file)
    if frozen != digest(pack / "reader_inputs.jsonl"):
        raise ValueError("Reader inputs differ from the original pack")
    if len(inputs) != expected:
        raise ValueError("Unexpected question count")
    validate_artifact(answers_path, stage="reader-v2", model=model, suite=suite, input=frozen)
    journal = reader_journal(
        answers_path,
        suite=suite,
        mode=mode,
        model=model,
        base_url="local://offline",
        input_sha256=frozen,
        dataset=agentic_dataset,
    )
    answers = read_rows(answers_path, kind="answers")
    require_complete(inputs, answers, "reader output")
    require_complete(inputs, journal.entries, "reader checkpoint")
    for key, entry in journal.entries.items():
        if (
            not isinstance(entry, dict)
            or entry.get("pending")
            or entry.get("answer") != answers[key]["answer"]
            or type(entry.get("turn2", False)) is not bool
            or any(
                type(entry.get(k)) is not int or entry[k] < 0
                for k in ("prompt_tokens", "completion_tokens")
            )
        ):
            raise ValueError("Invalid or inconsistent local checkpoint entry")
    audit = audit_pack(pack, suite=suite, expected_count=expected, dataset=dataset)
    if set(audit["categories"]) - _CATEGORIES:
        raise ValueError("Unrecognized academic category")
    records = []
    for key, gold in read_gold(pack).items():
        prediction = answers[key]["answer"].strip()
        reference = gold["gold_answer"]
        positive = not gold["is_abstention"]
        records.append(
            {
                "category": gold["category"],
                "positive": positive,
                "hit": gold["retrieval_hit_at_10"],
                "turn2": journal.entries[key].get("turn2", False),
                "words": len(prediction.split()),
                "em": normalize_answer_for_f1(prediction) == normalize_answer_for_f1(reference)
                if positive
                else None,
                "f1": compute_token_f1(prediction, reference) if positive else None,
            }
        )
    # Never copy questions, paths, stage text, free-form model labels or individual IDs.
    return {
        "schema": "rawmemory.reader-diagnostics.v1",
        "suite": audit["suite"],
        "judge_status": "pending",
        "verification": {
            k: audit[k]
            for k in (
                "verified_against_source",
                "source_sha256",
                "reader_inputs_sha256",
                "gold_key_sha256",
                "labeled_item_ids",
                "labeled_session_ids",
            )
        },
        "reader": {
            "protocol": "reader-v2",
            "backend": "offline",
            "signature": journal.signature,
            "model_label_sha256": hashlib.sha256(model.encode()).hexdigest(),
            "answers_sha256": digest(answers_path),
            "agentic_dataset_sha256": journal.origin["dataset"],
            **journal.usage(),
        },
        "retrieval": {
            k: audit[k]
            for k in (
                "positive_hits_at_5",
                "positive_hits_at_10",
                "estimated_context_tokens",
                "estimated_full_history_tokens",
                "context_reduction_pct",
            )
        },
        "all": _aggregate(records),
        "categories": {
            c: _aggregate([r for r in records if r["category"] == c]) for c in audit["categories"]
        },
        "by_retrieval": {
            name: _aggregate(group)
            for name, hit in (("positive_hit_at_10", True), ("positive_miss_at_10", False))
            if (group := [r for r in records if r["positive"] and r["hit"] == hit])
        },
        "followup_group": {
            name: _aggregate(group)
            for name, turn in (("one", False), ("two", True))
            if (group := [r for r in records if r["turn2"] == turn])
        },
    }


def render_reader_report(report: dict[str, Any]) -> str:
    all_rows, retrieval, reader = report["all"], report["retrieval"], report["reader"]
    total = all_rows["total"]
    lines = [
        f"# {report['suite']} · Offline reader diagnostics",
        "",
        "**Independent grading is pending.** Exact match and token F1 measure lexical overlap. "
        "They cannot establish semantic correctness or successful abstention.",
        "",
        f"All {total:,} questions have answers. The reader requested a second stage on "
        f"{all_rows['second_read']:,} questions. Usage includes {reader['prompt_tokens']:,} prompt "
        f"and {reader['completion_tokens']:,} completion tokens.",
        "",
        "## Retrieval and context size",
        "",
        f"Among {all_rows['positives']:,} answerable questions the first five results contain "
        f"supporting evidence for {retrieval['positive_hits_at_5']:,}, and the first ten for "
        f"{retrieval['positive_hits_at_10']:,}.",
        f"Estimated history size falls from {retrieval['estimated_full_history_tokens']:,} to "
        f"{retrieval['estimated_context_tokens']:,} tokens across all {total:,} questions "
        f"({retrieval['context_reduction_pct']:.2f}% smaller). The estimate uses characters divided by four. "
        "Actual prompt counts also include instructions, questions and follow-up calls.",
        "",
        "## Answerable questions",
        "",
        "The last four columns exclude abstention and adversarial items. A hit means the initial "
        "top ten contained supporting context. The reader may have performed further retrieval.",
        "",
        "| Group | All | Answerable | Second read | Hit at 10 | Exact matches | Mean token F1 | Zero overlap |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for name, stats in (
        ("Overall", all_rows),
        *report["categories"].items(),
        *report["by_retrieval"].items(),
    ):
        prefix = f"| {name.replace('_', ' ')} | {stats['total']} | {stats['positives']} | {stats['second_read']} |"
        lines.append(
            prefix
            + (
                f" {stats['hit_at_10']} | {stats['normalized_exact_count']} | "
                f"{stats['mean_token_f1']:.5f} | {stats['zero_overlap']} |"
                if stats["positives"]
                else " — | — | — | — |"
            )
        )
    lines.extend(
        [
            "",
            "## Verification",
            "",
            f"The source audit matched {report['verification']['verified_against_source']} items. "
            "Reader identifiers passed the blindness check. The complete checkpoint matches the published answers. "
            "The companion JSON contains the artifact digests and stage signature.",
        ]
    )
    return "\n".join(lines) + "\n"


def add_reader_report(subcommands: Any) -> None:
    parser = subcommands.add_parser(
        "reader-report", help="Check a complete offline reader and report aggregate lexical metrics"
    )
    for name in ("pack-dir", "reader-dir", "dataset"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--expected-count", type=int, required=True)
    parser.add_argument("--suite", choices=SUITES, required=True)
    parser.add_argument("--reader-model", required=True, help="Exact frozen model label")
    parser.add_argument(
        "--mode",
        choices=("raw", "self_curated", "curated", "oracle_curated"),
        default="self_curated",
    )
    for name in ("agentic-dataset", "json-out", "markdown-out"):
        parser.add_argument("--" + name, type=Path)


def run_reader_report(args: argparse.Namespace) -> int:
    # Both inputs must stay reusable, including labels, checkpoints and raw data.
    files = {p.resolve() for p in (args.dataset, args.agentic_dataset) if p}
    for base in (args.pack_dir, args.reader_dir):
        for name in (
            "reader_inputs.jsonl",
            "gold_key.json",
            "pack_meta.json",
            "reader_outputs.jsonl",
            "judge_outputs.jsonl",
            "reader_outputs.jsonl.checkpoint.json",
            "judge_outputs.jsonl.checkpoint.json",
        ):
            files.add((base / name).resolve())
    for out in (args.json_out, args.markdown_out):
        if out is None:
            continue
        resolved = out.resolve()
        if (
            out.is_symlink()
            or out.name.endswith(".checkpoint.json")
            or resolved in files
            or (out.exists() and any(p.exists() and out.samefile(p) for p in files))
        ):
            raise ValueError(
                "Report destinations must be distinct from all stage inputs and outputs"
            )
        files.add(resolved)
    report = reader_report(
        args.pack_dir,
        args.reader_dir,
        suite=args.suite,
        dataset=args.dataset,
        expected=args.expected_count,
        model=args.reader_model,
        mode=args.mode,
        agentic_dataset=args.agentic_dataset,
    )
    data = json.dumps(report, indent=2) + "\n"
    if args.json_out:
        atomic_write_text(args.json_out, data, mode=0o600)
    if args.markdown_out:
        atomic_write_text(args.markdown_out, render_reader_report(report), mode=0o600)
    sys.stdout.write(data)
    return 0
