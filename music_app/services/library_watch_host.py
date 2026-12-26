"""The library watcher and the reconciliation behind it, assembled in one owner.

The web lifespan hosts it in `inprocess` mode; background-worker slice 5 hosts the same owner in the worker
process. It holds the filesystem watcher, the event coordinator, the targeted reconciler and its serial
scheduler, the root-change pass, the watcher supervisor with its change catch-up and folder check, and the
start-up catch-up of persisted watcher problems.

Owner, 2026-12-09: nothing here starts a full library scan. A change list the journal cannot give goes to the
background folder check, which resumes from its checkpoint after a restart.
"""

from __future__ import annotations

from datetime import datetime, timezone
from functools import partial
import logging
from pathlib import Path
import sys
import threading
import time

# A reconciliation stops at its next cancellation point once the reconciler is
# stopped; one already publishing gets this long to commit and queue its
# follow-up work before the later "runtime" stage closes the shared pools.
TARGETED_RECONCILIATION_SHUTDOWN_SECONDS = 5.0
CATCH_UP_SCAN_POLL_SECONDS = 5.0
MANUAL_RECOVERY_CALLBACK_KEY = "_LIBRARY_WATCH_MANUAL_RECOVERY_CALLBACK"


class BoundedExecutorAdmission:
    """Bound queued and running work submitted to an owned executor."""

    def __init__(self, executor, *, max_outstanding: int) -> None:
        self._executor = executor
        self._slots = threading.BoundedSemaphore(max(1, int(max_outstanding)))

    def submit(self, function, *args):
        if not self._slots.acquire(blocking=False):
            return None
        try:
            future = self._executor.submit(function, *args)
        except BaseException:
            self._slots.release()
            raise
        future.add_done_callback(lambda _completed: self._slots.release())
        return future

    def shutdown(self, **kwargs) -> None:
        self._executor.shutdown(**kwargs)


def stop_library_watch_runtime(
    *,
    watch_service,
    event_coordinator,
    targeted_executor,
    targeted_reconciler=None,
) -> None:
    try:
        if watch_service is not None:
            watch_service.stop()
    finally:
        try:
            if event_coordinator is not None:
                event_coordinator.stop()
        finally:
            try:
                if targeted_reconciler is not None:
                    targeted_reconciler.stop()
            finally:
                if targeted_executor is not None:
                    stop_targeted_reconciliation(targeted_executor)


def catch_up_timing_line(root_id: str, result: object, seconds: float) -> str:
    """One line for a root's whole-root catch-up: how it ended, what it covered and where its time went.
    Built from what the pass already measured (its ``timings``); a pass that was cut has none."""
    timings = dict(getattr(result, "timings", None) or ())
    build = timings.get("persist.targeted.build_rows", 0.0)
    stored = timings.get("persist.targeted.prepare", 0.0) + timings.get("persist.targeted.membership_context", 0.0)
    phases = (
        ("files_read_s", timings.get("expand_and_reserve_ms", 0.0) + timings.get("read_ms", 0.0)),
        ("stored_entries_s", stored),
        ("album_build_s", build),
        ("write_s", timings.get("persist_ms", 0.0) - stored - build),
        ("after_commit_s", timings.get("after_commit_ms", 0.0)),
    )
    return (
        f"Library watcher catch-up root={root_id} health={getattr(result, 'health', None)} "
        f"files={len(getattr(result, 'active_track_paths', None) or ())} "
        f"albums={len(getattr(result, 'affected_album_keys', None) or ())} seconds={seconds:.1f}"
        + "".join(f" {name}={value / 1000:.1f}" for name, value in phases if timings)
    )


def stop_targeted_reconciliation(targeted_executor) -> None:
    from music_app.services.targeted_reconciliation_scheduler import TargetedReconciliationScheduler

    if not isinstance(targeted_executor, TargetedReconciliationScheduler):
        targeted_executor.shutdown(wait=False, cancel_futures=True)
        return
    bound = TARGETED_RECONCILIATION_SHUTDOWN_SECONDS
    if not targeted_executor.shutdown(wait=True, timeout=bound, cancel_futures=True):
        logging.getLogger("music_app").warning(
            "Library shutdown did not wait for the running targeted reconciliation: it outlasted %s s.",
            bound,
        )


