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
