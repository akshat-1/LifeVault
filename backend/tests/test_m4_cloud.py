from __future__ import annotations

import hashlib
import logging
import os
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlparse

import boto3
import httpx
import keyring
import pytest
import respx
from botocore.stub import Stubber
from keyring.backends import fail as fail_backend
from moto import mock_aws

from app.config import load_settings
from app.crypto import container, keyslots, masterkey
from app.db.repo_attachments import ingest_attachment, read_attachment
from app.db.repo_items import create_item, list_items, patch_item
from app.db.repo_payments import pay_item
from app.models import ItemCreate, ItemPatch
from app.providers.base import PreconditionFailedError, ProviderAuthError, ProviderUnavailable
from app.providers.config_store import load_provider_config, save_provider_config
from app.providers.credentials import CredentialStore, CredentialStoreUnavailable
from app.providers.oauth import GOOGLE, MICROSOFT, OAuthFlows, b64url, exchange_code
from app.providers.registry import build_provider
from app.providers.s3 import S3Provider
from app.sync.engine import SyncEngine, SyncStatus
from app.util.timeutil import FixedClock
from app.vault.lifecycle import VaultManager
from tests.fakes_cloud import FakeDrive, FakeGraph, MemoryKeyring, TokenServer

T0 = datetime(2026, 12, 9, 4, 30, tzinfo=UTC)
BUCKET = "lifevault-test"
AWS_KEY_ID = "AKIAEXAMPLEKEYID1234"
AWS_SECRET = "wJalrXUtnFEMI/K7MDENG/SUPER-SECRET-VALUE-9f8e7d"
TABLES = {
    "items": "id",
    "payment_history": "id",
    "attachments": "id",
    "attachment_blobs": "raw_sha256",
}


async def no_sleep(_: float) -> None:
    return None


@pytest.fixture(autouse=True)
def memory_keyring():
    previous = keyring.get_keyring()
    kr = MemoryKeyring()
    keyring.set_keyring(kr)
    yield kr
    keyring.set_keyring(previous)


