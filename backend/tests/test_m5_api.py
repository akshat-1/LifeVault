from __future__ import annotations

import hashlib
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import keyring
import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app.__main__ import main as cli_main
from app.api import items, reports, sync, vault
from app.config import load_settings
from app.main import create_app
from app.util.timeutil import FixedClock
from tests.fakes_cloud import MemoryKeyring

T0 = datetime(2026, 12, 9, 4, 30, tzinfo=UTC)  # Wed 10:00 IST
BASE = "http://127.0.0.1:8765"
HDR = {"X-LifeVault-Client": "1"}
ROUTERS = (vault.router, items.router, reports.router, sync.router)


class FakeMonotonic:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture(autouse=True)
def memory_keyring():
    previous = keyring.get_keyring()
    keyring.set_keyring(MemoryKeyring())
    yield
    keyring.set_keyring(previous)


def make_client(data_dir: Path, mono: FakeMonotonic | None = None, **overrides) -> TestClient:
    overrides.setdefault("persist_debounce_s", 0.05)
    overrides.setdefault("sync_debounce_s", 0.05)
    from zoneinfo import ZoneInfo

    overrides.setdefault("user_tz", ZoneInfo("Asia/Kolkata"))
    settings = load_settings(data_dir=data_dir, **overrides)
    app = create_app(settings, clock=FixedClock(T0), monotonic=mono or FakeMonotonic())
    return TestClient(app, base_url=BASE, headers=HDR)


@pytest.fixture
def client(tmp_path):
    with make_client(tmp_path / "data", attachment_limit_bytes=1024 * 1024) as c:
        yield c


def create(c: TestClient, **body) -> str:
    r = c.post("/api/vault/create", json=body)
    assert r.status_code == 201, r.text
    return r.json()["master_key"]


def data_routes() -> list[tuple[str, str]]:
    out = []
    for router in ROUTERS:
        for route in router.routes:
            assert isinstance(route, APIRoute)
            for method in route.methods:
                if route.path.startswith("/api/vault/") and route.path not in (
                    "/api/vault/export",
                    "/api/vault/rotate-master-key",
                    "/api/vault/passphrase",
                ):
                    continue
                out.append((method, re.sub(r"\{[^}]+\}", "x", route.path)))
    return sorted(out)


DATA_ROUTES = data_routes()


def test_route_inventory_is_complete():
    paths = {p for _, p in DATA_ROUTES}
    for expected in (
        "/api/items",
        "/api/items/x/pay",
        "/api/attachments/x",
        "/api/parse",
        "/api/payments",
        "/api/export/markdown",
        "/api/sync/config",
        "/api/sync/now",
        "/api/digest",
        "/api/vault/export",
        "/api/vault/rotate-master-key",
    ):
        assert expected in paths
    assert len(DATA_ROUTES) >= 20


def hit(c: TestClient, method: str, path: str):
    return c.request(method, path, json={} if method in ("POST", "PUT", "PATCH") else None)


def test_every_data_route_is_423_before_unlock_and_after_lock(client):
    for method, path in DATA_ROUTES:  # uninitialised
        assert hit(client, method, path).status_code == 423, (method, path)
    mk = create(client)
    for method, path in DATA_ROUTES:  # unlocked: never 423 (and never a 500)
        if path == "/api/vault/rotate-master-key":
            continue  # would really rotate the key; covered in the unlock/rotation test
        status = hit(client, method, path).status_code
        assert status != 423 and status < 500, (method, path, status)
    assert client.post("/api/vault/lock").status_code == 200
    for method, path in DATA_ROUTES:
        r = hit(client, method, path)
        assert r.status_code == 423, (method, path, r.text)
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/vault/status").json()["locked"] is True
    assert client.post("/api/vault/unlock", json={"master_key": mk}).status_code == 200


