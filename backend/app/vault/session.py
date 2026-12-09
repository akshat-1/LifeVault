"""An unlocked vault: one in-memory SQLite connection plus clocks and commit hooks."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from zoneinfo import ZoneInfo

from app.db.connection import open_memory_db
from app.db.hlc import HLC
from app.util.timeutil import Clock, SystemClock, to_iso


class VaultSession:
    """Serializes all DB access behind a re-entrant lock (FastAPI runs sync routes in threads)."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        *,
        clock: Clock | None = None,
        tz: ZoneInfo | None = None,
    ) -> None:
        self.conn = conn
        self.clock: Clock = clock or SystemClock()
        self.tz = tz or ZoneInfo("UTC")
        self.lock = threading.RLock()
        # on_commit: user-data changes (drive sync). on_persist: any change, incl. local-only
        # bookkeeping such as sync_state (drives the encrypted mirror write-back).
        self.on_commit: list[Callable[[], None]] = []
        self.on_persist: list[Callable[[], None]] = []
        self.write_seq = 0  # bumps on user-data commits only
        self._tx_depth = 0
        row = conn.execute("SELECT vault_id, device_id FROM sync_state WHERE id = 1").fetchone()
        if row is None:
            raise RuntimeError("vault DB has no sync_state row")
        self.vault_id: str = row["vault_id"]
        self.device_id: str = row["device_id"]
        last = conn.execute("SELECT max(hlc_ts) FROM items").fetchone()[0]
        self.hlc = HLC(self.clock, last)

    # ---- construction -------------------------------------------------
    @classmethod
    def create_new(
        cls,
        vault_id: str,
        device_id: str,
        *,
        clock: Clock | None = None,
        tz: ZoneInfo | None = None,
    ) -> VaultSession:
        conn = open_memory_db()
        conn.execute(
            "INSERT INTO sync_state (id, vault_id, device_id) VALUES (1, ?, ?)",
            (vault_id, device_id),
        )
        return cls(conn, clock=clock, tz=tz)

    @classmethod
    def from_image(
        cls, image: bytes, *, clock: Clock | None = None, tz: ZoneInfo | None = None
    ) -> VaultSession:
        return cls(open_memory_db(image), clock=clock, tz=tz)

    # ---- access -------------------------------------------------------
    def now_iso(self) -> str:
        return to_iso(self.clock.now())

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        with self.lock:
            yield self.conn

    @contextmanager
    def tx(self, *, local_only: bool = False) -> Iterator[sqlite3.Connection]:
        """Write transaction (BEGIN IMMEDIATE). Nested calls join the outer transaction.

        ``local_only`` marks device bookkeeping (sync_state): it is persisted to the mirror
        but does not count as a data change, so it never schedules a sync by itself.
        """
        with self.lock:
            if self._tx_depth:
                self._tx_depth += 1
                try:
                    yield self.conn
                finally:
                    self._tx_depth -= 1
                return
            self.conn.execute("BEGIN IMMEDIATE")
            self._tx_depth = 1
            try:
                yield self.conn
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
            else:
                self.conn.execute("COMMIT")
                if not local_only:
                    self.write_seq += 1
            finally:
                self._tx_depth = 0
        for hook in list(self.on_persist):
            hook()
        if not local_only:
            for hook in list(self.on_commit):
                hook()

    def serialize(self) -> bytes:
        """Atomic, consistent snapshot of the whole DB (replaces VACUUM INTO)."""
        with self.lock:
            return self.conn.serialize()

    def close(self) -> None:
        with self.lock:
            self.conn.close()
