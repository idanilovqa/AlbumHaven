"""What the app says about the device a person signs in on, and whether that device signed in before."""

from __future__ import annotations

import base64
from collections.abc import Mapping
import hmac

from music_app.services.auth_tokens import accepted_hmac_configs, keyed_bucket_digest

KNOWN_DEVICE_COOKIE = "__Host-album_haven_known_device"
KNOWN_DEVICE_SECONDS = 365 * 24 * 60 * 60
_DOMAIN = "known-device"


def device_label(user_agent: object) -> str:
    normalized = user_agent.casefold() if isinstance(user_agent, str) else ""
    for marker, label in (
        ("ipad", "iPad"),
        ("iphone", "iPhone"),
        ("android", "Android"),
        ("windows", "Windows"),
        ("macintosh", "Mac"),
        ("linux", "Linux"),
    ):
        if marker in normalized:
            return label
    return "Unknown browser"


def known_device_mark(account_id: int, config: Mapping[str, object]) -> str:
    """Kept by a browser after a sign-in. It opens nothing: without it, a sign-in only sends an email."""
    policy = config["hmac"]
    digest = keyed_bucket_digest(
        secret=str(policy["secret"]).encode("utf-8"), key_version=policy["key_version"],
        domain=_DOMAIN, normalized_value=str(account_id),
    ).digest
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def is_known_device(mark: object, account_id: int, config: Mapping[str, object]) -> bool:
    if not isinstance(mark, str) or not mark.isascii():
        return False
    return any(hmac.compare_digest(mark, known_device_mark(account_id, policy)) for policy in accepted_hmac_configs(config))
