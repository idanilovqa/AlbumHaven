"""The pace at which many covers are read in the background. No network: every answer and every second is the test's own."""
from __future__ import annotations

import http.server
import threading
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from music_app.services import public_http
from music_app.services.album_research_providers import ResearchStopped
from music_app.services.cover_art_archive_reading import READERS, ArchiveReading
from music_app.services.cover_judgment_processor import CoverJudgmentProcessor
from music_app.services.cover_provider_musicbrainz_caa import CoverArtUnavailable, read_cover_art_json
from music_app.services.cover_remote_image_downloads import RemoteImageFetchResult, fetch_remote_image

# The guard itself: the test suite replaces it so that no test reaches the network.
REAL_CONNECT = public_http._connect

FRONT = "https://coverartarchive.org/release/00000000-0000-4000-8000-0000000000a1/front-500"


def answered(status=None, payload=None, after=None):
    return RemoteImageFetchResult(payload, "image/jpeg", "ok" if payload else "candidate_download_failed", FRONT, status, after)


def reading(answers, waits=None, stops=False):
    def wait(seconds):
        if waits is not None:
            waits.append(seconds)
        return stops
    return ArchiveReading(user_agent="Tests/1.0", wait=wait, clock=lambda: 100.0, fetch=lambda _url, **_how: next(answers))


def test_all_readers_together_start_one_picture_each_second_and_other_hosts_are_not_counted():
    waits = []
    archive = reading(iter([answered(payload=b"x")] * 9), waits)
    with ThreadPoolExecutor(READERS) as readers:
        assert list(readers.map(archive.picture, [FRONT] * 8)) == [b"x"] * 8
    assert sorted(waits) == [0, 1, 2, 3, 4, 5, 6, 7]
    assert archive.picture("https://images.example/1.jpg") == b"x" and len(waits) == 8


def test_a_missing_picture_is_known_to_be_missing_and_one_failure_is_no_outage():
    archive = reading(iter([answered(404), answered(), answered(500), answered(403), answered(), answered(payload=b"x"),
                            *[answered()] * 5]))
    assert [archive.picture(FRONT) for _ in range(6)] == [b"", None, None, None, None, b"x"]
    assert [archive.picture(FRONT) for _ in range(4)] == [None] * 4
    with pytest.raises(CoverArtUnavailable):
        archive.picture(FRONT)


@pytest.mark.parametrize("status, after", [(429, 90.0), (503, None)])
def test_a_refusal_for_its_pace_ends_the_reading_at_once_with_the_time_it_asks_for(status, after):
    with pytest.raises(CoverArtUnavailable) as refused:
        reading(iter([answered(status, after=after)])).picture(FRONT)
    assert refused.value.after == (after or 0)


def test_nothing_is_read_once_the_app_stops():
    with pytest.raises(ResearchStopped):
        reading(iter([]), stops=True).picture(FRONT)


@pytest.fixture
def refusing_server(monkeypatch):
    """The address of a server on this machine that answers 429 and asks for 20 minutes, reached through the app's own reader."""
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(429)
            self.send_header("Retry-After", "1200")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(public_http, "_connect", REAL_CONNECT)
    monkeypatch.setenv(public_http.PRIVATE_HOSTS_ENV, f"127.0.0.1:{server.server_port}")
    for name in ("http_proxy", "https_proxy", "all_proxy", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)
    yield f"http://127.0.0.1:{server.server_port}/front"
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize("asked_for", ["a picture", "a list of pictures"])
def test_the_archive_rests_as_long_as_the_servers_own_answer_asks(refusing_server, monkeypatch, asked_for):
    read = fetch_remote_image(refusing_server, user_agent="Tests/1.0")
    assert (read.payload, read.status, read.retry_after) == (None, 429, 1200.0)

    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    kept = []
    repository = SimpleNamespace(claim=lambda **_how: {"attempt_count": 1}, put_back=lambda *_entry, **how: kept.append(how))
    processor = CoverJudgmentProcessor(repository=repository, writer=None, calls=None, read_fronts=None, download=None, now=lambda: now)
    archive = ArchiveReading(user_agent="Tests/1.0", wait=lambda _seconds: False,
                             fetch=lambda _url, **how: fetch_remote_image(refusing_server, **how))

    def refuse(request, **_how):
        """A list is asked for with urlopen, which reaches no server in a test, not even this machine's."""
        raise urllib.error.HTTPError(request.full_url, 429, "Too Many Requests", {"Retry-After": "1200"}, None)
    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    monkeypatch.setattr(processor, "_look", lambda _entry: archive.picture(FRONT) if asked_for == "a picture"
                        else read_cover_art_json(FRONT, user_agent="Tests/1.0"))
    processor.process_next(worker_id="one")
    assert processor._archive_rests_until == now + timedelta(seconds=1200) and len(kept) == 1


def test_the_archive_rests_longer_after_each_outage_in_a_row_and_as_long_as_it_asks():
    clock = [datetime(2026, 1, 1, tzinfo=timezone.utc)]
    processor = CoverJudgmentProcessor(repository=None, writer=None, calls=None, read_fronts=None, download=None, now=lambda: clock[0])

    def outage(after=0.0):
        """What the readers who meet the same outage make of it."""
        for _reader in range(READERS):
            processor._rest_the_archive(timedelta(seconds=after))
        rest = processor._archive_rests_until - clock[0]
        assert not processor._fetches(clock[0])
        clock[0] += rest
        assert processor._fetches(clock[0])
        return rest

    assert [outage() for _ in range(3)] == [timedelta(minutes=10), timedelta(minutes=20), timedelta(minutes=40)]
    assert outage(20_000) == timedelta(seconds=20_000)
    assert max(outage() for _ in range(6)) == timedelta(hours=6)


def test_a_picture_too_large_to_read_is_none_to_be_had_and_no_failure():
    too_large = RemoteImageFetchResult(None, "image/png", "remote_image_too_large", FRONT)
    archive = reading(iter([too_large] * 6))
    assert [archive.picture(FRONT) for _ in range(6)] == [b""] * 6
