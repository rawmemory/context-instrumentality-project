"""Tests for REC-216 CLI defects in Headless AutoDream (`codex` effort/usage + `agy` sub-batching)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from context_hub.dream_backfill import _make_generic_json_caller
from context_hub.dream_runner import (
    DEFAULT_DREAM_CONFIG,
    _build_cli_invocation,
    _extract_cli_usage,
    _merge_dream_payloads,
    _partition_episodes_for_subbatches,
    _run_cli_with_model_fallback,
    _unwrap_cli_response_text,
    resolve_cli_model_for_stage,
    run_daily_dream,
    save_dream_config,
)
from context_hub.knowledge_vault import _build_vault_cli_invocation
from context_hub.models import Privacy, Provenance, RawEventIn, now_ms
from context_hub.store import HubStore


def _seed_episode(
    store: HubStore,
    *,
    sid: str,
    title: str,
    text: str,
    project: str = "demo-proj",
    source: str = "ai_chat",
    age_minutes: int = 30,
    episode_id: str | None = None,
    seq: int = 0,
) -> dict[str, Any]:
    ts = now_ms() - age_minutes * 60_000 + seq * 1000
    ev = RawEventIn(
        source=source,
        connector="test-conn",
        t_start=ts,
        t_end=ts + 1000,
        actor="self",
        project=project,
        episode_id=episode_id,
        kind="chat_turn" if source == "ai_chat" else "clipboard",
        title=title,
        content={"text": text},
        context={"session_id": sid},
        privacy=Privacy(tier="shareable"),
        provenance=Provenance(connector="test-conn", source_id=f"{sid}:{seq}:{ts}"),
    )
    return store.ingest_event(ev)


def _make_codex_jsonl(
    payload_obj: dict[str, Any],
    *,
    input_tokens: int,
    output_tokens: int,
    cached_input_tokens: int = 0,
    reasoning_output_tokens: int = 0,
    extra_turns: list[dict[str, int]] | None = None,
) -> str:
    events: list[dict[str, Any]] = [
        {"type": "thread.started", "thread_id": "019c1234-5678-7000-8000-000000000001"},
        {"type": "turn.started"},
        {
            "type": "item.completed",
            "item": {"id": "item_0", "type": "reasoning", "text": "Checking evidence IDs."},
        },
        {
            "type": "item.completed",
            "item": {
                "id": "item_1",
                "type": "agent_message",
                "text": json.dumps(payload_obj, ensure_ascii=False),
            },
        },
        {
            "type": "turn.completed",
            "usage": {
                "input_tokens": input_tokens,
                "cached_input_tokens": cached_input_tokens,
                "output_tokens": output_tokens,
                "reasoning_output_tokens": reasoning_output_tokens,
            },
        },
    ]
    for extra in extra_turns or []:
        events.append({"type": "turn.completed", "usage": extra})
    return "\n".join(json.dumps(ev, ensure_ascii=False) for ev in events) + "\n"


def _extract_codex_config_overrides(argv: list[str]) -> list[str]:
    out: list[str] = []
    for idx, tok in enumerate(argv):
        if tok == "-c" and idx + 1 < len(argv):
            out.append(argv[idx + 1])
    return out


# ---------------------------------------------------------------------------
# Defect 1: codex explicit -c model_reasoning_effort override + injection guard
# ---------------------------------------------------------------------------


def test_defect1_codex_reasoning_effort_override_and_injection_guards(tmp_path: Path) -> None:
    cfg_auto = {**DEFAULT_DREAM_CONFIG, "model_tier": "skill_auto"}
    cfg_light = {**DEFAULT_DREAM_CONFIG, "model_tier": "lightweight"}
    cfg_std = {**DEFAULT_DREAM_CONFIG, "model_tier": "standard"}

    # Lightweight stages (planner, single, stage1, map, cards, lint) must explicitly resolve effort="low"
    for stage in ("planner", "single", "stage1", "map", "cards", "lint"):
        assert resolve_cli_model_for_stage("codex", stage=stage, config=cfg_auto, data_dir=tmp_path) == (
            "gpt-5.4-mini",
            "low",
        )
        assert resolve_cli_model_for_stage("codex", stage=stage, config=cfg_light, data_dir=tmp_path) == (
            "gpt-5.4-mini",
            "low",
        )

    # Standard / strong tier must resolve safe non-ultra effort ("medium") so global config `ultra` is overridden
    assert resolve_cli_model_for_stage("codex", stage="single", config=cfg_std, data_dir=tmp_path) == (
        None,
        "medium",
    )
    assert resolve_cli_model_for_stage("codex", stage="stage2", config=cfg_auto, data_dir=tmp_path) == (
        None,
        "medium",
    )

    mcp_p = tmp_path / "mcp.json"

    # 1. Lightweight codex invocation passes --json, -m gpt-5.4-mini, and -c model_reasoning_effort=low
    argv_light, stdin_light = _build_cli_invocation(
        "codex",
        executable="/bin/codex",
        prompt_text="prompt",
        mcp_config_path=mcp_p,
        timeout_seconds=120,
        model="gpt-5.4-mini",
        effort="low",
    )
    assert stdin_light == "prompt"
    assert "--json" in argv_light
    assert "-m" in argv_light and argv_light[argv_light.index("-m") + 1] == "gpt-5.4-mini"
    assert "model_reasoning_effort=low" in _extract_codex_config_overrides(argv_light)
    assert argv_light[-1] == "-"

    # 2. Defense-in-depth: even if effort is omitted for a mini model, still emits model_reasoning_effort=low
    argv_mini_no_eff, _ = _build_cli_invocation(
        "codex",
        executable="/bin/codex",
        prompt_text="prompt",
        mcp_config_path=mcp_p,
        timeout_seconds=120,
        model="gpt-5.4-mini",
        effort=None,
    )
    assert "model_reasoning_effort=low" in _extract_codex_config_overrides(argv_mini_no_eff)

    # 3. Standard codex invocation (model=None) emits safe medium effort override
    argv_std, _ = _build_cli_invocation(
        "codex",
        executable="/bin/codex",
        prompt_text="prompt",
        mcp_config_path=mcp_p,
        timeout_seconds=120,
        model=None,
        effort="medium",
    )
    assert "--json" in argv_std
    assert "-m" not in argv_std
    assert "model_reasoning_effort=medium" in _extract_codex_config_overrides(argv_std)

    # 4. Injection & unsupported effort values (`ultra`, `xhigh`, shell/flag payloads) are strictly blocked
    for bad_effort in ("ultra", "xhigh", "low; rm -rf /", "--dangerously-bypass-approvals-and-sandbox", "low\nfoo=bar"):
        argv_bad, _ = _build_cli_invocation(
            "codex",
            executable="/bin/codex",
            prompt_text="prompt",
            mcp_config_path=mcp_p,
            timeout_seconds=120,
            model="gpt-5.4-mini",
            effort=bad_effort,
        )
        assert bad_effort not in " ".join(argv_bad)
        assert _extract_codex_config_overrides(argv_bad) == ["model_reasoning_effort=low"]

    # 5. Sibling caller `_build_vault_cli_invocation` also overrides effort safely and passes --json
    v_argv, _ = _build_vault_cli_invocation(
        "codex",
        executable="/bin/codex",
        prompt_text="vault prompt",
        read_only=True,
        timeout_seconds=120,
        model="gpt-5.4-mini",
        effort="ultra",
    )
    assert "--json" in v_argv
    assert "ultra" not in " ".join(v_argv)
    assert _extract_codex_config_overrides(v_argv) == ["model_reasoning_effort=low"]


def test_defect1_codex_fallback_preserves_safe_effort_on_unknown_model_and_recovers_on_flag_rejection(
    tmp_path: Path, monkeypatch
) -> None:
    mcp_p = tmp_path / "mcp.json"
    ok_jsonl = _make_codex_jsonl({"summary": "ok", "episodes": []}, input_tokens=500, output_tokens=50)

    # Case A: unknown model -> drops -m, keeps safe -c model_reasoning_effort=medium
    seen_a: list[list[str]] = []

    def _fake_unknown_model(argv: list[str], **_kw: Any):
        seen_a.append(list(argv))
        if "-m" in argv:
            return (1, "", "Error: unknown model 'gpt-99-mini'", False)
        return (0, ok_jsonl, "", False)

    monkeypatch.setattr("context_hub.dream_runner._run_subprocess_with_pgkill", _fake_unknown_model)
    rc, _out, _err, timed_out, used_label, usage = _run_cli_with_model_fallback(
        "codex",
        executable="/bin/codex",
        prompt_text="hello",
        mcp_config_path=mcp_p,
        timeout_seconds=60,
        run_dir=tmp_path,
        env={},
        model="gpt-99-mini",
        effort="low",
    )
    assert rc == 0 and not timed_out
    assert len(seen_a) == 2
    assert "-m" not in seen_a[1]
    assert _extract_codex_config_overrides(seen_a[1]) == ["model_reasoning_effort=medium"]
    assert used_label == "default(medium)"
    assert usage["input_tokens"] == 500 and usage["output_tokens"] == 50

    # Case B: legacy CLI rejects --json and -c -> retries cleanly and parses stderr `tokens used`
    seen_b: list[list[str]] = []

    def _fake_legacy_flags(argv: list[str], **_kw: Any):
        seen_b.append(list(argv))
        if "--json" in argv or "-c" in argv:
            return (2, "", "error: unexpected argument '--json' found; unexpected argument '-c' found", False)
        return (0, '{"summary": "legacy ok", "episodes": []}', "tokens used\n3,210\n", False)

    monkeypatch.setattr("context_hub.dream_runner._run_subprocess_with_pgkill", _fake_legacy_flags)
    rc_b, out_b, _err_b, timed_out_b, _label_b, usage_b = _run_cli_with_model_fallback(
        "codex",
        executable="/bin/codex",
        prompt_text="hello",
        mcp_config_path=mcp_p,
        timeout_seconds=60,
        run_dir=tmp_path,
        env={},
        model="gpt-5.4-mini",
        effort="low",
    )
    assert rc_b == 0 and not timed_out_b
    assert len(seen_b) == 2
    assert "--json" not in seen_b[1] and "-c" not in seen_b[1]
    assert json.loads(_unwrap_cli_response_text("codex", out_b))["summary"] == "legacy ok"
    assert usage_b["input_tokens"] == 3210


# ---------------------------------------------------------------------------
# Defect 3: codex JSONL unwrapping + token usage parsing + dream_runs SQLite
# ---------------------------------------------------------------------------


def test_defect3_codex_jsonl_unwrap_and_usage_parsing_with_stderr_fallback() -> None:
    payload = {"summary": "Distilled codex run", "episodes": [], "memories": [], "decisions": []}
    jsonl = _make_codex_jsonl(
        payload,
        input_tokens=24763,
        cached_input_tokens=24448,
        output_tokens=122,
        reasoning_output_tokens=45,
        extra_turns=[
            {
                "input_tokens": 1200,
                "cached_input_tokens": 500,
                "output_tokens": 80,
                "reasoning_output_tokens": 15,
            }
        ],
    )
    unwrapped = _unwrap_cli_response_text("codex", jsonl)
    assert json.loads(unwrapped) == payload

    usage = _extract_cli_usage("codex", jsonl, stderr="tokens used\n99,999\n")
    # JSONL turn.completed takes precedence over stderr fallback (no double counting)
    assert usage["input_tokens"] == 24763 + 1200
    assert usage["output_tokens"] == 122 + 80
    assert usage["thinking_tokens"] == 45 + 15
    assert usage["cached_input_tokens"] == 24448 + 500

    # JSONL with zero agent_message must not leak thread.started as model response
    empty_jsonl = '{"type":"thread.started","thread_id":"t1"}\n{"type":"turn.completed","usage":{"input_tokens":10,"output_tokens":0}}\n'
    assert _unwrap_cli_response_text("codex", empty_jsonl) == ""

    # Plain-text stderr fallback (newline & inline forms)
    assert _extract_cli_usage("codex", '{"summary":"ok"}', stderr="Reading prompt...\ntokens used\n4,719\n") == {
        "input_tokens": 4719,
        "output_tokens": 0,
        "thinking_tokens": 0,
    }
    assert _extract_cli_usage("codex", '{"summary":"ok"}', stderr="tokens used: 12,345\n") == {
        "input_tokens": 12345,
        "output_tokens": 0,
        "thinking_tokens": 0,
    }
    # Mid-sentence prose mentioning "tokens used" must not false-match as CLI usage
    assert _extract_cli_usage("codex", '{"summary":"We discussed tokens used 999 in chat"}', stderr="") == {
        "input_tokens": 0,
        "output_tokens": 0,
        "thinking_tokens": 0,
    }

    # Hallucinated evidence_ids on a duplicate memory in batch 2 must never poison valid evidence from batch 1
    merged = _merge_dream_payloads(
        [
            (
                {
                    "summary": "Batch 1",
                    "episodes": [],
                    "memories": [
                        {
                            "kind": "fact",
                            "title": "Valid Shared Rule",
                            "body": "Keep L0 immutable.",
                            "project": "raw-memory",
                            "evidence_ids": ["ev_valid_1"],
                        }
                    ],
                },
                {"ep_1"},
                {"ev_valid_1"},
            ),
            (
                {
                    "summary": "Batch 2",
                    "episodes": [],
                    "memories": [
                        {
                            "kind": "fact",
                            "title": "Valid Shared Rule",
                            "body": "Keep L0 immutable with extra hallucinated citation.",
                            "project": "raw-memory",
                            "evidence_ids": ["ev_hallucinated_999"],
                        }
                    ],
                },
                {"ep_2"},
                {"ev_valid_2"},
            ),
        ]
    )
    assert len(merged["memories"]) == 1
    assert merged["memories"][0]["evidence_ids"] == ["ev_valid_1"]
    assert merged["memories"][0]["body"] == "Keep L0 immutable."


def test_defect1_and_3_codex_end_to_end_persists_tokens_in_dream_runs_and_backfill(
    tmp_path: Path, monkeypatch
) -> None:
    store = HubStore(tmp_path)
    try:
        r1 = _seed_episode(
            store,
            sid="cx-1",
            title="Codex Architecture Principle",
            text="Decided to always pass explicit reasoning effort to headless codex invocations so mini models never inherit ultra. " * 4,
            project="raw-memory",
        )
        r2 = _seed_episode(
            store,
            sid="cx-2",
            title="Token Telemetry Rule",
            text="Decided to parse codex --json turn.completed usage into dream_runs SQLite telemetry columns. " * 4,
            project="raw-memory-cli",
        )
        assert r1["episode_id"] != r2["episode_id"]
        save_dream_config(
            tmp_path,
            {"enabled": True, "runner_mode": "codex", "model_tier": "skill_auto"},
        )
        monkeypatch.setattr("context_hub.dream_runner._which_cli", lambda name: "/bin/codex" if name == "codex" else None)

        seen_calls: list[list[str]] = []

        def _fake_codex(argv: list[str], *, stdin_text: str | None = None, **_kw: Any):
            seen_calls.append(list(argv))
            assert "--json" in argv
            assert "-m" in argv and argv[argv.index("-m") + 1] == "gpt-5.4-mini"
            assert _extract_codex_config_overrides(argv) == ["model_reasoning_effort=low"]
            assert stdin_text is not None
            if "Raw Memory Extraction Planner" in stdin_text:
                plan_obj = {
                    "goal_interpretation": "提炼 codex CLI 治理决策",
                    "execution_strategy": "single_lightweight",
                    "selected_models": {"extract": "gpt-5.4-mini", "synthesize": None},
                    "episode_plan": [
                        {"episode_id": r1["episode_id"], "action": "extract_deep", "focus_lens": "effort", "reason": "core"},
                        {"episode_id": r2["episode_id"], "action": "extract_deep", "focus_lens": "usage", "reason": "core"},
                    ],
                    "custom_extraction_instructions": ["提取 CLI 规范决策"],
                }
                return (
                    0,
                    _make_codex_jsonl(
                        plan_obj,
                        input_tokens=1400,
                        cached_input_tokens=400,
                        output_tokens=210,
                        reasoning_output_tokens=30,
                    ),
                    "",
                    False,
                )
            extract_obj = {
                "summary": "已用 codex 轻量档完成 2 段记录提炼",
                "episodes": [
                    {
                        "episode_id": r1["episode_id"],
                        "title": "Codex 推理强度显式覆盖",
                        "summary": "明确 headless codex 调用显式传 -c model_reasoning_effort。",
                        "evidence_ids": [r1["event"]["id"]],
                    },
                    {
                        "episode_id": r2["episode_id"],
                        "title": "Codex Token 遥测解析",
                        "summary": "解析 codex --json 用量事件写入 dream_runs。",
                        "evidence_ids": [r2["event"]["id"]],
                    },
                ],
                "decisions": [
                    {
                        "project": "raw-memory",
                        "topic": "codex_headless_reasoning_override",
                        "statement": "Headless codex CLI calls explicitly pass -c model_reasoning_effort=low for mini models.",
                        "evidence_ids": [r1["event"]["id"]],
                    }
                ],
                "memories": [],
                "delete_memory_ids": [],
                "retract_decision_ids": [],
            }
            return (
                0,
                _make_codex_jsonl(
                    extract_obj,
                    input_tokens=6200,
                    cached_input_tokens=3100,
                    output_tokens=490,
                    reasoning_output_tokens=65,
                ),
                "",
                False,
            )

        monkeypatch.setattr("context_hub.dream_runner._run_subprocess_with_pgkill", _fake_codex)
        res = run_daily_dream(store, trigger="manual", force=True)
        assert res["ok"] is True
        assert len(seen_calls) == 2

        # Verify SQLite dream_runs persisted exact summed token telemetry (NOT 0!)
        with store._tx(False) as conn:
            row = conn.execute(
                "SELECT runner_kind, model_used, input_tokens, output_tokens, thinking_tokens FROM dream_runs WHERE id = ?",
                (res["run"]["id"],),
            ).fetchone()
        assert row is not None
        assert row["runner_kind"] == "codex"
        assert row["model_used"] == "gpt-5.4-mini"
        assert row["input_tokens"] == 1400 + 6200
        assert row["output_tokens"] == 210 + 490
        assert row["thinking_tokens"] == 30 + 65

        # Also verify dream_backfill CLI caller uses -c model_reasoning_effort=low and propagates cached_tokens
        bf_calls: list[list[str]] = []

        def _fake_bf_codex(argv: list[str], **_kw: Any):
            bf_calls.append(list(argv))
            return (
                0,
                _make_codex_jsonl(
                    {"ok": True, "episodes": []},
                    input_tokens=3000,
                    cached_input_tokens=1800,
                    output_tokens=220,
                    reasoning_output_tokens=12,
                ),
                "",
                False,
            )

        monkeypatch.setattr("context_hub.dream_runner._run_subprocess_with_pgkill", _fake_bf_codex)
        caller, agent_name = _make_generic_json_caller(
            store=store,
            runner_kind="codex",
            config={**DEFAULT_DREAM_CONFIG, "model_tier": "skill_auto"},
            run_dir=tmp_path,
        )
        parsed_bf, usage_bf = caller("sys", "user", 4096)
        assert parsed_bf["ok"] is True
        assert "gpt-5.4-mini" in agent_name
        assert len(bf_calls) == 1
        assert _extract_codex_config_overrides(bf_calls[0]) == ["model_reasoning_effort=low"]
        assert usage_bf == {
            "prompt_tokens": 3000,
            "completion_tokens": 220,
            "thoughts_tokens": 12,
            "cached_tokens": 1800,
        }
    finally:
        store.close()


# ---------------------------------------------------------------------------
# Defect 2: agy standard tier adaptive sub-batching + timeout-split + safety
# ---------------------------------------------------------------------------


def test_defect2_agy_standard_25_episodes_subbatches_without_timeout_and_dedups(
    tmp_path: Path, monkeypatch
) -> None:
    """25 dense multi-turn episodes (~70 KB) on `agy` standard tier must adaptively sub-batch without timing out."""
    store = HubStore(tmp_path)
    try:
        seeded: list[dict[str, Any]] = []
        for idx in range(25):
            ep_id = f"ep_day25_{idx:02d}"
            first_row: dict[str, Any] | None = None
            for turn_i in range(6):
                r = _seed_episode(
                    store,
                    sid=f"day25-ep-{idx:02d}",
                    episode_id=ep_id,
                    seq=turn_i,
                    title=f"Architecture Session {idx:02d} Turn {turn_i}",
                    text=(
                        f"Session {idx:02d} turn {turn_i}: Confirmed durable engineering convention #{idx:02d} "
                        f"for module_{idx:02d} with bounded batching, deterministic deduplication, and strict L0 provenance. "
                        * 3
                    ),
                    project=f"proj-{idx:02d}",
                    age_minutes=30 + idx,
                )
                if first_row is None:
                    first_row = r
            assert first_row is not None
            seeded.append(first_row)

        assert len({r["episode_id"] for r in seeded}) == 25
        ep_to_ev = {r["episode_id"]: r["event"]["id"] for r in seeded}
        save_dream_config(
            tmp_path,
            {
                "enabled": True,
                "runner_mode": "agy",
                "model_tier": "standard",
                "timeout_seconds": 300,
                "max_episodes_per_run": 25,
            },
        )
        monkeypatch.setattr("context_hub.dream_runner._which_cli", lambda name: "/bin/agy" if name == "agy" else None)

        batch_ep_counts: list[int] = []
        batch_prompt_lens: list[int] = []

        def _fake_agy_standard(argv: list[str], **_kw: Any):
            prompt = argv[argv.index("-p") + 1]
            eps_in_prompt = re.findall(r"### Episode `(ep_[0-9A-Za-z_]+)`", prompt)
            batch_ep_counts.append(len(eps_in_prompt))
            batch_prompt_lens.append(len(prompt))

            # Reproduce the exact live Defect 2 failure: > 10 episodes in a single prompt times out at 300s!
            if len(eps_in_prompt) > 10:
                return (-1, "", "print timeout exceeded (300s)", True)

            out_episodes = [
                {
                    "episode_id": eid,
                    "title": f"摘要 {eid[-4:]}",
                    "summary": f"完成情景 {eid} 整理",
                    "overview": "Bounded sub-batch summary",
                    "project": "proj-00",
                    "evidence_ids": [ep_to_ev[eid]],
                }
                for eid in eps_in_prompt
            ]
            # Deliberately emit a duplicate memory across batch 1 (confirmed) & batch 2 (tentative)
            # to verify deterministic dedup + conservative tentative preservation (holds those 2 episodes).
            first_ev = ep_to_ev[eps_in_prompt[0]]
            batch_num = len(batch_ep_counts)
            memories = (
                [
                    {
                        "kind": "preference",
                        "confidence": "confirmed" if batch_num == 1 else "tentative",
                        "title": "Keep prompts bounded under sub-batch cap",
                        "body": "Always chunk large daily prompts into bounded sub-batches.",
                        "project": "proj-00",
                        "scope": "project",
                        "evidence_ids": [first_ev],
                    }
                ]
                if batch_num <= 2
                else []
            )
            # Emit a confirmed duplicate decision across batch 3 & batch 4 (distinct from held tentative evidence)
            decisions = (
                [
                    {
                        "project": "proj-00",
                        "topic": "bounded_daily_subbatching",
                        "statement": "Split large 25-episode daily runs into bounded sub-batches for standard CLI tiers.",
                        "evidence_ids": [first_ev],
                    }
                ]
                if batch_num in {3, 4}
                else []
            )
            payload = {
                "summary": f"Sub-batch {batch_num} distilled {len(eps_in_prompt)} episodes",
                "episodes": out_episodes,
                "decisions": decisions,
                "memories": memories,
                "delete_memory_ids": [],
                "retract_decision_ids": [],
            }
            return (
                0,
                json.dumps(
                    {
                        "response": json.dumps(payload, ensure_ascii=False),
                        "usage": {"input_tokens": 4000, "output_tokens": 350, "thinking_tokens": 120},
                    },
                    ensure_ascii=False,
                ),
                "",
                False,
            )

        monkeypatch.setattr("context_hub.dream_runner._run_subprocess_with_pgkill", _fake_agy_standard)
        res = run_daily_dream(store, trigger="manual", force=True)
        assert res["ok"] is True, res
        assert len(batch_ep_counts) >= 4
        assert sum(batch_ep_counts) == 25
        assert max(batch_ep_counts) <= 8
        assert max(batch_prompt_lens) < 55_000

        run_rec = res["run"]
        assert run_rec["episodes_scanned"] == 25
        # 23 non-tentative episodes graduate; 2 episodes cited by the conservative tentative memory stay pending review!
        assert run_rec["episodes_curated"] == 23
        assert res.get("pending_review") == 1
        assert "分批" in run_rec["plan_summary"]
        # Tokens accumulated across all sub-batches
        assert run_rec["input_tokens"] == 4000 * len(batch_ep_counts)
        assert run_rec["output_tokens"] == 350 * len(batch_ep_counts)
        assert run_rec["thinking_tokens"] == 120 * len(batch_ep_counts)

        # Duplicate decision across batch 3 & batch 4 merged into 1 decision with unioned evidence_ids
        decs = store.list_decisions(status="active", limit=20)
        matching_decs = [d for d in decs if d["topic"] == "bounded_daily_subbatching"]
        assert len(matching_decs) == 1
        assert len(matching_decs[0]["evidence_ids"]) == 2

        # Duplicate memory across batch 1 & batch 2 deduped to 1 row & kept tentative (conservative confidence!)
        with store._tx(False) as conn:
            mem_rows = conn.execute(
                "SELECT title, tags_json, needs_review FROM memories WHERE title = ?",
                ("Keep prompts bounded under sub-batch cap",),
            ).fetchall()
        assert len(mem_rows) == 1
        assert "tentative" in json.loads(mem_rows[0]["tags_json"])
    finally:
        store.close()


def test_defect2_linked_clipboard_submission_episodes_stay_in_same_subbatch() -> None:
    """Clipboard episodes and their linked submitted-turn episodes must stay in the same sub-batch."""
    episodes = [
        {
            "id": f"ep_{i:02d}",
            "project": f"p{i}",
            "primary_source": "clipboard" if i == 2 else "ai_chat",
            "t_start": "2026-12-17 10:00",
            "t_end": "2026-12-17 10:05",
            "outcome": "UNKNOWN",
            "samples": [
                {
                    "id": f"ev_{i:02d}",
                    "source": "clipboard" if i == 2 else "ai_chat",
                    "actor": "self",
                    "time": "2026-12-17 10:00",
                    "title": f"Turn {i}",
                    "snippet": "x" * 1200,
                    **(
                        {
                            "review_candidate": True,
                            "submitted_turn": {
                                "id": "ev_09",
                                "episode_id": "ep_09",
                                "snippet": "x" * 1200,
                                "same_text": True,
                            },
                        }
                        if i == 2
                        else {}
                    ),
                }
            ],
        }
        for i in range(12)
    ]
    batches = _partition_episodes_for_subbatches(episodes, plan=None, max_episodes=4, max_chars=5_000)
    assert len(batches) >= 3
    ep_to_batch = {ep["id"]: b_idx for b_idx, batch in enumerate(batches) for ep in batch}
    assert ep_to_batch["ep_02"] == ep_to_batch["ep_09"]


def test_defect2_reactive_timeout_split_and_concurrent_append_withdrawal_invariants(
    tmp_path: Path, monkeypatch
) -> None:
    """Tests reactive binary split on timeout + L10 live-append deferral + fail-closed withdrawal abort."""
    # Part A: Reactive timeout split (6 episodes start in 1 batch, time out, split into 3+3, succeed!)
    store_a = HubStore(tmp_path / "hub_split")
    try:
        rows_a = [
            _seed_episode(
                store_a,
                sid=f"split-{i}",
                episode_id=f"ep_split_{i}",
                title=f"Dense Session {i}",
                text=f"Dense session {i} architecture note with concrete decisions.",
                project=f"proj-s{i}",
                age_minutes=20 + i,
            )
            for i in range(6)
        ]
        ev_map_a = {r["episode_id"]: r["event"]["id"] for r in rows_a}
        save_dream_config(
            tmp_path / "hub_split",
            {"enabled": True, "runner_mode": "agy", "model_tier": "standard", "timeout_seconds": 300},
        )
        monkeypatch.setattr("context_hub.dream_runner._which_cli", lambda name: "/bin/agy" if name == "agy" else None)

        seen_sizes: list[int] = []
        appended_once = False

        def _fake_timeout_over_3(argv: list[str], **_kw: Any):
            nonlocal appended_once
            prompt = argv[argv.index("-p") + 1]
            eps = re.findall(r"### Episode `(ep_[0-9A-Za-z_]+)`", prompt)
            seen_sizes.append(len(eps))
            if len(eps) > 3:
                return (-1, "", "timed out", True)
            # Simulate a live valid shareable append to episode 0 during the first successful half!
            if not appended_once and rows_a[0]["episode_id"] in eps:
                appended_once = True
                later = _seed_episode(
                    store_a,
                    sid="split-0",
                    episode_id=rows_a[0]["episode_id"],
                    seq=99,
                    title="Live follow-up turn",
                    text="Additional turn appended while sub-batch was running.",
                    project="proj-s0",
                    age_minutes=1,
                )
                assert later["episode_id"] == rows_a[0]["episode_id"]
            payload = {
                "summary": "Half-batch succeeded",
                "episodes": [
                    {
                        "episode_id": eid,
                        "title": f"Done {eid[-4:]}",
                        "summary": "ok",
                        "evidence_ids": [ev_map_a[eid]],
                    }
                    for eid in eps
                ],
                "decisions": [],
                "memories": [],
            }
            return (
                0,
                json.dumps({"response": json.dumps(payload), "usage": {"input_tokens": 900, "output_tokens": 90}}),
                "",
                False,
            )

        monkeypatch.setattr("context_hub.dream_runner._run_subprocess_with_pgkill", _fake_timeout_over_3)
        res_a = run_daily_dream(store_a, trigger="manual", force=True)
        assert res_a["ok"] is True
        assert seen_sizes == [6, 3, 3]
        # L10 invariant: episode 0 was validly appended during sub-batching -> cleanly deferred; 5 others curated!
        assert res_a.get("episodes_deferred") == 1
        assert res_a["run"]["episodes_curated"] == 5
        assert store_a.get_episode(rows_a[0]["episode_id"])["status"] == "pending_curation"
    finally:
        store_a.close()

    # Part B: Withdrawal between sub-batch 1 and sub-batch 2 aborts BEFORE launching sub-batch 2
    store_b = HubStore(tmp_path / "hub_withdraw")
    try:
        rows_b: list[dict[str, Any]] = []
        for i in range(12):
            ep_id = f"ep_wd_{i:02d}"
            first_b: dict[str, Any] | None = None
            for t_i in range(9):
                r_b = _seed_episode(
                    store_b,
                    sid=f"wd-{i}",
                    episode_id=ep_id,
                    seq=t_i,
                    title=f"Withdraw Session {i} Turn {t_i}",
                    text=f"Session {i} turn {t_i} context payload " + ("detailed architecture log text " * 12),
                    project=f"proj-w{i}",
                    age_minutes=20 + i,
                )
                if first_b is None:
                    first_b = r_b
            assert first_b is not None
            rows_b.append(first_b)

        ev_map_b = {r["episode_id"]: r["event"]["id"] for r in rows_b}
        save_dream_config(
            tmp_path / "hub_withdraw",
            {"enabled": True, "runner_mode": "agy", "model_tier": "standard", "timeout_seconds": 300},
        )
        calls_b = 0
        eps_in_call_1: list[str] = []

        def _fake_withdraw_mid_run(argv: list[str], **_kw: Any):
            nonlocal calls_b
            calls_b += 1
            prompt = argv[argv.index("-p") + 1]
            eps = re.findall(r"### Episode `(ep_[0-9A-Za-z_]+)`", prompt)
            eps_in_call_1.extend(eps)
            # Withdraw privacy on an episode during sub-batch 1
            store_b.update_raw_privacy(rows_b[-1]["event"]["id"], "local_only")
            payload = {
                "summary": "Batch 1",
                "episodes": [
                    {"episode_id": eid, "title": "t", "summary": "s", "evidence_ids": [ev_map_b[eid]]}
                    for eid in eps
                ],
                "decisions": [],
                "memories": [],
            }
            return (0, json.dumps({"response": json.dumps(payload)}), "", False)

        monkeypatch.setattr("context_hub.dream_runner._run_subprocess_with_pgkill", _fake_withdraw_mid_run)
        res_b = run_daily_dream(store_b, trigger="manual", force=True)
        assert res_b["ok"] is False
        assert res_b["run"]["error_code"] == "stale_inventory"
        # Prove proactive sub-batching split the 12 dense episodes AND aborted BEFORE launching sub-batch 2!
        assert 0 < len(eps_in_call_1) < 12
        assert calls_b == 1
        assert store_b.get_episode(rows_b[0]["episode_id"])["status"] == "pending_curation"
    finally:
        store_b.close()
