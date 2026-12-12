"""Tests for audio narrative L0 quote fidelity gate, ambient-media filter & timeline builder (REC-220)."""

from __future__ import annotations

from context_hub.audio_narrative import (
    build_fallback_timeline_days,
    classify_ambient_media_signal,
    validate_and_filter_timeline_day,
    verify_moment_quote_in_l0,
)


def test_verbatim_quote_fidelity_gate_exact_and_hallucination() -> None:
    l0 = "我觉得我们先做进 Record for Agent 2.0 版本，底层模块化留退路。"
    ok, reason = verify_moment_quote_in_l0("“我们先做进 Record for Agent 2.0 版本”", l0)
    assert ok is True
    assert reason == "exact_normalized_substring"

    bad_ok, bad_reason = verify_moment_quote_in_l0("我们一定要立刻拆分两个独立 App", l0)
    assert bad_ok is False
    assert bad_reason == "quote_not_found_in_l0"


def test_ambient_media_filter_catches_broadcast_and_keeps_real_conversation() -> None:
    podcast = {
        "body_text": "欢迎收听本期节目，喜欢的朋友记得点赞关注一键三连，接下来请听嘉宾分享。",
        "context": {"speech_ratio": 0.6},
    }
    res_pod = classify_ambient_media_signal(podcast)
    assert res_pod["is_low_signal"] is True
    assert res_pod["category"] == "ambient_media"

    # If user is explicitly present (multi-factor diarization), do not blindly discard
    user_talking = {
        "body_text": "我刚刚听播客说欢迎收听本期节目，其实这个方案挺有启发。",
        "context": {"speech_ratio": 0.4, "self_speaker_present": True},
    }
    res_user = classify_ambient_media_signal(user_talking)
    assert res_user["is_low_signal"] is False

    silence = {"body_text": "嗯", "context": {"speech_ratio": 0.02}}
    assert classify_ambient_media_signal(silence)["is_low_signal"] is True


def test_validate_timeline_drops_private_evidence_and_strips_hallucinated_quote() -> None:
    l0_map = {"ev_public_1": "下周三之前把移动端导出接口和单测全部补齐。"}
    doc = {
        "date": "2026-12-11",
        "scenes": [
            {
                "scene_id": "scn_1",
                "title": "下午工位",
                "moments": [
                    {
                        "moment_id": "m1",
                        "time_label": "14:10",
                        "headline": "补齐导出接口",
                        "summary": "计划下周三前完成导出接口和单测。",
                        "verbatim_quote": "下周三之前把移动端导出接口和单测全部补齐",
                        "evidence_id": "ev_public_1",
                    },
                    {
                        "moment_id": "m2",
                        "time_label": "14:15",
                        "headline": "编造金句测试",
                        "summary": "模型编造了一句未说过的原话。",
                        "verbatim_quote": "这句根本没在原文里出现过",
                        "evidence_id": "ev_public_1",
                    },
                    {
                        "moment_id": "m3",
                        "time_label": "14:20",
                        "headline": "私密对话",
                        "summary": "引用了未出现在共享 L0 中的私密证据。",
                        "verbatim_quote": "私密内容",
                        "evidence_id": "ev_local_only_999",
                    },
                ],
            }
        ],
    }

    cleaned, stats = validate_and_filter_timeline_day(doc, l0_map)
    assert stats["moments_dropped_private_or_missing"] == 1
    assert stats["quotes_verified"] == 1
    assert stats["quotes_stripped_unfaithful"] == 1
    moments = cleaned["scenes"][0]["moments"]
    assert len(moments) == 2
    assert moments[0]["verbatim_quote"] == "下周三之前把移动端导出接口和单测全部补齐"
    assert moments[1]["verbatim_quote"] is None


def test_fallback_timeline_clusters_by_time_gap_and_location() -> None:
    base = 1_796_958_000_000  # 2026-12-11 morning
    events = [
        {
            "id": "ev_1",
            "source_id": "seg-1",
            "t_start": base,
            "t_end": base + 60_000,
            "body_text": "早起讨论一下今天的功能排期和优先级。",
            "privacy_tier": "shareable",
            "context": {
                "time_zone": "Asia/Shanghai",
                "coarse_location_label": "家",
                "audio_relative_path": "Recordings/2026-12-11/1.m4a",
            },
        },
        {
            "id": "ev_2",
            "source_id": "seg-2",
            "t_start": base + 300_000,  # 5 min later, location changed -> new scene
            "t_end": base + 360_000,
            "body_text": "到公司之后先跑一遍全量单测再合并。",
            "privacy_tier": "shareable",
            "context": {
                "time_zone": "Asia/Shanghai",
                "coarse_location_label": "公司",
                "audio_relative_path": "Recordings/2026-12-11/2.m4a",
            },
        },
        {
            "id": "ev_priv",
            "source_id": "seg-3",
            "t_start": base + 400_000,
            "t_end": base + 460_000,
            "body_text": "私密内容绝不可进入时间线。",
            "privacy_tier": "local_only",
            "context": {"time_zone": "Asia/Shanghai"},
        },
    ]
    days = build_fallback_timeline_days(events)
    assert len(days) == 1
    doc = next(iter(days.values()))
    assert len(doc["scenes"]) == 2
    assert doc["scenes"][0]["location_hint"] == "家"
    assert doc["scenes"][1]["location_hint"] == "公司"
    all_ev_ids = [m["evidence_id"] for s in doc["scenes"] for m in s["moments"]]
    assert all_ev_ids == ["ev_1", "ev_2"]
