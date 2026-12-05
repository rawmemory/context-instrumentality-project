"""Controlled Domain-Allowlisted HTTP Proxy for Vault for Agent (REC-89).

Security invariants (fail-closed):
  - Requires at least one bound Vault secret AND an explicit non-empty `allowed_hosts`
    allowlist on EVERY referenced Vault record matching `target_origin`.
  - Refuses empty allowlists, wildcard hosts, embedded URL credentials, non-HTTPS targets
    (unless explicitly opted in for controlled tests), CR/LF header injection, and any
    placeholder inside URL scheme or netloc.
  - Blocks SSRF against private, loopback, link-local, multicast, unspecified, and reserved
    IP addresses (checking both IP literals and DNS resolution before opening sockets).
  - Never follows HTTP redirects (`301/302/303/307/308` returned unfollowed with `redirect_blocked=True`).
  - Redacts raw secrets, URL-encoded variants, Base64 variants, card-formatted variants, and
    expanded auth header tokens from response body, response headers, URL, and error messages.
  - Logs ONLY non-secret metadata to `vault_audit`.
"""

from __future__ import annotations

import base64
import ipaddress
import json
import re
import socket
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote as url_quote
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from context_hub.models import now_ms

from .crypto import decrypt_payload
from .entities import canonicalize_origin, resolve_record_field_value

if TYPE_CHECKING:
    from .store import VaultStore

ALLOWED_HTTP_METHODS: frozenset[str] = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"})
_VAR_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_ANY_PLACEHOLDER_RE = re.compile(r"\{\{([^}]*)\}\}")
_VALID_PLACEHOLDER_RE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
_LOCAL_HOSTNAMES: frozenset[str] = frozenset({"localhost", "ip6-localhost", "ip6-loopback"})
_LOCAL_SUFFIXES: tuple[str, ...] = (".localhost", ".local", ".internal")
_HEADER_NAME_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")

HttpTransport = Callable[
    [str, str, dict[str, str], bytes | None, float],
    tuple[int, Mapping[str, str], bytes],
]


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        return None


def _has_ctl_chars(text: str) -> bool:
    return any(ord(ch) < 32 and ch not in ("\t",) or ord(ch) == 127 for ch in text)


def _is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return _is_blocked_ip(ip.ipv4_mapped)
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
    )


def _is_local_hostname(hostname: str) -> bool:
    h = hostname.lower().rstrip(".")
    return h in _LOCAL_HOSTNAMES or any(h.endswith(sfx) for sfx in _LOCAL_SUFFIXES)


def _verify_public_hostname(hostname: str, port: int) -> None:
    try:
        infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise PermissionError(f"DNS resolution failed for '{hostname}' (fail-closed)") from exc
    if not infos:
        raise PermissionError(f"DNS returned no addresses for '{hostname}' (fail-closed)")
    for info in infos:
        sockaddr = info[4]
        raw_ip = str(sockaddr[0]).split("%", 1)[0]
        try:
            ip_obj = ipaddress.ip_address(raw_ip)
        except ValueError as exc:
            raise PermissionError(f"Unparseable resolved address for '{hostname}'") from exc
        if _is_blocked_ip(ip_obj):
            raise PermissionError(
                f"Blocked non-public resolved IP '{ip_obj}' for host '{hostname}' (SSRF guard)"
            )


