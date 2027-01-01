from __future__ import annotations

import asyncio
import ctypes
import faulthandler
import gc
import importlib
import importlib.metadata
import os
import re
import sys
import threading
import time
from collections.abc import Callable
from types import SimpleNamespace

import pytest

from tests.py import slow_test_report
from tests.py.asgi_testing import (
    EVENT_LOOP_STALL_LIMIT_SECONDS,
    EventLoopStall,
    run_asgi_request,
    run_asgi_request_async,
)


# Each test here takes about a second.
HANG_SECONDS = 90.0


@pytest.fixture(autouse=True)
def _a_hang_names_its_stacks_and_ends():
    """These tests block the loop thread and hold the interpreter, so one that hangs could use up its job's time.
    A C timer dumps every thread's stack to the run's own stderr and ends the process, which pytest-xdist reports
    as that test's failure. Such a dump can itself crash a running process (`slow_test_report`); this one ends it
    anyway, and a test that finishes never reaches it."""
    faulthandler.dump_traceback_later(HANG_SECONDS, exit=True, file=slow_test_report._output_fd)
    try:
        yield
    finally:
        faulthandler.cancel_dump_traceback_later()


async def _respond(send) -> None:
    await send({"type": "http.response.start", "status": 204, "headers": []})
    await send({"type": "http.response.body", "body": b""})


def test_a_request_that_blocks_the_event_loop_fails_with_the_blocking_stack():
    async def blocking_app(_scope, _receive, send):
        time.sleep(0.4)
        await _respond(send)

    with pytest.raises(EventLoopStall) as stall:
        run_asgi_request(blocking_app, "GET", "/blocking")

    message = str(stall.value)
    assert "blocked the event loop for" in message
    assert "in blocking_app" in message
    assert "time.sleep(0.4)" in message
    assert "loop thread CPU" in message and "request work" in message


def test_a_request_that_awaits_keeps_the_event_loop_free():
    async def waiting_app(_scope, _receive, send):
        await asyncio.sleep(0.4)
        await _respond(send)

    status, _headers, _body = run_asgi_request(waiting_app, "GET", "/waiting")

    assert status == 204


def test_concurrent_requests_share_one_sampler_thread():
    """A sampler thread per request would make a burst of concurrent requests
    stall the loop through their own observers."""
    in_flight_threads = []

    async def waiting_app(_scope, _receive, send):
        await asyncio.sleep(0.05)
        in_flight_threads.append(threading.active_count())
        await _respond(send)

    async def burst():
        await run_asgi_request_async(waiting_app, "GET", "/warm")  # starts the shared sampler
        idle_threads = threading.active_count()
        responses = await asyncio.gather(
            *(run_asgi_request_async(waiting_app, "GET", f"/waiting/{index}") for index in range(64))
        )
        return idle_threads, responses

    idle_threads, responses = asyncio.run(burst())

    assert [status for status, _headers, _body in responses] == [204] * 64
    assert max(in_flight_threads) == idle_threads


def test_work_handed_to_a_thread_keeps_the_event_loop_free():
    async def offloading_app(_scope, _receive, send):
        await asyncio.to_thread(time.sleep, 0.4)
        await _respond(send)

    status, _headers, _body = run_asgi_request(offloading_app, "GET", "/offloaded")

    assert status == 204


