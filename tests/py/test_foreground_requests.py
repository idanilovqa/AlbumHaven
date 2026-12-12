import threading
import time

from music_app.services import foreground_requests


def test_background_work_steps_aside_until_the_request_in_flight_finishes():
    request = foreground_requests.foreground_request()
    request.__enter__()
    waited = []

    def background():
        started = time.monotonic()
        foreground_requests.step_aside(max_wait_seconds=5.0)
        waited.append(time.monotonic() - started)

    worker = threading.Thread(target=background)  # a new thread starts outside the request's context
    worker.start()
    time.sleep(0.2)
    assert worker.is_alive(), "background work must wait while a request is in flight"
    request.__exit__(None, None, None)
    worker.join(2.0)
    assert not worker.is_alive()
    assert 0.15 <= waited[0] < 2.0


def test_step_aside_is_bounded_and_never_waits_in_request_code():
    with foreground_requests.foreground_request():
        started = time.monotonic()
        foreground_requests.step_aside(max_wait_seconds=5.0)  # the request's own code
        assert time.monotonic() - started < 0.1

        outcome = []
        worker = threading.Thread(target=lambda: outcome.append(
            (time.monotonic(), foreground_requests.step_aside(max_wait_seconds=0.1), time.monotonic())))
        worker.start()
        worker.join(2.0)
        before, _, after = outcome[0]
        assert 0.08 <= after - before < 1.0


def test_step_aside_returns_at_once_with_no_request_in_flight():
    assert not foreground_requests.busy()
    started = time.monotonic()
    foreground_requests.step_aside(max_wait_seconds=5.0)
    assert time.monotonic() - started < 0.1


def test_album_grouping_steps_aside_at_its_cooperative_yields(monkeypatch):
    from music_app.services import library

    paused = []
    monkeypatch.setattr(foreground_requests, "step_aside", lambda: paused.append(True) or 0.0)
    interval = library._COOPERATIVE_ALBUM_BUILD_YIELD_INTERVAL
    for processed in range(1, 2 * interval + 1):
        library._cooperative_album_build_yield(processed, enabled=True)
    library._cooperative_album_build_yield(interval, enabled=False)
    assert len(paused) == 2


def test_a_playback_stream_open_counts_as_in_flight_until_it_is_answered():
    # Sandbox1, 2026-12-08: background work stepped aside for requests but not for a press's open.
    import asyncio

    from music_app.routes.playback_stream_asgi import _PlaybackPcmConnection

    seen = []

    class Connection:
        async def _open_tracked(self, control, ticket):
            seen.append(foreground_requests.busy())
            return True

    assert not foreground_requests.busy()
    assert asyncio.run(_PlaybackPcmConnection._open_in_foreground(Connection(), {}, None)) is True
    assert seen == [True]
    assert not foreground_requests.busy(), "an answered open no longer holds background work back"


def test_an_automatic_cover_lookup_steps_aside_for_a_press_and_gets_the_wait_back(monkeypatch):
    from music_app.services import cover_provider_http

    given_back = []
    monkeypatch.setattr(cover_provider_http, "automatic_cover_budget_active", lambda: True)
    monkeypatch.setattr(cover_provider_http, "extend_automatic_cover_deadline", given_back.append)
    monkeypatch.setattr(foreground_requests, "step_aside", lambda: 0.2)
    monkeypatch.setattr(cover_provider_http, "_SERVICE_REQUEST_INTERVAL_SECONDS", {})

    cover_provider_http._wait_for_service_slot("musicbrainz", "automatic")

    assert given_back == [0.2]


def test_a_cover_lookup_the_owner_starts_never_steps_aside(monkeypatch):
    from music_app.services import cover_provider_http

    monkeypatch.setattr(cover_provider_http, "automatic_cover_budget_active", lambda: False)
    monkeypatch.setattr(foreground_requests, "step_aside", lambda: (_ for _ in ()).throw(AssertionError()))

    cover_provider_http._wait_for_service_slot("musicbrainz", "manual")
