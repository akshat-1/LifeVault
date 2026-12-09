"""Vault lifecycle: create, unlock, lock, cold-load import, export, Master Key rotation.

Disk holds only ciphertext: ``vault.pvault`` (the local mirror, which also carries this
device's sync_state) plus the non-secret ``device.json``. The plaintext DB exists only in
memory while unlocked.
"""

from __future__ import annotations

import enum
import json
import logging
import shutil
import threading
import uuid
from collections.abc import Callable
from typing import Any

from app.config import Settings
from app.crypto import container, keyslots, masterkey
from app.crypto.container import Header
from app.db.connection import db_size_bytes, open_memory_db
from app.db.snapshot import strip_local_state
from app.errors import (
    AuthenticationFailed,
    ContainerFormatError,
    VaultLocked,
    VaultStateError,
)
from app.util.atomic import atomic_write_bytes
from app.util.timeutil import Clock, SystemClock, to_iso
from app.vault.persister import Persister
from app.vault.session import VaultSession

log = logging.getLogger(__name__)


class VaultState(enum.StrEnum):
    UNINITIALIZED = "uninitialized"
    LOCKED = "locked"
    UNLOCKED = "unlocked"


def _wipe(buf: bytearray | None) -> None:
    """Best effort: overwrite key material. CPython may still hold transient copies."""
    if buf is not None:
        for i in range(len(buf)):
            buf[i] = 0


