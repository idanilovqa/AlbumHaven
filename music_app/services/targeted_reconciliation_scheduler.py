"""Coalesced, bounded scheduling for targeted library reconciliation."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass
import logging
from pathlib import Path
from threading import Event, RLock
from typing import Any

from music_app.services.library_event_coordinator import (
    CoordinatorProblem,
    TargetedMove,
    TargetedReconciliationRequest,
    merge_file_count_changes,
)
from music_app.services.runtime_shutdown import create_daemon_executor


class LibraryRootUnavailableError(OSError):
    """A catch-up could not access one configured library root."""

    def __init__(self, root_id: str) -> None:
        self.root_id = str(root_id or "").strip()
        super().__init__(f"Library watcher catch-up root is unavailable: {self.root_id}")


class LibraryCatchUpRootsFailedError(RuntimeError):
    """A whole-root catch-up tried every root of its batch; these failed, the rest recovered."""

    def __init__(self, *, failed: frozenset[str], unavailable: frozenset[str]) -> None:
        self.failed = frozenset(failed)
        self.unavailable = frozenset(unavailable)
        super().__init__(
            f"Library watcher catch-up failed for roots {sorted(self.failed)};"
            f" unavailable: {sorted(self.unavailable)}"
        )


@dataclass(frozen=True, slots=True)
class _CatchUpBatch:
    root_ids: frozenset[str]

    @property
    def root_id(self) -> str:
        return min(self.root_ids, default="")


# Timed retries a root lets pass after its first, second and every further failure in a row.
_RETRIES_TO_PASS = (0, 1, 3)


class TargetedReconciliationScheduler:
    """Run one reconciliation at a time and coalesce queued work by root."""

    def __init__(
        self,
        *,
        reconcile: Callable[[TargetedReconciliationRequest], object],
        catch_up: Callable[[frozenset[str]], object],
        record_problem: Callable[[CoordinatorProblem], object],
        clear_recovered: Callable[[frozenset[str]], object],
        max_pending_roots: int = 256,
        executor: Any | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        self._reconcile = reconcile
        self._catch_up = catch_up
        self._record_problem = record_problem
        self._clear_recovered = clear_recovered
        self._max_pending_roots = max(1, int(max_pending_roots))
        self._executor = executor or create_daemon_executor(
            max_workers=1,
            thread_name_prefix="albumhaven-targeted-reconciliation",
        )
        self._logger = logger or logging.getLogger("music_app")
        self._lock = RLock()
        self._idle = Event()
        self._idle.set()
        self._active = False
        self._pending: OrderedDict[str, TargetedReconciliationRequest] = OrderedDict()
        self._catch_up_roots: set[str] = set()
        self._failed_catch_up_roots: set[str] = set()
        # Each failed root's failures in a row, and how many of the timed retries it still lets pass.
        self._failures_in_a_row: dict[str, int] = {}
        self._retries_to_pass: dict[str, int] = {}
        self._stopped = False

    def submit(self, request: TargetedReconciliationRequest) -> bool:
        affected_roots = _affected_root_ids(request)
        dispatch: TargetedReconciliationRequest | None = None
        overflow_roots: frozenset[str] = frozenset()
        with self._lock:
            if self._stopped:
                return False
            retry_roots = affected_roots.intersection(self._failed_catch_up_roots)
            if retry_roots:
                self._failed_catch_up_roots.difference_update(retry_roots)
                self._catch_up_roots.update(retry_roots)
            if not self._active:
                self._active = True
                self._idle.clear()
                dispatch = request
            else:
                pending = self._pending.get(request.root_id)
                if pending is not None:
                    self._pending[request.root_id] = _merge_requests(pending, request)
                elif len(self._pending) < self._max_pending_roots:
                    self._pending[request.root_id] = request
                else:
                    overflow_roots = affected_roots.difference(
                        self._catch_up_roots,
                        self._failed_catch_up_roots,
                    )
                    self._catch_up_roots.update(affected_roots)
                    # Recovery cannot overtake durable overflow persistence.
                    # The active completion callback must wait for this lock
                    # before it can dispatch and later clear the catch-up.
                    self._record_problems("overflow", overflow_roots)
        if dispatch is not None:
            self._dispatch_request(dispatch)
        return True

    def request_catch_up(self, root_ids: frozenset[str]) -> bool:
        """Admit already-recorded watcher failures to the serial recovery lane."""
        roots = {str(root_id).strip() for root_id in root_ids if str(root_id).strip()}
        dispatch = False
        with self._lock:
            if self._stopped or not roots:
                return False
            self._failed_catch_up_roots.difference_update(roots)
            self._catch_up_roots.update(roots)
            if not self._active:
                self._active = True
                self._idle.clear()
                dispatch = True
        if dispatch:
            self._advance()
        return True

    def retry_failed_catch_ups(
        self, *, exclude: frozenset[str], readable: Callable[[str], bool] | None = None,
    ) -> frozenset[str]:
        """Queue again the root catch-ups that failed, except `exclude` (roots the watcher skipped) and those
        `readable` says cannot be read now (one check per failed root): a root that went away again waits, rather
        than reserving every file of it on each retry. Called every 15 minutes: a root is tried again after 15
        minutes, then after 30, then every hour, for one file that can never be read keeps failing it. Their ids."""
        with self._lock:
            roots = frozenset(self._failed_catch_up_roots - set(exclude))
        if readable is not None:
            away = frozenset(root_id for root_id in sorted(roots) if not readable(root_id))
            roots -= away
            with self._lock:
                self._forget_failures(away)
        with self._lock:
            passed = frozenset(root_id for root_id in roots if self._retries_to_pass.get(root_id, 0) > 0)
            for root_id in passed:
                self._retries_to_pass[root_id] -= 1
        roots -= passed
        if roots:
            self.request_catch_up(roots)
        return roots

    def remember_failed_catch_ups(self, root_ids: frozenset[str]) -> None:
        """Root catch-ups that failed outside this lane (the supervisor's own at its start), for the next retry."""
        with self._lock:
            if not self._stopped:
                self._failed_catch_up_roots.update(root_ids - self._catch_up_roots)
                self._count_failures(root_ids)

    def _count_failures(self, root_ids: frozenset[str]) -> bool:
        """Notes another failure of these roots; whether it is the first in a row of any of them."""
        for root_id in root_ids:
            failures = self._failures_in_a_row.get(root_id, 0) + 1
            self._failures_in_a_row[root_id] = failures
            self._retries_to_pass[root_id] = _RETRIES_TO_PASS[min(failures, len(_RETRIES_TO_PASS)) - 1]
        return any(self._failures_in_a_row[root_id] == 1 for root_id in root_ids)

    def _forget_failures(self, root_ids: frozenset[str]) -> None:
        for root_id in root_ids:
            self._failures_in_a_row.pop(root_id, None)
            self._retries_to_pass.pop(root_id, None)

    def wait_for_idle(self, *, timeout: float | None = None) -> bool:
        return self._idle.wait(timeout)

    def shutdown(
        self,
        *,
        wait: bool = False,
        timeout: float | None = None,
        cancel_futures: bool = True,
    ) -> bool:
        with self._lock:
            self._stopped = True
            self._pending.clear()
            self._catch_up_roots.clear()
            self._failed_catch_up_roots.clear()
            if not self._active:
                self._idle.set()
        if wait:
            quiesced = self._idle.wait(timeout)
            self._executor.shutdown(
                wait=quiesced,
                cancel_futures=cancel_futures,
            )
            return quiesced
        self._executor.shutdown(wait=False, cancel_futures=cancel_futures)
        return self._idle.is_set()

    def _dispatch_request(self, request: TargetedReconciliationRequest) -> None:
        try:
            future = self._executor.submit(self._reconcile, request)
        except Exception:
            self._logger.exception("Unable to submit targeted library reconciliation.")
            future = None
        if future is None:
            roots = _affected_root_ids(request)
            with self._lock:
                self._catch_up_roots.update(roots)
            self._record_problems("overflow", roots)
            self._advance()
            return
        future.add_done_callback(
            lambda completed: self._complete_request(completed, request)
        )

    def _complete_request(
        self,
        completed: Future,
        request: TargetedReconciliationRequest,
    ) -> None:
        try:
            completed.result()
        except Exception:
            self._logger.exception("Targeted library reconciliation failed.")
            self._record_problems("reconciliation_failed", _affected_root_ids(request))
        self._advance()

    def _dispatch_catch_up(self, root_ids: frozenset[str]) -> None:
        batch = _CatchUpBatch(root_ids)
        try:
            future = self._executor.submit(self._run_catch_up, batch)
        except Exception:
            self._logger.exception("Unable to submit library watcher catch-up.")
            future = None
        if future is None:
            with self._lock:
                self._failed_catch_up_roots.update(root_ids)
            self._record_problems("reconciliation_failed", root_ids)
            self._advance()
            return
        future.add_done_callback(
            lambda completed: self._complete_catch_up(completed, batch)
        )

    def _run_catch_up(self, batch: _CatchUpBatch) -> object:
        return self._catch_up(batch.root_ids)

    def _complete_catch_up(self, completed: Future, batch: _CatchUpBatch) -> None:
        try:
            completed.result()
        except LibraryCatchUpRootsFailedError as error:
            # Each root's own outcome: only the roots that failed stay marked (sandbox1, 2026-12-07).
            failed = error.failed & batch.root_ids
            unavailable = error.unavailable & batch.root_ids
            self._log_failure(failed)
            with self._lock:
                self._forget_failures(batch.root_ids - failed)
                self._failed_catch_up_roots.update(failed | unavailable)
            self._record_problems("root_unavailable", unavailable)
            self._record_problems("reconciliation_failed", failed)
            self._clear_recovered_roots(batch.root_ids - failed - unavailable)
        except Exception as error:
            self._log_failure(batch.root_ids)
            with self._lock:
                self._failed_catch_up_roots.update(batch.root_ids)
            if isinstance(error, LibraryRootUnavailableError) and error.root_id in batch.root_ids:
                self._record_problems("root_unavailable", frozenset({error.root_id}))
            else:
                self._record_problems("reconciliation_failed", batch.root_ids)
        else:
            with self._lock:
                self._forget_failures(batch.root_ids)
            self._clear_recovered_roots(batch.root_ids)
        self._advance()

    def _log_failure(self, root_ids: frozenset[str]) -> None:
        """The error with its stack for the first failure in a row, one line for each that follows."""
        with self._lock:
            first = self._count_failures(root_ids)
        if first or not root_ids:
            self._logger.exception("Library watcher catch-up failed.")
        else:
            self._logger.warning("Library watcher catch-up failed again for roots %s.", sorted(root_ids))

    def _clear_recovered_roots(self, root_ids: frozenset[str]) -> None:
        if not root_ids:
            return
        try:
            self._clear_recovered(root_ids)
        except Exception:
            self._logger.exception("Unable to clear recovered library watcher health.")
            with self._lock:
                self._failed_catch_up_roots.update(root_ids)
            self._record_problems("reconciliation_failed", root_ids)

    def _advance(self) -> None:
        request: TargetedReconciliationRequest | None = None
        catch_up_roots: frozenset[str] = frozenset()
        with self._lock:
            if self._stopped:
                self._active = False
                self._idle.set()
                return
            if self._pending:
                _root_id, request = self._pending.popitem(last=False)
            elif self._catch_up_roots:
                catch_up_roots = frozenset(self._catch_up_roots)
                self._catch_up_roots.clear()
            else:
                self._active = False
                self._idle.set()
                return
        if request is not None:
            self._dispatch_request(request)
        else:
            self._dispatch_catch_up(catch_up_roots)

    def _record_problems(self, code: str, root_ids: frozenset[str]) -> None:
        for root_id in sorted(root_ids):
            try:
                self._record_problem(CoordinatorProblem(code, root_id))
            except Exception:
                self._logger.exception("Unable to persist library watcher health problem.")


def _affected_root_ids(request: TargetedReconciliationRequest) -> frozenset[str]:
    root_ids = {str(request.root_id)}
    for move in request.moves:
        root_ids.add(str(move.source_root_id))
        root_ids.add(str(move.destination_root_id))
    return frozenset(root_id for root_id in root_ids if root_id)


def _merge_requests(
    earlier: TargetedReconciliationRequest,
    later: TargetedReconciliationRequest,
) -> TargetedReconciliationRequest:
    later_deleted_paths = set(later.deleted_paths)
    later_deleted_subtrees = set(later.deleted_subtrees)
    later_move_sources = {move.source for move in later.moves}

    def deleted_later(path: Path) -> bool:
        return (
            path in later_deleted_paths
            or path in later_move_sources
            or any(
                parent == path or parent in path.parents
                for parent in later_deleted_subtrees
            )
        )

    moves: dict[tuple[Path, Path, str, str], TargetedMove] = {
        (
            move.source,
            move.destination,
            move.source_root_id,
            move.destination_root_id,
        ): move
        for move in (*earlier.moves, *later.moves)
    }
    return TargetedReconciliationRequest(
        root_id=earlier.root_id,
        paths=(
            frozenset(path for path in earlier.paths if not deleted_later(path))
            | later.paths
        ),
        deleted_paths=(earlier.deleted_paths - later.paths) | later.deleted_paths,
        deleted_subtrees=earlier.deleted_subtrees | later.deleted_subtrees,
        moves=tuple(moves.values()),
        preserved_subtrees=earlier.preserved_subtrees | later.preserved_subtrees,
        file_count_changes=merge_file_count_changes(earlier.file_count_changes, later.file_count_changes),
    )


__all__ = ("TargetedReconciliationScheduler",)
