"""OAuth 2.0 Authorization Code + PKCE for desktop apps (loopback redirect).

Refresh tokens live only in the OS keyring; access tokens only in memory.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

import httpx

from app.providers.base import ProviderAuthError, ProviderUnavailable
from app.providers.credentials import CredentialStore


@dataclass(frozen=True)
class OAuthEndpoints:
    provider_id: str
    auth_url: str
    token_url: str
    scopes: tuple[str, ...]
    extra_auth_params: tuple[tuple[str, str], ...] = ()


GOOGLE = OAuthEndpoints(
    provider_id="gdrive",
    auth_url="https://accounts.google.com/o/oauth2/v2/auth",
    token_url="https://oauth2.googleapis.com/token",
    scopes=("https://www.googleapis.com/auth/drive.appdata",),
    extra_auth_params=(("access_type", "offline"), ("prompt", "consent")),
)
MICROSOFT = OAuthEndpoints(
    provider_id="onedrive",
    auth_url="https://login.microsoftonline.com/common/oauth2/v2.0/authorize",
    token_url="https://login.microsoftonline.com/common/oauth2/v2.0/token",
    scopes=("Files.ReadWrite.AppFolder", "offline_access"),
)
ENDPOINTS = {e.provider_id: e for e in (GOOGLE, MICROSOFT)}


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def pkce_pair() -> tuple[str, str]:
    verifier = b64url(secrets.token_bytes(48))  # 64 chars, within RFC 7636's 43..128
    challenge = b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    return verifier, challenge


@dataclass
class PendingAuth:
    endpoints: OAuthEndpoints
    client_id: str
    client_secret: str | None
    redirect_uri: str
    verifier: str
    vault_id: str
    created: float = field(default_factory=time.monotonic)


class OAuthFlows:
    """In-memory store of pending authorizations keyed by the anti-CSRF `state`."""

    TTL = 600.0

    def __init__(self) -> None:
        self._pending: dict[str, PendingAuth] = {}
        self._lock = threading.Lock()

    def start(
        self,
        endpoints: OAuthEndpoints,
        *,
        client_id: str,
        client_secret: str | None,
        redirect_uri: str,
        vault_id: str,
    ) -> str:
        verifier, challenge = pkce_pair()
        state = secrets.token_urlsafe(24)
        with self._lock:
            now = time.monotonic()
            self._pending = {k: v for k, v in self._pending.items() if now - v.created < self.TTL}
            self._pending[state] = PendingAuth(
                endpoints, client_id, client_secret, redirect_uri, verifier, vault_id
            )
        params = {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "scope": " ".join(endpoints.scopes),
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            **dict(endpoints.extra_auth_params),
        }
        return f"{endpoints.auth_url}?{urlencode(params)}"

    def take(self, state: str) -> PendingAuth:
        with self._lock:
            pending = self._pending.pop(state, None)
        if pending is None or time.monotonic() - pending.created > self.TTL:
            raise ProviderAuthError("unknown or expired authorization request; start again")
        return pending


async def _token_request(http: httpx.AsyncClient, url: str, data: dict[str, str]) -> dict[str, Any]:
    try:
        r = await http.post(url, data=data, headers={"Accept": "application/json"})
    except httpx.TransportError as exc:
        raise ProviderUnavailable(f"cannot reach the sign-in service: {exc}") from exc
    if r.status_code >= 500:
        raise ProviderUnavailable(f"sign-in service error {r.status_code}")
    body: dict[str, Any] = r.json() if r.content else {}
    if r.status_code != 200 or "access_token" not in body:
        raise ProviderAuthError(f"token request rejected: {body.get('error', r.status_code)}")
    return body


async def exchange_code(
    http: httpx.AsyncClient, pending: PendingAuth, code: str, creds: CredentialStore
) -> None:
    """Swap the authorization code for tokens; persist only the refresh token (keyring)."""
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": pending.redirect_uri,
        "client_id": pending.client_id,
        "code_verifier": pending.verifier,
    }
    if pending.client_secret:
        data["client_secret"] = pending.client_secret
    body = await _token_request(http, pending.endpoints.token_url, data)
    refresh = body.get("refresh_token")
    if not refresh:
        raise ProviderAuthError("the sign-in did not grant offline access (no refresh token)")
    secret = {"refresh_token": refresh}
    if pending.client_secret:
        secret["client_secret"] = pending.client_secret
    creds.set(pending.endpoints.provider_id, pending.vault_id, secret)


class TokenSource:
    """Hands out access tokens, refreshing via the keyring-held refresh token."""

    def __init__(
        self,
        http: httpx.AsyncClient,
        endpoints: OAuthEndpoints,
        *,
        client_id: str,
        creds: CredentialStore,
        vault_id: str,
    ) -> None:
        self._http = http
        self._endpoints = endpoints
        self._client_id = client_id
        self._creds = creds
        self._vault_id = vault_id
        self._access: str | None = None
        self._expires = 0.0

    async def token(self, *, force_refresh: bool = False) -> str:
        if not force_refresh and self._access and time.monotonic() < self._expires - 60:
            return self._access
        secret = self._creds.get(self._endpoints.provider_id, self._vault_id)
        if not secret or "refresh_token" not in secret:
            raise ProviderAuthError("not signed in to this storage provider")
        data = {
            "grant_type": "refresh_token",
            "refresh_token": secret["refresh_token"],
            "client_id": self._client_id,
            "scope": " ".join(self._endpoints.scopes),
        }
        if secret.get("client_secret"):
            data["client_secret"] = secret["client_secret"]
        body = await _token_request(self._http, self._endpoints.token_url, data)
        if body.get("refresh_token") and body["refresh_token"] != secret["refresh_token"]:
            self._creds.update(
                self._endpoints.provider_id, self._vault_id, refresh_token=body["refresh_token"]
            )  # rotated refresh token (Microsoft does this)
        self._access = str(body["access_token"])
        self._expires = time.monotonic() + float(body.get("expires_in", 3600))
        return self._access

    def invalidate(self) -> None:
        self._access = None


class AuthedHttp:
    """httpx wrapper: bearer auth, one refresh-and-retry on 401, uniform error mapping."""

    def __init__(self, http: httpx.AsyncClient, tokens: TokenSource) -> None:
        self.http = http
        self.tokens = tokens

    async def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        headers = dict(kwargs.pop("headers", {}) or {})
        for attempt in range(2):
            headers["Authorization"] = (
                f"Bearer {await self.tokens.token(force_refresh=attempt > 0)}"
            )
            try:
                r = await self.http.request(method, url, headers=headers, **kwargs)
            except httpx.TransportError as exc:
                raise ProviderUnavailable(f"network error: {exc}") from exc
            if r.status_code == 401 and attempt == 0:
                self.tokens.invalidate()
                continue
            break
        if r.status_code in (401, 403):
            raise ProviderAuthError(f"storage provider refused access ({r.status_code})")
        if r.status_code == 429 or r.status_code >= 500:
            raise ProviderUnavailable(f"storage provider unavailable ({r.status_code})")
        return r