def test_end_to_end_capture_pay_attach_export(client):
    create(client, passphrase="correct horse")
    status = client.get("/api/vault/status").json()
    assert status["initialized"] and not status["locked"] and status["has_passphrase_slot"]

    preview = client.post("/api/parse", json={"text": "Rent ₹18,000 due 5th monthly #rent"}).json()
    assert preview["bucket"] == "bill" and preview["amount"] == 18000
    assert [s["kind"] for s in preview["spans"]] == ["amount", "due_date", "recurrence", "tag"]

    rent = client.post("/api/items", json={"text": "Rent ₹18,000 due 5th monthly #rent"}).json()
    work = client.post(
        "/api/items", json={"text": "Fix login bug #work tomorrow", "priority": "high"}
    ).json()
    assert rent["due_date"] == "2027-01-05T18:29:59.000Z" and work["priority"] == "high"
    win = client.post("/api/items", json={"text": "done: shipped v1"}).json()
    assert win["status"] == "done" and win["bucket"] == "win"
    assert client.post("/api/items", json={"bucket": "nope", "title": "x"}).status_code == 422

    pdf = b"%PDF-1.4\n" + os.urandom(2000)
    r = client.post(
        f"/api/items/{rent['id']}/attachments",
        content=pdf,
        headers={"X-File-Name": "r%C3%A9ceipt.pdf", "Content-Type": "application/pdf"},
    )
    assert r.status_code == 201, r.text
    att = r.json()
    assert att["file_name"] == "réceipt.pdf"
    dl = client.get(f"/api/attachments/{att['id']}")
    assert dl.content == pdf
    assert dl.headers["content-type"] == "application/pdf"
    assert dl.headers["content-disposition"].startswith("inline;")
    assert "filename*=UTF-8''r%C3%A9ceipt.pdf" in dl.headers["content-disposition"]
    assert dl.headers["x-lifevault-sha256"] == hashlib.sha256(pdf).hexdigest()
    assert "sandbox" in dl.headers["content-security-policy"]
    assert dl.headers["cache-control"] == "no-store"
    forced = client.get(f"/api/attachments/{att['id']}?download=true")
    assert forced.headers["content-disposition"].startswith("attachment;")

    paid = client.post(f"/api/items/{rent['id']}/pay", json={"method": "UPI", "note": "Dec"}).json()
    assert paid["item"]["due_date"] == "2027-02-05T18:29:59.000Z"
    assert paid["payment"]["amount"] == 18000
    ledger = client.get("/api/payments").json()
    assert len(ledger["payments"]) == 1 and ledger["monthly_totals"][0]["total"] == 18000

    detail = client.get(f"/api/items/{rent['id']}").json()
    assert len(detail["attachments"]) == 1 and len(detail["payments"]) == 1
    assert [i["title"] for i in client.get("/api/items", params={"q": "login"}).json()] == [
        "Fix login bug"
    ]

    assert client.delete(f"/api/attachments/{att['id']}").status_code == 204
    assert client.get(f"/api/attachments/{att['id']}").status_code == 404
    deleted = client.delete(f"/api/items/{work['id']}").json()
    assert deleted["deleted_at"]
    assert client.post(f"/api/items/{work['id']}/restore").status_code == 200

    md = client.get("/api/export/markdown", params={"style": "weekly"})
    assert md.headers["content-type"].startswith("text/markdown")
    assert "# Weekly Review" in md.text and "Shipped v1" in md.text and "₹18,000" in md.text
    brag = client.get("/api/export/markdown", params={"style": "brag"}).text
    assert brag.startswith("# Brag Doc") and "## Wins" in brag
    assert client.get("/api/export/markdown", params={"style": "poem"}).status_code == 422

    digest = client.get("/api/digest").json()
    assert digest["focus_work"][0]["title"] == "Fix login bug"
    assert digest["recent_wins"][0]["title"] == "Shipped v1"


