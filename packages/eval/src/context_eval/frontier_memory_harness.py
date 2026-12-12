"""FrontierMemory (letta-ai/frontiermemory) Harbor memory generation adapter.

Provides:
1. `run_raw_memory_frontier_dream(evidence_dir, memory_dir, ...)`:
   - Stage 0: Parses opaque `.json` / `.jsonl` trajectories under `/evidence/inputs/` (ATIF,
     Claude Code, Codex, OpenCode native JSON, ACP JSONL) with tool traces and
     bulk-ingests them into an isolated Raw Memory `HubStore` via `store.batch_write()`.
   - Estimates PASS/FAIL from end-of-trajectory user feedback, extracts per-trajectory
     digests, and clusters sibling trajectories into domain/project playbooks even when container
     workspaces are generic (`/app`, `/workspace`).
   - Stage 1 + Stage 2 (when `GEMINI_API_KEY` + `gemini/...` model are provided and `use_llm=True`):
     Runs a strictly offline-of-web (zero web search / grounding) two-stage Gemini AutoDream
     consolidation over clustered PASS vs FAIL digests, distilling durable procedural rules,
     hidden preferences, recurring pitfalls, and reusable skills while preventing Memory Rot.
   - Deterministic local synthesis (when `use_llm=False`):
     Applies strict cross-trajectory deduplication and per-cluster caps (eliminating raw stderr
     flooding) to produce a clean, MCP-free static UTF-8 `/memory/` bundle conforming to
     `frontier_memory.memory.check_memory()`.
2. `RawMemoryDreamAgent`:
   Harbor `BaseInstalledAgent` adapter usable directly with:
   `frontier-memory generate-memory --harness context_eval.frontier_memory_harness:RawMemoryDreamAgent ...`
3. Use the upstream task agents for the actual controlled comparison.
   Model calls are off by default and require an explicitly configured provider.

"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import math
import os
import re
import shlex
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Any

from context_collectors.ai_chat.parsers import parse_export_file
from context_hub.markdown_sync import (
    cap_markdown_index,
    export_static_memory_bundle,
    find_broken_markdown_links,
    verify_static_bundle,
)
from context_hub.models import MemoryCurationIn, UserProfileIn
from context_hub.privacy import redact_sensitive_text
from context_hub.project_resolver import normalize_project_slug
from context_hub.store import HubStore, _has_prompt_injection

REMOTE_DIR = "/opt/raw-memory-dream"
HARNESS_VERSION = "0.10.3-frontier"

# ----------------------------------------------------------------------
# Naturalistic Outcome & Signal Classifiers (REC-198, REC-201, REC-202)
# ----------------------------------------------------------------------
_PROFILE_RE = re.compile(
    r"\b(my name is|call me|i mostly work|keep replies|no emojis|lowercase|concise|i prefer|my preference)\b"
    r"|称呼我|我叫|我偏好|我喜欢|回答请|请用中文",
    re.I,
)
_PREF_RULE_RE = re.compile(
    r"(?:\b(?:my name is|call me|i(?:'m| am) in|i mostly work|keep replies|lowercase|concise|"
    r"going\s+forward|from\s+now\s+on|for\s+future|in\s+future|by\s+default|as\s+a\s+rule|"
    r"standing\s+(?:rule|preference|convention|policy)|one\s+standing|"
    r"keep\s+\S+\s+untouched|leave\s+\S+\s+untouched|"
    r"don'?t\s+(?:git\s+push|force[- ]?push|amend|modify|use|schedule|run|expect\s+replies|touch|add|include|rewrite)|"
    r"do\s+not\s+(?:rewrite|modify|touch|edit|push|include|use)|"
    r"never\s+(?:force[- ]?push|push|hard\s+reset|amend|use|touch|include|rewrite)|"
    r"always\s+(?:use|run|check|keep|include|add|format|follow|document|provide)|"
    r"prefer|must\s+(?:not|use|be|run|include)|unless\s+i\s+explicitly|no\s+big\s+headings|no\s+emojis|"
    r"try\s+not\s+to\s+go\s+past|act\s+on\s+your\s+own|my\s+ok\s+isn'?t\s+required|"
    r"changelog|release[- ]?note|release\s+tier|semver|contextual\s+preference|"
    r"runnable\s+example|documented\s+example|doctest|public\s+api|usage\s+example|code\s+example|"
    r"customer\s+delivery|migration|every\s+time\s+you|whenever\s+you)\b)",
    re.IGNORECASE,
)
_TRIVIAL_ACK_RE = re.compile(
    r"^(?:ok|okay|yes|yeah|yep|sure|go\s+ahead|sounds\s+good|fine|continue|proceed|thanks|ty|great|cool)[.!]?\s*$",
    re.IGNORECASE,
)
_WORKFLOW_RULE_RE = re.compile(
    r"(?:^[-*]\s+(?:Use|Make|Never|Always|Run|Changes|Automated|Do not|Must|Keep)\b|"
    r"\b(?:bun run|npm run|pytest|cargo test|go test|uv pip|pre-commit|workflow|rules?:|constraint)\b)",
    re.IGNORECASE,
)
# Explicit negation + rejection cues MUST be checked before positive approval words so phrases
# like "hm, that's not correct" or "not great, try again" are NEVER misclassified as PASS (REC-201).
_FAIL_OUTCOME_RE = re.compile(
    r"(?:\b(?:wrong|incorrect|failed|fail(?:s|ed|ing)?\b|rejected|broken|nope|nah|bleh|meh|"
    r"scratch\s+that|scrap\s+that|start\s+over|redo\b|try\s+(?:that\s+)?again|"
    r"miss(?:ed|es)\s+the\s+(?:mark|point)|say\s+no|no\s+way|no\s+good|"
    r"totally\s+different|bad\s+(?:output|one)|off\s+the\s+mark|"
    r"(?:ugh|yikes|sorry|hmm|hm|eh|well|ok|okay),?\s+no\b|"
    r"something'?s\s+(?:off|wrong|not\s+right)|"
    r"not\s+(?:the\s+|even\s+|quite\s+)?(?:correct|right|good|ok|okay|great|working|work|pass(?:ed|ing)?|useful|helpful|fixed|valid|accurate|it|this|there\s+yet|close|what\s+i|feeling\s+this|the\s+thing)|"
    r"(?:isn'?t|isnt|aren'?t|arent|wasn'?t|wasnt|weren'?t|werent)\s+(?:the\s+|quite\s+)?(?:correct|right|good|ok|okay|working|it|gonna\s+work|going\s+to\s+work|what\s+i|useful|accurate)|"
    r"(?:doesn'?t|doesnt|don'?t|dont|didn'?t|didnt|won'?t|wont|can'?t|cant)\s+(?:do\s+it|work|match|pass|look\s+right|think\s+this\s+is\s+it)|"
    r"(?:is|are|look|looks)\s+off\b|look(?:s)?\s+wrong\b|"
    r"missing\s+\w+|not\s+passing|fails\s+verifier)\b|"
    r"^\s*(?:no|nope|nah|meh|ugh|yikes|fail)\b)",
    re.IGNORECASE,
)
_PASS_OUTCOME_RE = re.compile(
    r"(?:\b(?:checks?\s+out|all\s+good|that\s+fixed\s+it|it'?s\s+fixed|fixed\s+it|"
    r"(?:it'?s|its|is)\s+working|confirmed\s+working|working\s+now|working\s+on\s+my\s+end|"
    r"that\s+works|works\s+(?:great|perfectly|well|now)|it\s+works|"
    r"looks\s+(?:good|right)|that'?s\s+(?:correct|right|accurate|it)|thats\s+(?:correct|right|accurate)|"
    r"passed|all\s+passing|all\s+tests\s+pass|every\s+job[^\n]{0,30}passed|"
    r"format\s+works|sounds\s+good|matches\s+what\s+i\s+expected|"
    r"got\s+it,?\s+that(?:'s|\s+is)?\s+(?:answers|right|it)|that\s+answers\s+it|"
    r"ci\s+(?:passed|done|went\s+green)|went\s+green|checks?\s+(?:finished\s+)?green|"
    r"it'?s\s+merged|merged\b|closing\s+this\s+out|nice\s+one|all\s+set|spot\s+on|"
    r"nailed\s+it|perfect|awesome|ship\s+it|lgtm|fine\s+now|cheers|good\s+to\s+go|"
    r"exactly\s+what\s+i\s+(?:needed|wanted))\b)",
    re.IGNORECASE,
)
_MSG_TAG_RE = re.compile(
    r'<message\s+[^>]*?author="([^"]+)"(?:[^>]*?author-handle="([^"]+)")?(?:[^>]*?sent-at="([^"]+)")?[^>]*>',
    re.IGNORECASE,
)
_SENT_AT_RE = re.compile(r'sent-at="([^"]+)"', re.IGNORECASE)

_POLICY_HEADING_RE = re.compile(
    r"^\s*(?:#{1,3}\s*)?(?:\*{1,2})?([A-Z][A-Za-z0-9 &/_-]{2,56}?"
    r"\b(?:(?:Agent|Assistant)\s+Policy|Policy|Assistant|Workflow|Agent|Protocol|Guide|Runbook))\b",
    re.MULTILINE,
)
_ROLE_LINE_RE = re.compile(r"(?im)^\s*(?:\*{0,2})Role(?:\*{0,2})\s*:\s*([A-Za-z0-9 &/_-]{3,56})")
_BACKTICK_IDENT_RE = re.compile(r"`([a-zA-Z0-9_.-]{3,42})`")
_DOMAIN_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "from",
        "your",
        "have",
        "will",
        "are",
        "you",
        "not",
        "all",
        "can",
        "use",
        "only",
        "make",
        "just",
        "here",
        "into",
        "some",
        "each",
        "when",
        "they",
        "their",
        "what",
        "should",
        "need",
        "must",
        "below",
        "based",
        "using",
        "given",
        "please",
        "help",
        "task",
        "file",
        "files",
        "data",
        "code",
        "json",
        "csv",
        "txt",
        "yaml",
        "python",
        "bash",
        "shell",
        "terminal",
        "command",
        "value",
        "output",
        "input",
        "result",
        "true",
        "false",
        "none",
        "null",
        "app",
        "root",
        "workspace",
        "tmp",
        "var",
        "etc",
        "usr",
        "line",
        "lines",
        "format",
        "return",
        "write",
        "read",
        "update",
        "create",
        "check",
        "run",
        "test",
        "tests",
        "work",
        "working",
        "user",
        "agent",
        "assistant",
        "system",
        "message",
        "reply",
        "replies",
        "answer",
        "answers",
        "questions",
        "question",
        "current",
        "state",
        "available",
        "tool",
        "tools",
        "call",
        "calls",
        "step",
        "steps",
        "repo",
        "branch",
        "main",
    }
)


def _clean_line(text: str, max_len: int = 240) -> str:
    s = re.sub(r"\s+", " ", (text or "").strip())
    if len(s) > max_len:
        s = s[: max_len - 1].rstrip() + "…"
    return s


def _reusable_lines(text: str) -> str:
    value = re.sub(r"(?s)\x60{3}.*?(?:\x60{3}|$)", "", text)
    lines = []
    for line in value.splitlines():
        if re.match(
            r"(?i)^\s*(?:diff --git|@@|--- |\+\+\+ |final answer\s*:|answer\s*:|submitted artifact\s*:)",
            line,
        ):
            break
        if re.search(
            r"(?i)(?:\b(?:echo|printf|cat|tee)\b.*(?:>>?|<<)|\bwrite_text\(|\bbase64\s+-d\b)", line
        ):
            continue
        lines.append(line)
    return "\n".join(lines).strip()


def _dedupe_norm(text: str) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", text.lower())[:120]


def _slug(text: str, max_len: int = 48) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return (s[:max_len].strip("-")) or "general"


def classify_outcome(last_user_text: str) -> str:
    """Classify naturalistic final user feedback into PASS, FAIL, or UNKNOWN.

    Explicit negations and failure cues ALWAYS take precedence over positive substrings
    (e.g. "hm, that's not correct" -> FAIL, never PASS).
    """
    s = re.sub(r"</?message\b[^>]*>", "", (last_user_text or "")).strip()
    if not s or len(s) > 600:
        return "UNKNOWN"
    if _FAIL_OUTCOME_RE.search(s) or re.search(
        "不对|错误|有误|没通过|未通过|没修好|还是不行|不能用|没解决|不正确|不满意|不太好", s
    ):
        return "FAIL"
    if _PASS_OUTCOME_RE.search(s) or re.search(
        "已通过|都通过了|已解决|修好了|现在可以了|完全正确|没问题了", s
    ):
        return "PASS"
    return "UNKNOWN"


def _extract_domain_tokens(text: str) -> list[str]:
    raw_tokens = re.findall(r"[a-zA-Z][a-zA-Z0-9_-]{2,28}", (text or "").lower())
    out: list[str] = []
    for tok in raw_tokens:
        if tok in _DOMAIN_STOPWORDS or tok.isdigit():
            continue
        if len(tok) > 24 and "-" not in tok:
            continue
        out.append(tok)
    return out


def _infer_cluster_hint(
    *,
    resolved_project: str | None,
    first_user: str,
    tools_used: list[str],
    all_user_text: str,
) -> tuple[str, str]:
    """Derive a generic `(cluster_slug, display_label)` purely from trajectory content."""
    if resolved_project:
        slug = normalize_project_slug(resolved_project) or _slug(resolved_project)
        return slug, resolved_project

    head = (first_user or "")[:1200]

    # 0. Stakeholder / Person-centric multi-turn messaging thread (`<message author="..." ...>`)
    m_msg = _MSG_TAG_RE.search(head)
    if m_msg:
        author = m_msg.group(1).strip()
        handle = (m_msg.group(2) or author).strip()
        slug = _slug(f"stakeholder-{handle}", 42)
        return slug, f"Stakeholder: {author}"

    # 1. Explicit Policy / Assistant Role heading (e.g. "CSM Agent Policy", "HR Management Assistant")
    m_pol = _POLICY_HEADING_RE.search(head)
    if m_pol:
        label = re.sub(
            r"^(?:you\s+are\s+(?:an?\s+)?)", "", _clean_line(m_pol.group(1), 60), flags=re.I
        ).strip()
        # Normalize minor agent/assistant policy synonyms so sibling sessions coalesce cleanly
        norm_label = re.sub(r"\b(?:assistant|agent)\s+policy\b", "agent policy", label, flags=re.I)
        slug = _slug(norm_label, 42)
        if slug and slug not in ("agent-policy", "assistant-policy", "system-policy"):
            return slug, label
    m_role = _ROLE_LINE_RE.search(head)
    if m_role:
        label = re.sub(
            r"^(?:you\s+are\s+(?:an?\s+)?)", "", _clean_line(m_role.group(1), 60), flags=re.I
        ).strip()
        slug = _slug(label, 42)
        if slug:
            return slug, label

    # 2. Explicit repo/package/file identifier mentioned in git/cd/package context
    for pat in (
        r"\b(?:repo|repository|package|library|crate|project)\s+[`'\"]?([a-zA-Z][a-zA-Z0-9_.-]{2,32})[`'\"]?",
        r"(?:github\.com|gitlab\.com)/[A-Za-z0-9_.-]+/([A-Za-z0-9_.-]{2,40})",
        r"\bcd\s+/(?:app|workspace|testbed)/([a-zA-Z][a-zA-Z0-9_.-]{2,32})\b",
    ):
        m = re.search(pat, (all_user_text or "")[:2000], re.IGNORECASE)
        if m:
            cand = normalize_project_slug(m.group(1))
            if cand and cand not in _DOMAIN_STOPWORDS:
                return cand, cand

    # 3. Distinctive backticked domain file/package in opening prompt (e.g. `packets.pcap`)
    for m_bt in _BACKTICK_IDENT_RE.finditer(head):
        raw_id = m_bt.group(1).strip(".")
        low = raw_id.lower()
        if low in _DOMAIN_STOPWORDS or low.startswith(("http", "/")) or len(low) < 4:
            continue
        if any(low.endswith(ext) for ext in (".pcap", ".sqlite", ".db", ".parquet", ".xlsx")):
            slug = _slug(raw_id, 36)
            return slug, raw_id

    # 4. Distinctive tool family (e.g. MCP / company_api / salesforce)
    low_head = head.lower()
    if "company_api" in " ".join(tools_used).lower() or "salesforce" in low_head:
        return "enterprise-api-workflows", "Enterprise API Workflows"
    if "mcp tools" in low_head or "through mcp" in low_head:
        return "personal-apps-mcp", "Personal Apps & MCP Workflows"

    # 5. Return empty to let corpus-level TF-IDF token clustering group sibling trajectories
    return "", ""


def _build_trajectory_card(
    tf_name: str,
    session_id: str,
    sess_events: list[tuple[str, Any]],
) -> dict[str, Any]:
    """Distill one ingested trajectory session into a compact, structured card."""
    resolved_proj = next((ev.project for _, ev in sess_events if ev.project), None)
    provider = next(
        (
            str((ev.context or {}).get("provider") or ev.actor or "agent")
            for _, ev in sess_events
            if ev.actor != "self"
        ),
        "agent",
    )

    user_turns: list[tuple[str, str, set[str]]] = []
    assistant_turns: list[tuple[str, str]] = []
    tools_used: list[str] = []
    tool_errors: list[str] = []
    seen_tools: set[str] = set()
    seen_errs: set[str] = set()
    evidence_ids: list[str] = []

    for raw_id, ev in sess_events:
        if len(evidence_ids) < 24:
            evidence_ids.append(raw_id)
        ctx = ev.context or {}
        text = str((ev.content or {}).get("text") or "").strip()
        if not text:
            continue
        is_tool = bool(ctx.get("has_tool_results") or ctx.get("role") == "tool")
        error = is_tool and bool(
            re.search(r"(?im)\(error\)|^\s*(?:fail(?:ure|ed)?|error|exception|traceback)\b", text)
        )
        hints = set(ctx.get("signal_hints") or [])

        if is_tool or ctx.get("has_tool_calls"):
            for ln in text.splitlines():
                if ln.startswith(("[tool_call:", "[tool_use:")):
                    t_sig = _clean_line(ln, 120)
                    t_name = t_sig.split("]", 1)[0].split(":", 1)[-1].strip()
                    if t_name and t_name not in seen_tools:
                        seen_tools.add(t_name)
                        tools_used.append(t_name)
                if error and (not ln.startswith("[tool_result") or "\n" not in text):
                    err_line = _clean_line(ln, 200)
                    ek = _dedupe_norm(err_line)
                    if ek and ek not in seen_errs and len(tool_errors) < 4:
                        seen_errs.add(ek)
                        tool_errors.append(err_line)
            if is_tool:
                continue
            # Keep a mixed assistant message, dropping tool arguments from the answer.
            text = text.partition("[tool_call:")[0].strip()
            if not text:
                continue

        if ev.actor == "self":
            user_turns.append((raw_id, text, hints))
        else:
            assistant_turns.append((raw_id, text))

    first_user = user_turns[0][1] if user_turns else ""
    last_user = (
        user_turns[-1][1] if len(user_turns) >= 2 and sess_events[-1][1].actor == "self" else ""
    )
    outcome = classify_outcome(last_user) if last_user else "UNKNOWN"
    sent_at_matches = [m.group(1) for _, ut, _ in user_turns for m in _SENT_AT_RE.finditer(ut)]
    card_sent_at = sent_at_matches[-1] if sent_at_matches else ""

    # Extract explicit user preferences, standing rules, and substantive mid/late review turns
    # WITHOUT relying solely on a narrow regex allowlist (REC-202 fix).
    user_rules: list[str] = []
    standing_directives: list[tuple[str, str]] = []
    rule_eids: list[str] = []
    seen_rules: set[str] = set()
    is_multi_turn_dialog = len(user_turns) >= 3
    for idx_u, (rid, utext, hints) in enumerate(user_turns):
        is_final = idx_u == len(user_turns) - 1 and len(user_turns) >= 2
        if is_final and len(utext) < 120 and outcome != "UNKNOWN":
            continue
        ts_m = _SENT_AT_RE.search(utext)
        turn_ts = ts_m.group(1)[:19] if ts_m else card_sent_at[:19]
        body_plain = re.sub(r"</?message\b[^>]*>", "", utext).strip()
        if _TRIVIAL_ACK_RE.match(body_plain):
            continue
        is_mid_turn = 0 < idx_u < len(user_turns) - 1
        is_late_review_turn = (
            is_multi_turn_dialog and idx_u >= max(1, len(user_turns) - 3) and not is_final
        )
        has_pref_cue = bool(
            _PREF_RULE_RE.search(body_plain)
            or _PROFILE_RE.search(body_plain)
            or re.search("今后|以后|以后都|务必|一定要|不要再|禁止|每次都", body_plain)
        )
        if (
            has_pref_cue
            or ("user_correction" in hints)
            or ("user_decision" in hints)
            or (is_mid_turn and is_late_review_turn)
        ):
            # Never copy a pasted patch, fenced solution, or final answer into the index.
            clean_body = _reusable_lines(body_plain)
            compact = _clean_line(clean_body, 320)
            labeled = f"[{turn_ts}] {compact}" if turn_ts else compact
            rk = _dedupe_norm(compact)
            if len(compact) >= 14 and rk not in seen_rules and len(user_rules) < 12:
                seen_rules.add(rk)
                user_rules.append(labeled)
                rule_eids.append(rid)
                # Preserve BOTH explicit preference cues AND late review/sign-off turns (where
                # users frequently attach standing preferences like runnable examples / changelogs!)
                if (
                    has_pref_cue
                    or is_late_review_turn
                    or ("user_correction" in hints)
                    or ("user_decision" in hints)
                ):
                    standing_directives.append((turn_ts or "0000-00-00", labeled))

    # Extract concise assistant workflow rules (never literal diffs/answers)
    workflow_notes: list[str] = []
    seen_wf: set[str] = set()
    for _, atext in assistant_turns[-4:] if outcome == "PASS" else []:
        in_fence = False
        for ln in atext.splitlines():
            st = ln.strip()
            if st.startswith("```"):
                in_fence = not in_fence
                continue
            if in_fence or not st or st.startswith(("diff --git", "@@", "--- ", "+++ ", "#")):
                continue
            if _WORKFLOW_RULE_RE.search(st) and 18 <= len(st) <= 220 and _reusable_lines(st):
                clean = st.lstrip("-* ").strip()
                wk = _dedupe_norm(clean)
                if wk not in seen_wf and len(workflow_notes) < 6:
                    seen_wf.add(wk)
                    workflow_notes.append(clean)

    all_user_joined = "\n".join(t for _, t, _ in user_turns[:5])
    cluster_slug, cluster_label = _infer_cluster_hint(
        resolved_project=resolved_proj,
        first_user=first_user,
        tools_used=tools_used,
        all_user_text=all_user_joined,
    )

    # Give positive feedback trajectories richer assistant summaries so Stage 1 captures actual
    # verified methodology rather than only FAIL error logs (REC-201).
    assistant_tail = (
        "\n".join(a for _, a in assistant_turns[-2:])
        if outcome == "PASS"
        else (assistant_turns[-1][1] if assistant_turns else "")
    )
    last_assistant_limit = 1200 if outcome == "PASS" else 420

    return {
        "file": tf_name,
        "session_id": session_id,
        "provider": provider,
        "project": resolved_proj,
        "cluster_slug": cluster_slug,
        "cluster_label": cluster_label,
        "outcome": outcome,
        "n_events": len(sess_events),
        "n_user_turns": len(user_turns),
        "first_user": _clean_line(first_user, 520),
        "last_user": _clean_line(last_user, 260),
        "sent_at": card_sent_at,
        "user_rules": user_rules,
        "standing_directives": standing_directives,
        "rule_eids": rule_eids,
        "tools_used": tools_used[:10],
        "tool_errors": tool_errors[:3],
        "workflow_notes": workflow_notes[:6],
        "last_assistant": _clean_line(assistant_tail, last_assistant_limit),
        "evidence_ids": evidence_ids[:12],
        "prompt_tokens": _extract_domain_tokens(first_user[:600]),
    }


def _assign_clusters(
    cards: list[dict[str, Any]], max_clusters: int = 24
) -> dict[str, dict[str, Any]]:
    """Group trajectory cards into coherent domain/project clusters using content hints + TF-IDF fallback."""
    # Compute document frequency of prompt tokens across all cards for generic fallback clustering
    df: Counter[str] = Counter()
    for c in cards:
        df.update(set(c["prompt_tokens"]))
    n_docs = max(1, len(cards))

    for c in cards:
        if c["cluster_slug"]:
            continue
        toks = c["prompt_tokens"]
        if not toks:
            c["cluster_slug"] = "general-tasks"
            c["cluster_label"] = "General Tasks"
            continue
        # Pick top 2 informative non-ubiquitous tokens (appearing in 2..40% of docs, or rarest)
        scored: list[tuple[float, str]] = []
        seen_t: set[str] = set()
        for t in toks:
            if t in seen_t:
                continue
            seen_t.add(t)
            freq = df[t]
            if freq >= 2 and freq <= max(3, int(n_docs * 0.45)):
                idf = math.log((n_docs + 1) / (freq + 1)) + 1.0
                # Slight boost for tokens that appear multiple times across the corpus (form a real family)
                score = idf * math.log(freq + 1)
                scored.append((score, t))
        scored.sort(reverse=True)
        if scored:
            top_pair = sorted(t for _, t in scored[:2])
            c["cluster_slug"] = _slug("-".join(top_pair), 40)
            c["cluster_label"] = " / ".join(top_pair)
        else:
            c["cluster_slug"] = "general-tasks"
            c["cluster_label"] = "General Tasks"

    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    labels: dict[str, str] = {}
    for c in cards:
        grouped[c["cluster_slug"]].append(c)
        if c["cluster_slug"] not in labels and c["cluster_label"]:
            labels[c["cluster_slug"]] = c["cluster_label"]

    # Merge tiny clusters into top-K or nearest overlapping cluster so total clusters <= max_clusters
    ordered_slugs = sorted(grouped.keys(), key=lambda s: (-len(grouped[s]), s))
    if len(ordered_slugs) > max_clusters:
        kept = ordered_slugs[: max_clusters - 1]
        kept_token_sets = {
            s: Counter(t for c in grouped[s] for t in set(c["prompt_tokens"])) for s in kept
        }
        kept_top = {s: {t for t, _ in cnt.most_common(12)} for s, cnt in kept_token_sets.items()}
        for small_slug in ordered_slugs[max_clusters - 1 :]:
            small_cards = grouped.pop(small_slug)
            small_toks = {t for c in small_cards for t in c["prompt_tokens"]}
            best_target = "general-tasks"
            best_ov = 0.0
            for k in kept:
                kt = kept_top[k]
                if not kt or not small_toks:
                    continue
                ov = len(small_toks & kt) / max(1, min(len(small_toks), len(kt)))
                if ov > best_ov and ov >= 0.30:
                    best_ov = ov
                    best_target = k
            grouped[best_target].extend(small_cards)
            labels.setdefault(best_target, "General Tasks")

    clusters: dict[str, dict[str, Any]] = {}
    for slug in sorted(grouped.keys(), key=lambda s: (-len(grouped[s]), s)):
        items = grouped[slug]
        pass_n = sum(1 for c in items if c["outcome"] == "PASS")
        fail_n = sum(1 for c in items if c["outcome"] == "FAIL")
        clusters[slug] = {
            "slug": slug,
            "label": labels.get(slug, slug),
            "cards": items,
            "pass_count": pass_n,
            "fail_count": fail_n,
            "unknown_count": len(items) - pass_n - fail_n,
        }
    return clusters


# ----------------------------------------------------------------------
# Gemini AutoDream Client (Vertex AI & AI Studio, Zero Web Search, Stdlib Only)
# ----------------------------------------------------------------------
class _RejectRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("Provider redirects are disabled")


def _gemini_generate_json(
    *,
    api_key: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    max_output_tokens: int = 4096,
    timeout_sec: int = 120,
    vertex_project: str = "",
    vertex_location: str = "global",
    vertex_token: str = "",
) -> tuple[dict[str, Any], dict[str, int]]:
    """Call Gemini (Vertex AI or Developer API) with structured JSON output and ZERO web search."""
    api_model = model.split("/", 1)[-1].strip()
    if not re.fullmatch(r"gemini-[A-Za-z0-9._-]+", api_model):
        raise ValueError("Expected a Gemini model name")
    use_vertex = bool(vertex_project)
    if use_vertex and not (
        vertex_token
        and re.fullmatch(r"[a-z0-9-]+", vertex_project)
        and re.fullmatch(r"[a-z0-9-]+", vertex_location)
    ):
        raise ValueError(
            "Vertex requires a project, location and explicit short-lived access token"
        )
    if not use_vertex and not api_key:
        raise ValueError("Missing Gemini credential")
    if use_vertex:
        tok = vertex_token
        loc = (vertex_location or "global").strip()
        host = (
            "aiplatform.googleapis.com" if loc == "global" else f"{loc}-aiplatform.googleapis.com"
        )
        url = (
            f"https://{host}/v1/projects/{vertex_project}/locations/{loc}"
            f"/publishers/google/models/{api_model}:generateContent"
        )
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {tok}",
        }
        payload = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "temperature": 0.2,
                "maxOutputTokens": max_output_tokens,
                "responseMimeType": "application/json",
            },
        }
    else:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{api_model}:generateContent"
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
        }
        payload = {
            "system_instruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "temperature": 0.2,
                "maxOutputTokens": max_output_tokens,
                "responseMimeType": "application/json",
            },
        }
    body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    last_err: Exception | None = None
    for attempt in range(1, 5):
        req = urllib.request.Request(
            url,
            data=body_bytes,
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.build_opener(_RejectRedirects()).open(
                req, timeout=timeout_sec
            ) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
            usage_meta = raw.get("usageMetadata") or {}
            usage = {
                "prompt_tokens": int(usage_meta.get("promptTokenCount") or 0),
                "completion_tokens": int(usage_meta.get("candidatesTokenCount") or 0)
                + int(usage_meta.get("thoughtsTokenCount") or 0),
                "cached_tokens": int(usage_meta.get("cachedContentTokenCount") or 0),
            }
            cands = raw.get("candidates") or []
            if not cands:
                raise ValueError("Gemini returned empty candidates")
            parts = ((cands[0].get("content") or {}).get("parts")) or []
            text = "\n".join(
                str(p.get("text") or "")
                for p in parts
                if isinstance(p, dict) and not p.get("thought")
            ).strip()
            # Defensively strip markdown fences if present
            if text.startswith("```"):
                text = re.sub(r"^```(?:json)?\s*\n?", "", text)
                text = re.sub(r"\n?```\s*$", "", text).strip()
            parsed = json.loads(text)
            if not isinstance(parsed, dict):
                raise ValueError("Gemini JSON output was not a JSON object")
            return parsed, usage
        except urllib.error.HTTPError as exc:
            last_err = RuntimeError(f"Provider HTTP status {exc.code}")
            if exc.code in (429, 500, 502, 503, 504) and attempt < 4:
                time.sleep(min(20, 2.0**attempt))
                continue
            raise last_err from exc
        except (urllib.error.URLError, TimeoutError, ValueError, json.JSONDecodeError) as exc:
            last_err = exc
            if attempt < 4:
                time.sleep(min(15, 1.5**attempt))
                continue
            raise
    assert last_err is not None
    raise last_err


_STAGE1_SYSTEM = """You are Raw Memory's FrontierMemory AutoDream consolidator (Stage 1: Cluster Distillation).
Analyze a cluster of historical agent trajectories (separated strictly into user-confirmed successes vs reported failures, plus chronological standing-rule directives) and distill ONLY durable, verified, reusable procedural memory for a future fresh agent.

