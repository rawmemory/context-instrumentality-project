"""Unit & negative-regression tests for REC-114 (ingestion/outbound hygiene) & REC-115 (Wiki-First v6)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from context_collectors.ai_chat.parsers import (
    is_human_visible_turn,
    sanitize_turn_text,
    unwrap_question_reply_envelope,
)
from context_hub.mcp_server import _redact_expanded_payload
from context_hub.privacy import detect_outbound_sensitive, redact_sensitive_text
from context_hub.project_resolver import project_from_path
from context_hub.wiki_v6 import (
    compute_file_sha256,
    is_garbled_or_duplicate_ocr,
    lint_wiki_v6,
    render_memory_md_v6,
    run_stage1_prescreen,
    safe_write_wiki_card,
)


def _init_mini_hub_db(db_path: Path) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE raw_events (
            id TEXT PRIMARY KEY,
            source TEXT NOT NULL,
            actor TEXT,
            project TEXT,
            kind TEXT NOT NULL,
            privacy_tier TEXT NOT NULL,
            t_start INTEGER NOT NULL,
            title TEXT,
            body_text TEXT,
            event_json TEXT,
            deleted INTEGER DEFAULT 0
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE decisions (
            id TEXT PRIMARY KEY,
            status TEXT NOT NULL
        )
        """
    )
    # 2026-12-01..02 UTC+8 timestamps in ms
    t1 = 1796090400000
    t2 = 1796176800000
    rows = [
        ("ev_01AAAAAAAAAAAAAAAAAAAAAAAA", "ai_chat", "self", "alpha-app", "chat_turn", "shareable", t1, "t", "帮我把核心流程跑通并真机验证", "{}", 0),
        ("ev_01AAAAAAAAAAAAAAAAAAAAAAAB", "ai_chat", "self", "alpha-app", "chat_turn", "shareable", t2, "t", "继续推进并跑回归测试", "{}", 0),
        ("ev_01AAAAAAAAAAAAAAAAAAAAAAAC", "ai_chat", "self", "alpha-app", "chat_turn", "shareable", t2 + 1000, "t", "再看下输出是否简洁", "{}", 0),
        # Automation cron pseudo-self must be excluded from human stats & projects
        ("ev_01AAAAAAAAAAAAAAAAAAAAAAAD", "ai_chat", "self", "cron-ghost", "chat_turn", "shareable", t1, "t", "Automation: daily radar digest", "{}", 0),
        ("ev_01AAAAAAAAAAAAAAAAAAAAAAAE", "ai_chat", "self", "cron-ghost", "chat_turn", "shareable", t2, "t", "Automation: daily radar digest", "{}", 0),
        # Vault redacted receipt must be included safely
        ("ev_01AAAAAAAAAAAAAAAAAAAAAAAF", "vault", "system", None, "vault_receipt", "redacted", t2, "Vault Pointer [self]: profile", "Encrypted record vrec_self_profile stored in Vault.", "{}", 0),
        # local_only must NEVER be included or cited
        ("ev_01AAAAAAAAAAAAAAAAAAAAAAAG", "chat", "self", None, "msg", "local_only", t2, "private", "strictly local private text", "{}", 0),
        # Shareable row containing synthetic secret for linter negative test
        ("ev_01AAAAAAAAAAAAAAAAAAAAAAAH", "ai_chat", "self", "alpha-app", "chat_turn", "shareable", t2, "leak", "token sk-syntheticSecretKey1234567890", "{}", 0),
        # GitHub star noise must be rejected by project gate
        ("ev_01AAAAAAAAAAAAAAAAAAAAAAAI", "dev.github", "owner", "external-star-repo", "github_star", "shareable", t1, "Starred external/repo", "starred", '{"kind": "github_star"}', 0),
    ]
    conn.executemany(
        "INSERT INTO raw_events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows
    )
    conn.execute("INSERT INTO decisions VALUES ('dec_01DDDDDDDDDDDDDDDDDDDDDDDD', 'active')")
    conn.commit()
    conn.close()


def test_rec114_generic_dir_stopwords() -> None:
    assert project_from_path("/Users/demo/Documents/application") is None
    assert project_from_path("/Users/demo/Documents/post") is None
    assert project_from_path("/Users/demo/Documents/posts") is None
    assert project_from_path("/Users/demo/Documents/reviews") is None