def validate_proxy_target(
    url: str,
    *,
    method: str = "GET",
    allow_insecure_http: bool = False,
    allow_private_network: bool = False,
) -> dict[str, Any]:
    """Validate method, URL structure, origin, and static SSRF invariants (fail-closed)."""
    meth = (method or "GET").strip().upper()
    if meth not in ALLOWED_HTTP_METHODS:
        raise ValueError(f"Unsupported HTTP method {meth!r}; allowed={sorted(ALLOWED_HTTP_METHODS)}")

    raw_url = (url or "").strip()
    if not raw_url or _has_ctl_chars(raw_url):
        raise ValueError("Proxy URL must be non-empty and free of control characters")

    try:
        parsed = urlsplit(raw_url)
    except ValueError as exc:
        raise ValueError(f"Malformed proxy URL: {exc}") from exc

    scheme = (parsed.scheme or "").lower()
    if scheme not in {"http", "https"}:
        raise PermissionError(f"Unsupported URL scheme {scheme!r} (only https:// is permitted)")
    if scheme != "https" and not allow_insecure_http:
        raise PermissionError("Controlled HTTP proxy requires https:// origin (fail-closed)")
    if parsed.username is not None or parsed.password is not None:
        raise PermissionError("Proxy URL must not contain embedded userinfo credentials")
    if "{{" in parsed.netloc or "}}" in parsed.netloc or "{{" in parsed.scheme:
        raise PermissionError("Secret placeholders are forbidden inside URL scheme or host authority")

    hostname = (parsed.hostname or "").lower().rstrip(".")
    if not hostname:
        raise ValueError("Proxy URL must include a valid hostname")

    if not allow_private_network:
        if _is_local_hostname(hostname):
            raise PermissionError(f"Blocked local/internal hostname '{hostname}' (SSRF guard)")
        try:
            lit_ip = ipaddress.ip_address(hostname)
        except ValueError:
            lit_ip = None
        if lit_ip is not None and _is_blocked_ip(lit_ip):
            raise PermissionError(f"Blocked non-public IP literal '{hostname}' (SSRF guard)")

    origin = canonicalize_origin(raw_url)
    if not origin:
        raise ValueError("Invalid target origin in proxy URL")

    default_port = 443 if scheme == "https" else 80
    port = parsed.port or default_port
    return {
        "method": meth,
        "url": raw_url,
        "scheme": scheme,
        "hostname": hostname,
        "port": port,
        "target_origin": origin,
    }


def validate_http_templates(
    *,
    url: str,
    headers: Mapping[str, str] | None,
    body: str | None,
    secret_bindings: Mapping[str, str],
) -> set[str]:
    """Verify every template placeholder matches `secret_bindings` and headers are safe."""
    if not secret_bindings:
        raise ValueError("`secret_bindings` must bind at least one Vault record")
    for var_name in secret_bindings:
        if not _VAR_NAME_RE.match(str(var_name).strip()):
            raise ValueError(f"Invalid secret binding variable name: {var_name!r}")

    referenced: set[str] = set()

    def _scan(text: str) -> None:
        for m in _ANY_PLACEHOLDER_RE.finditer(text):
            inner = m.group(1).strip()
            if not _VAR_NAME_RE.match(inner):
                raise ValueError(f"Malformed placeholder '{{{{{m.group(1)}}}}}'")
            if inner not in secret_bindings:
                raise ValueError(f"Unbound secret placeholder '{{{{{inner}}}}}'")
            referenced.add(inner)

    _scan(url)
    for k, v in (headers or {}).items():
        hk = str(k)
        hv = str(v)
        if not _HEADER_NAME_RE.match(hk) or _has_ctl_chars(hv) or "\n" in hv or "\r" in hv:
            raise ValueError(f"Invalid or unsafe HTTP header {hk!r}")
        _scan(hv)
    if body is not None:
        _scan(str(body))

    unused = sorted(set(secret_bindings.keys()) - referenced)
    if unused:
        raise ValueError(
            f"Bound secret variable(s) {unused} are not referenced via {{{{VAR}}}} in url/headers/body"
        )
    return referenced


def check_bindings_allow_origin(
    vault: VaultStore,
    secret_bindings: Mapping[str, str],
    target_origin: str,
    *,
    actor: str = "agent",
) -> list[dict[str, Any]]:
    """Fail-closed check verifying EVERY bound Vault record explicitly allowlists `target_origin`."""
    norm_target = canonicalize_origin(target_origin)
    if not norm_target:
        raise ValueError("Invalid target_origin")

    bound_records: list[dict[str, Any]] = []
    with vault._tx(False) as conn:
        for var_name, spec in secret_bindings.items():
            rid, field_spec = (
                spec.split(":", 1) if ":" in spec else (spec, "")
            )
            rid = rid.strip()
            row = conn.execute(
                "SELECT * FROM vault_records WHERE id=? AND deleted=0",
                (rid,),
            ).fetchone()
            if row is None:
                raise KeyError(f"Vault record not found: {rid}")
            raw_hosts = json.loads(row["allowed_hosts_json"] or "[]")
            allowed_hosts = sorted(
                {o for o in (canonicalize_origin(str(h)) for h in raw_hosts) if o}
            )
            if not allowed_hosts or norm_target not in allowed_hosts:
                vault.record_audit(
                    rid,
                    "http_proxy_denied",
                    actor,
                    f"Blocked HTTP proxy to {norm_target} (allowed_hosts={allowed_hosts})",
                )
                raise PermissionError(
                    f"Origin '{norm_target}' is not in allowed_hosts for vault record {rid} "
                    f"(allowed={allowed_hosts}; fail-closed)"
                )
            bound_records.append(
                {
                    "var_name": var_name,
                    "record_id": rid,
                    "field_spec": field_spec.strip() or None,
                    "row": row,
                }
            )
    return bound_records


