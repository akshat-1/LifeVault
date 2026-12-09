"""OS keyring credential storage. Secrets never touch SQLite, the vault file, or logs."""

from __future__ import annotations

import contextlib
import json
from typing import Any

import keyring
import keyring.backend
from keyring.errors import KeyringError, PasswordDeleteError

SERVICE = "lifevault"


class CredentialStoreUnavailable(RuntimeError):
    """No secure OS keyring is available (e.g. headless Linux without Secret Service)."""


def _is_insecure(kr: keyring.backend.KeyringBackend) -> bool:
    module = type(kr).__module__
    if module.startswith(("keyring.backends.fail", "keyring.backends.null")):
        return True
    backends = getattr(kr, "backends", None)  # ChainerBackend
    if backends is not None:
        return not any(not _is_insecure(b) for b in backends)
    try:
        return float(kr.priority) <= 0
    except Exception:
        return False


class CredentialStore:
    def __init__(self, service: str = SERVICE) -> None:
        self.service = service

    def ensure_available(self) -> None:
        kr = keyring.get_keyring()
        if _is_insecure(kr):
            raise CredentialStoreUnavailable(
                "No secure OS credential store found. Install/enable one (Windows Credential "
                "Manager, macOS Keychain, or a Secret Service such as GNOME Keyring/KWallet on "
                "Linux) to connect cloud storage. The local-folder provider works without one."
            )

    @staticmethod
    def username(provider_id: str, vault_id: str) -> str:
        return f"{provider_id}:{vault_id}"

    def get(self, provider_id: str, vault_id: str) -> dict[str, Any] | None:
        try:
            raw = keyring.get_password(self.service, self.username(provider_id, vault_id))
        except KeyringError as exc:
            raise CredentialStoreUnavailable(f"could not read from the OS keyring: {exc}") from exc
        return None if raw is None else dict(json.loads(raw))

    def set(self, provider_id: str, vault_id: str, secret: dict[str, Any]) -> None:
        self.ensure_available()
        try:
            keyring.set_password(
                self.service, self.username(provider_id, vault_id), json.dumps(secret)
            )
        except KeyringError as exc:
            raise CredentialStoreUnavailable(f"could not write to the OS keyring: {exc}") from exc

    def update(self, provider_id: str, vault_id: str, **changes: Any) -> None:
        current = self.get(provider_id, vault_id) or {}
        current.update(changes)
        self.set(provider_id, vault_id, current)

    def delete(self, provider_id: str, vault_id: str) -> None:
        with contextlib.suppress(PasswordDeleteError):
            keyring.delete_password(self.service, self.username(provider_id, vault_id))
