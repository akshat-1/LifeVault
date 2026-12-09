"""Single-file auto-sync: stat -> pull/verify/merge -> snapshot -> conditional upload (§4C)."""

from __future__ import annotations

import asyncio
import contextlib
import enum
import logging
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from app.crypto import container
from app.db.snapshot import strip_local_state
from app.errors import AuthenticationFailed, ContainerFormatError, VaultLocked
from app.providers.base import (
    PreconditionFailedError,
    ProviderAuthError,
    ProviderError,
    StorageProvider,
)
from app.sync.merge import merge_image
from app.sync.rollback import save_pre_merge
from app.vault.lifecycle import VaultManager
from app.vault.session import VaultSession

log = logging.getLogger(__name__)
MAX_RETRIES = 3  # after the first attempt


class SyncStatus(enum.StrEnum):
    NOT_CONFIGURED = "not_configured"
    LOCKED = "locked"
    SYNCED = "synced"
    DIRTY = "dirty"
    SYNCING = "syncing"
    ENCRYPTING = "encrypting"
    OFFLINE_QUEUED = "offline_queued"
    CONFLICT_WARNING = "conflict_warning"
    ERROR = "error"


@dataclass
class SyncResult:
    status: SyncStatus
    pulled: bool = False
    pushed: bool = False
    attempts: int = 0
    rev: int | None = None
    message: str | None = None
    merged: dict[str, int] = field(default_factory=dict)


def _encrypt_snapshot(
    image: bytes, vault_id: str, rev: int, slots: list[dict[str, object]], dek: bytes
) -> bytes:
    """Strip device-local tables, compress and encrypt (runs in a worker thread)."""
    return container.build(
        vault_id=vault_id, rev=rev, key_slots=slots, dek=dek, sqlite_image=strip_local_state(image)
    )