@pytest.fixture(autouse=True)
def fake_aws_env(monkeypatch):
    for var in ("AWS_PROFILE", "AWS_SESSION_TOKEN", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")


def manager(path) -> VaultManager:
    return VaultManager(load_settings(data_dir=path, persist_debounce_s=0.05), clock=FixedClock(T0))


def dump(m: VaultManager) -> dict:
    with m.session.read() as c:
        return {
            t: [tuple(r) for r in c.execute(f"SELECT * FROM {t} ORDER BY {k}")]
            for t, k in TABLES.items()
        }


async def two_device_roundtrip(tmp_path, make_provider) -> tuple[VaultManager, VaultManager]:
    """Device A and B diverge offline and converge through the given provider."""
    a = manager(tmp_path / "A")
    mk = a.create()
    eng_a = SyncEngine(a, make_provider(a), sleep=no_sleep)
    bill = create_item(
        a.session,
        ItemCreate(
            bucket="bill",
            title="Rent",
            amount=18000,
            recurrence="monthly",
            due_date="2026-12-05T18:29:59.000Z",
        ),
    )
    work = create_item(a.session, ItemCreate(bucket="work", title="Cloud adapters"))
    assert (await eng_a.sync_once()).pushed
    b = manager(tmp_path / "B")
    b.import_vault(a.export_bytes(), mk)
    eng_b = SyncEngine(b, make_provider(b), sleep=no_sleep)
    assert (await eng_b.sync_once()).status == SyncStatus.SYNCED

    pay_item(a.session, bill["id"], method="Card")
    ingest_attachment(
        a.session,
        bill["id"],
        "receipt.pdf",
        "application/pdf",
        b"receipt " * 500,
        limit_bytes=1 << 24,
    )
    patch_item(b.session, work["id"], ItemPatch(status="in_progress"))
    create_item(b.session, ItemCreate(bucket="win", title="Drive sync works", status="done"))
    for eng in (eng_a, eng_b, eng_a):
        r = await eng.sync_once()
        assert r.status == SyncStatus.SYNCED, r.message
    assert dump(a) == dump(b)
    assert len(list_items(a.session)) == 3
    return a, b


# ---- keyring & config isolation ---------------------------------------------------
def test_credential_store_roundtrip(memory_keyring):
    store = CredentialStore()
    store.set("s3", "vault-1", {"access_key_id": "AK", "secret_access_key": "SK"})
    assert store.get("s3", "vault-1") == {"access_key_id": "AK", "secret_access_key": "SK"}
    assert ("lifevault", "s3:vault-1") in memory_keyring.store
    store.update("s3", "vault-1", secret_access_key="SK2")
    assert store.get("s3", "vault-1")["secret_access_key"] == "SK2"
    store.delete("s3", "vault-1")
    store.delete("s3", "vault-1")  # idempotent
    assert store.get("s3", "vault-1") is None


def test_insecure_keyring_is_refused():
    keyring.set_keyring(fail_backend.Keyring())
    with pytest.raises(CredentialStoreUnavailable, match="credential store"):
        CredentialStore().set("s3", "v", {"secret_access_key": "x"})


def test_provider_config_rejects_secrets_and_stays_local(tmp_path):
    m = manager(tmp_path)
    mk = m.create()
    with pytest.raises(ValueError, match="keyring"):
        save_provider_config(m.session, "s3", {"bucket": "b", "secret_access_key": "oops"})
    save_provider_config(m.session, "s3", {"bucket": "b", "region": "eu-west-1"})
    assert load_provider_config(m.session) == ("s3", {"bucket": "b", "region": "eu-west-1"})
    blob = m.export_bytes()
    header, _ = container.parse_header(blob)
    dek = keyslots.unwrap_with_master_key(header, masterkey.decode(mk))
    from app.db.connection import open_memory_db

    conn = open_memory_db(container.open_payload(blob, bytes(dek)))
    assert conn.execute("SELECT count(*) FROM sync_provider_config").fetchone()[0] == 0
    m.lock()
    m.unlock(master_key=mk)  # survives lock/unlock (persisted in the encrypted mirror)
    assert load_provider_config(m.session)[0] == "s3"


# ---- S3 -------------------------------------------------------------------------------
@pytest.fixture
def s3_bucket():
    with mock_aws():
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=BUCKET)
        yield


def s3_provider(prefix="vaults/me") -> S3Provider:
    return S3Provider(
        bucket=BUCKET,
        prefix=prefix,
        region="us-east-1",
        access_key_id=AWS_KEY_ID,
        secret_access_key=AWS_SECRET,
    )


async def test_s3_conditional_semantics_and_headers(s3_bucket):
    p = s3_provider()
    sent: list[dict] = []
    p._client.meta.events.register(
        "before-send.s3.PutObject",
        lambda request, **_: sent.append(
            {k: v.decode() if isinstance(v, bytes) else v for k, v in request.headers.items()}
        ),
    )
    assert not (await p.stat("vault.pvault")).exists
    e1 = await p.upload_conditional("vault.pvault", b"one", None)
    assert sent[-1]["If-None-Match"] == "*" and "If-Match" not in sent[-1]
    with pytest.raises(PreconditionFailedError):
        await p.upload_conditional("vault.pvault", b"two", None)
    with pytest.raises(PreconditionFailedError):
        await p.upload_conditional("vault.pvault", b"two", "0" * 32)
    assert sent[-1]["If-Match"] == f'"{"0" * 32}"'
    e2 = await p.upload_conditional("vault.pvault", b"two", e1)
    assert sent[-1]["If-Match"] == f'"{e1}"'
    assert await p.download("vault.pvault") == (b"two", e2)
    meta = await p.stat("vault.pvault")
    assert meta.etag == e2 and meta.size_bytes == 3
    assert await p.list("") == ["vault.pvault"]
    keys = [o["Key"] for o in boto3.client("s3").list_objects_v2(Bucket=BUCKET)["Contents"]]
    assert keys == ["vaults/me/vault.pvault"]
    await p.delete("vault.pvault")
    assert not (await p.stat("vault.pvault")).exists


