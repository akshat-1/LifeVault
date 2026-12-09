from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from app.db.recurrence import next_due
from app.db.repo_items import create_item
from app.db.repo_payments import list_payments, monthly_totals, pay_item
from app.errors import InvalidOperation
from app.models import ItemCreate
from app.parser.dates import local_end_of_day_iso

IST = ZoneInfo("Asia/Kolkata")
NY = ZoneInfo("America/New_York")


def eod(y, m, d, tz=IST):
    from datetime import date

    return local_end_of_day_iso(date(y, m, d), tz)


@pytest.mark.parametrize(
    "start, recurrence, expected",
    [
        ((2028, 1, 31), "monthly", (2028, 2, 29)),  # leap-year clamp
        ((2027, 1, 31), "monthly", (2027, 2, 28)),
        ((2026, 12, 15), "monthly", (2027, 1, 15)),  # year boundary
        ((2026, 11, 30), "quarterly", (2027, 2, 28)),
        ((2028, 2, 29), "yearly", (2029, 2, 28)),
        ((2026, 12, 28), "weekly", (2027, 1, 4)),
    ],
)
def test_next_due(start, recurrence, expected):
    assert next_due(eod(*start), recurrence, IST) == eod(*expected)


def test_weekly_keeps_local_time_across_dst():
    before = eod(2026, 3, 7, NY)  # EST (UTC-5)
    after = next_due(before, "weekly", NY)  # EDT (UTC-4)
    assert after == eod(2026, 3, 14, NY)
    assert before.endswith("T04:59:59.000Z") and after.endswith("T03:59:59.000Z")


def test_monthly_clamp_then_drift_is_documented():
    feb = next_due(eod(2028, 1, 31), "monthly", IST)
    assert next_due(feb, "monthly", IST) == eod(2028, 3, 29)


def bill(session, **kw):
    data = {"bucket": "bill", "title": "Rent", "amount": 18000.0}
    data.update(kw)
    return create_item(session, ItemCreate(**data))


def test_pay_recurring_rolls_over_across_month_boundary(session, clock):
    item = bill(session, recurrence="monthly", due_date=eod(2027, 1, 31))
    clock.advance(seconds=1)
    r1 = pay_item(session, item["id"], method="UPI", note="Jan")
    assert r1["item"]["status"] == "pending"
    assert r1["item"]["due_date"] == eod(2027, 2, 28)
    assert r1["item"]["completed_at"] is None
    assert r1["item"]["hlc_ts"] > item["hlc_ts"]
    r2 = pay_item(session, item["id"], amount=17500)
    assert r2["item"]["due_date"] == eod(2027, 3, 28)
    pays = list_payments(session, item_id=item["id"])
    assert sorted(p["amount"] for p in pays) == [17500.0, 18000.0]
    assert {p["method"] for p in pays} == {"UPI", None}
    assert all(p["currency"] == "INR" and p["device_id"] == session.device_id for p in pays)


def test_pay_one_off_marks_done(session):
    item = bill(session, due_date=eod(2026, 12, 20))
    r = pay_item(session, item["id"])
    assert r["item"]["status"] == "done"
    assert r["item"]["completed_at"] == session.now_iso()
    assert r["item"]["due_date"] == eod(2026, 12, 20)
    with pytest.raises(InvalidOperation):
        pay_item(session, item["id"])


def test_pay_rejects_non_bill_and_missing_amount(session):
    work = create_item(session, ItemCreate(bucket="work", title="x"))
    with pytest.raises(InvalidOperation):
        pay_item(session, work["id"])
    no_amount = bill(session, amount=None)
    with pytest.raises(InvalidOperation):
        pay_item(session, no_amount["id"])
    assert list_payments(session) == []  # failed payments leave no ledger rows


def test_pay_is_atomic(session, monkeypatch):
    import app.db.repo_payments as rp

    item = bill(session, recurrence="monthly", due_date=eod(2026, 12, 5))

    def boom(*a, **k):
        raise RuntimeError("crash mid-transaction")

    monkeypatch.setattr(rp, "next_due", boom)
    with pytest.raises(RuntimeError):
        pay_item(session, item["id"])
    assert list_payments(session) == []


def test_monthly_totals(session):
    a = bill(session, recurrence="monthly", due_date=eod(2026, 12, 5))
    b = bill(session, title="Netflix", amount=15.99, currency="USD", recurrence="monthly")
    pay_item(session, a["id"], paid_at=datetime(2026, 11, 3, tzinfo=UTC))
    pay_item(session, a["id"], paid_at=datetime(2026, 12, 3, tzinfo=UTC))
    pay_item(session, b["id"], paid_at=datetime(2026, 12, 4, tzinfo=UTC))
    totals = monthly_totals(session)
    assert {(t["month"], t["currency"], t["total"]) for t in totals} == {
        ("2026-12", "INR", 18000.0),
        ("2026-12", "USD", 15.99),
        ("2026-11", "INR", 18000.0),
    }
