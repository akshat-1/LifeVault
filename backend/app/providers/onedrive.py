"""Microsoft OneDrive provider via Microsoft Graph, scoped to the app folder (approot).

Uses native HTTP ``If-Match: <eTag>`` (and ``conflictBehavior=fail`` for first creation).
Files over 4 MiB go through a resumable upload session with the same precondition.
"""

from __future__ import annotations

import asyncio
from typing import Any
from urllib.parse import quote

from app.providers.base import (
    PreconditionFailedError,
    ProviderError,
    ProviderUnavailable,
    RemoteMeta,
    StorageProvider,
)
from app.providers.oauth import AuthedHttp

APPROOT = "https://graph.microsoft.com/v1.0/me/drive/special/approot"
SIMPLE_UPLOAD_MAX = 4 * 1024 * 1024
CHUNK = 32 * 320 * 1024  # 10 MiB: Graph requires multiples of 320 KiB


def _check(r: Any, what: str) -> None:
    if r.status_code == 412:
        raise PreconditionFailedError(f"OneDrive precondition failed during {what}")
    if r.status_code == 409:  # conflictBehavior=fail: the file appeared meanwhile
        raise PreconditionFailedError(f"OneDrive conflict during {what}")
    if r.status_code >= 400:
        raise ProviderError(f"OneDrive {what} failed ({r.status_code})")


class OneDriveProvider(StorageProvider):
    provider_id = "onedrive"

    def __init__(self, http: AuthedHttp) -> None:
        self._http = http

    @staticmethod
    def _item(remote_path: str) -> str:
        rel = remote_path.strip("/")
        if not rel or ".." in rel.split("/"):
            raise ValueError(f"invalid remote path {remote_path!r}")
        return f"{APPROOT}:/{quote(rel)}:"

    async def stat(self, remote_path: str) -> RemoteMeta:
        r = await self._http.request("GET", self._item(remote_path))
        if r.status_code == 404:
            return RemoteMeta(exists=False)
        _check(r, "stat")
        body = r.json()
        return RemoteMeta(
            True, body["eTag"], int(body.get("size", 0)), body.get("lastModifiedDateTime")
        )

    async def download(self, remote_path: str) -> tuple[bytes, str]:
        # stat -> content -> stat: retry until both stats agree so bytes and eTag match.
        for _ in range(3):
            before = await self.stat(remote_path)
            if not before.exists:
                raise FileNotFoundError(f"{remote_path} does not exist in OneDrive")
            r = await self._http.request(
                "GET", f"{self._item(remote_path)}/content", follow_redirects=True
            )
            _check(r, "download")
            after = await self.stat(remote_path)
            if after.etag == before.etag:
                return r.content, str(before.etag)
            await asyncio.sleep(0.2)
        raise ProviderUnavailable("the OneDrive file kept changing during download")

    async def upload_conditional(
        self, remote_path: str, data: bytes, expected_etag: str | None
    ) -> str:
        if len(data) > SIMPLE_UPLOAD_MAX:
            return await self._upload_session(remote_path, data, expected_etag)
        headers = {"Content-Type": "application/octet-stream"}
        params = {}
        if expected_etag is None:
            params["@microsoft.graph.conflictBehavior"] = "fail"
        else:
            headers["If-Match"] = expected_etag
        r = await self._http.request(
            "PUT",
            f"{self._item(remote_path)}/content",
            params=params,
            content=data,
            headers=headers,
        )
        _check(r, "upload")
        return str(r.json()["eTag"])

    async def _upload_session(
        self, remote_path: str, data: bytes, expected_etag: str | None
    ) -> str:
        behavior = "fail" if expected_etag is None else "replace"
        headers = {"If-Match": expected_etag} if expected_etag else {}
        r = await self._http.request(
            "POST",
            f"{self._item(remote_path)}/createUploadSession",
            json={"item": {"@microsoft.graph.conflictBehavior": behavior}},
            headers=headers,
        )
        _check(r, "upload session")
        upload_url = r.json()["uploadUrl"]
        total = len(data)
        final: Any = None
        for start in range(0, total, CHUNK):
            chunk = data[start : start + CHUNK]
            end = start + len(chunk) - 1
            # The upload URL is pre-authorised: sending a bearer token to it is an error.
            try:
                final = await self._http.http.put(
                    upload_url,
                    content=chunk,
                    headers={"Content-Range": f"bytes {start}-{end}/{total}",
                             "Content-Length": str(len(chunk))},
                )  # fmt: skip
            except Exception as exc:
                raise ProviderUnavailable(f"upload interrupted: {exc}") from exc
            _check(final, "chunk upload")
        assert final is not None
        return str(final.json()["eTag"])

    async def list(self, prefix: str) -> list[str]:
        names: list[str] = []
        url: str | None = f"{APPROOT}/children?$select=name"
        while url:
            r = await self._http.request("GET", url)
            _check(r, "list")
            body = r.json()
            names += [i["name"] for i in body.get("value", []) if i["name"].startswith(prefix)]
            url = body.get("@odata.nextLink")
        return sorted(names)

    async def delete(self, remote_path: str) -> None:
        r = await self._http.request("DELETE", self._item(remote_path))
        if r.status_code not in (204, 404):
            _check(r, "delete")
