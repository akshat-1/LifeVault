from __future__ import annotations

import hashlib
import os
import time
from datetime import UTC, datetime

import pytest

from app.config import load_settings
from app.crypto import container, keyslots, masterkey
from app.db.repo_attachments import ingest_attachment, read_attachment
from app.db.repo_items import create_item, list_items
from app.db.repo_payments import pay_item
from app.errors import (
    AuthenticationFailed,
    MasterKeyFormatError,
    VaultLocked,
    VaultStateError,
    WrongKeyError,
)
from app.models import ItemCreate
from app.util.timeutil import FixedClock
from app.vault import lifecycle
from app.vault.lifecycle import VaultManager, VaultState

NOW = datetime(2026, 12, 9, 4, 30, tzinfo=UTC)
TABLES = {
    "items": "id",
    "payment_history": "id",
    "attachments": "id",
    "attachment_blobs": "raw_sha256",
}


def manager(path, **overrides) -> VaultManager:
    overrides.setdefault("persist_debounce_s", 0.05)
    overrides.setdefault("persist_max_delay_s", 0.2)
    return VaultManager(load_settings(data_dir=path, **overrides), clock=FixedClock(NOW))


def dump(m: VaultManager) -> dict[str, list[tuple]]:
    with m.session.read() as c:
        return {
            t: [tuple(r) for r in c.execute(f"SELECT * FROM {t} ORDER BY {k}").fetchall()]
            for t, k in TABLES.items()
        }


def populate(m: VaultManager) -> dict[str, str]:
    s = m.session
    bill = create_item(
        s,
        ItemCreate(
            bucket="bill",
            title="Rent",
            amount=18000,
            recurrence="monthly",
            due_date="2026-12-05T18:29:59Z",
        ),
    )
    create_item(s, ItemCreate(bucket="work", title="Ship the encrypted vault", tags=["work"]))
    create_item(s, ItemCreate(bucket="win", title="Gave a talk", status="done"))
    pay_item(s, bill["id"], method="UPI")
    files = {"receipt.pdf": os.urandom(50_000), "note.txt": b"paid in full " * 4000}
    shas = {}
    for name, data in files.items():
        meta = ingest_attachment(s, bill["id"], name, None, data, limit_bytes=25 << 20)
        shas[meta["id"]] = hashlib.sha256(data).hexdigest()
    return shas


def test_create_unlock_lock_cycle(tmp_path):
    m = manager(tmp_path)
    assert m.state == VaultState.UNINITIALIZED
    mk = m.create()
    assert mk.startswith("LVK1-")
    assert m.state == VaultState.UNLOCKED
    create_item(m.session, ItemCreate(bucket="work", title="Hello"))
    m.lock()
    assert m.state == VaultState.LOCKED
    with pytest.raises(VaultLocked):
        _ = m.session
    with pytest.raises(VaultLocked):
        _ = m.dek
    status = m.status()
    assert status["initialized"] and status["locked"] and status["vault_id"]
    m.unlock(master_key=mk)
    assert [i["title"] for i in list_items(m.session)] == ["Hello"]
    with pytest.raises(VaultStateError):
        m.create()


def test_lock_wipes_dek_buffer(tmp_path):
    m = manager(tmp_path)
    m.create()
    buf = m._dek
    assert buf is not None and any(buf)
    m.lock()
    assert not any(buf)  # zeroed in place


def test_passphrase_unlock_and_errors(tmp_path):
    m = manager(tmp_path)
    mk = m.create(passphrase="hunter2")
    m.lock()
    with pytest.raises(WrongKeyError):
        m.unlock(passphrase="hunter3")
    _, other = masterkey.generate()
    with pytest.raises(WrongKeyError):
        m.unlock(master_key=other)
    typo = mk[:10] + ("A" if mk[10] != "A" else "B") + mk[11:]
    with pytest.raises(MasterKeyFormatError):
        m.unlock(master_key=typo)
    assert m.state == VaultState.LOCKED
    m.unlock(passphrase="hunter2")
    assert m.state == VaultState.UNLOCKED
    m.set_passphrase(None)
    m.lock()
    with pytest.raises(WrongKeyError, match="no passphrase"):
        m.unlock(passphrase="hunter2")
    m.unlock(master_key=mk)


