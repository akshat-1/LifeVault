"""Per-device, non-secret provider settings kept in the local-only sync_provider_config table."""

from __future__ import annotations

import json
from typing import Any

from app.vault.session import VaultSession

SECRET_KEYS = {"secret_access_key", "refresh_token", "access_token", "client_secret", "password"}


def save_provider_config(s: VaultSession, provider_id: str | None, config: dict[str, Any]) -> None:
    leaked = SECRET_KEYS & set(config)
    if leaked:
        raise ValueError(f"secrets must go to the keyring, not provider config: {sorted(leaked)}")
    with s.tx(local_only=True) as c:
        if provider_id is None:
            c.execute("DELETE FROM sync_provider_config")
            c.execute(
                "UPDATE sync_state SET provider_id = NULL, last_synced_etag = NULL WHERE id = 1"
            )
            return
        c.execute(
            "INSERT INTO sync_provider_config (id, provider_id, config_json, updated_at) "
            "VALUES (1, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET provider_id = excluded.provider_id,"
            " config_json = excluded.config_json, updated_at = excluded.updated_at",
            (provider_id, json.dumps(config, sort_keys=True), s.now_iso()),
        )
        # A new destination starts from scratch: the next sync stats it fresh.
        c.execute(
            "UPDATE sync_state SET provider_id = ?, last_synced_etag = NULL WHERE id = 1",
            (provider_id,),
        )


def load_provider_config(s: VaultSession) -> tuple[str, dict[str, Any]] | None:
    with s.read() as c:
        row = c.execute(
            "SELECT provider_id, config_json FROM sync_provider_config WHERE id = 1"
        ).fetchone()
    if row is None:
        return None
    return row["provider_id"], dict(json.loads(row["config_json"]))
