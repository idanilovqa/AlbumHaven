"""Where an app-shell document's time goes, from its arrival to its first byte (FTC-GALLERY-NAV-036).

The first gallery load sometimes waited 0.6-1.5 s for its document while the index handler itself took
under 100 ms: before the handler, in the `/` redirect, or after the handler returned. The outermost
middleware times each app-shell document request; the index handler and the cover-reference rewrite mark
their own stretches on it. At the response start it logs one line; only under the E2E harness, which sets
SERVER_TIMING_ENV, does the response also carry the split as a `Server-Timing` header (`/` and `/albums` are
public, so anonymous visitors never see it). Diagnostics only: no reads, no waits, nothing kept after the
response starts.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable

from music_app.services.app_logging import log_app_message

# Test-only: set to "1" by the E2E app (tests/e2e/support/isolatedLibraryApp.py); unset in production.
SERVER_TIMING_ENV = "ALBUM_HAVEN_E2E_SERVER_TIMING"
DOCUMENT_PATHS = frozenset({"/", "/albums", "/loose-tracks"})
_STATE_KEY = "document_request_timing"
_LOGGER = logging.getLogger("music_app")
# (Server-Timing name, start mark, end mark), in the order a document passes through them.
SEGMENTS = (
    ("before-handler", "arrived", "handler_started"),
    ("handler", "handler_started", "handler_returned"),
    ("after-handler", "handler_returned", "response_started"),
    ("cover-rewrite", "rewrite_started", "rewrite_finished"),
    ("first-byte", "arrived", "response_started"),
)


class _DocumentMarks(dict):
    """Clock readings by mark name, for one document request."""

    def __init__(self, clock: Callable[[], int]):
        super().__init__(arrived=clock())
        self.clock = clock

    def mark(self, name: str) -> None:
        self[name] = self.clock()


def mark_document_timing(scope, mark: str) -> None:
    """Records `mark` on the request's document timing; a request that is not timed ignores it."""
    marks = scope.get("state", {}).get(_STATE_KEY)
    if marks is not None:
        marks.mark(mark)


def document_timing_segments(marks) -> dict[str, float]:
    """Milliseconds per segment whose two marks were both recorded."""
    return {
        name: round((marks[end] - marks[start]) / 1_000_000, 1)
        for name, start, end in SEGMENTS
        if start in marks and end in marks
    }


class DocumentRequestTiming:
    """Pure ASGI middleware; installed outermost, so its marks bracket every other layer."""

    def __init__(self, app, *, clock: Callable[[], int] = time.perf_counter_ns, server_timing: bool | None = None):
        self.app = app
        self._clock = clock
        self._server_timing = (
            os.environ.get(SERVER_TIMING_ENV) == "1" if server_timing is None else server_timing
        )

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "GET" or scope["path"] not in DOCUMENT_PATHS:
            await self.app(scope, receive, send)
            return
        marks = _DocumentMarks(self._clock)
        scope.setdefault("state", {})[_STATE_KEY] = marks

        async def send_timed(message):
            if message["type"] == "http.response.start":
                marks.mark("response_started")
                segments = document_timing_segments(marks)
                if self._server_timing:
                    header = ", ".join(f"{name};dur={duration}" for name, duration in segments.items())
                    message = {**message, "headers": [*message.get("headers", []), (b"server-timing", header.encode())]}
                log_app_message(
                    _LOGGER, "Document request timing", level="info",
                    path=scope["path"], status=message.get("status"), **{
                        f"{name.replace('-', '_')}_ms": duration for name, duration in segments.items()
                    },
                )
            await send(message)

        await self.app(scope, receive, send_timed)
