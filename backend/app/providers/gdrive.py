"""Google Drive provider, scoped to the hidden appDataFolder (drive.appdata).

Drive has no compare-and-swap upload, so the conditional write is check-then-write against
headRevisionId (PLAN.md §4B.3): a narrow race remains between the check and the PATCH. The
engine's merge is idempotent, so a lost race costs at most one extra sync round.
Downloads fetch the exact head revision so (bytes, etag) always belong together.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any

from app.providers.base import (
    PreconditionFailedError,
    ProviderError,
    RemoteMeta,
    StorageProvider,
)
from app.providers.oauth import AuthedHttp

API = "https://www.googleapis.com/drive/v3"
UPLOAD = "https://www.googleapis.com/upload/drive/v3"
FIELDS = "id,name,md5Checksum,headRevisionId,size,modifiedTime"


def _check(r: Any, what: str) -> None:
    if r.status_code == 412:
        raise PreconditionFailedError(f"Drive precondition failed during {what}")
    if r.status_code >= 400:
        raise ProviderError(f"Drive {what} failed ({r.status_code})")


class GoogleDriveProvider(StorageProvider):
    provider_id = "gdrive"

    def __init__(self, http: AuthedHttp) -> None:
        self._http = http

    @staticmethod
    def _name(remote_path: str) -> str:
        name = remote_path.strip("/")
        if not name or "/" in name or "'" in name or "\\" in name:
            raise ValueError(f"invalid appDataFolder file name {remote_path!r}")
        return name

    async def _find(self, remote_path: str) -> dict[str, Any] | None:
        name = self._name(remote_path)
        r = await self._http.request(
            "GET",
            f"{API}/files",
            params={
                "spaces": "appDataFolder",
                "q": f"name = '{name}' and trashed = false",
                "fields": f"files({FIELDS})",
                "pageSize": "10",
            },
        )
        _check(r, "lookup")
        files = r.json().get("files", [])
        if len(files) > 1:  # never pick arbitrarily between duplicates
            raise ProviderError(f"found {len(files)} copies of {name} in Drive appDataFolder")
        return files[0] if files else None

    @staticmethod
    def _meta(f: dict[str, Any] | None) -> RemoteMeta:
        if f is None:
            return RemoteMeta(exists=False)
        return RemoteMeta(True, f["headRevisionId"], int(f.get("size", 0)), f.get("modifiedTime"))

    async def stat(self, remote_path: str) -> RemoteMeta:
        return self._meta(await self._find(remote_path))

    async def download(self, remote_path: str) -> tuple[bytes, str]:
        f = await self._find(remote_path)
        if f is None:
            raise FileNotFoundError(f"{remote_path} does not exist in Drive")
        rev = f["headRevisionId"]
        r = await self._http.request(
            "GET", f"{API}/files/{f['id']}/revisions/{rev}", params={"alt": "media"}
        )
        _check(r, "download")
        return r.content, rev

    async def upload_conditional(
        self, remote_path: str, data: bytes, expected_etag: str | None
    ) -> str:
        name = self._name(remote_path)
        current = await self._find(remote_path)
        if expected_etag is None:
            if current is not None:
                raise PreconditionFailedError(f"{name} already exists in Drive")
            boundary = f"lifevault-{uuid.uuid4().hex}"
            meta = json.dumps({"name": name, "parents": ["appDataFolder"]}).encode()
            body = (
                f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode()
                + meta
                + f"\r\n--{boundary}\r\nContent-Type: application/octet-stream\r\n\r\n".encode()
                + data
                + f"\r\n--{boundary}--\r\n".encode()
            )
            r = await self._http.request(
                "POST",
                f"{UPLOAD}/files",
                params={"uploadType": "multipart", "fields": FIELDS},
                content=body,
                headers={"Content-Type": f"multipart/related; boundary={boundary}"},
            )
        else:
            if current is None or current["headRevisionId"] != expected_etag:
                raise PreconditionFailedError(f"{name} changed in Drive since the last sync")
            r = await self._http.request(
                "PATCH",
                f"{UPLOAD}/files/{current['id']}",
                params={"uploadType": "media", "fields": FIELDS},
                content=data,
                headers={"Content-Type": "application/octet-stream"},
            )
        _check(r, "upload")
        result = r.json()
        if result.get("md5Checksum") != hashlib.md5(data, usedforsecurity=False).hexdigest():
            raise ProviderError("Drive stored different bytes than were uploaded")
        return str(result["headRevisionId"])

    async def list(self, prefix: str) -> list[str]:
        names: list[str] = []
        token: str | None = None
        while True:
            params = {"spaces": "appDataFolder", "fields": "nextPageToken,files(name)",
                      "q": "trashed = false", "pageSize": "100"}  # fmt: skip
            if token:
                params["pageToken"] = token
            r = await self._http.request("GET", f"{API}/files", params=params)
            _check(r, "list")
            body = r.json()
            names += [f["name"] for f in body.get("files", []) if f["name"].startswith(prefix)]
            token = body.get("nextPageToken")
            if not token:
                return sorted(names)

    async def delete(self, remote_path: str) -> None:
        f = await self._find(remote_path)
        if f is not None:
            r = await self._http.request("DELETE", f"{API}/files/{f['id']}")
            if r.status_code != 404:
                _check(r, "delete")