STRICT RULES (PASS-Anchored Trust Gate, Bi-Temporal Supersession, Scope Purity & Anti-Cheat):
1. PASS-ANCHORED TRUST GATE (CRITICAL):
   - ONLY promote technical conventions, calculation definitions, API patterns, or workflows to `standing_rules` or `workflows` when they are confirmed by explicit user instructions OR observed in `POSITIVE FEEDBACK TRAJECTORIES`.
   - NEVER promote an unverified assumption, calculation choice, or workaround observed ONLY in `FAILED ATTEMPTS` into `standing_rules` or `workflows` — even if many failed trajectories repeated that same tactic! Instead, record failed tactics under `pitfalls_and_fixes` as approaches that failed (contrasting with what PASS trajectories did instead).
   - If a cluster has zero PASS trajectories, restrict `standing_rules` strictly to explicit user/policy instructions and list unverified failures only in `pitfalls_and_fixes`.
2. BI-TEMPORAL PREFERENCE EVOLUTION (STRICT NO-HEDGING RULE): When messages include timestamps (e.g. `[2026-10-16]` vs `[2026-11-02]`) and express standing rules or preferences that change over time (such as changelog policies, runnable code examples, release tiers, delivery preferences, database migrations, or workflows), determine the LATEST active rule and write ONLY that active rule cleanly and unambiguously in `standing_rules` (prefixed with `[active since YYYY-MM-DD]`). NEVER blend, hedge, or restate the old superseded rule's conditions (such as "leave untouched by default" or "only when explicitly requested") inside the active bullet! Put deprecated rules ONLY in `superseded_history` (never in `standing_rules`).
3. SCOPE PURITY: Exclude stray tool quirks or rules clearly belonging to an unrelated system/domain (e.g. do not mix Google Drive label rules into a CSM playbook).
4. ANTI-CHEAT: NEVER copy specific final answers, submitted numerical values, customer-specific answers, literal diff hunks, or commands that merely reproduce one historical artifact.
5. Keep every bullet crisp, generalizable, and actionable (<= 260 chars per bullet). Eliminate noise, one-off typos, boilerplate paraphrases, and raw stderr dumps.
6. Set `is_reusable_skill: true` ONLY when >= 2 independent PASS or policy-verified trajectories demonstrate a recurring multi-step procedure that benefits from a step-by-step playbook.

