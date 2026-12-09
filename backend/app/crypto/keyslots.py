"""Key slots wrapping the single Vault DEK (Master Key slot mandatory, passphrase optional)."""

from __future__ import annotations

import os
from typing import Any

from app.crypto import aead
from app.crypto.container import Header, b64d, b64e
from app.crypto.kdf import DEFAULT_ARGON2, master_wrap_key, passphrase_wrap_key
from app.errors import WrongKeyError


def new_dek() -> bytearray:
    return bytearray(os.urandom(32))


def make_master_slot(dek: bytes | bytearray, master_key: bytes, vault_id: str) -> dict[str, Any]:
    nonce = aead.new_nonce()
    wrapped = aead.encrypt(master_wrap_key(master_key, vault_id), nonce, bytes(dek), aad=None)
    return {"type": "master_key", "nonce": b64e(nonce), "wrapped_dek": b64e(wrapped)}


def make_passphrase_slot(
    dek: bytes | bytearray, passphrase: str, params: dict[str, int] | None = None
) -> dict[str, Any]:
    if not passphrase:
        raise ValueError("passphrase must not be empty")
    params = dict(params or DEFAULT_ARGON2)
    salt, nonce = os.urandom(16), aead.new_nonce()
    wrapped = aead.encrypt(passphrase_wrap_key(passphrase, salt, params), nonce, bytes(dek), None)
    return {
        "type": "passphrase",
        "kdf": "argon2id",
        "salt": b64e(salt),
        "params": params,
        "nonce": b64e(nonce),
        "wrapped_dek": b64e(wrapped),
    }


def _unwrap(slot: dict[str, Any], wrap_key: bytes, what: str) -> bytearray:
    try:
        dek = aead.decrypt(wrap_key, b64d(slot["nonce"]), b64d(slot["wrapped_dek"]), aad=None)
    except aead.AeadError as exc:
        raise WrongKeyError(f"{what} does not unlock this vault") from exc
    return bytearray(dek)


def unwrap_with_master_key(header: Header, master_key: bytes) -> bytearray:
    slot = header.slot("master_key")
    assert slot is not None  # guaranteed by header validation
    return _unwrap(slot, master_wrap_key(master_key, header.vault_id), "this Master Key")


def unwrap_with_passphrase(header: Header, passphrase: str) -> bytearray:
    slot = header.slot("passphrase")
    if slot is None:
        raise WrongKeyError("this vault has no passphrase set; unlock with the Master Key")
    key = passphrase_wrap_key(passphrase, b64d(slot["salt"]), slot["params"])
    return _unwrap(slot, key, "this passphrase")


def replace_slot(
    slots: list[dict[str, Any]], new: dict[str, Any] | None, kind: str
) -> list[dict[str, Any]]:
    """Return slots with the `kind` slot replaced by `new` (or removed when new is None)."""
    out = [s for s in slots if s["type"] != kind]
    if new is not None:
        out.append(new)
    order = {"master_key": 0, "passphrase": 1}
    return sorted(out, key=lambda s: order.get(s["type"], 9))
