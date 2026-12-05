"""DIAGNOSTIC BRANCH ONLY, never merged: per-request database counters for the 12-04 search
regression comparison (base vs #239). Each HTTP response carries an
``X-Album-Haven-Request-Timing`` header with total time, statements, statement time, leases and
lease wait, counted on pooled connections while the request is handled."""
from __future__ import annotations

import contextvars
from time import perf_counter

HEADER = b"x-album-haven-request-timing"
_current: contextvars.ContextVar[dict | None] = contextvars.ContextVar("request_timing", default=None)


def statement(elapsed_seconds: float) -> None:
    counters = _current.get()
    if counters is not None:
        counters["statements"] += 1
        counters["statement_ms"] += elapsed_seconds * 1000


def lease(wait_seconds: float) -> None:
    counters = _current.get()
    if counters is not None:
        counters["leases"] += 1
        counters["lease_wait_ms"] += wait_seconds * 1000


def counting_cursor_class(base):
    class _CountingCursor(base):
        def execute(self, *args, **kwargs):
            started = perf_counter()
            try:
                return super().execute(*args, **kwargs)
            finally:
                statement(perf_counter() - started)

        def executemany(self, *args, **kwargs):
            started = perf_counter()
            try:
                return super().executemany(*args, **kwargs)
            finally:
                statement(perf_counter() - started)

    return _CountingCursor


class RequestTimingMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        counters = {"statements": 0, "statement_ms": 0.0, "leases": 0, "lease_wait_ms": 0.0}
        token = _current.set(counters)
        started = perf_counter()

        async def send_with_timing(message):
            if message["type"] == "http.response.start":
                value = (
                    f"total_ms={(perf_counter() - started) * 1000:.1f};statements={counters['statements']};"
                    f"statement_ms={counters['statement_ms']:.1f};leases={counters['leases']};"
                    f"lease_wait_ms={counters['lease_wait_ms']:.1f}"
                )
                message = {**message, "headers": [*message.get("headers", []), (HEADER, value.encode())]}
            await send(message)

        try:
            await self.app(scope, receive, send_with_timing)
        finally:
            _current.reset(token)
