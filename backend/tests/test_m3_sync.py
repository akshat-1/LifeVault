from __future__ import annotations

import asyncio
import hashlib
from datetime import UTC, datetime

import pytest

from app.config import load_settings
from app.crypto import container
from app.db.repo_attachments import (
    ingest_attachment,
    list_attachments,
    read_attachment,
    soft_delete_attachment,
)
from app.db.repo_items import create_item, get_item, list_items, patch_item, soft_delete_item
from app.db.repo_payments import list_payments, pay_item
from app.models import ItemCreate, ItemPatch
from app.providers.base import PreconditionFailedError
from app.providers.local import LocalFolderProvider
from app.sync.engine import SyncEngine, SyncScheduler, SyncStatus
from app.sync.merge import merge_image
from app.sync.rollback import list_snapshots
from app.util.timeutil import FixedClock
from app.vault.lifecycle import VaultManager

T0 = datetime(2026, 12, 9, 4, 30, tzinfo=UTC)
TABLES = {
    "items": "id",
    "payment_history": "id",
    "attachments": "id",
    "attachment_blobs": "raw_sha256",
}
LIMIT = 25 << 20
RECEIPT = b"%PDF-1.4 receipt for December rent, paid via UPI " * 300


async def no_sleep(_: float) -> None:
    return None


def manager(path, clock) -> VaultManager:
    return VaultManager(
        load_settings(data_dir=path, persist_debounce_s=0.05, persist_max_delay_s=0.2), clock=clock
    )


def dump(m: VaultManager) -> dict[str, list[tuple]]:
    with m.session.read() as c:
        return {
            t: [tuple(r) for r in c.execute(f"SELECT * FROM {t} ORDER BY {k}")]
            for t, k in TABLES.items()
        }


def fts_ok(m: VaultManager) -> None:
    with m.session.read() as c:
        c.execute("INSERT INTO items_fts(items_fts) VALUES ('integrity-check')")


@pytest.fixture
def world(tmp_path):
    remote = tmp_path / "remote"
    remote.mkdir()
    clock_a, clock_b = FixedClock(T0), FixedClock(T0)
    a = manager(tmp_path / "A", clock_a)
    mk = a.create()
    provider = LocalFolderProvider(remote)
    eng_a = SyncEngine(a, provider, sleep=no_sleep)
    return {
        "tmp": tmp_path,
        "remote": remote,
        "a": a,
        "mk": mk,
        "clock_a": clock_a,
        "clock_b": clock_b,
        "provider": provider,
        "eng_a": eng_a,
    }


async def join_b(w) -> tuple[VaultManager, SyncEngine]:
    b = manager(w["tmp"] / "B", w["clock_b"])
    b.import_vault(w["a"].export_bytes(), w["mk"])  # cold-load on device B
    eng_b = SyncEngine(b, w["provider"], sleep=no_sleep)
    r = await eng_b.sync_once()
    assert r.status == SyncStatus.SYNCED
    return b, eng_b


