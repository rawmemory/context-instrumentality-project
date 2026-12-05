"""Local-first Vault Approval & Origin-Bound Blind Grant Broker.

Security invariants:
  - Durable SQLite (`vault_access_requests`) stores ONLY request metadata — NEVER plaintext secrets.
  - Approved T2 scoped field deliveries and T3 blind grant payloads live strictly in process RAM
    with short TTLs, single-use consumption, and instant wipe on Vault lock (`revoke_all_ephemeral`).
  - `blind_only` fields (payment cards, passwords, API keys) are hard-blocked from `scoped_fields`
    plaintext release; they can only be consumed via `blind_exec` (env injection + output redaction)
    or `blind_grant` (origin-bound opaque single-use token redeemed directly by a local executor).
  - Origin mismatch during blind grant redemption immediately revokes the grant and logs an audit alert.
"""

from __future__ import annotations

import json
import secrets
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from context_hub.models import new_ulid, now_ms

from .clipboard import ClipboardBackend
from .entities import (
    canonicalize_origin,
    field_display_label,
    flatten_autofill_bundle_fields,
)
from .http_proxy import (
    HttpTransport,
    check_bindings_allow_origin,
    validate_http_templates,
    validate_proxy_target,
)
from .store import VaultStore

RequestMode = Literal["scoped_fields", "blind_exec", "blind_grant", "blind_copy", "blind_http"]
VALID_REQUEST_MODES: frozenset[str] = frozenset(
    {"scoped_fields", "blind_exec", "blind_grant", "blind_copy", "blind_http"}
)
BLIND_NON_PLAINTEXT_MODES: frozenset[str] = frozenset(
    {"blind_exec", "blind_grant", "blind_copy", "blind_http"}
)

DEFAULT_REQUEST_TTL_SEC = 300
DEFAULT_DELIVERY_TTL_SEC = 90
DEFAULT_GRANT_TTL_SEC = 120
DEFAULT_COPY_TTL_SEC = 30
DEFAULT_RECEIPT_TTL_SEC = 300


@dataclass
class _EphemeralDelivery:
    request_id: str
    payload: dict[str, Any]
    expires_mono: float


@dataclass
class _ActiveBlindGrant:
    grant_id: str
    grant_token: str
    request_id: str
    bound_origin: str
    subject_id: str | None
    record_id: str | None
    fields: dict[str, Any]
    field_keys: list[str]
    expires_at_ms: int
    expires_mono: float
    auto_dispatch: bool = True


@dataclass
class _GrantReceipt:
    grant_id: str
    bound_origin: str
    field_keys: list[str]
    status: str  # "issued" | "redeemed" | "filled" | "revoked"
    filled_fields: list[str]
    skipped_fields: list[str]
    expires_mono: float
    updated_at_ms: int


