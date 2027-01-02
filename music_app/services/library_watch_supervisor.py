"""Keep the library watcher running and catch up on what it missed.

Owner decisions 2026-12-04: a watcher that stops is restarted while the Server settings switch
"automatic recovery" is on (the default). If it cannot be restarted, /health reports the
server unhealthy so the external health watchdog restarts the whole server. With the switch
off nothing is restarted; the app shows "Some library changes may have been missed".
The catch-up runs at startup, after each restart and every 15 minutes.

Owner Q57, 2026-12-21: each check also probes the roots the watcher could not read when it started (one directory
check each), watches those readable again and catches up only those roots at once. Root catch-ups that failed are
retried with the 15-minute catch-up (a whole-root catch-up reads the root, so never every minute), so a warning
clears once its root is back without waiting for an event the unwatched root cannot send.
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


class LibraryCatchUpStopped(Exception):
    """The supervisor was stopped while its catch-up ran, and the catch-up ended at its next stop check.

    A stopped pass is a crashed pass (playback-media, PR Gates 2026-12-24: a stop waited its whole 10 s for a
    start-up catch-up that never looked for it). It saves no journal checkpoint and requests no folder check, so
    the next start reads the same journal span and the same whole roots again; what it had already reconciled
    stays, because reading a folder again changes nothing. No root is marked as having missed changes.
    """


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
        # Queue a whole-root catch-up of these roots (the targeted scheduler's serial recovery lane).
        request_root_recovery: Callable[[frozenset[str]], object] = lambda _root_ids: None,
        # Queue again the root catch-ups that failed, except these roots the watcher still cannot read.
        retry_failed_root_recovery: Callable[[frozenset[str]], object] = lambda _skipped: None,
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
        self._request_root_recovery = request_root_recovery
        self._retry_failed_root_recovery = retry_failed_root_recovery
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
        self._last_failed_root_retry_at: float | None = None
        # A pass that includes drives without a readable journal neither ended nor had its failure recorded:
        # the next one includes them.
        self._whole_roots_owed = False

    @property
    def status(self) -> str:
        return self._status

    @property
    def requires_server_restart(self) -> bool:
        """True only while recovery is on and the watcher could not be restarted."""
        return self._status == UNRECOVERABLE

    @property
    def stopping(self) -> bool:
        """True from ``stop`` on: the running catch-up ends at its next check with ``LibraryCatchUpStopped``."""
        return self._stop.is_set()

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
            self._recover_roots(now)
            if (
                self._last_catch_up_at is None
                or now - self._last_catch_up_at >= self._catch_up_seconds
            ):
                self._run_catch_up(include_journal_less_roots=False)

    def _recover_roots(self, now: float) -> None:
        attach = getattr(self._watch_service, "attach_recovered_roots", None)
        recovered = frozenset(attach()) if callable(attach) else frozenset()
        if recovered:
            self._logger.info("%s library root(s) can be read again; catching up on them.", len(recovered))
            self._request_root_recovery(recovered)
        if (
            self._last_failed_root_retry_at is None
            or now - self._last_failed_root_retry_at >= self._catch_up_seconds
        ):
            self._last_failed_root_retry_at = now
            self._retry_failed_root_recovery(frozenset(getattr(self._watch_service, "skipped_root_ids", ())))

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
        """Never raises: the start-up pass runs outside ``tick``, and an error there would end the supervision."""
        self._last_catch_up_at = self._clock()
        self._whole_roots_owed = include_journal_less_roots or self._whole_roots_owed
        try:
            self._catch_up(self._whole_roots_owed)
        except LibraryCatchUpStopped:
            self._logger.info("Library change catch-up stopped with its supervisor; the next start runs it again.")
            return
        except Exception as error:
            self._logger.exception("Library change catch-up failed.")
            try:
                self._report_missed_changes(error.root_ids if isinstance(error, LibraryRootCatchUpError) else None)
            except Exception:
                self._logger.exception("Missed library changes could not be recorded; the next catch-up covers them.")
                return
        self._whole_roots_owed = False
