"""Local profile review keeps source permissions and freshness independent of owner consent."""

import pytest
from fastapi.testclient import TestClient

from context_eval.workbench import create_workbench_app
from context_hub.models import now_ms
from context_hub.store import HubStore

REF = "ev_profile_source"
PROJECT = "weekend"
ENDPOINT = "/api/memory/profile-review"
OLD = "只在周六上午整理读书笔记"
NEW = "现在改在周日上午整理读书笔记"
USER = {"kind": "self", "key": "self"}
TEAM = {"kind": "project", "key": PROJECT}


@pytest.fixture
def owner(tmp_path):
    store = HubStore(tmp_path)
    t = now_ms()
    store.ingest_event(dict(
        id=REF, source="voice", actor="self", kind="transcript_segment", project=PROJECT,
        t_start=t-5000, t_end=t, content={"text": OLD}, privacy={"tier": "shareable"},
        provenance={"connector": "fixture", "source_id": "fixture:1"},
    ))
    store.upsert_user_profile(dict(
        static_traits=[OLD, "只读纸书"],
        dynamic_focus=[dict(text="列书单", expires_at=t+86000000, updated_at=t)],
        updated_by="daily", evidence_ids=[REF],
    ))
    store.upsert_project_profile(dict(
        project=PROJECT, display_name="阅读", summary=OLD, tech_notes=["个人笔记"], domains=["example.org"],
        status_pointers=[dict(label="进度", how_to_check="查看章节表")],
        evidence_ids=[REF], updated_by="daily",
    ))
    store.verify_voice_transcript(REF, verified_text=NEW)
    with TestClient(create_workbench_app(tmp_path, enable_plugin_scheduler=False)) as client:
        yield client, store
    store.close()


def inspect(client, params):
    result = client.get(ENDPOINT, params=params)
    assert result.status_code == 200
    assert "no-store" in result.headers["cache-control"]
    return result.json()


def prepare(client, params):
    data = inspect(client, params)
    assert data["can_confirm"] and data["fields"]
    assert NEW in str(data["evidence"]) and OLD not in str(data["evidence"])
    assert OLD in str(data["fields"])
    return {
        **params, "confirmed": True, "fingerprint": data["fingerprint"],
        "values": [v["value"].replace(OLD, NEW) for v in data["fields"]],
    }


@pytest.mark.parametrize("target", [USER, TEAM])
def test_owner_can_correct_exact_profile_and_keep_provenance(owner, target):
    client, store = owner
    atlas = client.get("/api/memory/atlas").json()
    assert atlas["user_profile"]["needs_review"]
    assert atlas["project_profiles"][PROJECT]["needs_review"]
    for mode in ("?privacy=agent", "?redact_preview=true", "?privacy=shareable"):
        response = client.get("/api/memory/atlas" + mode).json()
        assert response["user_profile"] is None and PROJECT not in response["project_profiles"]
    before = store.get_user_profile()
    data = prepare(client, target)
    assert client.post(ENDPOINT, json=data).status_code == 200
    assert client.post(ENDPOINT, json=data).status_code == 409
    if target == USER:
        fresh = store.get_user_profile(agent=True)
        assert fresh["static_traits"] == [NEW, "只读纸书"]
        assert fresh["dynamic_focus"] == before["dynamic_focus"]
        assert store.get_project_profile(PROJECT, agent=True) is None
    else:
        fresh = store.get_project_profile(PROJECT, agent=True)
        assert fresh["summary"] == NEW
        assert fresh["domains"] == ["example.org"] and fresh["tech_notes"] == ["个人笔记"]
        assert fresh["status_pointers"] == [{"label": "进度", "how_to_check": "查看章节表"}]
        assert store.get_user_profile(agent=True) is None
    assert fresh["evidence_ids"] == [REF] and not fresh["needs_review"]
    assert fresh["updated_by"] == "owner"


@pytest.mark.parametrize("change", ["edit", "delete", "restrict", "new_owner_edit"])
def test_review_rechecks_every_reference_and_respects_later_edits(owner, change):
    client, store = owner
    review = prepare(client, USER)
    if change == "edit":
        store.verify_voice_transcript(REF, verified_text="改在周一早上读书")
    elif change == "delete":
        store.delete_raw(REF)
    elif change == "restrict":
        store.update_raw_privacy(REF, "local_only")
    else:
        store.upsert_user_profile(dict(static_traits=["去图书馆"], evidence_ids=[REF]))
    assert client.post(ENDPOINT, json=review).status_code in (403, 409)
    if change == "new_owner_edit":
        assert store.get_user_profile(agent=True)["static_traits"] == ["去图书馆"]
    else:
        assert store.get_user_profile(agent=True) is None
    if change in ("delete", "restrict"):
        blocked = inspect(client, USER)
        assert not blocked["can_confirm"]
        assert not blocked["evidence"] and not blocked.get("fingerprint")
        assert NEW not in str(blocked)


def test_no_blanket_approval_or_evidence_substitution(owner):
    client, store = owner
    review = prepare(client, TEAM)
    for patch in (
        {"confirmed": False}, {"confirmed": "true"}, {"evidence_ids": ["ev_other"]},
        {"values": []}, {"key": "wrong"}, {"kind": "self"},
        {"fingerprint": "0" * 64}, {"values": ["sk-" + "a1b2" * 12, *review["values"][1:]]},
    ):
        assert client.post(ENDPOINT, json={**review, **patch}).status_code in (400, 403, 409, 422)
        assert store.get_project_profile(PROJECT, agent=True) is None
    for origin in ("https://example.org", "chrome-extension://" + "b" * 32):
        assert client.post(ENDPOINT, headers={"Origin": origin}, json=review).status_code == 403
    assert store.get_project_profile(PROJECT, agent=True) is None
