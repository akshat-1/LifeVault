"""Digest and Markdown export routes."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import PlainTextResponse

from app.api.deps import get_state, require_unlocked
from app.reports import STYLES, digest, markdown_report
from app.vault.session import VaultSession

router = APIRouter(prefix="/api", tags=["reports"])


@router.get("/digest")
def get_digest(request: Request, s: VaultSession = Depends(require_unlocked)) -> dict[str, Any]:
    d = digest(s, s.clock.now())
    get_state(request).runner.cached_digest = d
    return d


@router.get("/export/markdown", response_class=PlainTextResponse)
def export_markdown(
    s: VaultSession = Depends(require_unlocked),
    start: datetime | None = Query(default=None, alias="from"),
    end: datetime | None = Query(default=None, alias="to"),
    style: str = Query(default="weekly", pattern="^(" + "|".join(STYLES) + ")$"),
) -> PlainTextResponse:
    now = s.clock.now()
    end = end or now
    start = start or end - timedelta(days=1 if style == "standup" else 7)
    start = start if start.tzinfo else start.replace(tzinfo=s.tz)
    end = end if end.tzinfo else end.replace(tzinfo=s.tz)
    return PlainTextResponse(
        markdown_report(s, start, end, style), media_type="text/markdown; charset=utf-8"
    )
