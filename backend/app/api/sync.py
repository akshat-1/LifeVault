"""BYOS configuration, OAuth sign-in, and manual sync."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.api.deps import get_state, require_unlocked
from app.api.schemas import OAuthStartIn, SyncConfigIn
from app.errors import LifeVaultError
from app.providers.base import ProviderError, StorageProvider
from app.providers.config_store import load_provider_config, save_provider_config
from app.providers.credentials import CredentialStoreUnavailable
from app.providers.oauth import ENDPOINTS, exchange_code
from app.providers.registry import PROVIDER_IDS, build_provider
from app.providers.s3 import S3Provider
from app.state import AppState
from app.vault.session import VaultSession

router = APIRouter(prefix="/api/sync", tags=["sync"])


class SyncSetupError(LifeVaultError):
    status_code = 400


def _result(r: Any) -> dict[str, Any]:
    return {"status": str(r.status), "pulled": r.pulled, "pushed": r.pushed,
            "attempts": r.attempts, "rev": r.rev, "message": r.message}  # fmt: skip


def _describe(state: AppState, s: VaultSession) -> dict[str, Any]:
    cfg = load_provider_config(s)
    with s.read() as c:
        row = c.execute("SELECT remote_path, last_synced_at, last_rev FROM sync_state").fetchone()
    provider_id, config = cfg if cfg else (None, {})
    has_secret = bool(provider_id and state.creds.get(provider_id, s.vault_id))
    return {
        "provider_id": provider_id,
        "config": config,
        "has_secret": has_secret,
        "remote_path": row["remote_path"],
        "last_synced_at": row["last_synced_at"],
        "rev": row["last_rev"],
        "status": str(state.engine.status),
        "error": state.engine.last_error,
    }


async def _activate(
    state: AppState, s: VaultSession, provider_id: str, config: dict[str, Any],
    provider: StorageProvider, remote_path: str,
) -> dict[str, Any]:  # fmt: skip
    try:
        await provider.stat(remote_path)  # connection test
        if isinstance(provider, S3Provider):
            await provider.check()
    except (ProviderError, OSError) as exc:
        raise SyncSetupError(f"could not reach the storage: {exc}") from exc
    save_provider_config(s, provider_id, config)
    with s.tx(local_only=True) as c:
        c.execute("UPDATE sync_state SET remote_path = ? WHERE id = 1", (remote_path,))
    state.engine.provider = provider
    state.engine.remote_path = remote_path
    return _result(await state.engine.sync_once())


@router.get("/config")
def get_config(request: Request) -> dict[str, Any]:
    s = require_unlocked(request)
    return {**_describe(get_state(request), s), "providers": list(PROVIDER_IDS)}


@router.put("/config")
async def put_config(body: SyncConfigIn, request: Request) -> dict[str, Any]:
    s = require_unlocked(request)
    state = get_state(request)
    current = load_provider_config(s)
    if body.provider_id is None:
        if current:
            state.creds.delete(current[0], s.vault_id)
        save_provider_config(s, None, {})
        state.engine.provider = None
        state.load_provider(s)
        return _describe(state, s)
    pid = body.provider_id
    config = dict(body.config)
    if pid == "local_folder":
        path = Path(str(config.get("path", ""))).expanduser()
        if not str(config.get("path", "")).strip() or not path.is_dir():
            raise SyncSetupError("choose an existing folder")
        config = {"path": str(path.resolve())}
    elif pid == "s3":
        if not config.get("bucket"):
            raise SyncSetupError("bucket is required")
        config = {
            k: config[k] for k in ("bucket", "prefix", "region", "endpoint_url") if config.get(k)
        }
        if body.secrets:
            if not {"access_key_id", "secret_access_key"} <= set(body.secrets):
                raise SyncSetupError("access_key_id and secret_access_key are required")
            try:
                state.creds.set("s3", s.vault_id, {
                    "access_key_id": body.secrets["access_key_id"],
                    "secret_access_key": body.secrets["secret_access_key"],
                })  # fmt: skip
            except CredentialStoreUnavailable as exc:
                raise SyncSetupError(str(exc)) from exc
    else:
        raise SyncSetupError("connect Google Drive / OneDrive with /api/sync/oauth/start")
    try:
        provider = build_provider(
            pid, config, creds=state.creds, vault_id=s.vault_id, http=state.http
        )
    except (ProviderError, KeyError, ValueError) as exc:
        raise SyncSetupError(str(exc)) from exc
    result = await _activate(state, s, pid, config, provider, body.remote_path)
    return {**_describe(state, s), "sync": result}


@router.post("/oauth/start")
def oauth_start(body: OAuthStartIn, request: Request) -> dict[str, str]:
    s = require_unlocked(request)
    state = get_state(request)
    try:
        state.creds.ensure_available()
    except CredentialStoreUnavailable as exc:
        raise SyncSetupError(str(exc)) from exc
    redirect_uri = str(request.url_for("oauth_callback"))
    url = state.oauth.start(
        ENDPOINTS[body.provider_id], client_id=body.client_id, client_secret=body.client_secret,
        redirect_uri=redirect_uri, vault_id=s.vault_id,
    )  # fmt: skip
    return {"auth_url": url, "redirect_uri": redirect_uri}


def _page(title: str, message: str, status: int = 200) -> HTMLResponse:
    from html import escape

    body = (f"<!doctype html><meta charset=utf-8><title>{escape(title)}</title>"
            f"<body style='font-family:system-ui;padding:3rem;max-width:32rem;margin:auto'>"
            f"<h1>{escape(title)}</h1><p>{escape(message)}</p></body>")  # fmt: skip
    return HTMLResponse(body, status_code=status)


@router.get("/oauth/callback", name="oauth_callback")
async def oauth_callback(
    request: Request, state: str = "", code: str = "", error: str = ""
) -> HTMLResponse:
    s = require_unlocked(request)
    app_state = get_state(request)
    if error:
        return _page("Sign-in cancelled", f"The provider reported: {error}.", 400)
    try:
        pending = app_state.oauth.take(state)
        if pending.vault_id != s.vault_id:
            raise SyncSetupError("this sign-in was started for a different vault")
        if app_state.http is None:
            raise SyncSetupError("server is not ready")
        await exchange_code(app_state.http, pending, code, app_state.creds)
        pid = pending.endpoints.provider_id
        config = {"client_id": pending.client_id}
        provider = build_provider(
            pid, config, creds=app_state.creds, vault_id=s.vault_id, http=app_state.http
        )
        await _activate(app_state, s, pid, config, provider, "vault.pvault")
    except (LifeVaultError, ProviderError, CredentialStoreUnavailable) as exc:
        return _page("Could not connect", str(exc), 400)
    return _page("Connected", "LifeVault can now sync. You can close this window.")


@router.post("/now")
async def sync_now(request: Request) -> dict[str, Any]:
    require_unlocked(request)
    state = get_state(request)
    if state.engine.provider is None:
        raise SyncSetupError("no storage provider is connected")
    return _result(await state.engine.sync_once())


@router.get("/status")
def sync_status(request: Request) -> dict[str, Any]:
    s = require_unlocked(request)
    return _describe(get_state(request), s)