def test_rec114_ai_chat_automation_filter_and_question_unwrap() -> None:
    assert not is_human_visible_turn("user", "Automation: 每日产品雷达\nAutomation ID: daily")
    assert not is_human_visible_turn("user", "A background task completed.")
    assert is_human_visible_turn("user", "帮我验证一下这个接口")

    envelope = (
        "<send_user_message_question_reply>\n"
        + json.dumps(
            [
                {
                    "questionItemId": "q1",
                    "question": "主要体验选哪一种？",
                    "answer": "对话优先，由系统按需调用工具",
                }
            ],
            ensure_ascii=False,
        )
        + "\n</send_user_message_question_reply>"
    )
    unwrapped = unwrap_question_reply_envelope(envelope)
    assert "Q: 主要体验选哪一种？" in unwrapped
    assert "A: 对话优先，由系统按需调用工具" in unwrapped
    assert "<send_user_message_question_reply>" not in unwrapped

    cleaned, was_filtered = sanitize_turn_text("user", envelope)
    assert was_filtered is True
    assert "对话优先" in cleaned

    cron_cleaned, _ = sanitize_turn_text("user", "Automation: daily task")
    assert cron_cleaned == ""


def test_rec114_outbound_redaction_and_expand_payload() -> None:
    sample = (
        "key=sk-syntheticKey0123456789abcd, ip=192.168.1.42, "
        "mail=demo.user@example.com, phone=13800138000, "
        "uscc=91440300MA5ABCDEFG, 解锁口令: demoPass99"
    )
    tags = detect_outbound_sensitive(sample)
    for expected in ("openai_key", "private_ip", "email", "cn_mobile", "cn_uscc", "unlock_passcode"):
        assert expected in tags

    redacted, matched = redact_sensitive_text(sample)
    assert "sk-synthetic" not in redacted
    assert "192.168.1.42" not in redacted
    assert "demo.user@example.com" not in redacted
    assert "13800138000" not in redacted
    assert "91440300MA5ABCDEFG" not in redacted
    assert "demoPass99" not in redacted
    assert len(matched) >= 6

    payload = {
        "kind": "raw",
        "record": {
            "body_text": "send to user@example.com from 10.0.0.8",
            "full_content": {"text": "api_key: AbCdEfGhIjKlMnOpQrStUvWxYz012345"},
        },
        "exchange_window": [{"body_text": "call 13912345678"}],
    }
    cleaned = _redact_expanded_payload(payload)
    assert "user@example.com" not in cleaned["record"]["body_text"]
    assert "10.0.0.8" not in cleaned["record"]["body_text"]
    assert "AbCdEfGhIjKlMnOpQrStUvWxYz012345" not in cleaned["record"]["full_content"]["text"]
    assert "13912345678" not in cleaned["exchange_window"][0]["body_text"]
    assert "email" in cleaned["outbound_redacted_tags"]
    assert "cn_mobile" in cleaned["outbound_redacted_tags"]


def test_rec114_ocr_garble_and_duplicate_filter() -> None:
    seen: set[str] = set()
    bad, reason = is_garbled_or_duplicate_ocr("这是一段清晰的正常聊天记录内容", seen)
    assert not bad and reason == "clean"
    seen.add("这是一段清晰的正常聊天记录内容")

    bad_dup, reason_dup = is_garbled_or_duplicate_ocr("这是一段清晰的正常聊天记录内容", seen)
    assert bad_dup and reason_dup == "duplicate_frame"

    bad_slide, reason_slide = is_garbled_or_duplicate_ocr("前缀 这是一段清晰的正常聊天记录内容 后缀", seen)
    assert bad_slide and reason_slide == "sliding_duplicate"

    bad_frag, reason_frag = is_garbled_or_duplicate_ocr("永 健 後 汤 忆 給 福 乳 的", seen)
    assert bad_frag and reason_frag == "fragmented_ocr"


