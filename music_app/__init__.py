from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from inspect import isawaitable
import logging
import os
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import AsyncIterator, NoReturn

from music_app.services import foreground_requests
from music_app.services.app_copy import APP_COPY_HEADER, mark_app_copy_data


_POSTGRES_RELATION_WARMUP_DELAY_SECONDS = 5.0
# Startup stages are logged with the time since this package was imported, so a slow cold start
# shows where its time went.
_STARTUP_STARTED = time.perf_counter()


def _startup_timing(logger, stage: str) -> None:
    logger.info("Startup timing stage=%s elapsed_ms=%d", stage,
                round((time.perf_counter() - _STARTUP_STARTED) * 1000))


def _exit_refusing(logger: logging.Logger, refusal: Exception) -> NoReturn:
    """End a refused start with its own exit code and one line.

    An exception cannot do this: uvicorn turns every failed lifespan startup into exit 3
    and a traceback. Nothing has started yet, so there is nothing to shut down.
    """
    from music_app.services.app_logging import flush_log_handlers
    from music_app.services.problematic_index import REFUSED_TO_START_EXIT_CODE

    logger.critical("STARTUP REFUSED (exit code %d): %s", REFUSED_TO_START_EXIT_CODE, refusal)
    flush_log_handlers(logger)
    os._exit(REFUSED_TO_START_EXIT_CODE)


class _BoundedExecutorAdmission:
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


class _LibraryWarmupHandle:
    def __init__(
        self,
        worker: threading.Thread,
        stop_requested: threading.Event,
        pool_prewarm: threading.Thread | None = None,
    ) -> None:
        self._worker = worker
        self._stop_requested = stop_requested
        self._pool_prewarm = pool_prewarm

    @property
    def daemon(self) -> bool:
        return self._worker.daemon

    def request_stop(self) -> None:
        self._stop_requested.set()

    async def stop(self, *, timeout_seconds: float = 30.0) -> None:
        self.request_stop()
        deadline = time.monotonic() + timeout_seconds
        for thread in (self._worker, self._pool_prewarm):
            if thread is not None:
                await asyncio.to_thread(thread.join, max(0.0, deadline - time.monotonic()))
        if self._worker.is_alive() or (self._pool_prewarm is not None and self._pool_prewarm.is_alive()):
            raise TimeoutError(
                "Library background warm-up did not stop within "
                f"{timeout_seconds:g} seconds."
            )


_CATCH_UP_SCAN_POLL_SECONDS = 5.0


def _relation_warmup_delay_seconds(runtime, gallery_header_missing) -> float:
    """The relation warm-up waits before it starts, so the first page load does not compete with it; not while the
    root gallery is unpublished, since every root page and tree read answers pending until this warm-up publishes it."""
    if gallery_header_missing is not None:
        try:
            if gallery_header_missing(runtime):
                return 0.0
        except Exception:
            runtime.logger.exception("Checking whether the gallery is published failed.")
    return _POSTGRES_RELATION_WARMUP_DELAY_SECONDS


def _root_gallery_header_missing(runtime) -> bool:
    from music_app.services.gallery_projection_postgres import root_gallery_header_missing

    return root_gallery_header_missing(runtime.config)


def _start_library_warmup(
    runtime,
    hydrate,
    ensure_relations,
    start_refresh,
    prewarm_postgres,
    hydrate_metadata=None,
    recover_persistence=None,
    metadata_repair_required=None,
    acquire_metadata_repair_lease=None,
    freeze_startup_objects=None,
    preload_tag_formats=None,
    gallery_header_missing=None,
):
    stop_requested = threading.Event()
    runtime.relation_projection_startup_started_at = datetime.now(timezone.utc)
    database_url = str(
        runtime.config.get("ALBUM_HAVEN_APP_DATABASE_URL") or ""
    ).strip()
    postgres_authoritative = bool(database_url)
    if postgres_authoritative:
        runtime.logger.info(
            "Startup scan-cache hydration deferred; Postgres browse remains authoritative."
        )

    def prewarm_pools() -> None:
        try:
            prewarm_postgres(database_url)
        except Exception:
            runtime.logger.exception("Postgres connection pool prewarm failed.")
        _startup_timing(runtime.logger, "warmup-pool")

    # Beside the start-up work rather than before it: running the first-request reads on every warm
    # connection takes seconds, which recovery and the relation warm-up never wait for.
    pool_prewarm = None
    if postgres_authoritative:
        pool_prewarm = threading.Thread(target=prewarm_pools, name="albumhaven-postgres-prewarm", daemon=True)
        pool_prewarm.start()
    # Last step of a finished warm-up (gc_policy.py): later full collections skip what start-up built.
    def freeze_after_warmup() -> None:
        if freeze_startup_objects is None or stop_requested.is_set():
            return
        try:
            runtime.logger.info("Start-up objects frozen for garbage collection: %s", freeze_startup_objects())
        except Exception:
            runtime.logger.exception("Freezing start-up objects failed.")

    def warm_library_state() -> None:
        try:
            if postgres_authoritative:
                if recover_persistence is not None:
                    recover_persistence(runtime)
                _startup_timing(runtime.logger, "warmup-recovery")
                if stop_requested.is_set():
                    return
                if hydrate_metadata is not None:
                    try:
                        hydrate_metadata(runtime)
                    except InterruptedError:
                        raise
                    except Exception:
                        runtime.logger.exception("Postgres scan timestamp hydration failed.")
                _startup_timing(runtime.logger, "warmup-scan-metadata")
                if preload_tag_formats is not None:
                    # Off the save path: the first tag write after start-up otherwise imports every mutagen format.
                    try:
                        preload_tag_formats()
                    except Exception:
                        runtime.logger.exception("Preloading the tag format readers failed.")
                    _startup_timing(runtime.logger, "warmup-tag-formats")
                if stop_requested.wait(_relation_warmup_delay_seconds(runtime, gallery_header_missing)):
                    return
                try:
                    # Each step starts between requests: a first search after load never waits on it (11-30).
                    ensure_relations(runtime, cancel_requested=stop_requested, yield_to_requests=True)
                except InterruptedError:
                    raise
                except Exception:
                    # A retained journal (e.g. an unprovable legacy publication)
                    # is cleared only by a full publication, so still repair.
                    runtime.logger.exception("Postgres relation warm-up failed.")
                else:
                    _startup_timing(runtime.logger, "warmup-relations-ready")
                freeze_after_warmup()
                # /status reports it, so a measurement can start once startup work no longer competes.
                if not stop_requested.is_set():
                    runtime.library_state["startup_warmup_complete"] = True
                if stop_requested.is_set() or metadata_repair_required is None:
                    return
                try:
                    repair_required = metadata_repair_required(runtime)
                except Exception:
                    runtime.logger.exception("Postgres file metadata repair check failed.")
                    return
                if not repair_required or runtime.library_state.get("scan_in_progress"):
                    return
                # Instances sharing one database repair it one at a time. The
                # scan itself is idempotent: it re-reads files and upserts them.
                lease = None
                if acquire_metadata_repair_lease is not None:
                    try:
                        lease = acquire_metadata_repair_lease(runtime)
                    except Exception:
                        runtime.logger.exception("File metadata repair lease could not be acquired.")
                        return
                    if lease is None:
                        runtime.logger.info(
                            "Another instance is repairing stored file metadata; skipping the repair scan."
                        )
                        return
                try:
                    runtime.logger.info(
                        "A saved root change or older file metadata still needs a scan; starting it in the background."
                    )
                    started = start_refresh(
                        runtime.library_state,
                        runtime.config,
                        runtime.logger,
                        force=True,
                        scan_mode="background",
                    )
                    while started is not False and runtime.library_state.get("scan_in_progress"):
                        if stop_requested.wait(5.0):
                            return
                finally:
                    if lease is not None:
                        lease.release()
                return
            hydrated = hydrate(runtime)
            if stop_requested.is_set():
                return
            library_state = runtime.library_state
            if (
                hydrated
                and library_state.get("scan_metadata_repair_required")
                and not library_state.get("scan_in_progress")
            ):
                if stop_requested.is_set():
                    return
                start_refresh(
                    library_state,
                    runtime.config,
                    runtime.logger,
                    force=True,
                    scan_mode="background",
                )
            if (
                not hydrated
                and not library_state.get("last_error")
                and not library_state.get("albums")
                and not library_state.get("file_cache")
                and not library_state.get("scan_in_progress")
                and library_state.get("cold_scan_handoff_status") == "idle"
            ):
                if stop_requested.is_set():
                    return
                with runtime.cold_scan_handoff_lock:
                    if stop_requested.is_set():
                        return
                    library_state["cold_scan_pending"] = True
                    library_state["cold_scan_handoff_status"] = "pending"
                    library_state["cold_scan_handoff_error"] = ""
            freeze_after_warmup()
        except InterruptedError:
            return
        except Exception:
            runtime.logger.exception("Library background warm-up failed.")

    worker = threading.Thread(
        target=warm_library_state,
        name="albumhaven-library-warmup",
        daemon=True,
    )
    worker.start()
    return _LibraryWarmupHandle(worker, stop_requested, pool_prewarm)


