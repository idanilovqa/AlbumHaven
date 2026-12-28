import ast
import threading
import time

import pytest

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
    monkeypatch.setattr(foreground_requests, "step_aside", lambda _wait: paused.append(True) or 0.0)
    interval = library._COOPERATIVE_FILES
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


def _run_middleware_request(app, path="/view-data"):
    import asyncio
    from types import SimpleNamespace

    from starlette.routing import Route

    routes = [Route(template, lambda _request: None) for template in (
        "/view-data", "/downloads/{token}", "/utilities/problematic-files/{album_key:path}")]

    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    middleware = foreground_requests.ForegroundRequestMiddleware(app)
    asyncio.run(middleware({"type": "http", "method": "GET", "path": path, "app": SimpleNamespace(routes=routes),
                            "query_string": b"gallery_anchor_artist=Private"}, receive, send))
    return sent


def test_a_slow_request_is_logged_with_the_time_of_each_step(monkeypatch, caplog):
    import logging

    from starlette.concurrency import run_in_threadpool

    monkeypatch.setattr(foreground_requests, "SLOW_REQUEST_LOG_SECONDS", 0.05)

    def handler():
        foreground_requests.mark_request_step("handler_started")
        time.sleep(0.06)
        foreground_requests.mark_request_step("handler_finished")

    async def app(scope, receive, send):
        foreground_requests.mark_request_step("authenticated")
        foreground_requests.mark_request_step("threadpool_queued")
        await run_in_threadpool(handler)  # the marks of threadpool work reach the request's own steps
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    with caplog.at_level(logging.WARNING, logger=foreground_requests.__name__):
        _run_middleware_request(app)
    [record] = [r for r in caplog.records if r.name == foreground_requests.__name__]
    message = record.getMessage()
    assert message.startswith("Slow request GET /view-data status=200 total_ms=")
    assert "Private" not in message, "the query is never logged"
    for step in ("authenticated", "threadpool_queued", "handler_started", "handler_finished", "response_started"):
        assert f"'{step}'" in message
    assert int(message.split("'handler_finished': ")[1].split(",")[0]) >= 50


@pytest.mark.parametrize(("path", "route"), [
    ("/downloads/secret-token", "/downloads/{token}"),
    ("/utilities/problematic-files/Private Artist/Private Album (1999)", "/utilities/problematic-files/{album_key:path}"),
    ("/Private/no such page", "(no route)"),
])
def test_a_slow_request_is_logged_by_its_route_never_by_its_path(monkeypatch, caplog, path, route):
    monkeypatch.setattr(foreground_requests, "SLOW_REQUEST_LOG_SECONDS", -1)

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    with caplog.at_level("WARNING", logger=foreground_requests.__name__):
        _run_middleware_request(app, path)
    assert f"Slow request GET {route} status=200 " in caplog.text
    assert "Private" not in caplog.text and "secret" not in caplog.text


def test_a_slow_request_says_how_full_the_thread_pool_was_when_it_arrived(monkeypatch, caplog):
    """FTC-GALLERY-NAV-036 and FTC-PLAYBACK-OFFLINE-009: held requests all answered within milliseconds of each other,
    and the slow-request line could not say whether they had arrived to a full worker-thread pool."""
    import asyncio
    import logging

    import anyio.to_thread

    monkeypatch.setattr(foreground_requests, "SLOW_REQUEST_LOG_SECONDS", 0.05)
    sent = []

    async def app(scope, receive, send):
        await asyncio.sleep(0.06)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    async def scenario():
        limiter = anyio.to_thread.current_default_thread_limiter()
        # One slot, given back after: the limiter can outlive this loop and would starve later tests.
        slots, limiter.total_tokens = limiter.total_tokens, 1
        try:
            holder = asyncio.ensure_future(anyio.to_thread.run_sync(time.sleep, 0.2))
            await asyncio.sleep(0.05)
            waiter = asyncio.ensure_future(anyio.to_thread.run_sync(lambda: None))
            await asyncio.sleep(0.01)
            await foreground_requests.ForegroundRequestMiddleware(app)(
                {"type": "http", "method": "GET", "path": "/album-details", "query_string": b""}, receive, send)
            await asyncio.gather(holder, waiter)
        finally:
            limiter.total_tokens = slots

    with caplog.at_level(logging.WARNING, logger=foreground_requests.__name__):
        asyncio.run(scenario())
    [record] = [r for r in caplog.records if r.name == foreground_requests.__name__]
    assert record.getMessage().endswith(" threadpool_at_arrival={'in_use': 1, 'total': 1, 'waiting': 1}")


