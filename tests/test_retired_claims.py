"""Owner retraction retires a claim, without destroying its sources or audit history."""

from __future__ import annotations

import datetime as dt

import pytest
from fastapi.testclient import TestClient

from context_eval.workbench import create_workbench_app
from context_hub.mcp_server import execute_expand, execute_recall
from context_hub.models import now_ms
from context_hub.store import HubStore, HubStoreError


@pytest.fixture
def retired(tmp_path):
    store = HubStore(tmp_path / "store")
    now = now_ms()
    seq = store.ingest_event(
        {
            "source": "ai_chat",
            "actor": "self",
            "kind": "chat_turn",
            "t_start": now,
            "project": "review",
            "content": {"text": "We discussed the changes with the editor."},
            "privacy": {"tier": "shareable"},
            "provenance": {"source_id": "one", "connector": "fixture"},
        },
        write_l0=False,
        sync_md=False,
    )
    ref, episode = seq["event"]["id"], seq["episode_id"]
    old = "RetiredMarigoldChoice"
    current = "ValidHyacinthChoice"
    result = store.commit_curation_batch(
        {
            "curator_agent": "fixture",
            "memories": [
                dict(title=t, body=f"Policy {t}", project="review", evidence_ids=[ref])
                for t in (old, current)
            ],
            "decisions": [
                dict(
                    topic=t,
                    statement=f"Policy {t}",
                    project="review",
                    evidence_ids=[ref],
                    valid_at=now,
                )
                for t in (old, current)
            ],
        },
        sync_md=False,
    )["committed"]
    mem, dec = result["memories"][0], result["decisions"][0]
    store.sync_markdown_for_episode(episode)
    day = dt.datetime.fromtimestamp(now / 1000, tz=dt.UTC).date().isoformat()
    store.sync_markdown_for_day(day)
    store.sync_markdown_for_project("review")
    store.sync_markdown_memory_layer()
    assert old in str(execute_expand(store, item_id=dec))
    store.delete_memory(mem)
    store.retract_decision(dec, reason="invalid")
    try:
        yield store, old, current, mem, dec, ref
    finally:
        store.close()


def test_retracted_decision_unavailable_for_mcp_expand_even_with_an_old_handle(retired):
    store, old, current, mem, dec, ref = retired
    with pytest.raises(HubStoreError, match="not found"):
        execute_expand(store, item_id=dec)
    assert old not in str(store.list_decisions(agent=True))
    assert old not in str(execute_recall(store, query="Policy", project="review"))
    assert current in str(store.list_decisions(agent=True))
    assert old in str(store.list_decisions(agent=False))
    assert "editor" in str(execute_expand(store, item_id=ref))


@pytest.mark.parametrize("folder", ["projects", "daily", "episodes"])
def test_retraction_updates_previous_materializations_and_leaves_siblings(retired, folder):
    store, old, current, *_ = retired
    files = (store.data_dir / "markdown" / folder).rglob("*.md")
    text = "\n".join(f.read_text() for f in files)
    assert current in text
    assert old not in text


@pytest.mark.parametrize("page", ["memory", "decision", "inventory", "flow", "raw"])
def test_owner_can_audit_but_agent_cannot_restore_retired_content_via_inactive_filters(
    retired, page
):
    store, old, current, mem, dec, ref = retired
    with TestClient(create_workbench_app(store.data_dir, enable_plugin_scheduler=False)) as client:
        own = client.get("/api/memory/atlas", params={"include_inactive": True})
        assert own.status_code == 200 and old in own.text
        for scope in [{"privacy": "agent"}, {"redact_preview": True}]:
            if page in ("memory", "decision"):
                key = mem if page == "memory" else dec
                detail = client.get(
                    f"/api/memory/provenance/{key}", params={**scope, "target_kind": page}
                )
                assert detail.status_code == 404
                graph = client.get(
                    "/api/memory/graph",
                    params={**scope, "mode": "ego", "focus_id": key, "include_dismissed": True},
                )
                assert graph.status_code == 404
            else:
                if page == "inventory":
                    result = client.get(
                        "/api/memory/atlas", params={**scope, "include_inactive": True}
                    )
                elif page == "raw":
                    result = client.get(
                        "/api/memory/graph",
                        params={**scope, "mode": "ego", "focus_id": ref, "include_dismissed": True},
                    )
                else:
                    result = client.get(
                        "/api/memory/graph", params={**scope, "include_dismissed": True}
                    )
                assert result.status_code == 200 and current in result.text
                assert all(x not in result.text for x in (old, mem, dec))