def test_rec115_stage1_prescreen_and_linter_v6(tmp_path: Path) -> None:
    db = tmp_path / "hub.sqlite3"
    _init_mini_hub_db(db)

    s1 = run_stage1_prescreen(db, as_of_date="2026-12-03")
    # 7 shareable + 1 vault redacted = 8 scanned (1 local_only excluded)
    assert s1["total_events_scanned"] == 8
    assert len(s1["vault_redacted_pointers"]) == 1
    assert s1["communication_fingerprint"]["pure_human_ai_turns"] == 4
    assert s1["communication_fingerprint"]["excluded_pseudo_self"].get("automation_cron") == 2
    q_projs = [p["project"] for p in s1["project_membership_gate"]["qualified_projects"]]
    assert "alpha-app" in q_projs
    assert "cron-ghost" not in q_projs
    assert "external-star-repo" not in q_projs

    # Build a clean minimalist v6 Wiki
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    (wiki / "user_style.md").write_text(
        "---\n"
        "name: 短指令风格\n"
        "description: 偏好简洁直白的中文短指令\n"
        "type: user\n"
        "status: confirmed\n"
        'as_of: "2026-12-03"\n'
        "sources:\n"
        "  - ev_01AAAAAAAAAAAAAAAAAAAAAAAA\n"
        "---\n\n"
        "偏好直接清晰的中文短指令。\n\n"
        "**Why:** 提高协作效率。\n"
        "**How to apply:** 回复保持简洁。\n",
        encoding="utf-8",
    )
    (wiki / "reference_vault_catalog.md").write_text(
        "---\n"
        "name: Vault 安全目录\n"
        "description: 托管高敏基础资料的安全指针\n"
        "type: reference\n"
        "status: confirmed\n"
        'as_of: "2026-12-03"\n'
        "decision_refs:\n"
        "  - dec_01DDDDDDDDDDDDDDDDDDDDDDDD\n"
        "sources:\n"
        "  - ev_01AAAAAAAAAAAAAAAAAAAAAAAF\n"
        "---\n\n"
        "高敏资料已通过安全指针托管在本地 Vault。\n",
        encoding="utf-8",
    )
    (wiki / "MEMORY.md").write_text(render_memory_md_v6(wiki), encoding="utf-8")

    ok_res = lint_wiki_v6(wiki, db)
    assert ok_res["ok"], ok_res["errors"]
    assert ok_res["channels_covered"] == 2
    assert ok_res["verified_clean_sources"] == 2
    assert ok_res["verified_active_decisions"] == 1
    assert ok_res["warnings"] == []

    # Negative tests: bureaucratic ID + raw ev_... in body + local_only + sensitive L0 + drift
    (wiki / "user_bad.md").write_text(
        "---\n"
        "name: 坏样本\n"
        "description: 触发多项门禁\n"
        "type: user\n"
        "status: confirmed\n"
        'as_of: "2026-12-03"\n'
        "sources:\n"
        "  - ev_01AAAAAAAAAAAAAAAAAAAAAAAG\n"
        "  - ev_01AAAAAAAAAAAAAAAAAAAAAAAH\n"
        "---\n\n"
        "- UP-01 强实证风格，来源 ev_01AAAAAAAAAAAAAAAAAAAAAAAA，见 [坏链](nope.md)。\n",
        encoding="utf-8",
    )
    bad_res = lint_wiki_v6(wiki, db)
    assert not bad_res["ok"]
    joined = " | ".join(bad_res["errors"])
    for expected in (
        "BUREAUCRATIC_ID_IN_BODY",
        "RAW_EVIDENCE_ID_IN_BODY",
        "PLATITUDE_IN_USER_CARD",
        "BROKEN_LINK",
        "DISALLOWED_PRIVACY_TIER",
        "SENSITIVE_L0_SOURCE",
        "MEMORY_MD_PROJECTION_DRIFT",
    ):
        assert expected in joined, f"Expected {expected} in {joined}"

    # Obsidian concurrent edit protection
    card = wiki / "user_style.md"
    base_sha = compute_file_sha256(card)
    assert base_sha is not None
    # Simulate human editing in Obsidian
    card.write_text(card.read_text(encoding="utf-8") + "\n人工补充一行\n", encoding="utf-8")
    res_conflict = safe_write_wiki_card(card, "auto overwrite", expected_base_sha256=base_sha)
    assert res_conflict["written"] is False
    assert res_conflict["conflict_preserved"] is True
    assert "人工补充一行" in card.read_text(encoding="utf-8")