def test_a_slow_request_says_how_long_it_waited_for_its_database_connections(monkeypatch, caplog):
    from contextlib import contextmanager
    from types import SimpleNamespace

    from starlette.concurrency import run_in_threadpool

    from music_app.services import postgres_connections

    monkeypatch.setattr(foreground_requests, "SLOW_REQUEST_LOG_SECONDS", -1)

    @contextmanager
    def busy_pool():
        time.sleep(0.03)
        yield SimpleNamespace()

    def read():
        for _lease in range(2):
            with postgres_connections._lease_connection(busy_pool(), pool=SimpleNamespace(min_size=0), connect_state=None,
                                                        timeout_seconds=None, workload="background", lease_observer=None):
                time.sleep(0.05)

    async def app(scope, receive, send):
        await run_in_threadpool(read)
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    with caplog.at_level("WARNING", logger=foreground_requests.__name__):
        _run_middleware_request(app)
    leases = ast.literal_eval(caplog.text.split(" leases=")[1].split(" cpu_ms=")[0])
    assert leases["count"] == 2
    assert 55 <= leases["waited_ms"] < 100, "the waits alone, not the time the connections were held"


def test_a_request_answered_within_the_limit_is_not_logged(caplog):
    import logging

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    with caplog.at_level(logging.WARNING, logger=foreground_requests.__name__):
        _run_middleware_request(app)
    assert not [r for r in caplog.records if r.name == foreground_requests.__name__]
    foreground_requests.mark_request_step("authenticated")  # outside a request it notes nothing, and never fails


def _burn_thread_cpu(seconds):
    started = time.thread_time()
    while time.thread_time() - started < seconds:
        sum(range(2000))


def _slow_request_cpu_ms(monkeypatch, caplog, app):
    import logging

    monkeypatch.setattr(foreground_requests, "SLOW_REQUEST_LOG_SECONDS", 0.05)
    with caplog.at_level(logging.WARNING, logger=foreground_requests.__name__):
        _run_middleware_request(app)
    [record] = [r for r in caplog.records if r.name == foreground_requests.__name__]
    message = record.getMessage()
    assert " cpu_ms={" in message, message
    return ast.literal_eval(message.split(" cpu_ms=")[1].split(" threadpool_at_arrival=")[0])


async def _answer(send):
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b""})


def test_a_slow_request_that_only_waited_says_the_server_used_no_processor_time(monkeypatch, caplog):
    """FTC-PLAYBACK-TAKEOVER-006 (PR Gates run 51597427765): a Play here took 18.1 s on a loaded runner, /health took
    5 s, and the line could not say whether the server was kept off the processor or was busy with its own work."""
    import asyncio

    async def app(scope, receive, send):
        await asyncio.sleep(0.3)
        await _answer(send)

    cpu = _slow_request_cpu_ms(monkeypatch, caplog, app)
    assert set(cpu) == {"process", "event_loop_thread"}
    assert cpu["process"] < 150 and cpu["event_loop_thread"] < 150