def test_debounced_persistence(tmp_path):
    m = manager(tmp_path)
    mk = m.create()
    before = m.settings.mirror_path.read_bytes()
    create_item(m.session, ItemCreate(bucket="work", title="Debounced"))
    deadline = time.monotonic() + 3
    while m.settings.mirror_path.read_bytes() == before and time.monotonic() < deadline:
        time.sleep(0.02)
    assert m.settings.mirror_path.read_bytes() != before
    # Simulate a crash: drop the in-memory session without lock()/flush.
    m2 = manager(tmp_path)
    m2.unlock(master_key=mk)
    assert [i["title"] for i in list_items(m2.session)] == ["Debounced"]


def test_burst_of_writes_coalesces(tmp_path, monkeypatch):
    m = manager(tmp_path, persist_debounce_s=0.1, persist_max_delay_s=5)
    m.create()
    writes = []
    real = lifecycle.atomic_write_bytes
    monkeypatch.setattr(
        lifecycle, "atomic_write_bytes", lambda p, d: (writes.append(p), real(p, d))
    )
    for i in range(20):
        create_item(m.session, ItemCreate(bucket="work", title=f"t{i}"))
    time.sleep(0.5)
    assert len(writes) == 1


def test_lock_flushes_pending_writes(tmp_path):
    m = manager(tmp_path, persist_debounce_s=60, persist_max_delay_s=60)
    mk = m.create()
    create_item(m.session, ItemCreate(bucket="work", title="Not yet on disk"))
    m.lock()
    m.unlock(master_key=mk)
    assert [i["title"] for i in list_items(m.session)] == ["Not yet on disk"]


def test_failed_final_flush_keeps_vault_unlocked(tmp_path, monkeypatch):
    m = manager(tmp_path, persist_debounce_s=60, persist_max_delay_s=60)
    mk = m.create()
    create_item(m.session, ItemCreate(bucket="work", title="Precious"))

    def disk_full(path, data):
        raise OSError(28, "No space left on device")

    real = lifecycle.atomic_write_bytes
    monkeypatch.setattr(lifecycle, "atomic_write_bytes", disk_full)
    with pytest.raises(OSError):
        m.lock()
    assert m.state == VaultState.UNLOCKED
    monkeypatch.setattr(lifecycle, "atomic_write_bytes", real)
    m.lock()
    m.unlock(master_key=mk)
    assert [i["title"] for i in list_items(m.session)] == ["Precious"]


@pytest.mark.parametrize("source", ["export", "mirror"])
def test_cold_load_restores_everything(tmp_path, source):
    a = manager(tmp_path / "deviceA")
    mk = a.create(passphrase="pw")
    shas = populate(a)
    a.flush()
    expected = dump(a)
    a_device = a.session.device_id
    if source == "export":
        blob = a.export_bytes()
    else:
        a.lock()
        blob = a.settings.mirror_path.read_bytes()

    fresh = tmp_path / "brand-new-machine"
    assert not fresh.exists()
    b = manager(fresh)
    assert b.state == VaultState.UNINITIALIZED
    b.import_vault(blob, mk)
    assert b.state == VaultState.UNLOCKED
    assert dump(b) == expected  # 100% of items, payments, attachment rows and blobs
    for att_id, sha in shas.items():
        _, data = read_attachment(b.session, att_id)
        assert hashlib.sha256(data).hexdigest() == sha
    assert b.session.vault_id == container.parse_header(blob)[0].vault_id
    assert b.session.device_id != a_device  # fresh device identity
    with b.session.read() as c:
        row = c.execute("SELECT last_rev, provider_id, is_dirty FROM sync_state").fetchone()
    assert tuple(row) == (container.parse_header(blob)[0].rev, None, 0)
    # The cold-loaded device persists and re-opens on its own (incl. the passphrase slot).
    b.lock()
    b.unlock(passphrase="pw")
    assert dump(b) == expected


def test_export_carries_no_device_state(tmp_path):
    a = manager(tmp_path)
    mk = a.create()
    blob = a.export_bytes()
    header, _ = container.parse_header(blob)
    dek = keyslots.unwrap_with_master_key(header, masterkey.decode(mk))
    from app.db.connection import open_memory_db

    conn = open_memory_db(container.open_payload(blob, bytes(dek)))
    assert conn.execute("SELECT count(*) FROM sync_state").fetchone()[0] == 0


