"""Process control: report what is saved, and quit only once everything is safe.

Quit order: flush the encrypted mirror (must succeed, no override) -> push pending changes
to the sync provider (a failure needs ``force``) -> lock (wipes keys) -> graceful shutdown.
Works while locked too: locking already wrote the mirror, so there is nothing in memory.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.api.deps import get_state
from app.sync.engine import SyncStatus

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/system", tags=["system"])

SYNC_TIMEOUT_S = 30.0
SHUTDOWN_DELAY_S = 0.25  # let the response reach the browser first


class QuitIn(BaseModel):
    force: bool = False


def _save_state(request: Request) -> dict[str, Any]:
    state = get_state(request)
    manager = state.manager
    locked = manager.state != "unlocked"
    engine = state.engine
    sync: dict[str, Any] = {"configured": False, "provider_id": None, "pending_changes": False,
                            "status": str(engine.status), "last_synced_at": None,
                            "error": engine.last_error}  # fmt: skip
    if not locked:
        with manager.session.read() as c:
            row = c.execute(
                "SELECT provider_id, is_dirty, last_synced_at FROM sync_state WHERE id = 1"
            ).fetchone()
        sync.update(
            configured=engine.provider is not None,
            provider_id=row["provider_id"],
            pending_changes=bool(row["is_dirty"]),
            last_synced_at=row["last_synced_at"],
        )
    return {
        "locked": locked,
        "initialized": manager.state != "uninitialized",
        "unsaved_local_changes": manager.has_unsaved_changes,
        "sync": sync,
    }


@router.get("/save-state")
def save_state(request: Request) -> dict[str, Any]:
    return _save_state(request)


@router.post("/quit")
async def quit_app(body: QuitIn, request: Request) -> JSONResponse:
    state = get_state(request)
    shutdown = getattr(request.app.state, "request_shutdown", None)
    if shutdown is None:
        return JSONResponse(
            {"detail": "this server was not started by the LifeVault CLI and cannot stop itself",
             "error": "ShutdownUnavailable"}, status_code=503)  # fmt: skip

    manager = state.manager
    synced: bool | None = None
    if manager.state == "unlocked":
        # 1. Local save. Never optional: an in-memory change would be lost for good.
        try:
            await asyncio.to_thread(manager.flush)
        except Exception as exc:
            log.exception("quit: could not write the vault file")
            return JSONResponse(
                {"detail": f"Could not save the vault to disk: {exc}. LifeVault is still "
                           "running and your changes are still in memory.",
                 "error": "SaveFailed", "saved_locally": False}, status_code=500)  # fmt: skip

        # 2. Remote push, if sync is set up and anything is waiting.
        engine = state.engine
        if engine.provider is not None:
            try:
                result = await asyncio.wait_for(engine.sync_once(), SYNC_TIMEOUT_S)
                synced = result.status == SyncStatus.SYNCED
                reason = result.message or str(result.status)
            except TimeoutError:
                synced, reason = False, f"sync took longer than {int(SYNC_TIMEOUT_S)} s"
            except Exception as exc:  # provider errors must not block a forced quit
                synced, reason = False, str(exc)
            if not synced and not body.force:
                return JSONResponse(
                    {"detail": f"Saved on this device, but not uploaded: {reason}",
                     "error": "SyncPending", "saved_locally": True, "synced": False,
                     "reason": reason}, status_code=409)  # fmt: skip
            await asyncio.to_thread(manager.flush)  # sync bookkeeping (etag, rev) lives there too

        # 3. Lock: final flush + wipe the key from memory.
        try:
            await asyncio.to_thread(manager.lock)
        except Exception as exc:
            return JSONResponse(
                {"detail": f"Could not save the vault to disk: {exc}", "error": "SaveFailed",
                 "saved_locally": False}, status_code=500)  # fmt: skip

    log.info("quit requested from the UI; shutting down")
    asyncio.get_running_loop().call_later(SHUTDOWN_DELAY_S, shutdown)
    return JSONResponse({"stopping": True, "saved_locally": True, "synced": synced})
