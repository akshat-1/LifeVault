"""FastAPI application factory. Binds to loopback by default (see __main__)."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

from app.api import items, reports, sync, system, vault
from app.api.security import GuardMiddleware, LockedMiddleware, allowed_hosts
from app.config import Settings, load_settings, self_check
from app.db.connection import SchemaTooNew
from app.errors import LifeVaultError
from app.providers.base import ProviderAuthError, ProviderError
from app.providers.credentials import CredentialStore
from app.state import AppState
from app.util.timeutil import Clock

log = logging.getLogger("lifevault")


class SPAStaticFiles(StaticFiles):
    """Serve the built frontend; unknown non-API paths fall back to index.html."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        try:
            return await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            if exc.status_code != 404 or path.startswith("api/"):
                raise
            return await super().get_response("index.html", scope)


def create_app(
    settings: Settings | None = None,
    *,
    clock: Clock | None = None,
    monotonic: Callable[[], float] = time.monotonic,
    creds: CredentialStore | None = None,
) -> FastAPI:
    self_check()
    settings = settings or load_settings()
    state = AppState(settings, clock=clock, monotonic=monotonic, creds=creds)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        state.http = httpx.AsyncClient(timeout=httpx.Timeout(30.0, read=120.0))
        state.scheduler.start()
        state.runner.start()
        try:
            yield
        finally:
            await state.scheduler.stop()
            await state.runner.stop()
            try:
                await asyncio.to_thread(state.manager.lock)  # flush + wipe keys on shutdown
            except Exception:
                log.exception("could not flush the vault on shutdown")
            await state.http.aclose()

    app = FastAPI(
        title="LifeVault",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.lifevault = state

    @app.exception_handler(LifeVaultError)
    async def domain_error(_: Request, exc: LifeVaultError) -> JSONResponse:
        headers = {}
        retry_after = getattr(exc, "retry_after", None)
        if retry_after is not None:
            headers["Retry-After"] = str(int(retry_after))
        return JSONResponse(
            {"detail": str(exc), "error": type(exc).__name__},
            status_code=exc.status_code,
            headers=headers,
        )

    @app.exception_handler(ValidationError)
    async def model_error(_: Request, exc: ValidationError) -> JSONResponse:
        """Validation raised inside a handler (quick capture, patch re-checks) is a 422 too."""
        errors = [{"loc": list(e["loc"]), "msg": e["msg"], "type": e["type"]} for e in exc.errors()]
        return JSONResponse({"detail": errors, "error": "ValidationError"}, status_code=422)

    @app.exception_handler(ProviderError)
    async def provider_error(_: Request, exc: ProviderError) -> JSONResponse:
        status = 401 if isinstance(exc, ProviderAuthError) else 502
        return JSONResponse({"detail": str(exc), "error": type(exc).__name__}, status_code=status)

    @app.exception_handler(SchemaTooNew)
    async def schema_error(_: Request, exc: SchemaTooNew) -> JSONResponse:
        return JSONResponse({"detail": str(exc), "error": "SchemaTooNew"}, status_code=409)

    for router in (vault.router, items.router, reports.router, sync.router, system.router):
        app.include_router(router)

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    # Middleware: the last added runs first. Host check -> CSRF/headers -> 423 gate.
    app.add_middleware(LockedMiddleware, is_unlocked=lambda: state.manager.state == "unlocked")
    app.add_middleware(GuardMiddleware, settings=settings)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts(settings))

    static_dir: Path | None = settings.static_dir
    if static_dir is not None and (static_dir / "index.html").is_file():
        app.mount("/", SPAStaticFiles(directory=static_dir, html=True), name="spa")
    return app
