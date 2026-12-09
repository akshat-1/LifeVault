"""XChaCha20-Poly1305 (IETF, 192-bit nonce) via libsodium. Every call uses a fresh nonce."""

from __future__ import annotations

from nacl import bindings
from nacl.exceptions import CryptoError
from nacl.utils import random

NONCE_BYTES = bindings.crypto_aead_xchacha20poly1305_ietf_NPUBBYTES  # 24
KEY_BYTES = bindings.crypto_aead_xchacha20poly1305_ietf_KEYBYTES  # 32
TAG_BYTES = bindings.crypto_aead_xchacha20poly1305_ietf_ABYTES  # 16


class AeadError(Exception):
    pass


def new_nonce() -> bytes:
    return random(NONCE_BYTES)


def encrypt(key: bytes, nonce: bytes, plaintext: bytes, aad: bytes | None) -> bytes:
    return bindings.crypto_aead_xchacha20poly1305_ietf_encrypt(plaintext, aad, nonce, bytes(key))


def decrypt(key: bytes, nonce: bytes, ciphertext: bytes, aad: bytes | None) -> bytes:
    try:
        return bindings.crypto_aead_xchacha20poly1305_ietf_decrypt(
            ciphertext, aad, nonce, bytes(key)
        )
    except CryptoError as exc:
        raise AeadError("authentication failed") from exc