async def test_two_offline_devices_converge(world):
    a, eng_a = world["a"], world["eng_a"]
    sa = a.session
    rent = create_item(
        sa,
        ItemCreate(
            bucket="bill",
            title="Rent",
            amount=18000,
            recurrence="monthly",
            due_date="2026-12-05T18:29:59.000Z",
        ),
    )
    work = create_item(sa, ItemCreate(bucket="work", title="Ship sync engine", priority="medium"))
    plan = create_item(sa, ItemCreate(bucket="plan", title="Goa trip"))
    r = await eng_a.sync_once()
    assert r.pushed and r.status == SyncStatus.SYNCED

    b, eng_b = await join_b(world)
    sb = b.session
    assert dump(b) == dump(a)

    # ---- both devices go offline and diverge ------------------------------
    world["clock_a"].advance(minutes=5)
    world["clock_b"].advance(minutes=7)
    paid = pay_item(sa, rent["id"], method="UPI", note="December")
    receipt_a = ingest_attachment(
        sa, rent["id"], "receipt.pdf", "application/pdf", RECEIPT, limit_bytes=LIMIT
    )

    patch_item(sb, work["id"], ItemPatch(priority="high", notes="Needs 412 retry tests"))
    win = create_item(sb, ItemCreate(bucket="win", title="Cold-load works", status="done"))
    soft_delete_item(sb, plan["id"])
    receipt_b = ingest_attachment(
        sb, work["id"], "same-receipt.pdf", "application/pdf", RECEIPT, limit_bytes=LIMIT
    )

    # ---- reconnect: A, then B, then A ---------------------------------------
    ra = await eng_a.sync_once()
    assert ra.pushed and not ra.pulled
    rb = await eng_b.sync_once()
    assert rb.pulled and rb.pushed and rb.status == SyncStatus.SYNCED
    ra2 = await eng_a.sync_once()
    assert ra2.pulled and not ra2.pushed and ra2.status == SyncStatus.SYNCED
    assert (await eng_a.sync_once()).attempts == 1  # steady state: nothing to do
    assert (await eng_b.sync_once()).status == SyncStatus.SYNCED

    # ---- deterministic convergence, zero data loss ---------------------------
    assert dump(a) == dump(b)
    for m in (a, b):
        s = m.session
        fts_ok(m)
        bill = get_item(s, rent["id"])
        assert bill["due_date"] == paid["item"]["due_date"] == "2027-01-05T18:29:59.000Z"
        assert [p["note"] for p in list_payments(s)] == ["December"]
        w = get_item(s, work["id"])
        assert w["priority"] == "high" and w["notes"] == "Needs 412 retry tests"
        assert get_item(s, win["id"])["status"] == "done"
        assert get_item(s, plan["id"], include_deleted=True)["deleted_at"] is not None
        assert [i["title"] for i in list_items(s, q="goa")] == []
        for att in (receipt_a, receipt_b):
            _, data = read_attachment(s, att["id"])
            assert hashlib.sha256(data).hexdigest() == hashlib.sha256(RECEIPT).hexdigest()
        with s.read() as c:
            assert c.execute("SELECT count(*) FROM attachment_blobs").fetchone()[0] == 1  # dedup
            assert c.execute("SELECT is_dirty FROM sync_state").fetchone()[0] == 0
    # Both devices keep their own identity.
    assert a.session.device_id != b.session.device_id


async def test_same_item_conflict_last_writer_wins(world):
    a, eng_a = world["a"], world["eng_a"]
    item = create_item(a.session, ItemCreate(bucket="work", title="Original"))
    edited_then_deleted = create_item(a.session, ItemCreate(bucket="plan", title="Contested"))
    await eng_a.sync_once()
    b, eng_b = await join_b(world)

    world["clock_a"].advance(seconds=10)
    world["clock_b"].advance(seconds=20)  # B's edit is later
    patch_item(a.session, item["id"], ItemPatch(title="From A"))
    patch_item(b.session, item["id"], ItemPatch(title="From B"))
    soft_delete_item(b.session, edited_then_deleted["id"])  # delete at t+20 ...
    world["clock_a"].advance(seconds=5)
    patch_item(
        a.session, edited_then_deleted["id"], ItemPatch(title="Edited at t+15")
    )  # ... beats edit

    for eng in (eng_b, eng_a, eng_b):
        await eng.sync_once()
    for m in (a, b):
        assert get_item(m.session, item["id"])["title"] == "From B"
        assert get_item(m.session, edited_then_deleted["id"], include_deleted=True)["deleted_at"]
    assert dump(a) == dump(b)


async def test_attachment_tombstone_wins(world):
    a, eng_a = world["a"], world["eng_a"]
    item = create_item(a.session, ItemCreate(bucket="work", title="Proof"))
    att = ingest_attachment(
        a.session, item["id"], "p.txt", "text/plain", b"proof", limit_bytes=LIMIT
    )
    await eng_a.sync_once()
    b, eng_b = await join_b(world)
    soft_delete_attachment(b.session, att["id"])
    patch_item(a.session, item["id"], ItemPatch(notes="touched"))
    await eng_a.sync_once()
    await eng_b.sync_once()
    await eng_a.sync_once()
    assert list_attachments(a.session, item["id"]) == list_attachments(b.session, item["id"]) == []
    assert dump(a) == dump(b)


async def test_412_conflict_retry_recovers(world):
    a, eng_a = world["a"], world["eng_a"]
    create_item(a.session, ItemCreate(bucket="work", title="Base"))
    await eng_a.sync_once()
    b, eng_b = await join_b(world)

    class RacingProvider(LocalFolderProvider):
        """Lets device B slip an upload in right before A's first conditional write."""

        raced = False

        async def upload_conditional(self, remote_path, data, expected_etag):
            if not self.raced:
                self.raced = True
                rb = await eng_b.sync_once()
                assert rb.pushed
            return await super().upload_conditional(remote_path, data, expected_etag)

    racing = RacingProvider(world["remote"])
    eng_a.provider = racing
    create_item(b.session, ItemCreate(bucket="work", title="B wrote during A's sync"))
    create_item(a.session, ItemCreate(bucket="work", title="A's change"))

    result = await eng_a.sync_once()
    assert racing.raced
    assert result.status == SyncStatus.SYNCED and result.pushed and result.pulled
    assert result.attempts == 2  # first upload hit 412, retry pulled, merged and won
    await eng_b.sync_once()
    titles = {i["title"] for i in list_items(b.session)}
    assert titles == {"Base", "B wrote during A's sync", "A's change"}
    assert dump(a) == dump(b)