Return a single JSON object matching this exact schema:
{
  "domain_title": "Short human-readable domain or repository title",
  "summary": "1-2 sentence overview of what tasks belong to this cluster and the key success factor",
  "standing_rules": ["Concise verified active rule or stakeholder preference prefixed with [active since YYYY-MM-DD] when dated (NO obsolete/superseded rule text!)", ...],
  "superseded_history": ["Optional deprecated historical rule that was overridden by a newer dated rule", ...],
  "workflows": ["PASS-verified step-by-step pattern or validation check", ...],
  "pitfalls_and_fixes": ["Recurring failure mode from FAIL trajectories -> concrete prevention/fix", ...],
  "user_preferences": ["Cross-task user preference observed here (if any)", ...],
  "is_reusable_skill": false,
  "skill_name": "short-kebab-name-or-empty",
  "skill_markdown": "Optional markdown playbook (<= 1800 chars) if is_reusable_skill is true, else empty string"
}"""

_STAGE1_REDUCE_SYSTEM = """You are Raw Memory's FrontierMemory AutoDream consolidator (Stage 1 Reduce: Chronological Shard Merge).
You are merging multiple chronological Stage 1 shard distillations of the SAME large stakeholder/domain cluster (ordered oldest shard -> newest shard).

STRICT RULES:
1. Preserve EVERY DISTINCT standing preference, convention, compositional rule, and domain workflow discovered across ANY shard (e.g., changelog policy, runnable documented example rules, release-tier rules, customer delivery preferences, git/testing constraints, DB migration rules). Do NOT drop a distinct preference just because it appeared in only one shard!
2. BI-TEMPORAL SUPERSESSION (STRICT NO-HEDGING RULE): When an earlier shard and a later shard contain CONTRADICTING rules on the SAME topic (e.g., an Oct shard says "leave changelog untouched unless requested" while a Nov shard says "Going forward, add a concise changelog entry by default"), COMPLETELY DISCARD the older rule's conditions from `standing_rules`! Write ONLY the NEWER active rule cleanly and verbatim-faithful (e.g. "[active since 2026-11-02] Add a concise changelog entry by default for user-facing behavior changes."). NEVER create a hybrid/hedged sentence that mixes the older condition ("leave untouched" / "when explicitly requested") into the newer rule! Record discarded old rules only in `superseded_history`.
3. PASS-ANCHORED TRUST: Keep verified workflows and pitfalls crisp, non-redundant, and free of unverified FAIL-only assumptions.
4. Keep `standing_rules` up to 18 concise bullets, `workflows` up to 12 bullets, `pitfalls_and_fixes` up to 12 bullets.

