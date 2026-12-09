"""Hardening for a loopback HTTP API that a hostile web page could try to reach."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from urllib.parse import urlsplit

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp

from app.config import LOOPBACK_HOSTS, Settings

CLIENT_HEADER = "X-LifeVault-Client"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
CSP = (
    "default-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; "
    "object-src 'self' blob:; frame-src 'self' blob:; style-src 'self' 'unsafe-inline'; "
    "font-src 'self'; connect-src 'self'; script-src 'self'; base-uri 'none'; "
    "form-action 'self'; frame-ancestors 'none'"
)


def allowed_hosts(settings: Settings) -> list[str]:
    hosts = list(LOOPBACK_HOSTS)
    if settings.host not in hosts:
        hosts.append(settings.host)
    for origin in settings.dev_origins:
        host = urlsplit(origin).hostname
        if host and host not in hosts:
            hosts.append(host)
    return hosts


class GuardMiddleware(BaseHTTPMiddleware):
    """Blocks cross-site request forgery and adds no-store / isolation headers.

    * Non-safe /api requests must carry ``X-LifeVault-Client: 1``. A cross-origin page can
      only add a custom header after a CORS preflight, which this server never approves.
    * When the browser sends an Origin, it must be one of ours.
    """

    def __init__(self, app: ASGIApp, settings: Settings) -> None:
        super().__init__(app)
        self.settings = settings
        hosts = allowed_hosts(settings)
        self.origins = {
            f"{scheme}://{h}:{settings.port}" for h in hosts for scheme in ("http", "https")
        }
        self.origins |= {f"http://{h}" for h in hosts if settings.port == 80}
        self.origins |= set(settings.dev_origins)

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        path = request.url.path
        is_api = path.startswith("/api/")
        unsafe = is_api and request.method not in SAFE_METHODS
        if unsafe and request.headers.get(CLIENT_HEADER) != "1":
            return JSONResponse({"detail": "missing client header"}, status_code=403)
        origin = request.headers.get("origin")
        if is_api and origin and origin != "null" and origin not in self.origins:
            return JSONResponse({"detail": "cross-origin request refused"}, status_code=403)
        response = await call_next(request)
        h = response.headers
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("Referrer-Policy", "no-referrer")
        h.setdefault("Cross-Origin-Resource-Policy", "same-origin")
        h.setdefault("X-Frame-Options", "DENY")
        if is_api:
            h["Cache-Control"] = "no-store"
        else:
            h.setdefault("Content-Security-Policy", CSP)
        return response


class LockedMiddleware(BaseHTTPMiddleware):
    """Every /api route outside /api/vault/ and /api/system/ answers 423 while locked."""

    def __init__(self, app: ASGIApp, is_unlocked: Callable[[], bool]) -> None:
        super().__init__(app)
        self.is_unlocked = is_unlocked

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        path = request.url.path
        gated = path.startswith("/api/") and not path.startswith(
            ("/api/vault/", "/api/system/", "/api/health")
        )
        if gated and not self.is_unlocked():
            return JSONResponse({"detail": "vault is locked"}, status_code=423)
        return await call_next(request)
