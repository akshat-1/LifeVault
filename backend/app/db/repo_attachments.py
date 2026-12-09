"""Copy-in, content-addressed, losslessly compressed attachments (PLAN.md §2C)."""

from __future__ import annotations

import hashlib
import re
import uuid
from typing import Any

import zstandard

from app.db.repo_items import get_item
from app.errors import AttachmentTooLarge, IntegrityFailure, NotFound
from app.vault.session import VaultSession

ZSTD_LEVEL = 6
NO_INFLATION_RATIO = 0.98
MIB = 1024 * 1024
_META_COLUMNS = (
    "id",
    "item_id",
    "file_name",
    "mime_type",
    "raw_sha256",
    "added_at",
    "deleted_at",
    "device_id",
)
_UNSAFE_NAME = re.compile(r"[\x00-\x1f\x7f]")


def safe_file_name(name: str) -> str:
    """Keep only the base name (either path separator) and drop control characters."""
    base = re.split(r"[\\/]", name or "")[-1]
    base = _UNSAFE_NAME.sub("", base).strip().strip(".") or "attachment"
    return base[:255]


def compress_for_storage(raw: bytes) -> tuple[bytes, str]:
    """zstd unless it fails to save at least 2% (already-compressed media is stored raw)."""
    compressed = zstandard.ZstdCompressor(level=ZSTD_LEVEL).compress(raw)
    if len(compressed) <= int(len(raw) * NO_INFLATION_RATIO):
        return compressed, "zstd"
    return raw, "none"


def ingest_attachment(
    s: VaultSession,
    item_id: str,
    file_name: str,
    mime_type: str | None,
    raw: bytes,
    *,
    limit_bytes: int,
) -> dict[str, Any]:
    if len(raw) > limit_bytes:
        raise AttachmentTooLarge(
            f"attachment is {len(raw) / MIB:.1f} MiB; the limit is {limit_bytes / MIB:.0f} MiB"
        )
    sha = hashlib.sha256(raw).hexdigest()
    now = s.now_iso()
    att_id = str(uuid.uuid4())
    meta: dict[str, str | None] = {
        "id": att_id,
        "item_id": item_id,
        "file_name": safe_file_name(file_name),
        "mime_type": (mime_type or "application/octet-stream")[:200],
        "raw_sha256": sha,
        "added_at": now,
        "deleted_at": None,
        "device_id": s.device_id,
    }
    with s.tx() as c:
        get_item(s, item_id)
        exists = c.execute("SELECT 1 FROM attachment_blobs WHERE raw_sha256 = ?", (sha,)).fetchone()
        if exists is None:
            stored, compression = compress_for_storage(raw)
            c.execute(
                "INSERT INTO attachment_blobs (raw_sha256, raw_size_bytes, stored_size_bytes, "
                "compression, data, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (sha, len(raw), len(stored), compression, stored, now),
            )
        c.execute(
            f"INSERT INTO attachments ({', '.join(_META_COLUMNS)}) "
            f"VALUES ({', '.join(':' + k for k in _META_COLUMNS)})",
            meta,
        )
    return get_attachment_meta(s, att_id)


_META_SELECT = (
    "SELECT a.id, a.item_id, a.file_name, a.mime_type, a.raw_sha256, a.added_at, a.deleted_at, "
    "a.device_id, b.raw_size_bytes, b.stored_size_bytes, b.compression "
    "FROM attachments a JOIN attachment_blobs b ON b.raw_sha256 = a.raw_sha256"
)


def get_attachment_meta(
    s: VaultSession, att_id: str, *, include_deleted: bool = False
) -> dict[str, Any]:
    with s.read() as c:
        row = c.execute(_META_SELECT + " WHERE a.id = ?", (att_id,)).fetchone()
    if row is None or (row["deleted_at"] is not None and not include_deleted):
        raise NotFound(f"attachment {att_id} not found")
    return dict(row)


def list_attachments(s: VaultSession, item_id: str) -> list[dict[str, Any]]:
    with s.read() as c:
        rows = c.execute(
            _META_SELECT + " WHERE a.item_id = ? AND a.deleted_at IS NULL ORDER BY a.added_at",
            (item_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def read_attachment(s: VaultSession, att_id: str) -> tuple[dict[str, Any], bytes]:
    """Return (meta, original bytes), bit-exact verified against raw_sha256."""
    meta = get_attachment_meta(s, att_id)
    with s.read() as c:
        blob = c.execute(
            "SELECT compression, data, raw_size_bytes FROM attachment_blobs WHERE raw_sha256 = ?",
            (meta["raw_sha256"],),
        ).fetchone()
    data = bytes(blob["data"])
    if blob["compression"] == "zstd":
        try:
            data = zstandard.ZstdDecompressor().decompress(
                data, max_output_size=blob["raw_size_bytes"]
            )
        except zstandard.ZstdError as exc:
            raise IntegrityFailure(f"attachment {att_id} failed to decompress") from exc
    if hashlib.sha256(data).hexdigest() != meta["raw_sha256"]:
        raise IntegrityFailure(f"attachment {att_id} failed SHA-256 verification")
    return meta, data


def soft_delete_attachment(s: VaultSession, att_id: str) -> None:
    with s.tx() as c:
        get_attachment_meta(s, att_id)
        c.execute("UPDATE attachments SET deleted_at = ? WHERE id = ?", (s.now_iso(), att_id))