def test_a_slow_request_says_when_the_event_loop_itself_was_busy(monkeypatch, caplog):
    async def app(scope, receive, send):
        _burn_thread_cpu(0.3)
        await _answer(send)

    cpu = _slow_request_cpu_ms(monkeypatch, caplog, app)
    assert cpu["event_loop_thread"] >= 250
    assert cpu["process"] >= 250


def test_a_slow_request_says_when_another_thread_of_the_server_was_busy(monkeypatch, caplog):
    from starlette.concurrency import run_in_threadpool

    async def app(scope, receive, send):
        await run_in_threadpool(_burn_thread_cpu, 0.3)
        await _answer(send)

    cpu = _slow_request_cpu_ms(monkeypatch, caplog, app)
    assert cpu["process"] >= 250, "the handler's thread counts in the process's time"
    assert cpu["event_loop_thread"] < 150, "and not in the event loop's"


def test_a_request_answered_within_the_limit_reads_each_processor_clock_once(monkeypatch):
    reads = []
    monkeypatch.setattr(foreground_requests, "process_time", lambda: reads.append("process") or 0.0)
    monkeypatch.setattr(foreground_requests, "thread_time", lambda: reads.append("thread") or 0.0)

    async def app(scope, receive, send):
        await _answer(send)

    _run_middleware_request(app)
    assert sorted(reads) == ["process", "thread"]


def test_a_pause_point_runs_the_check_of_its_own_block_only():
    checked = []
    with foreground_requests.checking_at_pauses(lambda: checked.append(True)):
        for count in range(1, 501):
            foreground_requests.pause_every(count)
        other = threading.Thread(target=foreground_requests.pause_every, args=(250,))
        other.start()
        other.join(2.0)
        assert len(checked) == 2, "one check a pause, none for another thread's loop"
    foreground_requests.pause_every(250)
    assert len(checked) == 2


@pytest.mark.parametrize("step_ms", [1, 3])
def test_short_steps_never_give_the_interpreter_up_for_nothing(monkeypatch, step_ms):
    """A thread that waits for the interpreter is sure of it after 5 ms without a change. A release that is taken
    back at once starts those 5 ms again: with one after every short step a request waited up to 2 s."""
    now, slept_at = [100.0], []

    def sleep(seconds):
        assert seconds > 0, "a release of no length lets nobody in"
        slept_at.append(now[0])
        now[0] += seconds

    monkeypatch.setattr(foreground_requests, "_yielded", threading.local())
    monkeypatch.setattr(foreground_requests, "perf_counter", lambda: now[0])
    monkeypatch.setattr(foreground_requests, "sleep", sleep)

    def work():
        for _step in range(1000):
            now[0] += step_ms / 1000
            foreground_requests.pause()

    work()
    assert slept_at == [], "outside a scan a person may wait for the loop"
    with foreground_requests.giving_the_interpreter_up():
        work()
    gaps = [later - earlier for earlier, later in zip(slept_at, slept_at[1:])]
    assert gaps and min(gaps) >= 0.02, "in between, the interpreter's own hand-over works"
    assert max(gaps) < 0.02 + 2 * step_ms / 1000 + 0.002

    del slept_at[:]
    now[0] += 1
    with foreground_requests.giving_the_interpreter_up(), foreground_requests.foreground_request():
        foreground_requests.pause()
    assert slept_at == [], "a request's own work goes on"


def test_long_sleeps_on_a_busy_computer_cost_a_scan_a_tenth_of_its_time_at_most(monkeypatch):
    now, asleep = [100.0], [0.0]

    def sleep(_seconds):
        now[0] += 0.015
        asleep[0] += 0.015

    monkeypatch.setattr(foreground_requests, "_yielded", threading.local())
    monkeypatch.setattr(foreground_requests, "perf_counter", lambda: now[0])
    monkeypatch.setattr(foreground_requests, "sleep", sleep)
    with foreground_requests.giving_the_interpreter_up():
        for _step in range(3000):
            now[0] += 0.002
            foreground_requests.pause()
    asleep[0] -= 0.015  # the first one, before any work
    assert 0.05 < asleep[0] / (now[0] - 100.0) <= 0.1


