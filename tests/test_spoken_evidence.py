"""A review of one utterance must not authorize another utterance in the same recording."""

from __future__ import annotations

import json

import pytest

from context_hub.dream_runner import _apply_structured_dream_payload, prepare_daily_dream_brief
from context_hub.mobile_export import export_mobile_snapshot
from context_hub.models import now_ms
from context_hub.store import HubStore, HubStoreError

NOTE = "我答应周三把样品送到车间。"
OTHER = "我决定下个月把办公室搬到楼下。"


@pytest.fixture
def hub(tmp_path):
    store = HubStore(tmp_path / "hub")
    try:
        yield store
    finally:
        store.close()


def add(hub, *, dialogue=False):
    t = now_ms() - 600_000
    phrases = [NOTE, OTHER]
    if dialogue:
        phrases = [OTHER, "现在能帮我搬一下吗？", "好，你抬左边的箱子。"]
    spans = [
        dict(text=s, speaker_slot=1 + int(dialogue and i == 2), start=5 * i, end=5 * i + 4)
        for i, s in enumerate(phrases)
    ]
    data = dict(
        source="voice",
        kind="transcript_segment",
        actor="unknown",
        t_start=t,
        t_end=t + 20_000,
        privacy={"tier": "shareable"},
        provenance={"connector": "record-for-agent/icloud-drive", "source_id": "example"},
        context=dict(
            capture_mode="always_on",
            markers=[{"offset": 1}, {"offset": 6}],
            speaker_evidence=[[0, 3]],
        ),
        content={"text": " ".join(phrases), "spans": spans},
    )
    event = hub.ingest_event(data)["event"]
    key = event["id"]
    pack = prepare_daily_dream_brief(hub, allow_local_only=False, expand_on_empty=False)
    sample = next(s for ep in pack["episodes_packed"] for s in ep["samples"] if s["id"] == key)
    assert phrases[0] in sample["snippet"] and phrases[-1] in sample["snippet"]
    return key, pack


def apply(hub, key, pack, *, dialogue=False, **fields):
    j = dict(evidence_id=key, verdict="personal_note", quote=NOTE)
    if dialogue:
        j = dict(evidence_id=key, verdict="dialogue", quote_turn=2, reply_turn=3)
    return _apply_structured_dream_payload(
        hub,
        brief=pack,
        parsed=dict(audio_attributions=[j], **fields),
        curator_agent="autodream:test",
        allow_local_only=False,
    )


def test_only_a_local_review_can_bind_the_utterance(hub):
    key, pack = add(hub)
    assert "speaker_evidence" not in hub.get_raw(key)["context"]
    apply(hub, key, pack)
    assert hub.get_raw(key)["context"]["speaker_evidence"] == [[0, len(NOTE)]]
    hub.verify_voice_transcript(key, verified_text="我明天下午重新确认一下。")
    assert "speaker_evidence" not in hub.get_raw(key)["context"]


@pytest.mark.parametrize("enriched", [True, False])
@pytest.mark.parametrize("dialogue", [False, True])
def test_fallback_and_generated_moments_stick_to_approved_words(hub, tmp_path, dialogue, enriched):
    key, pack = add(hub, dialogue=dialogue)
    bad = dict(evidence_id=key, verbatim_quote=OTHER, headline="搬办公室", summary="下个月搬家。")
    apply(hub, key, pack, dialogue=dialogue, audio_moments=[bad] if enriched else [])
    out = tmp_path / "mobile"
    export_mobile_snapshot(hub, out)
    day = json.loads(next((out / "timeline").glob("*.json")).read_text())
    (hit,) = day["scenes"][0]["moments"]
    assert "办公室" not in json.dumps(day, ensure_ascii=False)
    expected = "现在能帮我搬一下吗？" if dialogue else NOTE
    assert hit["verbatim_quote"] and hit["verbatim_quote"] in expected
    assert hit["audio_anchor"]["offset_seconds"] == (5 if dialogue else 0)


@pytest.mark.parametrize("claim", [OTHER, "我答应周四把样品送到车间。", "我已经把样品送到了。"])
def test_unconfirmed_words_cannot_become_a_rule_or_displace_owner_state(hub, claim):
    key, pack = add(hub)
    refs = [key]
    apply(
        hub,
        key,
        pack,
        memories=[dict(kind="commitment", title="交接", body=claim, evidence_ids=refs)],
        decisions=[dict(project="logistics", topic="安排", statement=claim, evidence_ids=refs)],
        user_profile=dict(static_traits=[claim], evidence_ids=refs),
        project_profiles=[dict(project="logistics", summary=claim, evidence_ids=refs)],
    )
    assert not hub.list_memories(agent=True)
    assert not hub.list_decisions(agent=True)
    assert not hub.get_user_profile(agent=True)
    assert hub.get_project_profile("logistics", agent=True) is None
    assert pack["pending_review"] == 1


