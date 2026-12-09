"""In-memory SQLite connections: the plaintext vault never touches disk."""

from __future__ import annotations

import sqlite3
from importlib import resources

SCHEMA_VERSION = 2


def _schema_v1() -> str:
    return resources.files("app.db").joinpath("schema.sql").read_text(encoding="utf-8")


def _v2_provider_config() -> str:
    # Non-secret, per-device BYOS settings (bucket, endpoint, folder, client_id). Secrets live
    # in the OS keyring. Local-only: stripped from every uploaded or exported snapshot.
    return """
    CREATE TABLE sync_provider_config (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        provider_id TEXT NOT NULL,
        config_json TEXT NOT NULL DEFAULT '{}',
        updated_at TEXT NOT NULL
    )
    """


# Index i holds the SQL that upgrades user_version i -> i + 1.
MIGRATIONS = [_schema_v1, _v2_provider_config]


class SchemaTooNew(RuntimeError):
    pass


def _configure(conn: sqlite3.Connection) -> None:
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = MEMORY")


def migrate(conn: sqlite3.Connection) -> None:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version > SCHEMA_VERSION:
        raise SchemaTooNew(
            f"vault schema v{version} is newer than this LifeVault (v{SCHEMA_VERSION}); upgrade"
        )
    for target in range(version, SCHEMA_VERSION):
        conn.executescript(
            "BEGIN;" + MIGRATIONS[target]() + f"; PRAGMA user_version = {target + 1}; COMMIT;"
        )


def open_memory_db(image: bytes | None = None) -> sqlite3.Connection:
    """Open a private in-memory DB, optionally loaded from a serialized image."""
    conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
    if image is not None:
        conn.deserialize(image)
    _configure(conn)
    migrate(conn)
    return conn


def vacuum(conn: sqlite3.Connection, schema: str = "main") -> None:
    """VACUUM and rebuild the external-content FTS index (rowids may be renumbered)."""
    conn.execute(f"VACUUM {schema}")
    conn.execute(f"INSERT INTO {schema}.items_fts(items_fts) VALUES ('rebuild')")


def db_size_bytes(conn: sqlite3.Connection) -> int:
    page_count = conn.execute("PRAGMA page_count").fetchone()[0]
    page_size = conn.execute("PRAGMA page_size").fetchone()[0]
    return int(page_count) * int(page_size)