def test_owner_restore_returns_the_decision_to_already_generated_pages(retired):
    store, old, current, mem, dec, _ = retired
    with TestClient(create_workbench_app(store.data_dir, enable_plugin_scheduler=False)) as client:
        assert client.post(f"/api/memory/{dec}/wake").json()["restored"]
        assert old in str(execute_expand(store, item_id=dec))
        for folder in ("daily", "episodes"):
            docs = (store.data_dir / "markdown" / folder).rglob("*.md")
            assert old in "\n".join(p.read_text() for p in docs)


@pytest.mark.parametrize("path", ["agent", "atlas", "graph", "detail", "raw", "project"])
def test_supersession_keeps_history_but_hides_pointers_to_withdrawn_successors(retired, path):
    store, old, current, mem, dec, ref = retired
    prior = next(d for d in store.list_decisions() if d["topic"] == current)["id"]
    new = store.correct_decision(prior, statement="New wording", evidence_ids=[ref])["id"]
    assert execute_expand(store, item_id=prior)["record"]["superseded_by"] == new
    store.retract_decision(new)
    assert store.expand(prior, agent=False)["record"]["superseded_by"] == new
    if path == "agent":
        assert execute_expand(store, item_id=prior)["record"]["superseded_by"] is None
        assert new not in str(store.list_decisions(agent=True))
    elif path == "project":
        docs = (store.data_dir / "markdown" / "projects").glob("*.md")
        project = "\n".join(x.read_text() for x in docs)
        assert current in project and new not in project
    else:
        with TestClient(
            create_workbench_app(store.data_dir, enable_plugin_scheduler=False)
        ) as client:
            where = {
                "graph": "/api/memory/graph?mode=ego&focus_id=" + prior,
                "atlas": "/api/memory/atlas?include_inactive=true",
                "detail": f"/api/memory/provenance/{prior}?target_kind=decision",
                "raw": f"/api/memory/provenance/{ref}?target_kind=raw",
            }[path]
            result = client.get(where + "&privacy=agent")
            assert result.status_code == 200 and current in result.text
            assert new not in result.text


def test_auto_update_refreshes_old_and_new_days_and_never_revives_retired_evidence(retired):
    from context_hub.dream_backfill import _reconcile_rebuild_decisions
    from context_hub.models import DecisionCurationIn

    store, old, current, *_ = retired
    statement = "CorrectedVerbatimValue"
    later = now_ms() + 86_400_000
    seq = store.ingest_event(
        dict(
            source="ai_chat",
            actor="self",
            kind="chat_turn",
            t_start=later,
            project="review",
            content={"text": "Later review"},
            context={"session_id": "later"},
            privacy={"tier": "shareable"},
            provenance={"source_id": "two", "connector": "fixture"},
        ),
        write_l0=False,
        sync_md=False,
    )
    new_path = store.sync_markdown_for_episode(seq["episode_id"])
    day = dt.datetime.fromtimestamp(later / 1000, tz=dt.UTC).date().isoformat()
    store.sync_markdown_for_day(day)
    result = _reconcile_rebuild_decisions(
        store,
        new_decisions=[
            DecisionCurationIn(
                project="review",
                topic=current,
                statement=statement,
                valid_at=later,
                evidence_ids=[seq["event"]["id"]],
            )
        ],
        superseded_notes=[],
        curator_agent="fixture",
        allow_local_only=False,
    )
    assert result["updated"] == 1
    markdown = store.data_dir / "markdown"
    assert statement in (markdown / new_path).read_text()
    for folder in ("episodes", "daily"):
        paths = list((markdown / folder).rglob("*.md"))
        assert len(paths) == 2
        content = "\n".join(p.read_text() for p in paths)
        assert content.count(statement) == 1 and f"Policy {current}" not in content
        assert old not in content


def test_retracted_decision_does_not_overwrite_an_owners_independent_note(retired):
    store, _, current, *_ = retired
    own = store.markdown.root / "MEMORY.md"
    own.write_text("# Independent owner note")
    episode = next((store.markdown.root / "episodes").rglob("*.md"))
    episode.write_text("# Author's own note")
    key = next(d for d in store.list_decisions() if d["topic"] == current)["id"]
    store.retract_decision(key)
    assert own.read_text() == "# Independent owner note"
    assert episode.read_text() == "# Author's own note"
