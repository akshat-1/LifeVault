"""Vault lifecycle routes: always reachable, even while locked."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Header, Query, Request, Response
from fastapi.concurrency import run_in_threadpool

from app.api.deps import get_state, read_body_limited, require_unlocked
from app.api.schemas import CreateVaultIn, PassphraseIn, RotateIn, UnlockIn
from app.errors import LifeVaultError, WrongKeyError

router = APIRouter(prefix="/api/vault", tags=["vault"])


class TooManyAttempts(LifeVaultError):
    status_code = 429

    def __init__(self, message: str, retry_after: float) -> None:
        super().__init__(message)
        self.retry_after = retry_after


@router.get("/status")
def status(request: Request) -> dict[str, Any]:
    state = get_state(request)
    info = state.manager.status()
    engine = state.engine
    info["sync"] = {"status": "locked", "provider_id": None, "last_synced_at": None, "error": None}
    if not info["locked"]:
        s = state.manager.session
        with s.read() as c:
            row = c.execute(
                "SELECT provider_id, last_synced_at, is_dirty FROM sync_state WHERE id = 1"
            ).fetchone()
        info["sync"] = {
            "status": str(engine.status),
            "provider_id": row["provider_id"],
            "last_synced_at": row["last_synced_at"],
            "pending_changes": bool(row["is_dirty"]),
            "error": engine.last_error,
        }
    info["idle_lock_minutes"] = state.settings.idle_lock_minutes
    return info


@router.post("/create", status_code=201)
def create(body: CreateVaultIn, request: Request) -> dict[str, str]:
    master_key = get_state(request).manager.create(passphrase=body.passphrase)
    return {"master_key": master_key}


@router.post("/unlock")
def unlock(body: UnlockIn, request: Request) -> dict[str, Any]:
    state = get_state(request)
    wait = state.limiter.retry_after()
    if wait > 0:
        seconds = int(wait) + 1
        raise TooManyAttempts(f"too many failed attempts; try again in {seconds} s", seconds)
    if (body.master_key is None) == (body.passphrase is None):
        raise LifeVaultError("send exactly one of master_key or passphrase")
    try:
        state.manager.unlock(master_key=body.master_key, passphrase=body.passphrase)
    except WrongKeyError:
        state.limiter.failed()
        raise
    state.limiter.succeeded()
    return {"locked": False}


@router.post("/lock")
def lock(request: Request) -> dict[str, Any]:
    get_state(request).manager.lock()
    return {"locked": True}


@router.post("/import", status_code=201)
async def import_vault(
    request: Request,
    master_key: str = Header(alias="X-LifeVault-Master-Key", max_length=200),
    replace: bool = Query(default=False),
) -> dict[str, Any]:
    state = get_state(request)
    raw = await read_body_limited(request, state.settings.import_limit_bytes, "vault file")
    await run_in_threadpool(state.manager.import_vault, raw, master_key, replace=replace)
    return {"locked": False, "vault_id": state.manager.session.vault_id}


@router.get("/export")
def export(request: Request) -> Response:
    require_unlocked(request)
    blob = get_state(request).manager.export_bytes()
    return Response(
        blob,
        media_type="application/octet-stream",
        headers={"Content-Disposition": 'attachment; filename="vault.pvault"'},
    )


@router.post("/rotate-master-key")
def rotate(body: RotateIn, request: Request) -> dict[str, str]:
    require_unlocked(request)
    state = get_state(request)
    key = state.manager.rotate_master_key(rekey_dek=body.rekey_dek, passphrase=body.passphrase)
    state.scheduler.trigger()
    return {"master_key": key}


@router.put("/passphrase")
def set_passphrase(body: PassphraseIn, request: Request) -> dict[str, bool]:
    require_unlocked(request)
    get_state(request).manager.set_passphrase(body.passphrase)
    return {"has_passphrase_slot": body.passphrase is not None}
