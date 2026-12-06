"""Runs start-up readiness's background relation build again after it failed or the index was parked (owner,
2026-12-04).

A scan that finds the relations missing because start-up readiness failed no longer rebuilds them inline, and the
library does not wait for a restart; a parked index (the reconciliation owner's one-time compatibility backfill
failed for it) does not wait for a Full Rescan. The scan, or the parking owner, asks this owner, which reruns the
start-up owner's own build (``ensure_runtime_relation_projection_ready``; it rebuilds a parked index from the
inventory) on a thread of its own after each delay of ``RETRY_DELAYS_SECONDS``.
The wait shows in the status's relations step, so open pages poll and refresh once an attempt publishes; each
attempt reports its own phases there, as at start-up. The failure stays visible meanwhile
(``relation_projection.rebuild_reason`` and ``last_error``). After the last attempt the failure stays shown and
nothing reruns it in this process: a Full Rescan, which the user starts, rebuilds the relations.
One round runs at a time; it is cancelled at shutdown.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, MutableMapping, Sequence
import logging
import threading

from music_app.services.relation_reconciliation import relations_status_fields, unpark_relation_reconciliation

_LOGGER = logging.getLogger("music_app")
# Five attempts, about 18 minutes from the first request to the last attempt.
RETRY_DELAYS_SECONDS: Sequence[float] = (10.0, 30.0, 120.0, 300.0, 600.0)
_NOTICE = "Library relationships could not be prepared"
_OWNERS: dict[str, "StartupRelationRetry"] = {}
_OWNERS_LOCK = threading.Lock()


def request_startup_relation_retry(config: Mapping[str, object]) -> bool:
    """Start (or join) this process's retry round; whether one now runs. Never waits."""
    with _OWNERS_LOCK:
        owner = _OWNERS.get(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or ""))
    return owner.request() if owner is not None else False


class StartupRelationRetry:
    def __init__(
        self,
        config: Mapping[str, object],
        library_state: MutableMapping[str, object],
        *,
        rebuild: Callable[[threading.Event], object],
        logger: logging.Logger | None = None,
        delays: Sequence[float] = RETRY_DELAYS_SECONDS,
    ) -> None:
        self._config = config
        self._state = library_state
        self._rebuild = rebuild
        self._logger = logger or _LOGGER
        self._delays = tuple(delays) or (RETRY_DELAYS_SECONDS[0],)
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._spent = False
        self._key = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "")
        with _OWNERS_LOCK:
            _OWNERS[self._key] = self

    def request(self) -> bool:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return True
            if self._stop.is_set() or self._spent:
                return False
            self._thread = threading.Thread(target=self._run, name="albumhaven-relation-startup-retry", daemon=True)
            self._thread.start()
            return True

    def stop(self, timeout: float = 30.0) -> None:
        self._stop.set()
        with _OWNERS_LOCK:
            if _OWNERS.get(self._key) is self:
                _OWNERS.pop(self._key)
        thread = self._thread
        if thread is not None:
            thread.join(timeout)

    def _run(self) -> None:
        from music_app.services.relation_projection_postgres import RelationReconciliationRequired

        attempts = len(self._delays)
        # The failure the next attempt follows: start-up readiness's own, then each failed attempt's.
        cause = str(self._state.get("relation_projection_failure") or self._state.get("last_error") or "")
        for attempt, delay in enumerate(self._delays, start=1):
            self._state.update({
                **relations_status_fields({
                    "state": "running", "step": attempt, "steps": attempts,
                    "phase": f"Retrying artist relations in {delay:.0f} s (attempt {attempt} of {attempts})",
                }),
                "relation_projection_rebuild_reason": "startup_rebuild_retrying",
                "last_error": f"{_NOTICE}{f' ({cause})' if cause else ''}; "
                              f"retrying in {delay:.0f} s (attempt {attempt} of {attempts}).",
            })
            if self._stop.wait(delay):
                return
            try:
                # Start-up readiness writes its own progress, outcome and failure into the state.
                self._rebuild(self._stop)
            except InterruptedError:
                return
            except RelationReconciliationRequired:
                # Readiness handed the stored rows to the reconciliation owner, which reconciles from here.
                return
            except Exception as error:
                self._logger.warning("Relation start-up retry %s of %s failed.", attempt, attempts, exc_info=True)
                cause = str(error) or type(error).__name__
                continue
            self._logger.info("Relation start-up retry %s of %s prepared the library relationships.", attempt, attempts)
            unpark_relation_reconciliation(self._config)
            if str(self._state.get("last_error") or "").startswith(_NOTICE):
                self._state["last_error"] = None
            return
        self._spent = True
        self._logger.error("Relation start-up retries exhausted after %s attempts; a Full Rescan rebuilds them.",
                           attempts)
        self._state.update({
            **relations_status_fields({"state": "failed"}),
            "relation_projection_rebuild_reason": "startup_rebuild_failed",
            "last_error": f"{_NOTICE} after {attempts} attempts ({cause}); a Full Rescan prepares them.",
        })