async def test_412_retries_exhausted_keeps_data_queued(world):
    a, eng_a = world["a"], world["eng_a"]
    await eng_a.sync_once()

    class AlwaysConflict(LocalFolderProvider):
        uploads = 0

        async def upload_conditional(self, remote_path, data, expected_etag):
            self.uploads += 1
            raise PreconditionFailedError("someone else always wins")

    sleeps: list[float] = []

    async def record_sleep(d: float) -> None:
        sleeps.append(d)

    eng = SyncEngine(a, AlwaysConflict(world["remote"]), sleep=record_sleep)
    create_item(a.session, ItemCreate(bucket="work", title="Must not be lost"))
    result = await eng.sync_once()
    assert result.status == SyncStatus.CONFLICT_WARNING and result.attempts == 4
    assert eng.provider.uploads == 4 and len(sleeps) == 3
    assert sleeps[0] < sleeps[-1]  # exponential backoff (with jitter)
    assert [i["title"] for i in list_items(a.session)] == ["Must not be lost"]
    with a.session.read() as c:
        assert c.execute("SELECT is_dirty FROM sync_state").fetchone()[0] == 1


async def test_offline_then_recovers(world, tmp_path):
    a = world["a"]
    missing = tmp_path / "usb-stick-not-mounted"
    eng = SyncEngine(a, LocalFolderProvider(missing), sleep=no_sleep)
    create_item(a.session, ItemCreate(bucket="work", title="Queued"))
    r = await eng.sync_once()
    assert r.status == SyncStatus.OFFLINE_QUEUED
    missing.mkdir()
    r = await eng.sync_once()
    assert r.status == SyncStatus.SYNCED and r.pushed
    assert (missing / "vault.pvault").exists()


async def test_dirty_flag_survives_lock_and_unlock(world):
    a, eng_a = world["a"], world["eng_a"]
    await eng_a.sync_once()
    create_item(a.session, ItemCreate(bucket="work", title="Written while offline"))
    a.lock()
    a.unlock(master_key=world["mk"])
    with a.session.read() as c:
        assert c.execute("SELECT is_dirty FROM sync_state").fetchone()[0] == 1
    r = await eng_a.sync_once()
    assert r.pushed and r.status == SyncStatus.SYNCED


async def test_refuses_foreign_or_tampered_remote(world, tmp_path):
    a, eng_a = world["a"], world["eng_a"]
    create_item(a.session, ItemCreate(bucket="work", title="Mine"))
    await eng_a.sync_once()
    remote_file = world["remote"] / "vault.pvault"
    good = remote_file.read_bytes()

    tampered = bytearray(good)
    tampered[-20] ^= 0x01
    remote_file.write_bytes(bytes(tampered))
    before = dump(a)
    r = await eng_a.sync_once()
    assert r.status == SyncStatus.ERROR and "rejected" in (r.message or "")
    assert dump(a) == before

    other = manager(tmp_path / "other", FixedClock(T0))
    other.create()
    remote_file.write_bytes(other.export_bytes())
    r = await eng_a.sync_once()
    assert r.status == SyncStatus.ERROR and "different vault" in (r.message or "")
    assert dump(a) == before


async def test_rollback_ring_keeps_five(world):
    a, eng_a = world["a"], world["eng_a"]
    await eng_a.sync_once()
    b, eng_b = await join_b(world)
    for i in range(8):
        create_item(a.session, ItemCreate(bucket="work", title=f"change {i}"))
        await eng_a.sync_once()
        r = await eng_b.sync_once()
        assert r.pulled
    snaps = list_snapshots(b.settings.rollback_dir)
    assert len(snaps) == 5
    for snap in snaps:  # encrypted copies, never plaintext
        raw = snap.read_bytes()
        assert raw.startswith(b"PVLT\x00\x02")
        container.parse_header(raw)
    assert len(list_items(b.session)) == 8


async def test_merge_is_idempotent(world):
    a = world["a"]
    create_item(a.session, ItemCreate(bucket="work", title="x"))
    image = a.session.serialize()
    stats = merge_image(a.session, image)
    assert not stats.changed
    assert merge_image(a.session, image).changed is False


