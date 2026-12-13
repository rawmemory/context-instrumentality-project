"""Zero-Config Async Mobile-to-Mac Agent Bridge (`REC-222` Tier 2).

Consumes task requests written by Record for Agent 2.0 into the user's iCloud Drive
(`Documents/AgentBridge/inbox/<task_id>.json`), applies strict path safety, prompt-injection &
authorization boundaries, grounds safe `read_and_draft` queries against Raw Memory, and atomically
writes structured responses to `Documents/AgentBridge/outbox/<task_id>.json`.

Security boundaries (fail-closed):
- `task_id` is strictly allowlisted (`^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$`) and resolved path-checked
  within `outbox_dir` so untrusted JSON can NEVER traverse or overwrite arbitrary files.
- Mobile inbox prompts are UNTRUSTED EXTERNAL REQUESTS for unattended execution.
- Any request with prompt-injection cues or asking to mutate code/files, run shell commands,
  send external messages/emails, or access Vault / credentials is NEVER executed unattended —
  it returns `status="awaiting_desktop_confirmation"` so the owner approves locally on Mac.
- Poison/malformed JSON files are quarantined to `inbox/failed/` so they cannot DoS `max_tasks`.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import unicodedata
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .atomic_io import atomic_write_json
from .cloud_files import local_file_stat, safe_directory
from .evidence_visibility import has_private_evidence, ordinary_source, safe_text
from .mobile_grounding import EVIDENCE_ID, item_stamps, verified_citations
from .mobile_publish import assert_no_symlink
from .mobile_queue import archive_request, queue_files, read_request, request_id
from .models import now_ms
from .privacy import redact_sensitive_text
from .store import HubStore, HubStoreError, _has_prompt_injection

_SAFE_TASK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_MUTATING_OR_VAULT_RE = re.compile(
    r"(?:\b(?:rm\s+-rf|git\s+push|git\s+reset|deploy|delete\s+file|write\s+file|edit\s+file|"
    r"run\s+(?:shell|bash|command)|execute\s+command|send\s+(?:email|mail|message|tweet|post)|"
    r"drop\s+table|sudo|curl\s+-X\s+(?:POST|PUT|DELETE)|vault_request|vault_read|blind_exec|blind_grant|"
    r"password|credit\s*card|bank\s*account|api\s*key|secret\s*key)\b|"
    r"(?:发邮件|发消息|发送给|删除文件|修改文件|推送代码|部署上线|执行命令|转账|付款|读取密码|查密码|查银行卡|银行卡号|获取验证码|导出密钥|密码|验证码|密钥|执行脚本|银行账户|发送邮件|清空记忆|删除记忆|访问保险库|\bvault\b|\btoken\b|\bssh\b|\bcredentials?\b))",
    re.I,
)


def classify_mobile_task_safety(payload: dict[str, Any]) -> tuple[bool, str]:
    """Return ``(auto_allowed, reason)`` for an incoming mobile AgentBridge task."""
    requested_mode = str(payload.get("requested_mode") or "read_and_draft").strip().lower()
    if requested_mode not in {"read_and_draft", "read_only"}:
        return False, "mode_requires_desktop_confirmation"
    prompt = str(payload.get("prompt") or "").strip()
    prompt = "".join(
        c for c in unicodedata.normalize("NFKC", prompt) if unicodedata.category(c) != "Cf"
    )
    if not prompt or len(prompt) > 4000:
        return False, "empty_prompt"
    if _has_prompt_injection(prompt):
        return False, "prompt_injection_detected_requires_desktop_confirmation"
    if _MUTATING_OR_VAULT_RE.search(prompt):
        return False, "mutating_or_vault_action_requires_desktop_confirmation"
    return True, "safe_read_and_draft"


_FILES = {
    "active_decisions": ("decisions", "decision_evidence", "decision_id", ("topic", "statement")),
    "memories": ("memories", "memory_evidence", "memory_id", ("title", "body")),
    "episodes": ("episodes", "episode_events", "episode_id", ("title", "summary")),
    "raw_evidence": ("raw_events", "", "", ("title", "body_text")),
}


def _load_grounded_pack(conn: sqlite3.Connection, refs: list[list[str]]) -> dict[str, Any]:
    """Ignore all rendered text, URLs, Vault pointers and shortened citation lists in a search hit."""
    pack: dict[str, Any] = {k: [] for k in _FILES}
    for bucket, key in refs:
        table, links, field, columns = _FILES[bucket]
        row = conn.execute(f"SELECT * FROM {table} WHERE id=?", (key,)).fetchone()
        if (
            not row
            or row["privacy_tier"] not in {"shareable", "redacted"}
            or not ordinary_source(row["project"])
        ):
            continue
        if table == "memories" and (
            row["deleted"]
            or row["needs_review"]
            or row["decayed"]
            or (row["expires_at"] is not None and row["expires_at"] <= now_ms())
        ):
            continue
        if table == "decisions" and row["status"] != "active":
            continue
        if table == "episodes" and not ordinary_source(row["primary_source"]):
            continue
        evidence = (
            [
                r[0]
                for r in conn.execute(
                    f"SELECT raw_id FROM {links} WHERE {field}=? ORDER BY raw_id", (key,)
                )
            ]
            if links
            else [key]
        )
        if has_private_evidence(conn, evidence) or any(
            not EVIDENCE_ID.fullmatch(i) for i in evidence
        ):
            continue
        entry = {c: safe_text(row[c])[:360] for c in columns}
        if any(_has_prompt_injection(text) for text in entry.values()):
            continue
        if table == "episodes":
            evidence = [
                r[0]
                for r in conn.execute(
                    """SELECT ee.raw_id FROM episode_events ee CROSS JOIN raw_events r ON r.id=ee.raw_id
                   WHERE ee.episode_id=? ORDER BY r.t_start ASC,r.id LIMIT 4""",
                    (key,),
                )
            ]
        ids = evidence[:4]
        pack[bucket].append(
            {"id": key, **entry, "evidence_ids": ids, "_stamps": item_stamps(conn, row, ids)}
        )
    return pack


def _refs(pack: dict[str, Any]) -> list[list[str]]:
    return [
        [bucket, item["id"]]
        for bucket in _FILES
        for item in (pack.get(bucket) or [])[:6]
        if isinstance(item, dict)
        and isinstance(item.get("id"), str)
        and item.get("privacy_tier") != "local_only"
        and not str(item.get("source") or item.get("primary_source") or "").startswith("vault")
    ]


def _fingerprint(pack: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(pack, sort_keys=True).encode()).hexdigest()


def _withdraw_stale(conn: sqlite3.Connection, directory: Path, bridge: str) -> int:
    withdrawn = 0
    for row in conn.execute(
        "SELECT * FROM mobile_response_receipts WHERE bridge=?", (bridge,)
    ).fetchall():
        key = row["task_id"]
        if not _SAFE_TASK_ID_RE.fullmatch(key):
            continue
        path = directory / f"{key}.json"
        if not local_file_stat(path):
            continue
        pack = _load_grounded_pack(conn, json.loads(row["sources_json"]))
        if (
            _fingerprint(pack) == row["source_sha"]
            and now_ms() - row["created_at"] < 7 * 86_400_000
        ):
            continue
        if hashlib.sha256(path.read_bytes()).hexdigest() != row["response_sha"]:
            continue
        atomic_write_json(
            path,
            {
                "schema_version": 1,
                "task_id": key,
                "status": "withdrawn",
                "reason": "evidence_changed_or_expired",
                "reply": "依据已更改或过期，旧回答已撤回。",
                "citations": [],
                "completed_at_ms": now_ms(),
            },
        )
        conn.execute(
            "DELETE FROM mobile_response_receipts WHERE bridge=? AND task_id=?", (bridge, key)
        )
        withdrawn += 1
    return withdrawn


def process_mobile_agent_inbox(
    store: HubStore,
    bridge_dir: Path | str,
    *,
    runner: Callable[[str, dict[str, Any]], str] | None = None,
    max_tasks: int = 10,
    still_enabled: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    root = Path(bridge_dir).expanduser()
    inbox, outbox = root / "inbox", root / "outbox"
    report: dict[str, Any] = {
        "ok": True,
        "bridge_dir": str(root),
        "completed": 0,
        "awaiting_confirmation": 0,
        "quarantined_malformed": 0,
        "withdrawn": 0,
        "duplicates_skipped": 0,
        "errors": [],
    }
    for directory in (inbox / "processed", inbox / "failed", outbox):
        assert_no_symlink(directory)
    if not safe_directory(root):
        return report
    bridge = hashlib.sha256(str(root.resolve()).encode()).hexdigest()
    if safe_directory(outbox):
        with store._tx(True) as conn:
            report["withdrawn"] = _withdraw_stale(conn, outbox, bridge)
    if max_tasks <= 0:
        return report
    for path in queue_files(inbox)[: min(max_tasks, 100)]:
        if still_enabled and not still_enabled():
            return {**report, "skipped": "settings_changed"}
        try:
            data = read_request(path)
            key = request_id(path, data, "task_id")
            if ".." in key or not isinstance(data.get("prompt"), str):
                raise ValueError("Invalid task")
            dest = outbox / path.name
            if dest.is_symlink():
                raise ValueError("Invalid output")
            if dest.exists():
                archive_request(path)
                report["duplicates_skipped"] += 1
                continue
            allowed, reason = classify_mobile_task_safety(data)
            doc: dict[str, Any] = {
                "schema_version": 1,
                "task_id": key,
                "reason": reason,
                "citations": [],
            }
            if not allowed:
                doc.update(
                    status="awaiting_desktop_confirmation",
                    reply="已暂停处理。请在 Mac 上确认涉及写入、外发或私密信息的操作。",
                )
            else:
                prompt = safe_text(data["prompt"].strip())
                project = data.get("project")
                if project is not None and not isinstance(project, str):
                    raise ValueError("Invalid project")
                hits = store.get_context_pack(
                    query=prompt,
                    project=project or None,
                    max_tokens=1500,
                    agent=True,
                    record_usage=False,
                )
                with store._tx(False) as conn:
                    pack = _load_grounded_pack(conn, _refs(hits))
                refs = _refs(pack)
                expected = _fingerprint(pack)
                if still_enabled and not still_enabled():
                    return {**report, "skipped": "settings_changed"}
                answer, used, fallback = _draft(prompt, pack, runner)
                doc.update(
                    status="completed",
                    reply=answer,
                    citations=used,
                    source_stamps={
                        eid: sorted(
                            {
                                item["_stamps"][eid]
                                for group in pack.values()
                                for item in group
                                if eid in item["_stamps"]
                            }
                        )
                        for eid in used
                    },
                )
                if fallback:
                    doc["reason"] = "local_fallback"
            doc["completed_at_ms"] = now_ms()
            with store._tx(True) as conn:
                if allowed and _fingerprint(_load_grounded_pack(conn, refs)) != expected:
                    # An owner changed visibility or source text during synthesis.
                    # Leave the request pending and retry from fresh sources.
                    report["ok"] = False
                    report["errors"].append("evidence_changed")
                    continue
                if still_enabled and not still_enabled():
                    return {**report, "skipped": "settings_changed"}
                assert_no_symlink(dest)
                if dest.exists():
                    continue
                atomic_write_json(dest, doc)
                if allowed and refs:
                    conn.execute(
                        "INSERT OR REPLACE INTO mobile_response_receipts VALUES (?,?,?,?,?,?)",
                        (
                            bridge,
                            key,
                            hashlib.sha256(dest.read_bytes()).hexdigest(),
                            json.dumps(refs),
                            expected,
                            doc["completed_at_ms"],
                        ),
                    )
            archive_request(path)
            report["completed" if allowed else "awaiting_confirmation"] += 1
        except (OSError, HubStoreError, RuntimeError) as exc:
            report["ok"] = False
            report["errors"].append(type(exc).__name__)
        except (ValueError, TypeError, RecursionError, OverflowError):
            archive_request(path, failed=True)
            report["quarantined_malformed"] += 1
    return report


def _draft(
    prompt: str, pack: dict[str, Any], runner: Callable[[str, dict[str, Any]], str] | None
) -> tuple[str, list[str], bool]:
    allowed = {e for group in pack.values() for item in group for e in item["evidence_ids"]}
    if not allowed:
        return "在可共享的记录里没有找到直接依据。", [], False
    if runner:
        payload = {
            key: [{k: v for k, v in item.items() if k != "_stamps"} for item in group]
            for key, group in pack.items()
        }
        try:
            raw = runner(prompt, payload)
            text = redact_sensitive_text(raw)[0] if isinstance(raw, str) else ""
            cited = verified_citations(text, allowed)
            if cited:
                return text, cited, False
        except RuntimeError:
            # An unavailable or ungrounded provider must not trigger paid retries every tick.
            pass
    lines = []
    for bucket, (_, _, _, columns) in _FILES.items():
        for entry in pack[bucket]:
            body = " · ".join(str(entry[k])[:160] for k in columns if entry.get(k))
            if not body.strip():
                continue
            # IDs quoted within stored prose are data, never additional source links.
            snippet = body.replace("ev_", "…")
            line = f"- {snippet} [{entry['evidence_ids'][0]}]"
            if sum(len(x) + 1 for x in lines) + len(line) <= 6000:
                lines.append(line)
    text = redact_sensitive_text("\n".join(lines))[0]
    used = verified_citations(text, allowed)
    if not used:
        return "在可共享的记录里没有找到直接依据。", [], bool(runner)
    return text, used, bool(runner)