def start_library_watch_supervisor(
    runtime,
    *,
    targeted_reconciler,
    catch_up_library_roots,
    persist_library_watch_problem,
    request_root_recovery=lambda _root_ids: None,
    retry_failed_root_recovery=lambda _skipped_root_ids: None,
    scan_in_progress=None,
    warmup_complete=None,
):
    """Keep the watcher running and catch up on changes it missed (owner, 2026-12-04).
    ``request_root_recovery`` queues a whole-root catch-up for roots with recorded watcher problems, and for roots
    the watcher could not read at start once it can (owner Q57, 2026-12-21); ``retry_failed_root_recovery`` queues
    again the failed root catch-ups except those still-unreadable roots.
    ``scan_in_progress`` and ``warmup_complete`` default to the flags in ``runtime.library_state``; the worker,
    whose scans run in its own scan lane, passes its own.

    Owner, 2026-12-09: nothing here starts a full library scan. A change list the journal cannot
    give goes to the background folder check, which resumes from its checkpoint after a restart."""
    from music_app.services.library_change_catch_up import LibraryChangeCatchUp
    from music_app.services.library_event_coordinator import (
        CoordinatorProblem,
        TargetedReconciliationRequest,
    )
    from music_app.services.library_folder_check import FolderCheckDeferred, LibraryFolderCheck
    from music_app.services.library_folder_check_postgres import LibraryFolderCheckRepository
    from music_app.services.library_roots import get_library_roots
    from music_app.services.library_watch_recovery_postgres import (
        LibraryWatchRecoveryRepository,
    )
    from music_app.services.library_watch_supervisor import (
        LibraryCatchUpStopped,
        LibraryRootCatchUpError,
        LibraryWatchSupervisor,
    )

    repository = LibraryWatchRecoveryRepository(runtime.config)

    def reconcile(root_id, paths, deleted_subtrees) -> None:
        if not runtime.library_watch_health_service.root_allows_destructive_reconciliation(root_id):
            # A root with a recorded watcher problem is caught up whole by its own recovery, which
            # covers these folders too; refusing them here used to fail every root (sandbox1, 2026-12-07).
            request_root_recovery(frozenset({root_id}))
            return
        result = targeted_reconciler.reconcile(
            TargetedReconciliationRequest(
                root_id=root_id, paths=paths, deleted_subtrees=deleted_subtrees,
            ),
            root_healthy=True,
        )
        if getattr(result, "health", None) != "healthy":
            raise LibraryRootCatchUpError(frozenset({root_id}))

    if scan_in_progress is None:
        def scan_in_progress() -> bool:
            return bool(runtime.library_state.get("scan_in_progress"))
    if warmup_complete is None:
        def warmup_complete() -> bool:
            return runtime.library_state.get("startup_warmup_complete") is True

    def reconcile_checked_folders(root_id, *, paths, deleted_paths, deleted_subtrees) -> None:
        result = targeted_reconciler.reconcile(
            TargetedReconciliationRequest(
                root_id=root_id, paths=paths, deleted_paths=deleted_paths,
                deleted_subtrees=deleted_subtrees,
            ),
            root_healthy=runtime.library_watch_health_service
            .root_allows_destructive_reconciliation(root_id),
            interrupted=scan_in_progress,
        )
        health = getattr(result, "health", None)
        if health == "deferred":
            raise FolderCheckDeferred(root_id)
        if health != "healthy":
            raise RuntimeError(f"Library folder check could not reconcile root {root_id}: {health}.")

    def report_missed_changes(root_ids: frozenset[str] | None = None) -> None:
        for root in get_library_roots(runtime.config):
            root_id = str(root.get("id") or "")
            if root_ids is None or root_id in root_ids:
                persist_library_watch_problem(CoordinatorProblem("reconciliation_failed", root_id))

    def automatic_recovery() -> bool:
        try:
            return repository.automatic_recovery_enabled()
        except Exception:
            runtime.logger.exception("Watcher recovery setting unavailable; recovering anyway.")
            return True

    def reconcile_whole_roots(root_ids: frozenset[str]) -> None:
        # Sandbox1, 2026-12-09: the startup catch-up of one journal-less root lost a Postgres deadlock, which
        # marked every root as having missed changes, so a duplicate-copy delete on another root was refused.
        # A deadlock is retried once; a failure marks only the roots this catch-up was reconciling.
        from music_app.services.targeted_reconciliation_scheduler import LibraryCatchUpRootsFailedError

        for attempt in (1, 2):
            try:
                catch_up_library_roots(root_ids, stopping=stopping)
                return
            except LibraryCatchUpStopped:
                raise
            except LibraryCatchUpRootsFailedError as error:
                raise LibraryRootCatchUpError(error.failed | error.unavailable) from error
            except Exception as error:
                if attempt == 1 and getattr(error, "sqlstate", None) == "40P01":
                    runtime.logger.warning("Library change catch-up lost a deadlock; trying it once more.")
                    continue
                raise LibraryRootCatchUpError(root_ids) from error

    def stopping() -> bool:
        return supervisor.stopping

    supervision_started_at = time.monotonic()

    def ready() -> bool:
        # A warmup that failed never sets its flag: catch up anyway after ten minutes.
        return warmup_complete() or time.monotonic() - supervision_started_at >= 600.0

    folder_check = LibraryFolderCheck(
        repository=LibraryFolderCheckRepository(runtime.config),
        roots_provider=lambda: get_library_roots(runtime.config),
        reconcile=reconcile_checked_folders,
        supported_extensions=runtime.config.get("SUPPORTED_EXTENSIONS", ()),
        progress=runtime.library_state,
        logger=runtime.logger,
        scan_in_progress=scan_in_progress,
        ready=ready,
    )
    catch_up = LibraryChangeCatchUp(
        roots_provider=lambda: get_library_roots(runtime.config),
        load_checkpoints=repository.load_checkpoints,
        save_checkpoint=repository.save_checkpoint,
        reconcile=reconcile,
        supported_extensions=runtime.config.get("SUPPORTED_EXTENSIONS", ()),
        reconcile_whole_roots=reconcile_whole_roots,
        start_folder_check=folder_check.request,
        logger=runtime.logger,
        stopping=stopping,
    )
    catch_up_enabled = runtime.config.get("ALBUM_HAVEN_LIBRARY_CHANGE_CATCH_UP", True) is not False
    supervisor = LibraryWatchSupervisor(
        watch_service=runtime.library_watch_service,
        catch_up=lambda include_journal_less_roots: catch_up.run(
            include_journal_less_roots=include_journal_less_roots
        ) if catch_up_enabled else None,
        automatic_recovery=automatic_recovery,
        report_missed_changes=report_missed_changes,
        logger=runtime.logger,
        ready=ready,
        request_root_recovery=request_root_recovery,
        retry_failed_root_recovery=retry_failed_root_recovery,
    )
    supervisor.start()
    # Resumes a check a restart interrupted, then waits for the catch-up's requests.
    folder_check.start()
    runtime.library_folder_check = folder_check
    return supervisor


