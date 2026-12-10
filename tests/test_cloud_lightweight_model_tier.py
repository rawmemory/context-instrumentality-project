"""Tests for Cloud Lightweight Model Tier, Two-Stage AutoDream, Usage Telemetry & UI Controls."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from context_eval.workbench import _render_workbench_html, create_workbench_app
from context_hub.dream_runner import (
    _AGY_LIGHT_MEM_CACHE,
    DEFAULT_DREAM_CONFIG,
    HEADLESS_DREAM_SENTINEL,
    _build_cli_invocation,
    _discover_agy_lightweight_model,
    _extract_cli_usage,
    _run_cli_with_model_fallback,
    load_dream_config,
    resolve_cli_model_for_stage,
    run_daily_dream,
    save_dream_config,
)
from context_hub.knowledge_vault import _build_vault_cli_invocation
from context_hub.models import Privacy, Provenance, RawEventIn, now_ms
from context_hub.store import HubStore


def _seed_event(store: HubStore, *, sid: str, title: str, text: str, project: str = "demo-proj") -> dict:
    ts = now_ms() - 600_000
    ev = RawEventIn(
        source="ai_chat",
        connector="test-conn",
        t_start=ts,
        t_end=ts + 1000,
        actor="self",
        project=project,
        kind="chat_turn",
        title=title,
        content={"text": text},
        context={"session_id": sid},
        privacy=Privacy(tier="shareable"),
        provenance=Provenance(connector="test-conn", source_id=sid),
    )
    return store.ingest_event(ev)


def test_dream_config_model_tier_defaults_and_sanitization(tmp_path: Path) -> None:
    cfg = load_dream_config(tmp_path)
    assert DEFAULT_DREAM_CONFIG["model_tier"] == "lightweight"
    assert cfg["model_tier"] == "lightweight"

    saved = save_dream_config(
        tmp_path,
        {
            "model_tier": "tiered",
            "cli_lightweight_models": {
                "claude": "haiku; rm -rf /",
                "agy": "gemini-4-carbon-low",
            },
        },
    )
    assert saved["model_tier"] == "tiered"
    # Shell metacharacters must be stripped
    assert ";" not in saved["cli_lightweight_models"]["claude"]
    assert " " not in saved["cli_lightweight_models"]["claude"]
    assert saved["cli_lightweight_models"]["agy"] == "gemini-4-carbon-low"

    # Invalid model_tier falls back safely to lightweight
    saved2 = save_dream_config(tmp_path, {"model_tier": "nonexistent-tier"})
    assert saved2["model_tier"] == "lightweight"


def test_resolve_cli_model_and_agy_discovery_scoring(tmp_path: Path, monkeypatch) -> None:
    _AGY_LIGHT_MEM_CACHE.clear()
    fake_models_output = (
        "Fetching available models...\n"
        "gemini-4-neon-high\tGemini 4 Neon (High)\n"
        "gemini-4-carbon-low\tGemini 4 Carbon (Low)\n"
        "gemini-4-hydrogen-low\tGemini 4 Hydrogen (Low)\n"
        "gemini-pro-orchestrator-neon\tOrchestrator (Neon)\n"
        "claude-opus-5-5-high\tClaude Opus 5.5 (High)\n"
    )
    monkeypatch.setattr(
        "context_hub.dream_runner.subprocess.run",
        lambda *_a, **_kw: SimpleNamespace(returncode=0, stdout=fake_models_output, stderr=""),
    )

    best = _discover_agy_lightweight_model("/fake/bin/agy", data_dir=tmp_path, allow_probe=True)
    assert best == "gemini-4-carbon-low"
    assert (tmp_path / "agy_light_model_cache.json").is_file()

    # Stage routing across lightweight / tiered / standard
    cfg_light = {**DEFAULT_DREAM_CONFIG, "model_tier": "lightweight"}
    assert resolve_cli_model_for_stage("claude", stage="single", config=cfg_light) == ("haiku", None)
    assert resolve_cli_model_for_stage("gemini", stage="single", config=cfg_light) == ("gemini-2.5-flash", None)
    assert resolve_cli_model_for_stage("codex", stage="single", config=cfg_light) == ("gpt-5.4-mini", None)
    assert resolve_cli_model_for_stage(
        "agy", stage="single", config=cfg_light, executable="/fake/bin/agy", data_dir=tmp_path
    ) == ("gemini-4-carbon-low", "low")

    cfg_tiered = {**DEFAULT_DREAM_CONFIG, "model_tier": "tiered"}
    assert resolve_cli_model_for_stage("claude", stage="stage1", config=cfg_tiered) == ("haiku", None)
    assert resolve_cli_model_for_stage("claude", stage="cards", config=cfg_tiered) == ("haiku", None)
    assert resolve_cli_model_for_stage("claude", stage="stage2", config=cfg_tiered) == (None, None)

    cfg_std = {**DEFAULT_DREAM_CONFIG, "model_tier": "standard"}
    assert resolve_cli_model_for_stage("claude", stage="single", config=cfg_std) == (None, None)
    assert resolve_cli_model_for_stage(
        "agy", stage="stage1", config=cfg_std, executable="/fake/bin/agy", data_dir=tmp_path
    ) == (None, None)


def test_cli_invocation_flags_usage_extraction_and_model_fallback(tmp_path: Path, monkeypatch) -> None:
    mcp_p = tmp_path / "mcp.json"
    argv_c, _ = _build_cli_invocation(
        "claude", executable="/bin/claude", prompt_text="hi", mcp_config_path=mcp_p, timeout_seconds=60, model="haiku"
    )
    assert "--model" in argv_c and argv_c[argv_c.index("--model") + 1] == "haiku"

    argv_x, _ = _build_cli_invocation(
        "codex", executable="/bin/codex", prompt_text="hi", mcp_config_path=mcp_p, timeout_seconds=60, model="gpt-5.4-mini"
    )
    assert "-m" in argv_x and argv_x[argv_x.index("-m") + 1] == "gpt-5.4-mini" and argv_x[-1] == "-"

    argv_g, _ = _build_cli_invocation(
        "gemini", executable="/bin/gemini", prompt_text="hi", mcp_config_path=mcp_p, timeout_seconds=60, model="gemini-2.5-flash"
    )
    assert "-m" in argv_g and argv_g[argv_g.index("-m") + 1] == "gemini-2.5-flash"

    argv_a, _ = _build_cli_invocation(
        "agy", executable="/bin/agy", prompt_text="hi", mcp_config_path=mcp_p, timeout_seconds=60, model="gemini-4-carbon-low", effort="low"
    )
    assert "--model" in argv_a and argv_a[argv_a.index("--model") + 1] == "gemini-4-carbon-low"
    assert "--effort" in argv_a and argv_a[argv_a.index("--effort") + 1] == "low"

    v_argv, _ = _build_vault_cli_invocation(
        "agy", executable="/bin/agy", prompt_text="hi", read_only=True, timeout_seconds=60, model="gemini-4-carbon-low", effort="low"
    )
    assert "--model" in v_argv and "--effort" in v_argv

    # Usage parsing from agy envelope
    agy_out = json.dumps({
        "status": "SUCCESS",
        "response": '{"ok": true}',
        "usage": {"input_tokens": 1200, "output_tokens": 80, "thinking_tokens": 0},
    })
    assert _extract_cli_usage("agy", agy_out) == {"input_tokens": 1200, "output_tokens": 80, "thinking_tokens": 0}

    # Fallback retry when CLI rejects model alias
    seen_argvs: list[list[str]] = []

    def _fake_subproc(argv, **_kw):
        seen_argvs.append(list(argv))
        if "--model" in argv:
            return (1, "", "Error: unknown model 'bad-alias'", False)
        return (0, agy_out, "", False)

    monkeypatch.setattr("context_hub.dream_runner._run_subprocess_with_pgkill", _fake_subproc)
    rc, _out, _err, timed_out, used_label, usage = _run_cli_with_model_fallback(
        "agy",
        executable="/bin/agy",
        prompt_text="hello",
        mcp_config_path=mcp_p,
        timeout_seconds=60,
        run_dir=tmp_path,
        env={},
        model="bad-alias",
        effort="low",
    )
    assert rc == 0 and not timed_out
    assert len(seen_argvs) == 2
    assert "--model" in seen_argvs[0]
    assert "--model" not in seen_argvs[1]
    assert used_label == "default"
    assert usage["input_tokens"] == 1200


def test_tiered_autodream_two_stage_and_stage1_short_circuit(tmp_path: Path, monkeypatch) -> None:
    store = HubStore(tmp_path)
    try:
        r1 = _seed_event(
            store,
            sid="tiered-ev-1",
            title="Cloud Lightweight Tier Decision",
            text="We decided to use cloud lightweight models for 85% of context prescreening and keep strong models only for final curation. " * 12,
        )
        ev_id = r1["event"]["id"]
        ep_id = r1["episode_id"]

        save_dream_config(
            tmp_path,
            {
                "enabled": True,
                "runner_mode": "agy",
                "model_tier": "tiered",
                "cli_lightweight_models": {"agy": "gemini-4-carbon-low"},
            },
        )
        monkeypatch.setattr("context_hub.dream_runner._which_cli", lambda name: "/bin/agy" if name == "agy" else None)

        calls: list[dict] = []

        def _fake_run_two_stage(argv, **_kw):
            prompt = argv[argv.index("-p") + 1]
            has_model = "--model" in argv
            mdl = argv[argv.index("--model") + 1] if has_model else ""
            calls.append({"model": mdl, "prompt_len": len(prompt)})
            if has_model:
                # Stage 1: lightweight prescreen & compression
                s1 = {
                    "episodes": [
                        {
                            "episode_id": ep_id,
                            "title": "云端轻量档分层方案拍板",
                            "summary": "决定用云端轻量模型处理初筛压缩，主力模型负责终审。",
                            "overview": "分层模型策略",
                            "project": "demo-proj",
                            "signal_score": 5,
                            "key_evidence_ids": [ev_id],
                            "candidate_notes": ["采用云端轻量档承担初筛压缩以节省额度"],
                        }
                    ]
                }
                env_out = json.dumps({
                    "response": json.dumps(s1, ensure_ascii=False),
                    "usage": {"input_tokens": 900, "output_tokens": 110, "thinking_tokens": 0},
                })
                return (0, env_out, "", False)
            # Stage 2: strong model final synthesis on compressed digest
            s2 = {
                "summary": "完成双层整理并沉淀 1 条决策",
                "episodes": [
                    {
                        "episode_id": ep_id,
                        "title": "云端轻量档分层方案拍板",
                        "summary": "确定以云端轻量档处理上下文初筛。",
                        "overview": "云端轻量档策略",
                        "project": "demo-proj",
                        "evidence_ids": [ev_id],
                    }
                ],
                "decisions": [
                    {
                        "project": "demo-proj",
                        "topic": "context_lightweight_tier",
                        "statement": "Context 初筛与整理优先使用云端轻量档以节省主力额度",
                        "evidence_ids": [ev_id],
                    }
                ],
                "memories": [],
                "delete_memory_ids": [],
                "retract_decision_ids": [],
            }
            env_out = json.dumps({
                "response": json.dumps(s2, ensure_ascii=False),
                "usage": {"input_tokens": 350, "output_tokens": 140, "thinking_tokens": 20},
            })
            return (0, env_out, "", False)

        monkeypatch.setattr("context_hub.dream_runner._run_subprocess_with_pgkill", _fake_run_two_stage)
        res = run_daily_dream(store, trigger="manual", force=True)
        assert res["ok"] is True
        assert len(calls) == 2
        assert calls[0]["model"] == "gemini-4-carbon-low"
        assert calls[1]["model"] == ""  # Stage 2 uses strong/default model
        run_rec = res["run"]
        assert run_rec["model_tier"] == "tiered"
        assert "gemini-4-carbon-low" in run_rec["model_used"]
        assert run_rec["input_tokens"] == 1250
        assert run_rec["output_tokens"] == 250
        assert run_rec["thinking_tokens"] == 20
        assert run_rec["decisions_added"] >= 1

        # Now seed a routine non-trivial episode (passes deterministic triage, but Stage 1 scores signal_score=1)
        # and confirm Stage 1 short-circuits with ZERO Stage-2 strong-model calls!
        r2 = _seed_event(
            store,
            sid="tiered-ev-low-2",
            title="Routine build log check",
            text="Checked the morning build status dashboard, verified all preview deployments finished normally, and reviewed routine CI logs with no new action items or changes.",
            project="other-proj",
        )
        ep2 = r2["episode_id"]
        ev2 = r2["event"]["id"]
        sc_calls: list[str] = []

        def _fake_short_circuit(argv, **_kw):
            mdl = argv[argv.index("--model") + 1] if "--model" in argv else "default"
            sc_calls.append(mdl)
            s1 = {
                "episodes": [
                    {
                        "episode_id": ep2,
                        "title": "常规状态确认",
                        "summary": "无新增长期结论。",
                        "overview": "常规检查",
                        "project": "other-proj",
                        "signal_score": 1,
                        "key_evidence_ids": [ev2],
                        "candidate_notes": [],
                    }
                ]
            }
            return (
                0,
                json.dumps({
                    "response": json.dumps(s1, ensure_ascii=False),
                    "usage": {"input_tokens": 420, "output_tokens": 60, "thinking_tokens": 0},
                }),
                "",
                False,
            )

        monkeypatch.setattr("context_hub.dream_runner._run_subprocess_with_pgkill", _fake_short_circuit)
        res2 = run_daily_dream(store, trigger="manual", force=True)
        assert res2["ok"] is True
        assert sc_calls == ["gemini-4-carbon-low"]  # Stage 2 skipped completely!
        assert "stage1-only" in res2["run"]["model_used"]
        assert res2["run"]["input_tokens"] == 420
    finally:
        store.close()


def test_legacy_dream_runs_table_migrates_telemetry_columns(tmp_path: Path) -> None:
    db_path = tmp_path / "hub.sqlite3"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE dream_runs (
            id TEXT PRIMARY KEY,
            run_key TEXT NOT NULL,
            trigger TEXT NOT NULL DEFAULT 'manual',
            runner_kind TEXT NOT NULL DEFAULT 'manual',
            status TEXT NOT NULL DEFAULT 'running',
            window_start_ms INTEGER,
            window_end_ms INTEGER,
            episodes_scanned INTEGER NOT NULL DEFAULT 0,
            episodes_triaged_noise INTEGER NOT NULL DEFAULT 0,
            episodes_curated INTEGER NOT NULL DEFAULT 0,
            memories_added INTEGER NOT NULL DEFAULT 0,
            decisions_added INTEGER NOT NULL DEFAULT 0,
            diffs_created INTEGER NOT NULL DEFAULT 0,
            annotations_consumed INTEGER NOT NULL DEFAULT 0,
            brief_path TEXT NOT NULL DEFAULT '',
            log_path TEXT NOT NULL DEFAULT '',
            summary TEXT NOT NULL DEFAULT '',
            error_code TEXT NOT NULL DEFAULT '',
            error_message TEXT NOT NULL DEFAULT '',
            started_at INTEGER NOT NULL,
            finished_at INTEGER
        )
        """
    )
    conn.commit()
    conn.close()

    store = HubStore(tmp_path)
    try:
        with store._tx(False) as rconn:
            cols = {r[1] for r in rconn.execute("PRAGMA table_info(dream_runs)").fetchall()}
        assert {"model_tier", "model_used", "input_tokens", "output_tokens", "thinking_tokens"} <= cols
    finally:
        store.close()


