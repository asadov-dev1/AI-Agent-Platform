"""Authenticated streaming encryption for backup artifacts.

Format (``AIBK1``):  magic(5) | scrypt salt(16) | nonce prefix(4) | chunks...
Each chunk is AES-256-GCM over up to 1 MiB; its nonce is prefix||counter(8)
and its AAD carries a "final chunk" flag, so a truncated, reordered, extended
or bit-flipped file fails authentication instead of decrypting to garbage.
The key is derived from a passphrase file with scrypt (the passphrase is
never an argument or environment value, so it cannot appear in ``ps`` or
logs). Streams, so multi-GB dumps never sit in memory or as plaintext on disk.

    python -m app.maintenance.backup_crypt encrypt --key-file K  < plain  > out.enc
    python -m app.maintenance.backup_crypt decrypt --key-file K  < in.enc > plain
    python -m app.maintenance.backup_crypt check   --key-file K  < in.enc      # exit 0 if authentic
    python -m app.maintenance.backup_crypt genkey  PATH                         # new random key file (0600)
    python -m app.maintenance.backup_crypt keyid   --key-file K                # non-secret key fingerprint

The key id (HMAC-SHA256 of a fixed label under the passphrase, 16 hex chars) is
recorded in each backup manifest so that, after rotation, the right key for a
set can be identified without trial decryption. It reveals nothing usable about
the passphrase.
"""
import argparse
import hashlib
import hmac
import os
import struct
import sys
from pathlib import Path
from typing import BinaryIO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

MAGIC = b"AIBK1"
CHUNK = 1024 * 1024
TAG = 16
MIN_PASSPHRASE_BYTES = 24


class BackupCryptError(Exception):
    pass


def load_passphrase(path: str) -> bytes:
    p = Path(path)
    if not p.is_file():
        raise BackupCryptError("key file not found")
    if p.stat().st_mode & 0o077:
        raise BackupCryptError("key file must not be readable by group/others (chmod 600)")
    data = p.read_bytes().strip()
    if len(data) < MIN_PASSPHRASE_BYTES:
        raise BackupCryptError(f"key file must contain at least {MIN_PASSPHRASE_BYTES} bytes")
    return data


def key_id(passphrase: bytes) -> str:
    return hmac.new(passphrase, b"aiagent-backup-key-id-v1", hashlib.sha256).hexdigest()[:16]


def _derive(passphrase: bytes, salt: bytes) -> bytes:
    return Scrypt(salt=salt, length=32, n=2**15, r=8, p=1).derive(passphrase)


def _nonce(prefix: bytes, counter: int) -> bytes:
    return prefix + struct.pack(">Q", counter)


def _read_full(src: BinaryIO, n: int) -> bytes:
    buf = b""
    while len(buf) < n:
        part = src.read(n - len(buf))
        if not part:
            break
        buf += part
    return buf


def encrypt_stream(src: BinaryIO, dst: BinaryIO, passphrase: bytes) -> int:
    salt, prefix = os.urandom(16), os.urandom(4)
    aead = AESGCM(_derive(passphrase, salt))
    dst.write(MAGIC + salt + prefix)
    counter, total = 0, 0
    chunk = _read_full(src, CHUNK)
    while True:
        nxt = _read_full(src, CHUNK)  # one-chunk lookahead decides the final flag
        final = not nxt
        dst.write(aead.encrypt(_nonce(prefix, counter), chunk, b"\x01" if final else b"\x00"))
        total += len(chunk)
        counter += 1
        if final:
            return total
        chunk = nxt


def decrypt_stream(src: BinaryIO, dst: BinaryIO | None, passphrase: bytes) -> int:
    header = _read_full(src, len(MAGIC) + 16 + 4)
    if len(header) != len(MAGIC) + 20 or not header.startswith(MAGIC):
        raise BackupCryptError("not an encrypted backup (bad header)")
    salt, prefix = header[5:21], header[21:25]
    aead = AESGCM(_derive(passphrase, salt))
    counter, total = 0, 0
    chunk = _read_full(src, CHUNK + TAG)
    if not chunk:
        raise BackupCryptError("encrypted backup is empty/truncated")
    while True:
        nxt = _read_full(src, CHUNK + TAG)
        final = not nxt
        try:
            plain = aead.decrypt(_nonce(prefix, counter), chunk, b"\x01" if final else b"\x00")
        except InvalidTag as exc:
            raise BackupCryptError("authentication failed: wrong key, or the backup is corrupt/truncated/tampered") from exc
        if dst is not None:
            dst.write(plain)
        total += len(plain)
        counter += 1
        if final:
            return total
        chunk = nxt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("command", choices=["encrypt", "decrypt", "check", "genkey", "keyid"])
    parser.add_argument("path", nargs="?", help="genkey: where to write the new key file")
    parser.add_argument("--key-file")
    args = parser.parse_args(argv)
    try:
        if args.command == "genkey":
            if not args.path or Path(args.path).exists():
                raise BackupCryptError("genkey needs a PATH that does not exist yet")
            fd = os.open(args.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(os.urandom(48).hex().encode() + b"\n")
            print(f"key written to {args.path} (back it up OFFLINE; without it the backups are unrecoverable)", file=sys.stderr)
            return 0
        if not args.key_file:
            raise BackupCryptError("--key-file is required")
        pw = load_passphrase(args.key_file)
        if args.command == "keyid":
            print(key_id(pw))
            return 0
        src, dst = sys.stdin.buffer, sys.stdout.buffer
        if args.command == "encrypt":
            encrypt_stream(src, dst, pw)
        elif args.command == "decrypt":
            decrypt_stream(src, dst, pw)
        else:
            decrypt_stream(src, None, pw)
        dst.flush()
        return 0
    except BackupCryptError as exc:
        print(f"backup_crypt: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
