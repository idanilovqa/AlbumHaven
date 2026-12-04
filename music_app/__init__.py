from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from inspect import isawaitable
import logging
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import AsyncIterator

from music_app.services.app_copy import APP_COPY_HEADER, mark_app_copy_data


_POSTGRES_RELATION_WARMUP_DELAY_SECONDS = 5.0
# Startup stages are logged with the time since this package was imported, so a slow cold start
# shows where its time went.
_STARTUP_STARTED = time.perf_counter()


def _startup_timing(logger, stage: str) -> None:
    logger.info("Startup timing stage=%s elapsed_ms=%d", stage,
                round((time.perf_counter() - _STARTUP_STARTED) * 1000))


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
    def __init__(self, worker: threading.Thread, stop_requested: threading.Event) -> None:
        self._worker = worker
        self._stop_requested = stop_requested

    @property
    def daemon(self) -> bool:
        return self._worker.daemon

    def request_stop(self) -> None:
        self._stop_requested.set()

    async def stop(self, *, timeout_seconds: float = 30.0) -> None:
        self.request_stop()
        await asyncio.to_thread(self._worker.join, timeout_seconds)
        if self._worker.is_alive():
            raise TimeoutError(
                "Library background warm-up did not stop within "
                f"{timeout_seconds:g} seconds."
            )