def test_workbench_dream_config_api_and_jsdom_model_tier_ui(tmp_path: Path) -> None:
    app = create_workbench_app(tmp_path)
    client = TestClient(app)

    g1 = client.get("/api/v1/dream/config")
    assert g1.status_code == 200
    assert g1.json()["config"]["model_tier"] == "lightweight"

    p1 = client.post("/api/v1/dream/config", json={"model_tier": "tiered"})
    assert p1.status_code == 200
    assert p1.json()["config"]["model_tier"] == "tiered"

    # JSDOM verification of Today dream settings drawer & preset filler (zero inline handlers)
    repo_root = Path(__file__).resolve().parents[1]
    jsdom_dir = repo_root / "packages" / "browser-extension" / "node_modules"
    if not (jsdom_dir / "jsdom").is_dir():
        return
    html = _render_workbench_html()
    html_path = tmp_path / "wb.html"
    html_path.write_text(html, encoding="utf-8")
    script = r"""
const fs = require('fs');
const { JSDOM } = require('jsdom');
const html = fs.readFileSync(process.argv[1], 'utf8');
const dom = new JSDOM(html, { url: 'http://127.0.0.1:8765/#today', runScripts: 'dangerously', pretendToBeVisual: true });
const w = dom.window;
const errs = [];
w.addEventListener('error', (e) => errs.push(String(e.message || e)));
w.fetch = async (url) => ({
  ok: true, status: 200,
  json: async () => ({}),
  text: async () => '{}',
});
setTimeout(() => {
  w.DREAM_CTRL_STATE.showSettings = true;
  w.DREAM_CTRL_STATE.data = {
    config: { enabled: true, runner_mode: 'openai_compat', model_tier: 'lightweight', schedule_hour: 23, schedule_minute: 30, auto_triage_noise: true, openai_compat: {} },
    runners: { active_runner: 'agy', recommended_runner: 'agy', has_automated_runner: true, runners: [{ kind: 'agy', label: 'Antigravity CLI', ready: true, lightweight_model: 'gemini-4-carbon-low' }] },
    scheduler: { schedule_label: '23:30', launchagent_installed: true },
  };
  w.DREAM_CTRL_STATE.runs = [{
    started_at: Date.now() - 60000, status: 'succeeded', runner_kind: 'agy',
    memories_added: 2, decisions_added: 1, model_tier: 'lightweight',
    model_used: 'gemini-4-carbon-low', input_tokens: 4200, output_tokens: 300,
  }];
  const host = w.document.getElementById('dream-status-host') || (() => {
    const d = w.document.createElement('div'); d.id = 'dream-status-host'; w.document.body.appendChild(d); return d;
  })();
  w.renderDreamStatusSlot();
  const sel = w.document.getElementById('dc_model_tier');
  const presetBtn = host.querySelector('[data-dc-preset="gemini-flash"]');
  if (presetBtn) presetBtn.click();
  const urlVal = (w.document.getElementById('dc_oai_url') || {}).value || '';
  const mdlVal = (w.document.getElementById('dc_oai_model') || {}).value || '';
  const envVal = (w.document.getElementById('dc_oai_env') || {}).value || '';
  console.log(JSON.stringify({
    errs,
    tierVal: sel ? sel.value : null,
    text: host.textContent,
    urlVal, mdlVal, envVal,
  }));
  process.exit(0);
}, 120);
"""
    env = {**os.environ, "NODE_PATH": str(jsdom_dir)}
    proc = subprocess.run(["node", "-e", script, str(html_path)], capture_output=True, text=True, env=env, timeout=30.0)
    assert proc.returncode == 0, f"JSDOM failed:\n{proc.stdout}\n{proc.stderr}"
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["errs"] == []
    assert out["tierVal"] == "lightweight"
    assert "模型档位与省流策略" in out["text"]
    assert "gemini-4-carbon-low" in out["text"]
    assert "4.5k 词元" in out["text"]
    assert out["urlVal"] == "https://generativelanguage.googleapis.com/v1beta/openai"
    assert out["mdlVal"] == "gemini-2.5-flash"
    assert out["envVal"] == "GEMINI_API_KEY"
    # Ensure no `HEADLESS_DREAM_SENTINEL` leaked
    assert HEADLESS_DREAM_SENTINEL not in out["text"]
