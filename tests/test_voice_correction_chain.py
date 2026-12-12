"""Corrections change active truth while preserving the owner's original recording."""

import json

import pytest

from context_hub.mcp_server import execute_expand
from context_hub.mobile_export import export_mobile_snapshot
from context_hub.models import now_ms
from context_hub.store import HubStore, HubStoreError

OLD = "旧说法是周三去鹭岛开会"
NEW = "已改为周四去鹭岛开会"
ID = "ev_session_one"
EP = "ep_session_one"
PROJECT = "island-review"


def payload():
    return dict(
        id=ID, source="voice", actor="self", project=PROJECT, kind="transcript_segment",
        t_start=now_ms()-4000, t_end=now_ms(), episode_id=EP,
        content={"title": OLD, "text": OLD, "transcript": OLD},
        context={"asr_engine": "test-local", "transcript_status": "machine_asr",
                 "transcript_segments": [{"start_ms": 20, "text": OLD}]},
        privacy={"tier": "shareable"},
        provenance={"connector": "fixture", "source_id": "voice-item"},
    )


@pytest.fixture
def voice(tmp_path):
    store = HubStore(tmp_path / "demo")
    store.ingest_event(payload())
    store.commit_curation_batch(dict(
        curator_agent="local-test",
        episodes=[dict(episode_id=EP, title=OLD, summary=OLD, evidence_ids=[ID])],
        memories=[dict(title="Meeting", kind="commitment", project=PROJECT, body=OLD, evidence_ids=[ID])],
        decisions=[dict(project=PROJECT, topic="Meeting day", statement=OLD, evidence_ids=[ID])],
    ))
    store.upsert_project_profile(dict(project=PROJECT, summary=OLD, evidence_ids=[ID], updated_by="agent"))
    store.upsert_user_profile(dict(static_traits=[OLD], evidence_ids=[ID], updated_by="agent"))
    try:
        yield store
    finally:
        store.close()


def test_verified_content_hash_and_mcp_disclosure(voice):
    original = voice.get_raw(ID)
    edited = voice.verify_voice_transcript(ID, verified_text=NEW)
    assert edited["context"]["raw_asr_transcript"] == OLD
    assert edited["content_hash"] != original["content_hash"]
    assert edited["provenance"]["content_hash"] == edited["content_hash"]
    assert edited["body_text"] == NEW
    out = execute_expand(voice, item_id=ID)
    assert NEW in str(out) and OLD not in str(out)
    assert out["record"]["transcript_verification"]["has_raw_asr_backup"] is True
    assert OLD in str(voice.get_raw(ID, agent=False))
    assert len(list(voice.raw_log.iter_events())) == 1
    assert list(voice.raw_log.iter_events())[0]["content"]["text"] == OLD


def test_second_delivery_must_not_undo_manual_edit_but_can_withdraw_it(voice):
    edited = voice.verify_voice_transcript(ID, verified_text=NEW)
    stale = payload()
    stale["content"]["text"] += "。"
    stale["provenance"]["content_hash"] = "x" * 64
    voice.ingest_event(stale)
    assert voice.get_raw(ID)["body_text"] == NEW
    assert voice.get_raw(ID)["content_hash"] == edited["content_hash"]
    stale["privacy"] = {"tier": "local_only", "locked": True}
    voice.ingest_event(stale)
    assert voice.get_raw(ID)["body_text"] == NEW
    with pytest.raises(HubStoreError):
        voice.get_raw(ID, agent=True)


def test_one_correction_withholds_old_decision_promises_and_profiles(voice, tmp_path):
    out = tmp_path / "mobile"
    export_mobile_snapshot(voice, out)
    assert any(OLD in p.read_text() for p in out.rglob("*.json"))
    voice.verify_voice_transcript(ID, verified_text=NEW)
    assert not voice.list_decisions(agent=True)
    assert not voice.list_memories(agent=True)
    assert voice.get_user_profile(agent=True) is None
    assert voice.get_project_profile(PROJECT, agent=True) is None
    assert OLD in str(voice.get_project_profile(PROJECT))
    assert OLD not in str(voice.get_project_state(PROJECT))
    ep = voice.get_episode(EP)
    assert ep["status"] == "pending_curation"
    assert not ep["summary"] and ep["title"] == NEW
    for path in voice.markdown.root.rglob("*.md"):
        assert OLD not in path.read_text()
    export_mobile_snapshot(voice, out)
    for path in out.rglob("*"):
        if path.is_file():
            assert OLD.encode() not in path.read_bytes(), path.name
    pack = voice.get_context_pack(query="周四", agent=True, record_usage=False)
    assert NEW in str(pack) and OLD not in str(pack)
    voice.upsert_project_profile(dict(project=PROJECT, summary=NEW, evidence_ids=[ID]))
    voice.upsert_user_profile(dict(static_traits=[NEW], evidence_ids=[ID]))
    assert NEW in str(voice.get_project_profile(PROJECT, agent=True))
    assert NEW in str(voice.get_user_profile(agent=True))