async def test_debounced_scheduler_coalesces_writes(world):
    a = world["a"]

    class Counting(LocalFolderProvider):
        uploads = 0

        async def upload_conditional(self, remote_path, data, expected_etag):
            self.uploads += 1
            return await super().upload_conditional(remote_path, data, expected_etag)

    provider = Counting(world["remote"])
    eng = SyncEngine(a, provider, sleep=no_sleep)
    sched = SyncScheduler(eng, debounce=0.15, poll_interval=60)
    sched.start()
    try:
        for i in range(20):
            await asyncio.to_thread(
                create_item, a.session, ItemCreate(bucket="work", title=f"w{i}")
            )
            await asyncio.sleep(0.01)
        for _ in range(100):
            if provider.uploads:
                break
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.4)
    finally:
        await sched.stop()
    assert provider.uploads == 1
    assert eng.status == SyncStatus.SYNCED


async def test_local_folder_conditional_semantics(tmp_path):
    p = LocalFolderProvider(tmp_path)
    assert not (await p.stat("vault.pvault")).exists
    e1 = await p.upload_conditional("vault.pvault", b"one", None)
    with pytest.raises(PreconditionFailedError):
        await p.upload_conditional("vault.pvault", b"two", None)  # exists now
    with pytest.raises(PreconditionFailedError):
        await p.upload_conditional("vault.pvault", b"two", "stale")
    e2 = await p.upload_conditional("vault.pvault", b"two", e1)
    assert (await p.download("vault.pvault")) == (b"two", e2)
    assert (await p.stat("vault.pvault")).etag == e2
    assert await p.list("") == ["vault.pvault"]
    for bad in ("../escape", "/etc/passwd", "a/../../b"):
        with pytest.raises(ValueError):
            await p.stat(bad)
    await p.delete("vault.pvault")
    assert not (await p.stat("vault.pvault")).exists


@pytest.mark.parametrize("seed", [1, 2, 3, 4])
async def test_randomized_three_device_convergence(world, seed):
    import random

    rng = random.Random(seed)
    a, eng_a = world["a"], world["eng_a"]
    for i in range(3):
        create_item(
            a.session,
            ItemCreate(
                bucket="bill",
                title=f"bill{i}",
                amount=100 + i,
                recurrence=rng.choice(["none", "monthly"]),
                due_date="2026-12-20T18:29:59.000Z",
            ),
        )
    await eng_a.sync_once()
    b, eng_b = await join_b(world)
    c_clock = FixedClock(T0)
    c = manager(world["tmp"] / "C", c_clock)
    c.import_vault(a.export_bytes(), world["mk"])
    eng_c = SyncEngine(c, world["provider"], sleep=no_sleep)
    await eng_c.sync_once()
    devices = [(a, eng_a, world["clock_a"]), (b, eng_b, world["clock_b"]), (c, eng_c, c_clock)]

    def random_op(m: VaultManager) -> None:
        s = m.session
        live = list_items(s)
        op = rng.choice(["create", "patch", "patch", "delete", "pay", "attach", "unattach"])
        if op == "create" or not live:
            create_item(
                s,
                ItemCreate(
                    bucket=rng.choice(["work", "plan", "win"]), title=f"n{rng.random():.6f}"
                ),
            )
        elif op == "patch":
            patch_item(
                s,
                rng.choice(live)["id"],
                ItemPatch(title=f"p{rng.random():.6f}", priority=rng.choice(["low", "high"])),
            )
        elif op == "delete":
            soft_delete_item(s, rng.choice(live)["id"])
        elif op == "pay":
            bills = [i for i in live if i["bucket"] == "bill" and i["status"] != "done"]
            if bills:
                pay_item(s, rng.choice(bills)["id"])
        elif op == "attach":
            data = bytes([rng.randrange(4)]) * rng.randrange(1, 4000)  # frequent cross-device dupes
            ingest_attachment(s, rng.choice(live)["id"], "f.bin", None, data, limit_bytes=LIMIT)
        else:
            atts = [x for i in live for x in list_attachments(s, i["id"])]
            if atts:
                soft_delete_attachment(s, rng.choice(atts)["id"])

    for _ in range(60):
        m, eng, clock = rng.choice(devices)
        clock.advance(seconds=rng.randrange(0, 3))  # ties exercise the device_id tiebreak
        if rng.random() < 0.3:
            await eng.sync_once()
        else:
            random_op(m)
    for _ in range(2):
        for _, eng, _ in devices:
            assert (await eng.sync_once()).status == SyncStatus.SYNCED
    assert dump(a) == dump(b) == dump(c)
    for m, _, _ in devices:
        fts_ok(m)