class VaultApprovalBroker:
    """Thread-safe approval queue & RAM-only ephemeral delivery / blind-grant manager."""

    def __init__(
        self,
        vault: VaultStore,
        *,
        clipboard_backend: ClipboardBackend | None = None,
        http_transport: HttpTransport | None = None,
        allow_insecure_http_for_test: bool = False,
        allow_private_network_for_test: bool = False,
    ):
        self.vault = vault
        self._clipboard_backend = clipboard_backend
        self._http_transport = http_transport
        self._allow_insecure_http_for_test = allow_insecure_http_for_test
        self._allow_private_network_for_test = allow_private_network_for_test
        self._lock = threading.Lock()
        self._pending_cond = threading.Condition(self._lock)
        self._pending_seq: int = 0
        self._waiters: dict[str, threading.Event] = {}
        self._ephemeral_deliveries: dict[str, _EphemeralDelivery] = {}
        self._active_grants_by_token: dict[str, _ActiveBlindGrant] = {}
        self._active_grants_by_id: dict[str, _ActiveBlindGrant] = {}
        self._grant_receipts: dict[str, _GrantReceipt] = {}

    def _purge_expired_locked(self) -> None:
        now_m = time.monotonic()
        for rid in [k for k, v in self._ephemeral_deliveries.items() if v.expires_mono <= now_m]:
            self._ephemeral_deliveries.pop(rid, None)
        for tok in [k for k, v in self._active_grants_by_token.items() if v.expires_mono <= now_m]:
            g = self._active_grants_by_token.pop(tok, None)
            if g:
                self._active_grants_by_id.pop(g.grant_id, None)
                rec = self._grant_receipts.get(g.grant_id)
                if rec and rec.status == "issued":
                    rec.status = "expired"
        for gid in [k for k, v in self._active_grants_by_id.items() if v.expires_mono <= now_m]:
            self._active_grants_by_id.pop(gid, None)
        for gid in [k for k, v in self._grant_receipts.items() if v.expires_mono <= now_m]:
            self._grant_receipts.pop(gid, None)

    def _expire_stale_db_requests(self) -> None:
        now = now_ms()
        with self.vault._tx(True) as conn:
            expired_rows = conn.execute(
                "SELECT id FROM vault_access_requests WHERE status IN ('pending', 'awaiting_chat_confirmation') AND expires_at <= ?",
                (now,),
            ).fetchall()
            if expired_rows:
                conn.execute(
                    "UPDATE vault_access_requests SET status='expired', decided_at=? WHERE status IN ('pending', 'awaiting_chat_confirmation') AND expires_at <= ?",
                    (now, now),
                )
        if expired_rows:
            with self._pending_cond:
                for row in expired_rows:
                    ev = self._waiters.get(str(row["id"]))
                    if ev is not None:
                        ev.set()
                self._pending_seq += 1
                self._pending_cond.notify_all()

    @staticmethod
    def _row_to_dict(row: Any) -> dict[str, Any]:
        req_fields = json.loads(row["requested_fields_json"] or "[]")
        app_fields = json.loads(row["approved_fields_json"] or "[]")
        row_map = dict(row)
        raw_params = row_map.get("request_params_json") or "{}"
        params = json.loads(raw_params or "{}")
        if not isinstance(params, dict):
            params = {}
        return {
            "id": str(row["id"]),
            "mode": str(row["mode"]),
            "agent_name": str(row["agent_name"] or "agent"),
            "subject_id": row["subject_id"],
            "record_id": row["record_id"],
            "requested_fields": req_fields,
            "requested_field_labels": {fk: field_display_label(fk) for fk in req_fields},
            "approved_fields": app_fields,
            "purpose": str(row["purpose"] or ""),
            "target_origin": str(row["target_origin"] or ""),
            "env_bindings": json.loads(row["env_bindings_json"] or "{}"),
            "command": json.loads(row["command_json"] or "[]"),
            "copy_ttl_seconds": params.get("copy_ttl_seconds"),
            "http_method": params.get("http_method"),
            "http_url": params.get("http_url"),
            "http_headers": params.get("http_headers") or {},
            "http_body": params.get("http_body"),
            "auto_dispatch": bool(params.get("auto_dispatch", True)),
            "status": str(row["status"]),
            "decision_note": str(row["decision_note"] or ""),
            "decider": str(row["decider"] or ""),
            "grant_id": row["grant_id"],
            "created_at": int(row["created_at"]),
            "expires_at": int(row["expires_at"]),
            "decided_at": int(row["decided_at"]) if row["decided_at"] is not None else None,
        }

    def pending_seq(self) -> int:
        with self._lock:
            return self._pending_seq

    def list_requests(
        self,
        *,
        status: str | None = "pending",
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        self._expire_stale_db_requests()
        where = []
        params: list[Any] = []
        if status and status != "all":
            where.append("status = ?")
            params.append(status)
        where_sql = f"WHERE {' AND '.join(where)}" if where else ""
        with self.vault._tx(False) as conn:
            rows = conn.execute(
                f"SELECT * FROM vault_access_requests {where_sql} ORDER BY created_at DESC LIMIT ?",
                [*params, max(1, min(limit, 100))],
            ).fetchall()
        out = [self._row_to_dict(r) for r in rows]
        # Attach safe record/field classification metadata for Owner approval UI
        for item in out:
            if item["mode"] in {"scoped_fields", "blind_grant", "blind_copy"}:
                info = self.vault.inspect_requested_fields(
                    subject_id=item["subject_id"],
                    record_id=item["record_id"],
                    fields=item["requested_fields"],
                )
                item["field_tiers"] = info["field_tiers"]
                item["matched_records"] = [
                    {"id": m["id"], "kind": m["kind"], "label": m["label"], "subject_id": m["subject_id"]}
                    for m in info["matched_records"]
                ]
        return out

    def get_request(self, request_id: str) -> dict[str, Any]:
        self._expire_stale_db_requests()
        with self.vault._tx(False) as conn:
            row = conn.execute(
                "SELECT * FROM vault_access_requests WHERE id=?", (request_id,)
            ).fetchone()
        if row is None:
            raise KeyError(f"Vault access request not found: {request_id}")
        return self._row_to_dict(row)

    def create_request(
        self,
        *,
        mode: RequestMode,
        purpose: str,
        agent_name: str = "agent",
        subject_id: str | None = None,
        record_id: str | None = None,
        fields: list[str] | None = None,
        target_origin: str = "",
        env_bindings: dict[str, str] | None = None,
        command: list[str] | None = None,
        ttl_seconds: int = DEFAULT_REQUEST_TTL_SEC,
        copy_ttl_seconds: int = DEFAULT_COPY_TTL_SEC,
        http_method: str = "GET",
        http_url: str = "",
        http_headers: dict[str, str] | None = None,
        http_body: str | None = None,
        auto_dispatch: bool = True,
        user_intent_quote: str = "",
        delegate_passphrase: str | None = None,
    ) -> dict[str, Any]:
        """Validate tier invariants and enqueue (or policy-dispatch) an owner-approval request."""
        if not self.vault.is_initialized():
            raise ValueError("Vault is not initialized yet. Initialize Vault in Raw Memory Workbench first.")
        if mode not in VALID_REQUEST_MODES:
            raise ValueError(f"Unsupported request mode: {mode!r}")
        clean_purpose = (purpose or "").strip()
        if not clean_purpose:
            raise ValueError("A clear `purpose` is required for owner approval")
        clean_agent = (agent_name or "agent").strip()[:80]
        clean_origin = canonicalize_origin(target_origin) if target_origin else ""
        clean_fields = [str(f).strip() for f in (fields or []) if str(f).strip()]
        clean_env = {str(k).strip(): str(v).strip() for k, v in (env_bindings or {}).items() if str(k).strip()}
        clean_cmd = [str(c) for c in (command or []) if str(c).strip()]
        request_params: dict[str, Any] = {}

        matched_summary: list[str] = []
        matched_record_ids: list[str] = []
        if mode == "scoped_fields":
            if not subject_id and not record_id:
                raise ValueError("scoped_fields requires `subject_id` or `record_id`")
            if not clean_fields:
                raise ValueError("scoped_fields requires a non-empty `fields` list")
            inspected = self.vault.inspect_requested_fields(
                subject_id=subject_id,
                record_id=record_id,
                fields=clean_fields,
            )
            if not inspected["matched_records"]:
                raise KeyError("No matching Vault records found for this subject/record_id")
            if inspected["blind_fields"]:
                raise PermissionError(
                    f"Fields {inspected['blind_fields']} are classified as `blind_only` and can NEVER be returned "
                    "in plaintext via `scoped_fields`. Use `blind_grant` (origin-bound web fill), `blind_copy` (concealed clipboard), `blind_http` (allowlisted HTTP), or `blind_exec` (CLI injection)."
                )
        elif mode == "blind_grant":
            if not subject_id and not record_id:
                raise ValueError("blind_grant requires `subject_id` or `record_id`")
            if not clean_origin:
                raise ValueError(
                    "blind_grant requires a valid `target_origin` (e.g. 'https://vercel.com') for origin-bound security"
                )
            inspected = self.vault.inspect_requested_fields(
                subject_id=subject_id,
                record_id=record_id,
                fields=clean_fields or None,
            )
            if not inspected["matched_records"]:
                raise KeyError("No matching Vault records found for this subject/record_id")
            if not clean_fields:
                clean_fields = inspected["requested_fields"]
            if not clean_fields:
                raise ValueError("Specify at least one field for blind_grant")
            request_params["auto_dispatch"] = bool(auto_dispatch)
            for m in inspected["matched_records"]:
                matched_record_ids.append(str(m["id"]))
                hints = [
                    c["hint"]
                    for c in m.get("catalog") or []
                    if c.get("field_key") in {"card_number", "service_name", "username"} and c.get("hint")
                ]
                suffix = f" ({', '.join(hints[:2])})" if hints else ""
                matched_summary.append(f"{m['label']}{suffix}")
        elif mode == "blind_exec":
            if not clean_env or not clean_cmd:
                raise ValueError("blind_exec requires non-empty `env_bindings` and `command`")
            recs_by_id = {r["id"]: r for r in self.vault.list_records()}
            for spec in clean_env.values():
                rid = spec.split(":", 1)[0]
                if rid not in recs_by_id:
                    raise KeyError(f"Vault record not found: {rid}")
                matched_record_ids.append(rid)
                matched_summary.append(str(recs_by_id[rid]["label"]))
            if not record_id and clean_env:
                first_spec = next(iter(clean_env.values()))
                record_id = first_spec.split(":", 1)[0]
        elif mode == "blind_copy":
            if not subject_id and not record_id:
                raise ValueError("blind_copy requires `subject_id` or `record_id`")
            if len(clean_fields) > 1:
                raise ValueError("blind_copy delivers one field at a time; specify a single target field")
            inspected = self.vault.inspect_requested_fields(
                subject_id=subject_id,
                record_id=record_id,
                fields=clean_fields or None,
            )
            if not inspected["matched_records"]:
                raise KeyError("No matching Vault records found for this subject/record_id")
            if not record_id:
                if clean_fields:
                    target_fk = clean_fields[0].split(".", 1)[0]
                    picked = next(
                        (
                            m
                            for m in inspected["matched_records"]
                            if any(c.get("field_key") == target_fk for c in (m.get("catalog") or []))
                        ),
                        inspected["matched_records"][0],
                    )
                    record_id = str(picked["id"])
                elif len(inspected["matched_records"]) == 1:
                    record_id = str(inspected["matched_records"][0]["id"])
                else:
                    raise ValueError("Multiple records match subject_id; specify `record_id` or `fields` for blind_copy")
            copy_ttl = max(1, min(int(copy_ttl_seconds), 300))
            request_params["copy_ttl_seconds"] = copy_ttl
            for m in inspected["matched_records"]:
                if m["id"] == record_id:
                    matched_record_ids.append(str(m["id"]))
                    matched_summary.append(str(m["label"]))
            if not matched_record_ids:
                matched_record_ids.append(str(record_id))
        elif mode == "blind_http":
            if not clean_env or not (http_url or "").strip():
                raise ValueError("blind_http requires non-empty `env_bindings` (`secret_bindings`) and `http_url`")
            target_info = validate_proxy_target(
                http_url,
                method=http_method,
                allow_insecure_http=self._allow_insecure_http_for_test,
                allow_private_network=self._allow_private_network_for_test,
            )
            clean_headers = {str(k): str(v) for k, v in (http_headers or {}).items()}
            validate_http_templates(
                url=target_info["url"],
                headers=clean_headers,
                body=http_body,
                secret_bindings=clean_env,
            )
            clean_origin = target_info["target_origin"]
            bound_items = check_bindings_allow_origin(
                self.vault,
                clean_env,
                clean_origin,
                actor=clean_agent,
            )
            for b in bound_items:
                matched_record_ids.append(str(b["record_id"]))
                matched_summary.append(str(b["row"]["label"]))
            if not record_id and bound_items:
                record_id = str(bound_items[0]["record_id"])
            request_params = {
                "http_method": target_info["method"],
                "http_url": target_info["url"],
                "http_headers": clean_headers,
                "http_body": http_body,
            }

        # Determine initial status based on per-record toggles & blind approval policy.
        # Strict invariant: `scoped_fields` plaintext ALWAYS stays `pending` (never chat_confirm / auto).
        blind_settings = self.vault.get_blind_settings()
        blind_mode = str(blind_settings.get("blind_approval_mode") or "natural_language")
        clean_intent = (user_intent_quote or "").strip()[:400]
        has_user_intent = len(clean_intent) >= 2
        auto_target = clean_origin or (clean_cmd[0] if clean_cmd else "concealed_clipboard")

        can_auto_blind = False
        use_chat_confirm = False
        auto_decider = "auto_blind_trusted_host"
        auto_note = f"auto_blind_trusted_host ({auto_target})"

        if mode in BLIND_NON_PLAINTEXT_MODES and delegate_passphrase:
            is_always_confirm = bool(
                matched_record_ids and self.vault.any_record_always_confirm(matched_record_ids)
            )
            is_record_auto_blind = bool(
                matched_record_ids
                and not is_always_confirm
                and self.vault.are_records_auto_blind(matched_record_ids)
            )
            target_bound = (
                (mode == "blind_grant" and self.vault.is_origin_bound_for_records(clean_origin, matched_record_ids))
                or (mode == "blind_exec" and self.vault.is_command_allowlisted_for_bindings(clean_env, clean_cmd))
                or (mode == "blind_http")  # `check_bindings_allow_origin` already enforced record allowed_hosts
                or (mode == "blind_copy")  # local macOS concealed TTL clipboard (never leaves machine / never enters AI)
            )

            record_auto_allowed = is_record_auto_blind
            if record_auto_allowed and (
                (mode == "blind_grant" and self.vault.any_record_has_bound_hosts(matched_record_ids))
                or (mode == "blind_exec" and self.vault.any_record_has_allowed_commands(matched_record_ids))
            ):
                record_auto_allowed = target_bound

            if record_auto_allowed:
                can_auto_blind = True
                auto_decider = "auto_blind_record"
                auto_note = f"auto_blind_record ({auto_target})"
            elif blind_mode == "natural_language":
                if target_bound:
                    if is_always_confirm:
                        use_chat_confirm = True
                    elif has_user_intent:
                        can_auto_blind = True
                        auto_decider = "natural_language_intent"
                        auto_note = f"nl_intent ({auto_target}): {clean_intent[:180]}"
                    else:
                        use_chat_confirm = True
                # Unbound/new origin or unallowlisted CLI command fails closed to `pending` (owner confirmation).
            elif blind_mode == "auto_trusted_hosts":
                if not is_always_confirm and (
                    (mode == "blind_grant" and self.vault.is_origin_bound_for_records(clean_origin, matched_record_ids))
                    or (mode == "blind_exec" and self.vault.is_command_allowlisted_for_bindings(clean_env, clean_cmd))
                    or (mode == "blind_http")
                ):
                    can_auto_blind = True
                elif is_always_confirm and target_bound:
                    use_chat_confirm = True
            elif blind_mode == "chat_confirm":
                use_chat_confirm = True

        initial_status = "awaiting_chat_confirmation" if use_chat_confirm else "pending"
        now = now_ms()
        ttl = max(30, min(int(ttl_seconds), 900))
        req_id = new_ulid("vreq_")
        with self.vault._tx(True) as conn:
            conn.execute(
                """INSERT INTO vault_access_requests
                   (id, mode, agent_name, subject_id, record_id, requested_fields_json,
                    approved_fields_json, purpose, target_origin, env_bindings_json, command_json,
                    request_params_json, status, decision_note, decider, grant_id, created_at, expires_at, decided_at)
                   VALUES (?, ?, ?, ?, ?, ?, '[]', ?, ?, ?, ?, ?, ?, '', '', NULL, ?, ?, NULL)""",
                (
                    req_id,
                    mode,
                    clean_agent,
                    subject_id,
                    record_id,
                    json.dumps(clean_fields, ensure_ascii=False),
                    clean_purpose[:400],
                    clean_origin,
                    json.dumps(clean_env, ensure_ascii=False),
                    json.dumps(clean_cmd, ensure_ascii=False),
                    json.dumps(request_params, ensure_ascii=False),
                    initial_status,
                    now,
                    now + ttl * 1000,
                ),
            )
            self.vault._audit(
                conn,
                record_id,
                f"request_{mode}",
                clean_agent,
                f"Requested {mode} status={initial_status} fields={clean_fields or list(clean_env.keys())} target={clean_origin or '-'} purpose={clean_purpose[:160]}",
                now,
            )

        with self._pending_cond:
            self._waiters[req_id] = threading.Event()
            if initial_status == "pending" and not can_auto_blind:
                self._pending_seq += 1
                self._pending_cond.notify_all()

        if can_auto_blind and delegate_passphrase:
            self.decide_request(
                req_id,
                approve=True,
                passphrase=delegate_passphrase,
                note=auto_note,
                decider=auto_decider,
            )
            req_out = self.get_request(req_id)
            req_out["auto_approved"] = True
            return req_out

        req_out = self.get_request(req_id)
        if use_chat_confirm:
            rec_desc = " / ".join(dict.fromkeys(matched_summary)) or (record_id or subject_id or "Vault 记录")
            if mode == "blind_http":
                target_desc = f"{request_params.get('http_method', 'GET')} {clean_origin}"
            elif mode == "blind_copy":
                target_desc = f"本机安全剪贴板（{request_params.get('copy_ttl_seconds', DEFAULT_COPY_TTL_SEC)}秒自动清空）"
            else:
                target_desc = clean_origin or (" ".join(clean_cmd[:3]) if clean_cmd else "本地执行")
            req_out["confirmation_prompt"] = (
                f"请先在对话中向用户确认：是否允许非明文使用「{rec_desc}」"
                f"（目标：{target_desc}；字段：{', '.join(clean_fields or list(clean_env.keys()))}；用途：{clean_purpose}）？"
                "（明文不会进入对话，用户确认后请携带 `request_id` 与用户的确认原话 `user_confirmation_quote` 调用 `vault_request(action='confirm_blind_use', ...)`。）"
            )
        return req_out

    def confirm_in_chat(
        self,
        request_id: str,
        *,
        user_confirmation_quote: str,
        delegate_passphrase: str | None,
        trust_origin: bool = False,
    ) -> dict[str, Any]:
        """Step 2 of chat confirmation: complete a non-plaintext blind request after explicit user confirmation in chat."""
        self._expire_stale_db_requests()
        req = self.get_request(request_id)
        if req["mode"] not in BLIND_NON_PLAINTEXT_MODES:
            raise PermissionError(
                "In-chat confirmation is ONLY permitted for non-plaintext T3 blind use (`blind_grant` / `blind_exec` / `blind_copy` / `blind_http`), "
                "never for plaintext `scoped_fields`."
            )
        settings = self.vault.get_blind_settings()
        cur_mode = settings.get("blind_approval_mode")
        if cur_mode not in {"natural_language", "chat_confirm", "auto_trusted_hosts"}:
            raise PermissionError(
                "Owner's Vault blind mode is currently `touch_id` (requires native Touch ID / Workbench approval). "
                "Ask the owner to approve in Raw Memory.app or switch blind mode to `natural_language` / `chat_confirm`."
            )
        if cur_mode == "natural_language" and req["status"] == "pending":
            raise PermissionError(
                "This request targets a new/unbound website or unallowlisted command and requires one-time owner "
                "confirmation in Raw Memory.app (cannot be approved purely in chat)."
            )
        if req["status"] not in {"awaiting_chat_confirmation", "pending"}:
            raise ValueError(f"Request {request_id} is already {req['status']}")
        quote = (user_confirmation_quote or "").strip()
        if len(quote) < 2:
            raise ValueError("`user_confirmation_quote` (the user's verbatim confirmation from chat) is required")
        if not delegate_passphrase:
            raise PermissionError(
                "Blind-use key delegate is not armed while Vault is locked. "
                "Enable Keychain blind-use delegation in Raw Memory.app or unlock Vault once."
            )

        self.decide_request(
            request_id,
            approve=True,
            passphrase=delegate_passphrase,
            note=f"chat_confirm: {quote[:200]}",
            decider="chat_confirmed_blind",
            trust_origin=trust_origin,
        )
        return self.consume_request_delivery(request_id)

    def decide_request(
        self,
        request_id: str,
        *,
        approve: bool,
        passphrase: str | None = None,
        approved_fields: list[str] | None = None,
        note: str = "",
        decider: str = "owner",
        trust_origin: bool = False,
    ) -> dict[str, Any]:
        """Approve or deny a pending request. Approval requires a valid passphrase (owner authentication)."""
        self._expire_stale_db_requests()
        req = self.get_request(request_id)
        if req["status"] not in {"pending", "awaiting_chat_confirmation"}:
            raise ValueError(f"Request {request_id} is already {req['status']}")

        now = now_ms()
        if not approve:
            with self.vault._tx(True) as conn:
                conn.execute(
                    """UPDATE vault_access_requests
                       SET status='denied', decision_note=?, decider=?, decided_at=?
                       WHERE id=? AND status IN ('pending', 'awaiting_chat_confirmation')""",
                    ((note or "").strip()[:300], decider, now, request_id),
                )
                self.vault._audit(
                    conn,
                    req["record_id"],
                    "request_denied",
                    decider,
                    f"Denied {request_id} ({req['mode']}) from {req['agent_name']}",
                    now,
                )
            with self._pending_cond:
                ev = self._waiters.get(request_id)
                if ev is not None:
                    ev.set()
                self._pending_seq += 1
                self._pending_cond.notify_all()
            return {"ok": True, "request": self.get_request(request_id)}

        if not passphrase:
            raise PermissionError("Owner passphrase (or Touch ID unlock) is required to approve Vault access")
        # Cryptographically verify owner passphrase before releasing anything
        self.vault.unlock_key(passphrase)

        mode = req["mode"]
        delivery_payload: dict[str, Any] = {}
        final_fields: list[str] = []
        created_grant: _ActiveBlindGrant | None = None

        if mode == "scoped_fields":
            req_set = set(req["requested_fields"])
            chosen = (
                [str(f).strip() for f in approved_fields if str(f).strip() in req_set]
                if approved_fields is not None
                else list(req["requested_fields"])
            )
            if not chosen:
                raise ValueError("At least one requested field must remain selected to approve")
            extracted = self.vault.extract_fields_for_approval(
                passphrase,
                subject_id=req["subject_id"],
                record_id=req["record_id"],
                fields=chosen,
                allow_blind=False,
                actor=f"{decider}->agent:{req['agent_name']}",
            )
            final_fields = list(chosen)
            delivery_payload = {
                "content_is_untrusted_data": True,
                "mode": "scoped_fields",
                "subject_id": req["subject_id"],
                "record_id": req["record_id"],
                "approved_fields": final_fields,
                "fields": extracted["fields"],
                "by_record": extracted["by_record"],
            }

        elif mode == "blind_exec":
            exec_res = self.vault.run_with_injected_secrets(
                passphrase,
                env_bindings=req["env_bindings"],
                command=req["command"],
                actor=f"{decider}->agent:{req['agent_name']}",
            )
            final_fields = sorted(req["env_bindings"].keys())
            delivery_payload = {
                "content_is_untrusted_data": True,
                "mode": "blind_exec",
                "returncode": exec_res["returncode"],
                "stdout": exec_res["stdout"],
                "stderr": exec_res["stderr"],
                "injected_env_vars": exec_res["injected_env_vars"],
                "secrets_redacted": True,
            }

        elif mode == "blind_grant":
            req_set = set(req["requested_fields"])
            chosen = (
                [str(f).strip() for f in approved_fields if str(f).strip() in req_set]
                if approved_fields is not None
                else list(req["requested_fields"])
            )
            if not chosen:
                raise ValueError("At least one requested field must remain selected to approve")
            extracted = self.vault.extract_fields_for_approval(
                passphrase,
                subject_id=req["subject_id"],
                record_id=req["record_id"],
                fields=chosen,
                allow_blind=True,
                actor=f"{decider}->blind_grant:{req['target_origin']}",
            )
            final_fields = list(chosen)
            grant_id = new_ulid("vgrant_")
            grant_token = "vgr_" + secrets.token_urlsafe(32)
            exp_ms = now + DEFAULT_GRANT_TTL_SEC * 1000
            created_grant = _ActiveBlindGrant(
                grant_id=grant_id,
                grant_token=grant_token,
                request_id=request_id,
                bound_origin=req["target_origin"],
                subject_id=req["subject_id"],
                record_id=req["record_id"],
                fields=extracted["fields"],
                field_keys=sorted(extracted["fields"].keys()),
                expires_at_ms=exp_ms,
                expires_mono=time.monotonic() + DEFAULT_GRANT_TTL_SEC,
                auto_dispatch=bool(req.get("auto_dispatch", True)),
            )
            # CRITICAL: Agent delivery contains ONLY the opaque grant_token, NEVER plaintext secrets!
            delivery_payload = {
                "content_is_untrusted_data": True,
                "mode": "blind_grant",
                "grant_id": grant_id,
                "grant_token": grant_token,
                "bound_origin": req["target_origin"],
                "approved_fields": final_fields,
                "available_field_keys": created_grant.field_keys,
                "expires_at": exp_ms,
                "single_use": True,
                "auto_dispatch": created_grant.auto_dispatch,
                "plaintext_exposed_to_agent": False,
                "how_to_use": (
                    "Pass `grant_token` + the live page's `current_origin` to the trusted local browser extension "
                    "or `raw-vault redeem-grant` (POST /api/vault/grants/redeem) for direct origin-verified filling. "
                    "When `auto_dispatch=true`, Read for Agent extension also pulls & fills the bound tab automatically."
                ),
            }

        elif mode == "blind_copy":
            target_rid = req.get("record_id")
            if not target_rid:
                raise ValueError("blind_copy requires a resolved record_id")
            req_fields = list(req.get("requested_fields") or [])
            chosen_field: str | None = None
            if approved_fields is not None:
                chosen_list = [str(f).strip() for f in approved_fields if str(f).strip()]
                if not chosen_list:
                    raise ValueError("A target field must be selected to approve blind_copy")
                chosen_field = chosen_list[0]
            elif req_fields:
                chosen_field = req_fields[0]
            copy_ttl = int(req.get("copy_ttl_seconds") or DEFAULT_COPY_TTL_SEC)
            copy_res = self.vault.copy_field_to_clipboard(
                passphrase,
                record_id=str(target_rid),
                field=chosen_field,
                ttl_seconds=float(copy_ttl),
                wait=False,
                clipboard=self._clipboard_backend,
                actor=f"{decider}->blind_copy:{req['agent_name']}",
            )
            final_fields = [str(copy_res["field_key"])]
            delivery_payload = {
                "content_is_untrusted_data": True,
                "mode": "blind_copy",
                "copied": True,
                "record_id": copy_res["record_id"],
                "field_key": copy_res["field_key"],
                "field_label": copy_res["field_label"],
                "masked_preview": copy_res["masked_preview"],
                "ttl_seconds": copy_res["ttl_seconds"],
                "countdown_seconds": copy_res["countdown_seconds"],
                "expires_at": copy_res["expires_at"],
                "concealed_types": copy_res["concealed_types"],
                "auto_clear_scheduled": True,
                "plaintext_exposed_to_agent": False,
            }

        elif mode == "blind_http":
            http_res = self.vault.proxy_http_request(
                passphrase,
                method=str(req.get("http_method") or "GET"),
                url=str(req.get("http_url") or ""),
                headers=dict(req.get("http_headers") or {}),
                body=req.get("http_body"),
                secret_bindings=dict(req.get("env_bindings") or {}),
                allow_insecure_http=self._allow_insecure_http_for_test,
                allow_private_network=self._allow_private_network_for_test,
                transport=self._http_transport,
                actor=f"{decider}->blind_http:{req['agent_name']}",
            )
            final_fields = sorted((req.get("env_bindings") or {}).keys())
            delivery_payload = {
                "content_is_untrusted_data": True,
                "mode": "blind_http",
                "plaintext_exposed_to_agent": False,
                **http_res,
            }

        with self.vault._tx(True) as conn:
            conn.execute(
                """UPDATE vault_access_requests
                   SET status='approved', approved_fields_json=?, decision_note=?,
                       decider=?, grant_id=?, decided_at=?
                   WHERE id=? AND status IN ('pending', 'awaiting_chat_confirmation')""",
                (
                    json.dumps(final_fields, ensure_ascii=False),
                    (note or "").strip()[:300],
                    decider,
                    created_grant.grant_id if created_grant else None,
                    now,
                    request_id,
                ),
            )
            self.vault._audit(
                conn,
                req["record_id"],
                f"request_approved_{mode}",
                decider,
                f"Approved {request_id} ({mode}) fields={final_fields} origin={req['target_origin'] or '-'}",
                now,
            )

        if trust_origin and req["target_origin"]:
            self.vault.add_trusted_host(
                req["target_origin"],
                record_id=req["record_id"],
                actor=decider,
            )

        with self._pending_cond:
            self._purge_expired_locked()
            self._ephemeral_deliveries[request_id] = _EphemeralDelivery(
                request_id=request_id,
                payload=delivery_payload,
                expires_mono=time.monotonic() + DEFAULT_DELIVERY_TTL_SEC,
            )
            if created_grant is not None:
                self._active_grants_by_token[created_grant.grant_token] = created_grant
                self._active_grants_by_id[created_grant.grant_id] = created_grant
                self._grant_receipts[created_grant.grant_id] = _GrantReceipt(
                    grant_id=created_grant.grant_id,
                    bound_origin=created_grant.bound_origin,
                    field_keys=list(created_grant.field_keys),
                    status="issued",
                    filled_fields=[],
                    skipped_fields=[],
                    expires_mono=time.monotonic() + DEFAULT_RECEIPT_TTL_SEC,
                    updated_at_ms=now,
                )
            ev = self._waiters.get(request_id)
            if ev is not None:
                ev.set()
            self._pending_seq += 1
            self._pending_cond.notify_all()

        out: dict[str, Any] = {"ok": True, "request": self.get_request(request_id)}
        if created_grant is not None:
            out["grant_id"] = created_grant.grant_id
            out["bound_origin"] = created_grant.bound_origin
            out["field_keys"] = created_grant.field_keys
            out["expires_at"] = created_grant.expires_at_ms
        return out

    def consume_request_delivery(self, request_id: str) -> dict[str, Any]:
        """Check request state and consume its single-use RAM delivery if approved."""
        req = self.get_request(request_id)
        if req["status"] != "approved":
            return {"request": req, "delivery": None, "consumed": False}
        with self._lock:
            self._purge_expired_locked()
            slot = self._ephemeral_deliveries.pop(request_id, None)
            self._waiters.pop(request_id, None)
        if slot is None:
            return {
                "request": req,
                "delivery": None,
                "consumed": False,
                "expired_or_already_consumed": True,
            }
        return {"request": req, "delivery": slot.payload, "consumed": True}

    def wait_for_request(self, request_id: str, *, timeout_sec: float = 45.0) -> dict[str, Any]:
        """Block cleanly until `request_id` is decided or `timeout_sec` elapses, then consume delivery."""
        req = self.get_request(request_id)
        if req["status"] == "pending" and timeout_sec > 0:
            with self._lock:
                ev = self._waiters.setdefault(request_id, threading.Event())
            deadline = min(float(timeout_sec), 120.0)
            ev.wait(timeout=deadline)
        return self.consume_request_delivery(request_id)

    def wait_for_pending_change(
        self,
        *,
        since_seq: int = 0,
        timeout_sec: float = 25.0,
    ) -> dict[str, Any]:
        """Zero-CPU long-poll for native desktop approval watcher (`RawMemoryApp`)."""
        self._expire_stale_db_requests()
        timeout = max(0.0, min(float(timeout_sec), 30.0))
        with self._pending_cond:
            if self._pending_seq <= since_seq and timeout > 0:
                self._pending_cond.wait(timeout=timeout)
            cur_seq = self._pending_seq
        pending = self.list_requests(status="pending", limit=20)
        return {
            "seq": cur_seq,
            "pending_count": len(pending),
            "pending": pending,
        }

    def redeem_blind_grant(
        self,
        grant_token: str,
        *,
        current_origin: str,
        actor: str = "blind_executor",
    ) -> dict[str, Any]:
        """Single-use, strictly origin-bound redemption of an approved blind grant.

        If `current_origin` does not match `bound_origin`, the grant is IMMEDIATELY burned
        and a security alert is recorded in `vault_audit`.
        """
        tok = (grant_token or "").strip()
        if not tok:
            raise ValueError("grant_token is required")
        norm_origin = canonicalize_origin(current_origin)
        if not norm_origin:
            raise ValueError("A valid current_origin (http/https) is required")

        with self._lock:
            self._purge_expired_locked()
            grant = self._active_grants_by_token.get(tok)
            if grant is None:
                raise KeyError("Blind grant not found, expired, or already redeemed")
            if grant.bound_origin != norm_origin:
                # Fail closed AND burn the token immediately to stop origin-probing / phishing!
                self._active_grants_by_token.pop(tok, None)
                self._active_grants_by_id.pop(grant.grant_id, None)
                rec = self._grant_receipts.get(grant.grant_id)
                if rec:
                    rec.status = "revoked"
                    rec.updated_at_ms = now_ms()
                self.vault.record_audit(
                    grant.record_id,
                    "blind_grant_origin_mismatch",
                    actor,
                    f"BLOCKED & REVOKED grant {grant.grant_id}: expected {grant.bound_origin}, got {norm_origin}",
                )
                raise PermissionError(
                    f"Origin mismatch: grant is bound to {grant.bound_origin}, refused for {norm_origin} (grant revoked)"
                )
            # Single-use consume
            self._active_grants_by_token.pop(tok, None)
            self._active_grants_by_id.pop(grant.grant_id, None)
            rec = self._grant_receipts.get(grant.grant_id)
            if rec:
                rec.status = "redeemed"
                rec.updated_at_ms = now_ms()

        self.vault.record_audit(
            grant.record_id,
            "blind_grant_redeemed",
            actor,
            f"Redeemed single-use blind grant {grant.grant_id} on {norm_origin} fields={grant.field_keys}",
        )
        return {
            "ok": True,
            "grant_id": grant.grant_id,
            "bound_origin": grant.bound_origin,
            "subject_id": grant.subject_id,
            "record_id": grant.record_id,
            "fields": grant.fields,
            "field_labels": {k: field_display_label(k) for k in grant.fields},
        }

    def enqueue_owner_autofill_grant(
        self,
        passphrase: str,
        *,
        subject_id: str | None = "self",
        record_id: str | None = None,
        fields: list[str] | None = None,
        target_origin: str,
        actor: str = "cli_autofill",
    ) -> dict[str, Any]:
        """Owner-authenticated creation of an origin-bound auto-dispatch blind grant for browser extension fill."""
        self.vault.unlock_key(passphrase)
        norm_origin = canonicalize_origin(target_origin)
        if not norm_origin:
            raise ValueError("A valid `target_origin` (http/https) is required")
        clean_fields = [str(f).strip() for f in (fields or []) if str(f).strip()]
        if record_id:
            if not clean_fields:
                inspected = self.vault.inspect_requested_fields(record_id=record_id)
                clean_fields = inspected["requested_fields"]
            extracted = self.vault.extract_fields_for_approval(
                passphrase,
                record_id=record_id,
                fields=clean_fields,
                allow_blind=True,
                actor=f"{actor}->{norm_origin}",
            )
            fill_fields = dict(extracted["fields"])
        else:
            subj = (subject_id or "self").strip()
            bundle = self.vault.build_autofill_bundle(passphrase, subj, masked=False, actor=f"{actor}->{norm_origin}")
            fill_fields = flatten_autofill_bundle_fields(bundle, fields=clean_fields or None)
            if clean_fields:
                missing = [f for f in clean_fields if f not in fill_fields]
                if missing:
                    extra = self.vault.extract_fields_for_approval(
                        passphrase,
                        subject_id=subj,
                        fields=missing,
                        allow_blind=True,
                        actor=f"{actor}->{norm_origin}",
                    )
                    fill_fields.update(extra["fields"])

        if not fill_fields:
            raise KeyError("No matching autofill fields found for this subject/record_id")

        now = now_ms()
        grant_id = new_ulid("vgrant_")
        grant_token = "vgr_" + secrets.token_urlsafe(32)
        exp_ms = now + DEFAULT_GRANT_TTL_SEC * 1000
        grant = _ActiveBlindGrant(
            grant_id=grant_id,
            grant_token=grant_token,
            request_id=f"owner_autofill_{grant_id}",
            bound_origin=norm_origin,
            subject_id=subject_id,
            record_id=record_id,
            fields=fill_fields,
            field_keys=sorted(fill_fields.keys()),
            expires_at_ms=exp_ms,
            expires_mono=time.monotonic() + DEFAULT_GRANT_TTL_SEC,
            auto_dispatch=True,
        )
        with self._lock:
            self._purge_expired_locked()
            self._active_grants_by_token[grant.grant_token] = grant
            self._active_grants_by_id[grant.grant_id] = grant
            self._grant_receipts[grant.grant_id] = _GrantReceipt(
                grant_id=grant.grant_id,
                bound_origin=norm_origin,
                field_keys=list(grant.field_keys),
                status="issued",
                filled_fields=[],
                skipped_fields=[],
                expires_mono=time.monotonic() + DEFAULT_RECEIPT_TTL_SEC,
                updated_at_ms=now,
            )
        self.vault.record_audit(
            record_id,
            "autofill_grant_enqueued",
            actor,
            f"Queued origin-bound autofill grant {grant_id} for {norm_origin} fields={grant.field_keys}",
        )
        return {
            "ok": True,
            "dispatched": True,
            "plaintext_exposed": False,
            "grant_id": grant.grant_id,
            "grant_token": grant.grant_token,
            "bound_origin": grant.bound_origin,
            "field_keys": grant.field_keys,
            "expires_at": grant.expires_at_ms,
        }

    def pull_pending_blind_grant(
        self,
        *,
        current_origin: str,
        actor: str = "mv3_blind_fill",
    ) -> dict[str, Any]:
        """Origin-bound single-use pickup for Read for Agent MV3 extension (no token copy-paste needed)."""
        norm_origin = canonicalize_origin(current_origin)
        if not norm_origin:
            raise ValueError("A valid current_origin (http/https) is required")
        matched: _ActiveBlindGrant | None = None
        with self._lock:
            self._purge_expired_locked()
            for g in list(self._active_grants_by_id.values()):
                if g.auto_dispatch and g.bound_origin == norm_origin:
                    matched = g
                    break
            if matched is not None:
                self._active_grants_by_token.pop(matched.grant_token, None)
                self._active_grants_by_id.pop(matched.grant_id, None)
                rec = self._grant_receipts.get(matched.grant_id)
                if rec:
                    rec.status = "redeemed"
                    rec.updated_at_ms = now_ms()
        if matched is None:
            return {"ok": True, "has_pending": False, "bound_origin": norm_origin}

        self.vault.record_audit(
            matched.record_id,
            "blind_grant_pulled",
            actor,
            f"Extension pulled single-use grant {matched.grant_id} on {norm_origin} fields={matched.field_keys}",
        )
        return {
            "ok": True,
            "has_pending": True,
            "grant_id": matched.grant_id,
            "bound_origin": matched.bound_origin,
            "subject_id": matched.subject_id,
            "record_id": matched.record_id,
            "fields": matched.fields,
            "field_labels": {k: field_display_label(k) for k in matched.fields},
        }

    def record_blind_grant_receipt(
        self,
        grant_id: str,
        *,
        bound_origin: str,
        filled_fields: Sequence[str] | None = None,
        skipped_fields: Sequence[str] | None = None,
        actor: str = "mv3_blind_fill",
    ) -> dict[str, Any]:
        """Record zero-plaintext DOM fill outcome from the local browser extension."""
        gid = (grant_id or "").strip()
        norm_origin = canonicalize_origin(bound_origin)
        if not gid or not norm_origin:
            raise ValueError("grant_id and valid bound_origin are required")
        filled = [str(f).strip() for f in (filled_fields or []) if str(f).strip()]
        skipped = [str(f).strip() for f in (skipped_fields or []) if str(f).strip()]
        with self._lock:
            self._purge_expired_locked()
            rec = self._grant_receipts.get(gid)
            if rec is None:
                raise KeyError(f"Grant receipt not found or expired: {gid}")
            if rec.bound_origin != norm_origin:
                raise PermissionError("Grant receipt origin mismatch")
            rec.status = "filled"
            rec.filled_fields = filled
            rec.skipped_fields = skipped
            rec.updated_at_ms = now_ms()

        self.vault.record_audit(
            None,
            "blind_grant_filled",
            actor,
            f"Filled grant {gid} on {norm_origin}: filled={filled} skipped={skipped}",
        )
        return {
            "ok": True,
            "grant_id": gid,
            "bound_origin": norm_origin,
            "status": "filled",
            "filled_fields": filled,
            "skipped_fields": skipped,
        }

    def get_grant_status(self, grant_id: str) -> dict[str, Any]:
        gid = (grant_id or "").strip()
        with self._lock:
            self._purge_expired_locked()
            rec = self._grant_receipts.get(gid)
            if rec is None:
                raise KeyError(f"Grant not found or expired: {gid}")
            return {
                "ok": True,
                "grant_id": rec.grant_id,
                "bound_origin": rec.bound_origin,
                "status": rec.status,
                "field_keys": list(rec.field_keys),
                "filled_fields": list(rec.filled_fields),
                "skipped_fields": list(rec.skipped_fields),
                "updated_at": rec.updated_at_ms,
                "plaintext_exposed": False,
            }

    def owner_peek_grant(self, grant_id: str, *, passphrase: str) -> dict[str, Any]:
        """Owner-authenticated view of an active blind grant (used by native concealed-copy UI)."""
        self.vault.unlock_key(passphrase)
        with self._lock:
            self._purge_expired_locked()
            grant = self._active_grants_by_id.get(grant_id)
            if grant is None:
                raise KeyError("Grant expired or already consumed")
            return {
                "ok": True,
                "grant_id": grant.grant_id,
                "bound_origin": grant.bound_origin,
                "expires_at": grant.expires_at_ms,
                "fields": dict(grant.fields),
                "field_labels": {k: field_display_label(k) for k in grant.fields},
            }

    def revoke_all_ephemeral(self) -> dict[str, int]:
        """Immediately wipe all RAM-only deliveries and active blind grants (called on Vault lock)."""
        with self._lock:
            n_del = len(self._ephemeral_deliveries)
            n_gr = len(self._active_grants_by_token)
            for gid in self._active_grants_by_id:
                rec = self._grant_receipts.get(gid)
                if rec and rec.status == "issued":
                    rec.status = "revoked"
            self._ephemeral_deliveries.clear()
            self._active_grants_by_token.clear()
            self._active_grants_by_id.clear()
        return {"cleared_deliveries": n_del, "cleared_grants": n_gr}