@pytest.mark.parametrize(
    "code, status, expected",
    [
        ("PreconditionFailed", 412, PreconditionFailedError),
        ("ConditionalRequestConflict", 409, PreconditionFailedError),
        ("AccessDenied", 403, ProviderAuthError),
        ("InvalidAccessKeyId", 403, ProviderAuthError),
        ("SlowDown", 503, ProviderUnavailable),
    ],
)
async def test_s3_error_mapping(code, status, expected):
    client = boto3.client(
        "s3", region_name="us-east-1", aws_access_key_id="x", aws_secret_access_key="y"
    )
    p = S3Provider(bucket=BUCKET, access_key_id="x", secret_access_key="y", client=client)
    with Stubber(client) as stub:
        stub.add_client_error("put_object", service_error_code=code, http_status_code=status)
        with pytest.raises(expected):
            await p.upload_conditional("vault.pvault", b"x", "etag")


async def test_two_devices_converge_over_s3_with_keyring_secrets(
    s3_bucket, tmp_path, caplog, memory_keyring
):
    caplog.set_level(logging.DEBUG)
    creds = CredentialStore()

    def make(m: VaultManager):
        creds.set(
            "s3", m.session.vault_id, {"access_key_id": AWS_KEY_ID, "secret_access_key": AWS_SECRET}
        )
        config = {"bucket": BUCKET, "prefix": "lv", "region": "us-east-1"}
        save_provider_config(m.session, "s3", config)
        return build_provider("s3", config, creds=creds, vault_id=m.session.vault_id)

    a, b = await two_device_roundtrip(tmp_path, make)
    # Exactly one remote object: the single vault file (no per-attachment .pblob objects).
    keys = [o["Key"] for o in boto3.client("s3").list_objects_v2(Bucket=BUCKET)["Contents"]]
    assert keys == ["lv/vault.pvault"]
    # Secrets live only in the keyring.
    assert any(AWS_SECRET in v for v in memory_keyring.store.values())
    secret = AWS_SECRET.encode()
    for m in (a, b):
        image = m.session.serialize()
        assert secret not in image and AWS_KEY_ID.encode() not in image
        m.lock()
    for path in tmp_path.rglob("*"):
        if path.is_file():
            assert secret not in path.read_bytes(), path
    assert AWS_SECRET not in caplog.text


# ---- OAuth PKCE -------------------------------------------------------------------------
def test_pkce_authorization_url():
    flows = OAuthFlows()
    url = flows.start(
        GOOGLE,
        client_id="cid.apps.googleusercontent.com",
        client_secret=None,
        redirect_uri="http://127.0.0.1:8765/api/sync/oauth/callback",
        vault_id="v",
    )
    q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
    assert url.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
    assert q["scope"] == "https://www.googleapis.com/auth/drive.appdata"  # appdata only
    assert q["code_challenge_method"] == "S256" and q["response_type"] == "code"
    assert q["redirect_uri"].startswith("http://127.0.0.1:")
    pending = flows.take(q["state"])
    assert b64url(hashlib.sha256(pending.verifier.encode()).digest()) == q["code_challenge"]
    assert 43 <= len(pending.verifier) <= 128
    with pytest.raises(ProviderAuthError):
        flows.take(q["state"])  # single use
    ms = flows.start(
        MICROSOFT,
        client_id="x",
        client_secret=None,
        redirect_uri="http://127.0.0.1/cb",
        vault_id="v",
    )
    scopes = parse_qs(urlparse(ms).query)["scope"][0].split()
    assert scopes == ["Files.ReadWrite.AppFolder", "offline_access"]


