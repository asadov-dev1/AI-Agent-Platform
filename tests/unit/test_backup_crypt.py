"""Phase 15: backup encryption is authenticated, streaming and tamper-evident."""
import io
import os
import subprocess
import sys

import pytest

from app.maintenance import backup_crypt as bc

PW = b"correct horse battery staple 0123456789"


def _enc(data: bytes, pw=PW) -> bytes:
    out = io.BytesIO()
    bc.encrypt_stream(io.BytesIO(data), out, pw)
    return out.getvalue()


def _dec(blob: bytes, pw=PW) -> bytes:
    out = io.BytesIO()
    bc.decrypt_stream(io.BytesIO(blob), out, pw)
    return out.getvalue()


@pytest.mark.parametrize("size", [0, 1, 1000, bc.CHUNK - 1, bc.CHUNK, bc.CHUNK + 1, 3 * bc.CHUNK + 17])
def test_round_trip_across_chunk_boundaries(size):
    data = os.urandom(size)
    blob = _enc(data)
    assert _dec(blob) == data
    # A short plaintext occurs in random ciphertext by chance (one byte in
    # a ~50-byte blob: ~18%), so the leak check is only meaningful from 16 bytes.
    assert size < 16 or data not in blob


def test_ciphertext_is_randomised_and_plaintext_hidden():
    assert _enc(b"secret dump contents") != _enc(b"secret dump contents")
    assert b"secret dump" not in _enc(b"secret dump contents")


def test_wrong_key_bitflip_truncation_and_extension_are_rejected():
    blob = _enc(os.urandom(2 * bc.CHUNK + 5))
    with pytest.raises(bc.BackupCryptError):
        _dec(blob, b"another passphrase that is long enough!!")
    flipped = bytearray(blob); flipped[len(blob) // 2] ^= 1
    with pytest.raises(bc.BackupCryptError):
        _dec(bytes(flipped))
    with pytest.raises(bc.BackupCryptError):
        _dec(blob[: bc.CHUNK + 100])                      # truncated mid-stream
    with pytest.raises(bc.BackupCryptError):
        _dec(blob[: 25 + bc.CHUNK + bc.TAG])              # dropped trailing chunks (final flag mismatch)
    with pytest.raises(bc.BackupCryptError):
        _dec(blob + os.urandom(40))                       # appended garbage
    with pytest.raises(bc.BackupCryptError):
        _dec(b"not a backup at all, plainly....")


def test_key_file_must_be_private_and_long_enough(tmp_path):
    key = tmp_path / "k"
    key.write_bytes(PW)
    key.chmod(0o644)
    with pytest.raises(bc.BackupCryptError, match="chmod 600"):
        bc.load_passphrase(str(key))
    key.chmod(0o600)
    assert bc.load_passphrase(str(key)) == PW
    key.write_bytes(b"short")
    with pytest.raises(bc.BackupCryptError, match="at least"):
        bc.load_passphrase(str(key))


def test_cli_genkey_encrypt_decrypt_check(tmp_path):
    key = tmp_path / "backup.key"
    run = lambda *a, inp=b"": subprocess.run([sys.executable, "-m", "app.maintenance.backup_crypt", *a], input=inp, capture_output=True)
    assert run("genkey", str(key)).returncode == 0 and (key.stat().st_mode & 0o777) == 0o600
    assert run("genkey", str(key)).returncode == 1  # never overwrites an existing key
    enc = run("encrypt", "--key-file", str(key), inp=b"pg_dump bytes")
    assert enc.returncode == 0 and run("check", "--key-file", str(key), inp=enc.stdout).returncode == 0
    assert run("decrypt", "--key-file", str(key), inp=enc.stdout).stdout == b"pg_dump bytes"
    assert run("check", "--key-file", str(key), inp=enc.stdout[:-3]).returncode == 1


def test_key_id_is_stable_distinct_and_not_the_key(tmp_path):
    from app.maintenance.backup_crypt import key_id, main
    a, b = b"a" * 48, b"b" * 48
    assert key_id(a) == key_id(a) and key_id(a) != key_id(b)
    assert len(key_id(a)) == 16 and a.hex()[:16] != key_id(a)
    k = tmp_path / "k"
    assert main(["genkey", str(k)]) == 0
    assert main(["keyid", "--key-file", str(k)]) == 0
