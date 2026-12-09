from __future__ import annotations

import json
import struct
import uuid

import pytest

from app.crypto import container, keyslots, masterkey
from app.db.connection import open_memory_db
from app.errors import (
    AuthenticationFailed,
    ContainerFormatError,
    MasterKeyFormatError,
    WrongKeyError,
)

REJECTIONS = (ContainerFormatError, AuthenticationFailed, WrongKeyError)


def sample_image() -> bytes:
    conn = open_memory_db()
    conn.execute("INSERT INTO sync_state (id, vault_id, device_id) VALUES (1, 'v', 'd')")
    image = conn.serialize()
    conn.close()
    return image


@pytest.fixture(scope="module")
def vault():
    vault_id = str(uuid.uuid4())
    mk_bytes, mk_text = masterkey.generate()
    dek = keyslots.new_dek()
    slots = [keyslots.make_master_slot(dek, mk_bytes, vault_id)]
    image = sample_image()
    raw = container.build(
        vault_id=vault_id, rev=7, key_slots=slots, dek=bytes(dek), sqlite_image=image
    )
    return {
        "vault_id": vault_id,
        "mk": mk_text,
        "dek": bytes(dek),
        "image": image,
        "raw": raw,
        "slots": slots,
    }


def full_open(raw: bytes, mk_text: str) -> bytes:
    header, _ = container.parse_header(raw)
    dek = keyslots.unwrap_with_master_key(header, masterkey.decode(mk_text))
    return container.open_payload(raw, bytes(dek))


# ---- Master Key -------------------------------------------------------------
def test_master_key_format():
    key, text = masterkey.generate()
    groups = text.split("-")
    assert groups[0] == "LVK1"
    assert all(len(g) == 4 for g in groups[1:-1]) and len(groups[-1]) == 3
    assert len("".join(groups[1:])) == 55
    assert masterkey.decode(text) == key
    assert masterkey.decode(text.lower()) == key  # case-insensitive
    assert masterkey.decode("  " + text.replace("-", " - ") + "\n") == key  # whitespace tolerant
    assert masterkey.decode("LVK1" + "".join(groups[1:])) == key  # hyphens optional


@pytest.mark.parametrize("seed", [b"lifevault-a", b"lifevault-c", b"lifevault-d"])
def test_every_single_char_typo_fails_checksum(seed):
    """Every possible 1-character substitution is rejected.

    Fixed keys keep this deterministic: a 16-bit checksum misses a random substitution
    with probability 2^-16, so random keys would make the exhaustive check flaky.
    """
    import hashlib

    key = hashlib.sha256(seed).digest()
    text = masterkey.encode(key)
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
    tried = 0
    for pos, ch in enumerate(text):
        if pos < 5 or ch == "-":
            continue
        for repl in alphabet:
            if repl == ch:
                continue
            tried += 1
            with pytest.raises(MasterKeyFormatError):
                masterkey.decode(text[:pos] + repl + text[pos + 1 :])
    assert tried == 55 * 31


def test_rare_checksum_collision_still_fails_cleanly():
    """The spec's 2-byte checksum misses ~1 in 65,536 typos (seed 'lifevault-b', pos 56
    R->C is one). Such a typo is a *different* key, so unwrapping fails with WrongKeyError."""
    import hashlib

    key = hashlib.sha256(b"lifevault-b").digest()
    text = masterkey.encode(key)
    typo = text[:56] + "C" + text[57:]
    assert text[56] == "R"
    assert masterkey.decode(typo) != key  # passes the checksum by coincidence...
    vault_id = str(uuid.uuid4())
    dek = keyslots.new_dek()
    raw = container.build(
        vault_id=vault_id,
        rev=0,
        dek=bytes(dek),
        sqlite_image=b"x",
        key_slots=[keyslots.make_master_slot(dek, key, vault_id)],
    )
    with pytest.raises(WrongKeyError):  # ...but still cannot open anything
        full_open(raw, typo)


def test_last_character_padding_bits_are_checked():
    key = bytes(32)
    text = masterkey.encode(key)
    assert masterkey.decode(text) == key
    last = text[-1]
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
    same_data = [
        c for c in alphabet if c != last and alphabet.index(c) >> 3 == alphabet.index(last) >> 3
    ]
    assert same_data  # these differ only in the 3 ignored bits
    for c in same_data:
        with pytest.raises(MasterKeyFormatError):
            masterkey.decode(text[:-1] + c)


@pytest.mark.parametrize(
    "bad, msg",
    [
        ("", "start with"),
        ("LVK2-AAAA", "start with"),
        ("LVK1-AAAA", "characters"),
        ("LVK1-" + "A" * 54 + "1", "invalid characters"),
        ("LVK1-" + "A" * 56, "characters"),
    ],
)
def test_master_key_rejections(bad, msg):
    with pytest.raises(MasterKeyFormatError, match=msg):
        masterkey.decode(bad)


