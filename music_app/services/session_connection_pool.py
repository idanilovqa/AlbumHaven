"""The pool of session connections, which opens a returned one's replacement when no request runs.

A session connection is never lent twice: the pool closes it as it is returned, so its advisory locks end with it, and
opens another in its place. A save returns two at its end. Opened right then, both took processor time from the
requests beside it: /status beside a title save took 73 ms in the median instead of 50 (run 53326251971, 16 pairs)."""
from __future__ import annotations

from collections import deque
from functools import cache
from threading import Lock, local
from time import monotonic

from music_app.services import foreground_requests

try:
    from psycopg_pool.pool import AddConnection, MaintenanceTask
except ImportError:  # pragma: no cover - schema-independent tooling stays importable
    AddConnection = MaintenanceTask = object

# The page's next request comes right after an answer, so a replacement waits until none has run for this long.
QUIET_SECONDS = 0.1
# Under steady requests, and in a worker whose server never falls quiet, it opens after this long all the same.
LONGEST_WAIT_SECONDS = 2.0


class _FillInQuiet(MaintenanceTask):
    def _run(self, pool) -> None:
        pool.fill_one_in_quiet(self)


@cache
def session_pool_class(pool_class):
    """`pool_class` with a returned connection's replacement put off. What the pool does for any other reason (its
    minimum, growth, a retry, a broken idle connection) stays at once."""

    class SessionConnectionPool(pool_class):
        def __init__(self, **options):
            self._returning = local()
            self._places_lock = Lock()
            self._empty_places: deque[float] = deque()  # until when each may stay empty; the pool counts them
            self._looking = False  # whether a task is under way that fills them, one after the other
            super().__init__(**options)

        def putconn(self, conn) -> None:
            # The return, and so the mark, stays on this thread. A pool with a `reset` function would return the
            # connection on a worker, and its replacement would open at once again.
            self._returning.now = True
            try:
                super().putconn(conn)
            finally:
                self._returning.now = False

        def run_task(self, task) -> None:
            if not (isinstance(task, AddConnection) and getattr(self._returning, "now", False)):
                super().run_task(task)
                return
            with self._places_lock:
                self._empty_places.append(monotonic() + LONGEST_WAIT_SECONDS)
                looking, self._looking = self._looking, True
            if not looking:
                self.schedule_task(_FillInQuiet(self), QUIET_SECONDS)

        def fill_one_in_quiet(self, task) -> None:
            with self._places_lock:
                if not self._empty_places:
                    self._looking = False
                    return
                wait = min(QUIET_SECONDS - foreground_requests.quiet_seconds(), self._empty_places[0] - monotonic())
                if wait <= 0:
                    self._empty_places.popleft()
            if wait > 0:
                self.schedule_task(task, wait)
                return
            AddConnection(self)._run(self)  # on this worker, so the next one waits until it is open
            self.run_task(task)

        def _fill_one_now(self) -> bool:
            with self._places_lock:
                if not self._empty_places:
                    return False
                self._empty_places.popleft()
            self.run_task(AddConnection(self))
            return True

        def _maybe_grow_pool(self) -> None:
            # The pool calls this for a lease that found no connection. An empty place is filled before the pool grows:
            # one lease needs one connection, and a full pool, which counts its empty places, would not grow at all.
            if not self._fill_one_now():
                super()._maybe_grow_pool()

        def check(self) -> None:
            self._fill_one_now()  # asked for by a lease on a pool that has no live connection left
            super().check()

    return SessionConnectionPool