def _scan_clock(monkeypatch, *, request_ends):
    """A clock only waits and sleeps move; a request is in flight, and a wait for it ends after 10 ms or never."""
    clock = {"now": 100.0, "waits": [], "sleeps": 0}

    def wait(limit, stop=None):
        clock["waits"].append(limit)
        clock["now"] += 0.01 if request_ends else limit
        return request_ends

    def sleep(seconds):
        clock["sleeps"] += 1
        clock["now"] += seconds

    monkeypatch.setattr(foreground_requests, "_yielded", threading.local())
    monkeypatch.setattr(foreground_requests, "perf_counter", lambda: clock["now"])
    monkeypatch.setattr(foreground_requests, "wait_until_idle", wait)
    monkeypatch.setattr(foreground_requests, "sleep", sleep)
    monkeypatch.setattr(foreground_requests, "busy", lambda: True)
    return clock


@pytest.mark.parametrize(("request_ends", "longest_share"), [(False, 1 / 9), (True, 1 / 4)])
def test_giving_way_costs_a_scan_that_holds_locks_little(monkeypatch, request_ends, longest_share):
    """A request in flight can be waiting for those locks: the scan must not wait for it at every step."""
    clock = _scan_clock(monkeypatch, request_ends=request_ends)
    foreground_requests.give_way()
    assert clock["waits"] == [], "outside a scan nothing waits"
    worked = waited = 0.0
    with foreground_requests.giving_the_interpreter_up():
        for _ in range(20000):
            before, waits = clock["now"], len(clock["waits"])
            foreground_requests.give_way()
            waited += (clock["now"] - before) if len(clock["waits"]) > waits else 0.0
            clock["now"] += 0.0005
            worked += 0.0005
    assert set(clock["waits"]) == {foreground_requests.GIVE_WAY_MAX_SECONDS}
    one_wait = 0.01 if request_ends else foreground_requests.GIVE_WAY_MAX_SECONDS
    assert 0 < waited <= worked * longest_share + one_wait
    assert clock["now"] - 100.0 - worked - waited <= worked * 0.06, "the breaks of 1 ms"
    assert clock["sleeps"] > 0


@pytest.mark.parametrize(("request_ends", "longest_share"), [(False, 1 / 9), (True, 1 / 4)])
def test_a_long_loop_under_a_lock_does_not_wait_for_the_requests_that_wait_for_it(monkeypatch, request_ends, longest_share):
    """Outside, each pause may wait for the requests in flight. Under the lock that share of the work is the most."""
    clock = _scan_clock(monkeypatch, request_ends=request_ends)
    with foreground_requests.holding_a_lock():
        for _ in range(100):
            foreground_requests.pause()
        assert clock["waits"] == [], "a save's own build under the lock never waits"
        worked = 0.0
        with foreground_requests.giving_the_interpreter_up():
            for _ in range(2000):
                foreground_requests.pause()
                clock["now"] += 0.005
                worked += 0.005
        waits = len(clock["waits"])
        one_wait = 0.01 if request_ends else foreground_requests.GIVE_WAY_MAX_SECONDS
        assert 0 < waits * one_wait <= worked * longest_share + one_wait
    foreground_requests.pause()
    assert clock["waits"][-1] == foreground_requests.STEP_ASIDE_MAX_SECONDS


def test_only_a_scans_loops_give_way(monkeypatch):
    calls = []
    monkeypatch.setattr(foreground_requests, "give_way", lambda: calls.append(True))
    items = [1, 2, 3]
    assert foreground_requests.giving_way(items) is items
    with foreground_requests.giving_the_interpreter_up():
        assert list(foreground_requests.giving_way(items)) == items
        assert len(calls) == 3
        with foreground_requests.foreground_request():
            assert foreground_requests.giving_way(items) is items