def _start_library_change_broker(runtime):
    """The change log and its listener, or (None, None) without a database; never blocks startup."""
    database_url = str(runtime.config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
    if not database_url:
        return None, None
    from music_app.services.library_change_broker import LibraryChangeBroker, close_streams_on_exit_signal
    from music_app.services.library_change_events_postgres import LibraryChangeEventRepository

    repository = LibraryChangeEventRepository(runtime.config)
    broker = LibraryChangeBroker.for_database(
        database_url, read_head=repository.head, prune=repository.prune, logger=runtime.logger,
    )
    broker.start()
    close_streams_on_exit_signal(broker, asyncio.get_running_loop())
    return repository, broker


# A reconciliation stops at its next cancellation point once the reconciler is
# stopped; one already publishing gets this long to commit and queue its
# follow-up work before the later "runtime" stage closes the shared pools.
TARGETED_RECONCILIATION_SHUTDOWN_SECONDS = 5.0


def _stop_library_watch_runtime(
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
                    _stop_targeted_reconciliation(targeted_executor)


def _stop_targeted_reconciliation(targeted_executor) -> None:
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


def _start_library_watch_supervisor(
    runtime,
    *,
    targeted_reconciler,
    catch_up_library_roots,
    persist_library_watch_problem,
    request_root_recovery=lambda _root_ids: None,
):
    """Keep the watcher running and catch up on changes it missed (owner, 2026-12-04).
    ``request_root_recovery`` queues a whole-root catch-up for roots with recorded watcher problems.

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
    from music_app.services.library_watch_supervisor import LibraryRootCatchUpError, LibraryWatchSupervisor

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

    def scan_in_progress() -> bool:
        return bool(runtime.library_state.get("scan_in_progress"))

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
                catch_up_library_roots(root_ids)
                return
            except LibraryCatchUpRootsFailedError as error:
                raise LibraryRootCatchUpError(error.failed | error.unavailable) from error
            except Exception as error:
                if attempt == 1 and getattr(error, "sqlstate", None) == "40P01":
                    runtime.logger.warning("Library change catch-up lost a deadlock; trying it once more.")
                    continue
                raise LibraryRootCatchUpError(root_ids) from error

    supervision_started_at = time.monotonic()

    def ready() -> bool:
        # A warmup that failed never sets its flag: catch up anyway after ten minutes.
        return (
            runtime.library_state.get("startup_warmup_complete") is True
            or time.monotonic() - supervision_started_at >= 600.0
        )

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
    )
    supervisor.start()
    # Resumes a check a restart interrupted, then waits for the catch-up's requests.
    folder_check.start()
    runtime.library_folder_check = folder_check
    return supervisor


def _recover_library_watch_after_manual_scan(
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

def _build_runtime_config() -> dict[str, object]:
    from config import APP_NAME, APP_VERSION, Config

    config = {
        key: value
        for key, value in vars(Config).items()
        if key.isupper()
    }
    config["APP_NAME"] = APP_NAME
    config["APP_VERSION"] = APP_VERSION
    return config


def _create_asgi_runtime_state():
    from music_app.services.app_logging import configure_app_logging
    from music_app.services.state import init_state

    runtime = SimpleNamespace(
        config=_build_runtime_config(),
        logger=logging.getLogger("music_app"),
        cold_scan_handoff_lock=threading.Lock(),
    )
    configure_app_logging(runtime)
    init_state(runtime)
    return runtime


def _configure_asgi_app(app, runtime) -> None:
    from fastapi.templating import Jinja2Templates
    from jinja2 import ChoiceLoader, FileSystemLoader, PrefixLoader

    from music_app.routes.api_read_asgi_routes import router as api_read_asgi_router
    from music_app.routes.auth_asgi import router as auth_asgi_router
    from music_app.routes.admin_asgi import router as admin_asgi_router
    from music_app.routes.account_asgi import router as account_asgi_router
    from music_app.routes.appearance_asgi import router as appearance_asgi_router
    from music_app.routes.client_layout_asgi import router as client_layout_asgi_router
    from music_app.routes.selection_accent_asgi import router as selection_accent_asgi_router
    from music_app.routes.musicbrainz_enrichment_asgi import (
        router as musicbrainz_enrichment_asgi_router,
    )
    from music_app.routes.api_wave_a_asgi_routes import router as api_wave_a_asgi_router
    from music_app.routes.api_wave_b_asgi_routes import router as api_wave_b_asgi_router
    from music_app.routes.api_wave_c_asgi_routes import router as api_wave_c_asgi_router
    from music_app.routes.api_wave_d_asgi_routes import router as api_wave_d_asgi_router
    from music_app.routes.playback_stream_asgi import (
        PlaybackPcmRegistry,
        router as playback_stream_asgi_router,
    )
    from music_app.routes.playback_control_asgi import router as playback_control_router
    from music_app.routes.live_events_asgi import router as live_events_asgi_router
    from music_app.routes.android_artifacts_asgi import router as android_artifacts_router
    from music_app.routes.download_links_asgi import router as download_links_router
    from music_app.services.waveform_peak_cache_postgres import (
        PostgresWaveformPeakCacheRepository,
    )
    from music_app.services.decoded_lengths_postgres import PostgresDecodedLengths
    from music_app.services.saved_loop_waveform_peak_cache_postgres import (
        PostgresSavedLoopWaveformPeakCacheRepository,
    )
    from music_app.services.waveform_peaks import WaveformDecoderPool, WaveformPeaksRegistry
    from music_app.services.cover_reference_boundary import CoverReferenceBoundary
    from music_app.services.cover_references import CoverReferenceStore
    from music_app.services.track_references import TrackReferenceStore
    from music_app.services.private_route_boundary import install_private_route_boundary
    from music_app.services.http_compression import JsonGzipMiddleware
    from music_app.services.compressed_static_files import (
        CompressedStaticFiles,
        StaticAssetFastPath,
        runtime_asset_cache_control,
        static_gzip_cache,
    )
    from music_app.services.library_watch_health import (
        LibraryWatchHealthService,
        PostgresLibraryWatchHealthStore,
    )
    from music_app.routes.web_asgi import (
        _runtime_asset_version,
        router as web_asgi_router,
    )

    package_root = Path(__file__).resolve().parent
    static_dir = package_root / "static"
    template_dir = package_root / "templates"

    app.state.config = runtime.config
    app.state.media_host_library_id = None
    app.state.library_state = runtime.library_state
    from music_app.services.local_cover_inventory import LocalCoverInventoryWorker
    app.state.local_cover_inventory = LocalCoverInventoryWorker(runtime.config, logger=runtime.logger)
    runtime.config["_LOCAL_COVER_INVENTORY"] = app.state.local_cover_inventory
    from music_app.services.gallery_membership_catch_up import ANNOUNCE_CONFIG_KEY
    from music_app.services.state import announce_gallery_catch_up_batch

    # Each committed gallery catch-up batch reaches open pages as a committed watcher event does (0344).
    runtime.config[ANNOUNCE_CONFIG_KEY] = announce_gallery_catch_up_batch(runtime.library_state, runtime.config)
    from music_app.services.missing_album_rescan import MissingAlbumSearches

    app.state.missing_album_searches = MissingAlbumSearches()
    app.state.logger = runtime.logger
    app.state.cold_scan_handoff_lock = runtime.cold_scan_handoff_lock
    runtime.library_watch_health_service = LibraryWatchHealthService(
        PostgresLibraryWatchHealthStore(runtime.config)
    )
    app.state.library_watch_health_service = runtime.library_watch_health_service
    app.state.playback_pcm_registry = PlaybackPcmRegistry(
        decoded_lengths=(
            PostgresDecodedLengths(runtime.config)
            if str(runtime.config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
            else None
        )
    )
    waveform_cache_repository = (
        PostgresWaveformPeakCacheRepository(runtime.config)
        if str(runtime.config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        else None
    )
    app.state.waveform_peaks_registry = WaveformPeaksRegistry(
        cache_repository=waveform_cache_repository,
        decoder_pool=WaveformDecoderPool(),
    )
    app.state.saved_loop_waveform_peak_cache_repository = (
        PostgresSavedLoopWaveformPeakCacheRepository(runtime.config)
        if str(runtime.config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        else None
    )
    app.state.templates = Jinja2Templates(directory=str(template_dir))
    # Scripts a page carries inline, so they run without a download (`inline-js/<name>.js`).
    app.state.templates.env.loader = ChoiceLoader([
        app.state.templates.env.loader,
        PrefixLoader({"inline-js": FileSystemLoader(str(static_dir / "js" / "inline"))}),
    ])
    app.state.runtime_asset_version = _runtime_asset_version()
    app.state.auth_service_lock = threading.Lock()
    app.state.database_identity_status = None
    app.state.database_identity_status_lock = threading.Lock()
    has_database = bool(str(runtime.config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip())
    app.state.cover_reference_store = CoverReferenceStore(runtime.config) if has_database else None
    app.state.track_reference_store = TrackReferenceStore(runtime.config) if has_database else None
    # Media writes reserve their albums and files in this database (design 2026-12-08, step 3).
    from music_app.services.save_tasks import configure_media_write_reservations

    configure_media_write_reservations(runtime.config.get("ALBUM_HAVEN_APP_DATABASE_URL"))
    # Added before the private boundary so it runs inside it, where the actor is resolved.
    app.add_middleware(CoverReferenceBoundary)
    install_private_route_boundary(app)
    @app.middleware("http")
    async def require_runtime_javascript_revalidation(request, call_next):
        if (
            not request.url.path.startswith("/static/")
            and request.url.path != "/status"
        ):
            cover_preview_backfill = getattr(
                app.state,
                "cover_preview_backfill",
                None,
            )
            if cover_preview_backfill is not None:
                cover_preview_backfill.note_foreground_activity()
            local_cover_inventory = getattr(app.state, "local_cover_inventory", None)
            if local_cover_inventory is not None and request.url.path not in {
                "/utilities/cover-lookup/tasks", "/utilities/cover-lookup/tasks/counts",
            }:
                local_cover_inventory.note_foreground_activity()
        response = await call_next(request)
        # Reads of /static/ are answered by StaticAssetFastPath before this middleware.
        cache_control = runtime_asset_cache_control(
            request.url.path,
            response.status_code,
            request.scope.get("query_string", b""),
            app.state.runtime_asset_version,
        )
        if cache_control:
            response.headers["Cache-Control"] = cache_control
        # Outside the private boundary, so the actor it resolved is known here.
        mark_app_copy_data(request, response)
        if (
            str(response.headers.get("content-type") or "").lower().startswith("text/html")
            and APP_COPY_HEADER not in response.headers
        ):
            response.headers["Cache-Control"] = "no-store, max-age=0"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
        return response

    # Outside every middleware that changes a body, so it compresses the final JSON body.
    app.add_middleware(JsonGzipMiddleware)
    static_files = CompressedStaticFiles(directory=str(static_dir))
    # Public asset reads skip the per-request middleware above; the mount still names the route.
    app.add_middleware(
        StaticAssetFastPath,
        static_app=static_files,
        runtime_asset_version=lambda: app.state.runtime_asset_version,
    )
    # Around everything: background warm-up steps aside from a request's arrival until its response starts.
    app.add_middleware(foreground_requests.ForegroundRequestMiddleware)
    app.mount("/static", static_files, name="static")
    static_gzip_cache.warm_in_background(static_dir)
    app.include_router(auth_asgi_router)
    app.include_router(account_asgi_router)
    app.include_router(appearance_asgi_router)
    app.include_router(client_layout_asgi_router)
    app.include_router(selection_accent_asgi_router)
    app.include_router(musicbrainz_enrichment_asgi_router)
    app.include_router(admin_asgi_router)
    app.include_router(web_asgi_router)
    app.include_router(api_read_asgi_router)
    app.include_router(api_wave_a_asgi_router)
    app.include_router(api_wave_b_asgi_router)
    app.include_router(api_wave_c_asgi_router)
    app.include_router(api_wave_d_asgi_router)
    app.include_router(playback_stream_asgi_router)
    app.include_router(live_events_asgi_router)
    app.include_router(playback_control_router)
    app.include_router(android_artifacts_router)
    app.include_router(download_links_router)


def create_asgi_app():
    from fastapi import FastAPI

    from config import APP_NAME, APP_VERSION
    from music_app.services.lastfm_retry import start_lastfm_retry_worker, stop_lastfm_retry_worker
    from music_app.services.cover_preview_backfill import CoverPreviewBackfill
    from music_app.services.generated_preview_relocation import (
        GeneratedPreviewRelocationWorker,
    )
    from music_app.services.generated_preview_storage import (
        preview_storage_policy_from_mapping,
        record_generated_preview,
    )
    from music_app.services.generated_preview_storage_postgres import (
        PostgresGeneratedPreviewStorageRepository,
        is_generated_preview_storage_postgres_available,
    )
    from music_app.services.auth_welcome_worker import start_welcome_retry_worker
    from music_app.services.library_reconciliation import (
        LibraryWatchService,
        WatchdogLibraryEventSource,
    )
    from music_app.services.library_roots import (
        configured_library_root_paths_snapshot,
        get_library_roots,
    )
    from music_app.services.library_reachability import folder_is_readable
    from music_app.services.library_watch_readonly import prepare_stable_library_file
    from music_app.services.library_event_coordinator import (
        CoordinatorProblem,
        LibraryEventCoordinator,
        TargetedReconciliationRequest,
    )
    from music_app.services.exception_overrides import load_exception_overrides
    from music_app.services.runtime_shutdown import create_daemon_executor
    from music_app.services.scan_cache_persistence import select_scan_cache_adapter
    from music_app.services.save_tasks import acquire_structural_tag_edit_reservation, configure_media_write_reservations
    from music_app.services.targeted_library_reconciliation import (
        TargetedLibraryReconciler,
    )
    from music_app.services.folder_file_counts import FolderFileCountStore
    from music_app.services.targeted_reconciliation_scheduler import (
        LibraryCatchUpRootsFailedError,
        TargetedReconciliationScheduler,
    )
    from music_app.services.runtime_shutdown import request_runtime_shutdown
    from music_app.services.runtime_asset_versions import runtime_asset_version_cache
    from music_app.services.postgres_connections import prewarm_connection_pool
    from music_app.services.postgres_first_requests import first_request_warmers
    from music_app.services.cover_provider_cache import CoverProviderCachePruner, configure_shared_cover_search_cache
    from music_app.services.gc_policy import freeze_startup_objects
    from music_app.services.stall_watch import start_if_enabled as start_stall_watch_if_enabled
    from music_app.services.metadata import preload_tag_formats
    from music_app.services.mp3_stream_map import close_stream_map_store, configure_stream_map_store
    from music_app.services.state import (
        ensure_runtime_relation_projection_ready,
        hydrate_runtime_library_state_on_startup,
        acquire_file_metadata_repair_lease_on_startup,
        file_metadata_repair_required_on_startup,
        hydrate_runtime_scan_metadata_on_startup,
        recover_runtime_library_persistence_on_startup,
        invalidate_targeted_library_projections,
        queue_watcher_cover_refresh_for_track_paths_for_state,
        start_background_refresh_for_state,
    )
    from music_app.services.musicbrainz_artist_attention_backfill import MusicBrainzArtistAttentionBackfill
    from music_app.services.musicbrainz_artist_sync import MusicBrainzArtistSync
    from music_app.services.musicbrainz_enrichment import MusicBrainzEnrichmentScheduler
    from music_app.services.musicbrainz_enrichment_api import (
        build_musicbrainz_enrichment_api_service,
    )
    from music_app.services.musicbrainz_enrichment_postgres import (
        MusicBrainzEnrichmentPostgresRepository,
    )
    from music_app.services.musicbrainz_enrichment_triggers import (
        schedule_after_targeted_commit,
        schedule_startup_backfill,
    )
    from music_app.services.musicbrainz_enrichment_worker import (
        start_musicbrainz_enrichment_worker,
        stop_musicbrainz_enrichment_worker,
    )

    runtime = _create_asgi_runtime_state()
    _startup_timing(runtime.logger, "imports")

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        _startup_timing(runtime.logger, "lifespan")
        from starlette.concurrency import run_in_threadpool

        from music_app.services.problematic_index import NotReadyToServeError, refuse_to_serve_until_ready

        # Before any writer, watcher, worker or prewarm starts: a refusal leaves nothing
        # running, writes nothing and serves nothing.
        try:
            await run_in_threadpool(refuse_to_serve_until_ready, runtime.config)
        except NotReadyToServeError as refusal:
            _exit_refusing(runtime.logger, refusal)
        for template_name in _app.state.templates.env.list_templates():
            _app.state.templates.env.get_template(template_name)
        _startup_timing(runtime.logger, "templates")
        from music_app.services.log_history import resolve_media_host_history_scope
        host_scope = resolve_media_host_history_scope(runtime.config)
        _app.state.media_host_library_id = host_scope.library_id if host_scope is not None else None
        preview_storage_repository = None
        if is_generated_preview_storage_postgres_available(runtime.config):
            preview_storage_repository = PostgresGeneratedPreviewStorageRepository(
                runtime.config
            )
        _app.state.generated_preview_storage_repository = preview_storage_repository
        preview_storage_state = None
        if preview_storage_repository is not None:
            try:
                preview_storage_state = preview_storage_repository.load()
            except Exception:
                runtime.logger.exception(
                    "Generated preview storage state was unavailable at startup."
                )
        preview_inventory_recorder = None
        if preview_storage_repository is not None:
            def preview_inventory_recorder(source_path, preview_path) -> None:
                try:
                    record_generated_preview(
                        preview_storage_repository, source_path, preview_path
                    )
                    relocation_worker = _app.state.generated_preview_relocation
                    if relocation_worker is not None:
                        relocation_worker.wake()
                except Exception:
                    runtime.logger.exception(
                        "Generated preview inventory record failed for %s.",
                        preview_path,
                    )

        _app.state.generated_preview_inventory_recorder = preview_inventory_recorder
        runtime.config["_GENERATED_PREVIEW_INVENTORY_RECORDER"] = (
            preview_inventory_recorder
        )
        _app.state.generated_preview_storage_policy = (
            preview_storage_policy_from_mapping(preview_storage_state)
        )
        runtime.config["_GENERATED_PREVIEW_STORAGE_POLICY"] = (
            _app.state.generated_preview_storage_policy
        )
        _app.state.cover_preview_backfill = CoverPreviewBackfill(
            runtime.config,
            logger=runtime.logger,
        )
        _app.state.library_change_repository, _app.state.library_change_broker = (
            _start_library_change_broker(runtime)
        )
        _app.state.generated_preview_relocation = None
        if preview_storage_repository is not None:
            preview_relocation_active: bool | None = None

            def update_preview_storage_policy(state) -> None:
                nonlocal preview_relocation_active
                policy = preview_storage_policy_from_mapping(state)
                _app.state.generated_preview_storage_policy = policy
                runtime.config["_GENERATED_PREVIEW_STORAGE_POLICY"] = policy
                relocation_active = str(state.get("operation_state") or "idle") in {
                    "queued",
                    "running",
                    "cancel_requested",
                }
                if relocation_active == preview_relocation_active:
                    return
                if relocation_active:
                    _app.state.cover_preview_backfill.stop()
                else:
                    _app.state.cover_preview_backfill.start()
                preview_relocation_active = relocation_active

            _app.state.generated_preview_relocation = GeneratedPreviewRelocationWorker(
                preview_storage_repository,
                logger=runtime.logger,
                on_state=update_preview_storage_policy,
                discover_inventory=(
                    _app.state.cover_preview_backfill.inventory_existing_previews
                ),
            )
            update_preview_storage_policy(preview_storage_state or {})
            _app.state.generated_preview_relocation.start()
        else:
            _app.state.cover_preview_backfill.start()
        _app.state.local_cover_inventory.start()
        # Migration 0362: the one-time walk that fills the folder file counts the Delete dialog reads.
        from music_app.services.folder_file_counts import FolderFileCountBackfill

        _app.state.folder_file_count_backfill = FolderFileCountBackfill(runtime.config, logger=runtime.logger)
        _app.state.folder_file_count_backfill.start()
        from music_app.worker import web_runs_background

        # Owners registered in music_app.worker.kinds run in the worker process in worker mode, not here.
        web_hosts_background = web_runs_background(runtime.config)
        if not web_hosts_background and str(runtime.config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip():
            from music_app.services.library_scan_job import SCAN_RUNS_IN_WORKER_KEY, WorkerScanControl

            # Slice 4: the worker runs library scans; web queues them and shows the fields the worker announces.
            runtime.library_state[SCAN_RUNS_IN_WORKER_KEY] = WorkerScanControl(runtime.config, runtime.logger)
        # Case 64: the Loose Tracks store's start-up owner (a build only when start-up preparation needs it).
        from music_app.services.loose_track_store import LooseTrackStoreOwner

        _app.state.loose_track_store_owner = LooseTrackStoreOwner(runtime.config, logger=runtime.logger)
        if web_hosts_background:
            _app.state.loose_track_store_owner.start()
        # 005Q: start-up readiness starts it when tag edits would refuse for want of reconciliation.
        from music_app.services.relation_reconciliation import RelationReconciliationOwner
        from music_app.services.relation_reconciliation import history_writer as relation_history_writer
        from music_app.services.relation_reconciliation import relations_status_fields
        from music_app.services.relation_startup_retry import StartupRelationRetry

        # Start-up readiness failed, or the reconciliation owner parked the index: this owner runs start-up
        # readiness's background build again, a bounded number of times (U6.3a, owner 12-04).
        runtime.relation_startup_retry = StartupRelationRetry(
            runtime.config,
            runtime.library_state,
            rebuild=lambda stop: ensure_runtime_relation_projection_ready(
                runtime, cancel_requested=stop, yield_to_requests=True,
            ),
            logger=runtime.logger,
        )

        def relations_parked(message: str) -> None:
            # Browsing and saves go on; the start-up owner's rebuild replaces the parked index state, and the
            # retry's notice keeps naming why it was parked.
            runtime.library_state.update({"relation_projection_rebuild_reason": "needs_initialization", "last_error": message})
            runtime.relation_startup_retry.request()

        runtime.relation_reconciliation = RelationReconciliationOwner(
            runtime.config,
            reconciled=lambda: ensure_runtime_relation_projection_ready(runtime),
            # A replay that keeps failing shows in /status (relation_projection.rebuild_reason, last_error).
            failed=lambda message: runtime.library_state.update({
                "relation_projection_rebuild_reason": "reconciliation_retrying",
                "last_error": message,
            }),
            parked=relations_parked,
            # The automatic artist-relations setup's progress shows in the Library status page's relations step.
            progress=lambda update: runtime.library_state.update(relations_status_fields(update)),
            history=relation_history_writer(runtime.config, runtime.logger),
            logger=runtime.logger,
        )
        _app.state.relation_reconciliation = runtime.relation_reconciliation
        configure_shared_cover_search_cache(runtime.config)
        _app.state.cover_provider_cache_pruner = CoverProviderCachePruner(runtime.config, logger=runtime.logger)
        if web_hosts_background:
            _app.state.cover_provider_cache_pruner.start()
        configure_stream_map_store(runtime.config)
        _startup_timing(runtime.logger, "previews-and-cover-cache")
        _app.state.library_warmup_thread = _start_library_warmup(
            runtime,
            hydrate_runtime_library_state_on_startup,
            ensure_runtime_relation_projection_ready,
            start_background_refresh_for_state,
            lambda database_url: prewarm_connection_pool(
                database_url, warmers=first_request_warmers(runtime.config)
            ),
            hydrate_metadata=hydrate_runtime_scan_metadata_on_startup,
            recover_persistence=recover_runtime_library_persistence_on_startup,
            metadata_repair_required=file_metadata_repair_required_on_startup,
            acquire_metadata_repair_lease=acquire_file_metadata_repair_lease_on_startup,
            freeze_startup_objects=freeze_startup_objects,
            preload_tag_formats=preload_tag_formats,
            gallery_header_missing=_root_gallery_header_missing,
        )
        lastfm_started = False
        welcome_worker = None
        corrections_writer = None
        targeted_executor = None
        targeted_reconciler = None
        runtime.library_event_coordinator = None
        runtime.library_watch_service = None
        _app.state.library_watch_supervisor = None
        _app.state.musicbrainz_enrichment_worker = None
        _app.state.musicbrainz_enrichment_api_service = None

        async def shutdown_resources() -> None:
            _app.state.library_warmup_thread.request_stop()
            runtime.config.pop("_LIBRARY_WATCH_MANUAL_RECOVERY_CALLBACK", None)
            shutdown_errors: list[tuple[str, BaseException]] = []
            shutdown_stages = (
                (
                    "background runner",
                    lambda: asyncio.to_thread(_app.state.background_runner.stop)
                    if getattr(_app.state, "background_runner", None) is not None else None,
                ),
                ("local cover inventory", _app.state.local_cover_inventory.stop),
                (
                    "folder file count backfill",
                    lambda: asyncio.to_thread(_app.state.folder_file_count_backfill.stop)
                    if getattr(_app.state, "folder_file_count_backfill", None) is not None else None,
                ),
                # Joining the search threads stays off the event loop.
                ("missing album searches", lambda: asyncio.to_thread(_app.state.missing_album_searches.stop)),
                (
                    "file identity backfill",
                    lambda: asyncio.to_thread(getattr(_app.state, "file_identity_backfill", None).stop)
                    if getattr(_app.state, "file_identity_backfill", None) is not None else None,
                ),
                (
                    "cover source identity owner",
                    lambda: asyncio.to_thread(getattr(_app.state, "cover_source_identity", None).stop)
                    if getattr(_app.state, "cover_source_identity", None) is not None else None,
                ),
                (
                    "loose track store owner",
                    lambda: asyncio.to_thread(getattr(_app.state, "loose_track_store_owner", None).stop)
                    if getattr(_app.state, "loose_track_store_owner", None) is not None else None,
                ),
                (
                    "relation reconciliation",
                    lambda: asyncio.to_thread(runtime.relation_reconciliation.stop)
                    if getattr(runtime, "relation_reconciliation", None) is not None else None,
                ),
                (
                    "relation start-up retry",
                    lambda: asyncio.to_thread(runtime.relation_startup_retry.stop)
                    if getattr(runtime, "relation_startup_retry", None) is not None else None,
                ),
                (
                    "generated preview relocation",
                    _app.state.generated_preview_relocation.stop
                    if _app.state.generated_preview_relocation is not None
                    else lambda: None,
                ),
                (
                    "cover preview backfill",
                    _app.state.cover_preview_backfill.stop,
                ),
                (
                    "library warmup",
                    _app.state.library_warmup_thread.stop,
                ),
                (
                    "cover provider cache prune",
                    _app.state.cover_provider_cache_pruner.stop,
                ),
                (
                    "welcome mail retry worker",
                    lambda: welcome_worker.stop() if welcome_worker is not None else None,
                ),
                (
                    "library data corrections writer",
                    lambda: corrections_writer.stop() if corrections_writer is not None else None,
                ),
                (
                    "library watch supervisor",
                    lambda: _app.state.library_watch_supervisor.stop()
                    if _app.state.library_watch_supervisor is not None
                    else None,
                ),
                (
                    "library folder check",
                    lambda: runtime.library_folder_check.stop()
                    if getattr(runtime, "library_folder_check", None) is not None
                    else None,
                ),
                (
                    "library filesystem watcher",
                    lambda: _stop_library_watch_runtime(
                        watch_service=runtime.library_watch_service,
                        event_coordinator=runtime.library_event_coordinator,
                        targeted_executor=targeted_executor,
                        targeted_reconciler=targeted_reconciler,
                    ),
                ),
                (
                    "Last.fm retry worker",
                    lambda: stop_lastfm_retry_worker(runtime)
                    if lastfm_started
                    else None,
                ),
                (
                    "MusicBrainz artist attention backfill",
                    lambda: _app.state.musicbrainz_attention_backfill.stop()
                    if getattr(_app.state, "musicbrainz_attention_backfill", None) is not None else None,
                ),
                (
                    "MusicBrainz artist sync",
                    lambda: _app.state.musicbrainz_artist_sync.stop()
                    if getattr(_app.state, "musicbrainz_artist_sync", None) is not None else None,
                ),
                (
                    "MusicBrainz enrichment worker",
                    lambda: stop_musicbrainz_enrichment_worker(_app),
                ),
                (
                    "live library change broker",
                    lambda: getattr(_app.state, "library_change_broker", None)
                    and _app.state.library_change_broker.stop(),
                ),
                ("waveform peaks", _app.state.waveform_peaks_registry.shutdown),
                ("playback PCM", _app.state.playback_pcm_registry.shutdown),
                ("MP3 stream map store", close_stream_map_store),
                ("runtime asset versions", runtime_asset_version_cache.close),
                ("runtime", lambda: request_runtime_shutdown(runtime)),
            )
            for stage, shutdown in shutdown_stages:
                try:
                    result = shutdown()
                    if isawaitable(result):
                        await result
                except BaseException as exc:
                    shutdown_errors.append((stage, exc))
            if shutdown_errors:
                details = "; ".join(
                    f"{stage}: {error}" for stage, error in shutdown_errors
                )
                raise RuntimeError(
                    f"application shutdown failed: {details}"
                ) from shutdown_errors[0][1]

        lastfm_started = True
        try:
            if (
                runtime.config.get("MUSICBRAINZ_ENRICHMENT_ENABLED") is True
                and str(
                    runtime.config.get("ALBUM_HAVEN_APP_DATABASE_URL") or ""
                ).strip()
            ):
                enrichment_scheduler = MusicBrainzEnrichmentScheduler(
                    MusicBrainzEnrichmentPostgresRepository(runtime.config)
                )
                runtime.config["_MUSICBRAINZ_ENRICHMENT_SCHEDULER"] = (
                    enrichment_scheduler
                )
                _app.state.musicbrainz_enrichment_api_service = (
                    build_musicbrainz_enrichment_api_service(runtime.config)
                )
                try:
                    schedule_startup_backfill(enrichment_scheduler)
                except Exception:
                    # Enrichment is optional; a missing migration or transient
                    # database error must not keep the application down.
                    runtime.logger.warning("MusicBrainz startup backfill could not be scheduled.")
            start_musicbrainz_enrichment_worker(_app)
            if str(runtime.config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip():
                # Counts the artists older than the attention rows once (migration 0369), then stops.
                _app.state.musicbrainz_attention_backfill = MusicBrainzArtistAttentionBackfill(
                    runtime.config, logger=runtime.logger,
                )
                _app.state.musicbrainz_attention_backfill.start()
                # The owner's MusicBrainz sync runs here in batches, never inside its request.
                _app.state.musicbrainz_artist_sync = MusicBrainzArtistSync(
                    MusicBrainzEnrichmentPostgresRepository(runtime.config), logger=runtime.logger,
                )
                _app.state.musicbrainz_artist_sync.start()
            if web_hosts_background:
                start_lastfm_retry_worker(runtime)
            welcome_worker = start_welcome_retry_worker(_app) if web_hosts_background else None
            from music_app.services.library_roots_postgres import is_library_roots_postgres_available

            if runtime.config.get("SHARED_LIBRARY_BROWSE_ONLY") is not True and is_library_roots_postgres_available(runtime.config):
                from music_app.routes.library_data_corrections_asgi import LibraryDataCorrectionsWriter

                corrections_writer = LibraryDataCorrectionsWriter(_app)
                corrections_writer.start()
            targeted_executor = _BoundedExecutorAdmission(
                create_daemon_executor(
                    max_workers=1,
                    thread_name_prefix="albumhaven-targeted-reconciliation",
                ),
                max_outstanding=1,
            )
            def after_targeted_reconciliation_commit(result) -> None:
                invalidate_targeted_library_projections(
                    runtime.library_state,
                    runtime.config,
                    revision=result.revision,
                    affected_album_keys=result.affected_album_keys,
                    track_paths=result.active_track_paths if result.paths_complete else (),
                )
                queue_watcher_cover_refresh_for_track_paths_for_state(
                    runtime.library_state,
                    runtime.config,
                    runtime.logger,
                    set(result.new_track_paths),
                    affected_album_keys=result.affected_album_keys,
                )
                schedule_after_targeted_commit(
                    runtime.config.get("_MUSICBRAINZ_ENRICHMENT_SCHEDULER"),
                    result,
                    logger=runtime.logger,
                )

            targeted_reconciler = TargetedLibraryReconciler(
                runtime.config,
                repository=select_scan_cache_adapter(runtime.config),
                root_definitions=get_library_roots(runtime.config),
                exception_overrides_provider=lambda: load_exception_overrides(
                    runtime.config
                ),
                after_commit=after_targeted_reconciliation_commit,
                reservation_acquirer=acquire_structural_tag_edit_reservation,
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
        except BaseException:
            await shutdown_resources()
            raise

        def targeted_request_root_ids(request) -> tuple[str, ...]:
            root_ids = {str(request.root_id)}
            for move in request.moves:
                root_ids.add(str(move.source_root_id))
                root_ids.add(str(move.destination_root_id))
            return tuple(sorted(root_id for root_id in root_ids if root_id))

        def reconcile_targeted_request(request) -> None:
            changed_paths = [*request.paths, *request.deleted_paths, *request.deleted_subtrees]
            changed_subtrees = list(request.deleted_subtrees)
            for move in request.moves:
                changed_paths.extend((move.source, move.destination))
                if move.is_directory:
                    changed_subtrees.extend((move.source, move.destination))
            from music_app.services.local_cover_inventory import watch_request_relocates_tracks

            _app.state.local_cover_inventory.invalidate_paths(
                changed_paths,
                subtree_paths=changed_subtrees,
                context_changed=watch_request_relocates_tracks(
                    request, set(runtime.config.get("IMAGE_EXTENSIONS") or ()),
                ),
            )
            root_healthy = all(
                runtime.library_watch_health_service
                .root_allows_destructive_reconciliation(root_id)
                for root_id in targeted_request_root_ids(request)
            )
            result = targeted_reconciler.reconcile(
                request,
                root_healthy=root_healthy,
            )
            if getattr(result, "health", None) == "stable_write_unavailable":
                for root_id in targeted_request_root_ids(request):
                    persist_library_watch_problem(
                        CoordinatorProblem("stable_write_unavailable", root_id)
                    )
            return result

        # Album Details "Re-scan" publishes through the watcher's own reconciliation.
        _app.state.reconcile_library_paths = reconcile_targeted_request
        # Migration 0358: the one-time file identity backfill, in the background; it stops for good at its
        # completion marker. New and changed files get their identity from the scan's own read.
        from music_app.services.file_identity_backfill import FileIdentityBackfillOwner

        _app.state.file_identity_backfill = FileIdentityBackfillOwner(
            runtime.config,
            scan_running=lambda: bool(runtime.library_state.get("scan_in_progress")),
            progress=runtime.library_state.update,
            logger=runtime.logger,
        )
        _app.state.file_identity_backfill.start()
        # Migration 0381: the identities of saved cover selections' sources, recorded in the background so the
        # cover replace/delete owner check reads matching albums by key.
        from music_app.services.ordered_cover_sources import OrderedCoverSourceIdentityOwner

        _app.state.cover_source_identity = OrderedCoverSourceIdentityOwner(
            runtime.config, progress=runtime.library_state.update, logger=runtime.logger,
        )
        _app.state.cover_source_identity.start()

        def submit_targeted_reconciliation(request) -> None:
            targeted_executor.submit(request)

        def persist_library_watch_health(event) -> None:
            try:
                if runtime.library_watch_health_service.record_event(event):
                    targeted_executor.request_catch_up(frozenset({event.root_id}))
            except Exception:
                runtime.logger.exception(
                    "Unable to persist library watcher health event."
                )

        def persist_library_watch_problem(problem) -> None:
            try:
                runtime.library_watch_health_service.record_problem(problem)
            except Exception:
                runtime.logger.exception(
                    "Unable to persist library watcher health problem."
                )

        automatic_recovery_started_at: dict[frozenset[str], str] = {}

        def scan_in_progress() -> bool:
            return bool(runtime.library_state.get("scan_in_progress"))

        def wait_for_scan() -> None:
            while scan_in_progress():
                if targeted_reconciler.wait_for_stop(_CATCH_UP_SCAN_POLL_SECONDS):
                    raise RuntimeError("Library watcher catch-up stopped before the scan finished.")

        def catch_up_library_roots(root_ids: frozenset[str]) -> None:
            # A running full scan re-reads every root; a concurrent catch-up
            # doubled disk reads and contended its publication (sandbox2
            # 2026-11-05, where a catch-up started just before the startup
            # repair scan). Start after it, and yield to one that starts midway.
            wait_for_scan()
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
                        interrupted=scan_in_progress,
                    )
                    if getattr(result, "health", None) != "deferred":
                        break
                    wait_for_scan()
                if getattr(result, "health", None) != "healthy":
                    runtime.logger.warning(
                        "Library watcher catch-up failed for root %s (%s).",
                        root_id, getattr(result, "health", None),
                    )
                    failed.add(root_id)
            recovered = frozenset(root_ids) - failed - unavailable
            if recovered:
                automatic_recovery_started_at[recovered] = recovery_started_at
            if failed or unavailable:
                raise LibraryCatchUpRootsFailedError(
                    failed=frozenset(failed), unavailable=frozenset(unavailable),
                )

        def clear_recovered_library_roots(root_ids: frozenset[str]) -> None:
            recovery_started_at = automatic_recovery_started_at.pop(root_ids)
            runtime.library_watch_health_service.clear_after_reconciliation(
                observed_root_ids=root_ids,
                reconciliation_started_at=recovery_started_at,
            )

        targeted_executor = TargetedReconciliationScheduler(
            reconcile=reconcile_targeted_request,
            catch_up=catch_up_library_roots,
            record_problem=persist_library_watch_problem,
            clear_recovered=clear_recovered_library_roots,
            executor=targeted_executor,
            logger=runtime.logger,
        )

        root_change_executor = create_daemon_executor(max_workers=1, thread_name_prefix="albumhaven-root-changes")

        def run_root_changes(added_roots, removed_roots, saved_at) -> None:
            from music_app.services.gallery_projection_postgres import queue_journaled_relation_drain
            from music_app.services.library_reachability import folder_is_readable as readable
            from music_app.services.root_change_reconciliation import reconcile_root_changes, replay_root_change_journal

            started = time.monotonic()
            runtime.logger.info("Library root change indexing started queued_ms=%.0f added=%s removed=%s",
                                (started - saved_at) * 1000, len(added_roots), len(removed_roots))

            def reconcile_target(root_id, target, *, whole_root=False) -> None:
                wait_for_scan()
                step = time.monotonic()
                # A folder pass publishes what it reads; only the whole-root pass looks for files gone from
                # disk (its subtree lookups read the root's stored files, which a folder pass need not).
                result = targeted_reconciler.reconcile(
                    TargetedReconciliationRequest(root_id=root_id, paths=frozenset({target}),
                                                  deleted_subtrees=frozenset({target}) if whole_root else frozenset()),
                    root_healthy=True, publication_guard=None, reuse_unchanged_entries=True,
                    interrupted=scan_in_progress, require_stable_writes=False,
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
                    catch_up_library_roots(frozenset({root_id}))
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

        def reconcile_library_root_changes(added_roots, removed_roots) -> bool:
            if not added_roots and not removed_roots:
                return False
            runtime.library_state["roots_reconciling"] = True
            try:
                root_change_executor.submit(run_root_changes, [dict(root) for root in added_roots],
                                            [dict(root) for root in removed_roots], time.monotonic())
            except Exception:
                runtime.library_state["roots_reconciling"] = False
                runtime.logger.exception("Library root change could not be queued; Full Rescan indexes it.")
                return False
            return True

        _app.state.reconcile_library_root_changes = reconcile_library_root_changes

        try:
            runtime.library_event_coordinator = LibraryEventCoordinator(
                emit_request=submit_targeted_reconciliation,
                emit_health_event=persist_library_watch_health,
                emit_problem=persist_library_watch_problem,
                drain_at_capacity=True,
                auto_schedule=True,
            )
            runtime.library_watch_service = LibraryWatchService(
                WatchdogLibraryEventSource(get_library_roots(runtime.config)),
                runtime.library_event_coordinator.accept,
            )
            _app.state.library_watch_service = runtime.library_watch_service
        except BaseException:
            await shutdown_resources()
            raise

        def queue_media_write_reconcile(path: str) -> None:
            """A file found replaced or gone at its write: the keyed reconcile re-indexes it."""
            from music_app.services.library_watch import LibraryEventKind, normalize_library_event

            event = normalize_library_event(
                LibraryEventKind.MODIFIED, path, roots=get_library_roots(runtime.config),
            )
            if event is not None:
                runtime.library_event_coordinator.accept(event)

        configure_media_write_reservations(
            runtime.config.get("ALBUM_HAVEN_APP_DATABASE_URL"), queue_reconcile=queue_media_write_reconcile,
        )

        def replace_live_library_roots(roots) -> None:
            from music_app.services.library_root_overlaps import refresh_root_overlaps

            roots = [dict(root) for root in roots]
            apply_library_roots(roots, refresh_root_overlaps(runtime.config, roots))

        def apply_library_roots(roots, overlaps) -> None:
            from music_app.services.library_root_overlaps import without_held_roots

            # A root overlapping another by folder identity is not watched (design 2026-12-08, section 6).
            root_definitions = tuple(without_held_roots(roots, {overlap["root_id"] for overlap in overlaps}))
            # The cover inventory is not written: each open checks its stored folder against the new roots.
            targeted_reconciler.replace_roots(root_definitions)
            try:
                runtime.library_watch_service.replace_roots(root_definitions)
            except Exception:
                for root in root_definitions:
                    persist_library_watch_problem(CoordinatorProblem("reconciliation_failed", str(root.get("id") or "")))
                raise

        runtime.replace_library_watch_roots = replace_live_library_roots
        _app.state.replace_library_watch_roots = replace_live_library_roots

        def check_root_overlaps_after_start() -> None:
            """Once after an update: stat the configured root folders (a handful) and hold an overlapping root."""
            from music_app.services.library_root_overlaps import refresh_root_overlaps

            try:
                roots = [dict(root) for root in get_library_roots(runtime.config)]
                if overlaps := refresh_root_overlaps(runtime.config, roots):
                    apply_library_roots(roots, overlaps)
            except Exception:
                runtime.logger.exception("Overlapping library roots could not be checked; they are checked again "
                                         "at the next settings save.")

        _app.state.check_root_overlaps = check_root_overlaps_after_start
        _app.state.root_overlap_check = threading.Thread(
            target=check_root_overlaps_after_start, name="albumhaven-root-overlap-check", daemon=True,
        )
        _app.state.root_overlap_check.start()

        def recover_library_watch_after_manual_scan(
            *,
            scan_mode,
            scan_started_at,
            observed_root_ids,
        ) -> int:
            return _recover_library_watch_after_manual_scan(
                health_service=runtime.library_watch_health_service,
                targeted_reconciler=targeted_reconciler,
                watch_service=runtime.library_watch_service,
                root_definitions=get_library_roots(runtime.config),
                scan_mode=scan_mode,
                scan_started_at=scan_started_at,
                observed_root_ids=observed_root_ids,
            )

        runtime.config["_LIBRARY_WATCH_MANUAL_RECOVERY_CALLBACK"] = (
            recover_library_watch_after_manual_scan
        )
        try:
            runtime.library_watch_service.start()
        except BaseException:
            await shutdown_resources()
            raise
        if (
            str(runtime.config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
            and runtime.config.get("SHARED_LIBRARY_BROWSE_ONLY") is not True
        ):
            _app.state.library_watch_supervisor = _start_library_watch_supervisor(
                runtime,
                targeted_reconciler=targeted_reconciler,
                catch_up_library_roots=catch_up_library_roots,
                persist_library_watch_problem=persist_library_watch_problem,
                request_root_recovery=targeted_executor.request_catch_up,
            )
        _app.state.background_runner = None
        if str(runtime.config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip():
            from music_app.services.gallery_membership_catch_up import (
                INVENTORY_REVISION_ANNOUNCEMENT,
                apply_inventory_revision_announcement,
            )
            from music_app.services import library_scan_job, problematic_index
            from music_app.services.state import _CACHE_LOCK as state_cache_lock
            from music_app.worker import ROLES, build_runner

            # In-process mode hosts every lane here; worker mode records web's version and heartbeat (the worker
            # refuses jobs while the two run different code) and applies what the worker announces.
            announcements = {} if web_hosts_background else {
                INVENTORY_REVISION_ANNOUNCEMENT: apply_inventory_revision_announcement(
                    runtime.library_state, runtime.config),
                **problematic_index.web_announcements(runtime.config),
                **library_scan_job.web_announcements(runtime.library_state, runtime.config, state_cache_lock,
                                                     runtime.logger),
            }
            try:
                runner = build_runner(runtime.config, mode="inprocess" if web_hosts_background else "web",
                                      roles=ROLES if web_hosts_background else (), logger=runtime.logger,
                                      announcements=announcements)
                await run_in_threadpool(runner.start)
                _app.state.background_runner = runner
            except Exception:
                runtime.logger.exception("The background runner could not start; background jobs wait for it.")
        _startup_timing(runtime.logger, "ready")
        try:
            configured_root_ids = {
                str(root.get("id") or "") for root in get_library_roots(runtime.config)
            }
            targeted_executor.request_catch_up(frozenset(
                problem.root_id
                for problem in runtime.library_watch_health_service.load_problems()
                if problem.root_id in configured_root_ids
            ))
        except Exception:
            runtime.logger.exception("Unable to schedule persisted library watcher recovery.")
        stall_watch = start_stall_watch_if_enabled()
        try:
            yield
        finally:
            if stall_watch is not None:
                stall_watch.stop()
            await shutdown_resources()

    app = FastAPI(
        title=APP_NAME,
        version=APP_VERSION,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    _configure_asgi_app(app, runtime)
    _startup_timing(runtime.logger, "configured")
    return app