def _start_library_warmup(
    runtime,
    hydrate,
    ensure_relations,
    start_refresh,
    prewarm_postgres,
    hydrate_metadata=None,
    recover_persistence=None,
    import_attestation_revocations=None,
    import_cover_cache=None,
    freeze_startup_objects=None,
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
                try:
                    prewarm_postgres(database_url)
                except Exception:
                    runtime.logger.exception("Postgres connection pool prewarm failed.")
                _startup_timing(runtime.logger, "warmup-pool")
                if stop_requested.is_set():
                    return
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
                if import_attestation_revocations is not None:
                    try:
                        import_attestation_revocations(runtime.config, stop_requested=stop_requested)
                    except Exception:
                        runtime.logger.exception("Attestation status list import failed.")
                _startup_timing(runtime.logger, "warmup-attestations")
                if stop_requested.wait(_POSTGRES_RELATION_WARMUP_DELAY_SECONDS):
                    return
                ensure_relations(runtime, cancel_requested=stop_requested)
                _startup_timing(runtime.logger, "warmup-relations-ready")
                # After relation readiness: the one-time backfill never delays artist pages at startup.
                if import_cover_cache is not None and not stop_requested.is_set():
                    try:
                        import_cover_cache(runtime.config, stop_requested=stop_requested)
                    except Exception:
                        runtime.logger.exception("Cover provider cache import failed.")
                freeze_after_warmup()
                # /status reports it, so a measurement can start once startup work no longer competes.
                if not stop_requested.is_set():
                    runtime.library_state["startup_warmup_complete"] = True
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
    return _LibraryWarmupHandle(worker, stop_requested)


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
                    targeted_executor.shutdown(wait=False, cancel_futures=True)


def _start_library_watch_supervisor(
    runtime,
    *,
    targeted_reconciler,
    catch_up_library_roots,
    persist_library_watch_problem,
    repository,
    catch_up_class,
    supervisor_class,
    request_class,
    problem_class,
    start_background_refresh,
    get_roots,
):
    """Keep the watcher running and catch up on changes it missed (owner, 2026-12-04)."""

    def reconcile(root_id, paths, deleted_subtrees) -> None:
        result = targeted_reconciler.reconcile(
            request_class(root_id=root_id, paths=paths, deleted_subtrees=deleted_subtrees),
            root_healthy=runtime.library_watch_health_service
            .root_allows_destructive_reconciliation(root_id),
        )
        if getattr(result, "health", None) != "healthy":
            raise RuntimeError(f"Library change catch-up could not reconcile root {root_id}.")

    def start_quick_scan() -> bool:
        if runtime.config.get("SHARED_LIBRARY_BROWSE_ONLY") is True:
            return False
        return start_background_refresh(
            runtime.library_state,
            runtime.config,
            runtime.logger,
            force=True,
            scan_mode="watcher_catch_up",
        )

    def report_missed_changes() -> None:
        for root in get_roots(runtime.config):
            persist_library_watch_problem(
                problem_class("reconciliation_failed", str(root.get("id") or ""))
            )

    def automatic_recovery() -> bool:
        try:
            return repository.automatic_recovery_enabled()
        except Exception:
            runtime.logger.exception("Watcher recovery setting unavailable; recovering anyway.")
            return True

    supervision_started_at = time.monotonic()
    catch_up = catch_up_class(
        roots_provider=lambda: get_roots(runtime.config),
        load_checkpoints=repository.load_checkpoints,
        save_checkpoint=repository.save_checkpoint,
        reconcile=reconcile,
        supported_extensions=runtime.config.get("SUPPORTED_EXTENSIONS", ()),
        reconcile_whole_roots=catch_up_library_roots,
        start_quick_scan=start_quick_scan,
        logger=runtime.logger,
    )
    supervisor = supervisor_class(
        watch_service=runtime.library_watch_service,
        catch_up=lambda include_journal_less_roots: catch_up.run(
            include_journal_less_roots=include_journal_less_roots
        ),
        automatic_recovery=automatic_recovery,
        report_missed_changes=report_missed_changes,
        logger=runtime.logger,
        # A warmup that failed never sets its flag: catch up anyway after ten minutes.
        ready=lambda: runtime.library_state.get("startup_warmup_complete") is True
        or time.monotonic() - supervision_started_at >= 600.0,
    )
    supervisor.start()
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
    from music_app.routes.android_artifacts_asgi import router as android_artifacts_router
    from music_app.routes.download_links_asgi import router as download_links_router
    from music_app.services.waveform_peak_cache_postgres import (
        PostgresWaveformPeakCacheRepository,
    )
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
    app.state.logger = runtime.logger
    app.state.cold_scan_handoff_lock = runtime.cold_scan_handoff_lock
    runtime.library_watch_health_service = LibraryWatchHealthService(
        PostgresLibraryWatchHealthStore(runtime.config)
    )
    app.state.library_watch_health_service = runtime.library_watch_health_service
    app.state.playback_pcm_registry = PlaybackPcmRegistry()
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
    # Added before the private boundary so it runs inside it, where the actor is resolved.
    app.add_middleware(CoverReferenceBoundary)
    install_private_route_boundary(app)
    immutable_nested_javascript_paths = {
        "/static/js/audio-worklets/gapless-playback-processor.js",
        "/static/js/runtime/alert-components.js",
    }

    def is_versioned_live_asset(path: str) -> bool:
        if path == "/static/app.js" or path.startswith("/static/css/"):
            return True
        if path in immutable_nested_javascript_paths:
            return True
        if not path.startswith("/static/js/"):
            return False
        return "/" not in path.removeprefix("/static/js/")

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
        response = await call_next(request)
        path = request.url.path
        if (
            path == "/static/app.js"
            or path.startswith("/static/js/")
            or path.startswith("/static/css/")
        ):
            runtime_asset_version = app.state.runtime_asset_version
            if (
                response.status_code == 200
                and is_versioned_live_asset(path)
                and runtime_asset_version != "missing"
                and request.query_params.multi_items() == [("v", runtime_asset_version)]
            ):
                response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            else:
                response.headers["Cache-Control"] = "no-store, max-age=0"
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

    # Outermost, so it compresses the final JSON body after every other middleware.
    app.add_middleware(JsonGzipMiddleware)
    app.mount("/static", CompressedStaticFiles(directory=str(static_dir)), name="static")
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
    from music_app.services.library_roots import get_library_roots
    from music_app.services.library_change_catch_up import LibraryChangeCatchUp
    from music_app.services.library_watch_recovery_postgres import (
        LibraryWatchRecoveryRepository,
    )
    from music_app.services.library_watch_supervisor import LibraryWatchSupervisor
    from music_app.services.library_event_coordinator import (
        CoordinatorProblem,
        LibraryEventCoordinator,
        TargetedReconciliationRequest,
    )
    from music_app.services.exception_overrides import load_exception_overrides
    from music_app.services.runtime_shutdown import create_daemon_executor
    from music_app.services.scan_cache_persistence import select_scan_cache_adapter
    from music_app.services.save_tasks import acquire_structural_tag_edit_reservation
    from music_app.services.targeted_library_reconciliation import (
        TargetedLibraryReconciler,
    )
    from music_app.services.targeted_reconciliation_scheduler import (
        TargetedReconciliationScheduler,
    )
    from music_app.services.runtime_shutdown import request_runtime_shutdown
    from music_app.services.runtime_asset_versions import runtime_asset_version_cache
    from music_app.services.postgres_connections import prewarm_connection_pool
    from music_app.services.android_attestation_revocations import import_status_list_on_startup
    from music_app.services.cover_provider_cache import (
        configure_shared_cover_search_cache,
        import_cover_search_cache_file,
    )
    from music_app.services.gc_policy import freeze_startup_objects
    from music_app.services.mp3_stream_map import configure_stream_map_store
    from music_app.services.state import (
        ensure_runtime_relation_projection_ready,
        hydrate_runtime_library_state_on_startup,
        hydrate_runtime_scan_metadata_on_startup,
        recover_runtime_library_persistence_on_startup,
        invalidate_targeted_library_projections,
        queue_watcher_cover_refresh_for_track_paths_for_state,
        start_background_refresh_for_state,
    )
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
        configure_shared_cover_search_cache(runtime.config)
        configure_stream_map_store(runtime.config)
        _startup_timing(runtime.logger, "previews-and-cover-cache")
        _app.state.library_warmup_thread = _start_library_warmup(
            runtime,
            hydrate_runtime_library_state_on_startup,
            ensure_runtime_relation_projection_ready,
            start_background_refresh_for_state,
            prewarm_connection_pool,
            hydrate_metadata=hydrate_runtime_scan_metadata_on_startup,
            recover_persistence=recover_runtime_library_persistence_on_startup,
            import_attestation_revocations=import_status_list_on_startup,
            import_cover_cache=import_cover_search_cache_file,
            freeze_startup_objects=freeze_startup_objects,
        )
        lastfm_started = False
        welcome_worker = None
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
                    "welcome mail retry worker",
                    lambda: welcome_worker.stop() if welcome_worker is not None else None,
                ),
                (
                    "library watch supervisor",
                    lambda: _app.state.library_watch_supervisor.stop()
                    if _app.state.library_watch_supervisor is not None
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
                    "MusicBrainz enrichment worker",
                    lambda: stop_musicbrainz_enrichment_worker(_app),
                ),
                ("waveform peaks", _app.state.waveform_peaks_registry.shutdown),
                ("playback PCM", _app.state.playback_pcm_registry.shutdown),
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
            start_lastfm_retry_worker(runtime)
            welcome_worker = start_welcome_retry_worker(_app)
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

        def submit_targeted_reconciliation(request) -> None:
            targeted_executor.submit(request)

        def persist_library_watch_health(event) -> None:
            try:
                runtime.library_watch_health_service.record_event(event)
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

        def catch_up_library_roots(root_ids: frozenset[str]) -> None:
            recovery_started_at = datetime.now(timezone.utc).isoformat()
            roots_by_id = {
                str(root.get("id") or ""): dict(root)
                for root in get_library_roots(runtime.config)
            }
            for root_id in sorted(root_ids):
                root = roots_by_id.get(root_id)
                if root is None:
                    raise RuntimeError(
                        f"Library watcher catch-up root is no longer configured: {root_id}"
                    )
                root_path = Path(str(root.get("path") or ""))
                if not root_path.is_dir():
                    raise OSError(
                        f"Library watcher catch-up root is unavailable: {root_id}"
                    )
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
                )
                if getattr(result, "health", None) != "healthy":
                    raise RuntimeError(
                        f"Library watcher catch-up failed for root {root_id}."
                    )
            automatic_recovery_started_at[root_ids] = recovery_started_at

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

        def replace_live_library_roots(roots) -> None:
            root_definitions = tuple(dict(root) for root in roots)
            targeted_reconciler.replace_roots(root_definitions)
            try:
                runtime.library_watch_service.replace_roots(root_definitions)
            except Exception:
                for root in root_definitions:
                    persist_library_watch_problem(CoordinatorProblem("reconciliation_failed", str(root.get("id") or "")))
                raise

        runtime.replace_library_watch_roots = replace_live_library_roots
        _app.state.replace_library_watch_roots = replace_live_library_roots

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
        if str(runtime.config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip():
            _app.state.library_watch_supervisor = _start_library_watch_supervisor(
                runtime,
                targeted_reconciler=targeted_reconciler,
                catch_up_library_roots=catch_up_library_roots,
                persist_library_watch_problem=persist_library_watch_problem,
                repository=LibraryWatchRecoveryRepository(runtime.config),
                catch_up_class=LibraryChangeCatchUp,
                supervisor_class=LibraryWatchSupervisor,
                request_class=TargetedReconciliationRequest,
                problem_class=CoordinatorProblem,
                start_background_refresh=start_background_refresh_for_state,
                get_roots=get_library_roots,
            )
        _startup_timing(runtime.logger, "ready")
        try:
            yield
        finally:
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