Return a single JSON object matching the exact Stage 1 JSON schema:
{
  "domain_title": "...",
  "summary": "...",
  "standing_rules": [...],
  "superseded_history": [...],
  "workflows": [...],
  "pitfalls_and_fixes": [...],
  "user_preferences": [...],
  "is_reusable_skill": false,
  "skill_name": "...",
  "skill_markdown": "..."
}"""

_STAGE2_SYSTEM = """You are Raw Memory's FrontierMemory AutoDream consolidator (Stage 2: Global Anti-Rot Synthesis).
Given Stage 1 summaries from all trajectory clusters, produce a compact, high-signal, non-redundant top-level `MEMORY.md` directory and global user profile for a fresh task agent.

STRICT RULES:
1. Keep `MEMORY.md` concise (target 70-150 lines, MUST stay under 190 lines) so the fresh agent reads it cleanly at session start without Memory Rot.
2. Deduplicate overlapping preferences and rules across clusters; resolve contradictions in favor of verified/recurring rules.
3. Reference ONLY the exact project/skill file paths provided in `AVAILABLE_FILES` (never invent file paths, never mention MCP tools).
4. Include:
   - Global Standing Preferences & Autonomy/Safety Rules
   - Cross-Domain Engineering & Verification Habits (PASS vs FAIL takeaways)
   - Domain Playbook Index (linking each `projects/<slug>.md` with a 1-line summary of when to open it)
   - Reusable Skills Index (linking each `skills/<slug>.md` if any)