def _expand_redaction_needles(
    secrets_by_var: Mapping[str, str],
    rendered_secret_headers: Sequence[str],
) -> list[str]:
    needles: list[str] = []
    for val in secrets_by_var.values():
        if not val:
            continue
        needles.append(val)
        if len(val) >= 4:
            raw_bytes = val.encode("utf-8")
            for b64 in (
                base64.b64encode(raw_bytes).decode("ascii"),
                base64.urlsafe_b64encode(raw_bytes).decode("ascii"),
            ):
                if len(b64) >= 6:
                    needles.append(b64)
                    stripped = b64.rstrip("=")
                    if len(stripped) >= 6:
                        needles.append(stripped)
    for hval in rendered_secret_headers:
        clean = hval.strip()
        if not clean:
            continue
        needles.append(clean)
        parts = clean.split(" ", 1)
        if len(parts) == 2 and parts[0].lower() in {"bearer", "basic", "token", "apikey"}:
            tok = parts[1].strip()
            if len(tok) >= 4:
                needles.append(tok)
    return needles


def execute_allowlisted_http_request(
    vault: VaultStore,
    passphrase: str,
    *,
    method: str = "GET",
    url: str,
    headers: Mapping[str, str] | None = None,
    body: str | None = None,
    secret_bindings: Mapping[str, str],
    timeout_seconds: float = 20.0,
    max_response_bytes: int = 256 * 1024,
    allow_insecure_http: bool = False,
    allow_private_network: bool = False,
    transport: HttpTransport | None = None,
    actor: str = "agent",
) -> dict[str, Any]:
    """Execute an HTTPS request with in-memory secret injection, host allowlist, and output redaction."""
    from .store import redact_secrets

    key = vault.unlock_key(passphrase)
    target = validate_proxy_target(
        url,
        method=method,
        allow_insecure_http=allow_insecure_http,
        allow_private_network=allow_private_network,
    )
    validate_http_templates(
        url=url,
        headers=headers,
        body=body,
        secret_bindings=secret_bindings,
    )
    bound_items = check_bindings_allow_origin(
        vault,
        secret_bindings,
        target["target_origin"],
        actor=actor,
    )

    secrets_by_var: dict[str, str] = {}
    for item in bound_items:
        row = item["row"]
        aad = f"{row['id']}:{row['kind']}:v{row['version']}"
        payload = decrypt_payload(
            key,
            base64.b64decode(row["nonce_b64"].encode("ascii")),
            base64.b64decode(row["ciphertext_b64"].encode("ascii")),
            aad=aad,
        )
        _, _, secret_str = resolve_record_field_value(
            str(row["kind"]),
            payload,
            item["field_spec"],
        )
        if _has_ctl_chars(secret_str) or "\r" in secret_str or "\n" in secret_str:
            raise ValueError(f"Secret value for {item['var_name']} contains unsafe control characters")
        secrets_by_var[str(item["var_name"])] = secret_str

    def _sub(text: str, *, url_encode: bool = False) -> str:
        def _repl(match: re.Match[str]) -> str:
            var = match.group(1).strip()
            val = secrets_by_var[var]
            return url_quote(val, safe="") if url_encode else val

        return _VALID_PLACEHOLDER_RE.sub(_repl, text)

    rendered_url = _sub(target["url"], url_encode=True)
    if canonicalize_origin(rendered_url) != target["target_origin"]:
        raise PermissionError("Rendered proxy URL altered target origin (fail-closed)")

    rendered_headers: dict[str, str] = {}
    secret_header_values: list[str] = []
    for hk, hv in (headers or {}).items():
        hv_str = str(hv)
        has_var = bool(_VALID_PLACEHOLDER_RE.search(hv_str))
        rendered_val = _sub(hv_str, url_encode=False)
        if _has_ctl_chars(rendered_val) or "\r" in rendered_val or "\n" in rendered_val:
            raise ValueError(f"Rendered header {hk!r} contains unsafe control characters")
        rendered_headers[str(hk)] = rendered_val
        if has_var:
            secret_header_values.append(rendered_val)

    body_bytes: bytes | None = None
    if body is not None:
        body_bytes = _sub(str(body), url_encode=False).encode("utf-8")

    needles = _expand_redaction_needles(secrets_by_var, secret_header_values)
    timeout = max(1.0, min(float(timeout_seconds), 60.0))
    cap = max(1024, min(int(max_response_bytes), 1024 * 1024))

    if transport is None and not allow_private_network:
        _verify_public_hostname(target["hostname"], int(target["port"]))

    status_code = 0
    raw_resp_headers: dict[str, str] = {}
    raw_resp_bytes = b""
    redirect_blocked = False

    if transport is not None:
        try:
            status_code, hdrs_map, raw_resp_bytes = transport(
                target["method"],
                rendered_url,
                rendered_headers,
                body_bytes,
                timeout,
            )
            raw_resp_headers = {str(k): str(v) for k, v in hdrs_map.items()}
            redirect_blocked = 300 <= int(status_code) < 400
        except Exception as exc:
            safe_err = redact_secrets(str(exc), needles)
            raise RuntimeError(f"Controlled HTTP proxy transport error: {safe_err}") from None
    else:
        req = Request(
            rendered_url,
            data=body_bytes,
            headers=rendered_headers,
            method=target["method"],
        )
        opener = build_opener(ProxyHandler({}), _NoRedirect())
        try:
            with opener.open(req, timeout=timeout) as resp:
                status_code = int(getattr(resp, "status", 200) or 200)
                raw_resp_headers = {str(k): str(v) for k, v in resp.headers.items()}
                raw_resp_bytes = resp.read(cap + 1)
        except HTTPError as exc:
            status_code = int(exc.code)
            redirect_blocked = 300 <= status_code < 400
            raw_resp_headers = {str(k): str(v) for k, v in (exc.headers.items() if exc.headers else [])}
            try:
                raw_resp_bytes = exc.read(cap + 1)
            except Exception:
                raw_resp_bytes = b""
            finally:
                exc.close()
        except (URLError, OSError, TimeoutError) as exc:
            safe_err = redact_secrets(str(exc), needles)
            raise RuntimeError(f"Controlled HTTP proxy request failed: {safe_err}") from None

    truncated = len(raw_resp_bytes) > cap
    if truncated:
        raw_resp_bytes = raw_resp_bytes[:cap]

    decoded_body = raw_resp_bytes.decode("utf-8", errors="replace")
    redacted_body = redact_secrets(decoded_body, needles)
    redacted_headers = {
        str(k): redact_secrets(str(v), needles)
        for k, v in raw_resp_headers.items()
    }
    safe_url = redact_secrets(rendered_url, needles)

    now = now_ms()
    with vault._tx(True) as conn:
        for item in bound_items:
            vault._audit(
                conn,
                item["record_id"],
                "http_proxy_request",
                actor,
                f"{target['method']} {target['target_origin']} -> HTTP {status_code} (redirect_blocked={redirect_blocked})",
                now,
            )

    return {
        "ok": 200 <= int(status_code) < 300,
        "status_code": int(status_code),
        "method": target["method"],
        "target_origin": target["target_origin"],
        "url": safe_url,
        "headers": redacted_headers,
        "body": redacted_body,
        "body_truncated": truncated,
        "redirect_blocked": redirect_blocked,
        "secrets_redacted": True,
        "content_is_untrusted_data": True,
    }
