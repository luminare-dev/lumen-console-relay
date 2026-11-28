"""Encryption at rest and secret tokens.

Panel keys and push addresses are stored with AES-256-GCM. The key comes from RELAY_SECRET_KEY;
the database alone does not reveal them. The associated data binds each value to its row and
field, so a value copied into another row does not decrypt. Device tokens and pairing codes are
stored only as SHA-256 hashes: they are long random values, so a plain hash is enough.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

VERSION = b"\x01"
# Pairing codes: no 0/O, 1/I/L, so they can be read out and typed.
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


class DecryptError(Exception):
    pass


class Box:
    def __init__(self, key: bytes, old_key: bytes | None = None):
        if len(key) != 32:
            raise ValueError("key must be 32 bytes")
        self._aead = AESGCM(key)
        self._old = AESGCM(old_key) if old_key else None

    def seal(self, plaintext: str, context: str) -> bytes:
        nonce = os.urandom(12)
        return VERSION + nonce + self._aead.encrypt(nonce, plaintext.encode(), context.encode())

    def open(self, blob: bytes, context: str) -> str:
        if not blob or blob[:1] != VERSION or len(blob) < 1 + 12 + 16:
            raise DecryptError("unknown format")
        nonce, data = blob[1:13], blob[13:]
        for aead in (self._aead, self._old):
            if aead is None:
                continue
            try:
                return aead.decrypt(nonce, data, context.encode()).decode()
            except Exception:  # noqa: BLE001, S112 - InvalidTag; try the old key next
                continue
        raise DecryptError(f"cannot decrypt {context} (wrong RELAY_SECRET_KEY?)")


def new_key() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode().rstrip("=")


def token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def pairing_code(groups: int = 3, size: int = 4) -> str:
    """For example K7QM-XW3D-PA9T: 12 characters from 31, about 59 bits."""
    return "-".join("".join(secrets.choice(CODE_ALPHABET) for _ in range(size)) for _ in range(groups))


def normalize_code(code: str) -> str:
    cleaned = "".join(c for c in code.upper() if c.isalnum())
    return "-".join(cleaned[i:i + 4] for i in range(0, len(cleaned), 4))


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())