def _slow_module(tmp_path, monkeypatch, name: str) -> str:
    """A module whose first import blocks for 0.4 s, like a cold heavy import."""
    (tmp_path / f"{name}.py").write_text("import time\ntime.sleep(0.4)\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, name, raising=False)
    return name


def test_a_first_import_during_a_request_is_not_counted_as_request_work(tmp_path, monkeypatch):
    module = _slow_module(tmp_path, monkeypatch, "watchdog_cold_import")

    async def importing_app(_scope, _receive, send):
        importlib.import_module(module)
        await _respond(send)

    status, _headers, _body = run_asgi_request(importing_app, "GET", "/importing")

    assert status == 204


def test_blocking_work_in_the_same_stall_as_an_import_still_fails(tmp_path, monkeypatch):
    module = _slow_module(tmp_path, monkeypatch, "watchdog_cold_import_then_block")

    async def importing_then_blocking_app(_scope, _receive, send):
        importlib.import_module(module)
        time.sleep(0.4)
        await _respond(send)

    with pytest.raises(EventLoopStall) as stall:
        run_asgi_request(importing_then_blocking_app, "GET", "/importing-then-blocking")

    assert "time.sleep(0.4)" in str(stall.value)


def test_cpu_work_holding_the_gil_fails_even_though_the_sampler_cannot_run():
    async def gil_holding_app(_scope, _receive, send):
        deadline = time.process_time() + 0.4
        while time.process_time() < deadline:
            pass
        await _respond(send)

    interval = sys.getswitchinterval()
    sys.setswitchinterval(5.0)  # The loop thread keeps the GIL, as a long C call would.
    try:
        with pytest.raises(EventLoopStall):
            run_asgi_request(gil_holding_app, "GET", "/gil")
    finally:
        sys.setswitchinterval(interval)


def test_an_unsampled_stall_without_loop_thread_cpu_is_machine_load_not_request_work():
    from tests.py.asgi_testing import EventLoopWatchdog

    watchdog = EventLoopWatchdog()
    watchdog._last_beat = time.monotonic() - 0.6
    watchdog._last_beat_cpu = time.thread_time()
    watchdog._observe()
    assert watchdog._worst_stall == 0.0

    watchdog._last_beat = time.monotonic() - 0.6
    watchdog._last_beat_cpu = time.thread_time() - 0.6
    watchdog._observe()
    assert watchdog._worst_stall > 0.25


def test_cpu_spent_by_other_threads_during_an_unsampled_stall_is_not_charged_to_the_loop():
    """While the loop thread waits for the processor, worker threads of the same
    process may run: their CPU time is not the loop thread's, so the delay is
    machine load, not a blocked loop."""
    from tests.py.asgi_testing import EventLoopWatchdog

    def burn(seconds: float) -> None:
        deadline = time.thread_time() + seconds
        while time.thread_time() < deadline:
            pass

    watchdog = EventLoopWatchdog()
    watchdog._last_beat = time.monotonic() - 0.6
    watchdog._last_beat_cpu = time.thread_time()
    process_before = time.process_time()
    worker = threading.Thread(target=burn, args=(0.4,))
    worker.start()
    worker.join()
    assert time.process_time() - process_before >= 0.3
    watchdog._observe()
    assert watchdog._worst_stall == 0.0


def test_reading_package_metadata_is_request_work_not_import_machinery():
    from tests.py.asgi_testing import _importing

    captured = {}

    def capture():
        captured["frame"] = sys._getframe()

    real_distribution = importlib.metadata.Distribution.from_name

    def from_name(name):
        capture()
        return real_distribution(name)

    try:
        importlib.metadata.Distribution.from_name = staticmethod(from_name)
        importlib.metadata.version("pytest")
    finally:
        importlib.metadata.Distribution.from_name = real_distribution
    assert not _importing(captured["frame"])


COLLECTION_SECONDS = 0.35


def _hold_the_interpreter(seconds: float) -> None:
    """Block the calling thread without letting another run Python: a `PyDLL` call keeps the GIL."""
    if sys.platform == "win32":
        ctypes.PyDLL("kernel32").Sleep(int(seconds * 1000))
    else:
        ctypes.PyDLL(None).usleep(int(seconds * 1_000_000))


@pytest.fixture
def long_collection():
    """Runs a full collection that lasts over ``COLLECTION_SECONDS`` on the calling thread, and returns its
    seconds. How long a heap takes to collect depends on the machine (a graph built to take 0.35 s took under the
    limit when it was collected again), so a callback inside the collector holds the interpreter for that time, as
    a large heap would. The watchdog's callback is registered first, so its measurement covers the wait."""
    collecting_threads = set()

    def last_longer(phase, _info):
        if phase == "start" and threading.get_ident() in collecting_threads:
            collecting_threads.discard(threading.get_ident())
            _hold_the_interpreter(COLLECTION_SECONDS)

    def collect() -> float:
        collecting_threads.add(threading.get_ident())
        started = time.perf_counter()
        gc.collect()
        return time.perf_counter() - started

    gc.callbacks.append(last_longer)
    try:
        yield collect
    finally:
        gc.callbacks.remove(last_longer)


def test_a_long_garbage_collection_on_the_loop_thread_is_not_request_work(long_collection):
    from tests.py.asgi_testing import _LOOP_COLLECTIONS

    collected, measured = [], []

    async def collecting_app(_scope, _receive, send):
        before, _cpu = _LOOP_COLLECTIONS.totals(threading.get_ident())
        collected.append(long_collection())
        measured.append(_LOOP_COLLECTIONS.totals(threading.get_ident())[0] - before)
        # The sampler catches the request's own code in the same stall, so only taking the collection out of the
        # stall, never a lack of samples, can excuse it.
        time.sleep(0.06)
        await _respond(send)

    status, _headers, _body = run_asgi_request(collecting_app, "GET", "/collecting")

    assert collected[0] > EVENT_LOOP_STALL_LIMIT_SECONDS
    assert measured[0] > EVENT_LOOP_STALL_LIMIT_SECONDS, "the watchdog measured it as a collection"
    assert status == 204


def test_a_long_garbage_collection_on_another_thread_is_not_request_work(long_collection, monkeypatch):
    """A collection holds the GIL on whichever thread allocated, and the loop thread waits for it as long. The
    watchdog's own sampler allocates as it formats the stack it caught: hosted Python Tests 1/3, run
    46829023508 (396 ms) and on #171 (458 ms), failed test_many_waiting_media_edits_do_not_starve_disjoint_edit
    with "0 ms of garbage collection on the loop thread not counted", its loop thread caught where a thread
    hands the GIL over. Here the sampler starts the collection as it catches the loop thread, during a block of
    the request's own that is under the limit. The block ends once the sampler has collected: a block measured in
    CPU time alone would stretch on a loaded runner (#464 run 49863163363, Python Tests 2/8: 349 ms charged)."""
    from tests.py import asgi_testing

    collected = []
    current_frames = sys._current_frames

    def frames_then_a_collection():
        frames = current_frames()
        if not collected and threading.current_thread().name == asgi_testing.WATCHDOG_SAMPLER_THREAD_NAME:
            collected.append(long_collection())
        return frames

    monkeypatch.setattr(asgi_testing.sys, "_current_frames", frames_then_a_collection)

    async def briefly_blocking_app(_scope, _receive, send):
        _burn_holding_the_gil(0.18, until=lambda: bool(collected))
        while not collected:
            await asyncio.sleep(0.005)
        await _respond(send)

    status, _headers, _body = run_asgi_request(briefly_blocking_app, "GET", "/collected-by-the-sampler")

    assert collected[0] > EVENT_LOOP_STALL_LIMIT_SECONDS
    assert status == 204


def _burn_holding_the_gil(seconds: float, until: Callable[[], bool] = lambda: False) -> None:
    deadline = time.thread_time() + seconds
    while time.thread_time() < deadline and not until():
        pass


@pytest.mark.parametrize("block", ["sleep", "gil_cpu"])
def test_blocking_beside_a_garbage_collection_still_fails_and_reports_the_collection(long_collection, block):
    """Only the collection is taken out: 0.3 s of the request's own blocking,
    sampled or holding the GIL, still fails, and the failure says how much
    collection time was not counted."""
    collected = []

    async def collecting_then_blocking_app(_scope, _receive, send):
        collected.append(long_collection())
        if block == "sleep":
            time.sleep(0.3)
        else:
            _burn_holding_the_gil(0.3)
        await _respond(send)

    interval = sys.getswitchinterval()
    if block == "gil_cpu":
        sys.setswitchinterval(5.0)  # The loop thread keeps the GIL, as a long C call would.
    try:
        with pytest.raises(EventLoopStall) as stall:
            run_asgi_request(collecting_then_blocking_app, "GET", f"/collecting-then-{block}")
    finally:
        sys.setswitchinterval(interval)

    reported = re.search(r"; (\d+) ms of garbage collection on the loop thread not counted\)", str(stall.value))
    assert reported is not None, str(stall.value)
    assert int(reported.group(1)) >= int(collected[0] * 1000) - 20
    if block == "sleep":
        assert "time.sleep(0.3)" in str(stall.value)


def test_a_short_gil_holding_block_without_a_collection_still_fails():
    async def gil_holding_app(_scope, _receive, send):
        _burn_holding_the_gil(0.3)
        await _respond(send)

    interval = sys.getswitchinterval()
    sys.setswitchinterval(5.0)
    try:
        with pytest.raises(EventLoopStall) as stall:
            run_asgi_request(gil_holding_app, "GET", "/gil-short")
    finally:
        sys.setswitchinterval(interval)
    assert "; 0 ms of garbage collection on the loop thread not counted)" in str(stall.value)


def test_a_tests_requests_share_one_loop_and_reuse_threadpool_workers_like_a_server():
    """Each request used to run in a new `asyncio.run`, so AnyIO started a new
    worker thread for every sync handler and the loop waited for the operating
    system to start it. A server keeps one loop and its idle workers."""
    import anyio.to_thread

    from tests.py.asgi_testing import close_server_loop

    seen = []

    async def offloading_app(_scope, _receive, send):
        loop_thread = threading.get_ident()
        worker_thread = await anyio.to_thread.run_sync(threading.get_ident)
        seen.append((loop_thread, worker_thread))
        await _respond(send)

    for index in range(5):
        assert run_asgi_request(offloading_app, "GET", f"/offloaded/{index}")[0] == 204

    assert len({loop for loop, _worker in seen}) == 1
    assert len({worker for _loop, worker in seen}) == 1
    assert seen[0][0] != threading.get_ident()

    (worker,) = [thread for thread in threading.enumerate() if thread.ident == seen[0][1]]
    close_server_loop()
    assert not any(thread.ident == seen[0][0] for thread in threading.enumerate())
    worker.join(timeout=5)  # Closing ends the root task, which tells each worker to stop.
    assert not worker.is_alive()


def test_a_tests_first_calls_to_asyncio_to_thread_start_no_thread_on_the_loop(monkeypatch):
    """A test's loop is new, so its default executor was too: the first `asyncio.to_thread`
    of each test, and one right after it, started a thread and waited on the loop for the
    operating system to run it (run 51309807004, 381 ms on a busy runner). A server's loop
    has long kept those threads; so does the test's loop now, from its start."""
    from tests.py.asgi_testing import close_server_loop

    close_server_loop()
    started_from_the_loop = []
    original_start = threading.Thread.start

    def counting_start(thread):
        started_from_the_loop.append(thread.name)
        return original_start(thread)

    async def offloading_app(_scope, _receive, send):
        monkeypatch.setattr(threading.Thread, "start", counting_start)
        try:
            await asyncio.to_thread(os.getpid)
            await asyncio.to_thread(os.getpid)
        finally:
            monkeypatch.setattr(threading.Thread, "start", original_start)
        await _respond(send)

    assert run_asgi_request(offloading_app, "GET", "/offloaded")[0] == 204
    assert [name for name in started_from_the_loop if name.startswith("asyncio")] == []


def test_a_request_runs_in_a_copy_of_the_callers_context():
    import contextvars

    marker = contextvars.ContextVar("asgi_testing_marker", default="unset")
    seen = []

    async def reading_app(_scope, _receive, send):
        seen.append(marker.get())
        marker.set("changed by the request")
        await _respond(send)

    token = marker.set("set by the test")
    try:
        run_asgi_request(reading_app, "GET", "/context")
        assert seen == ["set by the test"]
        assert marker.get() == "set by the test"
    finally:
        marker.reset(token)


def test_the_samplers_own_stack_formatting_is_not_counted_as_request_filesystem_work(monkeypatch, tmp_path):
    """Formatting a stalled stack reads source lines (a stat each) on the
    sampler thread; that is the observer's work, so a contract's filesystem
    budget never charges it to the request. Any other thread still counts."""
    import os

    from tests.py.asgi_testing import WATCHDOG_SAMPLER_THREAD_NAME
    from tests.py.bounded_interactions import OperationCounts
    from tests.py.filesystem_operation_counting import count_filesystem_and_media

    counts = OperationCounts()
    with count_filesystem_and_media(monkeypatch, counts):
        for name in (WATCHDOG_SAMPLER_THREAD_NAME, "request-worker"):
            thread = threading.Thread(target=os.stat, args=(tmp_path,), name=name)
            thread.start()
            thread.join()

    assert counts.stat_calls == 1
    assert counts.by_thread["stat_calls"] == {"request-worker": 1}


# This interpreter's own asyncio package, where a loop thread's frames come from.
_ASYNCIO = os.path.dirname(asyncio.__file__) + os.sep


def _synthetic_frame(*calls: tuple[str, str]):
    """A frame chain of (file, function) calls, outermost first, shaped like a
    loop thread's frames as `sys._current_frames()` returns them."""
    frame = None
    for line, (filename, function) in enumerate(calls, start=1):
        frame = SimpleNamespace(
            f_code=SimpleNamespace(co_filename=filename, co_name=function), f_lineno=line, f_back=frame,
        )
    return frame


_LOOP_RUNNING = (
    (_ASYNCIO + "base_events.py", "run_forever"),
    (_ASYNCIO + "base_events.py", "_run_once"),
)
# The loop idle in GetQueuedCompletionStatus, as both hosted stalls were sampled
# (#404 run 50487878696 at 319 ms, #486 run 50511889567 at 365 ms).
_IDLE_IN_PROACTOR = _LOOP_RUNNING + (
    (_ASYNCIO + "windows_events.py", "select"),
    (_ASYNCIO + "windows_events.py", "_poll"),
)
_REQUEST_WORK = _LOOP_RUNNING + (
    (_ASYNCIO + "events.py", "_run"),
    (os.path.join("music_app", "blocking_route.py"), "blocking_handler"),
)


def _stalled_watchdog_with_samples(*stacks, loop_cpu_seconds: float = 0.0):
    """A watchdog whose heartbeat is 0.6 s overdue, during which the sampler
    caught the loop thread in each of `stacks` and the loop thread spent
    `loop_cpu_seconds` of CPU time."""
    from tests.py.asgi_testing import EventLoopWatchdog, _loop_thread_sample

    watchdog = EventLoopWatchdog()
    watchdog._last_beat = time.monotonic() - 0.6
    watchdog._last_beat_cpu = time.thread_time() - loop_cpu_seconds
    for stack in stacks:
        watchdog._sample({watchdog._loop_thread: _loop_thread_sample(_synthetic_frame(*stack))})
    return watchdog


def test_a_stall_sampled_only_idle_in_the_proactor_wait_is_machine_load_not_request_work():
    from tests.py.asgi_testing import _idle_in_proactor_poll

    assert _idle_in_proactor_poll(_synthetic_frame(*_IDLE_IN_PROACTOR))
    watchdog = _stalled_watchdog_with_samples(_IDLE_IN_PROACTOR, _IDLE_IN_PROACTOR, _IDLE_IN_PROACTOR)

    watchdog._observe()

    assert watchdog._worst_stall == 0.0


def test_one_sample_of_request_work_in_an_otherwise_idle_stall_still_fails_with_its_stack():
    from tests.py.asgi_testing import _idle_in_proactor_poll

    assert not _idle_in_proactor_poll(_synthetic_frame(*_REQUEST_WORK))
    watchdog = _stalled_watchdog_with_samples(_IDLE_IN_PROACTOR, _REQUEST_WORK, _IDLE_IN_PROACTOR)

    watchdog._observe()

    assert watchdog._worst_stall > EVENT_LOOP_STALL_LIMIT_SECONDS
    assert "in blocking_handler" in "".join(watchdog._stack.format())


def test_an_idle_sampled_stall_with_loop_thread_cpu_over_the_limit_still_fails():
    """The sampler may have caught only the loop's return to its wait after the
    loop thread had run for longer than the limit."""
    watchdog = _stalled_watchdog_with_samples(_IDLE_IN_PROACTOR, loop_cpu_seconds=0.4)

    watchdog._observe()

    assert watchdog._worst_stall > EVENT_LOOP_STALL_LIMIT_SECONDS
    assert "in _poll" in "".join(watchdog._stack.format())


_APP_ASYNCIO = os.path.join(os.path.dirname(os.path.dirname(asyncio.__file__)), "music_app", "asyncio") + os.sep


@pytest.mark.parametrize(
    "stack",
    [
        _LOOP_RUNNING + ((_ASYNCIO + "windows_events.py", "select"), (_ASYNCIO + "windows_events.py", "recv")),
        _REQUEST_WORK + ((_ASYNCIO + "windows_events.py", "_poll"),),
        _LOOP_RUNNING + ((_APP_ASYNCIO + "windows_events.py", "select"), (_APP_ASYNCIO + "windows_events.py", "_poll")),
    ],
    ids=["another-proactor-call", "poll-called-by-request-code", "app-file-of-the-same-name"],
)
def test_only_the_proactor_selects_own_wait_counts_as_idle(stack):
    from tests.py.asgi_testing import _idle_in_proactor_poll

    assert not _idle_in_proactor_poll(_synthetic_frame(*stack))


def test_the_reported_stack_is_where_most_samples_were_not_where_the_last_one_was():
    """The last sample can fall just after the blocking call, in whatever the loop thread does next."""
    after_the_block = _LOOP_RUNNING + (("C:/app/routes.py", "next_step"),)
    watchdog = _stalled_watchdog_with_samples(_REQUEST_WORK, _REQUEST_WORK, after_the_block)

    watchdog._observe()

    assert "in blocking_handler" in "".join(watchdog._stack.format())


def test_a_block_that_waits_without_cpu_still_fails_and_reports_an_on_time_sampler():
    """Run 51058187926's shape: the loop thread waits in a call that releases the GIL and uses no CPU. The
    sampler, free to run, keeps sampling it, so the stall is request work and fails; the report says how late
    the sampler woke and where every sample was."""
    async def waiting_app(_scope, _receive, send):
        time.sleep(0.4)
        await _respond(send)

    with pytest.raises(EventLoopStall) as stall:
        run_asgi_request(waiting_app, "GET", "/waiting")

    message = str(stall.value)
    samples = re.search(r"samples: (\d+) request work;", message)
    assert samples and int(samples.group(1)) >= 1, message
    assert re.search(r"sampler: \d+ passes, woke at most \d+ ms late", message), message
    assert re.search(r"innermost frames: waiting_app \(test_asgi_event_loop_watchdog\.py:\d+\) x\d+;", message), message


def _slow_first_reads(monkeypatch, seconds: float) -> None:
    """Every source file `linecache` reads takes `seconds` to open, as on a cold runner; nothing is cached yet."""
    import linecache
    import tokenize

    real_open = tokenize.open

    def slow_open(filename):
        time.sleep(seconds)
        return real_open(filename)

    linecache.clearcache()
    monkeypatch.setattr(tokenize, "open", slow_open)


def test_a_traceback_formatted_on_the_event_loop_fails_on_a_slow_first_read(monkeypatch):
    import logging

    # Python's own records: the app's logging leaves the source lines out on the loop (test_app_logging.py).
    monkeypatch.setattr(logging, "_logRecordFactory", logging.LogRecord)
    _slow_first_reads(monkeypatch, 0.35)
    logger = logging.getLogger("tests.watchdog.loop_traceback")

    async def logging_app(_scope, _receive, send):
        try:
            raise RuntimeError("the read failed")
        except RuntimeError:
            logger.warning("The read could not be done.", exc_info=True)
        await _respond(send)

    with pytest.raises(EventLoopStall) as stall:
        run_asgi_request(logging_app, "GET", "/logging")

    assert "in updatecache" in str(stall.value)


def test_a_traceback_logged_off_the_event_loop_keeps_it_free_and_logs_the_same_record(monkeypatch, caplog):
    import logging

    from music_app.services.app_logging import log_caught_off_event_loop

    _slow_first_reads(monkeypatch, 0.35)
    logger = logging.getLogger("tests.watchdog.loop_traceback")

    async def logging_app(_scope, _receive, send):
        try:
            raise RuntimeError("the read failed")
        except RuntimeError as error:
            await log_caught_off_event_loop(logger.warning, "The read could not be done: %s.", "folds", error=error)
        await _respond(send)

    with caplog.at_level(logging.WARNING, logger=logger.name):
        status, _headers, _body = run_asgi_request(logging_app, "GET", "/logging")

    assert status == 204
    (record,) = [record for record in caplog.records if record.name == logger.name]
    assert (record.levelname, record.getMessage()) == ("WARNING", "The read could not be done: folds.")
    assert record.exc_info[0] is RuntimeError
    assert "the read failed" in caplog.text and "Traceback" in caplog.text
