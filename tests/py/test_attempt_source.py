from __future__ import annotations

import ipaddress

import pytest

from music_app.routes.auth_asgi import _attempt_source


@pytest.mark.parametrize(("address", "source"), [
    ("203.0.113.7", "203.0.113.7"),
    ("::ffff:203.0.113.7", "203.0.113.7"),
    ("::1", "::1"),
    ("2001:db8:1:2:aaaa::1", "2001:db8:1:2::/64"),
    ("2001:db8:1:2:bbbb::9", "2001:db8:1:2::/64"),
    ("2001:db8:1:3::1", "2001:db8:1:3::/64"),
])
def test_attempts_from_one_connection_are_counted_together(address, source):
    assert _attempt_source(ipaddress.ip_address(address)) == source
