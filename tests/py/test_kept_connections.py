"""Calls that follow each other to one server share a connection, shown on a small server of the test's own."""
from __future__ import annotations

import re
import socket
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from music_app.services import kept_connections, musicbrainz_http

BODY = b'{"id": "fixture"}'


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        self.connections, self.asked, self.agents, self.held = 0, [], [], threading.Event()
        super().__init__(("127.0.0.1", 0), _Handler)

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server_address[1]}"


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def setup(self):
        super().setup()
        self.server.connections += 1

    def do_GET(self):
        self.server.asked.append(self.path)
        self.server.agents.append(self.headers["User-Agent"])
        if self.path == "/slow":
            self.server.held.wait(5)
            self._answer(200, BODY)
        elif self.path == "/moved":
            self._answer(302, b"elsewhere", Location="/target")
        elif self.path == "/closing":  # Closed behind the client's back: the answer does not say so.
            self._answer(200, BODY)
            self.close_connection = True
        elif self.path == "/dropped":  # Taken, and never answered.
            self.close_connection = True
        elif self.path == "/chunks":
            self.send_response(200)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for part in (BODY[:5], BODY[5:], b""):
                self.wfile.write(b"%x\r\n%s\r\n" % (len(part), part))
        elif self.path == "/long":
            self._answer(200, b"member," * 50_000)
        else:
            self._answer(404 if self.path == "/missing" else 200, BODY)

    def _answer(self, status, body, **headers):
        self.send_response(status)
        for name, value in {"Content-Length": str(len(body)), **headers}.items():
            self.send_header(name, value)
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:  # The client had enough.
            self.close_connection = True

    def log_message(self, *_args):
        pass


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setattr(kept_connections, "_connect", socket.create_connection)
    monkeypatch.setattr(kept_connections, "_IDLE", {})
    monkeypatch.setattr(kept_connections, "_CLOSER", None)
    monkeypatch.setattr(musicbrainz_http, "_URL_CACHE", {})
    monkeypatch.setattr(musicbrainz_http, "_MIRROR_DOWN_UNTIL", 0.0)
    running = _Server()
    thread = threading.Thread(target=running.serve_forever, daemon=True)
    thread.start()
    yield running
    running.held.set()
    for connection, _since in kept_connections._IDLE.values():
        connection.close()
    running.shutdown()
    running.server_close()
    thread.join(5)


def _get(server, path, timeout=5.0):
    return musicbrainz_http.get_json(server.url + path, "AlbumHaven/Test", timeout=timeout)


def _until(condition):
    end = time.monotonic() + 5
    while not condition() and time.monotonic() < end:
        time.sleep(0.01)
    return condition()


def test_fifty_calls_use_one_connection(server):
    for number in range(50):
        assert _get(server, f"/{number}")[0] == {"id": "fixture"}
    assert (server.connections, len(server.asked), set(server.agents)) == (1, 50, {"AlbumHaven/Test"})


def test_an_error_a_redirect_and_a_chunked_answer_keep_the_connection(server):
    assert _get(server, "/missing")[1]["status"] == "http_404"
    assert _get(server, "/moved")[0] == {"id": "fixture"}
    assert _get(server, "/chunks")[0] == {"id": "fixture"}
    assert _get(server, "/1")[0] == {"id": "fixture"}
    assert server.asked == ["/missing", "/moved", "/target", "/chunks", "/1"] and server.connections == 1


def test_a_connection_the_server_closed_is_replaced_once(server):
    assert _get(server, "/closing")[0] and _get(server, "/1")[0]
    assert (server.connections, server.asked) == (2, ["/closing", "/1"])
    # The new connection meets the same end: that is the answer, not a third one.
    with pytest.raises(ConnectionResetError):
        kept_connections.open_url(urllib.request.Request(server.url + "/dropped"), timeout=5)
    assert (server.connections, server.asked[2:]) == (3, ["/dropped", "/dropped"])


def test_a_timeout_is_not_repeated_and_its_connection_not_used_again(server):
    assert _get(server, "/1")[0]
    assert _get(server, "/slow", timeout=0.3)[1]["status"] == "timeout"
    assert (server.connections, server.asked) == (1, ["/1", "/slow"])
    assert _get(server, "/2")[0] and server.connections == 2
    assert not musicbrainz_http.mirror_unavailable(server.url)


def test_the_time_limit_is_each_calls_own(server):
    assert _get(server, "/1", timeout=0.3)[0]
    threading.Timer(0.6, server.held.set).start()
    # Longer than the first call's limit: only this call's own counts.
    assert _get(server, "/slow", timeout=5)[0] == {"id": "fixture"} and server.connections == 1


def test_a_mirror_that_went_away_is_down_after_one_try(server, monkeypatch):
    assert _get(server, "/closing")[0]
    opened = []

    def refused(*args):
        opened.append(args)
        raise ConnectionRefusedError("refused")

    monkeypatch.setattr(kept_connections, "_connect", refused)
    assert _get(server, "/1")[1]["status"] == "mirror_unavailable"
    assert len(opened) == 1 and musicbrainz_http.mirror_unavailable(server.url)


def test_an_answer_not_read_to_its_end_closes_its_connection(server):
    count, transport = musicbrainz_http.count_json_matches(
        server.url + "/long", "AlbumHaven/Test", pattern=re.compile(b"member"), stop_at=5, chunk_size=1024)
    assert (count, transport["stopped_early"]) == (5, True) and not kept_connections._IDLE
    assert _get(server, "/1")[0] and server.connections == 2


def test_each_thread_has_its_own_connection(server):
    ready = threading.Barrier(3)

    def calls():
        for number in range(5):
            ready.wait(5)
            _get(server, f"/{threading.get_ident()}/{number}")

    threads = [threading.Thread(target=calls) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert (server.connections, len(server.asked)) == (3, 15)


def test_an_idle_connection_is_closed_without_another_call(server, monkeypatch):
    monkeypatch.setattr(kept_connections, "_IDLE_SECONDS", 0.1)
    assert _get(server, "/1")[0]
    [(connection, _since)] = kept_connections._IDLE.values()
    assert _until(lambda: connection.sock is None) and not kept_connections._IDLE
    assert _get(server, "/2")[0] and server.connections == 2


def test_through_a_proxy_a_call_opens_its_own_connection(server, monkeypatch):
    monkeypatch.setattr(kept_connections, "_opener", lambda: urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": server.url}), kept_connections._HTTPHandler))
    for number in range(2):
        request = urllib.request.Request(f"http://mirror.test/{number}")
        with kept_connections.open_url(request, timeout=5) as response:
            assert response.read() == BODY
    assert (server.connections, server.asked) == (2, ["http://mirror.test/0", "http://mirror.test/1"])
    assert not kept_connections._IDLE
