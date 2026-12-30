"""Encryption of the secrets the app keeps in Postgres and must read back, such as a Last.fm session key.

The key lives outside the database (`ALBUM_HAVEN_SECRETS_KEY`), so a copy of the database alone gives none of them away.
"""

from __future__ import annotations

import base64
from collections.abc import Mapping
import hashlib
import hmac
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

CONFIG_KEY = "ALBUM_HAVEN_SECRETS_KEY"
SEALED_PREFIX = "sealed1:"
_NONCE_BYTES = 12


class StoredSecretUnavailable(RuntimeError):
    """An encrypted value that the configured key does not open."""


class SecretBox:
    """Seals values for one `purpose`. Each is bound to its `owner`, so a value moved to another row does not open."""

    def __init__(self, config: Mapping[str, object], purpose: str) -> None:
        secret = str(config.get(CONFIG_KEY) or "")
        self._key = hmac.new(secret.encode("utf-8"), purpose.encode("utf-8"), hashlib.sha256).digest() if secret else None
        self._cipher = AESGCM(self._key) if self._key else None

    @property
    def available(self) -> bool:
        return self._cipher is not None

    def digest(self, value: str, *, owner: str) -> bytes:
        """For a short secret that is only ever compared: a copy of the database alone cannot be searched for it."""
        if self._key is None:
            raise StoredSecretUnavailable(f"{CONFIG_KEY} is needed to check a stored code.")
        return hmac.new(self._key, f"digest:{owner}:{value}".encode("utf-8"), hashlib.sha256).digest()

    def seal(self, value: str, *, owner: str) -> str:
        """The value encrypted, or unchanged while the server has no key."""
        if self._cipher is None:
            return value
        nonce = os.urandom(_NONCE_BYTES)
        sealed = nonce + self._cipher.encrypt(nonce, value.encode("utf-8"), owner.encode("utf-8"))
        return SEALED_PREFIX + base64.urlsafe_b64encode(sealed).decode("ascii")

    def unseal(self, stored: str, *, owner: str) -> str:
        """The value of a stored text; one saved before the server had a key is returned as it is."""
        if not stored.startswith(SEALED_PREFIX):
            return stored
        if self._cipher is None:
            raise StoredSecretUnavailable(f"{CONFIG_KEY} is needed to read an encrypted value.")
        try:
            sealed = base64.urlsafe_b64decode(stored[len(SEALED_PREFIX):])
            return self._cipher.decrypt(sealed[:_NONCE_BYTES], sealed[_NONCE_BYTES:], owner.encode("utf-8")).decode("utf-8")
        except (InvalidTag, ValueError):
            raise StoredSecretUnavailable(f"{CONFIG_KEY} does not open an encrypted value.") from None