def test_import_refuses_to_clobber_and_replace_backs_up(tmp_path):
    a = manager(tmp_path / "a")
    mk_a = a.create()
    create_item(a.session, ItemCreate(bucket="work", title="From A"))
    blob = a.export_bytes()

    b = manager(tmp_path / "b")
    b.create()
    create_item(b.session, ItemCreate(bucket="work", title="Local B"))
    with pytest.raises(VaultStateError):
        b.import_vault(blob, mk_a)
    b.import_vault(blob, mk_a, replace=True)
    assert [i["title"] for i in list_items(b.session)] == ["From A"]
    backups = list((tmp_path / "b" / "rollbacks").glob("replaced_*.pvault"))
    assert len(backups) == 1


def test_import_bad_inputs(tmp_path):
    a = manager(tmp_path / "a")
    mk = a.create()
    blob = a.export_bytes()
    b = manager(tmp_path / "b")
    with pytest.raises(MasterKeyFormatError):
        b.import_vault(blob, mk[:10] + ("A" if mk[10] != "A" else "B") + mk[11:])
    _, other = masterkey.generate()
    with pytest.raises(WrongKeyError):
        b.import_vault(blob, other)
    tampered = bytearray(blob)
    tampered[-5] ^= 0x10
    with pytest.raises(AuthenticationFailed):
        b.import_vault(bytes(tampered), mk)
    assert b.state == VaultState.UNINITIALIZED
    assert not any((tmp_path / "b").glob("*.pvault"))


def test_rotation_without_rekey(tmp_path):
    m = manager(tmp_path)
    old = m.create(passphrase="pw")
    create_item(m.session, ItemCreate(bucket="work", title="Keep me"))
    new = m.rotate_master_key()
    assert new != old
    m.lock()
    with pytest.raises(WrongKeyError):
        m.unlock(master_key=old)
    m.unlock(master_key=new)
    assert [i["title"] for i in list_items(m.session)] == ["Keep me"]
    m.lock()
    m.unlock(passphrase="pw")  # passphrase slot kept as-is


def test_rotation_with_rekey(tmp_path):
    m = manager(tmp_path)
    old = m.create(passphrase="pw")
    old_file = m.settings.mirror_path.read_bytes()
    old_dek = keyslots.unwrap_with_master_key(
        container.parse_header(old_file)[0], masterkey.decode(old)
    )
    new = m.rotate_master_key(rekey_dek=True)  # no passphrase given -> slot dropped
    new_file = m.settings.mirror_path.read_bytes()
    with pytest.raises(WrongKeyError):
        keyslots.unwrap_with_master_key(container.parse_header(new_file)[0], masterkey.decode(old))
    # An old shared key (and the DEK it unwraps) cannot read the new data at all.
    with pytest.raises(AuthenticationFailed):
        container.open_payload(new_file, bytes(old_dek))
    m.lock()
    with pytest.raises(WrongKeyError, match="no passphrase"):
        m.unlock(passphrase="pw")
    m.unlock(master_key=new)
    m.rotate_master_key(rekey_dek=True, passphrase="pw2")
    m.lock()
    m.unlock(passphrase="pw2")


def test_no_plaintext_ever_on_disk(tmp_path):
    secret_title = "ZEBRA-SECRET-TITLE-7731"
    marker = b"ATTACHMENT-PLAINTEXT-MARKER "
    a = manager(tmp_path / "data")
    first_key = a.create(passphrase="pw")
    item = create_item(a.session, ItemCreate(bucket="work", title=secret_title, notes="private"))
    ingest_attachment(
        a.session, item["id"], "x.txt", "text/plain", marker * 10, limit_bytes=1 << 20
    )
    new_key = a.rotate_master_key()
    blob = a.export_bytes()
    a.lock()
    b = manager(tmp_path / "data2")
    b.import_vault(blob, new_key)
    b.lock()
    files = [p for root in ("data", "data2") for p in (tmp_path / root).rglob("*") if p.is_file()]
    assert files
    for path in files:
        content = path.read_bytes()
        assert b"SQLite format 3\x00" not in content, path
        assert secret_title.encode() not in content, path
        assert marker not in content, path
        for key in (first_key, new_key):
            assert key.encode() not in content, path
            assert masterkey.decode(key) not in content, path
