"""The 6-digit codes of authenticator apps (RFC 6238: SHA-1, 30 seconds) and the recovery codes beside them."""

from __future__ import annotations

import base64
from datetime import datetime
import hashlib
import hmac
import secrets
from urllib.parse import quote, urlencode

APP_NAME = "Album Haven"
STEP_SECONDS = 30
RECOVERY_CODES = 10
# Without letters and digits that look alike.
_RECOVERY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def new_key() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii")


def setup_address(key: str, username: str) -> str:
    """What the QR picture holds. The app lists the account as "Album Haven" with the username."""
    label = quote(f"{APP_NAME}:{username}")
    return f"otpauth://totp/{label}?{urlencode({'secret': key, 'issuer': APP_NAME}, quote_via=quote)}"


def code_at(key: str, step: int) -> str:
    digest = hmac.new(base64.b32decode(key), step.to_bytes(8, "big"), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    return f"{(int.from_bytes(digest[offset:offset + 4], 'big') & 0x7FFFFFFF) % 1_000_000:06d}"


def accepted_step(key: str, code: str, now: datetime, *, after: int) -> int | None:
    """The 30-second step a code belongs to: this one or one on either side, and always later than `after`, the last
    step accepted, so a code never works twice."""
    current = int(now.timestamp()) // STEP_SECONDS
    matches = [step for step in (current - 1, current, current + 1) if hmac.compare_digest(code_at(key, step), code)]
    return next((step for step in matches if step > after), None)


def typed_code(value: object) -> str:
    """What a person typed, without the spaces and dashes codes are shown with."""
    text = value if isinstance(value, str) and len(value) <= 64 and value.isascii() else ""
    return "".join(text.split()).replace("-", "").upper()


def is_app_code(code: str) -> bool:
    return len(code) == 6 and code.isdecimal()


def new_recovery_codes() -> list[str]:
    half = lambda: "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(4))
    codes: set[str] = set()
    while len(codes) < RECOVERY_CODES:
        codes.add(f"{half()}-{half()}")
    return sorted(codes)