class SyncEngine:
    def __init__(
        self,
        manager: VaultManager,
        provider: StorageProvider | None,
        *,
        remote_path: str = "vault.pvault",
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rng: random.Random | None = None,
    ) -> None:
        self.manager = manager
        self.provider = provider
        self.remote_path = remote_path
        self._sleep = sleep
        self._rng = rng or random.Random()
        self._lock = asyncio.Lock()
        self.status: SyncStatus = (
            SyncStatus.NOT_CONFIGURED if provider is None else SyncStatus.DIRTY
        )
        self.last_error: str | None = None
        self.on_dirty: list[Callable[[], None]] = []
        manager.on_unlock.append(self._attach)
        manager.on_lock.append(self._detach)
        if manager.state == "unlocked":
            self._attach(manager.session)

    # ---- dirty tracking ------------------------------------------------
    def _attach(self, session: VaultSession) -> None:
        session.on_commit.append(self._on_data_commit)

    def _detach(self) -> None:
        self.status = SyncStatus.LOCKED

    def _on_data_commit(self) -> None:
        try:
            s = self.manager.session
        except VaultLocked:
            return
        with s.lock:
            row = s.conn.execute("SELECT is_dirty FROM sync_state WHERE id = 1").fetchone()
            if row is not None and not row[0]:
                with s.tx(local_only=True) as c:
                    c.execute("UPDATE sync_state SET is_dirty = 1 WHERE id = 1")
        if self.status in (SyncStatus.SYNCED, SyncStatus.LOCKED):
            self.status = SyncStatus.DIRTY
        for hook in list(self.on_dirty):
            hook()

    def _state(self, s: VaultSession) -> dict[str, object]:
        with s.read() as c:
            row = c.execute(
                "SELECT vault_id, last_synced_etag, last_rev, is_dirty FROM sync_state WHERE id = 1"
            ).fetchone()
        return dict(row)

    def _record(self, s: VaultSession, *, etag: str, rev: int, clean_if_seq: int) -> None:
        with s.tx(local_only=True) as c:
            c.execute(
                "UPDATE sync_state SET last_synced_etag = ?, last_synced_at = ?, last_rev = ?, "
                "provider_id = ?, remote_path = ?, "
                "is_dirty = CASE WHEN ? THEN 0 ELSE is_dirty END WHERE id = 1",
                (etag, s.now_iso(), rev, self.provider.provider_id if self.provider else None,
                 self.remote_path, s.write_seq == clean_if_seq),
            )  # fmt: skip

    # ---- the loop ------------------------------------------------------
    async def sync_once(self) -> SyncResult:
        if self.provider is None:
            self.status = SyncStatus.NOT_CONFIGURED
            return SyncResult(self.status)
        async with self._lock:
            try:
                result = await self._sync_locked(self.provider)
            except VaultLocked:
                result = SyncResult(SyncStatus.LOCKED)
            except ProviderAuthError as exc:
                result = SyncResult(
                    SyncStatus.ERROR, message=f"storage credentials rejected: {exc}"
                )
            except (ProviderError, OSError) as exc:
                result = SyncResult(SyncStatus.OFFLINE_QUEUED, message=str(exc))
            except (AuthenticationFailed, ContainerFormatError) as exc:
                result = SyncResult(SyncStatus.ERROR, message=f"remote vault rejected: {exc}")
            self.status = result.status
            self.last_error = result.message
            if result.message:
                log.warning("sync: %s (%s)", result.status, result.message)
            return result

    async def _sync_locked(self, p: StorageProvider) -> SyncResult:
        m = self.manager
        pulled = False
        merged: dict[str, int] = {}
        for attempt in range(MAX_RETRIES + 1):
            s = m.session
            state = self._state(s)
            self.status = SyncStatus.SYNCING
            meta = await p.stat(self.remote_path)
            expected = meta.etag if meta.exists else None
            rev_base = int(state["last_rev"])  # type: ignore[call-overload]
            locally_dirty = bool(state["is_dirty"])

            if meta.exists and meta.etag != state["last_synced_etag"]:
                raw, etag = await p.download(self.remote_path)
                expected = etag
                header, _ = container.parse_header(raw)
                if header.vault_id != state["vault_id"]:
                    raise ContainerFormatError(
                        "the remote file belongs to a different vault; refusing to merge"
                    )
                image = await asyncio.to_thread(container.open_payload, raw, m.dek)
                await asyncio.to_thread(m.flush)  # mirror == current state before backing it up
                save_pre_merge(
                    m.settings.rollback_dir, m.settings.mirror_path.read_bytes(), m.clock
                )
                stats = await asyncio.to_thread(merge_image, s, image)
                pulled = True
                merged = {k: v for k, v in vars(stats).items() if isinstance(v, int)}
                rev_base = max(rev_base, header.rev)
                if not locally_dirty:
                    # Nothing local was pending, so local is now identical to remote.
                    self._record(s, etag=etag, rev=header.rev, clean_if_seq=s.write_seq)
                    await asyncio.to_thread(m.flush)
                    return SyncResult(SyncStatus.SYNCED, pulled=True, attempts=attempt + 1,
                                      rev=header.rev, merged=merged)  # fmt: skip
            elif meta.exists and not locally_dirty:
                return SyncResult(SyncStatus.SYNCED, attempts=attempt + 1, rev=rev_base)

            self.status = SyncStatus.ENCRYPTING
            seq = s.write_seq
            rev = rev_base + 1
            image = s.serialize()
            blob = await asyncio.to_thread(
                _encrypt_snapshot, image, s.vault_id, rev, m.key_slots, m.dek
            )
            self.status = SyncStatus.SYNCING
            try:
                new_etag = await p.upload_conditional(self.remote_path, blob, expected)
            except PreconditionFailedError:
                if attempt == MAX_RETRIES:
                    break
                await self._sleep(0.25 * (2**attempt) * self._rng.uniform(0.5, 1.5))
                continue
            self._record(s, etag=new_etag, rev=rev, clean_if_seq=seq)
            await asyncio.to_thread(m.flush)
            status = SyncStatus.SYNCED if s.write_seq == seq else SyncStatus.DIRTY
            return SyncResult(status, pulled=pulled, pushed=True, attempts=attempt + 1, rev=rev,
                              merged=merged)  # fmt: skip
        return SyncResult(
            SyncStatus.CONFLICT_WARNING,
            pulled=pulled,
            attempts=MAX_RETRIES + 1,
            message="the remote kept changing during sync; local changes are safe and queued",
            merged=merged,
        )


class SyncScheduler:
    """Debounces data commits into background syncs and polls for remote changes."""

    def __init__(self, engine: SyncEngine, *, debounce: float = 4.0, poll_interval: float = 60.0):
        self.engine = engine
        self.debounce = debounce
        self.poll_interval = poll_interval
        self._loop: asyncio.AbstractEventLoop | None = None
        self._kick: asyncio.Event | None = None
        self._task: asyncio.Task[None] | None = None
        engine.on_dirty.append(self.trigger)

    def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._kick = asyncio.Event()
        self._task = self._loop.create_task(self._run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    def trigger(self) -> None:
        """Thread-safe: may be called from FastAPI's worker threads."""
        loop, kick = self._loop, self._kick
        if loop is None or kick is None or loop.is_closed():
            return
        loop.call_soon_threadsafe(kick.set)

    async def _run(self) -> None:
        assert self._kick is not None
        while True:
            try:
                await asyncio.wait_for(self._kick.wait(), timeout=self.poll_interval)
            except TimeoutError:
                pass  # periodic poll for remote changes
            else:
                # Debounce: keep waiting while writes keep arriving.
                while True:
                    self._kick.clear()
                    try:
                        await asyncio.wait_for(self._kick.wait(), timeout=self.debounce)
                    except TimeoutError:
                        break
            self._kick.clear()
            if self.engine.manager.state == "unlocked":
                await self.engine.sync_once()
