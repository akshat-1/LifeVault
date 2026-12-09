"""LVK1 portable Master Key: 256 random bits + 2-byte SHA-256 checksum, Base32, hyphen-grouped."""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re

from app.errors import MasterKeyFormatError

PREFIX = "LVK1"
KEY_BYTES = 32
CHECKSUM_BYTES = 2
ENCODED_LEN = 55  # ceil((32 + 2) * 8 / 5)
GROUP = 4
_B32 = re.compile(r"^[A-Z2-7]+$")


def _checksum(key: bytes) -> bytes:
    return hashlib.sha256(key).digest()[:CHECKSUM_BYTES]


def encode(key: bytes) -> str:
    if len(key) != KEY_BYTES:
        raise ValueError("master key must be 32 bytes")
    body = base64.b32encode(key + _checksum(key)).decode("ascii").rstrip("=")
    groups = [body[i : i + GROUP] for i in range(0, len(body), GROUP)]
    return "-".join([PREFIX, *groups])


def generate() -> tuple[bytes, str]:
    key = os.urandom(KEY_BYTES)
    return key, encode(key)


def decode(text: str) -> bytes:
    """Validate prefix, alphabet, length and checksum; return the 32 key bytes."""
    if not isinstance(text, str):
        raise MasterKeyFormatError("Master Key must be text")
    cleaned = re.sub(r"\s+", "", text).upper()
    if not cleaned.startswith(PREFIX):
        raise MasterKeyFormatError("Master Key must start with 'LVK1-'")
    body = cleaned[len(PREFIX) :].replace("-", "")
    if len(body) != ENCODED_LEN:
        raise MasterKeyFormatError(
            f"Master Key has {len(body)} characters after 'LVK1-'; expected {ENCODED_LEN}"
        )
    if not _B32.match(body):
        bad = sorted({c for c in body if not ("A" <= c <= "Z" or "2" <= c <= "7")})
        raise MasterKeyFormatError(
            f"Master Key contains invalid characters {''.join(bad)!r} (allowed: A-Z, 2-7)"
        )
    raw = base64.b32decode(body + "=" * (-len(body) % 8))
    key, check = raw[:KEY_BYTES], raw[KEY_BYTES:]
    # 55 chars carry 275 bits for 272 bits of data: the last character has 3 unused bits that
    # b32decode ignores. Requiring the canonical encoding makes edits there detectable too.
    canonical = base64.b32encode(raw).decode("ascii").rstrip("=")
    if not hmac.compare_digest(check, _checksum(key)) or canonical != body:
        raise MasterKeyFormatError("Master Key checksum mismatch: check for a typo")
    return key
