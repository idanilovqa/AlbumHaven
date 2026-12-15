"""Temporary diagnostic pytest plugin (never merged): times each step of the cover HTTP request
before urlopen in test_automatic_http_request_uses_remaining_budget, without changing the test.
Writes one line per run of that test to ALBUM_HAVEN_COVER_DIAG."""

import os
import time

TARGET = "test_automatic_http_request_uses_remaining_budget"
_phases: dict[str, float] = {}
_active = False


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


def pytest_runtest_call(item):
    global _active
    _active = item.name == TARGET
    _phases.clear()


def pytest_runtest_teardown(item):
    global _active
    if _active and os.environ.get("ALBUM_HAVEN_COVER_DIAG"):
        with open(os.environ["ALBUM_HAVEN_COVER_DIAG"], "a", encoding="utf-8") as out:
            out.write(f"{time.time():.1f} {os.environ.get('PYTEST_XDIST_WORKER', '')} "
                      + " ".join(f"{key}={value:.1f}" for key, value in _phases.items()) + "\n")
    _active = False