class VaultManager:
    def __init__(self, settings: Settings, *, clock: Clock | None = None) -> None:
        self.settings = settings
        self.clock: Clock = clock or SystemClock()
        self._lock = threading.RLock()
        self._session: VaultSession | None = None
        self._dek: bytearray | None = None
        self._slots: list[dict[str, Any]] = []
        self._persister: Persister | None = None
        self.on_unlock: list[Callable[[VaultSession], None]] = []
        self.on_lock: list[Callable[[], None]] = []
        settings.data_dir.mkdir(parents=True, exist_ok=True)

    # ---- state ---------------------------------------------------------
    @property
    def state(self) -> VaultState:
        if self._session is not None:
            return VaultState.UNLOCKED
        if self.settings.mirror_path.exists():
            return VaultState.LOCKED
        return VaultState.UNINITIALIZED

    @property
    def session(self) -> VaultSession:
        s = self._session
        if s is None:
            raise VaultLocked("vault is locked")
        return s

    @property
    def dek(self) -> bytes:
        if self._dek is None:
            raise VaultLocked("vault is locked")
        return bytes(self._dek)

    @property
    def key_slots(self) -> list[dict[str, Any]]:
        return list(self._slots)

    def _read_mirror(self) -> bytes:
        try:
            return self.settings.mirror_path.read_bytes()
        except FileNotFoundError as exc:
            raise VaultStateError("no vault exists on this device") from exc

    def read_device_info(self) -> dict[str, Any]:
        path = self.settings.data_dir / "device.json"
        try:
            return dict(json.loads(path.read_text("utf-8")))
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    def status(self) -> dict[str, Any]:
        with self._lock:
            state = self.state
            info: dict[str, Any] = {
                "initialized": state != VaultState.UNINITIALIZED,
                "locked": state != VaultState.UNLOCKED,
                "vault_id": None,
                "rev": None,
                "has_passphrase_slot": False,
                "size_bytes": None,
                "size_warning": False,
            }
            if state == VaultState.UNINITIALIZED:
                return info
            try:
                header, _ = container.parse_header(self._read_mirror())
                info.update(
                    vault_id=header.vault_id,
                    rev=header.rev,
                    has_passphrase_slot=header.slot("passphrase") is not None,
                )
            except ContainerFormatError:
                info["error"] = "local vault file is unreadable"
            if self._session is not None:
                with self._session.read() as c:
                    size = db_size_bytes(c)
                info.update(
                    size_bytes=size,
                    size_warning=size > self.settings.db_warn_bytes,
                    has_passphrase_slot=any(s["type"] == "passphrase" for s in self._slots),
                )
            return info

    # ---- persistence ---------------------------------------------------
    def _write_device_json(self, vault_id: str, device_id: str) -> None:
        payload = json.dumps({"vault_id": vault_id, "device_id": device_id}, indent=2)
        atomic_write_bytes(self.settings.data_dir / "device.json", payload.encode("utf-8"))

    def _current_rev(self, s: VaultSession) -> int:
        with s.read() as c:
            return int(c.execute("SELECT last_rev FROM sync_state WHERE id = 1").fetchone()[0])

    def write_mirror(self) -> None:
        """Encrypt the full in-memory DB (incl. sync_state) to the local mirror."""
        with self._lock:
            s, dek = self.session, self.dek
            blob = container.build(
                vault_id=s.vault_id,
                rev=self._current_rev(s),
                key_slots=self._slots,
                dek=dek,
                sqlite_image=s.serialize(),
            )
            atomic_write_bytes(self.settings.mirror_path, blob)

    def flush(self) -> None:
        if self._persister is not None:
            self._persister.flush()

    @property
    def has_unsaved_changes(self) -> bool:
        """True while some committed write has not yet reached the encrypted mirror."""
        persister = self._persister
        return persister is not None and persister.dirty

    def _activate(self, session: VaultSession, dek: bytearray, slots: list[dict[str, Any]]) -> None:
        self._session, self._dek, self._slots = session, dek, list(slots)
        self._persister = Persister(
            self.write_mirror,
            debounce=self.settings.persist_debounce_s,
            max_delay=self.settings.persist_max_delay_s,
            outer_lock=self._lock,
        )
        session.on_persist.append(self._persister.mark_dirty)
        for hook in list(self.on_unlock):
            hook(session)

    # ---- lifecycle -----------------------------------------------------
    def create(self, passphrase: str | None = None) -> str:
        """Create a new vault; returns the LVK1 Master Key (shown to the user exactly once)."""
        with self._lock:
            if self.state != VaultState.UNINITIALIZED:
                raise VaultStateError("a vault already exists on this device")
            vault_id, device_id = str(uuid.uuid4()), str(uuid.uuid4())
            mk_bytes, mk_text = masterkey.generate()
            dek = keyslots.new_dek()
            slots = [keyslots.make_master_slot(dek, mk_bytes, vault_id)]
            if passphrase:
                slots.append(keyslots.make_passphrase_slot(dek, passphrase))
            session = VaultSession.create_new(
                vault_id, device_id, clock=self.clock, tz=self.settings.user_tz
            )
            self._activate(session, dek, slots)
            self.write_mirror()
            self._write_device_json(vault_id, device_id)
            return mk_text

    def unlock(self, *, master_key: str | None = None, passphrase: str | None = None) -> None:
        if (master_key is None) == (passphrase is None):
            raise ValueError("provide exactly one of master_key or passphrase")
        with self._lock:
            if self.state == VaultState.UNLOCKED:
                return
            raw = self._read_mirror()
            header, _ = container.parse_header(raw)
            if master_key is not None:
                dek = keyslots.unwrap_with_master_key(header, masterkey.decode(master_key))
            else:
                assert passphrase is not None
                dek = keyslots.unwrap_with_passphrase(header, passphrase)
            image = container.open_payload(raw, bytes(dek))
            session = VaultSession.from_image(image, clock=self.clock, tz=self.settings.user_tz)
            if session.vault_id != header.vault_id:
                session.close()
                raise AuthenticationFailed("vault file header and contents disagree")
            self._activate(session, dek, header.key_slots)

    def lock(self) -> None:
        with self._lock:
            if self._session is None:
                return
            for hook in list(self.on_lock):
                try:
                    hook()
                except Exception:
                    log.exception("on_lock hook failed")
            persister = self._persister
            if persister is not None:
                # Never lose writes: if the final flush fails (disk full, permissions) this
                # raises and the vault stays unlocked, data intact in memory.
                persister.flush()
                persister.close()
            self._session.close()
            self._session, self._persister = None, None
            _wipe(self._dek)
            self._dek, self._slots = None, []

    def import_vault(self, raw: bytes, master_key: str, *, replace: bool = False) -> None:
        """Cold-load a shared .pvault with only its Master Key, then unlock."""
        mk = masterkey.decode(master_key)  # checksum before anything else
        header, _ = container.parse_header(raw)
        dek = keyslots.unwrap_with_master_key(header, mk)
        image = container.open_payload(raw, bytes(dek))
        with self._lock:
            if self.state != VaultState.UNINITIALIZED:
                if not replace:
                    raise VaultStateError("a vault already exists here; pass replace=true")
                self.lock()
                self.settings.rollback_dir.mkdir(parents=True, exist_ok=True)
                stamp = to_iso(self.clock.now()).replace(":", "").replace(".", "")
                shutil.move(
                    str(self.settings.mirror_path),
                    str(self.settings.rollback_dir / f"replaced_{stamp}.pvault"),
                )
            conn = open_memory_db(image)
            device_id = str(uuid.uuid4())
            conn.execute("DELETE FROM sync_state")
            conn.execute(
                "INSERT INTO sync_state (id, vault_id, device_id, last_rev) VALUES (1, ?, ?, ?)",
                (header.vault_id, device_id, header.rev),
            )
            session = VaultSession(conn, clock=self.clock, tz=self.settings.user_tz)
            self._activate(session, dek, header.key_slots)
            self.write_mirror()
            self._write_device_json(header.vault_id, device_id)

    def export_bytes(self) -> bytes:
        """A shareable .pvault: current data, no device-local state, same key slots."""
        with self._lock:
            s = self.session
            return container.build(
                vault_id=s.vault_id,
                rev=self._current_rev(s),
                key_slots=self._slots,
                dek=self.dek,
                sqlite_image=strip_local_state(s.serialize()),
            )

    def rotate_master_key(self, *, rekey_dek: bool = False, passphrase: str | None = None) -> str:
        """Issue a new Master Key. With rekey_dek the data key changes too, so old shared
        copies of the key cannot open future versions; the passphrase slot is then re-made
        from `passphrase` (or dropped when none is given)."""
        with self._lock:
            s = self.session
            mk_bytes, mk_text = masterkey.generate()
            dek = keyslots.new_dek() if rekey_dek else bytearray(self.dek)
            slots = keyslots.replace_slot(
                self._slots, keyslots.make_master_slot(dek, mk_bytes, s.vault_id), "master_key"
            )
            if rekey_dek:
                pass_slot = keyslots.make_passphrase_slot(dek, passphrase) if passphrase else None
                slots = keyslots.replace_slot(slots, pass_slot, "passphrase")
            old_dek, old_slots = self._dek, self._slots
            self._dek, self._slots = dek, slots
            try:
                self.write_mirror()
            except BaseException:
                self._dek, self._slots = old_dek, old_slots
                raise
            if old_dek is not dek:
                _wipe(old_dek)
            return mk_text

    def set_passphrase(self, passphrase: str | None) -> None:
        """Add, change or (with None) remove the local passphrase slot."""
        with self._lock:
            new = keyslots.make_passphrase_slot(self.dek, passphrase) if passphrase else None
            self._slots = keyslots.replace_slot(self._slots, new, "passphrase")
            self.write_mirror()

    def header(self) -> Header:
        return container.parse_header(self._read_mirror())[0]
