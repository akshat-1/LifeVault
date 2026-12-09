"""Local rollback ring: encrypted pre-merge copies of the mirror, newest N kept."""

from __future__ import annotations

import os
from pathlib import Path

from app.util.atomic import atomic_write_bytes
from app.util.timeutil import Clock, to_iso

RING_SIZE = 5
PREFIX = "pre_merge_"


def save_pre_merge(
    rollback_dir: Path, mirror_bytes: bytes, clock: Clock, keep: int = RING_SIZE
) -> Path:
    rollback_dir.mkdir(parents=True, exist_ok=True)
    stamp = to_iso(clock.now()).replace("-", "").replace(":", "").replace(".", "")
    path = rollback_dir / f"{PREFIX}{stamp}_{os.urandom(3).hex()}.pvault"
    atomic_write_bytes(path, mirror_bytes)
    snapshots = sorted(
        rollback_dir.glob(f"{PREFIX}*.pvault"), key=lambda p: (p.stat().st_mtime_ns, p.name)
    )
    for old in snapshots[:-keep]:
        old.unlink(missing_ok=True)
    return path


def list_snapshots(rollback_dir: Path) -> list[Path]:
    return sorted(rollback_dir.glob(f"{PREFIX}*.pvault"), key=lambda p: p.stat().st_mtime_ns)