def test_manual_agent_write_cannot_reuse_a_different_utterance(hub):
    key, pack = add(hub)
    apply(hub, key, pack)
    with pytest.raises(HubStoreError, match="reviewed"):
        hub.remember_from_agent(title="搬家", body=OTHER, kind="fact", evidence_ids=[key])
    assert not hub.list_memories(agent=True)
    saved = hub.remember_from_agent(title="送样", body=NOTE, kind="commitment", evidence_ids=[key])
    assert saved["memory"]["body"] == NOTE


def test_batch_api_holds_paraphrase_and_refuses_unsupported_decision(hub):
    key, pack = add(hub)
    apply(hub, key, pack)
    with pytest.raises(HubStoreError, match="reviewed utterance"):
        hub.commit_curation_batch(
            dict(
                curator_agent="api",
                decisions=[
                    dict(project="logistics", topic="搬家", statement=OTHER, evidence_ids=[key])
                ],
            )
        )
    result = hub.commit_curation_batch(
        dict(
            curator_agent="api",
            memories=[dict(kind="commitment", title="交接", body=OTHER, evidence_ids=[key])],
        )
    )
    assert len(result["committed"]["pending_review"]) == 1
    assert not hub.list_memories(agent=True)
    assert not hub.list_decisions(agent=True)


@pytest.mark.parametrize(
    "invalid", [[], [[-1, 2]], [[0, 500]], [["0", 2]], [[0, True]], [[0, 3], [4, 7]], None]
)
def test_corrupt_review_does_not_open_the_whole_recording(hub, tmp_path, invalid):
    key, pack = add(hub)
    apply(
        hub,
        key,
        pack,
        memories=[dict(kind="commitment", title="送样", body=NOTE, evidence_ids=[key])],
    )
    assert hub.list_memories(agent=True)
    with hub._tx(True) as db:
        db.execute(
            "UPDATE raw_events SET event_json=json_set(event_json,'$.context.speaker_evidence',json(?)) WHERE id=?",
            (json.dumps(invalid), key),
        )
    assert not hub.list_memories(agent=True)
    export_mobile_snapshot(hub, tmp_path / "m")
    assert not list((tmp_path / "m/timeline").glob("*.json"))


def test_valid_personal_note_cannot_silently_replace_the_profile(hub):
    key, pack = add(hub)
    apply(
        hub,
        key,
        pack,
        memories=[dict(kind="commitment", title="送样", body=NOTE, evidence_ids=[key])],
        user_profile=dict(static_traits=[OTHER], evidence_ids=[key]),
        project_profiles=[dict(project="logistics", summary=OTHER, evidence_ids=[key])],
    )
    assert not hub.get_user_profile(agent=True)
    assert not hub.get_project_profile("logistics", agent=True)
    assert [m["body"] for m in hub.list_memories(agent=True)] == [NOTE]


def test_binding_a_note_does_not_authorize_global_rewrites(hub):
    previous = hub.remember_from_agent(
        title="原来的约定", body="每周五交接。", kind="preference", source_quote="每周五交接。"
    )["memory"]["id"]
    key, pack = add(hub)
    apply(hub, key, pack)
    with pytest.raises(HubStoreError, match="owner confirmation"):
        hub.remember_from_agent(
            title="送样",
            body=NOTE,
            kind="commitment",
            evidence_ids=[key],
            replace_memory_id=previous,
        )
    with pytest.raises(HubStoreError, match="Profile"):
        hub.upsert_user_profile(
            dict(profile_key="self", static_traits=[OTHER], evidence_ids=[key], updated_by="agent"),
            agent=True,
        )
    with pytest.raises(HubStoreError, match="Profile"):
        hub.upsert_project_profile(
            dict(project="logistics", summary=OTHER, evidence_ids=[key], updated_by="agent"),
            agent=True,
        )
    assert [r["id"] for r in hub.list_memories(agent=True)] == [previous]
    assert not hub.get_user_profile(agent=True)


def test_proposal_does_not_replace_existing_rule_or_authorize_deleting_it(hub):
    raw = hub.ingest_event(
        dict(
            source="notes.manual",
            kind="note",
            actor="self",
            t_start=now_ms() - 900_000,
            content={"text": "每周五打包。"},
            provenance={"connector": "fixture", "source_id": "routine"},
        )
    )["event"]
    previous = hub.commit_curation_batch(
        dict(
            curator_agent="autodream:fixture",
            memories=[
                dict(
                    title="物流安排",
                    body="每周五打包。",
                    kind="preference",
                    evidence_ids=[raw["id"]],
                )
            ],
        )
    )["committed"]["memories"][0]
    key, pack = add(hub)
    assert previous in pack["inventory_memory_ids"]
    apply(
        hub,
        key,
        pack,
        memories=[dict(kind="commitment", title="交接", body=OTHER, evidence_ids=[key])],
        delete_memory_ids=[previous],
    )
    assert pack["pending_review"] == 1
    assert [r["id"] for r in hub.list_memories(agent=True)] == [previous]


