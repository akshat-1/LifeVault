"""Key derivation: HKDF-SHA256 for the Master Key slot, Argon2id for the passphrase slot."""

from __future__ import annotations

import unicodedata

from argon2.low_level import Type, hash_secret_raw
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

MASTER_WRAP_INFO = b"lifevault-master-wrap-v2"
DEFAULT_ARGON2 = {"t": 3, "m": 65536, "p": 4}
# Upper bounds protect against a hostile header asking for absurd work/memory.
ARGON2_LIMITS = {"t": (1, 20), "m": (8 * 1024, 2 * 1024 * 1024), "p": (1, 16)}


def master_wrap_key(master_key: bytes, vault_id: str) -> bytes:
    return HKDF(
        algorithm=hashes.SHA256(), length=32, salt=vault_id.encode("utf-8"), info=MASTER_WRAP_INFO
    ).derive(master_key)


def normalize_passphrase(passphrase: str) -> bytes:
    return unicodedata.normalize("NFC", passphrase).encode("utf-8")


def passphrase_wrap_key(passphrase: str, salt: bytes, params: dict[str, int]) -> bytes:
    return hash_secret_raw(
        secret=normalize_passphrase(passphrase),
        salt=salt,
        time_cost=params["t"],
        memory_cost=params["m"],
        parallelism=params["p"],
        hash_len=32,
        type=Type.ID,
    )
