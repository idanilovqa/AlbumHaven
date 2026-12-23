"""Every background job kind and hosted service.

A family moves out of the web process by registering here (slices 2-5 of the design) and by its web-side
starter checking `music_app.worker.web_runs_background(config)`. Registrations live in `register` (not at
import), so the bounded-interaction discovery sees each `JobKind(...)` inside a function.

Not moved yet: MusicBrainz enrichment keeps running in web, because its rate limit and cooldown are
per-process (`musicbrainz_http`) and web lookups share them; it moves once that throttle lives in Postgres.
"""

from __future__ import annotations

from music_app.services.folder_file_counts import BACKFILL_JOB_KIND as FOLDER_COUNT_JOB_KIND
from music_app.services.folder_file_counts import run_backfill_job as run_folder_count_backfill_job
from music_app.services.gallery_membership_catch_up import CATCH_UP_JOB_KIND, run_catch_up_job
from music_app.services import album_separation_drain, one_time_grouping_passes, series_tree_projection
from music_app.services.lastfm_retry import CHECK_JOB_KIND as LASTFM_CHECK_JOB_KIND
from music_app.services.lastfm_retry import SUBMIT_JOB_KIND as LASTFM_SUBMIT_JOB_KIND
from music_app.services.lastfm_retry import run_check_job as run_lastfm_check_job
from music_app.services.lastfm_retry import run_submission_job as run_lastfm_submission_job
from music_app.services.library_scan_job import SCAN_JOB_KIND, run_scan_job
from music_app.services.problematic_index import MAINTENANCE_JOB_KIND, run_maintenance_job
from music_app.worker.runner import HostedService, JobKind, Registry


def _cover_provider_cache_pruner(runner):
    from music_app.services.cover_provider_cache import CoverProviderCachePruner

    return CoverProviderCachePruner(runner.config, logger=runner.logger)


def _loose_track_store_owner(runner):
    from music_app.services.loose_track_store import LooseTrackStoreOwner

    return LooseTrackStoreOwner(runner.config, logger=runner.logger)


def _library_watch(runner):
    from music_app.services.library_watch_worker import build_worker_library_watch

    return build_worker_library_watch(runner)


def _lastfm_retry_worker(runner):
    from music_app.services.lastfm_retry import LastfmRetryService

    return LastfmRetryService(runner)


def _welcome_mail_worker(runner):
    from music_app.services.auth_welcome_worker import build_welcome_retry_worker

    return build_welcome_retry_worker(runner.config)


def register(registry: Registry) -> None:
    """Adds every job kind and hosted service to `registry`."""
    # Slice 2: owners that only touch Postgres, so a separate process changes nothing they share.
    registry.add_service(HostedService("cover-provider-cache-prune", "maintenance", _cover_provider_cache_pruner))
    registry.add_service(HostedService("loose-track-store", "projections", _loose_track_store_owner))
    registry.add_service(HostedService("welcome-mail", "integrations", _welcome_mail_worker, on_loop=True))
    # Last.fm: the retry worker that sends waiting scrobbles on its own, and the passes web asks for (Submit, a
    # reconnection, a listen left unsent), each queued with one attempt: a failed Submit is shown, not retried.
    registry.add_service(HostedService("lastfm-retry", "integrations", _lastfm_retry_worker))
    registry.add_kind(JobKind(LASTFM_SUBMIT_JOB_KIND, "integrations", run_lastfm_submission_job))
    registry.add_kind(JobKind(LASTFM_CHECK_JOB_KIND, "integrations", run_lastfm_check_job))
    # The gallery membership catch-up after a restore (0344), batch by batch from its cursor row.
    registry.add_kind(JobKind(CATCH_UP_JOB_KIND, "projections", run_catch_up_job))
    # The Problematic Files pass: the backfill when no ready index exists, then every marked album.
    registry.add_kind(JobKind(MAINTENANCE_JOB_KIND, "projections", run_maintenance_job))
    # The Series tree pass (0398): its one-time backfill, then every marked album.
    registry.add_kind(JobKind(series_tree_projection.JOB_KIND, "projections",
                              series_tree_projection.run_maintenance_job))
    # Album separation (0464): the albums its triggers queued, batch by batch.
    registry.add_kind(JobKind(album_separation_drain.JOB_KIND, "projections", album_separation_drain.run_drain_job))
    # The one-time grouping passes (0464): regroup, carry, copy labels, once per library, batch by batch.
    registry.add_kind(JobKind(one_time_grouping_passes.JOB_KIND, "projections", one_time_grouping_passes.run_job))
    # The one-time folder file count walk (0362): it lists the library's folders, so it runs on the scan lane.
    registry.add_kind(JobKind(FOLDER_COUNT_JOB_KIND, "scan", run_folder_count_backfill_job))
    # Slice 4: library scans; the worker's own library state holds the file cache. A scan whose worker died runs
    # again when its lease expires (a scan is safe to repeat).
    registry.add_kind(JobKind(SCAN_JOB_KIND, "scan", run_scan_job))
    # Slice 5: the library watcher, one per library (a session advisory lock); web keeps the reconciles its
    # requests wait on.
    registry.add_service(HostedService("library-watch", "watch", _library_watch))