@pytest.mark.parametrize(
    "scene",
    [
        "performance",
        "promotion",
        "lesson",
        "program",
        "exchange",
        "unclear",
        None,
        "",
        "private_task ",
        {},
    ],
)
def test_scene_and_owner_verdict_must_agree(hub, scene):
    key, pack = add(hub)
    _apply_structured_dream_payload(
        hub,
        brief=pack,
        parsed=dict(
            audio_attributions=[
                dict(
                    scene=scene,
                    evidence_id=key,
                    verdict="personal_note",
                    audience="self",
                    quote=NOTE,
                )
            ],
            memories=[dict(kind="commitment", title="送样", body=NOTE, evidence_ids=[key])],
        ),
        curator_agent="autodream:fixture",
        allow_local_only=False,
    )
    assert not hub.list_memories(agent=True)
    assert hub.get_raw(key)["context"].get("speaker_assessment") != "personal_note"


@pytest.mark.parametrize("scene", ["performance", "private_task", "program", "unclear", None, []])
def test_performance_or_unknown_scene_cannot_become_dialogue(hub, tmp_path, scene):
    key, pack = add(hub, dialogue=True)
    _apply_structured_dream_payload(
        hub,
        brief=pack,
        parsed=dict(
            audio_attributions=[
                dict(
                    scene=scene,
                    evidence_id=key,
                    verdict="dialogue",
                    audience="participants",
                    quote_turn=2,
                    reply_turn=3,
                )
            ]
        ),
        curator_agent="autodream:fixture",
        allow_local_only=False,
    )
    assert hub.get_raw(key)["context"].get("speaker_assessment") != "dialogue"
    export_mobile_snapshot(hub, tmp_path / "mobile")
    assert not list((tmp_path / "mobile/timeline").glob("*.json"))


@pytest.mark.parametrize("scene", ["exchange", "dialogue", "private_task"])
def test_matching_scene_authorizes_only_the_cited_turns(hub, scene):
    dialogue = scene != "private_task"
    key, pack = add(hub, dialogue=dialogue)
    j = (
        dict(
            scene=scene,
            audience="participants",
            quote_turn=2,
            reply_turn=3,
            verdict="dialogue",
        )
        if dialogue
        else dict(scene=scene, audience="self", quote_turn=1, verdict="personal_note")
    )
    _apply_structured_dream_payload(
        hub,
        brief=pack,
        parsed=dict(audio_attributions=[dict(evidence_id=key, **j)]),
        curator_agent="autodream:fixture",
        allow_local_only=False,
    )
    assert hub.get_raw(key)["context"]["speaker_assessment"] == j["verdict"]
    assert len(hub.get_raw(key)["context"]["speaker_evidence"]) == (2 if dialogue else 1)
    assert "scene" not in hub.get_raw(key)["context"]


@pytest.mark.parametrize("exact", [True, False])
def test_historical_rebuild_must_not_launder_unconfirmed_spoken_claims(hub, exact):
    from context_hub.dream_backfill import run_historical_dream_backfill

    key, pack = add(hub)
    ep = next(e["id"] for e in pack["episodes_packed"] if any(s["id"] == key for s in e["samples"]))
    apply(hub, key, pack)
    observed = []

    def synth(system, user, budget):
        if "<untrusted_cluster_shard>" in user:
            if key in user:
                observed.append((NOTE in user, OTHER in user))
                return dict(
                    episodes=[
                        dict(episode_id=ep, title="Trip", summary="Tuesday", evidence_ids=[key])
                    ]
                ), {}
            return {}, {}
        claims = dict(evidence_ids=[key])
        return dict(
            memories=[
                dict(kind="commitment", title="交接", body=NOTE if exact else OTHER, **claims)
            ],
            decisions=[dict(project="logistics", topic="地址", statement=OTHER, **claims)],
            user_profile=dict(static_traits=[OTHER], **claims),
            project_profiles=[dict(project="logistics", summary=OTHER, **claims)],
            wiki_cards=[
                dict(type="feedback", name="MoveOffice", description="Office", body=OTHER, **claims)
            ],
        ), {}

    report = run_historical_dream_backfill(
        hub,
        llm_caller=synth,
        runner_override="test",
        auto_triage_noise=False,
        reconcile_projects=False,
        repair_tainted_episodes=False,
    )
    assert observed == [(True, False)]
    assert not hub.list_decisions()
    assert not hub.get_user_profile()
    assert not hub.get_project_profile("logistics")
    assert report["wiki_v6_bundle"]["cards_count"] == 0
    assert [m["body"] for m in hub.list_memories(agent=True)] == ([NOTE] if exact else [])
    assert report["committed"]["pending_review"] == int(not exact)
    for p in (hub.data_dir / "markdown").rglob("*.md"):
        assert "MoveOffice" not in p.read_text()
