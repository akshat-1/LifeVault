"""Items, payments, attachments and quick-capture parsing (all require an unlocked vault)."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote, unquote

from fastapi import APIRouter, Body, Depends, Header, Query, Request, Response
from fastapi.concurrency import run_in_threadpool

from app.api.deps import get_state, read_body_limited, require_unlocked
from app.api.schemas import ParseIn, PayIn
from app.db.repo_attachments import (
    ingest_attachment,
    list_attachments,
    read_attachment,
    soft_delete_attachment,
)
from app.db.repo_items import (
    create_item,
    get_item,
    list_items,
    patch_item,
    restore_item,
    soft_delete_item,
)
from app.db.repo_payments import list_payments, monthly_totals, pay_item
from app.models import ItemCreate, ItemPatch
from app.parser.parse import parse
from app.vault.session import VaultSession

router = APIRouter(prefix="/api", tags=["data"])
PARSED_FIELDS = ("bucket", "title", "status", "tags", "amount", "currency", "direction",
                 "counterparty", "due_date", "recurrence", "completed_at")  # fmt: skip
Session = Depends(require_unlocked)

INLINE_TYPES = {"application/pdf", "text/plain", "image/png", "image/jpeg", "image/gif",
                "image/webp", "image/avif"}  # fmt: skip


@router.post("/parse")
def parse_text(body: ParseIn, s: VaultSession = Session) -> dict[str, Any]:
    return parse(body.text, s.clock.now(), s.tz).to_dict()


@router.get("/items")
def get_items(
    s: VaultSession = Session,
    bucket: str | None = None,
    status: str | None = None,
    tag: str | None = None,
    due_from: str | None = None,
    due_to: str | None = None,
    q: str | None = Query(default=None, max_length=500),
    include_deleted: bool = False,
    limit: int = Query(default=200, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
) -> list[dict[str, Any]]:
    return list_items(s, bucket=bucket, status=status, tag=tag, due_from=due_from, due_to=due_to,
                      q=q, include_deleted=include_deleted, limit=limit, offset=offset)  # fmt: skip


@router.post("/items", status_code=201)
def post_item(body: dict[str, Any] = Body(...), s: VaultSession = Session) -> dict[str, Any]:
    """Create from explicit fields, or from {"text": "..."} quick capture (+ optional overrides)."""
    text = body.pop("text", None)
    if text is not None:
        parsed = parse(str(text), s.clock.now(), s.tz)
        fields = {k: getattr(parsed, k) for k in PARSED_FIELDS}
        fields.update(body)
        body = fields
    return create_item(s, ItemCreate.model_validate(body))


@router.get("/items/{item_id}")
def get_one(item_id: str, s: VaultSession = Session) -> dict[str, Any]:
    item = get_item(s, item_id, include_deleted=True)
    item["attachments"] = list_attachments(s, item_id)
    item["payments"] = list_payments(s, item_id=item_id)
    return item


@router.patch("/items/{item_id}")
def patch_one(item_id: str, body: ItemPatch, s: VaultSession = Session) -> dict[str, Any]:
    return patch_item(s, item_id, body)


@router.delete("/items/{item_id}")
def delete_one(item_id: str, s: VaultSession = Session) -> dict[str, Any]:
    return soft_delete_item(s, item_id)


@router.post("/items/{item_id}/restore")
def restore_one(item_id: str, s: VaultSession = Session) -> dict[str, Any]:
    return restore_item(s, item_id)


@router.post("/items/{item_id}/pay")
def pay(item_id: str, body: PayIn, request: Request, s: VaultSession = Session) -> dict[str, Any]:
    result = pay_item(s, item_id, amount=body.amount, method=body.method, note=body.note,
                      paid_at=body.paid_at)  # fmt: skip
    get_state(request).manager.flush()  # money movements are written through immediately
    return result


@router.get("/payments")
def payments(
    s: VaultSession = Session,
    item_id: str | None = None,
    paid_from: str | None = Query(default=None, alias="from"),
    paid_to: str | None = Query(default=None, alias="to"),
) -> dict[str, Any]:
    return {
        "payments": list_payments(s, item_id=item_id, paid_from=paid_from, paid_to=paid_to),
        "monthly_totals": monthly_totals(s),
    }


@router.get("/items/{item_id}/attachments")
def item_attachments(item_id: str, s: VaultSession = Session) -> list[dict[str, Any]]:
    get_item(s, item_id)
    return list_attachments(s, item_id)


@router.post("/items/{item_id}/attachments", status_code=201)
async def upload(
    item_id: str,
    request: Request,
    file_name: str = Header(alias="X-File-Name", max_length=1024),
    content_type: str = Header(default="application/octet-stream", alias="Content-Type"),
) -> dict[str, Any]:
    s = require_unlocked(request)
    limit = get_state(request).settings.attachment_limit_bytes
    raw = await read_body_limited(request, limit, "attachment")
    mime = content_type.split(";")[0].strip() or "application/octet-stream"
    return await run_in_threadpool(
        ingest_attachment, s, item_id, unquote(file_name), mime, raw, limit_bytes=limit
    )


@router.get("/attachments/{att_id}")
def download(att_id: str, download: bool = False, s: VaultSession = Session) -> Response:
    meta, data = read_attachment(s, att_id)  # SHA-256 verified before a byte is sent
    mime = meta["mime_type"]
    disposition = "inline" if mime in INLINE_TYPES and not download else "attachment"
    ascii_name = meta["file_name"].encode("ascii", "replace").decode().replace('"', "")
    return Response(
        data,
        media_type=mime,
        headers={
            "Content-Disposition": f'{disposition}; filename="{ascii_name}"; '
            f"filename*=UTF-8''{quote(meta['file_name'])}",
            "Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'",
            "X-LifeVault-SHA256": meta["raw_sha256"],
        },
    )


@router.delete("/attachments/{att_id}", status_code=204)
def delete_attachment(att_id: str, s: VaultSession = Session) -> Response:
    soft_delete_attachment(s, att_id)
    return Response(status_code=204)
