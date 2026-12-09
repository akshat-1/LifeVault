"""The minimal 5-method BYOS storage contract (PLAN.md §4A)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass(frozen=True)
class RemoteMeta:
    exists: bool
    etag: str | None = None
    size_bytes: int | None = None
    modified_at: str | None = None


class ProviderError(Exception):
    """Base class for storage provider failures."""


class PreconditionFailedError(ProviderError):
    """The remote changed since expected_etag (HTTP 412 equivalent)."""


class ProviderAuthError(ProviderError):
    """Credentials are missing, expired or rejected."""


class ProviderUnavailable(ProviderError):
    """Network or service outage: retry later (local writes stay queued)."""


class StorageProvider(ABC):
    provider_id: str

    @abstractmethod
    async def stat(self, remote_path: str) -> RemoteMeta:
        """Returns exists, etag, size_bytes, modified_at without downloading payload."""

    @abstractmethod
    async def download(self, remote_path: str) -> tuple[bytes, str]:
        """Returns (raw_bytes, etag)."""

    @abstractmethod
    async def upload_conditional(
        self, remote_path: str, data: bytes, expected_etag: str | None
    ) -> str:
        """Upload only if the remote ETag equals expected_etag (or, for None, the file does not
        exist). Raises PreconditionFailedError on mismatch. Returns the new etag."""

    @abstractmethod
    async def list(self, prefix: str) -> list[str]: ...

    @abstractmethod
    async def delete(self, remote_path: str) -> None: ...