@respx.mock
async def test_code_exchange_stores_only_refresh_token(memory_keyring):
    tokens = TokenServer()
    respx.post(GOOGLE.token_url).mock(side_effect=tokens)
    flows = OAuthFlows()
    url = flows.start(
        GOOGLE,
        client_id="cid",
        client_secret="installed-app-secret",
        redirect_uri="http://127.0.0.1:8765/cb",
        vault_id="vault-9",
    )
    pending = flows.take(parse_qs(urlparse(url).query)["state"][0])
    async with httpx.AsyncClient() as http:
        await exchange_code(http, pending, "good-code", CredentialStore())
        assert tokens.requests[0]["code_verifier"] == [pending.verifier]
        stored = CredentialStore().get("gdrive", "vault-9")
        assert stored == {"refresh_token": "refresh-1", "client_secret": "installed-app-secret"}
        assert not any("access-" in v for v in memory_keyring.store.values())
        bad = flows.take(
            parse_qs(
                urlparse(
                    flows.start(
                        GOOGLE,
                        client_id="cid",
                        client_secret=None,
                        redirect_uri="http://127.0.0.1/cb",
                        vault_id="v",
                    )
                ).query
            )["state"][0]
        )
        with pytest.raises(ProviderAuthError):
            await exchange_code(http, bad, "wrong-code", CredentialStore())


def connect_oauth(provider_id: str, m: VaultManager, tokens: TokenServer, http: httpx.AsyncClient):
    creds = CredentialStore()
    creds.set(provider_id, m.session.vault_id, {"refresh_token": tokens.current_refresh})
    save_provider_config(m.session, provider_id, {"client_id": "test-client"})
    return build_provider(
        provider_id,
        {"client_id": "test-client"},
        creds=creds,
        vault_id=m.session.vault_id,
        http=http,
    )


# ---- Google Drive ---------------------------------------------------------------------------
@respx.mock
async def test_two_devices_converge_over_google_drive(tmp_path):
    tokens = TokenServer()
    drive = FakeDrive(tokens)
    respx.post(GOOGLE.token_url).mock(side_effect=tokens)
    respx.route(host="www.googleapis.com").mock(side_effect=drive.handler)
    async with httpx.AsyncClient() as http:
        await two_device_roundtrip(tmp_path, lambda m: connect_oauth("gdrive", m, tokens, http))
    assert [f["name"] for f in drive.files.values()] == ["vault.pvault"]
    assert all(r.headers["Authorization"].startswith("Bearer access-") for r in drive.log)


@respx.mock
async def test_drive_conditional_checks_and_refresh(tmp_path):
    tokens = TokenServer()
    drive = FakeDrive(tokens)
    respx.post(GOOGLE.token_url).mock(side_effect=tokens)
    respx.route(host="www.googleapis.com").mock(side_effect=drive.handler)
    m = manager(tmp_path)
    m.create()
    async with httpx.AsyncClient() as http:
        p = connect_oauth("gdrive", m, tokens, http)
        r1 = await p.upload_conditional("vault.pvault", b"v1", None)
        with pytest.raises(PreconditionFailedError):
            await p.upload_conditional("vault.pvault", b"x", None)
        patches_before = sum(r.method == "PATCH" for r in drive.log)
        with pytest.raises(PreconditionFailedError):
            await p.upload_conditional("vault.pvault", b"x", "stale-rev")
        assert sum(r.method == "PATCH" for r in drive.log) == patches_before  # no write attempted
        r2 = await p.upload_conditional("vault.pvault", b"v2", r1)
        assert await p.download("vault.pvault") == (b"v2", r2)
        # Access token revoked server-side: one transparent refresh, then success.
        tokens.valid_access.clear()
        assert (await p.stat("vault.pvault")).etag == r2
        assert sum(f["grant_type"] == ["refresh_token"] for f in tokens.requests) == 2
        drive.fail_next_with = 503
        with pytest.raises(ProviderUnavailable):
            await p.stat("vault.pvault")