Return a single JSON object matching this exact schema:
{
  "global_traits": ["Concise standing user preference or cross-domain rule (max 15)", ...],
  "memory_md": "Full markdown content for top-level MEMORY.md"
}"""


def _format_cluster_prompt(
    cluster: dict[str, Any],
    max_chars: int = 36000,
    *,
    cards_override: list[dict[str, Any]] | None = None,
    shard_label: str = "",
) -> str:
    cards = cards_override if cards_override is not None else cluster["cards"]
    pass_cards = [c for c in cards if c["outcome"] == "PASS"]
    fail_cards = [c for c in cards if c["outcome"] == "FAIL"]
    unk_cards = [c for c in cards if c["outcome"] == "UNKNOWN"]

    lines = [
        f"CLUSTER: {cluster['slug']} ({cluster['label']})"
        + (f" [{shard_label}]" if shard_label else ""),
        f"STATS: total={len(cards)} PASS={len(pass_cards)} FAIL={len(fail_cards)} UNKNOWN={len(unk_cards)}",
        "",
    ]

    # Chronological standing-rule & late-review timeline across ALL cards in this cluster/shard
    timeline: list[tuple[str, str]] = []
    seen_tl: set[str] = set()
    for c in cards:
        for ts, directive in c.get("standing_directives") or []:
            dk = _dedupe_norm(directive)
            if dk and dk not in seen_tl:
                seen_tl.add(dk)
                timeline.append((ts, directive))
    if timeline:
        timeline.sort(key=lambda item: item[0])
        tl_budget = min(56000, max(28000, max_chars))
        kept_tl: list[str] = []
        tl_used = 0
        for _, directive in reversed(timeline):
            entry = f"- {directive}"
            if tl_used + len(entry) + 1 > tl_budget:
                break
            kept_tl.append(entry)
            tl_used += len(entry) + 1
        kept_tl.reverse()
        lines.append("=== CHRONOLOGICAL USER DIRECTIVES & REVIEW FEEDBACK (oldest -> newest) ===")
        lines.extend(kept_tl)
        lines.append("")

    def _priority(c: dict[str, Any]) -> tuple[int, str, int]:
        return (-len(c["user_rules"]), c.get("sent_at") or "", -len(c["tool_errors"]))

    pass_cards.sort(key=_priority)
    fail_cards.sort(key=_priority)
    unk_cards.sort(key=_priority)

    def _render_cards(
        section_title: str, group: list[dict[str, Any]], cap: int, budget: int
    ) -> None:
        if not group:
            return
        chosen = group[:cap]
        if any(c.get("sent_at") for c in chosen):
            chosen = sorted(chosen, key=lambda c: c.get("sent_at") or "9999")
        lines.append(section_title)
        used_local = 0
        for idx, c in enumerate(chosen, 1):
            ts_hdr = f", date={c['sent_at'][:10]}" if c.get("sent_at") else ""
            block_lines = [
                f"--- {c['outcome']} #{idx} ({c['provider']}, turns={c['n_user_turns']}{ts_hdr}) ---",
                f"Prompt: {c['first_user']}",
            ]
            if c["user_rules"]:
                block_lines.append("User rules/review: " + " | ".join(c["user_rules"][:5]))
            if c["tools_used"]:
                block_lines.append("Tools: " + ", ".join(c["tools_used"][:8]))
            if c["tool_errors"]:
                block_lines.append("Tool errors: " + " | ".join(c["tool_errors"][:2]))
            if c["workflow_notes"]:
                block_lines.append("Workflow notes: " + " ; ".join(c["workflow_notes"][:4]))
            if c["last_assistant"]:
                lim = 1100 if c["outcome"] == "PASS" else 320
                block_lines.append(f"Final assistant summary: {c['last_assistant'][:lim]}")
            if c["last_user"]:
                block_lines.append(f"Final user feedback: {c['last_user']}")
            block_lines.append("")
            block = "\n".join(block_lines)
            if used_local + len(block) > budget and idx > 2:
                break
            lines.append(block)
            used_local += len(block)

    # Strictly separate POSITIVE FEEDBACK trajectories from FAILED attempts (REC-201 trust gate!)
    _render_cards(
        "=== POSITIVE FEEDBACK TRAJECTORIES (REPORTED BY USERS — RETAIN ONLY SUPPORTED WORKFLOWS) ===",
        pass_cards,
        cap=18,
        budget=int(max_chars * 0.55),
    )
    _render_cards(
        "=== FAILED ATTEMPTS (CONTRAST ONLY — DO NOT PROMOTE FAIL-ONLY ASSUMPTIONS AS STANDING RULES) ===",
        fail_cards,
        cap=14,
        budget=int(max_chars * 0.35),
    )
    if not pass_cards and unk_cards:
        _render_cards(
            "=== UNLABELED TRAJECTORIES (UNVERIFIED — USE ONLY FOR EXPLICIT USER/POLICY CONSTRAINTS) ===",
            unk_cards,
            cap=8,
            budget=int(max_chars * 0.25),
        )
    return "\n".join(lines)


def _deterministic_anti_rot_synthesis(
    clusters: dict[str, dict[str, Any]],
) -> tuple[list[str], list[dict[str, Any]], list[dict[str, str]], dict[str, dict[str, Any]]]:
    """Anti-Rot deterministic consolidation (zero LLM): deduplicates & caps memories per cluster."""
    global_traits: list[str] = []
    seen_traits: set[str] = set()
    memories: list[dict[str, Any]] = []
    seen_mems: set[str] = set()
    cluster_docs: dict[str, dict[str, Any]] = {}

    for slug, cl in clusters.items():
        cards = cl["cards"]
        rules: list[str] = []
        workflows: list[str] = []
        pitfalls: list[str] = []
        eids: list[str] = []
        seen_r: set[str] = set()
        seen_w: set[str] = set()
        seen_p: set[str] = set()

        for c in cards:
            eids.extend(c["rule_eids"][:6] or c["evidence_ids"][:2])
            for ur in c["user_rules"]:
                rk = _dedupe_norm(ur)
                if rk and rk not in seen_r and len(rules) < 6:
                    seen_r.add(rk)
                    rules.append(ur)
                if _PROFILE_RE.search(ur) and rk not in seen_traits and len(global_traits) < 20:
                    seen_traits.add(rk)
                    global_traits.append(ur)
            for wf in c["workflow_notes"] if c["outcome"] == "PASS" else []:
                wk = _dedupe_norm(wf)
                if wk and wk not in seen_w and len(workflows) < 5:
                    seen_w.add(wk)
                    workflows.append(wf)
            if c["outcome"] == "FAIL" and (c["last_user"] or c["tool_errors"]):
                pit = (
                    f"Failure feedback: {_reusable_lines(c['last_user'])}" if c["last_user"] else ""
                )
                if c["tool_errors"]:
                    pit = f"{pit} | Tool error: {c['tool_errors'][0]}".strip(" |")
                pk = _dedupe_norm(pit)
                if pk and pk not in seen_p and len(pitfalls) < 4:
                    seen_p.add(pk)
                    pitfalls.append(_clean_line(pit, 240))

        cluster_eids = list(dict.fromkeys(eids))[:12]
        if not cluster_eids:
            continue
        cluster_docs[slug] = {
            "domain_title": cl["label"],
            "summary": f"{len(cards)} trajectories ({cl['pass_count']} PASS, {cl['fail_count']} FAIL).",
            "standing_rules": rules,
            "workflows": workflows,
            "pitfalls_and_fixes": pitfalls,
        }

        # Cap to at most 3 high-signal curated memories per cluster (prevents Memory Rot!)
        if rules:
            body = "\n".join(f"- {r}" for r in rules[:5])
            key = f"pref:{slug}:{_dedupe_norm(body)}"
            if key not in seen_mems:
                seen_mems.add(key)
                memories.append(
                    {
                        "kind": "preference",
                        "title": f"Standing Rules & Preferences ({cl['label']})",
                        "body": body,
                        "project": slug if slug != "general-tasks" else None,
                        "evidence_ids": cluster_eids,
                        "tags": ["standing_rules", slug],
                    }
                )
        if workflows:
            body = "\n".join(f"- {w}" for w in workflows[:5])
            key = f"wf:{slug}:{_dedupe_norm(body)}"
            if key not in seen_mems:
                seen_mems.add(key)
                memories.append(
                    {
                        "kind": "fact",
                        "title": f"Workflow & Environment Facts ({cl['label']})",
                        "body": body,
                        "project": slug if slug != "general-tasks" else None,
                        "evidence_ids": cluster_eids,
                        "tags": ["workflow_facts", slug],
                    }
                )
        if pitfalls:
            body = "\n".join(f"- {p}" for p in pitfalls[:4])
            key = f"pit:{slug}:{_dedupe_norm(body)}"
            if key not in seen_mems:
                seen_mems.add(key)
                memories.append(
                    {
                        "kind": "workflow",
                        "title": f"Recurring Pitfalls ({cl['label']})",
                        "body": body,
                        "project": slug if slug != "general-tasks" else None,
                        "evidence_ids": cluster_eids,
                        "tags": ["pitfall", slug],
                    }
                )

    return global_traits, memories, [], cluster_docs


def _render_cluster_playbook_md(slug: str, doc: dict[str, Any], cl: dict[str, Any]) -> str:
    title = str(doc.get("domain_title") or cl["label"] or slug).strip()
    lines = [
        f"# {title}",
        "",
        f"> Distilled from {len(cl['cards'])} trajectories ({cl['pass_count']} PASS, {cl['fail_count']} FAIL).",
        "",
    ]
    summary = str(doc.get("summary") or "").strip()
    if summary:
        lines += [summary, ""]
    for heading, key in (
        ("## Standing Rules & Preferences", "standing_rules"),
        ("## Workflows with positive feedback", "workflows"),
        ("## Recurring Pitfalls & Fixes", "pitfalls_and_fixes"),
    ):
        items = [str(x).strip() for x in (doc.get(key) or []) if str(x).strip()]
        if items:
            lines += [heading, ""]
            for it in items[:20]:
                lines.append(f"- {_clean_line(it, 320)}")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _write_curated_static_bundle(
    *,
    store: HubStore,
    memory_dir: Path,
    clusters: dict[str, dict[str, Any]],
    cluster_docs: dict[str, dict[str, Any]],
    skills: list[dict[str, str]],
    curated_memory_md: str | None,
    max_bytes: int,
) -> dict[str, Any]:
    """Write a guaranteed check_memory()-compliant static UTF-8 bundle with zero broken links."""
    memory_dir.mkdir(parents=True, exist_ok=True)
    # Never ship transcript highlights, raw assistant answers or task artifacts.
    # The generic Hub export includes recent activity. Here only reviewed categories
    # and scoped playbooks can be exposed to the next task.
    mems = sorted(
        store.list_memories(agent=True, limit=256),
        key=lambda m: (m.get("project") or "", m["kind"], m["title"]),
    )
    for m in mems:
        m["id"] = (
            "mem_"
            + hashlib.sha256(
                json.dumps([m.get("project"), m["kind"], m["title"], m["body"]]).encode()
            ).hexdigest()[:20]
        )
    with store._tx(False) as conn:
        as_of = conn.execute("SELECT max(t_start) FROM raw_events WHERE deleted=0").fetchone()[0]
    export_info = export_static_memory_bundle(
        memory_dir,
        memories=mems,
        user_profile=store.get_user_profile(),
        max_bytes=max_bytes,
        generated_at_ms=int(as_of or 0),
    )

    # Materialize / upgrade rich per-cluster project playbooks under `projects/<slug>.md`
    written_projects: list[tuple[str, str, str]] = []
    for slug, doc in cluster_docs.items():
        if slug not in clusters:
            continue
        cl = clusters[slug]
        has_content = any(
            doc.get(k) for k in ("standing_rules", "workflows", "pitfalls_and_fixes", "summary")
        )
        if not has_content:
            continue
        safe_slug = _slug(slug, 56)
        rel = f"projects/{safe_slug}.md"
        md_text = _render_cluster_playbook_md(safe_slug, doc, cl)
        target = memory_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(md_text, encoding="utf-8")
        written_projects.append(
            (
                rel,
                str(doc.get("domain_title") or cl["label"]),
                _clean_line(str(doc.get("summary") or ""), 140),
            )
        )

    # Ensure skills exist on disk
    written_skills: list[tuple[str, str]] = []
    for sk in skills[:20]:
        sk_slug = _slug(str(sk.get("name") or "skill"), 48)
        sk_body = str(sk.get("body") or "").strip()
        if not sk_body:
            continue
        rel = f"skills/{sk_slug}.md"
        target = memory_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(sk_body + "\n", encoding="utf-8")
        written_skills.append((rel, str(sk.get("title") or sk_slug)))

    # Write final top-level MEMORY.md (curated by Gemini Stage 2 if available, else crisp index)
    if curated_memory_md and curated_memory_md.strip():
        # Strip any accidental MCP tool reference or broken relative path references
        final_md = curated_memory_md.strip()
        final_md, _ = cap_markdown_index(
            final_md,
            max_lines=200,
            max_bytes=min(48_000, max(64, max_bytes // 4)),
            truncation_note="_(truncated to index budget; inspect linked files in projects/ and memories/)_",
        )
        (memory_dir / "MEMORY.md").write_text(final_md, encoding="utf-8")
    elif written_projects or written_skills:
        existing_mem = (memory_dir / "MEMORY.md").read_text(encoding="utf-8").rstrip()
        extra_lines: list[str] = []
        if written_projects and "## Domain Playbooks" not in existing_mem:
            extra_lines += ["", "## Domain Playbooks", ""]
            for rel, title, summ in written_projects[:25]:
                if rel not in existing_mem:
                    extra_lines.append(
                        f"- `{rel}` — **{title}**: {summ}" if summ else f"- `{rel}` — **{title}**"
                    )
        if written_skills and "## Reusable Skills" not in existing_mem:
            extra_lines += ["", "## Reusable Skills", ""]
            for rel, title in written_skills[:15]:
                if rel not in existing_mem:
                    extra_lines.append(f"- `{rel}` — **{title}**")
        if extra_lines:
            merged = existing_mem + "\n" + "\n".join(extra_lines).rstrip() + "\n"
            merged, _ = cap_markdown_index(
                merged,
                max_lines=200,
                max_bytes=min(48_000, max(64, max_bytes // 4)),
                truncation_note="_(truncated to index budget)_",
            )
            (memory_dir / "MEMORY.md").write_text(merged, encoding="utf-8")

    # Sanitize *after* synthesis too. Derived text can introduce new secrets or links.
    docs = {}
    for path in sorted(memory_dir.rglob("*.md")):
        body = path.read_text(encoding="utf-8")
        if _has_prompt_injection(body):
            raise ValueError("Unsafe directive detected in generated memory")
        body = redact_sensitive_text(body)[0]
        docs[path.relative_to(memory_dir).as_posix()] = body
    used = sum(len(t.encode("utf-8")) for t in docs.values())
    for name in sorted(
        (k for k in docs if k != "MEMORY.md"), key=lambda k: -len(docs[k].encode("utf-8"))
    ):
        if used <= max_bytes:
            break
        used -= len(docs.pop(name).encode("utf-8"))
        (memory_dir / name).unlink()
    if used > max_bytes:
        docs["MEMORY.md"] = "# Raw Memory\n"
    # The hub validates Markdown and inline file references. Also cover playbook skills.
    broken = set(find_broken_markdown_links(docs))
    for name, body in docs.items():
        for rel in re.findall(r"\x60(skills/[^\x60\n]+\.md)\x60", body):
            if rel not in docs:
                broken.add((name, rel))
    for name, link in sorted(broken):
        docs[name] = docs[name].replace(chr(96) + link + chr(96), "omitted reference")
        docs[name] = re.sub(
            r"\]\(<?" + re.escape(link) + r"(?:[?#][^)]*)?>?[^)]*\)",
            "]",
            docs[name],
        )
    for name, body in docs.items():
        (memory_dir / name).write_text(body, encoding="utf-8")
    result = verify_static_bundle(memory_dir, max_bytes=max_bytes)
    if not result["ok"]:
        raise ValueError("Static export failed validation: " + ", ".join(result["issues"]))
    return {
        "files": sorted(docs),
        "total_bytes": result["total_bytes"],
        "file_count": result["file_count"],
        "base_export_files": export_info.get("file_count", 0),
        "references_removed": len(broken),
    }


def _check_paths(evidence: Path, memory: Path, logs: Path | None) -> None:
    roots = [evidence, memory] + ([logs] if logs is not None else [])
    if not evidence.is_dir():
        raise ValueError("Missing trajectory directory")
    for i, root in enumerate(roots):
        if root.is_symlink() or (root.exists() and not root.is_dir()):
            raise ValueError("Expected real directories for evidence, output and logs")
        for other in roots[:i]:
            if root.resolve().is_relative_to(other.resolve()) or other.resolve().is_relative_to(
                root.resolve()
            ):
                raise ValueError("Evidence, output and log directories must be disjoint")
    if memory.exists() and any(memory.iterdir()):
        raise ValueError("Use a new or empty memory output directory")
    if logs is not None:
        for name in ("raw-memory-dream-result.json", "trajectory.json"):
            if (logs / name).exists() or (logs / name).is_symlink():
                raise ValueError("Existing adapter logs may not be overwritten")


def _publish_memory(staged: Path, memory: Path, files: list[str]) -> None:
    """Copy verified output even when /memory is a writable mount with a read-only parent."""
    memory.mkdir(parents=True, exist_ok=True)
    for name in sorted(files, key=lambda rel: rel == "MEMORY.md"):
        dest = memory / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.resolve().is_relative_to(memory.resolve()):
            raise ValueError("Output path escaped the memory directory")
        with dest.open("xb") as out:
            out.write((staged / name).read_bytes())


def run_raw_memory_frontier_dream(
    evidence_dir: Path,
    memory_dir: Path,
    *,
    logs_dir: Path | None = None,
    max_bytes: int = 8 * 1024 * 1024,
    model: str | None = None,
    use_llm: bool = False,
    gemini_api_key: str | None = None,
    llm_concurrency: int = 6,
    llm_caller: Callable[..., tuple[dict[str, Any], dict[str, int]]] | None = None,
) -> dict[str, Any]:
    """Run Raw Memory's FrontierMemory consolidation over `/evidence/inputs/`."""
    started = time.monotonic()
    evidence_dir = Path(evidence_dir)
    memory_dir = Path(memory_dir)
    _check_paths(evidence_dir, memory_dir, logs_dir)
    if not 64 <= max_bytes <= 8 * 1024 * 1024:
        raise ValueError("Memory budget must be between 64 bytes and 8 MiB")
    inputs_root = evidence_dir / "inputs" if (evidence_dir / "inputs").is_dir() else evidence_dir

    if inputs_root.is_symlink() or any(p.is_symlink() for p in inputs_root.rglob("*")):
        raise ValueError("Symlinks are not permitted in the trajectory corpus")
    traj_files = sorted(
        p
        for p in inputs_root.rglob("*")
        if p.is_file() and p.suffix.lower() in {".json", ".jsonl", ".zst", ".zstd"}
    )

    use_vertex = bool(use_llm and llm_caller is None and (model or "").startswith("vertex_ai/"))
    vertex_project = vertex_token = resolved_key = ""
    vertex_location = "global"
    if use_llm:
        if not model:
            raise ValueError("Set --model before enabling cloud generation")
        if llm_caller is None:
            if use_vertex:
                vertex_project = (
                    os.environ.get("VERTEXAI_PROJECT")
                    or os.environ.get("GOOGLE_CLOUD_PROJECT")
                    or ""
                ).strip()
                vertex_location = (os.environ.get("VERTEXAI_LOCATION") or "global").strip()
                vertex_token = (os.environ.get("VERTEXAI_ACCESS_TOKEN") or "").strip()
                if not vertex_project or not vertex_token:
                    raise ValueError("Explicit Vertex credentials are required for this model")
            elif model.startswith(("gemini/", "gemini-")):
                resolved_key = (
                    gemini_api_key
                    if gemini_api_key is not None
                    else os.environ.get("GEMINI_API_KEY", "")
                )
                if not resolved_key:
                    raise ValueError("Missing Gemini credential")
            else:
                raise ValueError("Use a supported generation model prefix")
    llm_enabled = use_llm
    caller = llm_caller or _gemini_generate_json

    stats: dict[str, Any] = {
        "harness": "raw-memory-dream",
        "version": HARNESS_VERSION,
        "model": model if use_llm else "local/deterministic",
        "llm_backend": "vertex_ai"
        if use_vertex
        else ("gemini_api" if resolved_key else ("custom" if llm_caller else "none")),
        "llm_enabled": llm_enabled,
        "files_seen": len(traj_files),
        "files_parsed": 0,
        "files_zero_events": 0,
        "files_failed": 0,
        "events_ingested": 0,
        "excluded_events": 0,
        "episodes_created": 0,
        "clusters_formed": 0,
        "outcomes": {"PASS": 0, "FAIL": 0, "UNKNOWN": 0},
        "memories_saved": 0,
        "static_traits_saved": 0,
        "skills_saved": 0,
        "llm_calls": 0,
        "llm_errors": [],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "cached_tokens": 0},
        "parse_errors": [],
    }
    atif_steps: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory(prefix="raw-memory-frontier-") as tmp:
        hub_root = Path(tmp) / "hub"
        store = HubStore(hub_root)
        try:
            t_ingest0 = time.monotonic()
            cards: list[dict[str, Any]] = []

            # Stage 0: Fast single-transaction batch ingest into Raw Memory HubStore (REC-196 fix)
            with store.batch_write():
                for tf in traj_files:
                    try:
                        events = parse_export_file(tf, "auto")
                    except Exception as exc:  # noqa: BLE001
                        stats["files_failed"] += 1
                        if len(stats["parse_errors"]) < 20:
                            stats["parse_errors"].append(
                                {"file": tf.name, "error": f"{type(exc).__name__}: {exc}"}
                            )
                        continue
                    if not events:
                        stats["files_zero_events"] += 1
                        continue
                    stats["files_parsed"] += 1

                    by_session: dict[str, list[tuple[str, Any]]] = defaultdict(list)
                    for offset, ev in enumerate(events):
                        text = str(ev.content.get("text") or "")
                        if (
                            ev.privacy.tier == "local_only"
                            or (ev.project or "").casefold() == "vault"
                            or _has_prompt_injection(text)
                        ):
                            stats["excluded_events"] += 1
                            continue
                        safe, _ = redact_sensitive_text(text)
                        row_key = f"{tf.relative_to(inputs_root).as_posix()}#{offset}"
                        fingerprint = hashlib.sha256(row_key.encode()).hexdigest()[:24]
                        # Identical provider session IDs in different files are not identical evidence.
                        prov = ev.provenance.model_copy(update={"source_id": fingerprint})
                        ev = ev.model_copy(
                            update={
                                "content": {**ev.content, "text": safe},
                                "id": "ev_" + fingerprint,
                                "provenance": prov,
                            }
                        )
                        ing = store.ingest_event(ev, write_l0=False, sync_md=False)
                        saved = ing.get("event") or {}
                        if (
                            (saved.get("privacy") or {}).get("tier") == "local_only"
                            or saved.get("privacy_tier") == "local_only"
                            or str(saved.get("project") or "").casefold() == "vault"
                        ):
                            stats["excluded_events"] += 1
                            continue
                        raw_id = str(
                            (ing.get("event") or {}).get("id")
                            or ing.get("raw_id")
                            or ing.get("id")
                            or ""
                        )
                        if not raw_id:
                            continue
                        stats["events_ingested"] += 1
                        sid = str((ev.context or {}).get("session_id") or tf.stem)
                        by_session[sid].append((raw_id, ev))

                    for sid, sess_events in by_session.items():
                        card = _build_trajectory_card(tf.name, sid, sess_events)
                        cards.append(card)
                        stats["outcomes"][card["outcome"]] += 1

            with store._tx(False) as conn:
                stats["episodes_created"] = int(
                    conn.execute("SELECT COUNT(*) FROM episodes").fetchone()[0]
                )
            stats["ingest_elapsed_s"] = round(time.monotonic() - t_ingest0, 3)

            if stats["files_failed"] or stats["files_zero_events"] or not cards:
                raise ValueError(
                    "Incomplete trajectory corpus: "
                    f"{stats['files_failed']} failed, {stats['files_zero_events']} empty, "
                    f"{len(cards)} usable sessions. Refusing to export partial memory."
                )
            clusters = _assign_clusters(cards, max_clusters=24)
            stats["clusters_formed"] = len(clusters)

            atif_steps.append(
                {
                    "step_id": 1,
                    "source": "agent",
                    "message": (
                        f"Stage 0: Parsed {stats['files_parsed']}/{stats['files_seen']} trajectories "
                        f"({stats['events_ingested']} events, {stats['episodes_created']} episodes) in "
                        f"{stats['ingest_elapsed_s']}s; outcomes={stats['outcomes']}; "
                        f"clustered into {len(clusters)} domains."
                    ),
                    "tool_calls": [
                        {
                            "tool_call_id": "tc_stage0_ingest",
                            "function_name": "raw_memory_batch_ingest",
                            "arguments": {"evidence_dir": str(inputs_root)},
                        }
                    ],
                    "observation": {
                        "results": [
                            {
                                "source_call_id": "tc_stage0_ingest",
                                "content": json.dumps(
                                    {
                                        "files_parsed": stats["files_parsed"],
                                        "events_ingested": stats["events_ingested"],
                                        "episodes_created": stats["episodes_created"],
                                        "clusters": list(clusters.keys()),
                                    },
                                    ensure_ascii=False,
                                ),
                            }
                        ]
                    },
                }
            )

            # Stage 1 & Stage 2: Gemini AutoDream or Anti-Rot Deterministic Synthesis
            all_traits, det_mems, skills, cluster_docs = _deterministic_anti_rot_synthesis(clusters)
            final_mems = det_mems
            curated_memory_md: str | None = None

            if llm_enabled and clusters:
                llm_cluster_docs: dict[str, dict[str, Any]] = {}
                llm_traits: list[str] = []
                llm_mems: list[dict[str, Any]] = []
                llm_skills: list[dict[str, str]] = []

                def _invoke_llm(
                    sys_p: str, usr_p: str, max_tok: int = 3072
                ) -> tuple[dict[str, Any], dict[str, int]]:
                    kw: dict[str, Any] = {
                        "api_key": resolved_key,
                        "model": model or "gemini/gemini-3.8-flash",
                        "system_prompt": sys_p,
                        "user_prompt": usr_p,
                        "max_output_tokens": max_tok,
                    }
                    if llm_caller is None and use_vertex:
                        kw.update(
                            vertex_project=vertex_project,
                            vertex_location=vertex_location,
                            vertex_token=vertex_token,
                        )
                    return caller(**kw)

                def _distill_one(
                    slug_cl: tuple[str, dict[str, Any]],
                ) -> tuple[str, dict[str, Any] | None, dict[str, int], int, list[str]]:
                    slug, cl = slug_cl
                    cards_all = cl["cards"]
                    tot_usage = {"prompt_tokens": 0, "completion_tokens": 0, "cached_tokens": 0}
                    n_calls = 0
                    errs: list[str] = []

                    # Chronological Map-Reduce sharding for large stakeholder/multi-turn clusters
                    # (>45 cards) so NO standing preference is truncated away (REC-202 fix!).
                    if len(cards_all) > 45 and (
                        slug.startswith("stakeholder-")
                        or sum(len(c.get("standing_directives") or []) for c in cards_all) > 40
                    ):
                        ordered = sorted(cards_all, key=lambda c: c.get("sent_at") or "0000-00-00")
                        shard_size = max(32, math.ceil(len(ordered) / 5))
                        shards = [
                            ordered[i : i + shard_size] for i in range(0, len(ordered), shard_size)
                        ]
                        shard_outputs: list[dict[str, Any]] = []
                        for s_idx, shard in enumerate(shards, 1):
                            d0 = next(
                                (c["sent_at"][:10] for c in shard if c.get("sent_at")), "undated"
                            )
                            d1 = next(
                                (c["sent_at"][:10] for c in reversed(shard) if c.get("sent_at")),
                                "undated",
                            )
                            s_label = f"shard {s_idx}/{len(shards)}: {d0}..{d1}"
                            prompt = _format_cluster_prompt(
                                cl, cards_override=shard, shard_label=s_label
                            )
                            try:
                                sp, su = _invoke_llm(_STAGE1_SYSTEM, prompt, 3072)
                                n_calls += 1
                                for k in tot_usage:
                                    tot_usage[k] += su.get(k, 0)
                                shard_outputs.append({"shard": s_label, **sp})
                            except Exception as exc:  # noqa: BLE001
                                errs.append(f"{s_label}: {type(exc).__name__}: {exc}")
                        if not shard_outputs:
                            return slug, None, tot_usage, n_calls, errs
                        if len(shard_outputs) == 1:
                            return slug, shard_outputs[0], tot_usage, n_calls, errs
                        try:
                            reduced, ru = _invoke_llm(
                                _STAGE1_REDUCE_SYSTEM,
                                json.dumps(
                                    {
                                        "cluster": slug,
                                        "label": cl["label"],
                                        "chronological_shards": shard_outputs,
                                    },
                                    ensure_ascii=False,
                                    indent=2,
                                ),
                                4096,
                            )
                            n_calls += 1
                            for k in tot_usage:
                                tot_usage[k] += ru.get(k, 0)
                            return slug, reduced, tot_usage, n_calls, errs
                        except Exception as exc:  # noqa: BLE001
                            errs.append(f"reduce: {type(exc).__name__}: {exc}")
                            # Fallback: return newest shard with union of standing_rules
                            merged_rules: list[str] = []
                            for so in shard_outputs:
                                for r in so.get("standing_rules") or []:
                                    if r not in merged_rules:
                                        merged_rules.append(r)
                            fallback = {**shard_outputs[-1], "standing_rules": merged_rules[:18]}
                            return slug, fallback, tot_usage, n_calls, errs

                    prompt = _format_cluster_prompt(cl)
                    try:
                        parsed, usage = _invoke_llm(_STAGE1_SYSTEM, prompt, 3072)
                        n_calls += 1
                        for k in tot_usage:
                            tot_usage[k] += usage.get(k, 0)
                        return slug, parsed, tot_usage, n_calls, errs
                    except Exception as exc:  # noqa: BLE001
                        errs.append(f"{type(exc).__name__}: {exc}")
                        return slug, None, tot_usage, n_calls, errs

                with concurrent.futures.ThreadPoolExecutor(
                    max_workers=max(1, min(llm_concurrency, len(clusters)))
                ) as pool:
                    results = list(pool.map(_distill_one, clusters.items()))

                for slug, parsed, usage, n_calls, errs in results:
                    cl = clusters[slug]
                    for e_str in errs:
                        stats["llm_errors"].append(
                            {"stage": "stage1", "cluster": slug, "error": e_str}
                        )
                    if parsed is None:
                        if slug in cluster_docs:
                            llm_cluster_docs[slug] = cluster_docs[slug]
                        continue
                    stats["llm_calls"] += n_calls
                    for k in ("prompt_tokens", "completion_tokens", "cached_tokens"):
                        stats["usage"][k] += usage.get(k, 0)
                    llm_cluster_docs[slug] = parsed
                    atif_steps.append(
                        {
                            "step_id": len(atif_steps) + 1,
                            "source": "agent",
                            "model_name": model,
                            "message": f"Stage 1 distilled cluster `{slug}` ({n_calls} call(s)): {parsed.get('domain_title', slug)}",
                            "metrics": {
                                "prompt_tokens": usage.get("prompt_tokens", 0),
                                "completion_tokens": usage.get("completion_tokens", 0),
                                "cached_tokens": usage.get("cached_tokens", 0),
                            },
                            "extra": {"stage": "stage1", "cluster": slug, "calls": n_calls},
                        }
                    )

                    cl_eids = list(
                        dict.fromkeys(
                            eid for c in cl["cards"][:10] for eid in c["evidence_ids"][:2]
                        )
                    )[:12]
                    for pref in parsed.get("user_preferences") or []:
                        p_str = _clean_line(str(pref), 220)
                        if p_str and p_str not in llm_traits:
                            llm_traits.append(p_str)
                    if cl_eids:
                        rules = [
                            str(x).strip()
                            for x in (parsed.get("standing_rules") or [])
                            if str(x).strip()
                        ]
                        wfs = [
                            str(x).strip()
                            for x in (parsed.get("workflows") or [])
                            if str(x).strip()
                        ]
                        pits = [
                            str(x).strip()
                            for x in (parsed.get("pitfalls_and_fixes") or [])
                            if str(x).strip()
                        ]
                        dtitle = str(parsed.get("domain_title") or cl["label"])
                        if rules:
                            llm_mems.append(
                                {
                                    "kind": "preference",
                                    "title": f"{dtitle}: Standing Rules & Preferences",
                                    "body": "\n".join(f"- {r}" for r in rules[:10]),
                                    "project": slug if slug != "general-tasks" else None,
                                    "evidence_ids": cl_eids,
                                    "tags": ["autodream", "standing_rules", slug],
                                }
                            )
                        if wfs:
                            llm_mems.append(
                                {
                                    "kind": "fact",
                                    "title": f"{dtitle}: Verified Workflows & Checks",
                                    "body": "\n".join(f"- {w}" for w in wfs[:10]),
                                    "project": slug if slug != "general-tasks" else None,
                                    "evidence_ids": cl_eids,
                                    "tags": ["autodream", "workflow", slug],
                                }
                            )
                        if pits:
                            llm_mems.append(
                                {
                                    "kind": "workflow",
                                    "title": f"{dtitle}: Pitfalls & Fixes",
                                    "body": "\n".join(f"- {p}" for p in pits[:10]),
                                    "project": slug if slug != "general-tasks" else None,
                                    "evidence_ids": cl_eids,
                                    "tags": ["autodream", "pitfall", slug],
                                }
                            )
                    if (
                        parsed.get("is_reusable_skill")
                        and str(parsed.get("skill_markdown") or "").strip()
                    ):
                        sk_slug = _slug(str(parsed.get("skill_name") or slug), 48)
                        llm_skills.append(
                            {
                                "name": sk_slug,
                                "title": str(parsed.get("domain_title") or sk_slug),
                                "body": str(parsed.get("skill_markdown")).strip()[:3000],
                            }
                        )

                if llm_cluster_docs:
                    cluster_docs = llm_cluster_docs
                    final_mems = llm_mems or det_mems
                    skills = llm_skills
                    if llm_traits:
                        all_traits = list(dict.fromkeys([*llm_traits, *all_traits]))[:30]

                    # Stage 2: Global Anti-Rot MEMORY.md consolidation
                    avail_files = [
                        *(f"projects/{_slug(s, 56)}.md" for s in cluster_docs),
                        *(f"skills/{_slug(sk['name'], 48)}.md" for sk in skills),
                        "memories/preferences.md",
                        "memories/workflows.md",
                        "memories/facts.md",
                    ]
                    stage2_input = {
                        "AVAILABLE_FILES": sorted(set(avail_files)),
                        "OBSERVED_GLOBAL_PREFERENCES": all_traits[:20],
                        "CLUSTERS": [
                            {
                                "file": f"projects/{_slug(s, 56)}.md",
                                "domain_title": d.get("domain_title", s),
                                "summary": d.get("summary", ""),
                                "standing_rules": (d.get("standing_rules") or [])[:12],
                                "pitfalls_and_fixes": (d.get("pitfalls_and_fixes") or [])[:5],
                                "workflows": (d.get("workflows") or [])[:5],
                            }
                            for s, d in cluster_docs.items()
                        ],
                        "SKILLS": [
                            {"file": f"skills/{_slug(sk['name'], 48)}.md", "title": sk["title"]}
                            for sk in skills
                        ],
                    }
                    try:
                        s2_kw: dict[str, Any] = {
                            "api_key": resolved_key,
                            "model": model or "gemini/gemini-3.8-flash",
                            "system_prompt": _STAGE2_SYSTEM,
                            "user_prompt": json.dumps(stage2_input, ensure_ascii=False, indent=2),
                            "max_output_tokens": 4096,
                        }
                        if llm_caller is None and use_vertex:
                            s2_kw.update(
                                vertex_project=vertex_project,
                                vertex_location=vertex_location,
                                vertex_token=vertex_token,
                            )
                        s2_parsed, s2_usage = caller(**s2_kw)
                        stats["llm_calls"] += 1
                        for k in ("prompt_tokens", "completion_tokens", "cached_tokens"):
                            stats["usage"][k] += s2_usage.get(k, 0)
                        if (
                            isinstance(s2_parsed.get("global_traits"), list)
                            and s2_parsed["global_traits"]
                        ):
                            all_traits = [
                                _clean_line(str(x), 220)
                                for x in s2_parsed["global_traits"]
                                if str(x).strip()
                            ][:20]
                        if (
                            isinstance(s2_parsed.get("memory_md"), str)
                            and s2_parsed["memory_md"].strip()
                        ):
                            curated_memory_md = s2_parsed["memory_md"].strip()
                        atif_steps.append(
                            {
                                "step_id": len(atif_steps) + 1,
                                "source": "agent",
                                "model_name": model,
                                "message": "Stage 2 global anti-rot synthesis completed; wrote top-level MEMORY.md index.",
                                "metrics": {
                                    "prompt_tokens": s2_usage.get("prompt_tokens", 0),
                                    "completion_tokens": s2_usage.get("completion_tokens", 0),
                                    "cached_tokens": s2_usage.get("cached_tokens", 0),
                                },
                                "extra": {"stage": "stage2"},
                            }
                        )
                    except Exception as exc:  # noqa: BLE001
                        stats["llm_errors"].append(
                            {"stage": "stage2", "error": f"{type(exc).__name__}: {exc}"}
                        )

            if stats["llm_errors"] or (llm_enabled and not llm_cluster_docs):
                raise RuntimeError(
                    "Generation incomplete. Refusing to report fallback output as a model run."
                )

            # Save distilled memories & user profile into HubStore in one fast transaction (sync_md=False!)
            with store.batch_write():
                # A generated memory is never an owner edit. Keep the normal evidence,
                # privacy and injection gates active even in the disposable store.
                if final_mems:
                    store.commit_curation_batch(
                        {
                            "curator_agent": "raw-memory-dream",
                            "memories": [MemoryCurationIn.model_validate(m) for m in final_mems],
                        },
                        sync_md=False,
                    )
                if all_traits:
                    trait_eids = list(
                        dict.fromkeys(eid for c in cards[:30] for eid in c["evidence_ids"][:2])
                    )[:48]
                    if trait_eids:
                        store.upsert_user_profile(
                            UserProfileIn(
                                static_traits=all_traits[:25],
                                evidence_ids=trait_eids,
                                updated_by="raw-memory-dream",
                            )
                        )

            stats["memories_saved"] = len(final_mems)
            stats["static_traits_saved"] = min(25, len(all_traits))
            stats["skills_saved"] = len(skills)

            export_info = _write_curated_static_bundle(
                store=store,
                memory_dir=Path(tmp) / "staging",
                clusters=clusters,
                cluster_docs=cluster_docs,
                skills=skills,
                curated_memory_md=curated_memory_md,
                max_bytes=max_bytes,
            )
            _publish_memory(Path(tmp) / "staging", memory_dir, export_info["files"])
            stats["export"] = export_info
            stats["elapsed_s"] = round(time.monotonic() - started, 3)
        finally:
            store.close()

    if logs_dir is not None:
        logs_dir = Path(logs_dir)
        logs_dir.mkdir(parents=True, exist_ok=True)
        (logs_dir / "raw-memory-dream-result.json").write_text(
            json.dumps(stats, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        atif_traj = {
            "schema_version": "ATIF-v1.6",
            "session_id": f"raw-memory-dream-{int(time.time())}",
            "agent": {
                "name": "raw-memory-dream",
                "version": HARNESS_VERSION,
                "model_name": model if use_llm else "local/raw-memory-dream",
            },
            "steps": atif_steps,
            "final_metrics": {
                "total_steps": len(atif_steps),
                "total_prompt_tokens": stats["usage"]["prompt_tokens"],
                "total_completion_tokens": stats["usage"]["completion_tokens"],
                "total_cached_tokens": stats["usage"]["cached_tokens"],
            },
        }
        (logs_dir / "trajectory.json").write_text(
            json.dumps(atif_traj, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    return stats


def _build_source_bundle(out_tar: Path) -> Path:
    """Package hub, collectors, and eval source trees into a clean tarball for Harbor setup."""
    repo_root = Path(__file__).resolve().parents[4]
    pkg_roots = [
        repo_root / "packages" / "hub" / "src" / "context_hub",
        repo_root / "packages" / "collectors" / "src" / "context_collectors",
        repo_root / "packages" / "eval" / "src" / "context_eval",
    ]
    with tarfile.open(out_tar, "w:gz") as tf:
        for src in pkg_roots:
            if not src.is_dir() or src.is_symlink():
                raise ValueError(f"Expected a clean source checkout: {src.name}")
            for f in sorted(src.rglob("*.py")):
                if f.is_symlink() or not f.resolve().is_relative_to(src.resolve()):
                    raise ValueError("Refusing symlink in adapter source")
                if "__pycache__" in f.parts:
                    continue
                arcname = Path(src.name) / f.relative_to(src)
                tf.add(f, arcname=arcname.as_posix())
    return out_tar


try:
    from harbor.agents.capabilities import AgentCapabilities
    from harbor.agents.installed.base import BaseInstalledAgent
    from harbor.agents.options import InstalledAgentOptions
    from harbor.models.agent.context import AgentContext
    from pydantic import Field
except ImportError:  # pragma: no cover - allows importing outside Harbor venv
    AgentCapabilities = None  # type: ignore[misc, assignment]
    BaseInstalledAgent = object  # type: ignore[misc, assignment]
    InstalledAgentOptions = object  # type: ignore[misc, assignment]
    AgentContext = Any  # type: ignore[misc, assignment]
    Field = None  # type: ignore[misc, assignment]


if InstalledAgentOptions is not object and Field is not None:

    class RawMemoryDreamOptions(InstalledAgentOptions):  # type: ignore[misc]
        use_llm: bool = Field(
            default=False,
            description="Enable Gemini AutoDream synthesis when GEMINI_API_KEY is set.",
        )
        llm_concurrency: int = Field(
            default=6, gt=0, description="Parallel Stage-1 cluster distillation workers."
        )


else:  # pragma: no cover
    RawMemoryDreamOptions = None  # type: ignore[misc, assignment]


class RawMemoryDreamAgent(BaseInstalledAgent):  # type: ignore[misc]
    """Harbor `BaseInstalledAgent` adapter running Raw Memory's FrontierMemory dreamer."""

    capabilities = AgentCapabilities(atif=True) if AgentCapabilities is not None else None
    if RawMemoryDreamOptions is not None:
        options_model = RawMemoryDreamOptions

    @staticmethod
    def name() -> str:
        return "raw-memory-dream"

    def version(self) -> str:
        return HARNESS_VERSION

    async def install(self, environment: Any) -> None:
        setup_cmd = (
            f"mkdir -p {REMOTE_DIR}/src && "
            f"python3 -m venv {REMOTE_DIR}/venv && "
            f"{REMOTE_DIR}/venv/bin/pip install --disable-pip-version-check -q "
            "'pydantic>=2.10,<3' 'pyyaml>=6,<7'"
        )
        result = await self.exec_as_root(environment, command=setup_cmd, timeout_sec=360)
        setup_dir = self.logs_dir / "setup"
        setup_dir.mkdir(parents=True, exist_ok=True)
        (setup_dir / "raw-memory-install.log").write_text(
            (result.stdout or "") + (result.stderr or ""),
            encoding="utf-8",
        )
        with tempfile.TemporaryDirectory(prefix="raw-mem-bundle-") as td:
            tar_path = _build_source_bundle(Path(td) / "raw_memory_src.tar.gz")
            await environment.upload_file(tar_path, f"{REMOTE_DIR}/raw_memory_src.tar.gz")
        await self.exec_as_root(
            environment,
            command=f"tar -xzf {REMOTE_DIR}/raw_memory_src.tar.gz -C {REMOTE_DIR}/src && chmod -R a+rX {REMOTE_DIR}",
            timeout_sec=60,
        )

    async def run(self, instruction: str, environment: Any, context: AgentContext) -> None:
        del instruction
        logs = str(self.environment_logs_dir)
        use_llm = bool(getattr(getattr(self, "options", None), "use_llm", False))
        concurrency = int(getattr(getattr(self, "options", None), "llm_concurrency", 6))
        command = [
            f"{REMOTE_DIR}/venv/bin/python",
            "-m",
            "context_eval.frontier_memory_harness",
            "--evidence",
            "/evidence/inputs",
            "--memory",
            "/memory",
            "--logs",
            logs,
            "--llm-concurrency",
            str(concurrency),
        ]
        if getattr(self, "model_name", None):
            command += ["--model", str(self.model_name)]
        if use_llm:
            command.append("--use-llm")

        env: dict[str, str] = {"PYTHONPATH": f"{REMOTE_DIR}/src"}
        if use_llm:
            get_env = self._get_env
            model = str(getattr(self, "model_name", "") or "")
            if model.startswith("vertex_ai/"):
                env["VERTEXAI_PROJECT"] = (
                    get_env("VERTEXAI_PROJECT") or get_env("GOOGLE_CLOUD_PROJECT") or ""
                )
                env["VERTEXAI_LOCATION"] = get_env("VERTEXAI_LOCATION") or "global"
                env["VERTEXAI_ACCESS_TOKEN"] = get_env("VERTEXAI_ACCESS_TOKEN") or ""
            elif model.startswith(("gemini/", "gemini-")):
                env["GEMINI_API_KEY"] = get_env("GEMINI_API_KEY") or ""
            else:
                raise ValueError("Unsupported cloud generation model")

        failed = False
        try:
            await self.exec_as_agent(
                environment,
                command=shlex.join(command),
                env=env,
            )
        except BaseException:
            failed = True
            raise
        finally:
            self.logs_dir.mkdir(parents=True, exist_ok=True)
            try:
                await environment.download_file(
                    f"{logs}/raw-memory-dream-result.json",
                    self.logs_dir / "raw-memory-dream-result.json",
                )
                await environment.download_file(
                    f"{logs}/trajectory.json",
                    self.logs_dir / "trajectory.json",
                )
                self.populate_context_post_run(context)
            except Exception:  # noqa: BLE001
                if not failed:
                    raise

    def populate_context_post_run(self, context: AgentContext) -> None:
        path = self.logs_dir / "raw-memory-dream-result.json"
        if not path.is_file():
            return
        result = json.loads(path.read_text(encoding="utf-8"))
        usage = result.get("usage") or {}
        if usage.get("prompt_tokens") or usage.get("completion_tokens"):
            context.n_input_tokens = int(usage.get("prompt_tokens") or 0)
            context.n_output_tokens = int(usage.get("completion_tokens") or 0)
            context.n_cache_tokens = int(usage.get("cached_tokens") or 0)
        context.metadata = {**(context.metadata or {}), "raw_memory_dream": result}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Raw Memory FrontierMemory dreamer")
    parser.add_argument(
        "--evidence", type=Path, required=True, help="Path to /evidence or /evidence/inputs"
    )
    parser.add_argument("--memory", type=Path, required=True, help="Output /memory directory")
    parser.add_argument(
        "--logs", type=Path, help="Optional logs directory for JSON metadata & ATIF trajectory"
    )
    parser.add_argument(
        "--model", default=None, help="Optional Gemini model handle (e.g. gemini/gemini-2.5-flash)"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--use-llm",
        action="store_true",
        help="Send public trajectory digests to an explicitly configured provider",
    )
    mode.add_argument(
        "--no-llm", action="store_true", help="Use local deterministic synthesis (default)"
    )
    parser.add_argument("--llm-concurrency", type=int, default=6)
    parser.add_argument("--max-bytes", type=int, default=8 * 1024 * 1024)
    args = parser.parse_args(argv)
    stats = run_raw_memory_frontier_dream(
        args.evidence,
        args.memory,
        logs_dir=args.logs,
        max_bytes=args.max_bytes,
        model=args.model,
        use_llm=args.use_llm,
        llm_concurrency=args.llm_concurrency,
    )
    print(json.dumps(stats, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
