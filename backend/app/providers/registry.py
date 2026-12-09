"""Build a provider from its non-secret config plus keyring-held secrets."""

from __future__ import annotations

from typing import Any

import httpx

from app.providers.base import ProviderAuthError, StorageProvider
from app.providers.credentials import CredentialStore
from app.providers.gdrive import GoogleDriveProvider
from app.providers.local import LocalFolderProvider
from app.providers.oauth import ENDPOINTS, AuthedHttp, TokenSource
from app.providers.onedrive import OneDriveProvider
from app.providers.s3 import S3Provider

PROVIDER_IDS = ("local_folder", "s3", "gdrive", "onedrive")


def build_provider(
    provider_id: str,
    config: dict[str, Any],
    *,
    creds: CredentialStore,
    vault_id: str,
    http: httpx.AsyncClient | None = None,
) -> StorageProvider:
    if provider_id == "local_folder":
        return LocalFolderProvider(config["path"])
    if provider_id == "s3":
        secret = creds.get("s3", vault_id)
        if not secret:
            raise ProviderAuthError("S3 credentials are not in the OS keyring; reconnect")
        return S3Provider(
            bucket=config["bucket"],
            prefix=config.get("prefix", ""),
            region=config.get("region"),
            endpoint_url=config.get("endpoint_url"),
            access_key_id=secret["access_key_id"],
            secret_access_key=secret["secret_access_key"],
        )
    if provider_id in ("gdrive", "onedrive"):
        client = http or httpx.AsyncClient(timeout=httpx.Timeout(30.0, read=120.0))
        tokens = TokenSource(
            client, ENDPOINTS[provider_id], client_id=config["client_id"], creds=creds,
            vault_id=vault_id,
        )  # fmt: skip
        authed = AuthedHttp(client, tokens)
        return GoogleDriveProvider(authed) if provider_id == "gdrive" else OneDriveProvider(authed)
    raise ValueError(f"unknown provider {provider_id!r}")
