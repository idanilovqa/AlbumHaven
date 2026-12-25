"""An announcement larger than one notification travels as parts.

Postgres refuses a NOTIFY payload of 8000 bytes or more. An announcement's size follows its content (a watcher
pass over a whole root names every album and file it touched), so a larger one is sent as several notifications
of one transaction and put together again by the process that hears them. One that fits is sent as before.
"""
from __future__ import annotations

import base64
import json
import threading
import time
import uuid
from collections.abc import Callable

PART_KIND = "announcement-part"
# Bytes of one notification that carry the announcement; base64 and the part's own fields stay under the limit.
PART_BYTES = 5000
MAX_PAYLOAD_BYTES = 7000
# How long parts wait for the rest. Postgres queues one transaction's notifications together, so the rest is
# missing only when the listener's connection was lost between them.
PART_SECONDS = 60.0


def payloads(announcement: str) -> list[str]:
    """The notification payloads that carry `announcement`: itself when it fits, otherwise its parts."""
    data = announcement.encode("utf-8")
    if len(data) <= MAX_PAYLOAD_BYTES:
        return [announcement]
    identity = uuid.uuid4().hex
    chunks = [data[start:start + PART_BYTES] for start in range(0, len(data), PART_BYTES)]
    return [
        json.dumps({"kind": PART_KIND, "id": identity, "index": index, "count": len(chunks),
                    "data": base64.b64encode(chunk).decode("ascii")})
        for index, chunk in enumerate(chunks)
    ]


class PartAssembler:
    """Holds the parts of at most one announcement and gives it back whole with its last part.

    Nothing of an announcement is applied before all of it is there. Parts are dropped, never applied, when
    anything else arrives before the rest (another announcement, or a part of another one) and when the rest
    has not arrived within `PART_SECONDS` (`drop_stale`, from the runner's maintenance)."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._identity: str | None = None
        self._received: dict[int, bytes] = {}
        self._started = 0.0

    def take(self, part: dict[str, object]) -> str | None:
        identity, count = str(part["id"]), int(part["count"])  # type: ignore[arg-type]
        data = base64.b64decode(str(part["data"]))
        with self._lock:
            if identity != self._identity:
                self._identity, self._received, self._started = identity, {}, self._clock()
            self._received[int(part["index"])] = data  # type: ignore[arg-type]
            if len(self._received) < count:
                return None
            received, self._identity, self._received = self._received, None, {}
        return b"".join(received[index] for index in range(count)).decode("utf-8")

    def drop(self) -> bool:
        """Forget the waiting parts; True when there were any."""
        with self._lock:
            waiting = self._identity is not None
            self._identity, self._received = None, {}
        return waiting

    def drop_stale(self) -> bool:
        with self._lock:
            stale = self._identity is not None and self._clock() - self._started >= PART_SECONDS
            if stale:
                self._identity, self._received = None, {}
        return stale
