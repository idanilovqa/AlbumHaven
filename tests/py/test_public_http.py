from __future__ import annotations

import http.server
import socket
import ssl
import threading
import urllib.error
import urllib.request

import pytest

from music_app.services import public_http

REAL_CONNECT = public_http._connect


@pytest.fixture(autouse=True)
def real_guard(monkeypatch):
    monkeypatch.setattr(public_http, "_connect", REAL_CONNECT)
    monkeypatch.delenv(public_http.PRIVATE_HOSTS_ENV, raising=False)
    for name in ("http_proxy", "https_proxy", "all_proxy", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)


@pytest.fixture
def private_server():
    hits: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", f"http://localhost:{self.server.server_port}/secret")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", "6")
            self.end_headers()
            self.wfile.write(b"secret")

        def log_message(self, *_args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_port, hits
    server.shutdown()
    server.server_close()


def fetch(url: str) -> bytes:
    request = urllib.request.Request(url)
    with public_http.open_public_url(request, timeout=5, context=ssl.create_default_context()) as response:
        return response.read()


def resolve_to(monkeypatch, *addresses):
    monkeypatch.setattr(socket, "getaddrinfo", lambda _host, port, *_args, **_kwargs: [
        (socket.AF_INET6 if ":" in address else socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))
        for address in addresses
    ])


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "2130706433", "127.1"])
def test_a_private_host_is_never_connected_to(private_server, host):
    port, hits = private_server
    with pytest.raises(urllib.error.URLError):
        fetch(f"http://{host}:{port}/secret")
    assert hits == []


@pytest.mark.parametrize("address", [
    "10.0.0.5", "172.16.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1", "0.0.0.0", "224.0.0.1",
    "::1", "fe80::1", "fc00::1", "::ffff:127.0.0.1", "2002:7f00:1::",
])
def test_a_name_that_resolves_to_a_private_address_is_refused(monkeypatch, address):
    resolve_to(monkeypatch, address)
    with pytest.raises(urllib.error.URLError, match="not a public address"):
        fetch("http://covers.example/a.png")


def test_one_private_address_among_public_ones_refuses_the_host(monkeypatch):
    resolve_to(monkeypatch, "93.184.216.34", "127.0.0.1")
    with pytest.raises(urllib.error.URLError, match="not a public address"):
        fetch("http://covers.example/a.png")


def test_a_connection_names_the_protocol_it_speaks():
    """The Prog Mind's host answered 403 to every picture until the connection said so."""
    hello = ssl.MemoryBIO()
    connection = public_http.public_ssl_context().wrap_bio(ssl.MemoryBIO(), hello, server_hostname="covers.example")
    with pytest.raises(ssl.SSLWantReadError):
        connection.do_handshake()
    assert b"\x08http/1.1" in hello.read()


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_the_checked_address_is_the_one_connected_to(monkeypatch, scheme):
    connected = []

    def record(address, *_args):
        connected.append(address)
        raise ConnectionRefusedError

    resolve_to(monkeypatch, "93.184.216.34")
    monkeypatch.setattr(socket, "create_connection", record)
    with pytest.raises(urllib.error.URLError):
        fetch(f"{scheme}://covers.example/a.png")
    assert connected == [("93.184.216.34", 443 if scheme == "https" else 80)]


def test_a_redirect_to_a_private_host_is_refused(monkeypatch, private_server):
    port, hits = private_server
    monkeypatch.setenv(public_http.PRIVATE_HOSTS_ENV, f"127.0.0.1:{port}")
    with pytest.raises(urllib.error.URLError):
        fetch(f"http://127.0.0.1:{port}/redirect")
    assert hits == ["/redirect"]


def test_an_approved_private_host_and_port_is_reachable(monkeypatch, private_server):
    port, _hits = private_server
    monkeypatch.setenv(public_http.PRIVATE_HOSTS_ENV, f"mirror.example:80, 127.0.0.1:{port}")
    assert fetch(f"http://127.0.0.1:{port}/a") == b"secret"


@pytest.mark.parametrize("target", ["127.0.0.1:9", "localhost:9", "[::1]:9"])
def test_a_configured_proxy_is_not_asked_for_a_private_target(monkeypatch, private_server, target):
    port, hits = private_server
    monkeypatch.setenv("http_proxy", f"http://127.0.0.1:{port}")
    monkeypatch.setenv(public_http.PRIVATE_HOSTS_ENV, f"127.0.0.1:{port}")
    assert fetch("http://covers.example/a.png") == b"secret"
    with pytest.raises(urllib.error.URLError, match="not a public address"):
        fetch(f"http://{target}/secret")
    assert hits == ["http://covers.example/a.png"]


@pytest.mark.parametrize("url", ["file:///C:/Windows/win.ini", "ftp://covers.example/a.png", "data:image/png;base64,AA=="])
def test_only_http_and_https_are_opened(url):
    with pytest.raises(urllib.error.URLError):
        fetch(url)
