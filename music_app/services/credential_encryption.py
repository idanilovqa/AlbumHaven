"""Encryption of the provider credentials (sessions, tokens) the app stores in Postgres.

A stored value is ``enc:v1:<key id>:<Fernet token>``. The first of
ALBUM_HAVEN_CREDENTIAL_KEYS encrypts; the others, and the key derived from the
sign-in secret, only decrypt. Without ALBUM_HAVEN_CREDENTIAL_KEYS the derived key
encrypts, so an installation needs no new setting.
"""
from __future__ import annotations

import base64
from functools import lru_cache
import hashlib
import os

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

KEYS_ENV = "ALBUM_HAVEN_CREDENTIAL_KEYS"
_AUTH_SECRET_ENV = "ALBUM_HAVEN_AUTH_HMAC_SECRET"
_PREFIX = "enc:v1:"
_MINIMUM_SECRET_BYTES = 32


class CredentialEncryptionError(RuntimeError):
    """A credential cannot be encrypted or decrypted; the message never holds its value."""


def encrypt_credential(value: str) -> str:
    keyring = _current_keyring()
    key_id = next(iter(keyring))
    return f"{_PREFIX}{key_id}:{keyring[key_id].encrypt(value.encode('utf-8')).decode('ascii')}"


def decrypt_credential(stored: str) -> str:
    """The credential; a value stored before encryption is returned as it is."""
    if not stored.startswith(_PREFIX):
        return stored
    key_id, _, token = stored[len(_PREFIX):].partition(":")
    cipher = _current_keyring().get(key_id)
    if cipher is None:
        raise CredentialEncryptionError("A stored credential was encrypted with a key that is not configured.")
    try:
        return cipher.decrypt(token.encode("utf-8")).decode("utf-8")
    except InvalidToken:
        raise CredentialEncryptionError("A stored credential is damaged.") from None


def primary_key_prefix() -> str:
    """How every value encrypted with the current key starts."""
    return f"{_PREFIX}{next(iter(_current_keyring()))}:"


def _current_keyring() -> dict[str, Fernet]:
    return _keyring(os.environ.get(KEYS_ENV, ""), os.environ.get(_AUTH_SECRET_ENV, ""))


@lru_cache(maxsize=4)
def _keyring(dedicated: str, auth_secret: str) -> dict[str, Fernet]:
    """Ciphers by key id, the encrypting one first."""
    secrets = [item.strip() for item in dedicated.split(",")] if dedicated.strip() else []
    if any(len(secret.encode("utf-8")) < _MINIMUM_SECRET_BYTES for secret in secrets):
        raise CredentialEncryptionError(f"Each key in {KEYS_ENV} must contain at least 32 UTF-8 bytes.")
    if len(auth_secret.encode("utf-8")) >= _MINIMUM_SECRET_BYTES:
        secrets.append(auth_secret)
    if not secrets:
        raise CredentialEncryptionError(f"{KEYS_ENV} or {_AUTH_SECRET_ENV} is required to store credentials.")
    keyring: dict[str, Fernet] = {}
    for secret in secrets:
        key = HKDF(
            algorithm=hashes.SHA256(), length=32, salt=None, info=b"album-haven/provider-credentials/v1",
        ).derive(secret.encode("utf-8"))
        keyring.setdefault(hashlib.sha256(key).hexdigest()[:12], Fernet(base64.urlsafe_b64encode(key)))
    return keyring
