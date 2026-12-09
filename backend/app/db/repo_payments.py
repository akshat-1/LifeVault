"""Append-only payment ledger and the recurring bill rollover invariant (PLAN.md §2B)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from app.db.recurrence import next_due
from app.db.repo_items import _update, get_item, touch_fields
from app.errors import InvalidOperation
from app.util.timeutil import to_iso
from app.vault.session import VaultSession

_PAYMENT_COLUMNS = ("id", "item_id", "amount", "currency", "paid_at", "method", "note", "device_id")


def pay_item(
    s: VaultSession,
    item_id: str,
    *,
    amount: float | None = None,
    method: str | None = None,
    note: str = "",
    paid_at: datetime | None = None,
) -> dict[str, Any]:
    """Atomically record a payment and roll the bill forward (or close it)."""
    with s.tx() as c:
        item = get_item(s, item_id)
        if item["bucket"] != "bill":
            raise InvalidOperation("only bill items can be paid")
        if item["status"] == "done" and item["recurrence"] == "none":
            raise InvalidOperation("this bill is already paid")
        paid = amount if amount is not None else item["amount"]
        if paid is None or paid <= 0:
            raise InvalidOperation("payment amount is required (the bill has no amount)")
        paid_iso = to_iso(paid_at) if paid_at is not None else s.now_iso()
        payment = {
            "id": str(uuid.uuid4()),
            "item_id": item_id,
            "amount": float(paid),
            "currency": item["currency"] or "INR",
            "paid_at": paid_iso,
            "method": method,
            "note": note or "",
            "device_id": s.device_id,
        }
        c.execute(
            f"INSERT INTO payment_history ({', '.join(_PAYMENT_COLUMNS)}) "
            f"VALUES ({', '.join(':' + k for k in _PAYMENT_COLUMNS)})",
            payment,
        )
        changes: dict[str, Any] = touch_fields(s)
        if item["recurrence"] == "none":
            changes.update(status="done", completed_at=changes["updated_at"])
        else:
            base = item["due_date"] or paid_iso
            changes.update(
                status="pending",
                completed_at=None,
                due_date=next_due(base, item["recurrence"], s.tz),
            )
        _update(c, item_id, changes)
    return {"payment": payment, "item": get_item(s, item_id)}


def list_payments(
    s: VaultSession,
    *,
    item_id: str | None = None,
    paid_from: str | None = None,
    paid_to: str | None = None,
) -> list[dict[str, Any]]:
    where, params = [], {}
    for clause, key, val in (
        ("item_id = :item_id", "item_id", item_id),
        ("paid_at >= :paid_from", "paid_from", paid_from),
        ("paid_at <= :paid_to", "paid_to", paid_to),
    ):
        if val is not None:
            where.append(clause)
            params[key] = val
    sql = f"SELECT {', '.join(_PAYMENT_COLUMNS)} FROM payment_history"
    if where:
        sql += " WHERE " + " AND ".join(where)
    with s.read() as c:
        return [dict(r) for r in c.execute(sql + " ORDER BY paid_at DESC", params).fetchall()]


def monthly_totals(s: VaultSession) -> list[dict[str, Any]]:
    """Paid totals per calendar month (UTC) and currency."""
    with s.read() as c:
        rows = c.execute(
            "SELECT strftime('%Y-%m', paid_at) AS month, currency, "
            "round(sum(amount), 2) AS total, count(*) AS payments "
            "FROM payment_history GROUP BY month, currency ORDER BY month DESC, currency"
        ).fetchall()
    return [dict(r) for r in rows]
