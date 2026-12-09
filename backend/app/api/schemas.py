"""Request bodies for the HTTP API."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class CreateVaultIn(BaseModel):
    passphrase: str | None = Field(default=None, min_length=8, max_length=1024)


class UnlockIn(BaseModel):
    master_key: str | None = Field(default=None, max_length=200)
    passphrase: str | None = Field(default=None, max_length=1024)


class RotateIn(BaseModel):
    rekey_dek: bool = False
    passphrase: str | None = Field(default=None, min_length=8, max_length=1024)


class PassphraseIn(BaseModel):
    passphrase: str | None = Field(default=None, min_length=8, max_length=1024)


class ParseIn(BaseModel):
    text: str = Field(max_length=2000)


class PayIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    amount: float | None = Field(default=None, gt=0)
    method: str | None = Field(default=None, max_length=100)
    note: str = Field(default="", max_length=2000)
    paid_at: AwareDatetime | None = None


ProviderId = Literal["local_folder", "s3", "gdrive", "onedrive"]


class SyncConfigIn(BaseModel):
    provider_id: ProviderId | None
    config: dict[str, Any] = Field(default_factory=dict)
    secrets: dict[str, str] = Field(default_factory=dict)
    remote_path: str = Field(default="vault.pvault", max_length=200)


class OAuthStartIn(BaseModel):
    provider_id: Literal["gdrive", "onedrive"]
    client_id: str = Field(min_length=1, max_length=500)
    client_secret: str | None = Field(default=None, max_length=500)
