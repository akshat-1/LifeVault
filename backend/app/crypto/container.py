"""PVLT v2 single-file container (PLAN.md §3B).

[0:6]   b"PVLT\\x00\\x02"
[6:8]   flags, uint16 BE (bit 0 = zstd payload; all other bits must be 0)
[8:12]  N = header length, uint32 BE
[12:M]  canonical UTF-8 JSON header (M = 12 + N)
[M:]    XChaCha20-Poly1305(key=DEK, nonce=payload_nonce, pt=zstd(sqlite), aad=raw[0:M])
"""

from __future__ import annotations

import base64
import binascii
import json
import struct
import uuid
from dataclasses import dataclass
from typing import Any

import zstandard

from app.crypto import aead
from app.crypto.kdf import ARGON2_LIMITS
from app.errors import AuthenticationFailed, ContainerFormatError

MAGIC = b"PVLT\x00\x02"
FLAG_ZSTD = 0x0001
PREFIX_FIXED = 12
MAX_HEADER = 1024 * 1024
MAX_PLAINTEXT = 4 * 1024 * 1024 * 1024  # decompression bomb guard
ZSTD_LEVEL = 6
CIPHER = "xchacha20-poly1305"
COMPRESSION = "zstd"


def b64e(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def b64d(value: Any, *, expect_len: int | None = None, field: str = "value") -> bytes:
    if not isinstance(value, str):
        raise ContainerFormatError(f"header field {field} must be base64 text")
    try:
        raw = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ContainerFormatError(f"header field {field} is not valid base64") from exc
    if expect_len is not None and len(raw) != expect_len:
        raise ContainerFormatError(f"header field {field} must be {expect_len} bytes")
    return raw


def canonical_json(obj: dict[str, Any]) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


@dataclass(frozen=True)
class Header:
    vault_id: str
    rev: int
    payload_nonce: bytes
    key_slots: list[dict[str, Any]]

    def slot(self, kind: str) -> dict[str, Any] | None:
        return next((s for s in self.key_slots if s["type"] == kind), None)

    def to_json(self) -> dict[str, Any]:
        return {
            "vault_id": self.vault_id,
            "rev": self.rev,
            "cipher": CIPHER,
            "compression": COMPRESSION,
            "payload_nonce": b64e(self.payload_nonce),
            "key_slots": self.key_slots,
        }


def _validate_slot(slot: Any) -> None:
    if not isinstance(slot, dict):
        raise ContainerFormatError("key slot must be an object")
    kind = slot.get("type")
    b64d(slot.get("nonce"), expect_len=aead.NONCE_BYTES, field="slot.nonce")
    b64d(slot.get("wrapped_dek"), expect_len=32 + aead.TAG_BYTES, field="slot.wrapped_dek")
    if kind == "master_key":
        if set(slot) != {"type", "nonce", "wrapped_dek"}:
            raise ContainerFormatError("unexpected fields in master_key slot")
    elif kind == "passphrase":
        if set(slot) != {"type", "kdf", "salt", "params", "nonce", "wrapped_dek"}:
            raise ContainerFormatError("unexpected fields in passphrase slot")
        if slot["kdf"] != "argon2id":
            raise ContainerFormatError("unsupported passphrase KDF")
        b64d(slot["salt"], expect_len=16, field="slot.salt")
        params = slot["params"]
        if not isinstance(params, dict) or set(params) != set(ARGON2_LIMITS):
            raise ContainerFormatError("invalid Argon2 parameters")
        for name, (lo, hi) in ARGON2_LIMITS.items():
            v = params[name]
            if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
                raise ContainerFormatError(f"Argon2 parameter {name} out of range")
    else:
        raise ContainerFormatError(f"unknown key slot type {kind!r}")


def _header_from_json(obj: Any) -> Header:
    required = {"vault_id", "rev", "cipher", "compression", "payload_nonce", "key_slots"}
    if not isinstance(obj, dict) or set(obj) != required:
        raise ContainerFormatError("header has missing or unexpected fields")
    if obj["cipher"] != CIPHER or obj["compression"] != COMPRESSION:
        raise ContainerFormatError("unsupported cipher or compression")
    try:
        vault_id = str(uuid.UUID(obj["vault_id"]))
    except (ValueError, TypeError, AttributeError) as exc:
        raise ContainerFormatError("vault_id is not a UUID") from exc
    if vault_id != obj["vault_id"]:
        raise ContainerFormatError("vault_id is not in canonical form")
    rev = obj["rev"]
    if not isinstance(rev, int) or isinstance(rev, bool) or rev < 0:
        raise ContainerFormatError("rev must be a non-negative integer")
    slots = obj["key_slots"]
    if not isinstance(slots, list) or not slots:
        raise ContainerFormatError("key_slots must be a non-empty list")
    for slot in slots:
        _validate_slot(slot)
    kinds = [s["type"] for s in slots]
    if len(set(kinds)) != len(kinds) or "master_key" not in kinds:
        raise ContainerFormatError("key_slots must hold exactly one master_key slot")
    nonce = b64d(obj["payload_nonce"], expect_len=aead.NONCE_BYTES, field="payload_nonce")
    return Header(vault_id=vault_id, rev=rev, payload_nonce=nonce, key_slots=slots)


def parse_header(raw: bytes) -> tuple[Header, int]:
    """Validate the unauthenticated prefix and return (header, prefix_len). Works while locked."""
    if len(raw) < PREFIX_FIXED or raw[:6] != MAGIC:
        if raw[:4] == b"PVLT":
            raise ContainerFormatError("unsupported PVLT version (this LifeVault reads v2)")
        raise ContainerFormatError("not a LifeVault .pvault file")
    (flags,) = struct.unpack(">H", raw[6:8])
    if flags != FLAG_ZSTD:
        raise ContainerFormatError(f"unsupported container flags 0x{flags:04x}")
    (n,) = struct.unpack(">I", raw[8:12])
    if n == 0 or n > MAX_HEADER or PREFIX_FIXED + n > len(raw):
        raise ContainerFormatError("invalid header length")
    try:
        obj = json.loads(raw[PREFIX_FIXED : PREFIX_FIXED + n].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ContainerFormatError("header is not valid UTF-8 JSON") from exc
    header = _header_from_json(obj)
    if len(raw) < PREFIX_FIXED + n + aead.TAG_BYTES:
        raise ContainerFormatError("file is truncated")
    return header, PREFIX_FIXED + n


def build(
    *, vault_id: str, rev: int, key_slots: list[dict[str, Any]], dek: bytes, sqlite_image: bytes
) -> bytes:
    """Encrypt a SQLite image. A fresh payload nonce is generated on every call."""
    header = Header(vault_id, rev, aead.new_nonce(), key_slots)
    header_bytes = canonical_json(header.to_json())
    _header_from_json(json.loads(header_bytes))  # never emit a file we would refuse to read
    prefix = MAGIC + struct.pack(">HI", FLAG_ZSTD, len(header_bytes)) + header_bytes
    compressed = zstandard.ZstdCompressor(level=ZSTD_LEVEL).compress(sqlite_image)
    return prefix + aead.encrypt(dek, header.payload_nonce, compressed, aad=prefix)


def open_payload(raw: bytes, dek: bytes) -> bytes:
    """Authenticate (AAD = the whole prefix), decrypt and decompress; return the SQLite image."""
    header, prefix_len = parse_header(raw)
    try:
        compressed = aead.decrypt(dek, header.payload_nonce, raw[prefix_len:], aad=raw[:prefix_len])
    except aead.AeadError as exc:
        raise AuthenticationFailed(
            "vault file failed authentication: it was modified or corrupted"
        ) from exc
    try:
        return zstandard.ZstdDecompressor().decompress(compressed, max_output_size=MAX_PLAINTEXT)
    except zstandard.ZstdError as exc:  # authenticated but undecodable: a writer bug
        raise AuthenticationFailed("vault payload could not be decompressed") from exc
