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
from music_app.services.lastfm_catalogue_refresh import REFRESH_JOB_KIND as LASTFM_PAGE_JOB_KIND
from music_app.services.lastfm_catalogue_refresh import SCHEDULE_JOB_KIND as LASTFM_SCHEDULE_JOB_KIND
from music_app.services.lastfm_catalogue_refresh import run_refresh_page_job as run_lastfm_page_job
from music_app.services.lastfm_catalogue_refresh import run_schedule_job as run_lastfm_schedule_job
from music_app.services.lastfm_fingerprints import FINGERPRINT_JOB_KIND as LASTFM_FINGERPRINT_JOB_KIND
from music_app.services.lastfm_fingerprints import run_fingerprint_job as run_lastfm_fingerprint_job
from music_app.services.lastfm_history_import import IMPORT_JOB_KIND as LASTFM_IMPORT_JOB_KIND
from music_app.services.lastfm_history_import import LENGTHS_JOB_KIND as LASTFM_LENGTHS_JOB_KIND
from music_app.services.lastfm_history_import import run_import_job as run_lastfm_import_job
from music_app.services.lastfm_history_import import run_lengths_job as run_lastfm_lengths_job
from music_app.services.lastfm_history_import import run_match_job as run_lastfm_match_job
from music_app.services.lastfm_love_sync import LOVE_SEND_JOB_KIND as LASTFM_LOVE_SEND_JOB_KIND
from music_app.services.lastfm_love_sync import run_love_send_job as run_lastfm_love_send_job
from music_app.services.lastfm_matches import MATCH_JOB_KIND as LASTFM_MATCH_JOB_KIND
from music_app.services.lastfm_catalogue_refresh import SONG_JOB_KIND as LASTFM_SONG_JOB_KIND
from music_app.services.lastfm_song_lookup import run_song_lookup_job as run_lastfm_song_lookup_job
from music_app.services.lastfm_retry import CHECK_JOB_KIND as LASTFM_CHECK_JOB_KIND
from music_app.services.lastfm_retry import SUBMIT_JOB_KIND as LASTFM_SUBMIT_JOB_KIND
from music_app.services.lastfm_retry import run_check_job as run_lastfm_check_job
from music_app.services.lastfm_retry import run_submission_job as run_lastfm_submission_job
from music_app.services.library_scan_job import SCAN_JOB_KIND, run_scan_job
from music_app.services.library_watch_worker import WATCH_RECOVER_JOB_KIND, watching_here
from music_app.services.library_watch_worker import run_recover_job as run_watch_recover_job
from music_app.services.musicbrainz_artist_sync import WAKE_JOB_KIND as ARTIST_SYNC_WAKE_JOB_KIND
from music_app.services.musicbrainz_artist_sync import hosted_artist_sync
from music_app.services.musicbrainz_artist_sync import run_wake_job as run_artist_sync_wake_job
from music_app.services.ordered_cover_sources import hosted_identity_owner
from music_app.services.problematic_index import MAINTENANCE_JOB_KIND, run_maintenance_job
from music_app.services.worker_library import CANCEL_JOB_KIND as COVER_CANCEL_JOB_KIND
from music_app.services.worker_library import REFRESH_JOB_KIND as COVER_REFRESH_JOB_KIND
from music_app.services.worker_library import WATCHER_JOB_KIND as COVER_WATCHER_JOB_KIND
from music_app.services.worker_library import run_cancel_job as run_cover_cancel_job
from music_app.services.worker_library import run_refresh_job as run_cover_refresh_job
from music_app.services.worker_library import run_watcher_job as run_cover_watcher_job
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


def _lastfm_catalogue_schedule(runner):
    from music_app.services.lastfm_catalogue_refresh import CatalogueScheduleStarter, catalogue_refresh_enabled

    return CatalogueScheduleStarter(runner.config) if catalogue_refresh_enabled(runner.config) else None


def _lastfm_fingerprints(runner):
    from music_app.services.lastfm_fingerprints import FingerprintStarter

    return FingerprintStarter(runner.config)


def _welcome_mail_worker(runner):
    from music_app.services.auth_welcome_worker import build_welcome_retry_worker

    return build_welcome_retry_worker(runner.config)


