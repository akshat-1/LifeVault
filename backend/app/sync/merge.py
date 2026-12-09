"""Deterministic row-level merge of a remote vault image into the local one (PLAN.md §4C.4).

Convergence: items use last-writer-wins on the total order (hlc_ts, device_id), including
tombstones; payments and blobs are set unions; attachments are a union where a tombstone
always wins (earliest deletion time kept). Each rule is commutative, associative and
idempotent, so any sync order converges to the same state.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.db.connection import SCHEMA_VERSION, SchemaTooNew
from app.db.repo_items import ITEM_COLUMNS
from app.vault.session import VaultSession

_BLOB_COLS = (
    "raw_sha256",
    "raw_size_bytes",
    "stored_size_bytes",
    "compression",
    "data",
    "created_at",
)
_PAY_COLS = ("id", "item_id", "amount", "currency", "paid_at", "method", "note", "device_id")
_ATT_COLS = (
    "id",
    "item_id",
    "file_name",
    "mime_type",
    "raw_sha256",
    "added_at",
    "deleted_at",
    "device_id",
)


@dataclass(frozen=True)
class MergeStats:
    items_changed: int
    payments_added: int
    blobs_added: int
    attachments_added: int
    attachment_tombstones: int
    remote_max_hlc: str | None

    @property
    def changed(self) -> bool:
        return any((self.items_changed, self.payments_added, self.blobs_added,
                    self.attachments_added, self.attachment_tombstones))  # fmt: skip


def _cols(cols: tuple[str, ...], prefix: str = "") -> str:
    return ", ".join(prefix + c for c in cols)


def merge_image(s: VaultSession, remote_image: bytes) -> MergeStats:
    with s.lock:
        c = s.conn
        c.execute("ATTACH DATABASE ':memory:' AS remote")
        try:
            c.deserialize(remote_image, name="remote")
            version = c.execute("PRAGMA remote.user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise SchemaTooNew(
                    f"the synced vault uses schema v{version}; upgrade LifeVault on this device"
                )
            with s.tx() as tx:

                def run(sql: str) -> int:
                    before = tx.total_changes
                    tx.execute(sql)
                    return tx.total_changes - before

                # Content-addressed union. The same file attached on two devices yields rows
                # that differ only in created_at: keep the earliest so both sides converge.
                blobs = run(
                    f"INSERT INTO main.attachment_blobs ({_cols(_BLOB_COLS)}) "
                    f"SELECT {_cols(_BLOB_COLS)} FROM remote.attachment_blobs WHERE true "
                    "ON CONFLICT(raw_sha256) DO UPDATE SET created_at = excluded.created_at "
                    "WHERE excluded.created_at < attachment_blobs.created_at"
                )
                updates = ", ".join(
                    f"{col} = excluded.{col}" for col in ITEM_COLUMNS if col != "id"
                )
                # FTS triggers fire per row (insert/update), keeping items_fts consistent.
                items = run(
                    f"INSERT INTO main.items ({_cols(ITEM_COLUMNS)}) "
                    f"SELECT {_cols(ITEM_COLUMNS)} FROM remote.items WHERE true "
                    f"ON CONFLICT(id) DO UPDATE SET {updates} "
                    "WHERE (excluded.hlc_ts, excluded.device_id) > (items.hlc_ts, items.device_id)"
                )
                payments = run(
                    f"INSERT OR IGNORE INTO main.payment_history ({_cols(_PAY_COLS)}) "
                    f"SELECT {_cols(_PAY_COLS)} FROM remote.payment_history"
                )
                # Skip rows whose blob exists on neither side (purged by 90-day GC).
                attachments = run(
                    f"INSERT OR IGNORE INTO main.attachments ({_cols(_ATT_COLS)}) "
                    f"SELECT {_cols(_ATT_COLS, 'r.')} FROM remote.attachments r "
                    "WHERE EXISTS (SELECT 1 FROM main.attachment_blobs b "
                    "              WHERE b.raw_sha256 = r.raw_sha256) "
                    "  AND EXISTS (SELECT 1 FROM main.items i WHERE i.id = r.item_id)"
                )
                tombstones = run(
                    "UPDATE main.attachments AS a SET deleted_at = r.deleted_at "
                    "FROM remote.attachments AS r "
                    "WHERE r.id = a.id AND r.deleted_at IS NOT NULL "
                    "  AND (a.deleted_at IS NULL OR r.deleted_at < a.deleted_at)"
                )
                remote_max = tx.execute("SELECT max(hlc_ts) FROM remote.items").fetchone()[0]
        finally:
            c.execute("DETACH DATABASE remote")
    s.hlc.observe(remote_max)
    return MergeStats(items, payments, blobs, attachments, tombstones, remote_max)
