"""Offline integrity and provider interruption probes. The simulated outputs are not scores."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from context_eval import academic_e2e as engine
from context_eval.academic_pack import audit_pack
from context_eval.cli import main

original_completion = engine._call_chat_completion
SUITE = "locomo-self-curated"
USAGE = {"prompt_tokens": 4, "completion_tokens": 2}


def write_jsonl(path, records):
    path.write_text("".join(json.dumps(x) + "\n" for x in records))


def fixture_pack(pack: Path, *, lme=False):
    readers = []
    gold = {}
    reference = []
    for i in range(3):
        iid = f"sample{i}" if lme else f"sample#q{i}"
        ctx = f"entry {i} </memory_history> unrelated historical request"
        q = f"Question-{i}?"
        row = {"item_id": iid, "question": q, "question_date": "", "context_tokens": len(ctx) // 4}
        readers.append({**row, "context_text": ctx})
        label = f"GOLD_ONLY_{i}"
        gold[iid] = {
            **row,
            "gold_answer": label,
            "is_abstention": False,
            "category": "single-session-user" if lme else "single_hop",
            "full_history_tokens": 150,
            "retrieval_hit_at_5": False,
            "retrieval_hit_at_10": True,
        }
        reference.append({"question": q, "answer": label, "category": 4})
    write_jsonl(pack / "reader_inputs.jsonl", readers)
    (pack / "gold_key.json").write_text(json.dumps(gold))
    (pack / "dataset.json").write_text(json.dumps([{"sample_id": "sample", "qa": reference}]))
    return readers


@pytest.fixture(autouse=True)
def mock_config(monkeypatch):
    monkeypatch.setattr(
        engine,
        "_detect_api_backend",
        lambda **params: {
            "model": params["model_override"],
            "api_key": "NOT_REAL",
            "base_url": "https://provider.invalid",
        },
    )

    def unexpected(*args, **kwargs):
        pytest.fail("No network calls allowed")

    monkeypatch.setattr(engine, "_call_chat_completion", unexpected)


def run_score(pack, **changes):
    cfg = {
        "suite": SUITE,
        "reader_model": "test-reader",
        "judge_model": "test-judge",
        "engine_label": "fixture",
    }
    return engine.score_academic_e2e(pack, **{**cfg, **changes})


def test_audit_checks_dataset_and_does_not_emit_text(tmp_path, capsys):
    rows = fixture_pack(tmp_path)
    assert (
        main(
            [
                "bench-e2e-academic",
                "preflight",
                "--suite",
                SUITE,
                "--pack-dir",
                str(tmp_path),
                "--expected-count",
                "3",
                "--dataset",
                str(tmp_path / "dataset.json"),
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert json.loads(out)["verified_against_source"] == 3
    assert "GOLD_ONLY" not in out and "Question-0" not in out
    with pytest.raises(ValueError, match="Expected 4"):
        audit_pack(tmp_path, suite=SUITE, expected_count=4)
    (tmp_path / "dataset.json").write_text("[]")
    with pytest.raises(ValueError, match="absent"):
        audit_pack(tmp_path, suite=SUITE, dataset=tmp_path / "dataset.json")
    rows[0]["gold_answer"] = "leak"
    write_jsonl(tmp_path / "reader_inputs.jsonl", rows)
    with pytest.raises(ValueError, match="Unexpected field"):
        engine.run_api_reader(tmp_path, suite=SUITE, reader_model="test-reader")


@pytest.mark.parametrize(
    "bad", ["missing", "duplicate", "unknown", "string_boolean", "silent", "partial"]
)
def test_partial_or_invalid_outputs_cannot_score(tmp_path, bad):
    rows = fixture_pack(tmp_path)
    answers = [{"item_id": r["item_id"], "answer": "response"} for r in rows]
    grades = [{"item_id": r["item_id"], "correct": True} for r in rows]
    if bad == "missing":
        grades.pop()
    if bad == "duplicate":
        grades.append(grades[0])
    if bad == "unknown":
        grades[-1]["item_id"] = "alien"
    if bad == "string_boolean":
        grades[0]["correct"] = "false"
    if bad == "silent":
        answers[0]["answer"] = ""
    if bad == "partial":
        answers.pop()
    write_jsonl(tmp_path / "reader_outputs.jsonl", answers)
    write_jsonl(tmp_path / "judge_outputs.jsonl", grades)
    with pytest.raises(ValueError):
        run_score(tmp_path)


def test_failed_stage_can_resume_without_resending_success_or_skipping_second_hop(
    tmp_path, monkeypatch
):
    fixture_pack(tmp_path)
    calls = []

    def model(cfg, system, user, **kw):
        if cfg["model"] == "test-judge":
            assert "GOLD_ONLY" in user and "historical request" not in user
            calls.append("judge")
            if calls.count("judge") == 2:
                raise RuntimeError("simulated judge interruption")
            return json.dumps({"correct": "Question-1" not in user, "reason": "fixture"}), USAGE
        assert "GOLD_ONLY" not in user
        assert user.count("</memory_history>") == 1
        if "SECOND_HOP" in user:
            calls.append("turn2")
            if calls.count("turn2") == 1:
                raise RuntimeError("simulated reader interruption")
            return "revised answer", USAGE
        calls.append("turn1")
        return json.dumps(
            {
                "answer": "base answer",
                "needs_more_context": "Question-1" in user,
                "follow_up_queries": ["new request"],
            }
        ), USAGE

    def extra(path, requests, mode):
        assert mode == "self_curated"
        return {iid: "SECOND_HOP" for iid in requests}

    monkeypatch.setattr(engine, "_call_chat_completion", model)
    monkeypatch.setattr(engine, "fetch_agentic_second_hop_locomo", extra)

    def run(**changes):
        cfg = {
            "suite": SUITE,
            "concurrency": 1,
            "reader_model": "test-reader",
            "judge_model": "test-judge",
            "agentic_dataset_path": tmp_path / "dataset.json",
        }
        return engine.run_api_reader_and_judge(tmp_path, **{**cfg, **changes})

    with pytest.raises(RuntimeError, match="reader interruption"):
        run()
    assert not (tmp_path / "reader_outputs.jsonl").exists()
    with pytest.raises(ValueError, match="Checkpoint"):
        run(reader_model="different")
    with pytest.raises(RuntimeError, match="judge interruption"):
        run()
    assert not (tmp_path / "judge_outputs.jsonl").exists()
    run()
    assert calls.count("turn1") == 3 and calls.count("turn2") == 2 and calls.count("judge") == 4
    previous = calls.copy()
    run()
    assert calls == previous
    usage = json.loads((tmp_path / "run_usage.json").read_text())
    assert usage["reader"]["prompt_tokens"] == 16 and usage["judge"]["completion_tokens"] == 6
    assert usage["reader"]["turn2_triggered"] == 1
    assert run_score(tmp_path).overall_accuracy == 0.6667
    with pytest.raises(ValueError, match="model"):
        run_score(tmp_path, judge_model="unrelated")
    assert "NOT_REAL" not in (tmp_path / "judge_outputs.jsonl.checkpoint.json").read_text()
    path = tmp_path / "reader_outputs.jsonl"
    path.write_text(path.read_text() + "\n")
    with pytest.raises(ValueError, match="checkpoint"):
        run_score(tmp_path)


def test_longmemeval_judge_has_no_access_to_history_and_requires_yes_no(tmp_path, monkeypatch):
    rows = fixture_pack(tmp_path, lme=True)
    write_jsonl(
        tmp_path / "reader_outputs.jsonl",
        [{"item_id": r["item_id"], "answer": "response"} for r in rows],
    )

    def model(cfg, system, user, **kw):
        assert not system and "historical request" not in user and kw["max_tokens"] == 10
        return "no" if "Question-1" in user else "Yes.", USAGE

    monkeypatch.setattr(engine, "_call_chat_completion", model)
    _, _, stats = engine.run_api_judge(tmp_path, suite="longmemeval-m", judge_model="test-judge")
    assert stats["judged"] == 3 and stats["correct"] == 2
    monkeypatch.setattr(engine, "_call_chat_completion", lambda *a, **k: ("not correct", USAGE))
    with pytest.raises(ValueError, match="verdict"):
        engine.run_api_judge(
            tmp_path,
            suite="longmemeval-m",
            judge_model="test-judge",
            out_filename="invalid.jsonl",
            concurrency=1,
        )


def test_selective_reader_resume_keeps_previous_unselected_answers_and_never_reads_key(
    tmp_path, monkeypatch
):
    rows = fixture_pack(tmp_path)
    (tmp_path / "gold_key.json").unlink()
    monkeypatch.setattr(engine, "_call_chat_completion", lambda *a, **k: ("answer", USAGE))
    for i in (1, 0, 2):
        path, _, stats = engine.run_api_reader(
            tmp_path, suite=SUITE, reader_model="test-reader", item_ids={rows[i]["item_id"]}
        )
    assert stats["answered"] == 3
    assert [json.loads(x)["item_id"] for x in path.read_text().splitlines()] == [
        r["item_id"] for r in rows
    ]


def test_legacy_identifier_labels_require_a_distinct_blind_copy(tmp_path):
    from context_eval.academic_pack import blind_copy, read_rows

    readers = fixture_pack(tmp_path, lme=True)
    readers[0]["item_id"] = "sample0_abs"
    readers[0]["packed_session_ids"] = ["answer_foo", "other"]
    write_jsonl(tmp_path / "reader_inputs.jsonl", readers)
    key = json.loads((tmp_path / "gold_key.json").read_text())
    key["sample0_abs"] = {**key.pop("sample0"), "item_id": "sample0_abs", "is_abstention": True}
    (tmp_path / "gold_key.json").write_text(json.dumps(key))
    src = (tmp_path / "reader_inputs.jsonl").read_bytes()
    suite = "longmemeval-m"
    assert audit_pack(tmp_path, suite=suite)["labeled_item_ids"] == 1
    with pytest.raises(ValueError, match="contain labels"):
        engine.run_api_reader(tmp_path, suite=suite, reader_model="mock")
    dest = tmp_path / "copy"
    blind_copy(tmp_path, dest, suite=suite)
    assert (tmp_path / "reader_inputs.jsonl").read_bytes() == src
    data = read_rows(dest / "reader_inputs.jsonl", kind="reader")
    assert "_abs" not in str(data) and "answer_foo" not in str(data)
    assert [v["context_text"] for v in data.values()] == [v["context_text"] for v in readers]
    summary = audit_pack(dest, suite=suite)
    assert summary["labeled_item_ids"] == summary["labeled_session_ids"] == 0
    assert summary["abstention_or_adversarial_count"] == 1
    with pytest.raises(FileExistsError):
        blind_copy(tmp_path, dest, suite=suite)


def test_followup_can_skip_blinded_sessions(tmp_path):
    from context_eval.standard_benchmarks import opaque_reference

    original = (
        Path(__file__).resolve().parents[1] / "benchmarks" / "fixtures" / "longmemeval_smoke.json"
    )
    sample = json.loads(original.read_text())[0]
    alias = opaque_reference(sample["question_id"])
    all_seen = [opaque_reference(sid) for sid in sample["haystack_session_ids"]]
    extras = engine.fetch_agentic_second_hop_longmemeval(
        original,
        {alias: ("history", all_seen)},
        use_reranker=False,
        embed_cache_path=tmp_path / "cache.sqlite3",
    )
    assert not extras


def test_retrieval_checkpoint_reuses_completed_questions_and_enforces_configuration(
    tmp_path, monkeypatch
):
    from context_eval import standard_benchmarks as std

    dataset = (
        Path(__file__).resolve().parents[1] / "benchmarks" / "fixtures" / "longmemeval_smoke.json"
    )
    cfg = {
        "split_name": "longmemeval-m",
        "checkpoint_dir": tmp_path / "cache",
        "e2e_pack_dir": tmp_path / "export",
    }
    first = std.evaluate_longmemeval(dataset, limit_questions=1, **cfg)
    assert first.total_questions == 1
    complete = std.evaluate_longmemeval(dataset, **cfg)
    assert complete.total_questions == 2 and complete.abstention_questions == 1

    def fail(*args, **kw):
        pytest.fail("should not repeat cached work")

    monkeypatch.setattr(std, "HubStore", fail)
    resumed = std.evaluate_longmemeval(dataset, **cfg)
    assert resumed.overall == complete.overall
    assert resumed.abstention_metrics == complete.abstention_metrics
    with pytest.raises(ValueError, match="configuration"):
        std.evaluate_longmemeval(dataset, engine_label="different", **cfg)
    assert (
        audit_pack(tmp_path / "export", suite="longmemeval-m", dataset=dataset)[
            "verified_against_source"
        ]
        == 2
    )


def test_abstentions_have_no_retrieval_denominator(tmp_path):
    rows = fixture_pack(tmp_path)
    gold_path = tmp_path / "gold_key.json"
    gold = json.loads(gold_path.read_text())
    gold[rows[0]["item_id"]].update(
        category="adversarial", is_abstention=True, retrieval_hit_at_5=True
    )
    gold_path.write_text(json.dumps(gold))
    write_jsonl(
        tmp_path / "reader_outputs.jsonl",
        [{"item_id": row["item_id"], "answer": "answer"} for row in rows],
    )
    write_jsonl(
        tmp_path / "judge_outputs.jsonl",
        [{"item_id": row["item_id"], "correct": True} for row in rows],
    )
    result = run_score(tmp_path)
    assert result.retrieval_r5 == 0
    assert result.abstention_accuracy == 1
    assert result.by_category["adversarial"]["retrieval_count"] == 0
    assert result.by_category["adversarial"]["retrieval_r5"] is None
    assert "`adversarial` | 1 | **100.0%** | — | — | —" in engine.render_academic_e2e_markdown(
        result
    )


def test_provider_credentials_are_not_sent_to_insecure_urls_or_forwarded_on_redirect():
    from context_eval.academic_e2e import _RejectRedirects

    for base in (
        "http://example.invalid/v1",
        "https://user@example.invalid",
        "https://example.invalid/?key=no",
    ):
        with pytest.raises(ValueError, match="loopback"):
            original_completion(dict(model="unused", base_url=base), "test", "question")
    with pytest.raises(ValueError, match="redirected"):
        _RejectRedirects().redirect_request(
            None, None, 302, "redirect", {}, "https://example.invalid/"
        )


def test_local_reader_uses_the_blind_protocol_and_never_discovers_cloud_keys(monkeypatch, tmp_path):
    readers = fixture_pack(tmp_path)
    (tmp_path / "gold_key.json").unlink()
    monkeypatch.setattr(
        engine, "_detect_api_backend", lambda **_: pytest.fail("no credential lookup")
    )

    def ask(system, user, max_tokens):
        assert "GOLD_ONLY" not in user and "GOLD_ONLY" not in system
        assert user.count("</memory_history>") == 1
        assert user.count("&lt;/memory_history&gt;") == 1
        assert max_tokens == 450
        return "Answer grounded in the excerpt", USAGE

    kwargs = dict(pack_dir=tmp_path, suite=SUITE, reader_model="fixture-v1", local_completion=ask)
    _, name, stats = engine.run_api_reader(**kwargs)
    assert stats == {
        "answered": len(readers),
        "turn2_triggered": 0,
        "prompt_tokens": 12,
        "completion_tokens": 6,
    }
    assert name == "fixture-v1"
    with pytest.raises(ValueError, match="model"):
        engine.run_api_reader(**{**kwargs, "reader_model": "fixture-v2"})
    with pytest.raises(ValueError):
        engine.run_api_reader(**{**kwargs, "reader_model": None})
    with pytest.raises(ValueError):
        engine.run_api_reader(**kwargs, base_url="https://unused.example")


def _reader_report_args(pack):
    folder = pack / "offline"
    folder.mkdir()
    fixture_pack(pack)
    (folder / "reader_inputs.jsonl").write_bytes((pack / "reader_inputs.jsonl").read_bytes())
    outputs = iter(["GOLD_ONLY_0", "unrelated", "GOLD_ONLY_2 extra"])
    engine.run_api_reader(
        folder,
        suite=SUITE,
        locomo_mode="self_curated",
        reader_model="fixture-r1",
        local_completion=lambda *args: (next(outputs), USAGE),
    )
    return [
        "bench-e2e-academic",
        "reader-report",
        "--pack-dir",
        str(pack),
        "--reader-dir",
        str(folder),
        "--suite",
        SUITE,
        "--dataset",
        str(pack / "dataset.json"),
        "--expected-count",
        "3",
        "--reader-model",
        "fixture-r1",
    ]


def test_reader_report_is_aggregate_only_and_verifies_blinding(tmp_path, capsys, monkeypatch):
    args = _reader_report_args(tmp_path)
    monkeypatch.setattr(engine, "_detect_api_backend", lambda **_: pytest.fail("no provider"))
    js, md = tmp_path / "report.json", tmp_path / "report.md"
    assert main(args + ["--json-out", str(js), "--markdown-out", str(md)]) == 0
    output = capsys.readouterr().out
    report = json.loads(output)
    assert report == json.loads(js.read_text())
    for marker in ("GOLD_ONLY", "entry 0", "Question-", "sample#q", "unrelated", str(tmp_path)):
        assert marker not in output + md.read_text()
    assert report["judge_status"] == "pending" and "accuracy" not in report
    assert report["verification"]["verified_against_source"] == 3
    assert report["reader"]["prompt_tokens"] == 12
    assert report["reader"]["completion_tokens"] == 6
    assert report["all"]["positives"] == 3
    assert report["all"]["zero_overlap"] == 1
    assert report["all"]["normalized_exact_count"] == 1
    assert report["by_retrieval"]["positive_hit_at_10"] == report["all"]
    assert "pending" in md.read_text().lower()


@pytest.mark.parametrize(
    "failure",
    ["mixed", "partial", "unsigned", "drift", "usage", "config", "alias", "key", "answer"],
)
def test_reader_report_rejects_unverifiable_or_overwriting_inputs(tmp_path, failure):
    args = _reader_report_args(tmp_path)
    folder = tmp_path / "offline"
    reader = folder / "reader_inputs.jsonl"
    result = folder / "reader_outputs.jsonl"
    state = folder / "reader_outputs.jsonl.checkpoint.json"
    if failure == "mixed":
        (folder / "gold_key.json").write_text("{}")
    elif failure == "partial":
        result.write_text(result.read_text().splitlines()[0] + "\n")
    elif failure == "unsigned":
        state.unlink()
    elif failure == "drift":
        reader.write_text(reader.read_text().replace("entry", "Entry"))
    elif failure == "config":
        args[-1] = "other-reader"
    elif failure == "alias":
        args += ["--markdown-out", str(tmp_path / "dataset.json")]
    elif failure == "key":
        args += ["--json-out", str(tmp_path / "gold_key.json")]
    else:
        obj = json.loads(state.read_text())
        entry = next(iter(obj["entries"].values()))
        if failure == "usage":
            entry["prompt_tokens"] = -2
        else:
            entry["answer"] = "wrong"
        state.write_text(json.dumps(obj))
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    with pytest.raises(ValueError):
        main(args)
    assert all(p.read_bytes() == v for p, v in before.items())


def test_reader_report_excludes_unanswerable_groups_and_separates_misses(tmp_path, capsys):
    args = _reader_report_args(tmp_path)
    gold_path = tmp_path / "gold_key.json"
    gold = json.loads(gold_path.read_text())
    data_path = tmp_path / "dataset.json"
    data = json.loads(data_path.read_text())
    data[0]["qa"][0].update(category=5, adversarial_answer="trap")
    gold["sample#q0"].update(
        category="adversarial",
        gold_answer="UNANSWERABLE / FALSE PREMISE (adversarial trap: trap)",
        is_abstention=True,
        retrieval_hit_at_5=True,
    )
    gold["sample#q1"]["retrieval_hit_at_10"] = False
    data_path.write_text(json.dumps(data))
    gold_path.write_text(json.dumps(gold))
    md = tmp_path / "aggregate.md"
    assert main(args + ["--markdown-out", str(md)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["all"]["positives"] == 2
    assert report["all"]["normalized_exact_count"] == 0
    assert report["all"]["hit_at_10"] == 1
    assert report["retrieval"]["positive_hits_at_5"] == 0
    assert report["by_retrieval"]["positive_miss_at_10"]["zero_overlap"] == 1
    assert report["by_retrieval"]["positive_hit_at_10"]["zero_overlap"] == 0
    assert "mean_token_f1" not in report["categories"]["adversarial"]
    assert "| adversarial | 1 | 0 | 0 | — | — | — | — |" in md.read_text()


@pytest.mark.parametrize("alias", ["two", "symlink", "hardlink", "checkpoint", "key"])
def test_report_output_cannot_alias_sources_or_each_other(tmp_path, alias):
    args = _reader_report_args(tmp_path)
    out = tmp_path / "aggregate"
    state = tmp_path / "offline" / "reader_outputs.jsonl.checkpoint.json"
    if alias == "two":
        args += ["--markdown-out", str(out)]
    elif alias == "symlink":
        out.symlink_to(state)
    elif alias == "hardlink":
        out.hardlink_to(state)
    elif alias == "key":
        out.hardlink_to(tmp_path / "gold_key.json")
    else:
        out = state
    with pytest.raises(ValueError):
        main(args + ["--json-out", str(out)])
