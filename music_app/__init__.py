from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from inspect import isawaitable
import logging
import os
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
    preload_cover_certificates=None,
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
            began = time.perf_counter()
            frozen = freeze_startup_objects()
            runtime.logger.info(
                "Start-up objects frozen for garbage collection: %s elapsed_ms=%d", frozen, (time.perf_counter() - began) * 1000)
        except Exception:
            runtime.logger.exception("Freezing start-up objects failed.")

    def warm_library_state() -> None:
        # This thread starts before "ready" is logged: its own start shows how long each of its phases took.
        _startup_timing(runtime.logger, "warmup-started")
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
                if preload_cover_certificates is not None and not stop_requested.is_set():
                    # After the first page: over a second of work on some computers, which the first remote cover
                    # otherwise waits for. A failed load is tried again by that cover.
                    try:
                        preload_cover_certificates()
                    except Exception:
                        runtime.logger.exception("Loading the certificates for remote covers failed.")
                    _startup_timing(runtime.logger, "warmup-cover-certificates")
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

    from music_app.routes.api_read_asgi_routes import router as api_read_asgi_router
    from music_app.routes.auth_asgi import router as auth_asgi_router
    from music_app.routes.admin_asgi import router as admin_asgi_router
    from music_app.routes.account_asgi import router as account_asgi_router
    from music_app.routes.appearance_asgi import router as appearance_asgi_router
    from music_app.routes.client_layout_asgi import router as client_layout_asgi_router
    from music_app.routes.selection_accent_asgi import router as selection_accent_asgi_router
    from music_app.routes.musicbrainz_enrichment_asgi import (
        lookup_router as musicbrainz_lookup_asgi_router,
        router as musicbrainz_enrichment_asgi_router,
    )
    from music_app.routes.musicbrainz_corrections_asgi import router as musicbrainz_corrections_asgi_router
    from music_app.routes.musicbrainz_album_identity_asgi import router as musicbrainz_album_identity_asgi_router
    from music_app.routes.discogs_albums_asgi import router as discogs_albums_asgi_router
    from music_app.routes.discogs_artist_asgi import router as discogs_artist_asgi_router
    from music_app.routes.artist_biography_asgi import router as artist_biography_asgi_router
    from music_app.routes.musicbrainz_album_info_asgi import router as musicbrainz_album_info_asgi_router
    from music_app.routes.song_pages_asgi import router as song_pages_asgi_router
    from music_app.routes.musicbrainz_new_album_asgi import router as musicbrainz_new_album_asgi_router
    from music_app.routes.artist_sections_asgi import router as artist_sections_asgi_router
    from music_app.routes.musicbrainz_contributions_asgi import router as musicbrainz_contributions_asgi_router
    from music_app.routes.musicbrainz_series_asgi import router as musicbrainz_series_asgi_router
    from music_app.routes.api_wave_a_asgi_routes import router as api_wave_a_asgi_router
    from music_app.routes.api_wave_b_asgi_routes import router as api_wave_b_asgi_router
    from music_app.routes.api_wave_c_asgi_routes import router as api_wave_c_asgi_router
    from music_app.routes.saved_lists_asgi import router as saved_lists_asgi_router
    from music_app.routes.api_wave_d_asgi_routes import router as api_wave_d_asgi_router
    from music_app.routes.playback_stream_asgi import (
        PlaybackPcmRegistry,
        router as playback_stream_asgi_router,
    )
    from music_app.routes.playback_control_asgi import router as playback_control_router
    from music_app.routes.live_events_asgi import router as live_events_asgi_router
    from music_app.routes.android_artifacts_asgi import router as android_artifacts_router
    from music_app.routes.download_links_asgi import router as download_links_router
    from music_app.template_environment import create_template_environment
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
    from music_app.services.request_shape_guard import RequestShapeGuard
    from music_app.services.response_protection import ResponseProtection
    from music_app.services.route_templates import describe_endpoints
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
    app.state.templates = Jinja2Templates(env=create_template_environment())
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
            not request.scope["path"].startswith("/static/")
            and request.scope["path"] != "/status"
        ):
            cover_preview_backfill = getattr(
                app.state,
                "cover_preview_backfill",
                None,
            )
            if cover_preview_backfill is not None:
                cover_preview_backfill.note_foreground_activity()
            local_cover_inventory = getattr(app.state, "local_cover_inventory", None)
            if local_cover_inventory is not None and request.scope["path"] not in {
                "/utilities/cover-lookup/tasks", "/utilities/cover-lookup/tasks/counts",
                # An open lookup asks this every 3 seconds: counted as activity, it would hold back for good the
                # re-read of the changed folder it waits for.
                "/utilities/cover-lookup/gallery/listing-version",
            }:
                local_cover_inventory.note_foreground_activity()
        response = await call_next(request)
        # Reads of /static/ are answered by StaticAssetFastPath before this middleware.
        cache_control = runtime_asset_cache_control(
            request.scope["path"],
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
    app.add_middleware(ResponseProtection, hsts_seconds=lambda: app.state.config.get("ALBUM_HAVEN_HSTS_SECONDS") or 0)
    app.add_middleware(RequestShapeGuard)
    app.mount("/static", static_files, name="static")
    static_gzip_cache.warm_in_background(static_dir)
    app.include_router(auth_asgi_router)
    app.include_router(account_asgi_router)
    app.include_router(appearance_asgi_router)
    app.include_router(client_layout_asgi_router)
    app.include_router(selection_accent_asgi_router)
    app.include_router(musicbrainz_enrichment_asgi_router)
    app.include_router(musicbrainz_lookup_asgi_router)
    app.include_router(musicbrainz_corrections_asgi_router)
    app.include_router(musicbrainz_series_asgi_router)
    app.include_router(musicbrainz_album_identity_asgi_router)
    app.include_router(musicbrainz_album_info_asgi_router)
    app.include_router(discogs_artist_asgi_router)
    app.include_router(discogs_albums_asgi_router)
    app.include_router(artist_biography_asgi_router)
    app.include_router(song_pages_asgi_router)
    app.include_router(musicbrainz_new_album_asgi_router)
    app.include_router(artist_sections_asgi_router)
    app.include_router(musicbrainz_contributions_asgi_router)
    app.include_router(admin_asgi_router)
    app.include_router(web_asgi_router)
    app.include_router(api_read_asgi_router)
    app.include_router(api_wave_a_asgi_router)
    app.include_router(api_wave_b_asgi_router)
    app.include_router(saved_lists_asgi_router)
    app.include_router(api_wave_c_asgi_router)
    app.include_router(api_wave_d_asgi_router)
    app.include_router(playback_stream_asgi_router)
    app.include_router(live_events_asgi_router)
    app.include_router(playback_control_router)
    app.include_router(android_artifacts_router)
    app.include_router(download_links_router)
    describe_endpoints(app)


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
    from music_app.services.preview_inventory_recorder import PreviewInventoryRecorder
    from music_app.services.auth_welcome_worker import start_welcome_retry_worker
    from music_app.services.library_watch_host import MANUAL_RECOVERY_CALLBACK_KEY, LibraryWatchHost
    from music_app.services.runtime_shutdown import request_runtime_shutdown
    from music_app.services.runtime_asset_versions import runtime_asset_version_cache
    from music_app.services.postgres_connections import prewarm_connection_pool
    from music_app.services.postgres_first_requests import first_request_warmers
    from music_app.services.cover_provider_cache import CoverProviderCachePruner, configure_shared_cover_search_cache
    from music_app.services.gc_policy import freeze_startup_objects
    from music_app.services.stall_watch import start_if_enabled as start_stall_watch_if_enabled
    from music_app.services.cover_provider_http import _http_ssl_context as load_cover_certificates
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
    from music_app.services.musicbrainz_artist_sync import ArtistSyncWake, MusicBrainzArtistSync
    from music_app.services.musicbrainz_enrichment import MusicBrainzEnrichmentScheduler
    from music_app.services.musicbrainz_enrichment_api import (
        build_musicbrainz_enrichment_api_service,
    )
    from music_app.services.musicbrainz_corrections_postgres import enable_background_correction_refresh
    from music_app.services.musicbrainz_enrichment_postgres import (
        MusicBrainzEnrichmentPostgresRepository,
    )
    from music_app.services.musicbrainz_enrichment_triggers import (
        schedule_after_targeted_commit,
        schedule_startup_backfill,
    )
    from music_app.services.album_research_worker import start_album_research_worker, stop_album_research_worker
    from music_app.services.cover_judgment_worker import start_cover_judgment_worker, stop_cover_judgment_worker
    from music_app.services.musicbrainz_enrichment_worker import (
        start_musicbrainz_enrichment_worker,
        stop_musicbrainz_enrichment_worker,
    )
    from music_app.services.one_file_levels_jobs import start_one_file_levels_worker, stop_one_file_levels_worker
    from music_app.services.title_translations import start_title_translation_worker, stop_title_translation_worker
    from music_app.services.one_file_sheet_requests import request_sheets
    from music_app.services.sound_lookups import (
        start_sound_lookup_worker, stop_sound_lookup_worker, wake_sound_lookup_worker)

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
                preview_storage_state = preview_storage_repository.load_state()
            except Exception:
                runtime.logger.exception(
                    "Generated preview storage state was unavailable at startup."
                )
        preview_inventory_recorder = None
        preview_inventory_queue = None
        if preview_storage_repository is not None:
            def write_preview_inventory(source_path, preview_path) -> None:
                move_pending = record_generated_preview(
                    preview_storage_repository, source_path, preview_path
                )
                relocation_worker = _app.state.generated_preview_relocation
                # The worker has nothing to do for a recording unless a move is requested or running.
                if move_pending and relocation_worker is not None:
                    relocation_worker.wake()

            def preview_inventory_recorder(source_path, preview_path) -> None:
                try:
                    write_preview_inventory(source_path, preview_path)
                except Exception:
                    runtime.logger.exception(
                        "Generated preview inventory record failed for %s.",
                        preview_path,
                    )

            preview_inventory_queue = PreviewInventoryRecorder(
                write_preview_inventory, logger=runtime.logger
            )

        # /cover and the gallery's own generation queue the row, so no cover waits for it. A storage move's
        # search and the idle backfill write it directly: the move stages those rows right afterwards.
        _app.state.generated_preview_inventory_recorder = preview_inventory_queue
        runtime.config["_GENERATED_PREVIEW_INVENTORY_QUEUE"] = preview_inventory_queue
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
                flush_recordings=preview_inventory_queue.flush,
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
        # Migration 0431: the one-time retirement of the empty album and artist rows earlier code left behind.
        from music_app.services.empty_album_retirement_backfill import EmptyAlbumRetirementBackfill

        _app.state.empty_album_retirement_backfill = EmptyAlbumRetirementBackfill(runtime.config, logger=runtime.logger)
        _app.state.empty_album_retirement_backfill.start(after_seconds=_POSTGRES_RELATION_WARMUP_DELAY_SECONDS)
        # Migration 0954: the one-time read of the stored files without a length ("Broken Files").
        from music_app.services.audio_read_check_backfill import AudioReadCheckBackfill

        _app.state.audio_read_check_backfill = AudioReadCheckBackfill(runtime.config, logger=runtime.logger)
        _app.state.audio_read_check_backfill.start(after_seconds=_POSTGRES_RELATION_WARMUP_DELAY_SECONDS)
        # Migration 0464: the one-time grouping passes (regroup, carry, copy labels), once per library.
        from music_app.services.one_time_grouping_passes import GroupingPasses

        _app.state.grouping_passes = GroupingPasses(runtime.config, logger=runtime.logger)
        _app.state.grouping_passes.start(after_seconds=_POSTGRES_RELATION_WARMUP_DELAY_SECONDS)
        from music_app.worker import web_runs_background

        # Owners registered in music_app.worker.kinds run in the worker process in worker mode, not here.
        web_hosts_background = web_runs_background(runtime.config)
        if not web_hosts_background and str(runtime.config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip():
            from music_app.services.library_scan_job import SCAN_RUNS_IN_WORKER_KEY, WorkerScanControl

            # Slice 4: the worker runs library scans; web queues them and shows the fields the worker announces.
            runtime.library_state[SCAN_RUNS_IN_WORKER_KEY] = WorkerScanControl(runtime.config, runtime.logger)
            from music_app.services.worker_library import COVERS_RUN_IN_WORKER_KEY, WorkerCoverControl

            # Slice 4 part 2: cover runs work on the worker's library state; web queues their start and stop.
            runtime.library_state[COVERS_RUN_IN_WORKER_KEY] = WorkerCoverControl(runtime.config)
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
        from music_app.services.lastfm_postgres import LastfmPostgresAdapter

        try:
            await run_in_threadpool(LastfmPostgresAdapter(runtime.config).seal_saved_session_keys)
        except Exception as error:
            runtime.logger.error("Saved Last.fm session keys were not encrypted: %s", type(error).__name__)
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
            preload_cover_certificates=load_cover_certificates,
            gallery_header_missing=_root_gallery_header_missing,
        )
        lastfm_started = False
        welcome_worker = None
        corrections_writer = None
        watch_host = None
        _app.state.library_watch_supervisor = None
        _app.state.musicbrainz_enrichment_worker = None
        _app.state.album_research_worker = None
        _app.state.cover_judgment_worker = None
        _app.state.musicbrainz_enrichment_api_service = None
        _app.state.musicbrainz_corrections_writer = None
        _app.state.edits_queue_decision_runner = None

        async def shutdown_resources() -> None:
            _app.state.library_warmup_thread.request_stop()
            runtime.config.pop(MANUAL_RECOVERY_CALLBACK_KEY, None)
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
                (
                    "empty album retirement",
                    lambda: asyncio.to_thread(_app.state.empty_album_retirement_backfill.stop)
                    if getattr(_app.state, "empty_album_retirement_backfill", None) is not None else None,
                ),
                (
                    "audio read check",
                    lambda: asyncio.to_thread(_app.state.audio_read_check_backfill.stop)
                    if getattr(_app.state, "audio_read_check_backfill", None) is not None else None,
                ),
                (
                    "grouping passes",
                    lambda: asyncio.to_thread(_app.state.grouping_passes.stop)
                    if getattr(_app.state, "grouping_passes", None) is not None else None,
                ),
                # Joining the search threads stays off the event loop.
                ("missing album searches", lambda: asyncio.to_thread(_app.state.missing_album_searches.stop)),
                (
                    "emptied cover look",
                    lambda: asyncio.to_thread(_app.state.emptied_cover_return.stop)
                    if getattr(_app.state, "emptied_cover_return", None) is not None else None,
                ),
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
                    "preview inventory recorder",
                    lambda: asyncio.to_thread(preview_inventory_queue.stop)
                    if preview_inventory_queue is not None else None,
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
                    "musicbrainz corrections writer",
                    lambda: _app.state.musicbrainz_corrections_writer.stop()
                    if getattr(_app.state, "musicbrainz_corrections_writer", None) is not None else None,
                ),
                (
                    "edits queue decisions",
                    lambda: _app.state.edits_queue_decision_runner.stop()
                    if getattr(_app.state, "edits_queue_decision_runner", None) is not None else None,
                ),
                (
                    "library watch supervisor",
                    lambda: watch_host.stop_supervisor() if watch_host is not None else None,
                ),
                (
                    "library folder check",
                    lambda: watch_host.stop_folder_check() if watch_host is not None else None,
                ),
                (
                    "library filesystem watcher",
                    lambda: watch_host.stop_watcher() if watch_host is not None else None,
                ),
                (
                    "Last.fm retry worker",
                    lambda: stop_lastfm_retry_worker(runtime)
                    if lastfm_started
                    else None,
                ),
                ("cover check worker", lambda: stop_cover_judgment_worker(_app)),
                ("album research worker", lambda: stop_album_research_worker(_app)),
                ("title translation worker", lambda: stop_title_translation_worker(_app)),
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
                ("one-file levels worker", lambda: stop_one_file_levels_worker(_app)),
                ("sound look-up worker", lambda: stop_sound_lookup_worker(_app)),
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
            start_album_research_worker(_app)
            start_title_translation_worker(_app)
            start_cover_judgment_worker(_app)
            # A measured album's CUE sheet is written by the corrections writer (one_file_sheet_requests).
            start_one_file_levels_worker(_app, on_measured=lambda album_key: request_sheets([album_key]))
            start_sound_lookup_worker(_app)
            if str(runtime.config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip():
                # Stored data corrections follow tag changes and a migration's marks from here on (S4): the
                # refresh compares stored rows alone, so it runs with enrichment off too.
                enable_background_correction_refresh(
                    runtime.config.get("ALBUM_HAVEN_APP_DATABASE_URL"),
                    # Corrected values feed search and the gallery: the existing targeted
                    # invalidation drops their caches and Problematic Files'.
                    on_change=lambda album_keys: invalidate_targeted_library_projections(
                        runtime.library_state, runtime.config,
                        revision=int(runtime.library_state.get("inventory_mutation_revision") or 0),
                        affected_album_keys=tuple(album_keys)),
                    # After the first pages, like the relation warm-up.
                    after_seconds=_POSTGRES_RELATION_WARMUP_DELAY_SECONDS,
                )
                # Counts the artists older than the attention rows once (migration 0369), then stops.
                # Worker mode: the worker hosts both (music_app.worker.kinds); web only wakes the sync.
                if web_hosts_background:
                    _app.state.musicbrainz_attention_backfill = MusicBrainzArtistAttentionBackfill(
                        runtime.config, logger=runtime.logger,
                    )
                    _app.state.musicbrainz_attention_backfill.start()
                    # The owner's MusicBrainz sync runs here in batches, never inside its request.
                    _app.state.musicbrainz_artist_sync = MusicBrainzArtistSync(
                        MusicBrainzEnrichmentPostgresRepository(runtime.config), logger=runtime.logger,
                    )
                    _app.state.musicbrainz_artist_sync.start()
                else:
                    _app.state.musicbrainz_artist_sync_wake = ArtistSyncWake(runtime.config)
            start_album_research_worker(_app)
            start_title_translation_worker(_app)
            if web_hosts_background:
                start_lastfm_retry_worker(runtime)
            welcome_worker = start_welcome_retry_worker(_app) if web_hosts_background else None
            from music_app.services.library_roots_postgres import is_library_roots_postgres_available

            if runtime.config.get("SHARED_LIBRARY_BROWSE_ONLY") is not True and is_library_roots_postgres_available(runtime.config):
                from music_app.routes.library_data_corrections_asgi import LibraryDataCorrectionsWriter

                corrections_writer = LibraryDataCorrectionsWriter(_app)
                corrections_writer.start()
                from music_app.routes.musicbrainz_corrections_writer_asgi import MusicBrainzCorrectionsWriter

                # The Edits Queue's Write to files and Auto submit; it writes only with its switch on.
                _app.state.musicbrainz_corrections_writer = MusicBrainzCorrectionsWriter(_app)
                _app.state.musicbrainz_corrections_writer.start()
                from music_app.routes.musicbrainz_correction_decisions_asgi import EditsQueueDecisionRunner
                from music_app.services.musicbrainz_correction_decision_runs import MusicBrainzCorrectionDecisionRuns

                # The Edits Queue's Approve all and Undo all; it goes on with a run a stop left open.
                _app.state.edits_queue_decision_runner = EditsQueueDecisionRunner(
                    MusicBrainzCorrectionDecisionRuns(runtime.config),
                    after_undo=lambda account_id: _app.state.musicbrainz_corrections_writer.request_loose_put_backs(
                        actor_account_id=account_id),
                    after_run=lambda: wake_sound_lookup_worker(_app))
                _app.state.edits_queue_decision_runner.start()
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

            # The watcher, its reconciliation, the root-change pass and the supervisor: one owner, which the
            # worker hosts in worker mode (background-worker slice 5).
            watch_host = LibraryWatchHost(
                runtime,
                after_commit=after_targeted_reconciliation_commit,
                invalidate_cover_paths=lambda *paths, **context: _app.state.local_cover_inventory.invalidate_paths(
                    *paths, **context),
            )
            watch_host.build()
        except BaseException:
            await shutdown_resources()
            raise

        # Album Details "Re-scan" publishes through the watcher's own reconciliation.
        _app.state.reconcile_library_paths = watch_host.reconcile_paths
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
        # The one-time look for user-chosen covers an earlier version emptied; it stops for good once done.
        from music_app.services.emptied_cover_return import EmptiedCoverReturn

        _app.state.emptied_cover_return = EmptiedCoverReturn(
            runtime.config,
            scan_running=lambda: bool(runtime.library_state.get("scan_in_progress")),
            logger=runtime.logger,
        )
        _app.state.emptied_cover_return.start()
        # Migration 0381: the identities of saved cover selections' sources, recorded in the background so the
        # cover replace/delete owner check reads matching albums by key.
        from music_app.services.ordered_cover_sources import OrderedCoverSourceIdentityOwner

        if web_hosts_background:  # worker mode: the worker's covers lane hosts it and announces its progress
            _app.state.cover_source_identity = OrderedCoverSourceIdentityOwner(
                runtime.config, progress=runtime.library_state.update, logger=runtime.logger,
            )
            _app.state.cover_source_identity.start()

        _app.state.reconcile_library_root_changes = watch_host.reconcile_root_changes
        _app.state.library_watch_service = runtime.library_watch_service
        runtime.replace_library_watch_roots = watch_host.replace_roots
        _app.state.replace_library_watch_roots = watch_host.replace_roots
        _app.state.check_root_overlaps = watch_host.check_root_overlaps
        try:
            # Worker mode: the worker's "library-watch" service watches and supervises; web keeps the
            # reconciliation its own requests wait on.
            watch_host.start(watch=web_hosts_background, supervise=(
                web_hosts_background
                and bool(str(runtime.config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip())
                and runtime.config.get("SHARED_LIBRARY_BROWSE_ONLY") is not True
            ))
        except BaseException:
            await shutdown_resources()
            raise
        _app.state.root_overlap_check = watch_host.root_overlap_check
        _app.state.library_watch_supervisor = watch_host.supervisor
        _app.state.background_runner = None
        if str(runtime.config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip():
            from music_app.services.gallery_membership_catch_up import (
                INVENTORY_REVISION_ANNOUNCEMENT,
                apply_inventory_revision_announcement,
            )
            from music_app.services import (
                library_scan_job, musicbrainz_corrections_postgres, ordered_cover_sources, problematic_index, worker_library)
            from music_app.services.library_watch_worker import web_watch_announcements
            from music_app.services.state import _CACHE_LOCK as state_cache_lock
            from music_app.worker import ROLES, build_runner

            # In-process mode hosts every lane here; worker mode records web's version and heartbeat (the worker
            # refuses jobs while the two run different code) and applies what the worker announces.
            announcements = {} if web_hosts_background else {
                INVENTORY_REVISION_ANNOUNCEMENT: apply_inventory_revision_announcement(
                    runtime.library_state, runtime.config),
                **problematic_index.web_announcements(runtime.config),
                **musicbrainz_corrections_postgres.web_announcements(runtime.config),
                **library_scan_job.web_announcements(runtime.library_state, runtime.config, state_cache_lock,
                                                     runtime.logger),
                **web_watch_announcements(after_targeted_reconciliation_commit, watch_host.invalidate_cover_paths,
                                          runtime.library_state),
                **ordered_cover_sources.web_announcements(runtime.library_state),
                **worker_library.web_announcements(runtime.library_state, state_cache_lock),
            }
            try:
                runner = build_runner(runtime.config, mode="inprocess" if web_hosts_background else "web",
                                      roles=ROLES if web_hosts_background else (), logger=runtime.logger,
                                      announcements=announcements,
                                      status_check=None if web_hosts_background else library_scan_job.scan_status_check(
                                          runtime.library_state, state_cache_lock, runtime.logger))
                await run_in_threadpool(runner.start)
                _app.state.background_runner = runner
            except Exception:
                runtime.logger.exception("The background runner could not start; background jobs wait for it.")
        _startup_timing(runtime.logger, "ready")
        if web_hosts_background:
            watch_host.catch_up_persisted_problems()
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
