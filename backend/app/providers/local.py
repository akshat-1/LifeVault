"""Local/synced folder provider (Syncthing, Dropbox/iCloud/Drive desktop folders, tests)."""

from __future__ import annotations

import asyncio
import hashlib
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

import portalocker

from app.providers.base import (
    PreconditionFailedError,
    ProviderUnavailable,
    RemoteMeta,
    StorageProvider,
)
from app.util.atomic import atomic_write_bytes
from app.util.timeutil import to_iso

LOCK_NAME = ".lifevault.lock"


class LocalFolderProvider(StorageProvider):
    provider_id = "local_folder"

    def __init__(self, root: Path | str, *, lock_timeout: float = 10.0) -> None:
        self.root = Path(root).expanduser().resolve()
        self.lock_timeout = lock_timeout

    def _path(self, remote_path: str) -> Path:
        rel = PurePosixPath(remote_path.replace("\\", "/"))
        if rel.is_absolute() or ".." in rel.parts or not rel.parts:
            raise ValueError(f"invalid remote path {remote_path!r}")
        path = (self.root / Path(*rel.parts)).resolve()
        if not path.is_relative_to(self.root):
            raise ValueError(f"remote path escapes the sync folder: {remote_path!r}")
        return path

    def _check_root(self) -> None:
        if not self.root.is_dir():
            raise ProviderUnavailable(f"sync folder {self.root} is not available")

    @staticmethod
    def _etag(data: bytes) -> str:
        return hashlib.sha256(data).hexdigest()

    def _stat_sync(self, remote_path: str) -> RemoteMeta:
        self._check_root()
        path = self._path(remote_path)
        try:
            data = path.read_bytes()
            mtime = path.stat().st_mtime
        except FileNotFoundError:
            return RemoteMeta(exists=False)
        modified = to_iso(datetime.fromtimestamp(mtime, tz=UTC))
        return RemoteMeta(True, self._etag(data), len(data), modified)

    def _download_sync(self, remote_path: str) -> tuple[bytes, str]:
        self._check_root()
        try:
            data = self._path(remote_path).read_bytes()
        except FileNotFoundError as exc:
            raise FileNotFoundError(f"remote file {remote_path} does not exist") from exc
        return data, self._etag(data)

    def _upload_sync(self, remote_path: str, data: bytes, expected_etag: str | None) -> str:
        self._check_root()
        path = self._path(remote_path)
        with portalocker.Lock(
            str(self.root / LOCK_NAME), mode="a", timeout=self.lock_timeout, fail_when_locked=False
        ):
            try:
                current: str | None = self._etag(path.read_bytes())
            except FileNotFoundError:
                current = None
            if current != expected_etag:
                raise PreconditionFailedError(
                    f"remote {remote_path} changed (expected {expected_etag}, found {current})"
                )
            atomic_write_bytes(path, data)
        return self._etag(data)

    def _list_sync(self, prefix: str) -> list[str]:
        self._check_root()
        out = []
        for p in self.root.rglob("*"):
            if p.is_file() and p.name != LOCK_NAME and not p.name.startswith("."):
                rel = p.relative_to(self.root).as_posix()
                if rel.startswith(prefix):
                    out.append(rel)
        return sorted(out)

    def _delete_sync(self, remote_path: str) -> None:
        self._check_root()
        self._path(remote_path).unlink(missing_ok=True)

    async def stat(self, remote_path: str) -> RemoteMeta:
        return await asyncio.to_thread(self._stat_sync, remote_path)

    async def download(self, remote_path: str) -> tuple[bytes, str]:
        return await asyncio.to_thread(self._download_sync, remote_path)

    async def upload_conditional(
        self, remote_path: str, data: bytes, expected_etag: str | None
    ) -> str:
        return await asyncio.to_thread(self._upload_sync, remote_path, data, expected_etag)

    async def list(self, prefix: str) -> list[str]:
        return await asyncio.to_thread(self._list_sync, prefix)

    async def delete(self, remote_path: str) -> None:
        await asyncio.to_thread(self._delete_sync, remote_path)
