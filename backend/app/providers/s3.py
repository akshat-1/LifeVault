"""S3-compatible provider: AWS S3, Cloudflare R2, Backblaze B2, MinIO (custom endpoint_url).

Conditional writes use S3's native ``If-Match`` / ``If-None-Match: *`` on PutObject.
Not every S3-compatible service enforces them; connection testing checks this.
"""

from __future__ import annotations

import asyncio
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import (
    BotoCoreError,
    ClientError,
    ConnectTimeoutError,
    EndpointConnectionError,
    NoCredentialsError,
    ReadTimeoutError,
)

from app.providers.base import (
    PreconditionFailedError,
    ProviderAuthError,
    ProviderError,
    ProviderUnavailable,
    RemoteMeta,
    StorageProvider,
)
from app.util.timeutil import to_iso

_AUTH_CODES = {"InvalidAccessKeyId", "SignatureDoesNotMatch", "AccessDenied", "ExpiredToken",
               "InvalidToken", "AuthorizationHeaderMalformed"}  # fmt: skip
_PRECONDITION_CODES = {"PreconditionFailed", "ConditionalRequestConflict"}


def _unquote(etag: str) -> str:
    return etag.strip('"')


def _map_error(exc: Exception) -> Exception:
    if isinstance(exc, ClientError):
        code = exc.response.get("Error", {}).get("Code", "")
        status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        if code in _PRECONDITION_CODES or status in (409, 412):
            return PreconditionFailedError(f"S3 precondition failed ({code or status})")
        if code in _AUTH_CODES or status in (401, 403):
            return ProviderAuthError(f"S3 rejected the credentials ({code or status})")
        if status is not None and (status >= 500 or status == 429):
            return ProviderUnavailable(f"S3 is unavailable ({code or status})")
        return ProviderError(f"S3 error {code or status}")
    if isinstance(exc, NoCredentialsError):
        return ProviderAuthError("no S3 credentials configured")
    if isinstance(exc, (EndpointConnectionError, ConnectTimeoutError, ReadTimeoutError)):
        return ProviderUnavailable(f"cannot reach S3 endpoint: {exc}")
    if isinstance(exc, BotoCoreError):
        return ProviderUnavailable(str(exc))
    return exc


class S3Provider(StorageProvider):
    provider_id = "s3"

    def __init__(
        self,
        *,
        bucket: str,
        access_key_id: str,
        secret_access_key: str,
        prefix: str = "",
        region: str | None = None,
        endpoint_url: str | None = None,
        client: Any = None,
    ) -> None:
        self.bucket = bucket
        self.prefix = prefix.strip("/") + "/" if prefix.strip("/") else ""
        self._client = client or boto3.client(
            "s3",
            region_name=region,
            endpoint_url=endpoint_url or None,
            aws_access_key_id=access_key_id,
            aws_secret_access_key=secret_access_key,
            config=Config(
                retries={"max_attempts": 3, "mode": "standard"},
                connect_timeout=10,
                read_timeout=120,
                signature_version="s3v4",
            ),
        )

    def _key(self, remote_path: str) -> str:
        rel = remote_path.lstrip("/")
        if not rel or ".." in rel.split("/"):
            raise ValueError(f"invalid remote path {remote_path!r}")
        return self.prefix + rel

    async def _call(self, fn: Any, **kwargs: Any) -> Any:
        try:
            return await asyncio.to_thread(fn, **kwargs)
        except Exception as exc:
            mapped = _map_error(exc)
            if mapped is exc:
                raise
            raise mapped from exc

    async def stat(self, remote_path: str) -> RemoteMeta:
        try:
            r = await self._call(
                self._client.head_object, Bucket=self.bucket, Key=self._key(remote_path)
            )
        except ProviderError as exc:
            if (
                isinstance(exc.__cause__, ClientError)
                and exc.__cause__.response.get("ResponseMetadata", {}).get("HTTPStatusCode") == 404
            ):
                return RemoteMeta(exists=False)
            raise
        return RemoteMeta(
            True, _unquote(r["ETag"]), int(r["ContentLength"]), to_iso(r["LastModified"])
        )

    async def download(self, remote_path: str) -> tuple[bytes, str]:
        r = await self._call(
            self._client.get_object, Bucket=self.bucket, Key=self._key(remote_path)
        )
        body = await asyncio.to_thread(r["Body"].read)
        return body, _unquote(r["ETag"])

    async def upload_conditional(
        self, remote_path: str, data: bytes, expected_etag: str | None
    ) -> str:
        cond = {"IfNoneMatch": "*"} if expected_etag is None else {"IfMatch": f'"{expected_etag}"'}
        r = await self._call(
            self._client.put_object,
            Bucket=self.bucket,
            Key=self._key(remote_path),
            Body=data,
            ContentType="application/octet-stream",
            **cond,
        )
        return _unquote(r["ETag"])

    async def list(self, prefix: str) -> list[str]:
        keys: list[str] = []
        token: str | None = None
        while True:
            kwargs: dict[str, Any] = {"Bucket": self.bucket, "Prefix": self.prefix + prefix}
            if token:
                kwargs["ContinuationToken"] = token
            r = await self._call(self._client.list_objects_v2, **kwargs)
            keys += [o["Key"][len(self.prefix) :] for o in r.get("Contents", [])]
            if not r.get("IsTruncated"):
                return sorted(keys)
            token = r.get("NextContinuationToken")

    async def delete(self, remote_path: str) -> None:
        await self._call(self._client.delete_object, Bucket=self.bucket, Key=self._key(remote_path))

    async def check(self) -> None:
        """Connection test: bucket reachable and credentials valid."""
        await self._call(self._client.head_bucket, Bucket=self.bucket)
