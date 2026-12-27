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


def known_device_mark(username: str, config: Mapping[str, object]) -> str:
    """Kept by a browser after a sign-in, for the normalized `username`. It signs nobody in: a sign-in with it sends
    no email about a new device, and counts its wrong passwords apart from those of strangers."""
    policy = config["hmac"]
    digest = keyed_bucket_digest(
        secret=str(policy["secret"]).encode("utf-8"), key_version=policy["key_version"],
        domain=_DOMAIN, normalized_value=username,
    ).digest
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def attempts_name(username: str, known_device: bool) -> str:
    """Whose wrong passwords and codes are counted together: guesses from elsewhere never lock a person out of a browser
    they already signed in with. No username holds the separator."""
    return f"{username}|known-device" if known_device else username


def is_known_device(mark: object, username: str, config: Mapping[str, object]) -> bool:
    if not isinstance(mark, str) or not mark.isascii():
        return False
    return any(hmac.compare_digest(mark, known_device_mark(username, policy)) for policy in accepted_hmac_configs(config))
