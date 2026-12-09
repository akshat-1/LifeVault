from __future__ import annotations

from datetime import date

import pytest

from app.parser.dates import local_end_of_day_iso
from app.parser.parse import parse
from tests.conftest import IST, NOW


def d(y, m, day):
    return local_end_of_day_iso(date(y, m, day), IST)


# now = Wednesday 2026-12-09, Asia/Kolkata
CASES = [
    ("Rent ₹18,000 due 5th monthly #rent",
     dict(title="Rent", bucket="bill", amount=18000.0, currency="INR", direction="payable",
          due_date=d(2027, 1, 5), recurrence="monthly", tags=["rent"])),
    ("Fix login bug #work tomorrow",
     dict(title="Fix login bug", bucket="work", due_date=d(2026, 12, 10), amount=None)),
    ("done: shipped v1",
     dict(title="Shipped v1", bucket="win", status="done", completed_at="2026-12-09T04:30:00.000Z")),
    ("finished: deploy hotfix #work", dict(title="Deploy hotfix", bucket="work", status="done")),
    ("Completed: wrote blog post", dict(bucket="win", status="done", title="Wrote blog post")),
    ("Rahul owes me ₹500",
     dict(bucket="bill", amount=500.0, direction="receivable", counterparty="Rahul", title="Rahul owes me")),
    ("Rahul owes me 500", dict(amount=500.0, currency="INR", direction="receivable", counterparty="Rahul")),
    ("Owed by Priya ₹2,000 #iou",
     dict(bucket="bill", amount=2000.0, direction="receivable", counterparty="Priya")),
    ("I owe Sam 300 for dinner", dict(bucket="bill", amount=300.0, direction="payable", counterparty="Sam")),
    ("Pay Airtel ₹599 monthly",
     dict(bucket="bill", amount=599.0, counterparty="Airtel", direction="payable", recurrence="monthly")),
    ("Netflix $15.99 monthly #bill", dict(amount=15.99, currency="USD", title="Netflix", recurrence="monthly")),
    ("Electricity Rs. 2,340 due 15th", dict(amount=2340.0, currency="INR", due_date=d(2026, 12, 15), bucket="bill")),
    ("Insurance premium €1,200 yearly due 3 Feb",
     dict(amount=1200.0, currency="EUR", recurrence="yearly", due_date=d(2027, 2, 3), title="Insurance premium")),
    ("Pay 500 INR to landlord", dict(amount=500.0, currency="INR", bucket="bill")),
    ("Big salary ₹1,20,000", dict(amount=120000.0)),
    ("Laptop ₹5k due by sat", dict(amount=5000.0, due_date=d(2026, 12, 12), title="Laptop")),
    ("Plan Goa trip next month #trip", dict(bucket="plan", due_date=d(2027, 1, 1), title="Plan Goa trip")),
    ("Team offsite #goal next week", dict(bucket="plan", due_date=d(2026, 12, 14))),
    ("Review PR #pr next friday", dict(bucket="work", due_date=d(2026, 12, 18), title="Review PR")),
    ("Call bank friday", dict(due_date=d(2026, 12, 11), bucket="work", title="Call bank")),
    ("Dentist this saturday", dict(due_date=d(2026, 12, 12), title="Dentist")),
    ("Standup notes wednesday", dict(due_date=d(2026, 12, 9))),  # today's weekday = today
    ("Submit report in 3 days", dict(due_date=d(2026, 12, 12), title="Submit report")),
    ("Renew passport in two months", dict(due_date=d(2027, 2, 9))),
    ("Book flights 2027-03-14 #plan", dict(due_date=d(2027, 3, 14), bucket="plan", title="Book flights")),
    ("Quarterly GST filing due Jan 20 #work",
     dict(recurrence="quarterly", due_date=d(2027, 1, 20), bucket="work", title="GST filing")),
    ("Gym ₹1,500 every month", dict(recurrence="monthly", amount=1500.0, title="Gym")),
    ("Pay rent due 31st", dict(due_date=d(2026, 12, 31), bucket="bill", title="Pay rent")),
    ("Water bill due 9th", dict(due_date=d(2026, 12, 9))),  # today counts
    ("Card bill due 5th", dict(due_date=d(2027, 1, 5))),  # already passed this month
    ("Fix #bug hours 50", dict(amount=None, bucket="work", tags=["bug"])),
    ("Weekly sync with #design team", dict(recurrence="weekly", bucket="work", tags=["design"])),
    ("Pick up laundry tomorrow", dict(due_date=d(2026, 12, 10), bucket="work", amount=None)),
    ("Internet ₹999 due yesterday monthly", dict(due_date=d(2026, 12, 8), title="Internet", amount=999.0, recurrence="monthly")),
    ("#win got promoted", dict(bucket="win", status="pending", title="Got promoted")),
]  # fmt: skip


@pytest.mark.parametrize("text, expected", CASES, ids=[c[0] for c in CASES])
def test_parse_cases(text, expected):
    result = parse(text, NOW, IST).to_dict()
    for key, value in expected.items():
        assert result[key] == value, f"{key}: {result[key]!r} != {value!r}\n{result}"


def test_spans_are_reported_and_ordered():
    text = "Rent ₹18,000 due 5th monthly #rent"
    spans = parse(text, NOW, IST).to_dict()["spans"]
    assert [s["kind"] for s in spans] == ["amount", "due_date", "recurrence", "tag"]
    for s in spans:
        assert text[s["start"] : s["end"]] == s["text"]
    assert spans[0]["value"] == {"amount": 18000.0, "currency": "INR"}


def test_parse_is_deterministic_and_pure():
    a = parse("Pay Airtel ₹599 monthly due 5th", NOW, IST).to_dict()
    b = parse("Pay Airtel ₹599 monthly due 5th", NOW, IST).to_dict()
    assert a == b


def test_empty_and_noise():
    assert parse("", NOW, IST).title == "Untitled"
    assert parse("#rent", NOW, IST).title == "Untitled"


def test_naive_now_rejected():
    with pytest.raises(ValueError):
        parse("x", NOW.replace(tzinfo=None), IST)
