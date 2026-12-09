"""Pydantic input models shared by repositories and the API."""

from __future__ import annotations

from typing import Literal
from urllib.parse import urlparse

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

Bucket = Literal["bill", "work", "plan", "win"]
Status = Literal["pending", "in_progress", "waiting", "done"]
Priority = Literal["low", "medium", "high"]
Direction = Literal["payable", "receivable"]
Recurrence = Literal["none", "weekly", "monthly", "quarterly", "yearly"]

_ALLOWED_LINK_SCHEMES = {"http", "https", "mailto"}


def normalize_tags(tags: list[str]) -> list[str]:
    out: list[str] = []
    for t in tags:
        tag = t.strip().lstrip("#").strip().lower()
        if tag and tag not in out:
            out.append(tag)
    return out


class Link(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str = Field(default="", max_length=200)
    url: str = Field(max_length=2000)

    @field_validator("url")
    @classmethod
    def _safe_scheme(cls, v: str) -> str:
        if urlparse(v).scheme.lower() not in _ALLOWED_LINK_SCHEMES:
            raise ValueError("link URL must use http, https or mailto")
        return v


class _ItemFields(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @field_validator("tags", check_fields=False)
    @classmethod
    def _tags(cls, v: list[str] | None) -> list[str] | None:
        return None if v is None else normalize_tags(v)

    @field_validator("currency", check_fields=False)
    @classmethod
    def _currency(cls, v: str | None) -> str | None:
        return None if v is None else v.upper()


class ItemCreate(_ItemFields):
    bucket: Bucket
    title: str = Field(min_length=1, max_length=500)
    notes: str = Field(default="", max_length=100_000)
    status: Status = "pending"
    priority: Priority = "medium"
    tags: list[str] = Field(default_factory=list, max_length=50)
    links: list[Link] = Field(default_factory=list, max_length=50)
    due_date: AwareDatetime | None = None
    completed_at: AwareDatetime | None = None
    amount: float | None = Field(default=None, ge=0)
    currency: str = Field(default="INR", pattern=r"^[A-Za-z]{3}$")
    direction: Direction | None = None
    counterparty: str | None = Field(default=None, max_length=200)
    recurrence: Recurrence = "none"


class ItemPatch(_ItemFields):
    """Partial update: only fields explicitly sent are applied (null clears nullable ones)."""

    bucket: Bucket | None = None
    title: str | None = Field(default=None, min_length=1, max_length=500)
    notes: str | None = Field(default=None, max_length=100_000)
    status: Status | None = None
    priority: Priority | None = None
    tags: list[str] | None = Field(default=None, max_length=50)
    links: list[Link] | None = Field(default=None, max_length=50)
    due_date: AwareDatetime | None = None
    completed_at: AwareDatetime | None = None
    amount: float | None = Field(default=None, ge=0)
    currency: str | None = Field(default=None, pattern=r"^[A-Za-z]{3}$")
    direction: Direction | None = None
    counterparty: str | None = Field(default=None, max_length=200)
    recurrence: Recurrence | None = None
