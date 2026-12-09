"""Safe garbage collection of unreferenced attachment blobs (PLAN.md §2C.6)."""

from __future__ import annotations

from datetime import timedelta

from app.util.timeutil import to_iso
from app.vault.session import VaultSession


def collect_blobs(s: VaultSession, *, retention_days: int = 90) -> int:
    """Prune blobs referenced by no live attachment and no tombstone newer than the window.

    Tombstones older than the window are purged with them (the attachments.raw_sha256 FK
    forbids leaving them behind). By then every device has had 90 days to sync the delete;
    the M3 merge must skip incoming tombstoned rows whose blob is absent on both sides.
    Returns the number of blobs removed. Run ``db.connection.vacuum`` afterwards to shrink.
    """
    cutoff = to_iso(s.clock.now() - timedelta(days=retention_days))
    with s.tx() as c:
        c.execute(
            "DELETE FROM attachments WHERE deleted_at IS NOT NULL AND deleted_at <= ?", (cutoff,)
        )
        cur = c.execute(
            "DELETE FROM attachment_blobs WHERE raw_sha256 NOT IN "
            "(SELECT raw_sha256 FROM attachments)"
        )
        return cur.rowcount
