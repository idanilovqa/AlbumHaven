"""Keep the library watcher running and catch up on what it missed.

Owner decisions 2026-12-04: a watcher that stops is restarted while the Server settings switch
"automatic recovery" is on (the default). If it cannot be restarted, /health reports the
server unhealthy so the external health watchdog restarts the whole server. With the switch
off nothing is restarted; the app shows "Some library changes may have been missed".
The catch-up runs at startup, after each restart and every 15 minutes.
"""

from __future__ import annotations

from collections.abc import Callable
from threading import Event, Lock, Thread
from time import monotonic

CHECK_SECONDS = 60.0
CATCH_UP_SECONDS = 900.0
# Waits before the next restart attempt; past the last one the server needs restarting.
RESTART_BACKOFF_SECONDS = (60.0, 120.0, 300.0, 600.0)

HEALTHY = "healthy"
RECOVERING = "recovering"
UNRECOVERABLE = "unrecoverable"
STOPPED_RECOVERY_OFF = "stopped_recovery_off"
UNSUPPORTED = "unsupported"


class LibraryRootCatchUpError(RuntimeError):
    """A catch-up failed for these roots only; the others' changes were not missed."""

    def __init__(self, root_ids: frozenset[str]) -> None:
        self.root_ids = frozenset(root_ids)
        super().__init__(f"Library change catch-up could not reconcile roots {sorted(self.root_ids)}.")


class LibraryWatchSupervisor:
    def __init__(
        self,
        *,
        watch_service,
        catch_up: Callable[[bool], object],
        automatic_recovery: Callable[[], bool],
        # Called with the roots that missed changes, or with none when every root may have.
        report_missed_changes: Callable[..., None],
        logger,
        ready: Callable[[], bool] = lambda: True,
        clock: Callable[[], float] = monotonic,
        check_seconds: float = CHECK_SECONDS,
        catch_up_seconds: float = CATCH_UP_SECONDS,
        backoff_seconds: tuple[float, ...] = RESTART_BACKOFF_SECONDS,
    ) -> None:
        self._watch_service = watch_service
        self._catch_up = catch_up
        self._automatic_recovery = automatic_recovery
        self._report_missed_changes = report_missed_changes
        self._logger = logger
        self._ready = ready
        self._clock = clock
        self._check_seconds = check_seconds
        self._catch_up_seconds = catch_up_seconds
        self._backoff_seconds = backoff_seconds
        self._stop = Event()
        self._lock = Lock()
        self._thread: Thread | None = None
        self._status = HEALTHY
        self._failed_restarts = 0
        self._next_restart_at = 0.0
        self._last_catch_up_at: float | None = None

    @property
    def status(self) -> str:
        return self._status

    @property
    def requires_server_restart(self) -> bool:
        """True only while recovery is on and the watcher could not be restarted."""
        return self._status == UNRECOVERABLE

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = Thread(
            target=self._run, name="albumhaven-library-watch-supervisor", daemon=True,
        )
        self._thread.start()

    def stop(self, *, timeout: float = 10.0) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None and thread.ident is not None:
            thread.join(timeout)

    def _run(self) -> None:
        # The first catch-up waits for startup warmup, so it never competes with it.
        while not self._ready():
            if self._stop.wait(5.0):
                return
        self._run_catch_up(include_journal_less_roots=True)
        while not self._stop.wait(self._check_seconds):
            try:
                self.tick()
            except Exception:
                self._logger.exception("Library watcher supervision check failed.")

    def tick(self) -> None:
        with self._lock:
            now = self._clock()
            service = self._watch_service
            if not service.supports_live_events:
                self._status = UNSUPPORTED
                return
            if service.wants_running and not service.is_alive:
                self._recover(now)
                return
            if self._status != HEALTHY:
                self._logger.info("Library watcher is running again.")
            self._status = HEALTHY
            self._failed_restarts = 0
            if (
                self._last_catch_up_at is None
                or now - self._last_catch_up_at >= self._catch_up_seconds
            ):
                self._run_catch_up(include_journal_less_roots=False)

    def _recover(self, now: float) -> None:
        if not self._automatic_recovery():
            if self._status != STOPPED_RECOVERY_OFF:
                self._logger.warning(
                    "Library watcher stopped; automatic recovery is off in Server settings."
                )
                self._report_missed_changes()
            self._status = STOPPED_RECOVERY_OFF
            return
        if self._status == UNRECOVERABLE or now < self._next_restart_at:
            return
        try:
            self._watch_service.restart()
        except Exception:
            self._logger.exception("Library watcher restart failed.")
        if self._watch_service.is_alive:
            self._logger.info(
                "Library watcher restarted after %s failed attempts.", self._failed_restarts,
            )
            self._status = HEALTHY
            self._failed_restarts = 0
            self._run_catch_up(include_journal_less_roots=True)
            return
        self._failed_restarts += 1
        if self._failed_restarts > len(self._backoff_seconds):
            self._logger.error(
                "Library watcher could not be restarted; the server needs restarting."
            )
            self._status = UNRECOVERABLE
            self._report_missed_changes()
            return
        self._status = RECOVERING
        self._next_restart_at = now + self._backoff_seconds[self._failed_restarts - 1]

    def _run_catch_up(self, *, include_journal_less_roots: bool) -> None:
        self._last_catch_up_at = self._clock()
        try:
            self._catch_up(include_journal_less_roots)
        except LibraryRootCatchUpError as error:
            self._logger.exception("Library change catch-up failed.")
            self._report_missed_changes(error.root_ids)
        except Exception:
            self._logger.exception("Library change catch-up failed.")
            self._report_missed_changes()