def _musicbrainz_attention_backfill(runner):
    from music_app.services.musicbrainz_artist_attention_backfill import MusicBrainzArtistAttentionBackfill

    return MusicBrainzArtistAttentionBackfill(runner.config, logger=runner.logger)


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
    # The import of an account's Last.fm history and loved songs: page by page from its state row, so a stopped or
    # failed run continues; each finished run queues the next one half an hour later.
    registry.add_kind(JobKind(LASTFM_IMPORT_JOB_KIND, "integrations", run_lastfm_import_job))
    # A song chosen by hand for a Last.fm name: only its artist's plays are matched again.
    registry.add_kind(JobKind(LASTFM_MATCH_JOB_KIND, "integrations", run_lastfm_match_job))
    # The Last.fm catalogue: the schedule that decides which artist pages are due (it queues its own next run), and
    # the read of one page with its similar artists' totals, and the lookup of songs no page lists. Off without a
    # Last.fm key. On a lane of its own: it always has work, and neither waits for other owners nor holds them up.
    registry.add_service(HostedService("lastfm-catalogue", "lastfm", _lastfm_catalogue_schedule))
    registry.add_kind(JobKind(LASTFM_SCHEDULE_JOB_KIND, "lastfm", run_lastfm_schedule_job))
    registry.add_kind(JobKind(LASTFM_PAGE_JOB_KIND, "lastfm", run_lastfm_page_job))
    registry.add_kind(JobKind(LASTFM_SONG_JOB_KIND, "lastfm", run_lastfm_song_lookup_job))
    registry.add_kind(JobKind(LASTFM_LENGTHS_JOB_KIND, "lastfm", run_lastfm_lengths_job))
    # The sound of songs whose title repeats under one artist, so copies of one recording are told from other takes:
    # a few files at a time, after everything else on its lane, in the worker process only.
    registry.add_service(HostedService("lastfm-fingerprints", "maintenance", _lastfm_fingerprints))
    registry.add_kind(JobKind(LASTFM_FINGERPRINT_JOB_KIND, "maintenance", run_lastfm_fingerprint_job))
    # Love turned on or off for a song, sent to Last.fm: the waiting rows of one account, the last state of each.
    registry.add_kind(JobKind(LASTFM_LOVE_SEND_JOB_KIND, "integrations", run_lastfm_love_send_job))
    # The gallery membership catch-up after a restore (0344), batch by batch from its cursor row.
    registry.add_kind(JobKind(CATCH_UP_JOB_KIND, "projections", run_catch_up_job))
    # The Problematic Files pass: the backfill when no ready index exists, then every marked album.
    registry.add_kind(JobKind(MAINTENANCE_JOB_KIND, "projections", run_maintenance_job))
    # The one-time folder file count walk (0362): it lists the library's folders, so it runs on the scan lane.
    registry.add_kind(JobKind(FOLDER_COUNT_JOB_KIND, "scan", run_folder_count_backfill_job))
    # Slice 4: library scans; the worker's own library state holds the file cache. A scan whose worker died runs
    # again when its lease expires (a scan is safe to repeat).
    registry.add_kind(JobKind(SCAN_JOB_KIND, "scan", run_scan_job))
    # Slice 4 part 2. The MusicBrainz artist lists (0369): the one-time attention count, and the owner's sync,
    # which only queues enrichment rows (the lookups themselves stay in web, see above). Web wakes the sync.
    registry.add_service(HostedService("musicbrainz-attention-backfill", "maintenance", _musicbrainz_attention_backfill))
    registry.add_service(HostedService("musicbrainz-artist-sync", "integrations", hosted_artist_sync))
    registry.add_kind(JobKind(ARTIST_SYNC_WAKE_JOB_KIND, "integrations", run_artist_sync_wake_job, max_attempts=1))
    # Saved cover selections' source identities (0381): it stats cover files, so it runs with the cover work.
    registry.add_service(HostedService("cover-source-identity", "covers", hosted_identity_owner))
    # Cover runs: each job starts or stops a run on the worker's library state, where the scan's own lookup runs
    # too. A request is shown to the user at once, so none is retried behind their back.
    registry.add_kind(JobKind(COVER_REFRESH_JOB_KIND, "covers", run_cover_refresh_job, max_attempts=1))
    registry.add_kind(JobKind(COVER_WATCHER_JOB_KIND, "covers", run_cover_watcher_job))
    registry.add_kind(JobKind(COVER_CANCEL_JOB_KIND, "covers", run_cover_cancel_job, max_attempts=1))
    # Slice 5: the library watcher, one per library (a session advisory lock); web keeps the reconciles its
    # requests wait on.
    registry.add_service(HostedService("library-watch", "watch", _library_watch))
    # The watcher's recovery after a full rescan: the scan queues it, and only the worker that watches claims it.
    registry.add_kind(JobKind(WATCH_RECOVER_JOB_KIND, "watch", run_watch_recover_job, claimable=watching_here))