def test_attachment_size_guardrail(client):
    create(client)
    item = client.post("/api/items", json={"bucket": "work", "title": "x"}).json()
    limit = 1024 * 1024
    ok = client.post(
        f"/api/items/{item['id']}/attachments",
        content=b"a" * limit,
        headers={"X-File-Name": "ok.bin"},
    )
    assert ok.status_code == 201
    too_big = client.post(
        f"/api/items/{item['id']}/attachments",
        content=b"a" * (limit + 1),
        headers={"X-File-Name": "big.bin"},
    )
    assert too_big.status_code == 413
    assert "limit" in too_big.json()["detail"]

    def chunks():  # no Content-Length: enforced while streaming
        for _ in range(3):
            yield b"z" * (limit // 2)

    streamed = client.post(
        f"/api/items/{item['id']}/attachments",
        content=chunks(),
        headers={"X-File-Name": "stream.bin"},
    )
    assert streamed.status_code == 413
    assert len(client.get(f"/api/items/{item['id']}/attachments").json()) == 1


def test_cold_load_import_endpoint(tmp_path):
    with make_client(tmp_path / "A") as a:
        mk = create(a)
        item = a.post("/api/items", json={"text": "Gym ₹1,500 every month"}).json()
        att = a.post(
            f"/api/items/{item['id']}/attachments",
            content=b"membership card",
            headers={"X-File-Name": "card.txt", "Content-Type": "text/plain"},
        ).json()
        blob = a.get("/api/vault/export")
        assert blob.headers["content-disposition"] == 'attachment; filename="vault.pvault"'
        exported = blob.content
    assert exported.startswith(b"PVLT\x00\x02")

    with make_client(tmp_path / "fresh") as b:
        assert b.get("/api/vault/status").json()["initialized"] is False
        _, other = __import__("app.crypto.masterkey", fromlist=["x"]).generate()
        assert (
            b.post(
                "/api/vault/import", content=exported, headers={"X-LifeVault-Master-Key": other}
            ).status_code
            == 401
        )
        typo = mk[:10] + ("A" if mk[10] != "A" else "B") + mk[11:]
        r = b.post("/api/vault/import", content=exported, headers={"X-LifeVault-Master-Key": typo})
        assert r.status_code == 400 and "checksum" in r.json()["detail"]
        tampered = exported[:-3] + bytes([exported[-3] ^ 1]) + exported[-2:]
        assert (
            b.post(
                "/api/vault/import", content=tampered, headers={"X-LifeVault-Master-Key": mk}
            ).status_code
            == 422
        )
        assert (
            b.post(
                "/api/vault/import", content=b"not a vault", headers={"X-LifeVault-Master-Key": mk}
            ).status_code
            == 400
        )
        r = b.post("/api/vault/import", content=exported, headers={"X-LifeVault-Master-Key": mk})
        assert r.status_code == 201, r.text
        assert [i["title"] for i in b.get("/api/items").json()] == ["Gym"]
        assert b.get(f"/api/attachments/{att['id']}").content == b"membership card"
        assert (
            b.post(
                "/api/vault/import", content=exported, headers={"X-LifeVault-Master-Key": mk}
            ).status_code
            == 409
        )
        assert (
            b.post(
                "/api/vault/import?replace=true",
                content=exported,
                headers={"X-LifeVault-Master-Key": mk},
            ).status_code
            == 201
        )


def test_unlock_flows_rate_limit_and_rotation(tmp_path):
    mono = FakeMonotonic()
    with make_client(tmp_path, mono) as c:
        mk = create(c, passphrase="long passphrase")
        c.post("/api/vault/lock")
        assert c.post("/api/vault/unlock", json={}).status_code == 400
        for _ in range(3):
            assert (
                c.post("/api/vault/unlock", json={"passphrase": "wrong guess"}).status_code == 401
            )
        r = c.post("/api/vault/unlock", json={"passphrase": "long passphrase"})
        assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1
        mono.t += 10
        assert (
            c.post("/api/vault/unlock", json={"passphrase": "long passphrase"}).status_code == 200
        )
        new = c.post(
            "/api/vault/rotate-master-key",
            json={"rekey_dek": True, "passphrase": "another passphrase"},
        ).json()
        assert new["master_key"] != mk
        c.post("/api/vault/lock")
        assert c.post("/api/vault/unlock", json={"master_key": mk}).status_code == 401
        assert (
            c.post("/api/vault/unlock", json={"passphrase": "another passphrase"}).status_code
            == 200
        )
        assert c.put("/api/vault/passphrase", json={"passphrase": None}).json() == {
            "has_passphrase_slot": False
        }


def test_idle_auto_lock(tmp_path):
    mono = FakeMonotonic()
    with make_client(tmp_path, mono, idle_lock_minutes=15) as c:
        create(c)
        state = c.app.state.lifevault
        mono.t += 14 * 60
        c.get("/api/items")  # activity resets the timer
        mono.t += 14 * 60
        assert state.runner.check_idle() is False
        mono.t += 2 * 60
        assert state.runner.check_idle() is True
        assert c.get("/api/items").status_code == 423
        assert c.get("/api/vault/status").json()["locked"] is True


def test_shutdown_flushes_pending_writes(tmp_path):
    with make_client(tmp_path, persist_debounce_s=600, persist_max_delay_s=600) as c:
        mk = create(c)
        c.post("/api/items", json={"bucket": "plan", "title": "Written just before quitting"})
    with make_client(tmp_path) as c:
        assert c.post("/api/vault/unlock", json={"master_key": mk}).status_code == 200
        assert [i["title"] for i in c.get("/api/items").json()] == ["Written just before quitting"]


def test_csrf_and_host_protections(client):
    bare = TestClient(client.app, base_url=BASE)
    assert bare.post("/api/vault/create", json={}).status_code == 403  # no client header
    assert bare.get("/api/vault/status").status_code == 200  # safe methods allowed
    evil = client.post("/api/vault/lock", headers={"Origin": "https://evil.example"})
    assert evil.status_code == 403
    assert client.post("/api/vault/lock", headers={"Origin": BASE}).status_code == 200
    rebinding = TestClient(client.app, base_url="http://attacker.example:8765", headers=HDR)
    assert rebinding.get("/api/vault/status").status_code == 400
    r = client.get("/api/vault/status")
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["cross-origin-resource-policy"] == "same-origin"


def test_loopback_default_and_cli_refuses_public_bind(monkeypatch, capsys):
    monkeypatch.delenv("LIFEVAULT_HOST", raising=False)
    assert load_settings().host == "127.0.0.1"
    started = []
    monkeypatch.setattr("uvicorn.run", lambda *a, **k: started.append(k))
    assert cli_main(["--host", "0.0.0.0"]) == 2
    assert "loopback" in capsys.readouterr().err
    assert started == []


def test_sync_config_via_api_two_devices(tmp_path):
    folder = tmp_path / "Syncthing" / "LifeVault"
    folder.mkdir(parents=True)
    with make_client(tmp_path / "A") as a:
        mk = create(a)
        a.post("/api/items", json={"bucket": "work", "title": "From laptop"})
        bad = a.put(
            "/api/sync/config",
            json={"provider_id": "local_folder", "config": {"path": str(tmp_path / "nope")}},
        )
        assert bad.status_code == 400
        assert (
            a.put("/api/sync/config", json={"provider_id": "gdrive", "config": {}}).status_code
            == 400
        )
        r = a.put(
            "/api/sync/config",
            json={"provider_id": "local_folder", "config": {"path": str(folder)}},
        )
        assert r.status_code == 200, r.text
        assert r.json()["sync"]["pushed"] is True and r.json()["provider_id"] == "local_folder"
        assert (folder / "vault.pvault").exists()
        exported = a.get("/api/vault/export").content
    with make_client(tmp_path / "B") as b:
        b.post("/api/vault/import", content=exported, headers={"X-LifeVault-Master-Key": mk})
        r = b.put(
            "/api/sync/config",
            json={"provider_id": "local_folder", "config": {"path": str(folder)}},
        )
        assert r.json()["sync"]["status"] == "synced"
        b.post("/api/items", json={"bucket": "win", "title": "From phone"})
        assert b.post("/api/sync/now").json()["pushed"] is True
        assert b.get("/api/vault/status").json()["sync"]["provider_id"] == "local_folder"
    with make_client(tmp_path / "A") as a:
        a.post("/api/vault/unlock", json={"master_key": mk})
        # The provider config survived the restart (encrypted mirror) and sync resumes.
        assert a.get("/api/sync/config").json()["provider_id"] == "local_folder"
        assert a.post("/api/sync/now").json()["pulled"] is True
        assert {i["title"] for i in a.get("/api/items").json()} == {"From laptop", "From phone"}
        assert a.put("/api/sync/config", json={"provider_id": None}).json()["provider_id"] is None
        assert a.post("/api/sync/now").status_code == 400


def test_oauth_start_and_callback_errors(client):
    create(client)
    r = client.post("/api/sync/oauth/start", json={"provider_id": "gdrive", "client_id": "cid"})
    assert r.status_code == 200
    body = r.json()
    assert body["redirect_uri"] == f"{BASE}/api/sync/oauth/callback"
    q = parse_qs(urlparse(body["auth_url"]).query)
    assert q["redirect_uri"] == [body["redirect_uri"]] and q["code_challenge_method"] == ["S256"]
    bad = client.get("/api/sync/oauth/callback", params={"state": "forged", "code": "x"})
    assert bad.status_code == 400 and "expired" in bad.text
    cancelled = client.get("/api/sync/oauth/callback", params={"error": "access_denied"})
    assert cancelled.status_code == 400 and "access_denied" in cancelled.text


def test_serves_built_frontend_with_spa_fallback(tmp_path):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><title>LifeVault</title>")
    (dist / "assets" / "app.js").write_text("console.log(1)")
    with make_client(tmp_path / "data", static_dir=dist) as c:
        root = c.get("/")
        assert root.status_code == 200 and "LifeVault" in root.text
        assert "frame-ancestors 'none'" in root.headers["content-security-policy"]
        assert c.get("/stream/today").text == root.text  # client-side route
        assert c.get("/assets/app.js").text == "console.log(1)"
        assert c.get("/api/does-not-exist").status_code == 423  # API never falls back to HTML
