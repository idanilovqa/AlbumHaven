"""The AcoustID client against a server of its own on this computer: what it sends, what it makes of each answer."""
from __future__ import annotations

import gzip
import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from music_app.services.acoustid_client import AcoustIdClient

APP, USER = "made-up-app-key", "made-up-user-key"
FIRST, SECOND = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"
GROUP, ARTIST = "33333333-3333-4333-8333-333333333333", "44444444-4444-4444-8444-444444444444"
REFUSED = {"status": "error", "error": {"code": 14, "message": "too many requests"}}


class _Clock:
    def __init__(self):
        self.now, self.slept = 1000.0, []

    def sleep(self, seconds):
        self.slept.append(round(seconds, 3))
        self.now += seconds


@pytest.fixture
def service():
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            server.asked.append((self.path, dict(self.headers), body))
            status, answer, headers = server.answers.pop(0)
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(answer if isinstance(answer, bytes) else json.dumps(answer).encode())

        do_GET = do_POST

        def log_message(self, *_args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    server.asked, server.answers = [], []
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()
    thread.join()


def _client(service, clock=None):
    clock = clock or _Clock()
    return AcoustIdClient(app_key=APP, user_key=USER, base_url=f"http://127.0.0.1:{service.server_port}/v2/lookup",
                          monotonic=lambda: clock.now, sleep=clock.sleep)


def _ok(*results):
    return 200, {"status": "ok", "results": list(results)}, {}


def test_only_the_fingerprint_the_length_and_the_keys_are_sent_the_keys_in_headers(service):
    service.answers = [_ok()]
    assert _client(service).lookup("AQAAprint_-1", 241.96) == {"classification": "complete", "recordings": []}
    [(path, headers, body)] = service.asked
    assert path == "/v2/lookup"
    assert urllib.parse.parse_qs(gzip.decompress(body).decode()) == {
        "format": ["json"], "meta": ["recordings releasegroups"], "duration": ["241"], "fingerprint": ["AQAAprint_-1"]}
    assert {name.title(): value for name, value in headers.items()} == {
        "Acoustid-App-Key": APP, "Acoustid-User-Key": USER, "Content-Type": "application/x-www-form-urlencoded",
        "Content-Encoding": "gzip", "Accept": "application/json", "User-Agent": "AlbumHaven",
        "Accept-Encoding": "identity", "Content-Length": str(len(body)), "Connection": "close",
        "Host": f"127.0.0.1:{service.server_port}"}


def test_each_recording_comes_once_the_best_score_first(service):
    named = {"id": SECOND, "title": " Lantern  Tide ", "duration": 241.5, "artists": [{"id": ARTIST, "name": "Mirefold"}],
             "releasegroups": [{"id": GROUP, "title": "Harbour Glass", "type": "Album", "secondarytypes": ["Live"]}]}
    service.answers = [_ok({"id": "x", "score": 0.71, "recordings": [{"id": FIRST}, {"id": SECOND}]},
                           {"id": "y", "score": 0.98, "recordings": [named, {"id": "no id"}]}, {"id": "z", "score": 0.5})]
    recordings = _client(service).lookup("AQAAprint", 241)["recordings"]
    assert recordings == [
        {"id": SECOND, "score": 0.98, "title": "Lantern Tide", "length": 241500, "artist_mbids": [ARTIST],
         "artist_names": ["Mirefold"], "release_groups": [
             {"id": GROUP, "title": "Harbour Glass", "type": "Album", "secondary_types": ["Live"]}]},
        {"id": FIRST, "score": 0.71, "title": None, "length": None, "artist_mbids": [], "artist_names": [],
         "release_groups": []}]


def test_requests_are_a_second_apart(service):
    service.answers, clock = [_ok(), _ok()], _Clock()
    client = _client(service, clock)
    client.lookup("AQAAprint", 60)
    clock.now += 0.25
    client.lookup("AQAAprint", 60)
    assert clock.slept == [0.75]


def test_a_refusal_for_too_many_requests_is_waited_out_longer_each_time(service):
    service.answers, clock = [(429, REFUSED, {}), (400, REFUSED, {}), (429, b"", {"Retry-After": "900"}), _ok(),
                              (429, REFUSED, {})], _Clock()
    client, waits = _client(service, clock), []
    for expected in (1, 2, 3):
        refused = client.lookup("AQAAprint", 60)
        assert refused["classification"] == "rate_limited" and refused["recordings"] == []
        waits.append(refused["cooldown_seconds"])
        clock.now += waits[-1] - 1
        assert client.lookup("AQAAprint", 60)["classification"] == "rate_limited"
        assert len(service.asked) == expected  # Nothing is sent before the wait is over.
        clock.now += 1
    assert waits == [60, 120, 900]
    assert client.lookup("AQAAprint", 60)["classification"] == "complete"
    clock.now += 1
    assert client.lookup("AQAAprint", 60)["cooldown_seconds"] == 60  # An answer ends the longer waits.


@pytest.mark.parametrize("status, answer, classification", [
    (400, {"status": "error", "error": {"code": 4}}, "key_refused"),
    (400, {"status": "error", "error": {"code": 6}}, "key_refused"),
    (400, {"status": "error", "error": {"code": 21}}, "key_refused"),
    (400, {"status": "error", "error": {"code": 3}}, "rejected"),
    (400, {"status": "error", "error": {"code": 8}}, "rejected"),
    (500, {"status": "error", "error": {"code": 5}}, "unavailable"),
    (503, b"<html>busy</html>", "unavailable"),
    (200, b"not json", "unavailable"),
    (200, {"status": "ok"}, "unavailable"),
    (200, [], "unavailable"),
])
def test_every_other_refusal_has_its_name(service, status, answer, classification):
    service.answers = [(status, answer, {})]
    assert _client(service).lookup("AQAAprint", 60) == {"classification": classification, "recordings": []}


def test_the_keys_follow_no_redirect(service):
    service.answers = [(302, b"", {"Location": f"http://127.0.0.1:{service.server_port}/elsewhere"}), _ok()]
    assert _client(service).lookup("AQAAprint", 60)["classification"] == "unavailable"
    assert len(service.asked) == 1


def test_a_service_that_does_not_answer_is_unavailable(service):
    client = AcoustIdClient(app_key=APP, user_key=USER, base_url="http://127.0.0.1:1/v2/lookup")
    assert client.lookup("AQAAprint", 60) == {"classification": "unavailable", "recordings": []}
