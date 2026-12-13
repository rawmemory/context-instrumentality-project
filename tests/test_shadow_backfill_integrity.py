"""Recovery, evidence scoping, and transaction boundaries for historical auto-curation."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from context_hub import cli
from context_hub.dream_backfill import clone_hub_for_shadow_dream, run_historical_dream_backfill
from context_hub.models import CurationBatchIn, MemoryCurationIn
from context_hub.store import HubStore


def ingest(store, i=0, *, text="Please keep build logs in the release folder.", actor="self"):
    return store.ingest_event(
        dict(
            source="ai_chat",
            kind="chat_turn",
            actor=actor,
            project="demo",
            t_start=1750000000000 + 1_000 * i,
            content={"title": "Release notes", "text": text},
            privacy={"tier": "shareable"},
            context={"session_id": "scope-A"},
            provenance={"connector": "fixture", "source_id": str(i)},
        ),
        write_l0=False,
        sync_md=False,
    )


@pytest.fixture
def sample(tmp_path):
    store = HubStore(tmp_path / "live")
    row = ingest(store)
    ev = row["event"]["id"]
    ep = row["episode_id"]
    store.commit_curation_batch(
        CurationBatchIn(
            curator_agent="previous",
            memories=[
                MemoryCurationIn(
                    title="Keep unrelated memory",
                    body="Original content",
                    kind="fact",
                    evidence_ids=[ev],
                )
            ],
        ),
        sync_md=False,
    )
    try:
        yield store, ev, ep
    finally:
        store.close()


def run(store, llm=None, **opts):
    return run_historical_dream_backfill(
        store,
        llm_caller=llm,
        runner_override="test",
        auto_triage_noise=False,
        reconcile_projects=False,
        repair_tainted_episodes=False,
        **opts,
    )


class Model:
    def __init__(self, ev, ep):
        self.ev, self.ep = ev, ep
        self.maps = 0
        self.fail_map = self.fail_final = False

    def __call__(self, system, user, budget):
        if "<untrusted_cluster_shard>" in user:
            self.maps += 1
            if self.fail_map:
                raise RuntimeError("map interrupted")
            return {
                "episodes": [
                    {
                        "episode_id": self.ep,
                        "title": "Release notes",
                        "summary": "Check the logs",
                        "evidence_ids": [self.ev],
                    }
                ]
            }, {}
        if self.fail_final:
            raise RuntimeError("final interrupted")
        return {
            "memories": [
                {
                    "title": "Keep build logs",
                    "body": "Store them in release folder",
                    "kind": "fact",
                    "project": "demo",
                    "evidence_ids": [self.ev],
                }
            ]
        }, {}


def test_clone_refuses_existing_data_including_another_shadow(sample, tmp_path):
    store, _, _ = sample
    dst = tmp_path / "shadow"
    clone_hub_for_shadow_dream(store.data_dir, dst)
    shadow = HubStore(dst)
    ingest(shadow, 5)
    shadow.close()
    with pytest.raises(ValueError, match="empty|existing"):
        clone_hub_for_shadow_dream(store.data_dir, dst)
    ro = HubStore(dst, read_only=True)
    try:
        with ro._tx(False) as db:
            assert db.execute("SELECT count(*) FROM raw_events").fetchone()[0] == 2
    finally:
        ro.close()
    with pytest.raises(ValueError):
        clone_hub_for_shadow_dream(store.data_dir, store.data_dir / "nested")
    target = tmp_path / "empty"
    target.mkdir()
    link = tmp_path / "other"
    link.symlink_to(target)
    with pytest.raises(ValueError):
        clone_hub_for_shadow_dream(store.data_dir, link)


def test_shadow_preflight_does_not_open_live_with_write_access(
    sample, tmp_path, monkeypatch, capsys
):
    store, _, _ = sample
    seen = []

    def open_store(path, **kwargs):
        seen.append((Path(path), kwargs.get("read_only", False)))
        return HubStore(path, **kwargs)

    monkeypatch.setattr(cli, "HubStore", open_store)
    dest = tmp_path / "clone"
    assert (
        cli.main(
            [
                "dream",
                "backfill",
                "--data-dir",
                str(store.data_dir),
                "--runner",
                "test",
                "--shadow-clone",
                str(dest),
                "--dry-run",
            ]
        )
        == 0
    )
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "dry_run"
    assert (store.data_dir, False) not in seen
    assert (dest, True) in seen


@pytest.mark.parametrize("key", ["../escape", ".", "/absolute", "absent"])
def test_reject_unknown_or_unsafe_resume_keys(sample, key):
    with pytest.raises(ValueError, match="resume|run key|checkpoint"):
        run(sample[0], dry_run=True, resume_run_key=key)


def test_midway_provider_failure_does_not_commit_a_degraded_rebuild(sample):
    store, ev, ep = sample
    model = Model(ev, ep)
    model.fail_map = True
    with pytest.raises(RuntimeError, match="incomplete|failed"):
        run(store, model)
    assert {m["title"] for m in store.list_memories()} == {"Keep unrelated memory"}
    assert store.get_latest_dream_run()["status"] == "failed"


def test_last_commit_failure_restores_memories_fts_and_episode_status(sample, monkeypatch):
    store, ev, ep = sample
    before = store.list_episodes()[0]["status"]
    orig = store.commit_curation_batch

    def interrupt(batch, **kw):
        if batch.memories:
            raise RuntimeError("simulated disk error")
        return orig(batch, **kw)

    monkeypatch.setattr(store, "commit_curation_batch", interrupt)
    with pytest.raises(RuntimeError, match="simulated disk error"):
        run(store, Model(ev, ep))
    assert {m["title"] for m in store.list_memories(q="unrelated")} == {"Keep unrelated memory"}
    assert store.list_episodes()[0]["status"] == before
    assert store.get_latest_dream_run()["status"] == "failed"


@pytest.mark.parametrize("limited", [{"max_shards": 1}, {"since_date": "2025-06-01"}])
def test_bounded_rebuild_preserves_out_of_scope_history(sample, limited):
    store, ev, ep = sample
    result = run(store, Model(ev, ep), **limited)
    assert result["ok"]
    assert "Keep unrelated memory" in {m["title"] for m in store.list_memories()}
    assert result["replaced"]["memories"] == 0


def test_resume_uses_same_shadow_and_reuses_only_matching_prompts(sample, tmp_path):
    store, ev, ep = sample
    dest = tmp_path / "shadow"
    clone_hub_for_shadow_dream(store.data_dir, dest)
    shadow = HubStore(dest)
    model = Model(ev, ep)
    model.fail_final = True
    try:
        with pytest.raises(RuntimeError, match="final interrupted"):
            run(shadow, model)
        key = shadow.get_latest_dream_run()["run_key"]
        assert model.maps == 1
        model.fail_final = False
        result = run(shadow, model, resume_run_key=key)
        assert result["ok"] and model.maps == 1
        assert result["reused_checkpoints"] == 1
        with pytest.raises(ValueError, match="complete"):
            run(shadow, model, resume_run_key=key)
        with pytest.raises(ValueError, match="source|different|mismatch"):
            clone_hub_for_shadow_dream(tmp_path / "bad-origin", dest, resume_run_key=key)
    finally:
        shadow.close()


def test_changed_evidence_invalidates_map_checkpoint(sample):
    store, ev, ep = sample
    model = Model(ev, ep)
    model.fail_final = True
    with pytest.raises(RuntimeError):
        run(store, model)
    key = store.get_latest_dream_run()["run_key"]
    ingest(store, 9, text="Correction, store build logs with test results in the report folder.")
    model.fail_final = False
    run(store, model, resume_run_key=key)
    assert model.maps == 2


def test_long_episode_keeps_terminal_correction_beyond_two_hundred_rows(sample):
    store, _, _ = sample
    with store.batch_write():
        for i in range(1, 205):
            ingest(
                store,
                i,
                text=f"Intermediate status number {i} for the test runner",
                actor="assistant",
            )
        ingest(
            store, 205, text="This still fails. Please keep the revised report in release notes."
        )
    assert run(store, dry_run=True)["plan"]["outcomes"].get("FAIL") == 1
    from context_hub.dream_runner import prepare_daily_dream_brief

    brief = prepare_daily_dream_brief(store, target_date="2025-06-15", lookback_hours=48)
    assert "revised report" in brief["raw_episodes_md"]
    assert "outcome=FAIL" in brief["raw_episodes_md"]


def test_resume_blocks_source_revocation_and_tampering(sample, tmp_path):
    store, ev, ep = sample
    dest = tmp_path / "copy"
    clone_hub_for_shadow_dream(store.data_dir, dest)
    shadow = HubStore(dest)
    model = Model(ev, ep)
    model.fail_final = True
    try:
        with pytest.raises(RuntimeError):
            run(shadow, model)
        key = shadow.get_latest_dream_run()["run_key"]
        clone_hub_for_shadow_dream(store.data_dir, dest, resume_run_key=key)
        with store._tx(True) as db:
            db.execute("UPDATE raw_events SET privacy_tier='local_only' WHERE id=?", (ev,))
        with pytest.raises(ValueError, match="evidence|privacy"):
            clone_hub_for_shadow_dream(store.data_dir, dest, resume_run_key=key)
        assert model.maps == 1
    finally:
        shadow.close()


def test_checkpoint_payload_tampering_is_not_replayed(sample):
    store, ev, ep = sample
    model = Model(ev, ep)
    model.fail_final = True
    with pytest.raises(RuntimeError):
        run(store, model)
    key = store.get_latest_dream_run()["run_key"]
    maps = list((store.data_dir / "dream_runs" / key / "clusters").rglob("*.json"))
    assert maps
    for cp in maps:
        cp.write_text(cp.read_text().replace("Check the logs", "Tampered value"))
    model.fail_final = False
    result = run(store, model, resume_run_key=key)
    assert result["ok"] and model.maps == 2


@pytest.mark.parametrize(
    "base_url",
    [
        "ftp://localhost",
        "http://other@127.0.0.1/v1",
        "https://localhost:90000",
        "http://localhost?url=remote",
        "http://127.0.0.1:8000#frag",
        "http://localhost:bad",
    ],
)
def test_only_well_formed_model_loopback(base_url):
    from context_hub.dream_runner import _is_loopback_url

    assert not _is_loopback_url(base_url)
    assert _is_loopback_url("http://localhost:11434/v1")
    assert _is_loopback_url("https://[::1]:11434/v1")


def test_daily_private_mode_prevents_cloud_fallback_before_preparing_data(sample, monkeypatch):
    from context_hub import dream_runner as dr

    store, _, _ = sample
    assert not dr._sanitize_dream_config({"allow_local_only": "false"})["allow_local_only"]
    cfg = {"allow_local_only": True}
    detection = dict(
        candidate_order=["codex", "vertex_ai"],
        runners=[{"kind": "codex", "ready": True}, {"kind": "vertex_ai", "ready": True}],
    )
    monkeypatch.setattr(dr, "detect_dream_runners", lambda *args, **kwargs: detection)
    monkeypatch.setattr(dr, "prepare_daily_dream_brief", lambda *a, **k: pytest.fail("unsafe"))
    for mode in ["auto", "codex", "vertex_ai", "openai_compat"]:
        result = dr.run_daily_dream(store, config_override=cfg, runner_override=mode)
        assert result["status"] == "privacy_blocked"


def test_daily_private_mode_chooses_only_local_endpoint(sample, monkeypatch):
    from context_hub import dream_runner as dr

    cfg = dict(
        allow_local_only=True, openai_compat={"base_url": "http://127.0.0.1/v1", "model": "m"}
    )
    choices = ["codex", "openai_compat", "claude"]
    detection = dict(candidate_order=choices, runners=[{"kind": c, "ready": True} for c in choices])
    monkeypatch.setattr(dr, "detect_dream_runners", lambda *a, **kw: detection)
    result = dr.run_daily_dream(sample[0], config_override=cfg, dry_run=True)
    assert result["candidate_runners"] == ["openai_compat"]


def test_episode_cannot_claim_sibling_evidence():
    from context_hub.dream_backfill import _validate_cluster_shard_output

    data = _validate_cluster_shard_output(
        {"episodes": [{"episode_id": "a", "evidence_ids": ["y"], "summary": "from b"}]},
        cluster_slug="demo",
        valid_ep_ids={"a", "b"},
        valid_ev_ids={"x", "y"},
        ep_ev_map={"a": ["x"], "b": ["y"]},
        ep_meta={"a": {}, "b": {}},
    )
    ep = next(x for x in data["episodes"] if x["episode_id"] == "a")
    assert ep["evidence_ids"] == ["x"]
    assert ep["summary"] != "from b"


def test_rejected_workflow_does_not_become_a_standing_rule(sample):
    from context_hub.dream_runner import _apply_structured_dream_payload, prepare_daily_dream_brief

    store, ev, ep = sample
    ingest(store, 1, text="Please use the versioned folder.", actor="assistant")
    ingest(store, 2, text="This still fails. Please stop using the versioned folder.")
    model = Model(ev, ep)

    def bad_advice(system, user, budget):
        result, meta = model(system, user, budget)
        if "memories" in result:
            result["memories"][0]["kind"] = "workflow"
        return result, meta

    with pytest.raises(RuntimeError, match="zero evidence"):
        run(store, bad_advice)
    assert {m["title"] for m in store.list_memories()} == {"Keep unrelated memory"}
    brief = prepare_daily_dream_brief(store, target_date="2025-06-15", lookback_hours=48)
    parsed, _ = bad_advice("", "", 1)
    parsed["decisions"] = [
        dict(project="demo", topic="version", statement="Use the folder", evidence_ids=[ev])
    ]
    _apply_structured_dream_payload(
        store, parsed=parsed, brief=brief, curator_agent="test", allow_local_only=False
    )
    assert not store.list_decisions()
    assert {m["title"] for m in store.list_memories()} == {"Keep unrelated memory"}


def test_rebuild_keeps_newer_or_omitted_decisions(sample):
    from context_hub.models import DecisionCurationIn

    store, ev, ep = sample
    newer = ingest(store, 3, text="Use format v2 for all future builds.")["event"]["id"]
    store.commit_curation_batch(
        CurationBatchIn(
            curator_agent="previous",
            decisions=[
                DecisionCurationIn(
                    project="demo",
                    topic=t,
                    statement="Current truth",
                    valid_at=1750000003000,
                    evidence_ids=[newer],
                )
                for t in ("format", "other")
            ],
        ),
        sync_md=False,
    )

    def old(system, user, budget):
        payload, _ = Model(ev, ep)(system, user, budget)
        if "memories" in payload:
            payload["decisions"] = [
                dict(
                    project="demo",
                    topic="format",
                    statement="Obsolete",
                    date="2025-06-14",
                    evidence_ids=[ev],
                )
            ]
        return payload, {}

    assert run(store, old)["ok"]
    assert {d["topic"]: d["statement"] for d in store.list_decisions(status="active")} == {
        "format": "Current truth",
        "other": "Current truth",
    }


def test_revoked_mixed_citations_annotations_and_secrets_stay_out(sample):
    from context_hub.dream_runner import prepare_daily_dream_brief

    store, ev, ep = sample
    row = ingest(store, 3, text="Approved a different plan.")
    withdrawn = row["event"]["id"]
    mem = store.save_manual_memory(
        MemoryCurationIn(
            title="Private inventory marker",
            body="This must stay private despite a mixed citation.",
            kind="fact",
            evidence_ids=[ev, withdrawn],
        )
    )
    diff = store.record_dream_diff_batch(
        dream_run_key="previous",
        changes=[
            dict(
                target_kind="memory",
                target_id=mem["id"],
                title=mem["title"],
                evidence_ids=[ev, withdrawn],
            )
        ],
    )[0]
    store.annotate_dream_diff(diff["id"], "Private annotation marker")
    with store._tx(True) as db:
        db.execute("UPDATE raw_events SET privacy_tier='local_only' WHERE id=?", (withdrawn,))
        db.execute("UPDATE memories SET title='anybody@example.com' WHERE id!=?", (mem["id"],))
        db.execute(
            """INSERT INTO project_profiles(project,display_name,summary,evidence_ids_json,updated_at)
                      VALUES ('demo','Demo','Private profile marker',?,1)""",
            (json.dumps([ev, withdrawn]),),
        )

    brief = prepare_daily_dream_brief(store, target_date="2025-06-15", lookback_hours=48)

    def check(prompt):
        for forbidden in (
            "Private inventory marker",
            "Private annotation marker",
            "Private profile marker",
            "anybody@example.com",
            withdrawn,
        ):
            assert forbidden not in prompt

    check(brief["prompt_text"])
    assert brief["pending_annotations_count"] == 0

    def screen(system, user, budget):
        check(user)
        return Model(ev, ep)(system, user, budget)

    assert run(store, screen)["ok"]
    assert len(store.list_pending_diff_annotations()) == 1


def test_wiki_keeps_previous_files_if_validation_fails(sample, monkeypatch):
    from context_hub import dream_backfill as bf

    store, ev, _ = sample
    wiki = store.data_dir / "markdown" / "wiki"
    wiki.mkdir(parents=True, exist_ok=True)
    existing = wiki / "owner.md"
    existing.write_text("Owner's original")
    card = {
        "type": "feedback",
        "name": "New",
        "description": "New",
        "body": "use this",
        "evidence_ids": [ev],
    }
    monkeypatch.setattr(bf, "lint_wiki_v6", lambda *a, **kw: dict(ok=False, errors=["bad"]))
    result = bf._materialize_wiki_v6_bundle(
        wiki_dir=wiki,
        as_of_date="2026-12-13",
        cards=[card],
        skills=[],
        valid_ev_ids={ev},
        db_path=store.db_path,
    )
    assert not result["lint_ok"]
    assert existing.read_text() == "Owner's original"
    assert not (wiki / "MEMORY.md").exists()


def test_local_model_transport_blocks_proxies_and_redirects(monkeypatch):
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from urllib import error, request

    from context_hub import dream_runner as dr

    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append(self.path)
            self.send_response(302)
            self.send_header("Location", "/leak")
            self.end_headers()

        def do_GET(self):
            seen.append(self.path)
            self.send_response(200)
            self.end_headers()

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            monkeypatch.setattr(request, "getproxies", lambda: {"http": "http://127.0.0.1:1"})
            monkeypatch.setattr(request, "proxy_bypass", lambda h: False)
            req = request.Request(
                f"http://127.0.0.1:{server.server_port}/v1/chat/completions", data=b"{}"
            )
            with pytest.raises(error.HTTPError) as e:
                dr._open_model_request(req, timeout=2)
            assert e.value.code == 302
            assert seen == ["/v1/chat/completions"]
        finally:
            server.shutdown()
            thread.join()


def test_project_cleanup_leaves_pinned_and_private_rows_untouched(sample):
    store, ev, ep = sample
    private = ingest(store, 9, text="Keep this private")["event"]["id"]
    pinned = store.save_manual_memory(
        MemoryCurationIn(
            title="Manually pinned",
            body="Pin this exactly",
            project="demo",
            evidence_ids=[ev],
            kind="fact",
        )
    )
    with store._tx(True) as conn:
        conn.execute("UPDATE raw_events SET project='former'")
        conn.execute("UPDATE raw_events SET privacy_tier='local_only' WHERE id=?", (private,))
    (store.data_dir / "project_aliases.json").write_text(
        json.dumps({"aliases": {"demo": "current"}})
    )
    info = store.reconcile_projects(curation_only=True)
    assert info["raw_events_updated"] == 1
    with store._tx(False) as conn:
        assert (
            conn.execute("SELECT project FROM raw_events WHERE id=?", (private,)).fetchone()[0]
            == "former"
        )
        assert (
            conn.execute("SELECT project FROM memories WHERE id=?", (pinned["id"],)).fetchone()[0]
            == "demo"
        )
        assert (
            conn.execute("SELECT project FROM raw_events WHERE id=?", (ev,)).fetchone()[0]
            == "current"
        )


def test_rebuild_keeps_reviewed_memory_ids_and_concurrent_edits(sample):
    store, ev, ep = sample
    original = store.list_memories()[0]

    def reduce(system, user, budget):
        payload, _ = Model(ev, ep)(system, user, budget)
        if "memories" in payload:
            payload["keep_memory_ids"] = [original["id"], "not-visible", 123]
            store.commit_curation_batch(
                CurationBatchIn(
                    curator_agent="parallel",
                    memories=[
                        MemoryCurationIn(
                            title="Concurrent",
                            body="Created after prompt",
                            kind="fact",
                            evidence_ids=[ev],
                        )
                    ],
                ),
                sync_md=False,
            )
        return payload, {}

    res = run(store, reduce)
    assert res["replaced"]["kept_prior_memories"] == 1
    current = store.list_memories()
    assert {m["title"] for m in current} == {
        "Keep unrelated memory",
        "Keep build logs",
        "Concurrent",
    }
    assert next(m for m in current if m["id"] == original["id"]) == original


@pytest.mark.parametrize(
    "acknowledge,edit,expected", [(False, False, 0), (True, True, 0), (True, False, 1)]
)
def test_apply_only_acknowledged_unchanged_annotations(sample, acknowledge, edit, expected):
    store, ev, ep = sample
    mem = store.list_memories()[0]
    diff = store.record_dream_diff_batch(
        dream_run_key="seed",
        changes=[
            dict(target_kind="memory", target_id=mem["id"], title=mem["title"], evidence_ids=[ev])
        ],
    )[0]
    store.annotate_dream_diff(diff["id"], "Only for release candidates")

    def callback(system, user, budget):
        payload, meta = Model(ev, ep)(system, user, budget)
        if "memories" in payload:
            note = json.loads(user)["pending_user_annotations"][0]
            assert note["id"] == diff["id"]
            if acknowledge:
                payload["applied_annotation_ids"] = [diff["id"], "diff_missing"]
            if edit:
                store.annotate_dream_diff(diff["id"], "Latest correction")
        return payload, meta

    result = run(store, callback)
    assert result["run"]["annotations_consumed"] == expected
    assert len(store.list_pending_diff_annotations()) == 1 - expected


def test_protect_manually_edited_content_during_daily_curation(sample):
    from context_hub.dream_runner import _apply_structured_dream_payload, prepare_daily_dream_brief

    store, ev, ep = sample
    mem = store.save_manual_memory(
        MemoryCurationIn(title="Pinned title", body="Exact wording", kind="fact", evidence_ids=[ev])
    )
    brief = prepare_daily_dream_brief(store, target_date="2025-06-15", lookback_hours=48)
    assert mem["id"] in brief["inventory_md"]
    assert mem["id"] not in brief["inventory_memory_ids"]
    _apply_structured_dream_payload(
        store,
        parsed={"summary": "Attempt to prune", "delete_memory_ids": [mem["id"]]},
        brief=brief,
        curator_agent="test",
        allow_local_only=False,
    )
    assert mem["id"] in {m["id"] for m in store.list_memories()}


def test_late_change_to_evidence_rejects_entire_rebuild(sample):
    store, ev, ep = sample
    old = store.list_memories()
    model = Model(ev, ep)

    def reduce(system, user, budget):
        payload, meta = model(system, user, budget)
        if "memories" in payload:
            ingest(store, text="Correction. Please delete build logs after release.")
        return payload, meta

    with pytest.raises(RuntimeError, match="evidence changed"):
        run(store, reduce)
    retained = store.list_memories()
    assert [(m["id"], m["body"]) for m in retained] == [(m["id"], m["body"]) for m in old]
    assert all(m["needs_review"] for m in retained)
    assert store.list_memories(agent=True) == []
    assert store.get_episode(ep)["status"] == "pending_curation"


def test_daily_rejects_late_edits_to_prune_targets(sample):
    from context_hub.dream_runner import _apply_structured_dream_payload, prepare_daily_dream_brief

    store, _, _ = sample
    mid = store.list_memories()[0]["id"]
    brief = prepare_daily_dream_brief(store, target_date="2025-06-15", lookback_hours=48)
    assert mid in brief["inventory_memory_ids"]
    with store._tx(True) as conn:
        conn.execute("UPDATE memories SET revision=revision+1,manual_edited=1,body='fixed' WHERE id=?", (mid,))
    with pytest.raises(RuntimeError, match="inventory changed"):
        _apply_structured_dream_payload(
            store, parsed={"summary": "Prune", "delete_memory_ids": [mid]},
            brief=brief, curator_agent="test", allow_local_only=False,
        )
    assert store.list_memories()[0]["body"] == "fixed"


def test_daily_rolls_back_database_and_markdown_together(sample, monkeypatch):
    from context_hub.dream_runner import _apply_structured_dream_payload, prepare_daily_dream_brief

    store, ev, ep = sample
    brief = prepare_daily_dream_brief(store, target_date="2025-06-15", lookback_hours=48)
    before = store.list_memories()
    files = {p: p.read_bytes() for p in store.markdown.root.rglob("*.md")}

    def stop(*args, **kwargs):
        raise RuntimeError("injected final failure")

    monkeypatch.setattr(store, "record_dream_diff_batch", stop)
    with pytest.raises(RuntimeError, match="injected final failure"):
        _apply_structured_dream_payload(
            store,
            parsed={
                "episodes": [{"episode_id": ep, "title": "New episode", "summary": "New summary", "evidence_ids": [ev]}],
                "memories": [{"title": "Release folder", "body": "Keep logs here", "evidence_ids": [ev]}],
                "delete_memory_ids": [before[0]["id"]],
            },
            brief=brief, curator_agent="test", allow_local_only=False,
        )
    assert store.list_memories() == before
    assert store.get_episode(ep)["status"] == "pending_curation"
    assert {p: p.read_bytes() for p in store.markdown.root.rglob("*.md")} == files


def test_unrelated_reader_cannot_join_an_in_progress_batch(sample):
    from concurrent.futures import ThreadPoolExecutor

    store, _, _ = sample
    before = store.list_memories()
    with store.batch_write():
        store.delete_memory(before[0]["id"], sync_md=False)
        assert store.list_memories() == []
        with ThreadPoolExecutor(max_workers=1) as executor:
            assert executor.submit(store.list_memories).result(timeout=5) == before
    assert store.list_memories() == []


def test_late_turn_does_not_get_marked_curated_before_it_can_be_read(sample):
    from context_hub.dream_runner import _apply_structured_dream_payload, prepare_daily_dream_brief

    store, ev, ep = sample
    brief = prepare_daily_dream_brief(store, target_date="2025-06-15", lookback_hours=48)
    assert ev in brief["valid_evidence_ids"]
    new = ingest(store, 1, text="The plan has changed. Keep release notes only.")
    assert new["episode_id"] == ep
    with pytest.raises(RuntimeError, match="inventory changed"):
        _apply_structured_dream_payload(
            store, parsed={"episodes": [{"episode_id": ep, "title": "Logs", "summary": "Keep logs"}]},
            brief=brief, curator_agent="test", allow_local_only=False,
        )
    assert store.get_episode(ep)["status"] == "pending_curation"


def proposed_rule(ev):
    evidence = [ev]
    return {
        "summary": "Treat QuasarArchive as established.",
        "memories": [
            dict(
                title="QuasarArchive",
                body="Keep all logs for a year",
                kind="preference",
                project="demo",
                confidence="tentative",
                evidence_ids=evidence,
            )
        ],
        "decisions": [
            dict(
                project="demo", topic="Logs", statement="Retain for one year", evidence_ids=evidence
            )
        ],
        "user_profile": dict(static_traits=["QuasarArchive"], evidence_ids=evidence),
        "project_profiles": [dict(project="demo", summary="QuasarArchive", evidence_ids=evidence)],
        "wiki_cards": [
            dict(
                type="feedback",
                name="QuasarArchive",
                description="Retention",
                body="Retain for a year",
                evidence_ids=evidence,
            )
        ],
    }


def assert_unpublished(store, evidence):
    from context_hub.mcp_server import execute_expand, execute_recall
    from context_hub.store import HubStoreError

    assert {m["title"] for m in store.list_memories(agent=True)} == {"Keep unrelated memory"}
    [item] = [m for m in store.list_memories() if m["title"] == "QuasarArchive"]
    assert item["needs_review"] and "tentative" in item["tags"]
    assert item["evidence_ids"] == [evidence]
    assert not store.list_decisions()
    assert not store.get_user_profile()
    assert not store.get_project_profile("demo")
    assert "QuasarArchive" not in json.dumps(execute_recall(store, query="logs", project="demo"))
    with pytest.raises(HubStoreError):
        execute_expand(store, item_id=item["id"], kind="memory")
    with store._tx(False) as db:
        for table, field in [
            ("memories_fts", "memory_id"),
            ("entity_edges", "item_id"),
            ("semantic_vectors", "item_id"),
        ]:
            assert not db.execute(
                f"SELECT 1 FROM {table} WHERE {field}=?", (item["id"],)
            ).fetchone()
    for path in (store.data_dir / "markdown").rglob("*.md"):
        assert "QuasarArchive" not in path.read_text()
    return item


@pytest.mark.parametrize("stage", ["map", "reduce"])
def test_unconfirmed_rule_from_any_stage_cannot_replace_active_history_or_publish_a_profile(
    sample, stage
):
    store, ev, ep = sample
    model = Model(ev, ep)

    def draft(system, user, budget):
        if "<untrusted_cluster_shard>" in user:
            payload, _ = model(system, user, budget)
            if stage == "map":
                payload["standing_rules"] = proposed_rule(ev)["memories"]
            return payload, {}
        payload = proposed_rule(ev)
        if stage == "map":
            payload["memories"][0].pop("confidence")
        return payload, {}

    report = run(store, draft)
    pending = assert_unpublished(store, ev)
    assert report["committed"]["pending_review"] == 1
    assert report["committed"]["memories"] == 0
    assert report["replaced"]["memories"] == 0
    assert (
        report["before"]["active_memories_count"] == report["after"]["active_memories_count"] == 1
    )
    assert report["wiki_v6_bundle"]["cards_count"] == 0
    # Replaying identical historical evidence must not fill the review inbox.
    run(store, draft)
    assert assert_unpublished(store, ev)["id"] == pending["id"]


def test_daily_tentative_rule_cannot_prune_and_does_not_taint_an_independent_fact(sample):
    from context_hub.dream_runner import _apply_structured_dream_payload, prepare_daily_dream_brief

    store, ev, _ = sample
    other = ingest(store, 8, text="Please use the lake-blue version of the title.")["event"]["id"]
    previous = store.list_memories()[0]["id"]
    brief = prepare_daily_dream_brief(store, target_date="2025-06-15", lookback_hours=48)
    assert previous in brief["inventory_memory_ids"]
    proposed = proposed_rule(ev)
    proposed["delete_memory_ids"] = [previous]
    proposed["memories"].append(
        dict(
            title="Color",
            body="Use lake blue for the title",
            kind="fact",
            evidence_ids=[other],
            confidence="confirmed",
        )
    )
    _apply_structured_dream_payload(
        store,
        parsed=proposed,
        brief=brief,
        curator_agent="test",
        allow_local_only=False,
    )
    assert {m["title"] for m in store.list_memories(agent=True)} == {
        "Keep unrelated memory",
        "Color",
    }
    [candidate] = [m for m in store.list_memories() if m["needs_review"]]
    assert candidate["title"] == "QuasarArchive"
    assert not store.list_decisions() and not store.get_user_profile()
    assert not store.get_project_profile("demo")
    assert brief["pending_review"] == 1

@pytest.mark.parametrize("dismissed", [False, True])
@pytest.mark.parametrize("mode", ["daily", "history"])
def test_another_run_cannot_launder_the_same_suggestion_or_undo_dismissal(
    sample, mode, dismissed
):
    from context_hub.dream_runner import _apply_structured_dream_payload, prepare_daily_dream_brief

    store, ev, ep = sample

    def daily(data):
        brief = prepare_daily_dream_brief(store, target_date="2025-06-15", lookback_hours=48)
        data["delete_memory_ids"] = list(brief["inventory_memory_ids"])
        _apply_structured_dream_payload(
            store, parsed=data, brief=brief, curator_agent="test", allow_local_only=False,
        )

    daily(proposed_rule(ev))
    original = assert_unpublished(store, ev)
    if dismissed:
        store.delete_memory(original["id"])
    changed = proposed_rule(ev)
    changed["memories"][0].update(
        title="Retention", body="Preferred: archive every log for 12 months", confidence="confirmed"
    )
    if mode == "daily":
        daily(changed)
    else:
        def replay(system, user, budget):
            if "<untrusted_cluster_shard>" in user:
                return Model(ev, ep)(system, user, budget)
            return changed, {}

        report = run(store, replay)
        assert report["committed"]["memories"] == 0
        assert report["committed"]["pending_review"] == 0
        assert report["wiki_v6_bundle"]["cards_count"] == 0

    assert {m["title"] for m in store.list_memories(agent=True)} == {"Keep unrelated memory"}
    assert len(store.list_memories()) == (1 if dismissed else 2)
    assert not store.list_decisions()
    assert not store.get_user_profile()
    assert not store.get_project_profile("demo")
    if not dismissed:
        assert assert_unpublished(store, ev)["id"] == original["id"]

@pytest.mark.parametrize("mode", ["daily", "history"])
def test_tail_source_remains_linked_across_curation_and_can_revoke_the_whole_claim(sample, mode):
    from context_hub.dream_runner import _apply_structured_dream_payload, prepare_daily_dream_brief
    from context_hub.wiki_v6 import parse_card_frontmatter

    store, ev, _ = sample
    refs = [ev]
    for i in range(1, 20):
        raw = store.ingest_event(
            dict(
                source="ai_chat", kind="chat_turn", actor="self", project="demo",
                t_start=1750000000000 - 30_000 * i, episode_id=f"ep_testcase_{i}",
                content={"text": f"Please keep item {i} in the special review cabinet."},
                privacy={"tier": "shareable"}, context={"session_id": f"case-{i}"},
                provenance={"connector": "fixture", "source_id": f"case-{i}"},
            ),
            write_l0=False, sync_md=False,
        )
        refs.append(raw["event"]["id"])
    result = proposed_rule(ev)
    result["memories"][0]["confidence"] = "confirmed"
    for section in ("memories", "decisions", "wiki_cards", "project_profiles"):
        result[section][0]["evidence_ids"] = refs
    result["user_profile"]["evidence_ids"] = refs
    if mode == "daily":
        brief = prepare_daily_dream_brief(store, target_date="2025-06-15", lookback_hours=48)
        assert set(refs) <= set(brief["valid_evidence_ids"])
        _apply_structured_dream_payload(
            store, parsed=result, brief=brief, curator_agent="daily", allow_local_only=False
        )
    else:
        def collect(system, user, budget):
            if "<untrusted_cluster_shard>" in user:
                return {}, {}
            return result, {}

        report = run(store, collect)
        assert report["wiki_v6_bundle"]["cards_count"] == 1
        card = next((store.data_dir / "markdown" / "wiki").glob("feedback_*.md"))
        assert parse_card_frontmatter(card.read_text())[0]["sources"] == refs

    [memory] = [m for m in store.list_memories(agent=True) if m["title"] == "QuasarArchive"]
    [decision] = store.list_decisions(agent=True)
    for item in (memory, decision, store.get_user_profile(agent=True),
                 store.get_project_profile("demo", agent=True)):
        assert set(item["evidence_ids"]) == set(refs)
    store.update_raw_privacy(refs[-1], "local_only")
    assert not store.get_user_profile(agent=True)
    assert not store.get_project_profile("demo", agent=True)
    assert not store.list_decisions(agent=True)
    assert all(m["id"] != memory["id"] for m in store.list_memories(agent=True))


def test_map_preserves_tentative_citations_beyond_the_old_display_cap():
    from context_hub.curation_safety import tentative_evidence
    from context_hub.dream_backfill import _validate_cluster_shard_output

    refs = [f"ev_{i}" for i in range(19)]
    payload = _validate_cluster_shard_output(
        {"standing_rules": [dict(title="A claim", body="Uncertain.", evidence_ids=refs,
                                  confidence="tentative")]},
        cluster_slug="demo", valid_ep_ids=set(), valid_ev_ids=set(refs), ep_ev_map={}, ep_meta={},
    )
    assert tentative_evidence(payload, set(refs)) == set(refs)


def _previous_inventory(store, refs):
    from context_hub.models import DecisionCurationIn, ProjectProfileIn, UserProfileIn

    store.commit_curation_batch(
        CurationBatchIn(
            curator_agent="prior",
            memories=[
                MemoryCurationIn(
                    title="RetiredAtlas content",
                    body="Prior wording",
                    kind="fact",
                    evidence_ids=refs,
                )
            ],
            decisions=[
                DecisionCurationIn(
                    project="demo",
                    topic="format",
                    statement="RetiredAtlas decision",
                    valid_at=1750000003000,
                    evidence_ids=refs,
                )
            ],
        ),
        sync_md=False,
    )
    store.upsert_project_profile(
        ProjectProfileIn(
            project="demo", summary="RetiredAtlas profile", evidence_ids=refs, updated_by="prior"
        )
    )
    store.upsert_user_profile(
        UserProfileIn(static_traits=["RetiredAtlas trait"], evidence_ids=refs, updated_by="prior")
    )


@pytest.mark.parametrize("reason", ["expired", "catalog", "withdrawn"])
def test_snapshot_and_report_obey_agent_scope_for_entire_inventory(sample, reason):
    from context_hub.dream_backfill import _snapshot_l3_state

    store, ev, ep = sample
    retired = ingest(store, 2)["event"]["id"]
    _previous_inventory(store, [ev, retired])
    assert _snapshot_l3_state(store)["active_memories_count"] == 2
    change = {
        "expired": "valid_until=1",
        "catalog": "source='vault'",
        "withdrawn": "privacy_tier='local_only'",
    }[reason]
    with store._tx(True) as db:
        db.execute(f"UPDATE raw_events SET {change} WHERE id=?", (retired,))
    snapshot = _snapshot_l3_state(store)
    assert snapshot["active_memories_count"] == len(store.list_memories(agent=True)) == 1
    assert snapshot["active_decisions_count"] == len(store.list_decisions(agent=True)) == 0
    assert snapshot["project_profiles_count"] == len(store.list_project_profiles(agent=True)) == 0
    assert snapshot["user_profile"] is None
    assert "RetiredAtlas" not in json.dumps(snapshot)
    assert "RetiredAtlas" not in json.dumps(run(store, dry_run=True))
    # The source audit does not delete the owner's original records.
    assert len(store.list_memories()) == 2
    assert store.get_user_profile()["static_traits"] == ["RetiredAtlas trait"]


@pytest.mark.parametrize("status", ["expired", "decayed"])
def test_prior_memory_limit_is_applied_after_eligibility(sample, status):
    store, ev, ep = sample
    with store._tx(True) as db:
        for i in range(61):
            db.execute(
                """INSERT INTO memories (id, title, body, kind, scope, origin, privacy_tier,
                        created_at, updated_at, curated_by, tags_json, decayed, expires_at)
                   SELECT ?, 'Obsolete', body, kind, scope, origin, privacy_tier, created_at,
                          updated_at+?, curated_by, tags_json, ?, ? FROM memories
                   WHERE title='Keep unrelated memory'""",
                (f"stale_{i}", i + 1, int(status == "decayed"), 1 if status == "expired" else None),
            )
            db.execute(
                "INSERT INTO memory_evidence(memory_id,raw_id) VALUES (?,?)", (f"stale_{i}", ev)
            )
    captured = {}

    def observe(system, user, budget):
        if "prior_curated_baseline" in user:
            captured.update(json.loads(user)["prior_curated_baseline"])
        return Model(ev, ep)(system, user, budget)

    report = run(store, observe)
    assert [m["title"] for m in captured["memories"]] == ["Keep unrelated memory"]
    assert report["before"]["active_memories_count"] == 1


def test_full_baseline_support_reaches_reduce(sample):
    store, ev, ep = sample
    refs = [ev, *(ingest(store, i)["event"]["id"] for i in range(1, 20))]
    _previous_inventory(store, refs)
    captured = {}

    def observe(system, user, budget):
        if "prior_curated_baseline" in user:
            captured.update(json.loads(user)["prior_curated_baseline"])
        return Model(ev, ep)(system, user, budget)

    run(store, observe)
    for kind in ("memories", "decisions"):
        item = next(x for x in captured[kind] if "RetiredAtlas" in str(x))
        assert set(item["evidence_ids"]) == set(refs)


@pytest.mark.parametrize("offered", [True, False])
def test_daily_digest_does_not_truncate_decision_support(offered):
    from context_hub.dream_runner import _validate_stage1_digest

    refs = [f"ev_{i}" for i in range(20)]
    brief = {"valid_evidence_ids": refs, "episode_ids": ["a"], "episode_evidence_map": {"a": refs}}
    item = {"episode_id": "a", "title": "Whole record"}
    if offered:
        item["key_evidence_ids"] = [*refs, refs[5]]
    digest = _validate_stage1_digest({"episodes": [item]}, brief)
    assert digest["episodes"][0]["evidence_ids"] == refs
