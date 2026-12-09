from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.db.connection import vacuum
from app.db.repo_items import (
    create_item,
    fts_query,
    get_item,
    list_items,
    patch_item,
    restore_item,
    soft_delete_item,
)
from app.errors import NotFound
from app.models import ItemCreate, ItemPatch
from tests.conftest import restart


def mk(session, **kw):
    data = {"bucket": "work", "title": "Task"}
    data.update(kw)
    return create_item(session, ItemCreate(**data))


def test_create_and_get_defaults(session):
    item = mk(session, title="Fix login bug", tags=["#Work", "auth", "work"])
    got = get_item(session, item["id"])
    assert got["title"] == "Fix login bug"
    assert got["tags"] == ["work", "auth"]
    assert got["status"] == "pending" and got["priority"] == "medium"
    assert got["device_id"] == session.device_id
    assert got["hlc_ts"] and got["created_at"] == got["updated_at"]
    assert got["direction"] is None


def test_bill_defaults_to_payable(session):
    bill = mk(session, bucket="bill", title="Rent", amount=18000)
    assert bill["direction"] == "payable" and bill["currency"] == "INR"


def test_done_sets_completed_at_and_undone_clears(session, clock):
    item = mk(session, status="done")
    assert item["completed_at"] == session.now_iso()
    clock.advance(minutes=1)
    reopened = patch_item(session, item["id"], ItemPatch(status="in_progress"))
    assert reopened["completed_at"] is None


def test_patch_bumps_hlc_and_validates(session, clock):
    item = mk(session)
    clock.advance(seconds=5)
    patched = patch_item(session, item["id"], ItemPatch(title="Renamed", priority="high"))
    assert patched["title"] == "Renamed" and patched["priority"] == "high"
    assert patched["hlc_ts"] > item["hlc_ts"]
    assert patched["updated_at"] > item["updated_at"]
    with pytest.raises(ValidationError):
        ItemPatch(status="bogus")
    with pytest.raises(ValidationError):
        ItemCreate(bucket="work", title="x", links=[{"label": "x", "url": "javascript:alert(1)"}])


def test_soft_delete_and_restore(session):
    item = mk(session)
    soft_delete_item(session, item["id"])
    with pytest.raises(NotFound):
        get_item(session, item["id"])
    assert list_items(session) == []
    assert len(list_items(session, include_deleted=True)) == 1
    restore_item(session, item["id"])
    assert get_item(session, item["id"])["deleted_at"] is None


def test_filters(session):
    mk(session, bucket="bill", title="Rent", tags=["rent"], due_date="2026-12-31T00:00:00Z")
    mk(session, bucket="work", title="PR review", tags=["pr"], due_date="2026-12-10T00:00:00Z")
    mk(session, bucket="plan", title="Goa", status="waiting")
    assert [i["title"] for i in list_items(session, bucket="bill")] == ["Rent"]
    assert [i["title"] for i in list_items(session, tag="#PR")] == ["PR review"]
    assert [i["title"] for i in list_items(session, status="waiting")] == ["Goa"]
    due = list_items(
        session, due_from="2026-12-01T00:00:00.000Z", due_to="2026-12-15T00:00:00.000Z"
    )
    assert [i["title"] for i in due] == ["PR review"]
    # due-date ordering, NULL dates last
    assert [i["title"] for i in list_items(session)] == ["PR review", "Rent", "Goa"]


def test_fts_search(session):
    a = mk(
        session,
        title="Quarterly GST filing",
        notes="Ask the accountant about input credit",
        tags=["tax"],
    )
    mk(session, bucket="bill", title="Loan", counterparty="Rahul Sharma")
    mk(session, title="Café visit")
    assert [i["id"] for i in list_items(session, q="accountant")] == [a["id"]]
    assert [i["id"] for i in list_items(session, q="gst fil")] == [a["id"]]  # prefix on last token
    assert [i["title"] for i in list_items(session, q="tax")] == ["Quarterly GST filing"]
    assert [i["title"] for i in list_items(session, q="sharma")] == ["Loan"]
    assert [i["title"] for i in list_items(session, q="cafe")] == [
        "Café visit"
    ]  # diacritics folded
    assert list_items(session, q='" OR * NEAR(') == []  # hostile input is neutralised, no error


def test_fts_tracks_updates_deletes_and_vacuum(session):
    item = mk(session, title="Old name")
    patch_item(session, item["id"], ItemPatch(title="Brand new"))
    assert list_items(session, q="old") == []
    assert len(list_items(session, q="brand")) == 1
    soft_delete_item(session, item["id"])
    assert list_items(session, q="brand") == []
    assert len(list_items(session, q="brand", include_deleted=True)) == 1
    restore_item(session, item["id"])
    mk(session, title="Another")
    vacuum(session.conn)
    session.conn.execute("INSERT INTO items_fts(items_fts) VALUES ('integrity-check')")
    assert [i["title"] for i in list_items(session, q="brand")] == ["Brand new"]


def test_data_survives_restart(session):
    item = mk(session, title="Persist me", tags=["x"])
    s2 = restart(session)
    try:
        assert get_item(s2, item["id"])["title"] == "Persist me"
        assert len(list_items(s2, q="persist")) == 1
        assert s2.device_id == session.device_id
        assert s2.hlc.last >= item["hlc_ts"]
    finally:
        s2.close()


def test_fts_query_sanitizer():
    assert fts_query("hello world") == '"hello" "world"*'
    assert fts_query("  ***  ") is None
