"""A requested project stays scoped from a correction through the agent surfaces."""

from __future__ import annotations

import json

import pytest

from context_hub.mcp_server import execute_recall
from context_hub.models import now_ms
from context_hub.remote_mcp import _execute_cloud_tool, build_portable_context_brief
from context_hub.store import HubStore, HubStoreError, _approx_tokens


@pytest.fixture
def hub(tmp_path):
    store = HubStore(tmp_path / "hub")
    try:
        yield store
    finally:
        store.close()


def event(store, key, project="amber-lab"):
    return store.ingest_event(
        {
            "source": "ai_chat",
            "kind": "chat_turn",
            "actor": "self",
            "project": project,
            "episode_id": f"ep_{key[:12]}",
            "t_start": now_ms() - 60_000,
            "content": {"title": key, "text": f"Record the release plan for {key}."},
            "privacy": {"tier": "shareable"},
            "context": {"session_id": key},
            "provenance": {"connector": "fixture", "source_id": key},
        }
    )


def test_implicit_replacement_preserves_project_and_expiry(hub, capsys):
    from context_hub.cli import main

    row = event(hub, "OriginalReceipt")
    expiry = now_ms() + 7200_000
    old = hub.save_manual_memory(
        {
            "kind": "fact",
            "title": "Receipt",
            "body": "OriginalReceipt",
            "project": "amber-lab",
            "scope": "ephemeral",
            "expires_at": expiry,
            "evidence_ids": [row["event"]["id"]],
        }
    )
    assert (
        main(
            [
                "remember",
                "--data-dir",
                str(hub.data_dir),
                "Receipt",
                "--body",
                "RevisedReceipt",
                "--quote",
                "RevisedReceipt",
                "--replace-memory-id",
                old["id"],
                "--dry-run",
                "--json",
            ]
        )
        == 0
    )
    preview = json.loads(capsys.readouterr().out)["would_save"]
    assert preview["project"] == "amber-lab" and preview["expires_at"] == expiry
    assert preview["scope"] == "ephemeral" and len(hub.list_raw()) == 1
    new = hub.remember_from_agent(
        title="Receipt",
        body="RevisedReceipt",
        source_quote="RevisedReceipt",
        replace_memory_id=old["id"],
    )
    assert new["memory"]["project"] == "amber-lab"
    assert new["memory"]["expires_at"] == expiry
    assert new["memory"]["scope"] == "ephemeral"
    assert hub.get_raw(new["auto_created_evidence_id"])["project"] == "amber-lab"
    assert "RevisedReceipt" not in json.dumps(execute_recall(hub, project="cobalt-lab"))
    assert "RevisedReceipt" in json.dumps(execute_recall(hub, project="amber-lab"))


def test_unresolved_project_write_never_creates_global_quote(hub):
    with pytest.raises(HubStoreError, match="project name"):
        hub.remember_from_agent(
            title="Scope", body="Example", project="docs", source_quote="Example"
        )
    assert not hub.list_memories() and not hub.list_raw()


def test_session_index_cloud_and_portable_context_honor_project(hub):
    hub.remember_from_agent(
        title="AmberOnly",
        body="Project rule",
        project="amber-lab",
        source_quote="Project rule",
    )
    hub.upsert_user_profile(
        {
            "dynamic_focus": [
                {"project": "amber-lab", "text": "AmberFocus"},
                {"project": "cobalt-lab", "text": "CobaltFocus"},
            ]
        }
    )
    for project in ("cobalt-lab", "docs"):
        result, error, _, _ = _execute_cloud_tool(
            hub.data_dir, {"scopes": ["memories:read"]}, "recall_memory", {"project": project}
        )
        assert not error
        for rendered in (
            hub.render_hot_memory_index(project=project),
            json.dumps(result),
            json.dumps(build_portable_context_brief(hub.data_dir, project=project, store=hub)),
        ):
            assert "AmberOnly" not in rendered and "AmberFocus" not in rendered
            if project == "cobalt-lab":
                assert "CobaltFocus" in rendered


def test_rendered_budget_counts_pending_labels_and_section_headings(hub):
    for i in range(12):
        event(hub, f"LongTitle{i}-" + "x" * 55)
    for maximum in (400, 500, 700):
        pack = hub.get_context_pack(max_tokens=maximum, agent=True, project="amber-lab")
        actual = _approx_tokens(pack["rendered_markdown"])
        assert pack["episodes"] and actual <= maximum
        assert pack["approx_tokens"] == actual


def test_project_miss_does_not_inject_another_projects_activity(hub):
    other = event(hub, "UnrelatedRelease")
    for project, query in (
        ("empty-lab", None),
        ("empty-lab", "noMatchingEvidence"),
        ("docs", "release plan"),
    ):
        pack = execute_recall(hub, project=project, query=query)
        assert other["event"]["id"] not in json.dumps(pack)
        assert other["episode_id"] not in json.dumps(pack)
        assert "UnrelatedRelease" not in json.dumps(pack)
    assert other["episode_id"] in json.dumps(execute_recall(hub, project="amber-lab"))


def test_long_profiles_do_not_hide_the_only_answer_or_leak_other_focus(hub):
    row = event(hub, "ArchiveProtocol")
    hub.upsert_user_profile(
        {
            "static_traits": ["Brief global fact", *(f"Trait {i} " + "x" * 300 for i in range(12))],
            "dynamic_focus": [
                {"project": "cobalt-lab", "text": "CobaltOnly"},
                {"project": "amber-lab", "text": "AmberOnly"},
            ],
        }
    )
    hub.upsert_project_profile(
        {
            "project": "amber-lab",
            "summary": "project summary",
            "tech_notes": ["technical detail " * 25 for _ in range(9)],
            "evidence_ids": [row["event"]["id"]],
        }
    )
    hub.save_manual_memory(
        {
            "kind": "fact",
            "title": "ArchiveProtocol",
            "body": "Keep the signed receipt",
            "project": "amber-lab",
            "evidence_ids": [row["event"]["id"]],
        }
    )
    pack = execute_recall(hub, project="amber-lab", query="ArchiveProtocol", max_tokens=700)
    assert "CobaltOnly" not in json.dumps(pack)
    assert "AmberOnly" in pack["rendered_markdown"]
    assert "Brief global fact" in pack["rendered_markdown"]
    assert "Keep the signed receipt" in pack["rendered_markdown"]
    assert pack["approx_tokens"] <= 700
    assert pack["project_profile"] == pack["project_profiles"][0]
    assert len(pack["project_profile"]["tech_notes"]) < 9
    assert len(hub.get_project_profile("amber-lab")["tech_notes"]) == 9
