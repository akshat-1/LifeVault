"""FastAPI dependencies and request helpers."""

from __future__ import annotations

from fastapi import Request

from app.errors import AttachmentTooLarge, VaultLocked
from app.state import AppState
from app.vault.session import VaultSession


def get_state(request: Request) -> AppState:
    state: AppState = request.app.state.lifevault
    return state


def require_unlocked(request: Request) -> VaultSession:
    """Data routes: the unlocked session, or 423. Also counts as user activity."""
    state = get_state(request)
    if state.manager.state != "unlocked":
        raise VaultLocked("vault is locked")
    state.runner.touch()
    return state.manager.session


async def read_body_limited(request: Request, limit: int, what: str = "upload") -> bytes:
    """Read the raw body into memory, refusing past `limit` without buffering the rest.

    Never spools to a temp file: plaintext attachments must not touch disk.
    """
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        raise AttachmentTooLarge(f"{what} is larger than the {limit / 1048576:.0f} MiB limit")
    buf = bytearray()
    async for chunk in request.stream():
        buf += chunk
        if len(buf) > limit:
            raise AttachmentTooLarge(f"{what} is larger than the {limit / 1048576:.0f} MiB limit")
    return bytes(buf)
