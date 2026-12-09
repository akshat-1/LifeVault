"""Items repository: CRUD, filtering, FTS5 search and soft deletes."""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from datetime import datetime
from typing import Any

from app.errors import NotFound
from app.models import ItemCreate, ItemPatch
from app.util.timeutil import to_iso
from app.vault.session import VaultSession

ITEM_COLUMNS = (
    "id", "bucket", "title", "notes", "status", "priority", "tags", "links",
    "due_date", "completed_at", "created_at", "updated_at", "deleted_at",
    "amount", "currency", "direction", "counterparty", "recurrence",
    "device_id", "hlc_ts",
)  # fmt: skip
_SELECT = "SELECT " + ", ".join(f"i.{c}" for c in ITEM_COLUMNS) + " FROM items i"
_USER_FIELDS = tuple(ItemCreate.model_fields)


def row_to_item(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item["tags"] = json.loads(item["tags"])
    item["links"] = json.loads(item["links"])
    return item


def _to_db(fields: dict[str, Any]) -> dict[str, Any]:
    out = dict(fields)
    for key in ("due_date", "completed_at"):
        if isinstance(out.get(key), datetime):
            out[key] = to_iso(out[key])
    out["tags"] = json.dumps(out.get("tags") or [], ensure_ascii=False)
    out["links"] = json.dumps([dict(link) for link in (out.get("links") or [])], ensure_ascii=False)
    return out


def _apply_rules(fields: dict[str, Any], now: str) -> dict[str, Any]:
    if fields["bucket"] == "bill" and fields.get("direction") is None:
        fields["direction"] = "payable"
    if fields["status"] == "done":
        fields["completed_at"] = fields.get("completed_at") or now
    else:
        fields["completed_at"] = None
    return fields


def create_item(s: VaultSession, data: ItemCreate) -> dict[str, Any]:
    now = s.now_iso()
    fields = _apply_rules(_to_db(data.model_dump()), now)
    fields.update(
        id=str(uuid.uuid4()), created_at=now, updated_at=now, deleted_at=None,
        device_id=s.device_id, hlc_ts=s.hlc.now(),
    )  # fmt: skip
    with s.tx() as c:
        c.execute(
            f"INSERT INTO items ({', '.join(ITEM_COLUMNS)}) "
            f"VALUES ({', '.join(':' + col for col in ITEM_COLUMNS)})",
            fields,
        )
    return get_item(s, fields["id"])


def get_item(s: VaultSession, item_id: str, *, include_deleted: bool = False) -> dict[str, Any]:
    with s.read() as c:
        row = c.execute(_SELECT + " WHERE i.id = ?", (item_id,)).fetchone()
    if row is None or (row["deleted_at"] is not None and not include_deleted):
        raise NotFound(f"item {item_id} not found")
    return row_to_item(row)


def touch_fields(s: VaultSession) -> dict[str, str]:
    """Sync metadata every item mutation must bump."""
    return {"updated_at": s.now_iso(), "hlc_ts": s.hlc.now(), "device_id": s.device_id}


def _update(c: sqlite3.Connection, item_id: str, fields: dict[str, Any]) -> None:
    assignments = ", ".join(f"{k} = :{k}" for k in fields)
    c.execute(f"UPDATE items SET {assignments} WHERE id = :_id", {**fields, "_id": item_id})


def patch_item(s: VaultSession, item_id: str, patch: ItemPatch) -> dict[str, Any]:
    changes = patch.model_dump(exclude_unset=True)
    with s.tx() as c:
        current = get_item(s, item_id)
        merged = {k: current[k] for k in _USER_FIELDS}
        merged.update(changes)
        if "status" in changes and changes["status"] != "done" and "completed_at" not in changes:
            merged["completed_at"] = None
        validated = ItemCreate.model_validate(merged)  # re-check full-row invariants
        fields = _apply_rules(_to_db(validated.model_dump()), s.now_iso())
        fields.update(touch_fields(s))
        _update(c, item_id, fields)
    return get_item(s, item_id)


def soft_delete_item(s: VaultSession, item_id: str) -> dict[str, Any]:
    with s.tx() as c:
        get_item(s, item_id)
        meta = touch_fields(s)
        _update(c, item_id, {**meta, "deleted_at": meta["updated_at"]})
    return get_item(s, item_id, include_deleted=True)


def restore_item(s: VaultSession, item_id: str) -> dict[str, Any]:
    with s.tx() as c:
        get_item(s, item_id, include_deleted=True)
        _update(c, item_id, {**touch_fields(s), "deleted_at": None})
    return get_item(s, item_id)


_TOKEN = re.compile(r"\w+", re.UNICODE)


def fts_query(text: str) -> str | None:
    """Turn free user text into a safe FTS5 query: quoted AND-ed tokens, last one prefix."""
    tokens = _TOKEN.findall(text)
    if not tokens:
        return None
    parts = [f'"{t}"' for t in tokens]
    parts[-1] += "*"
    return " ".join(parts)


def list_items(
    s: VaultSession,
    *,
    bucket: str | None = None,
    status: str | None = None,
    tag: str | None = None,
    due_from: str | None = None,
    due_to: str | None = None,
    q: str | None = None,
    include_deleted: bool = False,
    limit: int = 200,
    offset: int = 0,
) -> list[dict[str, Any]]:
    where: list[str] = []
    params: dict[str, Any] = {}
    sql = _SELECT
    order = "ORDER BY i.due_date IS NULL, i.due_date, i.updated_at DESC"
    if q:
        match = fts_query(q)
        if match is None:
            return []
        sql = _SELECT + " JOIN items_fts f ON f.rowid = i.rowid"
        where.append("items_fts MATCH :q")
        params["q"] = match
        order = "ORDER BY bm25(items_fts)"
    if not include_deleted:
        where.append("i.deleted_at IS NULL")
    for col, val in (("bucket", bucket), ("status", status)):
        if val is not None:
            where.append(f"i.{col} = :{col}")
            params[col] = val
    if tag is not None:
        where.append("EXISTS (SELECT 1 FROM json_each(i.tags) WHERE value = :tag)")
        params["tag"] = tag.lstrip("#").lower()
    if due_from is not None:
        where.append("i.due_date >= :due_from")
        params["due_from"] = due_from
    if due_to is not None:
        where.append("i.due_date <= :due_to")
        params["due_to"] = due_to
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += f" {order} LIMIT :limit OFFSET :offset"
    params.update(limit=max(1, min(limit, 1000)), offset=max(0, offset))
    with s.read() as c:
        return [row_to_item(r) for r in c.execute(sql, params).fetchall()]
