from __future__ import annotations

import hashlib
import os
import struct
import zlib

import pytest

from app.db.connection import db_size_bytes
from app.db.gc import collect_blobs
from app.db.repo_attachments import (
    get_attachment_meta,
    ingest_attachment,
    list_attachments,
    read_attachment,
    safe_file_name,
    soft_delete_attachment,
)
from app.db.repo_items import create_item
from app.errors import AttachmentTooLarge, NotFound
from app.models import ItemCreate
from tests.conftest import restart

LIMIT = 25 * 1024 * 1024


def make_png(width=64, height=64) -> bytes:
    raw = b"".join(b"\x00" + os.urandom(width * 3) for _ in range(height))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        )

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def make_pdf() -> bytes:
    body = "BT /F1 12 Tf 72 720 Td (Receipt: rent paid) Tj ET\n" * 200
    return (
        b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
        b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
        b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R>>endobj\n"
        + f"4 0 obj<</Length {len(body)}>>stream\n{body}endstream endobj\n".encode()
        + b"trailer<</Root 1 0 R>>\n%%EOF\n"
    )


@pytest.fixture
def item(session):
    return create_item(session, ItemCreate(bucket="bill", title="Rent", amount=1))


def ingest_file(session, item_id, path, mime):
    raw = path.read_bytes()  # copy-in: bytes are read once, the path is never stored
    return ingest_attachment(session, item_id, path.name, mime, raw, limit_bytes=LIMIT)


def test_attachments_survive_source_deletion_and_restart(session, item, tmp_path):
    files = {
        "receipt.pdf": (make_pdf(), "application/pdf"),
        "photo.png": (make_png(), "image/png"),
        "notes.txt": ("Paid via UPI ✓\n".encode() * 500, "text/plain"),
    }
    expected = {}
    for name, (data, mime) in files.items():
        p = tmp_path / name
        p.write_bytes(data)
        meta = ingest_file(session, item["id"], p, mime)
        expected[meta["id"]] = hashlib.sha256(data).hexdigest()
        p.unlink()  # the original is gone
    assert not any(tmp_path.iterdir())

    s2 = restart(session)
    try:
        for att_id, sha in expected.items():
            meta, data = read_attachment(s2, att_id)
            assert hashlib.sha256(data).hexdigest() == sha == meta["raw_sha256"]
        assert {a["file_name"] for a in list_attachments(s2, item["id"])} == set(files)
    finally:
        s2.close()


def test_compressible_shrinks_incompressible_does_not_bloat(session, item):
    text = b"The quick brown fox pays the rent on time. " * 2000
    meta = ingest_attachment(session, item["id"], "log.txt", "text/plain", text, limit_bytes=LIMIT)
    assert meta["compression"] == "zstd"
    assert meta["stored_size_bytes"] < len(text) * 0.98

    noise = os.urandom(1024 * 1024)
    meta = ingest_attachment(session, item["id"], "noise.bin", None, noise, limit_bytes=LIMIT)
    assert meta["compression"] == "none"
    assert meta["stored_size_bytes"] == meta["raw_size_bytes"] == len(noise)
    assert meta["mime_type"] == "application/octet-stream"
    assert read_attachment(session, meta["id"])[1] == noise

    png = make_png(256, 256)
    meta = ingest_attachment(session, item["id"], "x.png", "image/png", png, limit_bytes=LIMIT)
    assert meta["stored_size_bytes"] <= len(png)


def test_empty_file_roundtrip(session, item):
    meta = ingest_attachment(session, item["id"], "empty.txt", "text/plain", b"", limit_bytes=LIMIT)
    assert meta["compression"] == "none"
    assert read_attachment(session, meta["id"])[1] == b""


def test_deduplication(session, item):
    data = make_pdf()
    a = ingest_attachment(session, item["id"], "a.pdf", "application/pdf", data, limit_bytes=LIMIT)
    b = ingest_attachment(session, item["id"], "b.pdf", "application/pdf", data, limit_bytes=LIMIT)
    assert a["id"] != b["id"] and a["raw_sha256"] == b["raw_sha256"]
    assert session.conn.execute("SELECT count(*) FROM attachment_blobs").fetchone()[0] == 1


def test_size_limit(session, item):
    with pytest.raises(AttachmentTooLarge):
        ingest_attachment(
            session, item["id"], "big.bin", None, b"\0" * (LIMIT + 1), limit_bytes=LIMIT
        )
    assert session.conn.execute("SELECT count(*) FROM attachments").fetchone()[0] == 0


def test_corruption_is_detected(session, item):
    from app.errors import IntegrityFailure

    meta = ingest_attachment(
        session, item["id"], "r.txt", "text/plain", b"abc" * 1000, limit_bytes=LIMIT
    )
    session.conn.execute(
        "UPDATE attachment_blobs SET data = ? WHERE raw_sha256 = ?",
        (b"garbage", meta["raw_sha256"]),
    )
    with pytest.raises(IntegrityFailure):
        read_attachment(session, meta["id"])


def test_soft_delete_and_gc_window(session, item, clock):
    keep = ingest_attachment(
        session, item["id"], "keep.txt", "text/plain", b"keep", limit_bytes=LIMIT
    )
    old = ingest_attachment(session, item["id"], "old.txt", "text/plain", b"old", limit_bytes=LIMIT)
    shared = ingest_attachment(
        session, item["id"], "s1.txt", "text/plain", b"shared", limit_bytes=LIMIT
    )
    shared_twin = ingest_attachment(
        session, item["id"], "s2.txt", "text/plain", b"shared", limit_bytes=LIMIT
    )

    soft_delete_attachment(session, old["id"])
    soft_delete_attachment(session, shared["id"])
    with pytest.raises(NotFound):
        read_attachment(session, old["id"])
    assert get_attachment_meta(session, old["id"], include_deleted=True)["deleted_at"]

    assert collect_blobs(session) == 0  # tombstone is fresh: blob retained
    clock.advance(days=91)
    assert collect_blobs(session) == 1  # only 'old' blob; 'shared' still has a live reference
    assert read_attachment(session, keep["id"])[1] == b"keep"
    assert read_attachment(session, shared_twin["id"])[1] == b"shared"


def test_attach_to_missing_item(session):
    with pytest.raises(NotFound):
        ingest_attachment(session, "nope", "a.txt", "text/plain", b"x", limit_bytes=LIMIT)


@pytest.mark.parametrize(
    "name, expected",
    [
        ("../../etc/passwd", "passwd"),
        ("C:\\Users\\me\\bill.pdf", "bill.pdf"),
        ("", "attachment"),
        ("re\x00port.pdf", "report.pdf"),
        ("..", "attachment"),
    ],
)
def test_safe_file_name(name, expected):
    assert safe_file_name(name) == expected


def test_db_size(session):
    assert db_size_bytes(session.conn) > 0