def test_verification_without_edit_preserves_evidence(voice):
    initial = voice.get_raw(ID)
    result = voice.verify_voice_transcript(ID, verified_text=" " + OLD + "\n")
    assert initial["content_hash"] == result["content_hash"]
    assert voice.list_decisions(agent=True)
    assert voice.list_memories(agent=True)
    assert voice.get_project_profile(PROJECT, agent=True)
    assert voice.get_user_profile(agent=True)
    assert voice.get_episode(EP, agent=True)["status"] == "curated"


def test_correction_rechecks_hard_privacy_for_entire_body(voice):
    sample = "sk-" + "abcd09" * 8
    body = "样本 " * 6000 + sample
    result = voice.verify_voice_transcript(ID, verified_text=body)
    assert result["privacy"]["tier"] == "local_only"
    assert result["privacy"]["locked"]
    with pytest.raises(HubStoreError):
        execute_expand(voice, item_id=ID)
    with pytest.raises(HubStoreError):
        voice.update_raw_privacy(ID, "shareable")
    assert sample not in json.dumps(voice.get_context_pack(query="周四", agent=True), ensure_ascii=False)
    assert not voice.list_decisions(agent=True)
    assert not voice.list_memories(agent=True)


def test_archived_card_waits_for_post_correction_review(voice):
    import sqlite3

    from context_hub.mobile_export import _load_shareable_knowledge_cards

    cards = sqlite3.connect(voice.data_dir / "knowledge_cards.sqlite3")
    cards.executescript("""
        CREATE TABLE knowledge_cards(id TEXT, title TEXT, privacy_tier TEXT, status TEXT, updated_at INTEGER);
        CREATE TABLE knowledge_items(card_id TEXT, state TEXT, source_type TEXT, evidence_ids_json TEXT);
    """)
    cards.execute("INSERT INTO knowledge_cards VALUES('card',?,'shareable','archived',?)", (OLD, now_ms()-100))
    cards.execute("INSERT INTO knowledge_items VALUES('card','accepted','voice',?)", (json.dumps([ID]),))
    cards.commit()

    def load():
        with voice._tx(False) as conn:
            return _load_shareable_knowledge_cards(voice.data_dir, conn)

    assert OLD in str(load())
    voice.verify_voice_transcript(ID, verified_text=NEW)
    assert load() == []
    voice.verify_voice_transcript(ID, verified=False)
    assert load() == []
    cards.execute("UPDATE knowledge_cards SET title=?, updated_at=?", (NEW, now_ms()+1))
    cards.commit()
    cards.close()
    assert NEW in str(load())


def daily(voice, brief, parsed):
    from context_hub.dream_runner import _apply_structured_dream_payload

    return _apply_structured_dream_payload(
        voice, brief=brief, parsed=parsed, curator_agent="daily-agent", allow_local_only=False
    )


def brief_for(voice):
    from context_hub.dream_runner import prepare_daily_dream_brief

    brief = prepare_daily_dream_brief(voice, auto_triage_noise=False)
    assert ID in brief["valid_evidence_ids"]
    return brief


def test_daily_payload_cannot_replace_unreviewed_profiles(voice):
    voice.verify_voice_transcript(ID, verified_text=NEW)
    brief = brief_for(voice)
    daily(voice, brief, {
        "summary": "New pending input",
        "user_profile": {"static_traits": [NEW], "evidence_ids": [ID]},
        "project_profiles": [{"project": PROJECT, "summary": NEW, "evidence_ids": [ID]}],
    })
    assert voice.get_project_profile(PROJECT, agent=True) is None
    assert voice.get_user_profile(agent=True) is None
    assert OLD in str(voice.get_project_profile(PROJECT))
    assert OLD in str(voice.get_user_profile())


def test_model_reply_after_second_correction_cannot_restore_stale_data(voice):
    voice.verify_voice_transcript(ID, verified_text=NEW)
    brief = brief_for(voice)
    latest = "刚刚确认，最终会议时间定在周五下午一点钟"
    voice.verify_voice_transcript(ID, verified_text=latest)
    with pytest.raises(RuntimeError, match="evidence changed"):
        daily(voice, brief, {
            "summary": NEW,
            "episodes": [{"episode_id": EP, "title": NEW, "summary": NEW, "evidence_ids": [ID]}],
            "memories": [{"kind": "fact", "title": "Old date", "body": NEW, "evidence_ids": [ID]}],
        })
    assert not voice.list_memories(agent=True)
    assert voice.get_episode(EP)["status"] == "pending_curation"
    assert voice.get_raw(ID)["body_text"] == latest
    for path in voice.markdown.root.rglob("*.md"):
        assert NEW not in path.read_text()
