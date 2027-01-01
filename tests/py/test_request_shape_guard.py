from __future__ import annotations

import asyncio

import pytest

from music_app.services.request_shape_guard import RequestShapeGuard


def send_through(headers, scope_type="http"):
    seen, sent = [], []

    async def app(scope, _receive, _send):
        seen.append(scope["headers"])

    async def receive():
        return {"type": "websocket.connect"} if scope_type == "websocket" else {"type": "http.request", "body": b""}

    async def send(message):
        sent.append(message)

    scope = {"type": scope_type, "method": "GET", "path": "/", "headers": headers}
    asyncio.run(RequestShapeGuard(app)(scope, receive, send))
    return seen, sent


@pytest.mark.parametrize("host", [
    b"music.example", b"music.example:5000", b"192.168.1.20:5000", b"[::1]:5000", b"my_pc", b"localhost",
])
def test_ordinary_hosts_pass(host):
    seen, sent = send_through([(b"host", host)])
    assert (len(seen), sent) == (1, [])


@pytest.mark.parametrize("hosts", [
    [b"x/static/a?"], [b"x/login?"], [b"music.example/static/"], [b"music.example#"], [b"user@music.example"],
    [b"music.example\\static"], [b"music.example:port"], [b""], [b"music.example", b"other.example"],
])
@pytest.mark.parametrize("scope_type", ["http", "websocket"])
def test_a_host_that_is_not_one_name_or_address_goes_no_further(hosts, scope_type):
    seen, sent = send_through([(b"host", host) for host in hosts], scope_type)
    assert seen == []
    expected = {"type": "websocket.close", "code": 1008} if scope_type == "websocket" else None
    assert sent[0] == expected if expected else sent[0]["status"] == 400


def test_a_long_range_list_is_ignored_and_a_player_range_is_kept():
    long_list = b"bytes=" + b",".join(b"%d-%d" % (n, n) for n in range(0, 9000, 2))
    host, plain = (b"host", b"music.example"), (b"range", b"bytes=100-")
    assert send_through([host, (b"range", long_list)])[0] == [[host]]
    assert send_through([host, plain])[0] == [[host, plain]]