def recover_library_watch_after_manual_scan(
    *,
    health_service,
    targeted_reconciler,
    watch_service,
    root_definitions,
    scan_mode,
    scan_started_at,
    observed_root_ids,
) -> int:
    clear_error = None
    cleared = 0
    try:
        cleared = health_service.clear_after_scan(
            scan_mode=scan_mode,
            scan_started_at=scan_started_at,
            observed_root_ids=observed_root_ids,
        )
    except Exception as exc:
        clear_error = exc
    normalized_roots = tuple(dict(root) for root in root_definitions)
    targeted_reconciler.replace_roots(normalized_roots)
    try:
        watch_service.replace_roots(normalized_roots)
    except Exception:
        from music_app.services.library_event_coordinator import CoordinatorProblem

        for root in normalized_roots:
            try:
                health_service.record_problem(
                    CoordinatorProblem("reconciliation_failed", str(root.get("id") or ""))
                )
            except Exception:
                # record_problem retains pending health before persistence;
                # continue protecting every root and preserve the replacement error.
                logging.getLogger("music_app").exception(
                    "Unable to persist library watcher recovery problem."
                )
        raise
    if clear_error is not None:
        raise clear_error
    return cleared


class LibraryWatchHost:
    """Builds, starts and stops the watcher pieces for one process.

    ``runtime`` carries ``config``, ``logger``, ``library_state`` and ``library_watch_health_service``; the host
    sets ``library_event_coordinator``, ``library_watch_service`` and ``library_folder_check`` on it.
    ``after_commit(result)`` runs after each targeted publication, and ``invalidate_cover_paths`` tells the local
    cover inventory which paths a watcher request touched. ``scan_in_progress`` and ``warmup_complete`` default to
    the flags in ``runtime.library_state`` (see ``start_library_watch_supervisor``). With
    ``skip_published_writes`` (the worker, which cannot see web's in-process save suppression) a request whose
    files already match their stored size and mtime publishes nothing."""

    def __init__(self, runtime, *, after_commit, invalidate_cover_paths, scan_in_progress=None,
                 warmup_complete=None, skip_published_writes: bool = False) -> None:
        self.runtime = runtime
        self._after_commit = after_commit
        self.invalidate_cover_paths = invalidate_cover_paths
        self._scan_in_progress_override = scan_in_progress
        self._warmup_complete = warmup_complete
        self._skip_published_writes = bool(skip_published_writes)
        self.targeted_executor = None
        self.targeted_reconciler = None
        self.supervisor = None
        self.root_overlap_check = None
        self._root_change_executor = None
        self._automatic_recovery_started_at: dict[frozenset[str], str] = {}
        runtime.library_event_coordinator = None
        runtime.library_watch_service = None

    # Assembly ---------------------------------------------------------------------------------------------

    def build(self) -> None:
        """Creates every piece without starting the watcher; a failure leaves what exists for ``stop``."""
        from music_app.services.folder_file_counts import FolderFileCountStore
        from music_app.services.exception_overrides import load_exception_overrides
        from music_app.services.library_event_coordinator import LibraryEventCoordinator
        from music_app.services.library_reconciliation import LibraryWatchService, WatchdogLibraryEventSource
        from music_app.services.library_roots import configured_library_root_paths_snapshot, get_library_roots
        from music_app.services.library_watch_readonly import prepare_stable_library_file
        from music_app.services.runtime_shutdown import create_daemon_executor
        from music_app.services.save_tasks import acquire_structural_tag_edit_reservation
        from music_app.services.scan_cache_persistence import select_scan_cache_adapter
        from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler
        from music_app.services.targeted_reconciliation_scheduler import TargetedReconciliationScheduler

        runtime = self.runtime
        admission = BoundedExecutorAdmission(
            create_daemon_executor(
                max_workers=1,
                thread_name_prefix="albumhaven-targeted-reconciliation",
            ),
            max_outstanding=1,
        )
        # Held at once so that a failure below still has its executor shut down by ``stop_watcher``.
        self.targeted_executor = admission
        self.targeted_reconciler = TargetedLibraryReconciler(
            runtime.config,
            repository=select_scan_cache_adapter(runtime.config),
            root_definitions=get_library_roots(runtime.config),
            exception_overrides_provider=lambda: load_exception_overrides(
                runtime.config
            ),
            after_commit=self._after_commit,
            reservation_acquirer=partial(acquire_structural_tag_edit_reservation, caller="watcher"),
            publication_guard=runtime.library_watch_health_service.publication_guard,
            folder_file_counts=FolderFileCountStore(runtime.config),
            prepare_stable_file=(
                lambda path, signature, is_cancelled: prepare_stable_library_file(
                    path,
                    signature,
                    roots=configured_library_root_paths_snapshot(runtime.config),
                    supported_extensions=runtime.config.get("SUPPORTED_EXTENSIONS", ()),
                    image_extensions=runtime.config.get("IMAGE_EXTENSIONS", ()),
                    logger=runtime.logger,
                    is_cancelled=is_cancelled,
                )
            ) if sys.platform == "win32" else None,
        )
        self.targeted_executor = TargetedReconciliationScheduler(
            reconcile=self.reconcile_paths,
            catch_up=self.catch_up_library_roots,
            record_problem=self.persist_problem,
            clear_recovered=self._clear_recovered_library_roots,
            executor=admission,
            logger=runtime.logger,
        )
        self._root_change_executor = create_daemon_executor(
            max_workers=1, thread_name_prefix="albumhaven-root-changes",
        )
        runtime.library_event_coordinator = LibraryEventCoordinator(
            emit_request=self.targeted_executor.submit,
            emit_health_event=self._persist_health_event,
            emit_problem=self.persist_problem,
            drain_at_capacity=True,
            auto_schedule=True,
        )
        runtime.library_watch_service = LibraryWatchService(
            WatchdogLibraryEventSource(get_library_roots(runtime.config)),
            runtime.library_event_coordinator.accept,
        )

    def start(self, *, supervise: bool, watch: bool = True) -> None:
        """Routes media-write reconciles here, checks root overlaps once, starts the watcher (unless ``watch`` is
        False: web in worker mode keeps only the reconciliation for its own requests) and, with ``supervise``, its
        supervisor (catch-up and folder check)."""
        from music_app.services.save_tasks import configure_media_write_reservations

        runtime = self.runtime
        configure_media_write_reservations(
            runtime.config.get("ALBUM_HAVEN_APP_DATABASE_URL"), queue_reconcile=self._queue_media_write_reconcile,
        )
        self.root_overlap_check = threading.Thread(
            target=self.check_root_overlaps, name="albumhaven-root-overlap-check", daemon=True,
        )
        self.root_overlap_check.start()
        runtime.config[MANUAL_RECOVERY_CALLBACK_KEY] = self.recover_after_manual_scan
        if watch:
            runtime.library_watch_service.start()
        if supervise:
            self.supervisor = start_library_watch_supervisor(
                runtime,
                targeted_reconciler=self.targeted_reconciler,
                catch_up_library_roots=self.catch_up_library_roots,
                persist_library_watch_problem=self.persist_problem,
                request_root_recovery=self.targeted_executor.request_catch_up,
                retry_failed_root_recovery=lambda skipped: self.targeted_executor.retry_failed_catch_ups(
                    exclude=skipped, readable=self._library_root_is_readable,
                ),
                scan_in_progress=self._scan_in_progress,
                warmup_complete=self._warmup_complete,
            )

    def _library_root_is_readable(self, root_id: str) -> bool:
        """One directory check of a configured root; False when it is no longer configured."""
        from music_app.services.library_reachability import folder_is_readable
        from music_app.services.library_roots import get_library_roots

        for root in get_library_roots(self.runtime.config):
            if str(root.get("id") or "") == root_id:
                return folder_is_readable(Path(str(root.get("path") or "")))
        return False

    def catch_up_persisted_problems(self) -> None:
        """Queues a whole-root catch-up for every configured root with a recorded watcher problem."""
        from music_app.services.library_roots import get_library_roots

        runtime = self.runtime
        try:
            configured_root_ids = {
                str(root.get("id") or "") for root in get_library_roots(runtime.config)
            }
            self.targeted_executor.request_catch_up(frozenset(
                problem.root_id
                for problem in runtime.library_watch_health_service.load_problems()
                if problem.root_id in configured_root_ids
            ))
        except Exception:
            runtime.logger.exception("Unable to schedule persisted library watcher recovery.")

    # Shutdown, in the lifespan's stage order ----------------------------------------------------------------

    def stop_supervisor(self) -> None:
        if self.supervisor is not None:
            self.supervisor.stop()

    def stop_folder_check(self) -> None:
        folder_check = getattr(self.runtime, "library_folder_check", None)
        if folder_check is not None:
            folder_check.stop()

    def stop_watcher(self) -> None:
        stop_library_watch_runtime(
            watch_service=self.runtime.library_watch_service,
            event_coordinator=self.runtime.library_event_coordinator,
            targeted_executor=self.targeted_executor,
            targeted_reconciler=self.targeted_reconciler,
        )

    # Reconciliation -------------------------------------------------------------------------------------------

    @staticmethod
    def _request_root_ids(request) -> tuple[str, ...]:
        root_ids = {str(request.root_id)}
        for move in request.moves:
            root_ids.add(str(move.source_root_id))
            root_ids.add(str(move.destination_root_id))
        return tuple(sorted(root_id for root_id in root_ids if root_id))

    def reconcile_paths(self, request):
        """One watcher request (or Album Details "Re-scan"), published through the targeted reconciler."""
        from music_app.services.library_event_coordinator import CoordinatorProblem
        from music_app.services.local_cover_inventory import watch_request_relocates_tracks

        runtime = self.runtime
        changed_paths = [*request.paths, *request.deleted_paths, *request.deleted_subtrees]
        changed_subtrees = list(request.deleted_subtrees)
        for move in request.moves:
            changed_paths.extend((move.source, move.destination))
            if move.is_directory:
                changed_subtrees.extend((move.source, move.destination))
        self.invalidate_cover_paths(
            changed_paths,
            subtree_paths=changed_subtrees,
            context_changed=watch_request_relocates_tracks(
                request, set(runtime.config.get("IMAGE_EXTENSIONS") or ()),
            ),
        )
        root_healthy = all(
            runtime.library_watch_health_service
            .root_allows_destructive_reconciliation(root_id)
            for root_id in self._request_root_ids(request)
        )
        result = self.targeted_reconciler.reconcile(
            request,
            root_healthy=root_healthy,
            **({"reuse_unchanged_entries": True, "publish_unchanged": False} if self._skip_published_writes else {}),
        )
        if getattr(result, "health", None) == "stable_write_unavailable":
            for root_id in self._request_root_ids(request):
                self.persist_problem(
                    CoordinatorProblem("stable_write_unavailable", root_id)
                )
        return result

    def _persist_health_event(self, event) -> None:
        try:
            if self.runtime.library_watch_health_service.record_event(event):
                self.targeted_executor.request_catch_up(frozenset({event.root_id}))
        except Exception:
            self.runtime.logger.exception(
                "Unable to persist library watcher health event."
            )

    def persist_problem(self, problem) -> None:
        try:
            self.runtime.library_watch_health_service.record_problem(problem)
        except Exception:
            self.runtime.logger.exception(
                "Unable to persist library watcher health problem."
            )

    def _scan_in_progress(self) -> bool:
        if self._scan_in_progress_override is not None:
            return bool(self._scan_in_progress_override())
        return bool(self.runtime.library_state.get("scan_in_progress"))

    def _wait_for_scan(self, stopping=lambda: False) -> None:
        from music_app.services.library_watch_supervisor import LibraryCatchUpStopped

        while True:
            if stopping():
                raise LibraryCatchUpStopped()
            if not self._scan_in_progress():
                return
            if self.targeted_reconciler.wait_for_stop(CATCH_UP_SCAN_POLL_SECONDS):
                raise RuntimeError("Library watcher catch-up stopped before the scan finished.")

    def catch_up_library_roots(self, root_ids: frozenset[str], *, stopping=lambda: False) -> None:
        """``stopping`` is the supervisor's stop while its own catch-up runs (the scheduler's recovery lane passes
        none: the reconciler's stop ends it). Asked before each root, before each file of the root being read and
        while waiting for a full scan; a stop raises ``LibraryCatchUpStopped`` before that root is published."""
        from music_app.services.library_event_coordinator import TargetedReconciliationRequest
        from music_app.services.library_reachability import folder_is_readable
        from music_app.services.library_roots import get_library_roots
        from music_app.services.library_watch_supervisor import LibraryCatchUpStopped
        from music_app.services.targeted_reconciliation_scheduler import LibraryCatchUpRootsFailedError

        runtime = self.runtime
        targeted_reconciler = self.targeted_reconciler

        def stopping_or_scanning() -> bool:
            return stopping() or self._scan_in_progress()

        # A running full scan re-reads every root; a concurrent catch-up
        # doubled disk reads and contended its publication (sandbox2
        # 2026-11-05, where a catch-up started just before the startup
        # repair scan). Start after it, and yield to one that starts midway.
        self._wait_for_scan(stopping)
        recovery_started_at = datetime.now(timezone.utc).isoformat()
        roots_by_id = {
            str(root.get("id") or ""): dict(root)
            for root in get_library_roots(runtime.config)
        }
        # Every root is tried and keeps its own outcome: one root's failure no longer marks
        # the roots that recovered (sandbox1, 2026-12-07).
        failed: set[str] = set()
        unavailable: set[str] = set()
        for root_id in sorted(root_ids):
            if stopping():
                raise LibraryCatchUpStopped()
            root = roots_by_id.get(root_id)
            if root is None:
                runtime.logger.warning("Library watcher catch-up root is no longer configured: %s", root_id)
                failed.add(root_id)
                continue
            root_path = Path(str(root.get("path") or ""))
            if not folder_is_readable(root_path):
                # Its albums stay in the library, marked missing as unreachable (the root cannot
                # be read), until a catch-up after it returns restores them.
                targeted_reconciler.reconcile(
                    TargetedReconciliationRequest(root_id=root_id, deleted_subtrees=frozenset({root_path})),
                    root_healthy=True,
                    publication_guard=None,
                )
                unavailable.add(root_id)
                continue
            catch_up_started = time.monotonic()
            while True:
                result = targeted_reconciler.reconcile(
                    TargetedReconciliationRequest(
                        root_id=root_id,
                        paths=frozenset({root_path}),
                        deleted_subtrees=frozenset({root_path}),
                    ),
                    root_healthy=True,
                    publication_guard=(
                        runtime.library_watch_health_service
                        .recovery_publication_guard(recovery_started_at)
                    ),
                    reuse_unchanged_entries=True,
                    interrupted=stopping_or_scanning,
                )
                if getattr(result, "health", None) != "deferred":
                    break
                self._wait_for_scan(stopping)
            runtime.logger.info(catch_up_timing_line(root_id, result, time.monotonic() - catch_up_started))
            if getattr(result, "health", None) != "healthy":
                runtime.logger.warning(
                    "Library watcher catch-up failed for root %s (%s).",
                    root_id, getattr(result, "health", None),
                )
                failed.add(root_id)
        recovered = frozenset(root_ids) - failed - unavailable
        if recovered:
            self._automatic_recovery_started_at[recovered] = recovery_started_at
        if failed or unavailable:
            raise LibraryCatchUpRootsFailedError(
                failed=frozenset(failed), unavailable=frozenset(unavailable),
            )

    def _clear_recovered_library_roots(self, root_ids: frozenset[str]) -> None:
        recovery_started_at = self._automatic_recovery_started_at.pop(root_ids)
        self.runtime.library_watch_health_service.clear_after_reconciliation(
            observed_root_ids=root_ids,
            reconciliation_started_at=recovery_started_at,
        )

    def _queue_media_write_reconcile(self, path: str) -> None:
        """A file found replaced or gone at its write: the keyed reconcile re-indexes it."""
        from music_app.services.library_roots import get_library_roots
        from music_app.services.library_watch import LibraryEventKind, normalize_library_event

        event = normalize_library_event(
            LibraryEventKind.MODIFIED, path, roots=get_library_roots(self.runtime.config),
        )
        if event is not None:
            self.runtime.library_event_coordinator.accept(event)

    # Root changes -----------------------------------------------------------------------------------------------

    def _run_root_changes(self, added_roots, removed_roots, saved_at) -> None:
        from music_app.services.gallery_projection_postgres import queue_journaled_relation_drain
        from music_app.services.library_event_coordinator import TargetedReconciliationRequest
        from music_app.services.library_reachability import folder_is_readable as readable
        from music_app.services.root_change_reconciliation import reconcile_root_changes, replay_root_change_journal
        from music_app.services.targeted_reconciliation_scheduler import LibraryCatchUpRootsFailedError

        runtime = self.runtime
        targeted_reconciler = self.targeted_reconciler
        started = time.monotonic()
        runtime.logger.info("Library root change indexing started queued_ms=%.0f added=%s removed=%s",
                            (started - saved_at) * 1000, len(added_roots), len(removed_roots))

        def reconcile_target(root_id, target, *, whole_root=False) -> None:
            self._wait_for_scan()
            step = time.monotonic()
            # A folder pass publishes what it reads; only the whole-root pass looks for files gone from
            # disk (its subtree lookups read the root's stored files, which a folder pass need not).
            result = targeted_reconciler.reconcile(
                TargetedReconciliationRequest(root_id=root_id, paths=frozenset({target}),
                                              deleted_subtrees=frozenset({target}) if whole_root else frozenset()),
                root_healthy=True, publication_guard=None, reuse_unchanged_entries=True,
                interrupted=self._scan_in_progress, require_stable_writes=False,
            )
            runtime.logger.info(
                "Library root change target published root=%s folder=%s health=%s elapsed_ms=%.0f since_save_ms=%.0f steps=%s",
                root_id, Path(target).name, getattr(result, "health", ""), (time.monotonic() - step) * 1000,
                (time.monotonic() - saved_at) * 1000, dict(getattr(result, "timings", ()) or ()))

        def replay_journal() -> None:
            step = time.monotonic()
            replay_root_change_journal(runtime.config, logger=runtime.logger)
            runtime.logger.info("Library root change journal replay elapsed_ms=%.0f", (time.monotonic() - step) * 1000)

        def reconcile_unreachable_root(root_id) -> None:
            # An unreadable added root: its files are marked unreachable, as the watcher's catch-up does.
            try:
                self.catch_up_library_roots(frozenset({root_id}))
            except LibraryCatchUpRootsFailedError as error:
                if root_id not in error.unavailable:
                    raise
                runtime.logger.warning("Added library root %s cannot be read; it is indexed once it can.", root_id)

        try:
            reconcile_root_changes(
                added_roots, removed_roots,
                reconcile_target=reconcile_target,
                reconcile_unreachable_root=reconcile_unreachable_root,
                folder_is_readable=readable,
                stop_requested=lambda: targeted_reconciler.wait_for_stop(0),
                replay_journal=replay_journal,
                drain_journal=lambda: queue_journaled_relation_drain(runtime.config),
            )
        except Exception:
            runtime.logger.exception("Library root change could not be indexed; Full Rescan indexes it.")
        finally:
            runtime.library_state["roots_reconciling"] = False
            runtime.logger.info("Library root change indexing finished elapsed_ms=%.0f",
                                (time.monotonic() - started) * 1000)

    def reconcile_root_changes(self, added_roots, removed_roots) -> bool:
        runtime = self.runtime
        if not added_roots and not removed_roots:
            return False
        runtime.library_state["roots_reconciling"] = True
        try:
            self._root_change_executor.submit(self._run_root_changes, [dict(root) for root in added_roots],
                                              [dict(root) for root in removed_roots], time.monotonic())
        except Exception:
            runtime.library_state["roots_reconciling"] = False
            runtime.logger.exception("Library root change could not be queued; Full Rescan indexes it.")
            return False
        return True

    def replace_roots(self, roots) -> None:
        from music_app.services.library_root_overlaps import refresh_root_overlaps

        roots = [dict(root) for root in roots]
        self._apply_library_roots(roots, refresh_root_overlaps(self.runtime.config, roots))

    def _apply_library_roots(self, roots, overlaps) -> None:
        from music_app.services.library_event_coordinator import CoordinatorProblem
        from music_app.services.library_root_overlaps import without_held_roots

        # A root overlapping another by folder identity is not watched (design 2026-12-08, section 6).
        root_definitions = tuple(without_held_roots(roots, {overlap["root_id"] for overlap in overlaps}))
        # The cover inventory is not written: each open checks its stored folder against the new roots.
        self.targeted_reconciler.replace_roots(root_definitions)
        try:
            self.runtime.library_watch_service.replace_roots(root_definitions)
        except Exception:
            for root in root_definitions:
                self.persist_problem(CoordinatorProblem("reconciliation_failed", str(root.get("id") or "")))
            raise

    def check_root_overlaps(self) -> None:
        """Once after an update: stat the configured root folders (a handful) and hold an overlapping root."""
        from music_app.services.library_root_overlaps import refresh_root_overlaps
        from music_app.services.library_roots import get_library_roots

        runtime = self.runtime
        try:
            roots = [dict(root) for root in get_library_roots(runtime.config)]
            if overlaps := refresh_root_overlaps(runtime.config, roots):
                self._apply_library_roots(roots, overlaps)
        except Exception:
            runtime.logger.exception("Overlapping library roots could not be checked; they are checked again "
                                     "at the next settings save.")

    def recover_after_manual_scan(self, *, scan_mode, scan_started_at, observed_root_ids) -> int:
        from music_app.services.library_roots import get_library_roots

        return recover_library_watch_after_manual_scan(
            health_service=self.runtime.library_watch_health_service,
            targeted_reconciler=self.targeted_reconciler,
            watch_service=self.runtime.library_watch_service,
            root_definitions=get_library_roots(self.runtime.config),
            scan_mode=scan_mode,
            scan_started_at=scan_started_at,
            observed_root_ids=observed_root_ids,
        )
