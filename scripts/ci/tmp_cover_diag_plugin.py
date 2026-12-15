"""Temporary diagnostic pytest plugin (never merged).

- Logs every full (gen-2) garbage collection of 100 ms or more, with the test running.
- With ALBUM_HAVEN_DIAG_FREEZE=1, collects and freezes the heap once after collection, the fix under test.
- After each test file, logs the live object count and the threads alive, so leaks can be attributed.
- Times the steps before urlopen in test_automatic_http_request_uses_remaining_budget.
Lines go to ALBUM_HAVEN_COVER_DIAG."""

import gc
import os
import threading
import time

TARGET = "test_automatic_http_request_uses_remaining_budget"
_phases: dict[str, float] = {}
_active = False
_current_test = ""
_gc_started = [0.0]


def _write(line):
    path = os.environ.get("ALBUM_HAVEN_COVER_DIAG")
    if path:
        with open(path, "a", encoding="utf-8") as out:
            out.write(f"{time.time():.1f} {os.environ.get('PYTEST_XDIST_WORKER', 'main')} {line}\n")


def _gc_callback(phase, info):
    if info.get("generation") != 2:
        return
    if phase == "start":
        _gc_started[0] = time.perf_counter()
        return
    pause_ms = (time.perf_counter() - _gc_started[0]) * 1000
    if pause_ms >= 100:
        _write(f"gc pause_ms={pause_ms:.0f} collected={info.get('collected')} test={_current_test}")


def _timed(name, fn):
    def run(*args, **kwargs):
        started = time.perf_counter()
        try:
            return fn(*args, **kwargs)
        finally:
            if _active:
                _phases[name] = (time.perf_counter() - started) * 1000
    return run


def pytest_configure(config):
    gc.callbacks.append(_gc_callback)
    from music_app.services import cover_provider_http as http
    from music_app.services import cover_provider_deadline as deadline

    http._http_ssl_context = _timed("ssl_ms", http._http_ssl_context)
    http._wait_for_service_slot = _timed("slot_ms", http._wait_for_service_slot)
    real_remaining = http.remaining_automatic_cover_seconds

    def remaining(default):
        if _active and default == 15.0:
            current = deadline._AUTOMATIC_COVER_DEADLINE.get()
            if current is not None:
                _phases["left_before_urlopen_ms"] = (current - time.perf_counter()) * 1000
        return real_remaining(default)

    http.remaining_automatic_cover_seconds = remaining


def pytest_collection_finish(session):
    if os.environ.get("ALBUM_HAVEN_DIAG_FREEZE") == "1":
        started = time.perf_counter()
        gc.collect()
        gc.freeze()
        _write(f"freeze objects={gc.get_freeze_count()} ms={(time.perf_counter() - started) * 1000:.0f}")
    else:
        _write(f"no-freeze objects={len(gc.get_objects())}")


def pytest_runtest_call(item):
    global _active, _current_test
    _current_test = item.nodeid
    _active = item.name == TARGET
    _phases.clear()


def pytest_runtest_teardown(item, nextitem):
    global _active
    if _active:
        _write("target " + " ".join(f"{key}={value:.1f}" for key, value in _phases.items()))
    _active = False


_last_file = [""]


def pytest_runtest_logstart(nodeid, location):
    file = nodeid.split("::")[0]
    if _last_file[0] and file != _last_file[0]:
        names = sorted(thread.name for thread in threading.enumerate() if thread.name != "MainThread")
        _write(f"after-file {_last_file[0]} objects={len(gc.get_objects())} threads={len(names)} "
               f"names={','.join(names)}")
    _last_file[0] = file