# ---- Container ----------------------------------------------------------------
def test_round_trip(vault):
    assert full_open(vault["raw"], vault["mk"]) == vault["image"]
    header, prefix_len = container.parse_header(vault["raw"])
    assert header.vault_id == vault["vault_id"] and header.rev == 7
    raw = vault["raw"]
    assert raw[:6] == b"PVLT\x00\x02"
    assert struct.unpack(">H", raw[6:8])[0] == 1
    (n,) = struct.unpack(">I", raw[8:12])
    assert prefix_len == 12 + n
    hdr = json.loads(raw[12 : 12 + n])
    assert hdr["cipher"] == "xchacha20-poly1305" and hdr["compression"] == "zstd"
    assert raw[12 : 12 + n] == container.canonical_json(hdr)  # canonical encoding


def test_fresh_payload_nonce_every_build(vault):
    kw = dict(
        vault_id=vault["vault_id"],
        rev=1,
        key_slots=vault["slots"],
        dek=vault["dek"],
        sqlite_image=vault["image"],
    )
    a, b = container.build(**kw), container.build(**kw)
    assert container.parse_header(a)[0].payload_nonce != container.parse_header(b)[0].payload_nonce
    assert a[-64:] != b[-64:]


def test_flipping_any_bit_anywhere_fails(vault):
    raw = vault["raw"]
    for offset in range(len(raw)):
        tampered = bytearray(raw)
        tampered[offset] ^= 1 << (offset % 8)
        tampered = bytes(tampered)
        with pytest.raises(REJECTIONS):
            full_open(tampered, vault["mk"])
        # Even holding the real DEK, a changed header or ciphertext must not authenticate.
        with pytest.raises((ContainerFormatError, AuthenticationFailed)):
            container.open_payload(tampered, vault["dek"])


def test_header_change_with_valid_json_fails_aead(vault):
    raw = vault["raw"]
    header, prefix_len = container.parse_header(raw)
    obj = json.loads(raw[12:prefix_len])
    obj["rev"] = 999  # still a perfectly valid header
    new_header = container.canonical_json(obj)
    forged = (
        b"PVLT\x00\x02" + struct.pack(">HI", 1, len(new_header)) + new_header + raw[prefix_len:]
    )
    assert container.parse_header(forged)[0].rev == 999
    with pytest.raises(AuthenticationFailed):
        container.open_payload(forged, vault["dek"])


@pytest.mark.parametrize("cut", [0, 5, 11, 40, -1, -16])
def test_truncated_files_fail(vault, cut):
    with pytest.raises(REJECTIONS):
        full_open(vault["raw"][:cut], vault["mk"])


def test_trailing_garbage_fails(vault):
    with pytest.raises(AuthenticationFailed):
        full_open(vault["raw"] + b"\x00", vault["mk"])


def test_wrong_but_valid_master_key(vault):
    _, other = masterkey.generate()
    with pytest.raises(WrongKeyError):
        full_open(vault["raw"], other)


def test_typo_fails_before_decryption(vault, monkeypatch):
    calls = []
    monkeypatch.setattr(keyslots, "_unwrap", lambda *a: calls.append(a))
    text = vault["mk"]
    typo = text[:10] + ("A" if text[10] != "A" else "B") + text[11:]
    with pytest.raises(MasterKeyFormatError):
        full_open(vault["raw"], typo)
    assert calls == []


def test_not_a_vault_and_wrong_version():
    with pytest.raises(ContainerFormatError, match="not a LifeVault"):
        container.parse_header(b"SQLite format 3\x00" + b"\x00" * 100)
    with pytest.raises(ContainerFormatError, match="version"):
        container.parse_header(b"PVLT\x00\x01" + b"\x00" * 100)


def test_hostile_argon2_params_rejected(vault):
    slot = keyslots.make_passphrase_slot(vault["dek"], "pw", {"t": 1, "m": 8192, "p": 1})
    slot["params"]["m"] = 64 * 1024 * 1024  # 64 GiB
    with pytest.raises(ContainerFormatError, match="out of range"):
        container.build(
            vault_id=vault["vault_id"],
            rev=0,
            key_slots=[vault["slots"][0], slot],
            dek=vault["dek"],
            sqlite_image=b"x",
        )


def test_passphrase_slot(vault):
    slot = keyslots.make_passphrase_slot(vault["dek"], "correct horse ☃")
    assert slot["params"] == {"t": 3, "m": 65536, "p": 4}
    slots = [*vault["slots"], slot]
    raw = container.build(
        vault_id=vault["vault_id"], rev=0, key_slots=slots, dek=vault["dek"], sqlite_image=b"abc"
    )
    header, _ = container.parse_header(raw)
    # NFC normalisation: a decomposed equivalent still unlocks
    dek = keyslots.unwrap_with_passphrase(header, "correct horse ☃")
    assert container.open_payload(raw, bytes(dek)) == b"abc"
    with pytest.raises(WrongKeyError):
        keyslots.unwrap_with_passphrase(header, "wrong")


def test_master_slot_bound_to_vault_id(vault):
    """HKDF salt = vault_id: the same Master Key does not unwrap another vault's slot."""
    header, _ = container.parse_header(vault["raw"])
    other = container.Header(str(uuid.uuid4()), 0, header.payload_nonce, header.key_slots)
    with pytest.raises(WrongKeyError):
        keyslots.unwrap_with_master_key(other, masterkey.decode(vault["mk"]))
