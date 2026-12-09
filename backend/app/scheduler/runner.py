"""Background checks while unlocked: digest refresh, idle auto-lock, optional notifications."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from typing import Any

from app.reports import digest
from app.scheduler.notify import notify
from app.vault.lifecycle import VaultManager

log = logging.getLogger(__name__)


class BackgroundRunner:
    def __init__(
        self,
        manager: VaultManager,
        *,
        idle_lock_seconds: float,
        monotonic: Callable[[], float],
        notifications: bool = False,
        interval: float = 60.0,
        notifier: Callable[[str, str], bool] = notify,
    ) -> None:
        self.manager = manager
        self.idle_lock_seconds = idle_lock_seconds
        self.monotonic = monotonic
        self.notifications = notifications
        self.interval = interval
        self.notifier = notifier
        self.last_activity = monotonic()
        self.cached_digest: dict[str, Any] | None = None
        self._notified: set[tuple[str, str]] = set()
        self._task: asyncio.Task[None] | None = None
        manager.on_lock.append(self._on_lock)

    def touch(self) -> None:
        self.last_activity = self.monotonic()

    def _on_lock(self) -> None:
        self.cached_digest = None

    def refresh_digest(self) -> dict[str, Any] | None:
        if self.manager.state != "unlocked":
            return None
        s = self.manager.session
        self.cached_digest = digest(s, s.clock.now())
        if self.notifications:
            self._notify(self.cached_digest, s.clock.now().date().isoformat())
        return self.cached_digest

    def _notify(self, d: dict[str, Any], day: str) -> None:
        for kind, items in (("Overdue", d["overdue_bills"]), ("Due soon", d["bills_due_soon"])):
            for item in items:
                key = (item["id"], day)
                if key not in self._notified:
                    self._notified.add(key)
                    self.notifier(f"LifeVault: {kind}", item["title"])

    def check_idle(self) -> bool:
        """Lock when idle too long. Returns True if it locked."""
        if self.manager.state != "unlocked" or self.idle_lock_seconds <= 0:
            return False
        if self.monotonic() - self.last_activity >= self.idle_lock_seconds:
            log.info("auto-locking after %.0f s idle", self.idle_lock_seconds)
            self.manager.lock()
            return True
        return False

    async def _run(self) -> None:
        while True:
            try:
                await asyncio.to_thread(self.check_idle)
                await asyncio.to_thread(self.refresh_digest)
            except Exception:
                log.exception("background check failed")
            await asyncio.sleep(min(self.interval, max(5.0, self.idle_lock_seconds / 4)))

    def start(self) -> None:
        self._task = asyncio.get_running_loop().create_task(self._run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
