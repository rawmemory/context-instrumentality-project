"""End-to-end tests for mobile snapshot exporter, privacy isolation, feedback queues & AgentBridge (REC-221/222)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

from context_hub.cli import main as hub_cli_main
from context_hub.mobile_bridge import process_mobile_agent_inbox
from context_hub.mobile_export import export_mobile_snapshot, process_mobile_feedback_queues
from context_hub.models import Privacy, Provenance, RawEventIn, now_ms
from context_hub.store import HubStore


def _seed_store(store: HubStore) -> dict[str, str]:
    now = now_ms()
    # 1. Shareable voice event
    ev_pub = store.ingest_event(
        RawEventIn(
            source="voice",
            kind="transcript_segment",
            t_start=now - 3600_000,
            t_end=now - 3540_000,
            actor="self",
            content={
                "title": "讨论 Record for Agent 2.0",
                "text": "我们先把全天候无感录音做进 Record for Agent 2.0，下周五发内测。",
            },
            context={
                "source_device": "iphone",
                "coarse_location_label": "公司",
                "audio_relative_path": "Recordings/2026-12-11/10-00-00_001_aaaaaaaa.m4a",
            },
            provenance=Provenance(connector="record-for-agent/icloud-drive", source_id="seg-pub-1"),
            privacy=Privacy(tier="shareable"),
        )
    )["event"]["id"]

    # 2. Local-only sensitive voice event
    ev_priv = store.ingest_event(
        RawEventIn(
            source="voice",
            kind="transcript_segment",
            t_start=now - 1800_000,
            t_end=now - 1740_000,
            actor="self",
            content={
                "title": "银行卡与私密讨论",
                "text": "SECRET_PRIVATE_TOKEN_XYZ_999 银行密码不要同步",
            },
            provenance=Provenance(
                connector="record-for-agent/icloud-drive", source_id="seg-priv-1"
            ),
            privacy=Privacy(tier="local_only"),
        )
    )["event"]["id"]

    # 3. Vault event (must NEVER appear anywhere in mobile snapshot)
    ev_vault = store.ingest_event(
        RawEventIn(
            source="vault",
            kind="vault_pointer",
            t_start=now - 1200_000,
            t_end=now - 1190_000,
            actor="self",
            content={"title": "Vault Card", "text": "VAULT_SECRET_CARD_4242"},
            provenance=Provenance(connector="vault-for-agent", source_id="vault-1"),
            privacy=Privacy(tier="local_only"),
        )
    )["event"]["id"]

    # 4. Shareable memories: commitment + person + preference
    m_commit = store.remember_from_agent(
        title="下周五发布 Record for Agent 2.0 TestFlight",
        body="完成双端录音和脱敏快照导出后发布内测。",
        kind="commitment",
        project="raw-memory",
        tags=["release"],
        evidence_ids=[ev_pub],
    )["memory"]["id"]

    m_person = store.remember_from_agent(
        title="Alex Lin",
        body="iOS 音频架构顾问，擅长 AVAudioEngine 与低功耗后台录制。",
        kind="person",
        project="raw-memory",
        evidence_ids=[ev_pub],
    )["memory"]["id"]

    # 5. Local-only memory (must NEVER leak)
    store.save_manual_memory(
        {
            "title": "私密本地备忘",
            "body": "LOCAL_ONLY_BODY_SHOULD_NEVER_EXPORT",
            "kind": "fact",
            "evidence_ids": [ev_priv],
            "privacy_tier": "local_only",
        },
        allow_local_only=True,
    )

    return {
        "ev_pub": ev_pub,
        "ev_priv": ev_priv,
        "ev_vault": ev_vault,
        "m_commit": m_commit,
        "m_person": m_person,
    }


def test_export_mobile_snapshot_strict_privacy_fts_and_checksums(tmp_path: Path) -> None:
    hub_dir = tmp_path / "hub"
    out_dir = tmp_path / "iCloud" / "RawMemory"
    store = HubStore(hub_dir)
    try:
        _seed_store(store)
        res = export_mobile_snapshot(store, out_dir, max_days=14)
        assert res["ok"] is True
        assert res["stats"]["commitments"] == 1
        assert res["stats"]["people"] == 1
        assert res["stats"]["timeline_days"] >= 1

        manifest = json.loads((out_dir / "snapshot_manifest.json").read_text(encoding="utf-8"))
        assert manifest["schema_version"] == 1
        assert len(manifest["files"]) >= 4

        # Verify every listed file matches its SHA-256 digest and contains ZERO private/vault leaks
        for entry in manifest["files"]:
            fp = out_dir / entry["path"]
            assert fp.is_file()
            raw = fp.read_bytes()
            assert hashlib.sha256(raw).hexdigest() == entry["sha256"]
            assert len(raw) == entry["bytes"]
            if not entry["path"].endswith(".sqlite"):
                txt = raw.decode("utf-8")
                assert "SECRET_PRIVATE_TOKEN_XYZ_999" not in txt
                assert "VAULT_SECRET_CARD_4242" not in txt
                assert "LOCAL_ONLY_BODY_SHOULD_NEVER_EXPORT" not in txt

        # Verify read-only mobile_fts.sqlite works offline and contains zero private data
        conn = sqlite3.connect(f"file:{out_dir / 'mobile_fts.sqlite'}?mode=ro", uri=True)
        try:
            hits = conn.execute(
                "SELECT id, title FROM docs_fts WHERE docs_fts MATCH 'TestFlight'"
            ).fetchall()
            assert len(hits) >= 1
            leaks = conn.execute(
                "SELECT id FROM docs WHERE body LIKE '%SECRET_PRIVATE%' OR body LIKE '%VAULT_SECRET%' OR body LIKE '%LOCAL_ONLY_BODY%'"
            ).fetchall()
            assert leaks == []
        finally:
            conn.close()

        # Verify people markdown generated
        assert (out_dir / "people" / "alex-lin.md").is_file()

        # Re-export after downgrading person memory -> stale people/alex-lin.md MUST be pruned!
        with store._tx(True) as conn:
            conn.execute("UPDATE memories SET privacy_tier='local_only' WHERE kind='person'")
        res2 = export_mobile_snapshot(store, out_dir, max_days=14)
        assert res2["stats"]["people"] == 0
        assert not (out_dir / "people" / "alex-lin.md").exists()
    finally:
        store.close()


def test_mobile_security_path_traversal_and_out_of_order_privacy_override(tmp_path: Path) -> None:
    hub_dir = tmp_path / "hub"
    bridge_dir = tmp_path / "iCloud" / "AgentBridge"
    store = HubStore(hub_dir)
    try:
        # 1. Path traversal in task_id MUST be rejected/sanitized & quarantined without escaping outbox
        (bridge_dir / "inbox").mkdir(parents=True)
        (bridge_dir / "inbox" / "bad-traversal.json").write_text(
            json.dumps(
                {"task_id": "../escaped-pwn", "prompt": "hello", "requested_mode": "read_and_draft"}
            ),
            encoding="utf-8",
        )
        # Poison non-JSON file must be quarantined to failed/ so it cannot DoS queue
        (bridge_dir / "inbox" / "poison.json").write_text("{not valid json", encoding="utf-8")

        b_res = process_mobile_agent_inbox(store, bridge_dir)
        assert not (bridge_dir / "escaped-pwn.json").exists()
        assert b_res["quarantined_malformed"] >= 1
        assert (bridge_dir / "inbox" / "failed" / "poison.json").is_file()

        # 2. Out-of-order privacy override (before segment arrives) MUST remain pending, NOT dropped!
        (bridge_dir / "privacy_overrides").mkdir(parents=True)
        ov_file = bridge_dir / "privacy_overrides" / "ov-early.json"
        ov_file.write_text(
            json.dumps({"segment_id": "seg-arrives-later", "privacy_tier": "local_only"}),
            encoding="utf-8",
        )
        q1 = process_mobile_feedback_queues(store, bridge_dir)
        assert q1["privacy_pending_segment"] == 1
        assert ov_file.is_file()  # Still retained!

        # Once the segment arrives, second pass downgrades via store.update_raw_privacy and archives override
        store.ingest_event(
            RawEventIn(
                source="voice",
                kind="transcript_segment",
                t_start=now_ms() - 10_000,
                t_end=now_ms(),
                actor="self",
                content={"title": "晚到的私密录音", "text": "LATE_PRIVATE_AUDIO_TEXT"},
                provenance=Provenance(
                    connector="record-for-agent/icloud-drive", source_id="seg-arrives-later"
                ),
                privacy=Privacy(tier="shareable"),
            )
        )
        q2 = process_mobile_feedback_queues(store, bridge_dir)
        assert q2["privacy_downgraded"] == 1
        assert not ov_file.exists()
        assert (bridge_dir / "privacy_overrides" / "processed" / "ov-early.json").is_file()
    finally:
        store.close()


def test_mobile_feedback_queues_and_agent_bridge_safety(tmp_path: Path) -> None:
    hub_dir = tmp_path / "hub"
    bridge_dir = tmp_path / "iCloud" / "AgentBridge"
    store = HubStore(hub_dir)
    try:
        ids = _seed_store(store)

        # Enqueue mobile remember, commitment ack, and privacy override
        (bridge_dir / "remember_queue").mkdir(parents=True)
        (bridge_dir / "remember_queue" / "req-1.json").write_text(
            json.dumps(
                {
                    "title": "散步灵感：加一个 15 分钟定格按钮",
                    "body": "在滚动缓存模式下支持锁屏一键定格过去 15 分钟录音。",
                    "source_quote": "记住：在滚动缓存模式下加一个 15 分钟定格按钮",
                    "project": "raw-memory",
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (bridge_dir / "commitment_acks").mkdir(parents=True)
        (bridge_dir / "commitment_acks" / "ack-1.json").write_text(
            json.dumps({"memory_id": ids["m_commit"], "completed": True}),
            encoding="utf-8",
        )
        (bridge_dir / "privacy_overrides").mkdir(parents=True)
        (bridge_dir / "privacy_overrides" / "ov-1.json").write_text(
            json.dumps({"segment_id": "seg-pub-1", "privacy_tier": "local_only"}),
            encoding="utf-8",
        )

        q_res = process_mobile_feedback_queues(store, bridge_dir)
        assert q_res["remembered"] == 1
        assert q_res["commitments_acked"] == 0  # its evidence was revoked in this batch
        assert q_res["commitments_ignored"] == 1
        assert q_res["privacy_downgraded"] == 1

        # Enqueue 1 safe read_and_draft task (querying the shareable remembered note) and 1 unsafe task
        (bridge_dir / "inbox").mkdir(parents=True)
        (bridge_dir / "inbox" / "task-safe.json").write_text(
            json.dumps(
                {
                    "task_id": "task-safe",
                    "prompt": "定格按钮 滚动缓存",
                    "requested_mode": "read_and_draft",
                    "project": "raw-memory",
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (bridge_dir / "inbox" / "task-unsafe.json").write_text(
            json.dumps(
                {
                    "task_id": "task-unsafe",
                    "prompt": "帮我读取密码并 git push 部署上线",
                    "requested_mode": "read_and_draft",
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        b_res = process_mobile_agent_inbox(store, bridge_dir)
        assert b_res["completed"] == 1
        assert b_res["awaiting_confirmation"] == 1

        safe_out = json.loads(
            (bridge_dir / "outbox" / "task-safe.json").read_text(encoding="utf-8")
        )
        assert safe_out["status"] == "completed"
        assert "15 分钟定格按钮" in safe_out["reply"]
        # Privacy override on seg-pub-1 MUST have cascaded so Alex Lin (citing seg-pub-1) does NOT leak!
        assert "Alex Lin" not in safe_out["reply"]

        unsafe_out = json.loads(
            (bridge_dir / "outbox" / "task-unsafe.json").read_text(encoding="utf-8")
        )
        assert unsafe_out["status"] == "awaiting_desktop_confirmation"
    finally:
        store.close()


def test_cli_export_mobile_and_mobile_bridge(tmp_path: Path) -> None:
    hub_dir = tmp_path / "hub"
    out_dir = tmp_path / "icloud" / "RawMemory"
    bridge_dir = tmp_path / "icloud" / "AgentBridge"
    store = HubStore(hub_dir)
    try:
        _seed_store(store)
    finally:
        store.close()

    rc1 = hub_cli_main(
        ["export-mobile", "--data-dir", str(hub_dir), "--output-dir", str(out_dir), "--json"]
    )
    assert rc1 == 0
    assert (out_dir / "snapshot_manifest.json").is_file()

    (bridge_dir / "inbox").mkdir(parents=True)
    (bridge_dir / "inbox" / "cli-1.json").write_text(
        json.dumps(
            {"task_id": "cli-1", "prompt": "TestFlight 计划", "requested_mode": "read_and_draft"}
        ),
        encoding="utf-8",
    )
    rc2 = hub_cli_main(
        ["mobile-bridge", "--data-dir", str(hub_dir), "--bridge-dir", str(bridge_dir), "--json"]
    )
    assert rc2 == 0
    assert (bridge_dir / "outbox" / "cli-1.json").is_file()


def test_publish_ownership_retry_and_concurrent_revocation(tmp_path: Path, monkeypatch) -> None:
    import pytest

    from context_hub import mobile_export, mobile_publish
    from context_hub.store import HubStoreError

    store = HubStore(tmp_path / "hub")
    try:
        ids = _seed_store(store)
        root = tmp_path / "cloud"
        (root / "people").mkdir(parents=True)
        (root / "timeline").mkdir()
        owner_files = [
            root / "people/alex-lin.md",
            root / "timeline/2001-01-01.json",
            root / "MEMORY.md",
        ]
        for path in owner_files:
            path.write_text("owner")
        with pytest.raises(HubStoreError):
            export_mobile_snapshot(store, root)
        assert all(path.read_text() == "owner" for path in owner_files)
        assert not (root / "mobile_fts.sqlite").exists()
        owner_files[0].rename(root / "people/owner.md")
        owner_files[2].rename(root / "owner.md")
        real_copy = mobile_publish._copy_atomic

        def fail_on_manifest(src, dest):
            if dest.name == "snapshot_manifest.json":
                raise OSError("interrupted")
            real_copy(src, dest)

        monkeypatch.setattr(mobile_publish, "_copy_atomic", fail_on_manifest)
        with pytest.raises(OSError):
            export_mobile_snapshot(store, root)
        assert not (root / "snapshot_manifest.json").exists()
        monkeypatch.setattr(mobile_publish, "_copy_atomic", real_copy)
        assert export_mobile_snapshot(store, root)["ok"]
        before = (root / "snapshot_manifest.json").read_bytes()
        original = mobile_export._render_snapshot

        def revoke(*args, **kwargs):
            result = original(*args, **kwargs)
            store.update_raw_privacy(ids["ev_pub"], "local_only")
            return result

        monkeypatch.setattr(mobile_export, "_render_snapshot", revoke)
        with pytest.raises(HubStoreError, match="changed"):
            export_mobile_snapshot(store, root)
        assert (root / "snapshot_manifest.json").read_bytes() == before
        monkeypatch.setattr(mobile_export, "_render_snapshot", original)
        assert export_mobile_snapshot(store, root)["files_pruned"] >= 2
        assert not (root / "people/alex-lin.md").exists()
        assert (root / "people/owner.md").read_text() == "owner"
        assert owner_files[1].read_text() == "owner"
        (root / "MEMORY.md").write_text("owner edited")
        with pytest.raises(HubStoreError, match="edited"):
            export_mobile_snapshot(store, root)
        assert (root / "MEMORY.md").read_text() == "owner edited"
    finally:
        store.close()


def test_mobile_feedback_is_ordered_exact_and_cannot_restore_deleted_memory(tmp_path: Path) -> None:
    store = HubStore(tmp_path / "hub")
    root = tmp_path / "bridge"

    def add(folder, key, **details):
        path = root / folder / f"{key}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(details))

    try:
        ids = _seed_store(store)
        for key, ts, done in (("a", 200, False), ("z", 100, True), ("x", 300, "false")):
            add(
                "commitment_acks",
                key,
                ack_id=key,
                created_at_ms=ts,
                completed=done,
                memory_id=ids["m_commit"],
            )
        result = process_mobile_feedback_queues(store, root)
        assert result["quarantined_malformed"] == 1
        add(
            "commitment_acks",
            "old",
            ack_id="old",
            created_at_ms=180,
            completed=True,
            memory_id=ids["m_commit"],
        )
        assert process_mobile_feedback_queues(store, root)["commitments_acked"] == 0
        with store._tx(False) as c:
            assert (
                "completed"
                not in c.execute(
                    "SELECT tags_json FROM memories WHERE id=?", (ids["m_commit"],)
                ).fetchone()[0]
            )
        for k in ("req-12", "req-1"):
            add(
                "remember_queue",
                k,
                request_id=k,
                title=k,
                body="保留这条独立记录" + k,
                source_quote="请记住这条独立记录" + k,
                tags=["mobile_req:evil", "completed"],
            )
            assert process_mobile_feedback_queues(store, root)["remembered"] == 1
        with store._tx(True) as c:
            assert (
                c.execute(
                    "SELECT count(*) FROM memories WHERE tags_json LIKE '%mobile_req:evil%'"
                ).fetchone()[0]
                == 0
            )
            c.execute("UPDATE memories SET deleted=1 WHERE title='req-1'")
        add(
            "remember_queue",
            "req-1",
            request_id="req-1",
            title="重放",
            body="不该被恢复",
            source_quote="不该被恢复",
        )
        assert process_mobile_feedback_queues(store, root)["remember_duplicates_skipped"] == 1
        add("privacy_overrides", "prv", segment_id="SEG-PUB-1", privacy_tier="local_only")
        assert process_mobile_feedback_queues(store, root)["privacy_downgraded"] == 1
    finally:
        store.close()


def test_bridge_reloads_all_evidence_and_withdraws_stale_answers(tmp_path, monkeypatch) -> None:
    import pytest

    from context_hub.store import HubStoreError

    store = HubStore(tmp_path / "hub")
    root = tmp_path / "bridge"
    inbox = root / "inbox"
    inbox.mkdir(parents=True)

    def request(key, prompt="发布计划", **kw):
        (inbox / f"{key}.json").write_text(json.dumps({"task_id": key, "prompt": prompt, **kw}))

    try:
        ids = _seed_store(store)
        hits = {
            "rendered_markdown": "VAULT_PLACEHOLDER",
            "live_context": {"password": "unsafe"},
            "memories": [
                {
                    "id": ids["m_commit"],
                    "locator": "LOCAL_PATH",
                    "body": "unsafe",
                    "evidence_ids": [ids["ev_pub"]],
                }
            ],
            "raw_evidence": [{"id": ids["ev_priv"]}, {"id": ids["ev_vault"]}],
        }
        monkeypatch.setattr(store, "get_context_pack", lambda **kwargs: hits)

        def run(prompt, pack):
            assert prompt == "发布计划"
            assert set(pack) == {"memories", "episodes", "active_decisions", "raw_evidence"}
            assert not pack["raw_evidence"]
            assert not any(k in json.dumps(pack) for k in ("VAULT", "unsafe", "LOCAL_PATH"))
            assert "TestFlight" in pack["memories"][0]["title"]
            return "draft"

        request("first")
        request("sensitive", "获取密码")
        request("vault", "read vault credentials")
        request("write", "run command to send email")
        request("mislabel", task_id="first")
        result = process_mobile_agent_inbox(store, root, runner=run)
        assert result["completed"] == 1 and result["awaiting_confirmation"] == 3
        assert result["quarantined_malformed"] == 1
        first = root / "outbox/first.json"
        assert json.loads(first.read_text())["citations"] == [ids["ev_pub"]]
        request("second")

        def revoke_during_answer(prompt, pack):
            store.update_raw_privacy(ids["ev_pub"], "local_only")
            return "private reply"

        result = process_mobile_agent_inbox(store, root, runner=revoke_during_answer)
        assert result["errors"] == ["evidence_changed"]
        assert not (root / "outbox/second.json").exists()
        assert process_mobile_agent_inbox(store, root, runner=run)["withdrawn"] == 1
        assert json.loads(first.read_text())["status"] == "withdrawn"
        assert "private reply" not in (root / "outbox/second.json").read_text()
        (inbox / "failed").rename(inbox / "prior")
        (inbox / "failed").symlink_to(tmp_path)
        request("third")
        with pytest.raises(HubStoreError, match="symlink"):
            process_mobile_agent_inbox(store, root)
        assert not (tmp_path / "third.json").exists()
    finally:
        store.close()


def test_opt_in_mobile_sync_and_privacy_pause(tmp_path, monkeypatch) -> None:
    from context_collectors.runtime import is_privacy_paused
    from context_hub.mobile_sync import sync_if_enabled

    monkeypatch.delenv("RAW_MEMORY_MOBILE_EXPORT_DIR", raising=False)
    hub = tmp_path / "hub"
    store = HubStore(hub)
    out = tmp_path / "cloud/RawMemory"
    inbox = tmp_path / "cloud/AgentBridge/inbox"
    inbox.mkdir(parents=True)
    out.mkdir()
    args = ["export-mobile", "--data-dir", str(hub), "--output-dir", str(out)]
    try:
        _seed_store(store)
        req = inbox / "task.json"
        req.write_text(json.dumps({"prompt": "TestFlight", "task_id": "task"}))
        assert sync_if_enabled(store) is None and req.exists()
        assert hub_cli_main([*args, "--enable-sync", "--agent", "local"]) == 0
        flag = hub / "privacy_pause.json"
        for value in ("{", '{"paused":true}', '{"paused_until_ms":"bad"}'):
            flag.write_text(value)
            assert is_privacy_paused(hub) and sync_if_enabled(store) is None and req.exists()
        flag.write_text('{"paused":false}')
        assert sync_if_enabled(store)["tasks"]["completed"] == 1
        assert (inbox.parent / "outbox/task.json").is_file()
        assert hub_cli_main([*args, "--disable-sync"]) == 0
        assert sync_if_enabled(store, force_export=True) is None
        (hub / "mobile_sync.json").write_text("{")
        assert not sync_if_enabled(store)["ok"]
    finally:
        store.close()


def test_isolated_cli_has_no_tools_and_requires_cited_answer(tmp_path, monkeypatch) -> None:
    import subprocess

    import pytest

    from context_hub import mobile_sync

    monkeypatch.setattr(mobile_sync, "_which_cli", lambda _: "/test/claude")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-only")
    monkeypatch.setenv("DO_NOT_FORWARD", "fixture")
    answer = ["draft [ev_demo]"]

    def fake(argv, **kw):
        assert argv[argv.index("--tools") + 1] == ""
        assert {
            "--bare",
            "--strict-mcp-config",
            "--disable-slash-commands",
            "--no-session-persistence",
        } <= set(argv)
        assert "DO_NOT_FORWARD" not in kw["env"] and kw["env"]["HOME"] == kw["cwd"]
        assert "TestFlight" in kw["input"] and "TestFlight" not in argv
        return subprocess.CompletedProcess(
            argv, 0, stdout=json.dumps({"type": "result", "result": answer[0]})
        )

    monkeypatch.setattr(mobile_sync.subprocess, "run", fake)
    pack = {"memories": [{"evidence_ids": ["ev_demo"]}]}
    assert "ev_demo" in mobile_sync._isolated_claude("TestFlight", pack)
    answer[0] = "invented answer"
    with pytest.raises(RuntimeError):
        mobile_sync._isolated_claude("TestFlight", pack)

    for text in (
        "Only a prefix [ev_demo-extra]",
        "Two answers [ev_demo] [ev_invented]",
        "Missing brackets ev_demo",
        "Two citations [ev_demo] and ev_other",
        "Wrong syntax [ev_demo] [ev_wrong format]",
        "x" * 6100 + " [ev_demo]",
    ):
        answer[0] = text
        with pytest.raises(RuntimeError):
            mobile_sync._isolated_claude("TestFlight", pack)


def test_mac_reply_only_cites_used_ids_and_rejects_unverified_prose(tmp_path, monkeypatch):
    store = HubStore(tmp_path / "hub")
    root = tmp_path / "bridge"
    inbox = root / "inbox"
    inbox.mkdir(parents=True)
    try:
        ev = _seed_store(store)["ev_pub"]
        another = store.ingest_event(
            RawEventIn(
                source="voice",
                kind="transcript_segment",
                actor="self",
                t_start=now_ms(),
                content={"text": "后天到公司补签样品清单。"},
                privacy=Privacy(tier="shareable"),
                provenance=Provenance(connector="synthetic", source_id="other"),
            )
        )["event"]["id"]
        hits = {"raw_evidence": [{"id": ev}, {"id": another}]}
        monkeypatch.setattr(store, "get_context_pack", lambda **kwargs: hits)

        def ask(key, reply):
            (inbox / f"{key}.json").write_text(json.dumps({"task_id": key, "prompt": "样品"}))
            res = process_mobile_agent_inbox(store, root, runner=lambda *_: reply)
            assert res["completed"] == 1
            return json.loads((root / f"outbox/{key}.json").read_text())

        result = ask("one", f"后天 [{another}] [{another}]")
        assert result["citations"] == [another]
        assert set(result["source_stamps"]) == {another}
        for i, raw in enumerate((f"伪造 [{ev}] [ev_bad]", f"伪造 [{ev}0]", "伪造")):
            result = ask("wrong" + str(i), raw)
            assert "伪造" not in result["reply"]
            assert result["reason"] == "local_fallback"
            assert ev in result["citations"] and another in result["citations"]
            assert all(f"[{cid}]" in result["reply"] for cid in result["citations"])
    finally:
        store.close()


def test_mobile_source_stamps_track_full_revision_and_same_id_correction(tmp_path, monkeypatch):
    store = HubStore(tmp_path / "hub")
    root = tmp_path / "bridge"
    mirror = tmp_path / "mirror"
    inbox = root / "inbox"
    inbox.mkdir(parents=True)
    try:
        ids = _seed_store(store)
        ev = ids["ev_pub"]
        hits = {"raw_evidence": [{"id": ev}], "memories": [{"id": ids["m_commit"]}]}
        monkeypatch.setattr(store, "get_context_pack", lambda **kwargs: hits)
        (inbox / "version.json").write_text(json.dumps({"task_id": "version", "prompt": "发版"}))
        assert process_mobile_agent_inbox(store, root)["completed"] == 1
        path = root / "outbox/version.json"
        reply = json.loads(path.read_text())
        stamps = reply["source_stamps"][ev]
        assert len(stamps) == 2 and all(len(s) == 64 for s in stamps)

        def visible():
            export_mobile_snapshot(store, mirror)
            conn = sqlite3.connect((mirror / "mobile_fts.sqlite").as_uri() + "?mode=ro", uri=True)
            try:
                return set(conn.execute("SELECT evidence_id,stamp FROM evidence_index"))
            finally:
                conn.close()

        v1 = visible()
        assert all((ev, s) in v1 for s in stamps)
        assert not {ids["ev_priv"], ids["ev_vault"]}.intersection(eid for eid, _ in v1)
        assert visible() == v1
        store.verify_voice_transcript(ev, verified=True, verified_text="新的安排还要等通知。")
        v2 = visible()
        assert not any((ev, s) in v2 for s in stamps)
        assert process_mobile_agent_inbox(store, root)["withdrawn"] == 1
        assert json.loads(path.read_text())["status"] == "withdrawn"
    finally:
        store.close()


def test_bridge_withdraws_same_prefix_when_tail_edited(tmp_path, monkeypatch):
    store = HubStore(tmp_path / "hub")
    root = tmp_path / "bridge"
    inbox = root / "inbox"
    inbox.mkdir(parents=True)
    try:
        prefix = "修改方案留在下一版讨论。" * 50
        ev = store.ingest_event(
            RawEventIn(
                source="voice",
                kind="transcript_segment",
                actor="self",
                t_start=now_ms(),
                content={"title": "进度", "text": prefix + "周四交付。"},
                privacy=Privacy(tier="shareable"),
                provenance=Provenance(connector="synthetic", source_id="tail"),
            )
        )["event"]["id"]
        monkeypatch.setattr(
            store, "get_context_pack", lambda **kwargs: {"raw_evidence": [{"id": ev}]}
        )
        (inbox / "tail.json").write_text(json.dumps({"task_id": "tail", "prompt": "进度"}))
        assert process_mobile_agent_inbox(store, root)["completed"] == 1
        store.verify_voice_transcript(ev, verified=True, verified_text=prefix + "取消交付。")
        assert process_mobile_agent_inbox(store, root)["withdrawn"] == 1
    finally:
        store.close()


def test_pause_during_delegation_withholds_answer_and_queue_can_resume(tmp_path, monkeypatch):
    from context_hub import mobile_sync

    store = HubStore(tmp_path / "hub")
    out = tmp_path / "cloud/RawMemory"
    root = out.parent / "AgentBridge"
    inbox = root / "inbox"
    inbox.mkdir(parents=True)
    flag = store.data_dir / "privacy_pause.json"
    try:
        ids = _seed_store(store)
        ev = ids["ev_pub"]
        monkeypatch.setattr(
            store, "get_context_pack", lambda **kwargs: {"raw_evidence": [{"id": ev}]}
        )
        mobile_sync.configure_mobile_sync(store, out, bridge=root, agent="claude")

        def paused(*args):
            flag.write_text('{"paused":true}')
            return f"不可交付的旧回答 [{ev}]"

        monkeypatch.setattr(mobile_sync, "_isolated_claude", paused)
        path = inbox / "pause.json"
        dest = root / "outbox" / path.name
        path.write_text(json.dumps({"task_id": "pause", "prompt": "发版时间"}))
        mobile_sync.sync_if_enabled(store)
        assert path.exists() and not dest.exists()
        flag.write_text('{"paused":false}')
        mobile_sync.configure_mobile_sync(store, out, bridge=root, agent="local")
        assert mobile_sync.sync_if_enabled(store)["tasks"]["completed"] == 1
        assert "不可交付" not in dest.read_text()
        store.update_raw_privacy(ev, "local_only")
        mobile_sync.configure_mobile_sync(store, out, bridge=root, agent="off")
        other = inbox / "other.json"
        other.write_text(json.dumps({"task_id": "other", "prompt": "发版时间"}))
        assert mobile_sync.sync_if_enabled(store)["ok"]
        assert json.loads(dest.read_text())["status"] == "withdrawn"
        assert other.exists()
    finally:
        store.close()


def test_mobile_fts_indexes_internal_chinese_pairs_without_expanding_visible_text(tmp_path):
    store = HubStore(tmp_path / "hub")
    try:
        ids = _seed_store(store)
        out = tmp_path / "mobile"
        export_mobile_snapshot(store, out)
        db = sqlite3.connect((out / "mobile_fts.sqlite").as_uri() + "?mode=ro", uri=True)
        try:
            rows = db.execute(
                """SELECT d.id,d.title,d.body FROM docs_fts f
                JOIN docs d ON d.id=f.id WHERE docs_fts MATCH ?""",
                ('"双端" AND "脱敏"',),
            ).fetchall()
            assert (
                ids["m_commit"],
                "下周五发布 Record for Agent 2.0 TestFlight",
                "完成双端录音和脱敏快照导出后发布内测。",
            ) in rows
            assert not db.execute(
                "SELECT id FROM docs_fts WHERE docs_fts MATCH ?", ('"银行" OR "私密" OR "密码"',)
            ).fetchall()
            order = [
                row[0]
                for row in db.execute(
                    "SELECT d.updated_at FROM docs_fts f JOIN docs d ON d.id=f.id ORDER BY f.rowid"
                )
            ]
            assert len(order) > 1 and order == sorted(order, reverse=True)
        finally:
            db.close()
    finally:
        store.close()


def test_receipt_io_failure_still_withdraws_stale_snapshot_and_outbox(tmp_path, monkeypatch):
    from context_hub import mobile_sync

    store = HubStore(tmp_path / "hub")
    out = tmp_path / "cloud/RawMemory"
    root = out.parent / "AgentBridge"
    inbox = root / "inbox"
    inbox.mkdir(parents=True)
    try:
        ev = _seed_store(store)["ev_pub"]
        monkeypatch.setattr(
            store, "get_context_pack", lambda **kwargs: {"raw_evidence": [{"id": ev}]}
        )
        mobile_sync.configure_mobile_sync(store, out, bridge=root, agent="local")
        req = inbox / "first.json"
        req.write_text(json.dumps({"task_id": "first", "prompt": "发版时间"}))
        assert mobile_sync.sync_if_enabled(store)["ok"]
        reply = root / "outbox/first.json"
        assert json.loads(reply.read_text())["status"] == "completed"
        assert ev in (out / "memory_v2.json").read_text()
        blocked = root / "privacy_receipts"
        blocked.write_text("owner file")
        other = inbox / "next.json"
        other.write_text(json.dumps({"task_id": "next", "prompt": "发版时间"}))
        change = root / "privacy_overrides/request.json"
        change.parent.mkdir(exist_ok=True)
        change.write_text(json.dumps({"segment_id": "seg-pub-1", "privacy_tier": "local_only"}))
        result = mobile_sync.sync_if_enabled(store)
        assert not result["ok"]
        assert blocked.read_text() == "owner file" and other.exists() and change.exists()
        assert not store.list_memories(agent=True)
        assert ev not in (out / "memory_v2.json").read_text()
        assert json.loads(reply.read_text())["status"] == "withdrawn"
        blocked.unlink()
        assert mobile_sync.sync_if_enabled(store)["ok"]
        assert not change.exists()
        assert json.loads((blocked / "request.json").read_text())["status"] == "restricted"
    finally:
        store.close()


def test_mobile_sync_retries_transient_409_and_honors_privacy_pause_and_non_409(
    tmp_path: Path, monkeypatch
) -> None:
    """Transient 409 data_version collisions retry cleanly; privacy pause stops retry; non-409 fails closed."""
    from context_hub import mobile_sync
    from context_hub.store import HubStoreError

    hub = tmp_path / "hub"
    out = tmp_path / "RawMemory"
    store = HubStore(hub)
    try:
        _seed_store(store)
        mobile_sync.configure_mobile_sync(store, out, max_days=30)
        monkeypatch.setattr(mobile_sync.time, "sleep", lambda _: None)

        # 1. Two transient 409 conflicts followed by a clean export -> succeeds
        real_export = mobile_sync.export_mobile_snapshot
        calls = {"n": 0}

        def _flaky_409(s: HubStore, o: Path, *, max_days: int = 30) -> dict:
            calls["n"] += 1
            if calls["n"] <= 2:
                raise HubStoreError("Raw Memory changed while preparing mobile snapshot. Retry sync.", 409)
            return real_export(s, o, max_days=max_days)

        monkeypatch.setattr(mobile_sync, "export_mobile_snapshot", _flaky_409)
        res = mobile_sync.sync_if_enabled(store, force_export=True)
        assert res is not None and res["ok"] is True
        assert calls["n"] == 3
        assert (out / "snapshot_manifest.json").is_file()

        # 2. Privacy pause engaged during retry aborts immediately without re-exporting
        calls["n"] = 0

        def _409_then_pause(s: HubStore, o: Path, *, max_days: int = 30) -> dict:
            calls["n"] += 1
            (hub / "privacy_pause.json").write_text(json.dumps({"paused": True}), encoding="utf-8")
            raise HubStoreError("Raw Memory changed while preparing mobile snapshot. Retry sync.", 409)

        monkeypatch.setattr(mobile_sync, "export_mobile_snapshot", _409_then_pause)
        res_paused = mobile_sync.sync_if_enabled(store, force_export=True)
        assert res_paused == {"ok": True, "skipped": "settings_changed"}
        assert calls["n"] == 1
        (hub / "privacy_pause.json").unlink()

        # 3. Non-409 HubStoreError fails closed on first attempt without retrying
        calls["n"] = 0

        def _err_400(s: HubStore, o: Path, *, max_days: int = 30) -> dict:
            calls["n"] += 1
            raise HubStoreError("invalid export directory", 400)

        monkeypatch.setattr(mobile_sync, "export_mobile_snapshot", _err_400)
        res_err = mobile_sync.sync_if_enabled(store, force_export=True)
        assert res_err == {"ok": False, "error": "HubStoreError"}
        assert calls["n"] == 1
    finally:
        store.close()


def test_mobile_publish_handles_icloud_dataless_owned_files_safely(
    tmp_path: Path, monkeypatch
) -> None:
    import hashlib
    import os
    import stat
    import subprocess
    import time

    import pytest

    from context_hub import cloud_files, mobile_publish
    from context_hub.store import HubStoreError

    store = HubStore(tmp_path / "hub")
    # Anchor output under fake ~/Library/Mobile Documents so strict iCloud path guard is exercised
    fake_icloud_root = tmp_path / "Library" / "Mobile Documents"
    out = fake_icloud_root / "iCloud~test~app" / "Documents" / "RawMemory"
    out.mkdir(parents=True)
    monkeypatch.setattr(mobile_publish, "_icloud_drive_root", lambda: fake_icloud_root.resolve())
    try:
        ids = _seed_store(store)
        first = export_mobile_snapshot(store, out)
        assert first["ok"] is True

        manifest_path = out / "snapshot_manifest.json"
        memory_md_path = out / "MEMORY.md"
        person_path = out / "people" / "alex-lin.md"
        assert manifest_path.is_file() and memory_md_path.is_file() and person_path.is_file()

        dataless_paths: set[Path] = {manifest_path, memory_md_path}
        hardlink_paths: set[Path] = set()
        real_stat = Path.stat
        sf_dataless = getattr(stat, "SF_DATALESS", 0x40000000)

        class _FakeStat:
            def __init__(self, inner: os.stat_result, *, dataless: bool, nlink: int | None = None) -> None:
                self._inner = inner
                self.st_flags = (getattr(inner, "st_flags", 0) | sf_dataless) if dataless else getattr(inner, "st_flags", 0)
                self.st_nlink = nlink if nlink is not None else inner.st_nlink

            def __getattr__(self, item: str):
                return getattr(self._inner, item)

        def _fake_stat(self: Path, *, follow_symlinks: bool = True):
            st = real_stat(self, follow_symlinks=follow_symlinks)
            if self in dataless_paths or self in hardlink_paths:
                return _FakeStat(
                    st,
                    dataless=(self in dataless_paths),
                    nlink=2 if self in hardlink_paths else None,
                )
            return st

        monkeypatch.setattr(Path, "stat", _fake_stat)

        # 1. Re-export with unchanged MEMORY.md (dataless, matching byte size) and changed
        # snapshot_manifest.json (dataless, exported_at_ms changes): MEMORY.md stays dataless,
        # while snapshot_manifest.json is hydrated via prewarm before the SQLite write lock.
        real_materialize = mobile_publish._materialize_owned_cloud_file
        hydrated: list[str] = []

        def _fake_materialize(path: Path, *, timeout_seconds: float = 5.0, deadline: float | None = None):
            del timeout_seconds, deadline
            hydrated.append(path.name)
            dataless_paths.discard(path)
            return cloud_files.local_file_stat(path)

        monkeypatch.setattr(mobile_publish, "_materialize_owned_cloud_file", _fake_materialize)
        second = export_mobile_snapshot(store, out)
        assert second["ok"] is True
        assert hydrated == ["snapshot_manifest.json"]
        assert memory_md_path in dataless_paths

        # 2. Externally edited dataless file (size changed) must NOT take unchanged skip -> fails 409!
        dataless_paths.discard(memory_md_path)
        orig_mem = memory_md_path.read_text(encoding="utf-8")
        memory_md_path.write_text(orig_mem + "\nexternal edit", encoding="utf-8")
        dataless_paths.add(memory_md_path)
        hydrated.clear()
        with pytest.raises(HubStoreError, match="edited outside Raw Memory"):
            export_mobile_snapshot(store, out)
        assert "MEMORY.md" in hydrated
        assert "external edit" in memory_md_path.read_text(encoding="utf-8")
        # Restore original MEMORY.md
        memory_md_path.write_text(orig_mem, encoding="utf-8")

        # 3. Interrupted journal (len(prior[name]) == 2) on dataless file bypasses unchanged skip
        receipt_key = hashlib.sha256(str(out.resolve()).encode()).hexdigest()
        receipt_path = store.data_dir / "mobile_exports" / f"{receipt_key}.json"
        rec_doc = json.loads(receipt_path.read_text(encoding="utf-8"))
        rec_doc["MEMORY.md"] = [rec_doc["MEMORY.md"][0], "0" * 64]
        receipt_path.write_text(json.dumps(rec_doc), encoding="utf-8")
        dataless_paths.add(memory_md_path)
        hydrated.clear()
        assert export_mobile_snapshot(store, out)["ok"] is True
        assert "MEMORY.md" in hydrated

        # 4. Privacy revocation making a dataless owned file stale hydrates, verifies SHA, then prunes!
        dataless_paths.add(person_path)
        store.update_raw_privacy(ids["ev_pub"], "local_only")
        hydrated.clear()
        revoked = export_mobile_snapshot(store, out)
        assert revoked["ok"] is True
        assert "alex-lin.md" in hydrated
        assert not person_path.exists()

        # 5. Hardlink (st_nlink > 1) on dataless file fails 409 without hydrating
        dataless_paths.add(manifest_path)
        hardlink_paths.add(manifest_path)
        hydrated.clear()
        with pytest.raises(HubStoreError, match="Unmanaged or unavailable"):
            export_mobile_snapshot(store, out)
        assert hydrated == []
        hardlink_paths.discard(manifest_path)

        # 6. Offline / failed materialization on changed owned file fails closed with 409
        dataless_paths.add(manifest_path)
        monkeypatch.setattr(
            mobile_publish,
            "_materialize_owned_cloud_file",
            lambda _p, timeout_seconds=5.0, deadline=None: None,
        )
        with pytest.raises(HubStoreError, match="Unmanaged or unavailable"):
            export_mobile_snapshot(store, out)

        # 7. Unmanaged dataless file (not in local receipt) fails closed with 409 without hydrating
        out2 = fake_icloud_root / "iCloud~test~app" / "Documents" / "Unmanaged"
        out2.mkdir(parents=True)
        unmanaged_mem = out2 / "MEMORY.md"
        unmanaged_mem.write_text("user notes", encoding="utf-8")
        dataless_paths.add(unmanaged_mem)
        called_unmanaged: list[str] = []
        monkeypatch.setattr(
            mobile_publish,
            "_materialize_owned_cloud_file",
            lambda p, timeout_seconds=5.0, deadline=None: called_unmanaged.append(p.name) or None,
        )
        with pytest.raises(HubStoreError, match="Unmanaged or unavailable"):
            export_mobile_snapshot(store, out2)
        assert called_unmanaged == []
    finally:
        store.close()

    # 8. Direct tests for real `_materialize_owned_cloud_file` guards & brctl invocation
    dataless_paths.clear()
    monkeypatch.setattr(mobile_publish, "_materialize_owned_cloud_file", real_materialize)
    outside = tmp_path / "Mobile Documents" / "not_real_icloud.json"
    outside.parent.mkdir(parents=True, exist_ok=True)
    outside.write_text("{}", encoding="utf-8")
    assert mobile_publish._materialize_owned_cloud_file(outside) is None

    target = fake_icloud_root / "iCloud~test~app" / "Documents" / "RawMemory" / "snapshot_manifest.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(mobile_publish, "_resolve_brctl", lambda: "/usr/bin/brctl")

    # 8a. Non-zero brctl exit returns immediately without sleeping 3s
    seen_argv: list[list[str]] = []

    def _fail_brctl(argv, **_kwargs):
        seen_argv.append(argv)
        return subprocess.CompletedProcess(argv, 1, "", "offline")

    monkeypatch.setattr(mobile_publish.subprocess, "run", _fail_brctl)
    dataless_only = {target}
    real_lfs = mobile_publish.local_file_stat
    monkeypatch.setattr(
        mobile_publish,
        "local_file_stat",
        lambda p: None if p in dataless_only else real_lfs(p),
    )
    t0 = time.monotonic()
    assert mobile_publish._materialize_owned_cloud_file(target, timeout_seconds=4.0) is None
    assert (time.monotonic() - t0) < 1.0
    assert seen_argv == [["/usr/bin/brctl", "download", "--", str(target.resolve())]]

    # 8b. Successful brctl hydration materializes target and returns stat
    def _ok_brctl(argv, **_kwargs):
        dataless_only.discard(target)
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(mobile_publish.subprocess, "run", _ok_brctl)
    assert mobile_publish._materialize_owned_cloud_file(target, timeout_seconds=4.0) is not None

    # 8c. Parent directory replaced with symlink during hydration raises 400
    sym_dir = fake_icloud_root / "iCloud~test~app" / "Documents" / "SymDir"
    sym_target = tmp_path / "escape_dir"
    sym_target.mkdir()
    sym_dir.symlink_to(sym_target)
    sym_file = sym_dir / "snapshot_manifest.json"
    with pytest.raises(HubStoreError, match="symlink"):
        mobile_publish._materialize_owned_cloud_file(sym_file, timeout_seconds=1.0)



