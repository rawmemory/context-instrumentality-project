"""Localhost security middleware protecting the Workbench API from DNS rebinding & cross-origin requests.

Defends against two real-world browser threats against loopback services:
  1. DNS Rebinding (`Host: attacker.com:8765` resolving to `127.0.0.1`): rejects any request
     whose Host header is not an explicit loopback host (`127.0.0.1`, `localhost`, `::1`, or
     Starlette/FastAPI `testserver`/`testclient`).
  2. Cross-Origin & Sandboxed-iframe `Origin: null` attacks: rejects `Origin: null` and any
     non-loopback `Origin` on `/api/*`, while allowing browser extension origins
     (`chrome-extension://`, `moz-extension://`) strictly on the MV3 capture endpoints
     (`/api/v2/*` and `/api/channels/browser/*`).
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

_ALLOWED_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "testserver", "testclient"})
_EXTENSION_ORIGIN_RE = re.compile(r"^(?:chrome-extension://[a-z]{32}|moz-extension://[a-f0-9-]+)$", re.I)
_EXTENSION_ALLOWED_PREFIXES = ("/api/v2/", "/api/channels/browser/")


def _extract_host_only(raw_host: str) -> str:
    h = raw_host.strip().lower()
    if not h:
        return ""
    if h.startswith("["):
        end = h.find("]")
        return h[1:end] if end != -1 else h
    if ":" in h:
        return h.rsplit(":", 1)[0]
    return h


def _is_loopback_origin(origin: str) -> bool:
    try:
        parsed = urlparse(origin)
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"}:
        return False
    host = (parsed.hostname or "").lower()
    return host in {"127.0.0.1", "localhost", "::1"}


class LocalhostSecurityMiddleware(BaseHTTPMiddleware):
    """Fail-closed Host and Origin guard for localhost-only FastAPI services."""

    async def dispatch(self, request: Request, call_next) -> Response:  # type: ignore[override]
        raw_host = request.headers.get("host") or ""
        if raw_host:
            host = _extract_host_only(raw_host)
            if host not in _ALLOWED_HOSTS:
                return JSONResponse(
                    status_code=403,
                    content={"detail": "Forbidden Host header (localhost DNS rebinding protection)"},
                )

        origin = request.headers.get("origin")
        path = request.url.path
        if origin is not None and path.startswith("/api/"):
            clean_origin = origin.strip()
            if clean_origin.lower() == "null":
                return JSONResponse(
                    status_code=403,
                    content={"detail": "Forbidden Origin: null on localhost API"},
                )
            if _is_loopback_origin(clean_origin):
                return await call_next(request)
            if _EXTENSION_ORIGIN_RE.match(clean_origin):
                if request.method == "OPTIONS" or any(path.startswith(p) for p in _EXTENSION_ALLOWED_PREFIXES):
                    return await call_next(request)
                return JSONResponse(
                    status_code=403,
                    content={"detail": "Browser extension origin is restricted to /api/v2/* and /api/channels/browser/*"},
                )
            return JSONResponse(
                status_code=403,
                content={"detail": "Forbidden cross-origin request to localhost API"},
            )

        return await call_next(request)
