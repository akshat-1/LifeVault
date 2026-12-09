"""Shareable snapshots: the vault image minus per-device local state."""

from __future__ import annotations

from app.db.connection import open_memory_db, vacuum

# Tables that describe *this device* and must never travel to other devices.
LOCAL_ONLY_TABLES = ("sync_state", "sync_provider_config")


def strip_local_state(image: bytes) -> bytes:
    conn = open_memory_db(image)
    try:
        for table in LOCAL_ONLY_TABLES:
            conn.execute(f"DELETE FROM {table}")
        vacuum(conn)
        return conn.serialize()
    finally:
        conn.close()
