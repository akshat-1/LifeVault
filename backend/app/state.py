"""Process-wide application state wiring the vault, sync, OAuth and background tasks."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

import httpx

from app.config import Settings
from app.providers.base import ProviderError
from app.providers.config_store import load_provider_config
from app.providers.credentials import CredentialStore, CredentialStoreUnavailable
from app.providers.oauth import OAuthFlows
from app.providers.registry import build_provider
from app.scheduler.runner import BackgroundRunner
from app.sync.engine import SyncEngine, SyncScheduler, SyncStatus
from app.util.timeutil import Clock
from app.vault.lifecycle import VaultManager
from app.vault.session import VaultSession

log = logging.getLogger(__name__)


class UnlockLimiter:
    """Exponential delay after repeated failed unlock attempts (in memory)."""

    FREE_ATTEMPTS = 3
    MAX_DELAY = 300.0

    def __init__(self, monotonic: Callable[[], float]) -> None:
        self.monotonic = monotonic
        self.failures = 0
        self.locked_until = 0.0

    def retry_after(self) -> float:
        return max(0.0, self.locked_until - self.monotonic())

    def failed(self) -> None:
        self.failures += 1
        if self.failures >= self.FREE_ATTEMPTS:
            delay = min(self.MAX_DELAY, 2.0 ** (self.failures - self.FREE_ATTEMPTS + 1))
            self.locked_until = self.monotonic() + delay

    def succeeded(self) -> None:
        self.failures, self.locked_until = 0, 0.0


class AppState:
    def __init__(
        self,
        settings: Settings,
        *,
        clock: Clock | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        creds: CredentialStore | None = None,
    ) -> None:
        self.settings = settings
        self.manager = VaultManager(settings, clock=clock)
        self.creds = creds or CredentialStore()
        self.oauth = OAuthFlows()
        self.http: httpx.AsyncClient | None = None
        self.engine = SyncEngine(self.manager, None)
        self.scheduler = SyncScheduler(
            self.engine, debounce=settings.sync_debounce_s, poll_interval=settings.sync_poll_s
        )
        self.runner = BackgroundRunner(
            self.manager,
            idle_lock_seconds=settings.idle_lock_minutes * 60,
            monotonic=monotonic,
            notifications=settings.desktop_notifications,
        )
        self.limiter = UnlockLimiter(monotonic)
        self.manager.on_unlock.append(self._on_unlock)
        self.manager.on_lock.append(self._on_lock)

    def _on_unlock(self, session: VaultSession) -> None:
        self.runner.touch()
        self.load_provider(session)
        self.scheduler.trigger()  # pull anything that changed while we were locked

    def _on_lock(self) -> None:
        self.engine.provider = None

    def load_provider(self, session: VaultSession) -> None:
        cfg = load_provider_config(session)
        if cfg is None:
            self.engine.provider = None
            self.engine.status = SyncStatus.NOT_CONFIGURED
            return
        provider_id, config = cfg
        with session.read() as c:
            row = c.execute("SELECT remote_path FROM sync_state WHERE id = 1").fetchone()
        self.engine.remote_path = row["remote_path"] or "vault.pvault"
        try:
            self.engine.provider = build_provider(
                provider_id, config, creds=self.creds, vault_id=session.vault_id, http=self.http
            )
            self.engine.status = SyncStatus.DIRTY
        except (ProviderError, CredentialStoreUnavailable, KeyError, ValueError) as exc:
            log.warning("sync provider unavailable: %s", exc)
            self.engine.provider = None
            self.engine.status = SyncStatus.ERROR
            self.engine.last_error = str(exc)