# ---- OneDrive --------------------------------------------------------------------------------
@respx.mock
async def test_two_devices_converge_over_onedrive(tmp_path):
    tokens = TokenServer(rotate=True)
    graph = FakeGraph(tokens)
    respx.post(MICROSOFT.token_url).mock(side_effect=tokens)
    respx.route(host="graph.microsoft.com").mock(side_effect=graph.handler)
    respx.route(host=FakeGraph.UPLOAD_HOST).mock(side_effect=graph.handler)
    async with httpx.AsyncClient() as http:
        a, _ = await two_device_roundtrip(
            tmp_path, lambda m: connect_oauth("onedrive", m, tokens, http)
        )
        # A rotated refresh token was written back to the keyring.
        assert (
            CredentialStore().get("onedrive", a.session.vault_id)["refresh_token"]
            == tokens.current_refresh
        )
    assert list(graph.files) == ["vault.pvault"]
    puts = [r for r in graph.log if r.method == "PUT" and r.url.host == "graph.microsoft.com"]
    assert puts[0].url.params["@microsoft.graph.conflictBehavior"] == "fail"
    assert all("If-Match" in r.headers for r in puts[1:])


@respx.mock
async def test_onedrive_preconditions_and_large_upload_session(tmp_path):
    tokens = TokenServer()
    graph = FakeGraph(tokens)
    respx.post(MICROSOFT.token_url).mock(side_effect=tokens)
    respx.route(host="graph.microsoft.com").mock(side_effect=graph.handler)
    respx.route(host=FakeGraph.UPLOAD_HOST).mock(side_effect=graph.handler)
    m = manager(tmp_path)
    m.create()
    async with httpx.AsyncClient() as http:
        p = connect_oauth("onedrive", m, tokens, http)
        e1 = await p.upload_conditional("vault.pvault", b"small", None)
        with pytest.raises(PreconditionFailedError):  # 409 nameAlreadyExists -> 412
            await p.upload_conditional("vault.pvault", b"again", None)
        with pytest.raises(PreconditionFailedError):
            await p.upload_conditional("vault.pvault", b"x", '"{OTHER},9"')
        big = os.urandom(12 * 1024 * 1024)  # > 4 MiB: resumable session, 10 MiB chunks
        with pytest.raises(PreconditionFailedError):
            await p.upload_conditional("vault.pvault", big, '"{OTHER},9"')
        e2 = await p.upload_conditional("vault.pvault", big, e1)
        data, etag = await p.download("vault.pvault")
        assert data == big and etag == e2
        chunks = [r for r in graph.log if r.url.host == FakeGraph.UPLOAD_HOST]
        assert len(chunks) == 2
        assert await p.list("") == ["vault.pvault"]
        await p.delete("vault.pvault")
        assert not (await p.stat("vault.pvault")).exists


@respx.mock
async def test_sync_engine_large_vault_over_onedrive(tmp_path):
    """End to end: a vault holding an incompressible 6 MiB attachment syncs via upload session."""
    tokens = TokenServer()
    graph = FakeGraph(tokens)
    respx.post(MICROSOFT.token_url).mock(side_effect=tokens)
    respx.route(host="graph.microsoft.com").mock(side_effect=graph.handler)
    respx.route(host=FakeGraph.UPLOAD_HOST).mock(side_effect=graph.handler)
    a = manager(tmp_path / "A")
    mk = a.create()
    item = create_item(a.session, ItemCreate(bucket="win", title="Big scan"))
    scan = os.urandom(6 * 1024 * 1024)
    att = ingest_attachment(
        a.session, item["id"], "scan.png", "image/png", scan, limit_bytes=1 << 25
    )
    async with httpx.AsyncClient() as http:
        eng = SyncEngine(a, connect_oauth("onedrive", a, tokens, http), sleep=no_sleep)
        assert (await eng.sync_once()).pushed
        b = manager(tmp_path / "B")
        b.import_vault(a.export_bytes(), mk)
        eng_b = SyncEngine(b, connect_oauth("onedrive", b, tokens, http), sleep=no_sleep)
        assert (await eng_b.sync_once()).status == SyncStatus.SYNCED
    assert any(r.url.host == FakeGraph.UPLOAD_HOST for r in graph.log)
    assert read_attachment(b.session, att["id"])[1] == scan
