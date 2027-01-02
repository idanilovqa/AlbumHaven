from __future__ import annotations

from music_app.services import foreground_requests
from music_app.services.log_history import resolve_media_host_history_scope

import os
from contextlib import nullcontext
from dataclasses import dataclass, field
import threading
import time
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from datetime import datetime
from os.path import normcase
from pathlib import Path

from music_app.services.app_logging import log_app_event
from music_app.services.library_root_overlaps import load_root_overlaps, without_held_roots
from music_app.services.cover_refresh_execution import run_cover_jobs
from music_app.services.folder_file_counts import record_scan as record_scan_folder_counts
from music_app.services.cover_refresh_jobs import (
    log_cover_refresh_completion,
    select_background_cover_refresh_jobs,
    select_manual_track_cover_refresh_jobs,
)
from music_app.services.cover_refresh_runtime import (
    PreparedCoverRefresh,
    cancel_cover_refresh,
    record_cover_change,
    refresh_cover_artwork_for_track_paths_request,
    refresh_cover_artwork_request,
    refresh_unsuccessful_cover_artwork_request,
    start_background_cover_refresh_request,
    start_manual_cover_refresh_request,
)
from music_app.services.cover_refresh_planning import build_cover_refresh_jobs
from music_app.services.cover_refresh_policy import automatic_cover_repair_minimum_edge
from music_app.services.cover_state import drop_in_memory_cover_payloads
from music_app.services.exception_overrides import load_exception_overrides
from music_app.services.library_album_index import (
    LibraryAlbumIndex, library_album_index, merge_file_cache_entries, publish_library_albums,
)
from music_app.services.library_hydration import hydrate_library_state_from_disk
from music_app.services.library_indexing import ScanCancelled, scan_library_file_cache
from music_app.services.worker_library import COVERS_RUN_IN_WORKER_KEY
from music_app.services.library_scan_job import (
    ROOT_CHANGE_SCAN_MODE, SCAN_OPTION_FIELDS, SCAN_RUNS_IN_WORKER_KEY, scan_starting_fields,
)
from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
from music_app.services import ignored_repair_intents, problematic_index
from music_app.services.gallery_projection_postgres import GalleryPublicationConflict, queue_journaled_relation_drain
from music_app.services.library_browse_postgres import (
    invalidate_postgres_utility_projection_cache,
    refresh_postgres_utility_projections_after_edit,
)
from music_app.services.problematic_albums import (
    invalidate_problematic_albums_payload_cache,
)
from music_app.services.utility_rules import invalidate_utility_rules_payload_cache
from music_app.services.ignored_repairs import migrate_legacy_album_exclusions
from music_app.services.startup_bootstrap import library_browse_postgres_is_effective
from music_app.services.cache import reconcile_scan_cue_candidates, save_cache_to_disk_for_config
from music_app.services.publication_cancellation import PublicationCancellation
from music_app.services.library_roots import get_library_roots, iter_library_root_paths, library_root_cache_identity
from music_app.services.local_mbid_assertions import (
    queue_post_scan_artist_mbid_assertion_follow_up,
    run_post_scan_artist_mbid_assertion_follow_up,
)
from music_app.services.relation_state import (
    empty_relation_views,
    ensure_relation_views,
    refresh_relation_views_in_state,
)
from music_app.services.cover_provider_cache import _BULK_NEGATIVE_CACHE_TTL_SECONDS
from music_app.services.runtime_shutdown import create_daemon_executor, runtime_shutdown_requested
from music_app.services.scan_state import QUEUED_ROOT_CHANGE_KEY, refresh_library_state
from music_app.services.scan_cache_persistence import select_scan_cache_adapter
from music_app.services.relation_projection_postgres import (
    RELATION_PROJECTION_BUILDER_VERSION,
    _raise_if_projection_cancelled,
    RelationReconciliationRequired,
    ensure_relation_projection_ready,
)

_CACHE_LOCK = threading.Lock()
# How long a cover commit, holding its database and folder locks, may wait for the runtime lock.
COVER_COMMIT_RUNTIME_LOCK_WAIT_SECONDS = 20.0
_SCAN_EXECUTOR = create_daemon_executor(max_workers=1, thread_name_prefix="albumhaven-scan")
_HYDRATE_EXECUTOR = create_daemon_executor(max_workers=1, thread_name_prefix="albumhaven-hydrate")
_HYDRATION_REQUEST_LOCK = threading.Lock()
# Readers poll status every few seconds; a failed hydration waits this long
# before the next reader may queue another database attempt.
_HYDRATION_RETRY_SECONDS = 5.0
_COVER_EXECUTOR = create_daemon_executor(max_workers=1, thread_name_prefix="albumhaven-cover")
_MBID_ASSERTION_EXECUTOR = create_daemon_executor(max_workers=1, thread_name_prefix="albumhaven-mbid")
_RELATION_REBUILD_LOCK = threading.Lock()
_RELATION_REBUILD_PENDING = False
_RELATION_REBUILD_REQUEST_GENERATION = 0
# Albums searched at once; provider pacing (cover_provider_http) keeps the total within limits.
_BULK_COVER_JOB_WORKERS = 3
_WATCHER_COVER_REFRESH_MAX_ATTEMPTS = 3
# Albums per page of a scan's cover lookup: one read of their rows, then each album is planned from its own files.
_SCAN_COVER_LOOKUP_PAGE_ALBUMS = 25
# A scan's cover lookup that has run out of albums checks this often for the albums its scan adds, its close, a cancel
# or a newer scan.
_SCAN_COVER_LOOKUP_WAIT_SECONDS = 1.0
_STARTUP_METADATA_REPAIR_ENV = "ALBUM_HAVEN_STARTUP_METADATA_REPAIR"
# An album that is still being copied in publishes a new inventory revision per
# file. Wait for the library to settle instead of spending provider attempts.
_WATCHER_COVER_REFRESH_SETTLE_SECONDS = 3.0
_WATCHER_COVER_REFRESH_MAX_SETTLE_RETRIES = 60


class _WatcherCoverRefreshStale(RuntimeError):
    """The watcher's album projection changed while its covers were refreshed."""


class _WatcherCoverRefreshAfterScan(_WatcherCoverRefreshStale):
    """A scan is running: the queued albums wait for it, then get their own lookup (case 65)."""


def _schedule_watcher_cover_refresh_retry(delay_seconds: float, callback: Callable[[], None]) -> None:
    timer = threading.Timer(delay_seconds, callback)
    timer.daemon = True
    timer.start()
_SCAN_FILE_ERROR_HISTORY_LIMIT = 50


class RuntimeStateBusy(TimeoutError):
    """The runtime state lock stayed held longer than a request may wait."""


@contextmanager
def _runtime_state_lock(timeout_seconds: float | None):
    """Hold `_CACHE_LOCK`; a bounded caller fails readably instead of waiting forever."""
    if timeout_seconds is None:
        with _CACHE_LOCK:
            yield
        return
    if not _CACHE_LOCK.acquire(timeout=timeout_seconds):
        raise RuntimeStateBusy("The library is busy. Retry the same request.")
    try:
        yield
    finally:
        _CACHE_LOCK.release()


def run_runtime_state_mutation_for_state(
    mutation_action: Callable[[], object],
) -> object:
    """Serialize a live-state mutation without changing scan generations."""
    with _CACHE_LOCK:
        return mutation_action()


def invalidate_targeted_library_projections(
    library_state: dict[str, object],
    config: dict[str, object],
    *,
    revision: int,
    affected_album_keys: tuple[str, ...],
    track_paths: tuple[str, ...] = (),
    lock_timeout_seconds: float | None = None,
) -> None:
    """Invalidate only live projections affected by a committed watcher event.

    With the event's complete track paths, the Problematic Files list is
    patched for those files' albums instead of rebuilt for the whole library."""
    _mark_targeted_albums(
        library_state,
        revision=revision,
        affected_album_keys=affected_album_keys,
        lock_timeout_seconds=lock_timeout_seconds,
    )
    if str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip():
        # The mutation published its own albums, or journaled them when it could not: the journal's keyed
        # drain owns the rest. A request or watcher event never queues the whole-library gallery refresh.
        queue_journaled_relation_drain(config)
    if track_paths:
        invalidate_problematic_albums_payload_cache(library_state, include_postgres=False)
        invalidate_utility_rules_payload_cache(library_state, include_postgres=False)
        refresh_postgres_utility_projections_after_edit(config, track_paths=track_paths)
    else:
        invalidate_problematic_albums_payload_cache(library_state)
        invalidate_utility_rules_payload_cache(library_state)
        invalidate_postgres_utility_projection_cache(
            database_url=config.get("ALBUM_HAVEN_APP_DATABASE_URL"),
            kinds=("rules", "loose-tracks"),
        )
    if config.get("ALBUM_HAVEN_APP_DATABASE_URL") and library_browse_postgres_is_effective(config):
        # As after a scan: rebuild the dropped projections in the background
        # (when prewarm is enabled) so the next Problematic Files open is warm.
        PostgresLibraryBrowseRepository(config).queue_settings_projection_prewarm()


def invalidate_targeted_cover_projections(
    library_state: dict[str, object],
    *,
    revision: int,
    affected_album_keys: tuple[str, ...],
) -> None:
    """Invalidate what a cover-only commit changed. Gallery membership, aliases
    and duplicates don't read covers, and the commit itself noted the albums in
    the Postgres projections that do."""
    _mark_targeted_albums(library_state, revision=revision, affected_album_keys=affected_album_keys)
    drop_in_memory_cover_payloads(library_state)


def _announce_missing_marks(library_state: dict[str, object], config: dict[str, object]):
    """A scan's deferred missing marks change the inventory after the scan has finished: once they are done, the
    live library takes their revision as it does a committed watcher event's, so open pages refresh."""
    return lambda revision, marks: invalidate_targeted_library_projections(
        library_state, config, revision=revision, affected_album_keys=marks.album_keys,
        track_paths=marks.track_paths,
    )


def announce_gallery_catch_up_batch(library_state: dict[str, object], config: dict[str, object]):
    """A committed gallery catch-up batch (0344): the live library takes its revision, so the open gallery
    refreshes to the batch's albums through its usual stale-revision refresh, without a reload."""
    def announce(revision: int, album_keys: tuple[str, ...]) -> None:
        _mark_targeted_albums(library_state, revision=revision, affected_album_keys=album_keys)

    return announce


def _mark_targeted_albums(
    library_state: dict[str, object],
    *,
    revision: int,
    affected_album_keys: tuple[str, ...],
    lock_timeout_seconds: float | None = None,
) -> None:
    with _runtime_state_lock(lock_timeout_seconds):
        browse_cache = library_state.get("_view_payload_root_browse_cache")
        if isinstance(browse_cache, dict):
            browse_cache.clear()
        library_state["inventory_mutation_revision"] = max(
            0, int(revision or 0),
            int(library_state.get("inventory_mutation_revision") or 0),
        )
        library_state["targeted_inventory_album_keys"] = tuple(affected_album_keys)


def queue_watcher_cover_refresh_for_track_paths_for_state(
    library_state: dict[str, object],
    config: dict[str, object],
    logger: object,
    track_paths: set[str],
    *,
    affected_album_keys: tuple[str, ...] = (),
) -> None:
    normalized_paths = {str(path) for path in track_paths if str(path)}
    if not normalized_paths:
        return
    worker_covers = library_state.get(COVERS_RUN_IN_WORKER_KEY)
    if worker_covers is not None:  # worker mode: the lookup runs on the worker's library state
        worker_covers.watcher(normalized_paths, affected_album_keys)
        return

    with _CACHE_LOCK:
        pending = library_state.setdefault(
            "_watcher_cover_refresh_pending_track_paths",
            set(),
        )
        pending.update(normalized_paths)
        attempts_by_path = library_state.setdefault(
            "_watcher_cover_refresh_attempts_by_track_path",
            {},
        )
        enqueue_token = int(
            library_state.get("_watcher_cover_refresh_enqueue_token") or 0
        ) + 1
        library_state["_watcher_cover_refresh_enqueue_token"] = enqueue_token
        tokens_by_path = library_state.setdefault(
            "_watcher_cover_refresh_token_by_track_path",
            {},
        )
        for path in normalized_paths:
            attempts_by_path[path] = 0
            tokens_by_path[path] = enqueue_token
        normalized_album_keys = {
            str(key) for key in affected_album_keys if str(key)
        }
        album_keys_by_path = library_state.setdefault(
            "_watcher_cover_refresh_album_keys_by_track_path",
            {},
        )
        for path in normalized_paths:
            if normalized_album_keys:
                album_keys_by_path[path] = set(normalized_album_keys)
            else:
                album_keys_by_path.pop(path, None)
        if library_state.get("_watcher_cover_refresh_scheduled"):
            return
        library_state["_watcher_cover_refresh_attempts"] = 0

    _submit_watcher_cover_refresh(library_state, config, logger)


@dataclass
class _ScanCoverLookup:
    """The one cover lookup a scan runs (owner, 2026-12-04): it starts with the scan, takes the albums the scan adds
    without waiting for the next scan, and ends once the scan has closed it. Each album is planned once per scan."""

    scan_generation: int
    # A user-started rescan also searches poor art and asks the providers again (owner, 2026-11-29).
    user_requested: bool
    # The tracks of the albums planned so far: an album is matched by its files, whatever key a read gives it.
    planned: set[str] = field(default_factory=set)
    queued: dict[str, set[str]] = field(default_factory=dict)
    closed: bool = False
    # The cover run's generation while the lookup, out of albums, waits for its scan without showing as cover work.
    parked: int | None = None
    # A cover run has taken this lookup up; until then it waits for the cover run that held the slot as the scan began.
    started: bool = False


_SCAN_COVER_LOOKUP_KEY = "_scan_cover_lookup"
# The running scan's publication while it can still be cancelled (PublicationCancellation).
_SCAN_PUBLICATION_KEY = "_scan_publication"
_SCAN_COVER_LOOKUP_CHANGED = threading.Condition(_CACHE_LOCK)


def _start_scan_cover_lookup(
    library_state: dict[str, object],
    config: dict[str, object],
    logger: object,
    scan_generation: int | None,
) -> None:
    """Every scan starts its cover lookup with it (main's rule), as the background cover run."""
    with _CACHE_LOCK:
        library_state[_SCAN_COVER_LOOKUP_KEY] = _ScanCoverLookup(
            int(library_state.get("scan_generation") or 0) if scan_generation is None else scan_generation,
            bool(library_state.pop("user_requested_cover_retry", False)),
        )
    _submit_scan_cover_lookup(library_state, config, logger, scan_generation)


def _submit_scan_cover_lookup(
    library_state: dict[str, object],
    config: dict[str, object],
    logger: object,
    scan_generation: int | None = None,
) -> None:
    start_background_cover_refresh_request(
        get_state=lambda: library_state,
        scan_generation=scan_generation,
        cache_lock=_CACHE_LOCK,
        submit_cover_job=_COVER_EXECUTOR.submit,
        refresh_cover_artwork=lambda: _run_scan_cover_lookup(library_state, config, logger),
    )


def _start_waiting_scan_cover_lookup(library_state: dict[str, object], config: dict[str, object], logger: object) -> None:
    """A scan that began while Utilities > Fetch covers held the cover run only asked for its lookup, and that run
    never takes the request up: as it ends, the lookup of the current scan runs, so the scan's albums (and the poor
    art of a user-started rescan) are still searched, once."""
    with _CACHE_LOCK:
        lookup = library_state.get(_SCAN_COVER_LOOKUP_KEY)
        if not isinstance(lookup, _ScanCoverLookup) or lookup.started or lookup.scan_generation != int(
            library_state.get("scan_generation") or 0
        ):
            return
    _submit_scan_cover_lookup(library_state, config, logger)


def close_scan_cover_lookup(library_state: dict[str, object], added_albums: list[object] = ()) -> None:
    """The scan has ended (completed, failed or cancelled): the albums it added join the lookup it started with, which
    takes no more and finishes. One the watcher already queued gets the watcher's lookup instead, so it is searched
    once. A lookup waiting for its scan shows as the cover run again from here, without a gap."""
    with _CACHE_LOCK:
        lookup = library_state.get(_SCAN_COVER_LOOKUP_KEY)
        if not isinstance(lookup, _ScanCoverLookup) or lookup.closed:
            return
        # The tracks the watcher queued for its own lookup, waiting or in flight.
        watcher_queued = set(library_state.get("_watcher_cover_refresh_token_by_track_path") or ())
        for album in added_albums:
            paths = {str(track.path) for track in getattr(album, "tracks", None) or []}
            if paths and paths.isdisjoint(watcher_queued):
                lookup.queued.setdefault(str(album.key), paths)
        lookup.closed = True
        if lookup.parked is not None and int(library_state.get("cover_generation") or 0) == lookup.parked and int(
            library_state.get("scan_generation") or 0
        ) == lookup.scan_generation:
            library_state["covers_in_progress"] = True
        _SCAN_COVER_LOOKUP_CHANGED.notify_all()


def _submit_watcher_cover_refresh(
    library_state: dict[str, object],
    config: dict[str, object],
    logger: object,
) -> None:
    if runtime_shutdown_requested():
        # The cover executor takes no work once the app stops: no attempt is spent on a submit that must fail.
        logger.info("Watcher cover refresh not queued: the app is stopping.")
        return
    while True:
        with _CACHE_LOCK:
            pending = library_state.get("_watcher_cover_refresh_pending_track_paths")
            if not pending or library_state.get("_watcher_cover_refresh_scheduled"):
                return
            attempts_by_path = library_state.setdefault(
                "_watcher_cover_refresh_attempts_by_track_path",
                {},
            )
            if not any(
                int(attempts_by_path.get(path) or 0)
                < _WATCHER_COVER_REFRESH_MAX_ATTEMPTS
                for path in pending
            ):
                return
            if int(library_state.get("_watcher_cover_refresh_attempts") or 0) >= _WATCHER_COVER_REFRESH_MAX_ATTEMPTS:
                return
            library_state["_watcher_cover_refresh_scheduled"] = True

        try:
            _COVER_EXECUTOR.submit(
                lambda: _drain_watcher_cover_refresh_queue(
                    library_state,
                    config,
                    logger,
                )
            )
            return
        except Exception:
            with _CACHE_LOCK:
                library_state["_watcher_cover_refresh_scheduled"] = False
                library_state["_watcher_cover_refresh_attempts"] = (
                    int(library_state.get("_watcher_cover_refresh_attempts") or 0) + 1
                )
            logger.exception("Unable to queue cover artwork refresh for watcher additions.")


def _targeted_cover_state(library_state: dict[str, object]) -> dict[str, object]:
    """The generations a targeted cover refresh must still match when it writes (read under _CACHE_LOCK)."""
    return {
        "scan_generation": int(library_state.get("scan_generation") or 0),
        "cover_generation": int(library_state.get("cover_generation") or 0),
        "inventory_mutation_revision": int(
            library_state.get("inventory_mutation_revision") or 0
        ),
        "separate_release_keys": set(
            library_state.get("separate_release_keys") or set()
        ),
    }


def _refresh_covers_for_track_paths(
    library_state: dict[str, object],
    config: dict[str, object],
    logger: object,
    targeted_state: dict[str, object],
    track_paths: set[str],
    affected_album_keys: tuple[str, ...],
) -> object:
    """Searches covers for the albums of [track_paths] only, reading just their rows. Raises
    _WatcherCoverRefreshStale when a scan, cover pass or inventory change overtakes it."""
    repository = PostgresLibraryBrowseRepository(config)
    targeted_state["albums"] = repository.build_album_payloads_by_track_paths(
        track_paths
    )
    album_track_paths = {
        str(track.get("path"))
        for album in targeted_state["albums"]
        if isinstance(album, Mapping)
        for track in album.get("tracks") or []
        if isinstance(track, Mapping) and str(track.get("path") or "")
    }
    targeted_state["file_cache"] = repository.build_track_file_entries_by_paths(
        track_paths | album_track_paths
    )

    def targeted_state_while_current() -> dict[str, object]:
        if (
            library_state.get("scan_in_progress")
            or int(library_state.get("scan_generation") or 0)
            != targeted_state["scan_generation"]
            or int(library_state.get("cover_generation") or 0)
            != targeted_state["cover_generation"]
            or int(library_state.get("inventory_mutation_revision") or 0)
            != targeted_state["inventory_mutation_revision"]
        ):
            return {
                "scan_in_progress": True,
                "scan_generation": -1,
                "cover_generation": -1,
            }
        return targeted_state

    def stale() -> _WatcherCoverRefreshStale:
        if library_state.get("scan_in_progress"):
            return _WatcherCoverRefreshAfterScan("Watcher cover refresh waits for the running scan.")
        return _WatcherCoverRefreshStale("Watcher cover refresh projection became stale.")

    if targeted_state_while_current() is not targeted_state:
        raise stale()

    result = refresh_cover_artwork_request(
        get_state=targeted_state_while_current,
        cache_lock=_CACHE_LOCK,
        config=config,
        logger=logger,
        log_app_event=log_app_event,
        select_background_cover_refresh_jobs=lambda **kwargs: (
            select_background_cover_refresh_jobs(**kwargs)
        ),
        build_cover_jobs=build_cover_refresh_jobs,
        run_cover_jobs=lambda **kwargs: run_cover_jobs(
            **kwargs,
            expected_inventory_mutation_revision=int(
                targeted_state["inventory_mutation_revision"]
            ),
        ),
        log_cover_refresh_completion=log_cover_refresh_completion,
        bulk_negative_cache_ttl_seconds=config.get(
            "BULK_COVER_NEGATIVE_CACHE_TTL_SECONDS", _BULK_NEGATIVE_CACHE_TTL_SECONDS,
        ),
        job_workers=config.get(
            "BULK_COVER_JOB_WORKERS",
            _BULK_COVER_JOB_WORKERS,
        ),
    )
    if targeted_state_while_current() is not targeted_state:
        raise stale()
    with _CACHE_LOCK:
        revision = int(library_state.get("inventory_mutation_revision") or 0)
    if (
        isinstance(result, Mapping)
        and result.get("changed")
        and affected_album_keys
    ):
        invalidate_targeted_cover_projections(
            library_state,
            revision=revision,
            affected_album_keys=affected_album_keys,
        )
    return result


@foreground_requests.giving_the_interpreter_up()
def _run_scan_cover_lookup(library_state: dict[str, object], config: dict[str, object], logger: object) -> None:
    """A scan's cover lookup, run as the background cover run its scan started (shown, cancellable and stopped by a
    newer scan like one). It searches the albums of the 0311 index whose art is missing, or also poor on a
    user-started rescan, a page at a time; waits for its scan to end; then searches the albums the scan added and
    the index again for the albums the scan changed. Each page reads only its own albums' rows, never
    the whole library, and an album is planned once per scan, whichever way it came."""
    with _CACHE_LOCK:
        # This run serves the scan that is current now; only a later scan's start asks for another.
        library_state["background_cover_refresh_requested"] = False
        scan_generation = int(library_state.get("scan_generation") or 0)
        cover_generation = int(library_state.get("cover_generation") or 0)
        lookup = library_state.get(_SCAN_COVER_LOOKUP_KEY)
        if not isinstance(lookup, _ScanCoverLookup) or lookup.scan_generation != scan_generation:
            lookup = _ScanCoverLookup(scan_generation, user_requested=False, closed=True)
        lookup.started = True
        reread_when_closed = not lookup.closed
        library_state["covers_execution_started_monotonic"] = time.monotonic()
        library_state["covers_run_mode"] = "background"
    repository = PostgresLibraryBrowseRepository(config)

    def current() -> bool:
        return int(library_state.get("scan_generation") or 0) == scan_generation and int(
            library_state.get("cover_generation") or 0
        ) == cover_generation

    def search(albums: list[tuple[str, set[str]]]) -> None:
        with _CACHE_LOCK:
            watcher_queued = set(library_state.get("_watcher_cover_refresh_token_by_track_path") or ())
            albums = [
                (key, paths) for key, paths in albums
                if paths and paths.isdisjoint(lookup.planned) and paths.isdisjoint(watcher_queued)
            ]
            lookup.planned.update(*(paths for _key, paths in albums))
        if albums and current():
            try:
                _refresh_scan_cover_page(
                    library_state, config, logger, repository, albums,
                    scan_generation=scan_generation, cover_generation=cover_generation, current=current,
                    user_requested=lookup.user_requested,
                )
            except Exception:
                logger.exception("Scan cover lookup failed for %d album(s).", len(albums))

    def search_index() -> None:
        minimum_edge = automatic_cover_repair_minimum_edge() if lookup.user_requested else 1
        after = (-1, 0)
        while current() and (page := repository.albums_with_poor_art_page(
            minimum_edge=minimum_edge, after=after, limit=_SCAN_COVER_LOOKUP_PAGE_ALBUMS,
        )):
            after = page[-1][0]
            search([(key, paths) for _position, key, paths in page])

    try:
        search_index()
        with _SCAN_COVER_LOOKUP_CHANGED:
            if current() and not lookup.closed:
                # Out of albums until its scan ends: the scan's own phases show meanwhile, not cover work.
                lookup.parked = cover_generation
                library_state["covers_in_progress"] = False
                library_state["covers_current_folder"] = ""
                while current() and not lookup.closed:
                    _SCAN_COVER_LOOKUP_CHANGED.wait(_SCAN_COVER_LOOKUP_WAIT_SECONDS)
                lookup.parked = None
            queued = list(lookup.queued.items())
            lookup.queued.clear()
        for start in range(0, len(queued), _SCAN_COVER_LOOKUP_PAGE_ALBUMS):
            search(queued[start:start + _SCAN_COVER_LOOKUP_PAGE_ALBUMS])
        if reread_when_closed:
            search_index()
    finally:
        with _CACHE_LOCK:
            if int(library_state.get("cover_generation") or 0) == cover_generation:
                library_state["covers_in_progress"] = False
                library_state["covers_current_folder"] = ""
                library_state["covers_finished_monotonic"] = time.monotonic()
                library_state["covers_outcome"] = "completed" if current() else "cancelled"


_UNSUCCESSFUL_COVER_CANDIDATE_PAGE_ALBUMS = 500


def selected_album_entries(config: dict[str, object], track_paths: set[str]) -> dict[str, dict[str, object]]:
    """The file entries of every track of the albums holding `track_paths`, read by those paths from Postgres."""
    repository = PostgresLibraryBrowseRepository(config)
    paths = {str(path) for path in track_paths if str(path)}
    paths.update(
        path
        for album in repository.build_album_payloads_by_track_paths(paths)
        for track in album.get("tracks") or ()
        if isinstance(track, dict) and (path := str(track.get("path") or "").strip())
    )
    return repository.build_track_file_entries_by_paths(paths) if paths else {}


def unsuccessful_cover_candidate_entries(config: dict[str, object]) -> dict[str, dict[str, object]]:
    """The file entries Fetch unsuccessful covers plans from (audit 2026-12-09, L15): the albums of the 0311 index
    whose art is missing or shorter than the repair edge, read a page at a time by key, never every file. The
    planner still decides each album from its own entries."""
    repository = PostgresLibraryBrowseRepository(config)
    paths = repository.poor_art_album_track_paths(
        minimum_edge=automatic_cover_repair_minimum_edge(), page_limit=_UNSUCCESSFUL_COVER_CANDIDATE_PAGE_ALBUMS,
    )
    return repository.build_track_file_entries_by_paths(paths) if paths else {}


def _refresh_scan_cover_page(
    library_state: dict[str, object],
    config: dict[str, object],
    logger: object,
    repository: PostgresLibraryBrowseRepository,
    albums: list[tuple[str, set[str]]],
    *,
    scan_generation: int,
    cover_generation: int,
    current: Callable[[], bool],
    user_requested: bool,
) -> None:
    """One page of a scan's cover lookup, as one cover refresh over these albums' rows alone. Each album is planned
    from its own files; the run's counts join the scan's cover run. Selections and writes check the rows read here
    (the guarded writer re-checks them in Postgres), so an album not loaded in memory is searched like any other.
    A user-started rescan asks the providers again rather than reuse an earlier answer (FTC-COVERS-019); albums
    with a recent "nothing found" are still left out when planned."""
    page_state: dict[str, object] = {
        "scan_generation": scan_generation,
        "cover_generation": cover_generation,
        "file_cache": repository.build_track_file_entries_by_paths(set().union(*(paths for _key, paths in albums))),
        "separate_release_keys": set(library_state.get("separate_release_keys") or ()),
    }

    def page_state_while_current() -> dict[str, object]:
        if not current():
            return {"scan_in_progress": True, "scan_generation": -1, "cover_generation": -1}
        # A running scan still holds back what a scan would overwrite, as in any cover run (main e129db026).
        page_state["scan_in_progress"] = bool(library_state.get("scan_in_progress"))
        return page_state

    def select_album_by_album(*, file_cache, user_owned_track_paths, **kwargs) -> list[dict[str, object]]:
        jobs: list[dict[str, object]] = []
        if not current():
            # Overtaken before planning (a run read from the stopped state must not search): once stale, never current.
            return jobs
        for _key, paths in albums:
            foreground_requests.pause()
            own = {path: file_cache[path] for path in sorted(paths) if path in file_cache}
            if own:
                owned = {
                    path for path, entry in own.items()
                    if str(entry.get("selected_cover_origin") or "").strip().casefold() == "user"
                }
                jobs += select_background_cover_refresh_jobs(
                    file_cache=own, user_owned_track_paths=owned | set(user_owned_track_paths), **kwargs,
                )
        with _CACHE_LOCK:
            if current():
                library_state["covers_total"] = int(library_state.get("covers_total") or 0) + len(jobs)
                if jobs:
                    library_state["covers_current_folder"] = str(jobs[0]["folder"])
        return jobs

    result = refresh_cover_artwork_request(
        get_state=page_state_while_current,
        cache_lock=_CACHE_LOCK,
        config=config,
        logger=logger,
        log_app_event=log_app_event,
        select_background_cover_refresh_jobs=select_album_by_album,
        build_cover_jobs=build_cover_refresh_jobs,
        run_cover_jobs=run_cover_jobs,
        log_cover_refresh_completion=log_cover_refresh_completion,
        bulk_negative_cache_ttl_seconds=0.0 if user_requested else float(
            config.get("BULK_COVER_NEGATIVE_CACHE_TTL_SECONDS", _BULK_NEGATIVE_CACHE_TTL_SECONDS)
        ),
        job_workers=config.get("BULK_COVER_JOB_WORKERS", _BULK_COVER_JOB_WORKERS),
        force_search=user_requested,
    )
    changed = isinstance(result, Mapping) and bool(result.get("changed"))
    with _CACHE_LOCK:
        if current() and isinstance(result, Mapping):
            completed = int(library_state.get("covers_completed") or 0) + int(result.get("processed") or 0)
            library_state["covers_completed"] = library_state["covers_processed"] = completed
            library_state["covers_downloaded"] = int(library_state.get("covers_downloaded") or 0) + int(
                result.get("downloaded") or 0
            )
            if changed:
                record_cover_change(library_state)
        revision = int(library_state.get("inventory_mutation_revision") or 0)
    if changed:
        invalidate_targeted_cover_projections(
            library_state, revision=revision, affected_album_keys=tuple(key for key, _paths in albums),
        )


def _drain_watcher_cover_refresh_queue(
    library_state: dict[str, object],
    config: dict[str, object],
    logger: object,
) -> None:
    while True:
        with _CACHE_LOCK:
            if library_state.get("scan_in_progress"):
                # The paths stay queued; the scan worker resubmits them when it ends.
                library_state["_watcher_cover_refresh_scheduled"] = False
                return
            pending = library_state.setdefault(
                "_watcher_cover_refresh_pending_track_paths",
                set(),
            )
            attempts_by_path = library_state.setdefault(
                "_watcher_cover_refresh_attempts_by_track_path",
                {},
            )
            track_paths = {
                path
                for path in pending
                if int(attempts_by_path.get(path) or 0)
                < _WATCHER_COVER_REFRESH_MAX_ATTEMPTS
            }
            pending.difference_update(track_paths)
            tokens_by_path = library_state.setdefault(
                "_watcher_cover_refresh_token_by_track_path",
                {},
            )
            batch_tokens_by_path = {
                path: tokens_by_path.get(path) for path in track_paths
            }
            album_keys_by_path = library_state.setdefault(
                "_watcher_cover_refresh_album_keys_by_track_path",
                {},
            )
            affected_album_keys = tuple(sorted(
                {
                    album_key
                    for path in track_paths
                    for album_key in album_keys_by_path.get(path, set())
                },
                key=str.casefold,
            ))
            if not track_paths:
                library_state["_watcher_cover_refresh_scheduled"] = False
                library_state["_watcher_cover_refresh_attempts"] = 0
                return
            targeted_state = _targeted_cover_state(library_state)

        try:
            result = _refresh_covers_for_track_paths(
                library_state, config, logger, targeted_state, track_paths, affected_album_keys,
            )
            if isinstance(result, Mapping) and int(result.get("failed") or 0) > 0:
                raise RuntimeError("Watcher cover refresh provider work failed.")
            with _CACHE_LOCK:
                library_state["_watcher_cover_refresh_attempts"] = 0
                library_state["_watcher_cover_refresh_settle_retries"] = 0
                attempts_by_path = library_state.setdefault(
                    "_watcher_cover_refresh_attempts_by_track_path",
                    {},
                )
                for path in track_paths:
                    if tokens_by_path.get(path) != batch_tokens_by_path.get(path):
                        continue
                    attempts_by_path.pop(path, None)
                    album_keys_by_path.pop(path, None)
                    tokens_by_path.pop(path, None)
        except Exception as exc:
            if isinstance(exc, _WatcherCoverRefreshAfterScan):
                with _CACHE_LOCK:
                    library_state.setdefault("_watcher_cover_refresh_pending_track_paths", set()).update(
                        path for path in track_paths
                        if tokens_by_path.get(path) == batch_tokens_by_path.get(path)
                    )
                    library_state["_watcher_cover_refresh_scheduled"] = False
                    scan_running = bool(library_state.get("scan_in_progress"))
                logger.info("Watcher cover refresh waits for the running scan.")
                if not scan_running:
                    # The scan ended after the check: its end may already have looked for waiting albums.
                    _submit_watcher_cover_refresh(library_state, config, logger)
                return
            settle_retries = int(library_state.get("_watcher_cover_refresh_settle_retries") or 0)
            if (
                isinstance(exc, _WatcherCoverRefreshStale)
                and settle_retries < _WATCHER_COVER_REFRESH_MAX_SETTLE_RETRIES
            ):
                with _CACHE_LOCK:
                    library_state["_watcher_cover_refresh_settle_retries"] = settle_retries + 1
                    pending = library_state.setdefault(
                        "_watcher_cover_refresh_pending_track_paths",
                        set(),
                    )
                    pending.update(
                        path for path in track_paths
                        if tokens_by_path.get(path) == batch_tokens_by_path.get(path)
                    )
                    library_state["_watcher_cover_refresh_scheduled"] = False
                logger.info("Watcher cover refresh is waiting for the library to settle.")
                _schedule_watcher_cover_refresh_retry(
                    _WATCHER_COVER_REFRESH_SETTLE_SECONDS,
                    lambda: _submit_watcher_cover_refresh(library_state, config, logger),
                )
                return
            with _CACHE_LOCK:
                pending = library_state.setdefault(
                    "_watcher_cover_refresh_pending_track_paths",
                    set(),
                )
                attempts_by_path = library_state.setdefault(
                    "_watcher_cover_refresh_attempts_by_track_path",
                    {},
                )
                album_keys_by_path = library_state.setdefault(
                    "_watcher_cover_refresh_album_keys_by_track_path",
                    {},
                )
                for path in track_paths:
                    if tokens_by_path.get(path) != batch_tokens_by_path.get(path):
                        continue
                    attempts = int(attempts_by_path.get(path) or 0) + 1
                    if attempts < _WATCHER_COVER_REFRESH_MAX_ATTEMPTS:
                        attempts_by_path[path] = attempts
                        pending.add(path)
                    else:
                        attempts_by_path.pop(path, None)
                        album_keys_by_path.pop(path, None)
                        tokens_by_path.pop(path, None)
                library_state["_watcher_cover_refresh_scheduled"] = False
                library_state["_watcher_cover_refresh_attempts"] = 0
            logger.exception("Unable to refresh cover artwork for watcher additions.")
            _submit_watcher_cover_refresh(library_state, config, logger)
            return


def _bounded_file_error_history_recorder(
    config: dict[str, object],
    logger: object,
    *,
    scan_generation: int,
    summary_action: str = "Additional library file errors omitted",
    summary_id_prefix: str = "library-file-errors-omitted",
    counter_state: dict[str, int] | None = None,
    history_scope=None,
) -> Callable[..., None]:
    counters = counter_state if counter_state is not None else {}
    counter_key = f"{summary_id_prefix}:{getattr(history_scope, 'library_id', 'unattributed')}:{scan_generation}"

    def record_file_error(action: str, **fields: object) -> None:
        recorded_file_errors = int(counters.get(counter_key) or 0) + 1
        counters[counter_key] = recorded_file_errors
        if recorded_file_errors <= _SCAN_FILE_ERROR_HISTORY_LIMIT:
            log_app_event(
                config,
                logger,
                action,
                level="error",
                history=True,
                history_scope=history_scope,
                scan_generation=scan_generation,
                **fields,
            )
        elif recorded_file_errors == _SCAN_FILE_ERROR_HISTORY_LIMIT + 1:
            log_app_event(
                config,
                logger,
                summary_action,
                level="error",
                history=True,
                history_scope=history_scope,
                id=counter_key,
                scan_generation=scan_generation,
                detail_limit=_SCAN_FILE_ERROR_HISTORY_LIMIT,
            )

    return record_file_error


def _call_hydrate_library_state_from_disk(
    library_state: dict[str, object],
    config: dict[str, object],
    *,
    ensure_relations: bool,
    validate_cache: bool,
    queue_problematic_albums_prewarm=None,
    queue_utility_rules_prewarm=None,
    scan_cache_adapter=None,
    strict_scan_cache_load: bool = False,
    logger=None,
):
    history_scope = resolve_media_host_history_scope(config)
    hydrate_kwargs = {
        "ensure_relations": ensure_relations,
        "validate_cache": validate_cache,
        "ensure_relation_views": ensure_relation_views if ensure_relations else None,
        "load_exception_overrides": load_exception_overrides,
        "queue_problematic_albums_prewarm": queue_problematic_albums_prewarm,
        "queue_utility_rules_prewarm": queue_utility_rules_prewarm,
    }
    if scan_cache_adapter is not None:
        hydrate_kwargs["scan_cache_adapter"] = scan_cache_adapter
    if strict_scan_cache_load:
        hydrate_kwargs["strict_scan_cache_load"] = True
    if logger is not None:
        counter_state = library_state.get("_file_error_history_counts")
        if not isinstance(counter_state, dict):
            counter_state = {}
            library_state["_file_error_history_counts"] = counter_state
        hydrate_kwargs["record_file_error"] = _bounded_file_error_history_recorder(
            config,
            logger,
            scan_generation=int(library_state.get("scan_generation") or 0),
            summary_action="Additional library hydration file errors omitted",
            summary_id_prefix="library-hydration-file-errors-omitted",
            counter_state=counter_state,
         history_scope=history_scope)
    return hydrate_library_state_from_disk(
        library_state,
        config,
        **hydrate_kwargs,
    )

def init_state(app) -> None:
    app.library_state = empty_library_state()


def empty_library_state() -> dict[str, object]:
    return {
        "albums": [],
        "file_cache": {},
        "last_scan": 0.0,
        "last_error": None,
        "covers_last_error": None,
        "separate_release_keys": set(),
        "scan_in_progress": False,
        "scan_processed": 0,
        "scan_total": 0,
        "scan_started_at": 0.0,
        "scan_current_path": "",
        "scan_elapsed_seconds": 0.0,
        "scan_estimated_remaining_seconds": 0.0,
        "scan_files_per_second": 0.0,
        "scan_bytes_processed": 0,
        "scan_total_bytes": 0,
        "scan_album_folders_processed": 0,
        "scan_album_folders_total": 0,
        "scan_progress_samples": [],
        "scan_generation": 0,
        "scan_phase": "idle",
        "scan_mode": "idle",
        "scan_outcome": "idle",
        "cold_scan_pending": False,
        "cold_scan_handoff_status": "idle",
        "cold_scan_handoff_error": "",
        "cold_scan_claim_token": 0,
        "cold_scan_claimed_at": 0.0,
        "rescan_ignore_existing_cache": False,
        "scan_metadata_repair_required": False,
        "relation_views": empty_relation_views(),
        "relations_in_progress": False,
        "relations_last_built": 0.0,
        "relations_processed": 0,
        "relations_total": 0,
        "relations_phase": "Idle",
        "relations_source": "local",
        "relation_projection_ready": False,
        "relation_projection_builder_version": "",
        "relation_projection_startup_rebuilt": False,
        "relation_projection_rebuild_reason": "not_checked",
        "relation_projection_duration_ms": 0.0,
        "hydrate_in_progress": False,
        "hydration_settled": False,
        "hydration_attempted_at": None,
        "covers_in_progress": False,
        "covers_processed": 0,
        "covers_completed": 0,
        "covers_total": 0,
        "covers_downloaded": 0,
        "covers_current_folder": "",
        "cover_path_refresh_at": 0.0,
        "cover_generation": 0,
        "pending_cover_refresh_after_scan": False,
        "pending_cover_refresh_force_search": False,
        "post_scan_cover_refresh_pending": False,
        "post_scan_cover_refresh_pending_generation": 0,
    }


def hydrate_runtime_scan_metadata_on_startup(app) -> None:
    adapter = select_scan_cache_adapter(app.config)
    last_scan = adapter.load_last_scan(library_root_cache_identity(app.config))
    with _CACHE_LOCK:
        # A scan that completed during the metadata read owns its newer timestamp.
        if not app.library_state.get("last_scan"):
            app.library_state["last_scan"] = last_scan


def _root_change_waits_for_its_scan(config: dict[str, object]) -> bool:
    """A root change saved during a scan, not yet published. A bare identity mismatch never starts a scan."""
    load = getattr(select_scan_cache_adapter(config), "load_pending_root_change", None)
    pending = load() if callable(load) else None
    return bool(pending) and pending == library_root_cache_identity(config)


def file_metadata_repair_required_on_startup(app) -> bool:
    """Postgres keeps file entries read by older metadata readers until rescanned.

    A reader fix (for example keeping track subtitles out of album editions)
    only reaches existing albums once their files are read again, so startup
    schedules the same background metadata repair scan the cache path runs.
    """
    if app.config.get("SHARED_LIBRARY_BROWSE_ONLY") is True:
        return False
    if _root_change_waits_for_its_scan(app.config):
        return True
    # A full re-read is an operator decision for a real library, so it is
    # opt-in; test fixtures and CI never start it implicitly.
    enabled = app.config.get(_STARTUP_METADATA_REPAIR_ENV, os.environ.get(_STARTUP_METADATA_REPAIR_ENV, ""))
    if str(enabled or "").strip().casefold() not in {"1", "true", "yes", "on"}:
        return False
    check = getattr(select_scan_cache_adapter(app.config), "has_outdated_file_metadata", None)
    return bool(check()) if callable(check) else False


def acquire_file_metadata_repair_lease_on_startup(app):
    """Return a held repair lease, or None when another instance holds it."""
    acquire = getattr(select_scan_cache_adapter(app.config), "try_acquire_metadata_repair_lease", None)
    return acquire() if callable(acquire) else None


def recover_runtime_library_persistence_on_startup(app) -> None:
    """Restore durable startup invariants without hydrating the gallery."""
    from music_app.services.tag_edit_recovery import (
        reconcile_unfinished_tag_edit_intents_on_startup,
    )

    # Each step says how long it took, on this thread, in numbers only: a slow start-up recovery was silent
    # for 30 s with nothing to say which step it was in.
    started = time.perf_counter()
    summary = reconcile_unfinished_tag_edit_intents_on_startup(app)
    started = _log_recovery_step(app, "tag-edit-intents", started, intents=sum((summary or {}).values()))
    _migrate_startup_album_exclusions(app)
    started = _log_recovery_step(app, "album-exclusions", started)
    seen = {"candidates": 0}
    try:
        repair_lost_text_credits_on_startup(app, seen)
    except Exception:
        # The next start, or the next read or scan of those files, repairs them; warm-up continues.
        app.logger.exception("Repairing stored credits with lost characters failed.")
    _log_recovery_step(app, "lost-text-credits", started, **seen)


def _log_recovery_step(app, step: str, started: float, **count: int) -> float:
    """Logs a start-up recovery step's own duration and its one count; returns the next step's start."""
    now = time.perf_counter()
    counted = "".join(f" {name}={int(value)}" for name, value in count.items())
    app.logger.info("Startup recovery step=%s elapsed_ms=%d%s", step, round((now - started) * 1000), counted)
    return now


def repair_lost_text_credits_on_startup(app, seen: dict[str, int] | None = None) -> int:
    """Republish the files whose stored credits lost their characters ("??"), without reading them or scanning.

    Reader 7 re-derives such a credit from the stored text (it falls back to the album artist), but an unchanged
    file keeps its older entry until something publishes it, and a quick scan publishes only changed folders. The
    candidates come from a partial index (0350), so a library already repaired costs one empty keyed read; each
    root's repaired files go through the targeted publication, which journals only their albums. Returns the
    number of files republished; `seen` receives the number of candidates read.
    """
    from music_app.services.metadata import repair_stored_entry_without_read

    if app.config.get("SHARED_LIBRARY_BROWSE_ONLY") is True:
        return 0
    adapter = select_scan_cache_adapter(app.config)
    load_candidates = getattr(adapter, "load_lost_text_candidate_entries", None)
    publish = getattr(adapter, "persist_targeted_inventory_mutation", None)
    if not callable(load_candidates) or not callable(publish):
        return 0
    repaired_by_root: dict[str, dict[str, dict[str, object]]] = {}
    candidates = load_candidates()
    if seen is not None:
        seen["candidates"] = len(candidates)
    for path, entry in candidates.items():
        root_id = str(entry.get("library_root_id") or "").strip()
        if root_id and (repaired := repair_stored_entry_without_read(entry)) is not None:
            repaired_by_root.setdefault(root_id, {})[path] = repaired
    if not repaired_by_root:
        return 0

    def rederive_latest(latest: dict[str, dict[str, object]]) -> dict[str, dict[str, object]]:
        # Re-derived from the entries stored under the inventory lock: a newer read or edit is never undone.
        return {
            path: repaired for path, entry in latest.items()
            if (repaired := repair_stored_entry_without_read(entry)) is not None
        }

    total = sum(map(len, repaired_by_root.values()))
    republished = 0
    for root_id in sorted(repaired_by_root):
        entries = repaired_by_root[root_id]
        publish(
            root_id=root_id,
            active_file_entries=entries,
            rebase_under_lock=rederive_latest,
            caller="credit_repair",
        )
        republished += len(entries)
        app.logger.info(
            "Stored credits with lost characters republished root=%s files=%d progress=%d/%d",
            root_id, len(entries), republished, total,
        )
    return republished


def _migrate_startup_album_exclusions(app) -> None:
    migration_result = migrate_legacy_album_exclusions(app.config)
    if migration_result["migrated_album_count"]:
        app.logger.info(
            "Legacy album exclusions migrated albums=%s removed_rules=%s created_rules=%s",
            migration_result["migrated_album_count"],
            migration_result["removed_legacy_rule_count"],
            migration_result["created_album_rule_count"],
        )


def hydrate_runtime_library_state_on_startup(app) -> bool:
    from music_app.services.tag_edit_recovery import (
        reconcile_unfinished_tag_edit_intents_on_startup,
    )

    reconcile_unfinished_tag_edit_intents_on_startup(app)
    scan_cache_adapter = select_scan_cache_adapter(app.config)
    with _CACHE_LOCK:
        hydrated = _call_hydrate_library_state_from_disk(
            app.library_state,
            app.config,
            ensure_relations=False,
            validate_cache=False,
            scan_cache_adapter=scan_cache_adapter,
            strict_scan_cache_load=True,
            logger=app.logger,
        )
    if hydrated:
        _migrate_startup_album_exclusions(app)
        app.logger.info(
            "Startup scan-cache hydration completed files=%s albums=%s",
            len(app.library_state.get("file_cache") or {}),
            len(app.library_state.get("albums") or []),
        )
    elif app.library_state.get("last_error"):
        app.logger.warning(
            "Startup scan-cache hydration did not load a snapshot: %s",
            app.library_state.get("last_error"),
        )
    return hydrated


def ensure_runtime_relation_projection_ready(
    app,
    *,
    cancel_requested=None,
    yield_to_requests: bool = False,
) -> dict[str, object]:
    """`yield_to_requests` (the start-up warm-up): each step starts only between requests."""
    library_state = app.library_state
    library_state["relation_projection_ready"] = False
    from music_app.services.relation_reconciliation import relations_status_fields

    try:
        # The start-up owner: it alone runs the one-time whole-library build, shown in the relations step.
        result = ensure_relation_projection_ready(
            app.config,
            logger=app.logger,
            cancel_requested=cancel_requested,
            rebuild_unpublished=True,
            progress=lambda update: library_state.update(relations_status_fields(update)),
            yield_to_requests=yield_to_requests,
        )
    except InterruptedError:
        raise
    except RelationReconciliationRequired as refusal:
        # No stored relation rows to serve: the replay owner reconciles, then readiness runs again.
        library_state["last_error"] = str(refusal)
        library_state["relation_projection_rebuild_reason"] = "reconciliation_required"
        owner = getattr(app, "relation_reconciliation", None)
        if owner is not None:
            owner.request()
        raise
    except GalleryPublicationConflict as conflict:
        # Another writer changed the library during the replay; the journal keeps the albums. The replay owner
        # publishes them in batches and runs readiness again. No failure: the status shows no error.
        from music_app.services.scoped_relation_projection import relation_reconciliation_plan

        library_state["relation_projection_failure"] = str(conflict)
        library_state["relation_projection_rebuild_reason"] = "startup_rebuild_failed"
        if relation_reconciliation_plan(app.config)["action"] == "backfill":
            # A library-wide change waits. Readiness proves it itself; that owner would run the whole-library
            # backfill for it. So readiness's own bounded retry runs it again.
            retry = getattr(app, "relation_startup_retry", None)
            if retry is not None:
                retry.request()
            raise
        del library_state["relation_projection_failure"]
        library_state["relation_projection_rebuild_reason"] = "reconciliation_required"
        owner = getattr(app, "relation_reconciliation", None)
        if owner is not None:
            owner.request()
        raise RelationReconciliationRequired(str(conflict)) from conflict
    except Exception as exc:
        library_state["last_error"] = str(exc)
        # Kept apart from last_error, which a scan clears: the start-up retry names this cause (U6.3a).
        library_state["relation_projection_failure"] = str(exc)
        library_state["relation_projection_rebuild_reason"] = "startup_rebuild_failed"
        raise
    startup_started_at = getattr(app, "relation_projection_startup_started_at", None)
    try:
        rebuilt_during_startup = (
            isinstance(startup_started_at, datetime)
            and datetime.fromisoformat(str(result.get("last_rebuild_timestamp") or ""))
            >= startup_started_at
        )
    except (TypeError, ValueError):
        rebuilt_during_startup = False
    if not result.get("startup_rebuilt") and rebuilt_during_startup:
        result["startup_rebuilt"] = True
        result["rebuild_reason"] = str(
            result.get("last_rebuild_reason") or result.get("rebuild_reason") or "healthy"
        )
    reconciliation_due = bool(result.get("ready")) and _relation_reconciliation_due(app, result)
    if reconciliation_due:
        result["rebuild_reason"] = "reconciliation_required"
    library_state["relation_views"] = dict(result.get("relation_views") or {})
    library_state["relation_projection_ready"] = bool(result.get("ready"))
    library_state.pop("relation_projection_failure", None)
    library_state["relation_projection_builder_version"] = str(
        result.get("builder_version") or RELATION_PROJECTION_BUILDER_VERSION
    )
    library_state["relation_projection_startup_rebuilt"] = bool(
        result.get("startup_rebuilt")
    )
    library_state["relation_projection_rebuild_reason"] = str(
        result.get("rebuild_reason") or "healthy"
    )
    library_state["relation_projection_duration_ms"] = float(
        result.get("duration_ms") or 0.0
    )
    # Requested only after the state above is written, so the owner's own status (retrying, parked) wins.
    owner = getattr(app, "relation_reconciliation", None)
    if reconciliation_due and owner is not None:
        owner.request()
    if not (result.get("ready") and str(app.config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()):
        app.logger.info("Startup gallery preparation skipped: relations not ready (reason=%s)",
                        result.get("rebuild_reason"))
        return result
    if app.config.get("SHARED_LIBRARY_BROWSE_ONLY"):
        # Read-only Settings projections; the gallery projection is the writer's job.
        PostgresLibraryBrowseRepository(app.config).queue_settings_projection_prewarm()
    else:
        from music_app.services.gallery_projection_postgres import (
            ensure_gallery_projection_ready, start_queued_gallery_catch_up,
        )
        try:
            _wait_between_requests(yield_to_requests, cancel_requested)
            ensure_gallery_projection_ready(app.config, cancel_requested=cancel_requested)
            # A catch-up an earlier process left behind its cursor resumes where it stopped (0344).
            start_queued_gallery_catch_up(app.config)
        except InterruptedError:
            raise
        except Exception:
            app.logger.exception("Gallery summary preparation failed; computed browse remains available")
        else:
            _raise_if_projection_cancelled(cancel_requested)
            _wait_between_requests(yield_to_requests, cancel_requested)
            PostgresLibraryBrowseRepository(app.config).queue_settings_projection_prewarm()
    return result


def _wait_between_requests(yield_to_requests: bool, cancel_requested) -> None:
    if yield_to_requests:
        foreground_requests.wait_between_requests(stop=cancel_requested)


def _relation_reconciliation_due(app, result: Mapping[str, object]) -> bool:
    """Start-up only: whether tag edits would wait for reconciliation (start-up then starts its owner).
    Browsing keeps serving the stored relation rows meanwhile."""
    from music_app.services.scoped_relation_projection import relation_reconciliation_due

    if result.get("rebuild_reason") == "reconciliation_required":
        return True
    try:
        return relation_reconciliation_due(app.config)
    except Exception:
        app.logger.exception("Relation reconciliation check failed; tag edits report their own refusal.")
        return False


def _run_scheduled_relation_projection_rebuild(
    config: dict[str, object],
    logger: object | None,
    reason: str,
) -> None:
    global _RELATION_REBUILD_PENDING
    while True:
        with _RELATION_REBUILD_LOCK:
            requested_generation = _RELATION_REBUILD_REQUEST_GENERATION
        from music_app.services.relation_reconciliation import request_relation_reconciliation
        from music_app.services.scoped_relation_projection import ensure_pending_relation_projection_ready

        try:
            if logger is not None:
                logger.info("Deferred relation replay started: %s", reason)
            # The save's journaled albums replay by key (no whole relation snapshot). An index never initialized
            # keeps them journaled: its initialization belongs to start-up and the owner, never to a save.
            replay = ensure_pending_relation_projection_ready(config, keyed_only=True)
            if not replay.get("initialized") and logger is not None:
                logger.warning(
                    "Relation index is not initialized; the save's albums stay journaled until initialization: %s",
                    reason,
                )
        except Exception:
            if logger is not None:
                logger.exception("Deferred relation replay failed; the reconciliation owner retries it: %s", reason)
            request_relation_reconciliation(config)
        with _RELATION_REBUILD_LOCK:
            if requested_generation != _RELATION_REBUILD_REQUEST_GENERATION:
                continue
            _RELATION_REBUILD_PENDING = False
            return


def schedule_relation_projection_rebuild(
    config: dict[str, object],
    *,
    reason: str,
    logger: object | None = None,
) -> None:
    global _RELATION_REBUILD_PENDING, _RELATION_REBUILD_REQUEST_GENERATION
    with _RELATION_REBUILD_LOCK:
        _RELATION_REBUILD_REQUEST_GENERATION += 1
        if _RELATION_REBUILD_PENDING:
            return
        _RELATION_REBUILD_PENDING = True
    try:
        _HYDRATE_EXECUTOR.submit(
            _run_scheduled_relation_projection_rebuild,
            dict(config),
            logger,
            str(reason or "structural_tag_edit_requires_full_projection"),
        )
    except Exception:
        with _RELATION_REBUILD_LOCK:
            _RELATION_REBUILD_PENDING = False
        raise

def scan_percent_for_state(library_state: dict[str, object]) -> int:
    total = int(library_state.get("scan_total") or 0)
    processed = int(library_state.get("scan_processed") or 0)
    if total <= 0:
        return 0
    return int((processed / total) * 100)


def relations_percent_for_state(library_state: dict[str, object]) -> int:
    total = int(library_state.get("relations_total") or 0)
    processed = int(library_state.get("relations_processed") or 0)
    if total <= 0:
        return 0
    return int((processed / total) * 100)


def format_timestamp(value: float) -> str:
    if not value:
        return "Never"
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(value))


def cover_file_cache_snapshot_for_state(
    library_state: dict[str, object],
    config: dict[str, object] | None = None,
) -> dict[str, dict[str, object]]:
    with _CACHE_LOCK:
        snapshot = {
            path: dict(entry) if isinstance(entry, dict) else entry
            for path, entry in dict(library_state.get("file_cache") or {}).items()
        }
    if snapshot or config is None:
        return snapshot

    persisted, _last_scan, _relations, _relations_built, error = (
        select_scan_cache_adapter(config).load_snapshot(
            library_root_cache_identity(config),
        )
    )
    if error:
        raise RuntimeError(error)
    return persisted


def hydrate_library_state_for_config(
    library_state: dict[str, object],
    config: dict[str, object],
    *,
    ensure_relations: bool = True,
    validate_cache: bool = True,
    logger_for_prewarm=None,
) -> bool:
    queue_problematic_albums_prewarm = None
    queue_utility_rules_prewarm = None
    if logger_for_prewarm is not None:
        queue_problematic_albums_prewarm = lambda: __import__(
            "music_app.services.problematic_albums",
            fromlist=["queue_problematic_albums_prewarm"],
        ).queue_problematic_albums_prewarm(
            library_state=library_state,
            config=config,
            logger=logger_for_prewarm,
        )
        queue_utility_rules_prewarm = lambda: __import__(
            "music_app.services.utility_rules",
            fromlist=["queue_utility_rules_prewarm"],
        ).queue_utility_rules_prewarm(
            library_state=library_state,
            config=config,
            logger=logger_for_prewarm,
            load_ignored_version_keys=__import__(
                "music_app.services.ignored_versions",
                fromlist=["load_ignored_version_keys"],
            ).load_ignored_version_keys,
            load_ignored_repair_keys=__import__(
                "music_app.services.ignored_repairs",
                fromlist=["load_ignored_repair_keys"],
            ).load_ignored_repair_keys,
            album_to_dict=lambda album: __import__(
                "music_app.services.library",
                fromlist=["album_detail_to_dict"],
            ).album_detail_to_dict(album, config=config),
        )
    with _CACHE_LOCK:
        return _call_hydrate_library_state_from_disk(
            library_state,
            config,
            ensure_relations=ensure_relations,
            validate_cache=validate_cache,
            queue_problematic_albums_prewarm=queue_problematic_albums_prewarm,
            queue_utility_rules_prewarm=queue_utility_rules_prewarm,
            logger=logger_for_prewarm,
        )


# Rounds for the albums that own a repaired cover alone; each takes milliseconds and is lost only to a save in it.
_REPAIRED_COVER_KEYED_TRIES = 5


def _put_repaired_covers_in_place(
    state: dict[str, object],
    repaired: Mapping[str, Mapping[str, object]],
    *,
    library_state: Mapping[str, object],
    scan_generation: int,
) -> None:
    """Show in `state` the covers a publication committed: only the albums that own one are built again. All of it is
    prepared before the lock, which requests take; one saved cover grouped the whole library under it, about 20 s at
    160k files. A manual cover save advances the scan generation under that lock and wins; a tag save in between
    stays."""
    from music_app.services.edit_state import index_with_new_entries, rebuild_affected_albums_in_state
    from music_app.services.library import build_albums_from_file_cache

    def raise_if_superseded():
        if int(library_state.get("scan_generation") or 0) != scan_generation:
            raise ScanCancelled()

    separate_release_keys = set(state.get("separate_release_keys") or set())
    for keyed_tries_left in range(_REPAIRED_COVER_KEYED_TRIES, -1, -1):
        raise_if_superseded()
        index = library_album_index(state)  # before the entries: a save between the two replaces the index
        file_cache = state.get("file_cache") or {}
        sources = {path: file_cache[path] for path in repaired if path in file_cache}
        entries = {path: {**entry, **repaired[path]} for path, entry in sources.items()}
        # The last round groups the whole library, which keeps the saves in between instead of starting again.
        prepared = index_with_new_entries(
            index, file_cache, entries, separate_release_keys) if keyed_tries_left else None
        grouped_from = None
        if prepared is None:
            grouped_from = dict(file_cache)
            prepared = LibraryAlbumIndex(
                build_albums_from_file_cache({**grouped_from, **entries}, separate_release_keys), pausing=True)
        with _CACHE_LOCK:
            raise_if_superseded()
            live = state.get("file_cache") or {}
            if grouped_from is None:
                if library_album_index(state) is not index or any(
                    live.get(path) is not entry for path, entry in sources.items()
                ):
                    continue  # a save came in between: these few albums again
                changed = set()
            else:
                changed = {path for path, entry in live.items() if entry is not grouped_from.get(path)}
                changed |= grouped_from.keys() - live.keys()
            if entries:
                live = merge_file_cache_entries(
                    state, {path: {**live[path], **repaired[path]} for path in entries if path in live})
            if prepared is not index:
                publish_library_albums(state, prepared.albums, index=prepared)
            if changed:
                rebuild_affected_albums_in_state(state, grouped_from, live, changed, separate_release_keys)
            return


def refresh_relation_views_for_state(
    library_state: dict[str, object],
    config: dict[str, object],
    *,
    final_scan_publication: bool = False,
    expected_scan_generation: int | None = None,
    expected_cover_mutation_revision: int | None = None,
    expected_inventory_mutation_revision: int | None = None,
    publication_state: dict[str, object] | None = None,
) -> None:
    if config.get("SHARED_LIBRARY_BROWSE_ONLY") is True:
        raise RuntimeError("Shared browsing cannot rebuild library relations")
    guarded_live_repair = (
        expected_scan_generation is not None
        and publication_state is None
        and not final_scan_publication
    )
    target_state = (
        dict(library_state)
        if guarded_live_repair
        else publication_state if publication_state is not None else library_state
    )
    postgres_relation_projection = bool(
        str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
    )
    scan_publication: PublicationCancellation | None = None
    snapshot_options: dict[str, object] = {
        "separate_release_keys": set(
            target_state.get("separate_release_keys") or set()
        ),
    }
    observed_library_root_ids = target_state.get("observed_library_root_ids")
    if isinstance(observed_library_root_ids, (set, list, tuple)):
        snapshot_options["observed_library_root_ids"] = {
            str(root_id).strip()
            for root_id in observed_library_root_ids
            if str(root_id).strip()
        }
        snapshot_options["unreachable_scope"] = {
            "root_ids": sorted(str(value) for value in target_state.get("unreachable_library_root_ids") or ()),
            "paths": sorted(str(value) for value in target_state.get("unreachable_library_paths") or ()),
        }
    if postgres_relation_projection:
        snapshot_options["rebuild_relation_projection"] = True
        snapshot_options["after_missing_marks"] = _announce_missing_marks(library_state, config)
    else:
        relation_views = refresh_relation_views_in_state(target_state, config)
        target_state["relation_views"] = relation_views
        snapshot_options["relation_views"] = relation_views
        snapshot_options["relations_last_built"] = float(
            target_state.get("relations_last_built") or 0.0
        )
    if expected_cover_mutation_revision is not None:
        snapshot_options["expected_cover_mutation_revision"] = (
            expected_cover_mutation_revision
        )
    if expected_inventory_mutation_revision is not None:
        snapshot_options["expected_inventory_mutation_revision"] = (
            expected_inventory_mutation_revision
        )
    if final_scan_publication:
        if expected_scan_generation is None:
            raise ValueError(
                "expected_scan_generation is required for the final scan publication"
            )
        if target_state.get("scan_root_identity"):
            snapshot_options["completes_root_change"] = True
        if target_state.get("cover_inventory_checked_at"):
            snapshot_options["cover_inventory_checked_at"] = dict(target_state["cover_inventory_checked_at"])
        snapshot_options["publication_commit_guard"] = (
            lambda commit_action: _run_scan_publication_commit_for_current_generation(
                library_state,
                expected_scan_generation,
                commit_action,
            )
        )
        # The guard above refuses a cancelled scan's commit; this ends the publication's work as soon as the
        # scan is cancelled, so a stop or a Cancel does not wait for work that is then thrown away.
        scan_publication = PublicationCancellation(
            lambda: int(library_state.get("scan_generation") or 0) != expected_scan_generation, ScanCancelled,
        )
        snapshot_options["cancellation"] = scan_publication
        snapshot_options["cue_candidates"] = tuple(
            target_state.get("_cue_source_candidates") or ()
        )
        snapshot_options["known_cue_sheets"] = target_state.get("_known_cue_sheets")
    elif guarded_live_repair:
        snapshot_options["publication_commit_guard"] = (
            lambda commit_action: _run_snapshot_commit_for_current_generation(
                library_state,
                expected_scan_generation,
                commit_action,
            )
        )
    publication_generation = int(library_state.get("scan_generation") or 0)
    # Inside a scan: the roots it walked, so old-root results never look current under newly saved roots.
    pinned_identity = target_state.get("scan_root_identity") if expected_scan_generation is not None else None

    def save_relation_snapshot() -> None:
        if scan_publication is not None:
            library_state[_SCAN_PUBLICATION_KEY] = scan_publication
        try:
            committed_relation_state = save_cache_to_disk_for_config(
                config,
                dict(target_state.get("file_cache") or {}),
                pinned_identity or library_root_cache_identity(config),
                float(target_state.get("last_scan") or 0.0),
                **snapshot_options,
            )
        finally:
            if scan_publication is not None:
                library_state.pop(_SCAN_PUBLICATION_KEY, None)
        repaired_entries = (committed_relation_state or {}).get("repaired_cover_entries")
        if isinstance(repaired_entries, dict) and repaired_entries:
            _put_repaired_covers_in_place(
                library_state if guarded_live_repair else target_state, repaired_entries,
                library_state=library_state, scan_generation=publication_generation,
            )
        if postgres_relation_projection:
            if not isinstance(committed_relation_state, dict) or not isinstance(
                committed_relation_state.get("relation_views"),
                dict,
            ):
                raise RuntimeError(
                    "Postgres publication returned no canonical relation projection state."
                )
            target_state["relation_views"] = dict(
                committed_relation_state["relation_views"]
            )
            target_state["relations_last_built"] = float(
                committed_relation_state.get("relations_last_built") or 0.0
            )
            target_state.update(_relations_ready_fields(len(target_state["relation_views"].get("artists") or [])))
        target_state["relation_projection_ready"] = True
        target_state["relation_projection_builder_version"] = RELATION_PROJECTION_BUILDER_VERSION

    if guarded_live_repair:
        save_relation_snapshot()
        with _CACHE_LOCK:
            if int(library_state.get("scan_generation") or 0) != expected_scan_generation:
                raise ScanCancelled()
            for key in (
                "relation_views",
                "relations_in_progress",
                "relations_processed",
                "relations_total",
                "relations_phase",
                "relations_source",
                "relations_last_built",
                "relation_projection_ready",
                "relation_projection_builder_version",
                "relation_projection_startup_rebuilt",
                "relation_projection_rebuild_reason",
                "relation_projection_duration_ms",
            ):
                if key in target_state:
                    library_state[key] = target_state[key]
        return

    save_relation_snapshot()
    if publication_state is not None and postgres_relation_projection:
        from music_app.services.gallery_projection_postgres import (
            ensure_gallery_projection_ready,
        )

        ensure_gallery_projection_ready(config)


def finish_quick_scan_for_state(
    library_state: dict[str, object],
    config: dict[str, object],
    *,
    expected_scan_generation: int,
    publication_state: dict[str, object],
    previous_file_cache: Mapping[str, object],
    first_scan: bool = False,
) -> None:
    """A quick scan's end: the published files it no longer found, and its scan time (owner, 2026-12-01). Its
    albums' relations are published first, with the relations step's progress, and the gallery scopes are made
    current as a full publication's end makes them; the step then reports the published artists.

    While another owner holds the relations step (start-up readiness, its retry, reconciliation: relations not
    ready), the scan leaves that step to it. Reporting it finished here ended the step before that owner
    published, and the page refreshed before the relations existed (FTC-RELATIONS-RETRY-001).

    ``first_scan``: a new library's first scan. This process has no relations of it yet, so it reads the stored ones
    once they are published, as a whole publication would hand them back."""
    from music_app.services.gallery_projection_postgres import refresh_gallery_after_quick_scan
    from music_app.services.relation_reconciliation import relations_status_fields

    relations_owned_elsewhere = library_state.get("relation_projection_ready") is False
    adapter = select_scan_cache_adapter(config)
    finished = adapter.finish_quick_scan(
        missing_paths=set(previous_file_cache) - set(publication_state.get("file_cache") or {}),
        root_identity=publication_state.get("scan_root_identity") or library_root_cache_identity(config),
        last_scan=float(publication_state.get("last_scan") or 0.0),
        observed_library_root_ids={str(value) for value in publication_state.get("observed_library_root_ids") or ()},
        unreachable_scope={
            "root_ids": publication_state.get("unreachable_library_root_ids") or (),
            "paths": publication_state.get("unreachable_library_paths") or (),
        },
        cover_inventory_checked_at=dict(publication_state.get("cover_inventory_checked_at") or {}),
        publication_commit_guard=lambda commit_action: _run_scan_publication_commit_for_current_generation(
            library_state, expected_scan_generation, commit_action,
        ),
        progress=None if relations_owned_elsewhere else (
            lambda update: library_state.update({**relations_status_fields(update), "relations_source": "local"})
        ),
        after_missing_marks=_announce_missing_marks(library_state, config),
        new_library_files=len(publication_state.get("file_cache") or {}) if first_scan else 0,
    )
    # Its walk found every root's CUE sheets, a sheet beside an unchanged file included: they publish as at a full
    # scan's end, or a sheet added beside a stored file never becomes an album.
    reconcile_scan_cue_candidates(
        adapter, tuple(publication_state.get("_cue_source_candidates") or ()), config,
        file_cache=publication_state.get("file_cache") or {},
        known_sheets=publication_state.get("_known_cue_sheets"),
    )
    # A startup preparation still running read the library before this scan (FTC-OPS-016): joined, then every
    # header still behind catches up by key (owner, 12-04: no whole-scope rebuild at a scan's end).
    refresh_gallery_after_quick_scan(config)
    # Read again: an owner may have taken the step (parked the index) while the scan ran.
    if library_state.get("relation_projection_ready") is not False:
        publication_state.update(_relations_ready_fields(finished["artist_count"]))
        if first_scan:
            from music_app.services.gallery_projection_postgres import ensure_gallery_projection_ready
            from music_app.services.scoped_relation_projection import load_current_relation_state

            # Start-up builds an empty library's gallery. Where that failed, nothing above builds it: it only catches
            # up. One that is there is not built again.
            ensure_gallery_projection_ready(config)
            publication_state.update(load_current_relation_state(config))


def _relations_ready_fields(canonical_artist_total: int) -> dict[str, object]:
    """The status's relations step once a publication has made the library's relations current."""
    return {
        "relations_total": canonical_artist_total,
        "relations_processed": canonical_artist_total,
        "relations_phase": "Artist Family ready",
        "relations_source": "local",
        "relations_in_progress": False,
    }


def _run_snapshot_commit_for_current_generation(
    library_state: dict[str, object],
    expected_scan_generation: int,
    commit_action: Callable[[], object],
) -> object:
    with _CACHE_LOCK:
        if int(library_state.get("scan_generation") or 0) != expected_scan_generation:
            raise ScanCancelled()
        return commit_action()


def _run_scan_publication_commit_for_current_generation(
    library_state: dict[str, object],
    expected_scan_generation: int,
    commit_action: Callable[[], object],
) -> object:
    with _CACHE_LOCK:
        if int(library_state.get("scan_generation") or 0) != expected_scan_generation:
            raise ScanCancelled()
        result = commit_action()
        library_state["scan_committed_generation"] = expected_scan_generation
        return result


def _held_overlapping_roots(config: dict[str, object], logger: object) -> dict[str, dict[str, str]]:
    """Roots held because they overlap another root by folder identity (migration 0360): one query per scan."""
    try:
        return load_root_overlaps(config)
    except Exception:
        warning = getattr(logger, "warning", None)
        if callable(warning):
            warning("Overlapping library roots could not be read; every configured root is scanned.", exc_info=True)
        return {}

def scan_music_incremental(
    use_existing_cache: bool = True,
    *,
    config: dict[str, object],
    logger: object,
    library_state: dict[str, object],
    expected_scan_generation: int | None = None,
    publication_state: dict[str, object] | None = None,
    publish_partial_snapshot: Callable[[], None] | None = None,
    on_entries_ready: Callable[..., None] | None = None,
) -> tuple[dict[str, dict[str, object]], float]:
    history_scope = resolve_media_host_history_scope(config)
    cfg = config
    pinned_roots = publication_state.get("scan_library_roots") if publication_state is not None else None
    configured_roots = (
        [Path(str(root["path"])) for root in pinned_roots] if pinned_roots else iter_library_root_paths(cfg)
    )
    root_definitions = pinned_roots or get_library_roots(cfg)
    held_roots = _held_overlapping_roots(cfg, logger)
    if held_roots:
        # A root that is another root's folder under another path is not scanned; its rows stay as they are.
        root_definitions = without_held_roots(root_definitions, held_roots)
        held_paths = {normcase(str(Path(root["root_path"]))) for root in held_roots.values()}
        configured_roots = [root for root in configured_roots if normcase(str(root)) not in held_paths]
    scan_roots = [root for root in configured_roots if root.exists()]
    if not scan_roots:
        raise FileNotFoundError(
            "No configured library roots are currently available: "
            + ", ".join([str(root) for root in configured_roots] or [str(cfg["MUSIC_DIR"])])
        )
    available_paths = {
        normcase(str(Path(root).resolve(strict=False)))
        for root in scan_roots
    }
    observed_roots = {
        str(root.get("id") or "").strip(): Path(str(root.get("path") or "")).resolve(
            strict=False
        )
        for root in root_definitions
        if str(root.get("id") or "").strip()
        and normcase(str(Path(str(root.get("path") or "")).resolve(strict=False)))
        in available_paths
    }
    unreachable_paths: set[str] = set()
    traversal_failed_root_ids: set[str] = set()
    if publication_state is not None:
        publication_state["observed_library_root_ids"] = set(observed_roots)
        # A configured root that cannot be reached keeps its albums, marked missing as unreachable.
        publication_state["unreachable_library_root_ids"] = {
            str(root.get("id") or "").strip() for root in root_definitions
            if str(root.get("id") or "").strip() and str(root.get("id") or "").strip() not in observed_roots
        }
        publication_state["unreachable_library_paths"] = unreachable_paths
    counter_state = library_state.get("_file_error_history_counts")
    if not isinstance(counter_state, dict):
        counter_state = {}
        library_state["_file_error_history_counts"] = counter_state
    base_record_file_error = _bounded_file_error_history_recorder(
        cfg,
        logger,
        scan_generation=int(expected_scan_generation or 0),
        counter_state=counter_state,
     history_scope=history_scope)
    def record_file_error(action: str, **fields: object) -> None:
        if action in {
            "Library directory read failed",
            "Library directory entry inspection failed",
            "Library candidate file stat failed",
        }:
            # Files under a folder the walk could not read are unreachable, not deleted.
            failed_path = str(fields.get("path") or "").strip()
            if failed_path:
                unreachable_paths.add(failed_path)
                resolved = Path(failed_path).resolve(strict=False)
                for root_id, root_path in observed_roots.items():
                    if resolved == root_path or root_path in resolved.parents:
                        traversal_failed_root_ids.add(root_id)
                        break
        base_record_file_error(action, **fields)

    folder_readings: dict[str, object] = {}
    result = scan_library_file_cache(
        library_state,
        roots=scan_roots,
        supported_extensions=cfg["SUPPORTED_EXTENSIONS"],
        image_extensions=cfg["IMAGE_EXTENSIONS"],
        exception_overrides=load_exception_overrides(cfg),
        use_existing_cache=use_existing_cache,
        expected_scan_generation=expected_scan_generation,
        root_definitions=root_definitions,
        publication_state=publication_state,
        publish_partial_snapshot=publish_partial_snapshot,
        record_file_error=record_file_error,
        on_entries_ready=on_entries_ready,
        folder_readings=folder_readings,
    )
    if publication_state is not None:
        _mark_empty_walk_roots_unreachable(cfg, logger, publication_state, result[0], traversal_failed_root_ids)
    # Each root read whole replaces its stored folder file counts (migration 0362); a root the walk could not
    # read whole, or that listed empty while it holds published files, only updates the folders it listed.
    listed_ids = publication_state.get("observed_library_root_ids") if publication_state is not None else None
    listed_whole = {
        path for root_id, path in observed_roots.items()
        if root_id not in traversal_failed_root_ids and (not isinstance(listed_ids, set) or root_id in listed_ids)
    }
    record_scan_folder_counts(
        cfg, folder_readings, all_roots=[str(root) for root in configured_roots],
        complete_roots=[root for root in folder_readings if Path(root).resolve(strict=False) in listed_whole],
    )
    return result


def _mark_empty_walk_roots_unreachable(cfg, logger, publication_state, file_cache, traversal_failed_root_ids=()) -> None:
    """A root that lists empty while it still has published files is treated as unreachable.

    A sleeping or flaky drive can enumerate empty without raising (sandbox2 N:, 2026-11-05).
    Its albums are still marked missing, as unreachable, and return when the drive answers.
    Roots the walk could not fully read stay pending for the next startup repair.
    """
    observed_root_ids = publication_state.get("observed_library_root_ids")
    unreachable_root_ids = publication_state.get("unreachable_library_root_ids")
    if not isinstance(observed_root_ids, set) or not isinstance(unreachable_root_ids, set):
        return
    try:
        adapter = select_scan_cache_adapter(cfg)
    except ValueError:
        adapter = None  # no persisted inventory to compare against
    count_published = getattr(adapter, "count_published_files_by_root", None)
    if count_published is not None and observed_root_ids:
        discovered = {str(entry.get("library_root_id") or "") for entry in file_cache.values()}
        for root_id, count in count_published().items():
            if root_id in observed_root_ids and count > 0 and root_id not in discovered:
                observed_root_ids.discard(root_id)
                unreachable_root_ids.add(root_id)
                log_app_event(
                    cfg, logger, "Library root listed no files; its albums are marked unreachable",
                    level="warning", root_id=root_id, published_file_count=count,
                )
    incomplete = set(unreachable_root_ids) | set(traversal_failed_root_ids)
    if incomplete:
        publication_state["scan_incomplete_root_ids"] = incomplete


def refresh_cover_artwork_for_track_paths_for_state(
    library_state: dict[str, object],
    config: dict[str, object],
    logger: object,
    track_paths: set[str],
    *,
    force_search: bool = False,
) -> dict[str, object]:
    return refresh_cover_artwork_for_track_paths_request(
        get_state=lambda: library_state,
        cache_lock=_CACHE_LOCK,
        config=config,
        logger=logger,
        log_app_event=log_app_event,
        track_paths=track_paths,
        load_album_entries=lambda: selected_album_entries(config, track_paths),
        force_search=force_search,
        select_manual_track_cover_refresh_jobs=select_manual_track_cover_refresh_jobs,
        build_cover_jobs=build_cover_refresh_jobs,
        run_cover_jobs=run_cover_jobs,
        log_cover_refresh_completion=log_cover_refresh_completion,
    )


def refresh_unsuccessful_cover_artwork_for_state(
    library_state: dict[str, object],
    config: dict[str, object],
    logger: object,
    *,
    force_search: bool,
    prepared: PreparedCoverRefresh,
) -> dict[str, object]:
    try:
        return refresh_unsuccessful_cover_artwork_request(
            get_state=lambda: library_state,
            cache_lock=_CACHE_LOCK,
            config=config,
            logger=logger,
            log_app_event=log_app_event,
            force_search=force_search,
            prepared=prepared,
            run_cover_jobs=run_cover_jobs,
            log_cover_refresh_completion=log_cover_refresh_completion,
            bulk_negative_cache_ttl_seconds=config.get(
                "BULK_COVER_NEGATIVE_CACHE_TTL_SECONDS",
                _BULK_NEGATIVE_CACHE_TTL_SECONDS,
            ),
            job_workers=config.get("BULK_COVER_JOB_WORKERS", _BULK_COVER_JOB_WORKERS),
        )
    finally:
        _start_waiting_scan_cover_lookup(library_state, config, logger)


def _queue_problematic_albums_prewarm_for_state(library_state, config, logger) -> None:
    if library_browse_postgres_is_effective(config):
        repository = PostgresLibraryBrowseRepository(config)
        problematic_index.queue_maintenance(repository)
        # Ignores a stopped server kept behind a publication apply now, before anyone reads them stale.
        ignored_repair_intents.queue_drain(config)
        return
    __import__(
        "music_app.services.problematic_albums",
        fromlist=["queue_problematic_albums_prewarm"],
    ).queue_problematic_albums_prewarm(
        library_state=library_state,
        config=config,
        logger=logger,
    )


def _queue_utility_rules_prewarm_for_state(library_state, config, logger) -> None:
    if library_browse_postgres_is_effective(config):
        PostgresLibraryBrowseRepository(config).queue_utility_projection_prewarm("rules")
        return
    __import__(
        "music_app.services.utility_rules",
        fromlist=["queue_utility_rules_prewarm"],
    ).queue_utility_rules_prewarm(
        library_state=library_state,
        config=config,
        logger=logger,
        load_ignored_version_keys=__import__(
            "music_app.services.ignored_versions",
            fromlist=["load_ignored_version_keys"],
        ).load_ignored_version_keys,
        load_ignored_repair_keys=__import__(
            "music_app.services.ignored_repairs",
            fromlist=["load_ignored_repair_keys"],
        ).load_ignored_repair_keys,
        album_to_dict=lambda album: __import__(
            "music_app.services.library",
            fromlist=["album_detail_to_dict"],
        ).album_detail_to_dict(album, config=config),
    )


def refresh_library_for_state(
    library_state: dict[str, object],
    config: dict[str, object],
    logger: object,
    *,
    force: bool = False,
    request_relation_catch_up: Callable[[], object] | None = None,
) -> None:
    """``request_relation_catch_up`` replaces the in-process hand-off (the worker announces it to web)."""
    def refresh_relation_views(
        *,
        final_scan_publication: bool = False,
        expected_scan_generation: int | None = None,
        expected_cover_mutation_revision: int | None = None,
        expected_inventory_mutation_revision: int | None = None,
        publication_state: dict[str, object] | None = None,
    ) -> None:
        options: dict[str, object] = {}
        if final_scan_publication:
            options["final_scan_publication"] = True
        if expected_scan_generation is not None:
            options["expected_scan_generation"] = expected_scan_generation
        if expected_cover_mutation_revision is not None:
            options["expected_cover_mutation_revision"] = expected_cover_mutation_revision
        if expected_inventory_mutation_revision is not None:
            options["expected_inventory_mutation_revision"] = (
                expected_inventory_mutation_revision
            )
        if publication_state is not None:
            options["publication_state"] = publication_state
        refresh_relation_views_for_state(
            library_state,
            config,
            **options,
        )

    def start_manual_cover_refresh(*, force_search: bool = False) -> dict[str, object]:
        # The cover run the user asked for during the scan replaces the scan's own lookup, which holds the cover run
        # until the scan has closed it and would otherwise turn the request away.
        with _CACHE_LOCK:
            if library_state.get("covers_run_mode") == "background":
                cancel_cover_refresh(lambda: library_state)
        return start_manual_cover_refresh_request(
            cache_lock=_CACHE_LOCK,
            config=config,
            logger=logger,
            get_state=lambda: library_state,
            get_file_cache_snapshot=lambda: unsuccessful_cover_candidate_entries(config),
            submit_cover_job=_COVER_EXECUTOR.submit,
            refresh_unsuccessful_cover_artwork=lambda *, force_search, prepared: refresh_unsuccessful_cover_artwork_for_state(
                library_state,
                config,
                logger,
                force_search=force_search,
                prepared=prepared,
            ),
            force_search=force_search,
        )

    # Card reads leave the marks this scan makes to the background pass until it ends.
    scan = (problematic_index.library_scan(PostgresLibraryBrowseRepository(config))
            if str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip() else nullcontext())
    with scan:
        refresh_library_state(
            library_state,
            config=config,
            logger=logger,
            force=force,
            cache_lock=_CACHE_LOCK,
            scan_music_incremental=lambda **kwargs: scan_music_incremental(
                config=config,
                logger=logger,
                library_state=library_state,
                **kwargs,
            ),
            refresh_relation_views=refresh_relation_views,
            finish_quick_scan=(
                (lambda **kwargs: finish_quick_scan_for_state(library_state, config, **kwargs))
                if str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip() else None
            ),
            start_manual_cover_refresh=start_manual_cover_refresh,
            start_background_cover_refresh=lambda scan_generation=None: _start_scan_cover_lookup(
                library_state, config, logger, scan_generation,
            ),
            finish_scan_cover_lookup=lambda albums: close_scan_cover_lookup(library_state, albums),
            queue_problematic_albums_prewarm=lambda: _queue_problematic_albums_prewarm_for_state(
                library_state,
                config,
                logger,
            ),
            queue_utility_rules_prewarm=lambda: _queue_utility_rules_prewarm_for_state(
                library_state,
                config,
                logger,
            ),
            queue_mbid_assertion_follow_up=lambda library_state, *, previous_albums: queue_post_scan_artist_mbid_assertion_follow_up(
                library_state,
                previous_albums=previous_albums,
                config=config,
                submit_follow_up=lambda **kwargs: _MBID_ASSERTION_EXECUTOR.submit(
                    _run_mbid_assertion_follow_up,
                    logger,
                    kwargs,
                    config,
                ),
            ),
            queue_musicbrainz_enrichment=config.get(
                "_MUSICBRAINZ_ENRICHMENT_SCHEDULER"
            ),
            recover_library_watch_health=config.get(
                "_LIBRARY_WATCH_MANUAL_RECOVERY_CALLBACK"
            ),
            request_relation_catch_up=request_relation_catch_up or (
                (lambda: request_relation_catch_up_for_state(library_state, config, logger))
                if str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip() else None
            ),
        )


def request_relation_catch_up_for_state(
    library_state: dict[str, object],
    config: dict[str, object],
    logger: object | None = None,
) -> str:
    """A scan found the relations missing or stale: hand them, without waiting, to their owner, and say which.

    - ``reconciliation``: the keyed reconciliation owner replays the journaled albums.
    - ``startup_retry``: start-up readiness failed, or the reconciliation owner parked the index; start-up
      readiness's background build runs again, with backoff (``relation_startup_retry``), its progress in the
      relations step and its failure shown until then.
    - ``startup``: start-up readiness has not finished, or is between retries: its owner publishes the
      relations, so nothing is started here.
    - ``none``: the retries are spent; the failure stays shown until a Full Rescan rebuilds the relations.
    - ``ready``: start-up made them current while the scan ran (FTC-OPS-016): nothing is handed.
    """
    from music_app.services.relation_reconciliation import request_relation_reconciliation
    from music_app.services.relation_startup_retry import request_startup_relation_retry

    reason = str(library_state.get("relation_projection_rebuild_reason") or "")
    if reason == "healthy" and library_state.get("relation_projection_ready"):
        handed_to = "ready"
    elif reason in ("reconciliation_required", "reconciliation_retrying"):
        request_relation_reconciliation(config)
        handed_to = "reconciliation"
    elif reason in ("startup_rebuild_failed", "needs_initialization"):
        handed_to = "startup_retry" if request_startup_relation_retry(config) else "none"
    else:
        handed_to = "startup"
    library_state["relation_scan_handed_to"] = handed_to
    if logger is not None and handed_to == "ready":
        logger.info("Scan found relations made current while it ran; nothing handed.")
    elif logger is not None:
        logger.info("Scan found relations not ready (reason=%s); handed to %s, no inline rebuild.", reason, handed_to)
    return handed_to


def start_background_refresh_for_state(
    library_state: dict[str, object],
    config: dict[str, object],
    logger: object,
    *,
    force: bool = False,
    scan_mode: str = "background",
    accepted_state_updates: Mapping[str, object] | None = None,
) -> bool:
    if config.get("SHARED_LIBRARY_BROWSE_ONLY") is True:
        raise RuntimeError("Shared browsing cannot start a library scan")
    worker_scan = library_state.get(SCAN_RUNS_IN_WORKER_KEY)
    if worker_scan is not None and not library_state.get("scan_in_progress") and not worker_scan.scan_worker_running():
        # Worker mode with no worker running scans here (a sandbox on a database copy): nothing would run it.
        logger.warning("Library scan not started: no background worker runs the scan lane here.")
        return False
    with _CACHE_LOCK:
        if library_state.get("scan_in_progress"):
            return False
        if force:
            # A forced scan is the queued one: it pins the new roots. Its covers come from the lookup for
            # the albums it adds, never a whole-library refresh (case 65).
            library_state.pop(QUEUED_ROOT_CHANGE_KEY, None)
        if accepted_state_updates:
            library_state.update(accepted_state_updates)
        library_state.update(scan_starting_fields(scan_mode))
        if not library_state.get("scan_started_at"):
            library_state["scan_started_at"] = time.time()
        # The worker's scan takes what the user asked of this scan from its job; web runs none that would.
        scan_options = {} if worker_scan is None else {
            name: True for name in SCAN_OPTION_FIELDS if library_state.pop(name, False)}
        if worker_scan is not None:
            worker_scan.queued_job = None  # the scan has no job row yet: scan_status_check waits for it
    if worker_scan is None:
        _SCAN_EXECUTOR.submit(_refresh_library_worker, library_state, config, logger, force)
        return True
    try:
        # The worker's announcements take over the fields.
        worker_scan.queued_job = worker_scan.enqueue(force=force, scan_mode=scan_mode, **scan_options)
    except Exception:
        with _CACHE_LOCK:
            worker_scan.queued_job = 0
            library_state.update({"scan_in_progress": False, "scan_phase": "idle", "scan_mode": "idle",
                                  "scan_outcome": "failed", "last_error": "The scan could not be queued."})
        raise
    return True


def run_authoritative_cover_commit_for_state(
    library_state: dict[str, object],
    commit_action: Callable[[], object],
    *,
    should_supersede_scan: Callable[[object], bool] | None = None,
) -> object:
    """Commit under the runtime lock, superseding scans only for mutations.

    The caller still holds its database and folder locks here, and other
    threads hold the runtime lock across unbounded work (snapshot hydration,
    relation builds). Waiting is therefore bounded: on timeout nothing has
    committed and the caller's transaction rolls back.

    A scan in the worker is not superseded: its publication adopts covers chosen while it ran.
    """
    with _runtime_state_lock(COVER_COMMIT_RUNTIME_LOCK_WAIT_SECONDS):
        if library_state.get(SCAN_RUNS_IN_WORKER_KEY) is not None:
            return commit_action()
        interrupted_scan = bool(library_state.get("scan_in_progress"))
        interrupted_mode = str(library_state.get("scan_mode") or "background")
        result = commit_action()
        if should_supersede_scan is not None and not should_supersede_scan(result):
            return result
        library_state["scan_generation"] = int(
            library_state.get("scan_generation") or 0
        ) + 1
        library_state["scan_in_progress"] = False
        library_state["scan_mode"] = "idle"
        if interrupted_scan:
            library_state["scan_outcome"] = "cancelled"
        library_state["scan_current_path"] = ""
        library_state.pop("active_scan_preview_state", None)
        library_state.pop("scan_committed_generation", None)
        if interrupted_scan:
            library_state["cover_selection_interrupted_scan_mode"] = interrupted_mode
        return result


def take_cover_selection_interrupted_scan_mode_for_state(
    library_state: dict[str, object],
) -> str | None:
    with _CACHE_LOCK:
        value = str(
            library_state.pop("cover_selection_interrupted_scan_mode", "") or ""
        ).strip()
        if value == "manual_full_rescan":
            library_state["rescan_ignore_existing_cache"] = True
        return value or None


def cancel_background_refresh_for_state(library_state: dict[str, object]) -> bool:
    worker_scan = library_state.get(SCAN_RUNS_IN_WORKER_KEY)
    if worker_scan is not None and library_state.get("scan_in_progress"):
        # The worker stops its scan within a second; its announcement then reports the scan cancelled.
        worker_scan.cancel()
    with _CACHE_LOCK:
        if not library_state.get("scan_in_progress"):
            return False
        current_generation = int(library_state.get("scan_generation") or 0)
        if int(library_state.get("scan_committed_generation") or -1) == current_generation:
            return False
        library_state["scan_generation"] = current_generation + 1
        library_state["scan_in_progress"] = False
        library_state["scan_mode"] = "idle"
        library_state["scan_outcome"] = "cancelled"
        library_state["scan_current_path"] = ""
        library_state["scan_elapsed_seconds"] = 0.0
        library_state["scan_estimated_remaining_seconds"] = 0.0
        library_state["scan_files_per_second"] = 0.0
        library_state["scan_progress_samples"] = []
        library_state["scan_phase"] = "idle"
        # The automatic lookup started with this scan stops with it; a cover pass
        # the owner started keeps going.
        if library_state.get("covers_run_mode") == "background":
            cancel_cover_refresh(lambda: library_state)
        scan_publication = library_state.get(_SCAN_PUBLICATION_KEY)
    if scan_publication is not None:
        # Outside the lock, which the publication's commit holds: a publication still before its commit ends
        # its running statement; one that has committed is no longer bound and receives nothing.
        scan_publication.request()
    return True


def queue_root_change_scan_for_state(
    library_state: dict[str, object],
    config: dict[str, object],
    logger,
    root_identity: str,
) -> bool:
    """Queue one scan of roots saved while a scan runs; False when that scan has already ended."""
    try:
        mark_pending = getattr(select_scan_cache_adapter(config), "mark_root_change_pending", None)
        if callable(mark_pending):
            # Before queueing, so the publication that covers it can only ever clear it afterwards.
            mark_pending(root_identity)
    except Exception:
        logger.exception("Could not persist the saved root change; its scan stays queued in this process only.")
    with _CACHE_LOCK:
        if not library_state.get("scan_in_progress"):
            return False
        worker_scan = library_state.get(SCAN_RUNS_IN_WORKER_KEY)
        if worker_scan is None:
            library_state[QUEUED_ROOT_CHANGE_KEY] = root_identity
            return True
    # Worker mode: the forced scan waits in the queue behind the running one.
    worker_scan.enqueue(force=True, scan_mode=ROOT_CHANGE_SCAN_MODE)
    return True


def _start_queued_root_change_scan(library_state: dict[str, object], config: dict[str, object], logger) -> None:
    with _CACHE_LOCK:
        queued = library_state.get(QUEUED_ROOT_CHANGE_KEY)
        if not queued or library_state.get("scan_in_progress"):
            return
        if library_state.get("published_root_identity") == queued:
            del library_state[QUEUED_ROOT_CHANGE_KEY]
            return
    try:
        start_background_refresh_for_state(
            library_state, config, logger, force=True, scan_mode=ROOT_CHANGE_SCAN_MODE,
        )
    except Exception:
        # Shutdown closed the executor; the persisted flag starts this scan at the next start.
        logger.exception("Could not start the scan of the saved root change.")


def _refresh_library_worker(
    library_state: dict[str, object],
    config: dict[str, object],
    logger,
    force: bool,
    request_relation_catch_up: Callable[[], object] | None = None,
):
    try:
        refresh_library_for_state(
            library_state, config, logger, force=force, request_relation_catch_up=request_relation_catch_up,
        )
    finally:
        # Completed, failed or cancelled: the scan's cover lookup finishes what it has, and roots saved
        # during that scan still get theirs.
        close_scan_cover_lookup(library_state)
        _start_queued_root_change_scan(library_state, config, logger)
        # Albums the watcher added during the scan get their own cover lookup now (case 65).
        _submit_watcher_cover_refresh(library_state, config, logger)


def _library_inventory_ready(library_state: dict[str, object]) -> bool:
    return bool(
        library_state.get("albums")
        or library_state.get("scan_in_progress")
        or library_state.get("hydration_settled")
    )


def request_library_hydration_for_state(
    library_state: dict[str, object],
    config: dict[str, object],
    logger=None,
) -> bool:
    """Report whether the in-memory inventory is published.

    Interactive readers never hydrate the library: an unpublished inventory
    queues the single background hydration owner and the caller answers with
    a pending state. An attempt that completed without albums settles, and
    scans publish the inventory from then on; a failed attempt is retried by
    the first reader after the retry interval.
    """
    if _library_inventory_ready(library_state):
        return True
    with _HYDRATION_REQUEST_LOCK:
        if _library_inventory_ready(library_state):
            return True
        if library_state.get("hydrate_in_progress"):
            return False
        now = time.monotonic()
        attempted_at = library_state.get("hydration_attempted_at")
        if attempted_at is not None and now - attempted_at < _HYDRATION_RETRY_SECONDS:
            return False
        library_state["hydration_attempted_at"] = now
        library_state["hydrate_in_progress"] = True
    _HYDRATE_EXECUTOR.submit(
        _hydrate_library_state_worker,
        library_state,
        config,
        logger,
        ensure_relations=False,
        validate_cache=False,
    )
    return False


def _hydrate_library_state_worker(
    library_state: dict[str, object],
    config: dict[str, object],
    logger,
    ensure_relations: bool,
    validate_cache: bool,
    enable_prewarm: bool = True,
) -> None:
    settled = hydrated = False
    try:
        hydrated = hydrate_library_state_for_config(
            library_state,
            config,
            ensure_relations=ensure_relations,
            validate_cache=validate_cache,
            logger_for_prewarm=logger if enable_prewarm else None,
        )
        settled = True
    except Exception as exc:
        # A failed attempt stays unsettled so a reader queues a retry once the
        # retry interval has passed.
        library_state["last_error"] = str(exc)
        if logger is not None:
            if "runtime persistence adapter is unavailable" in str(exc):
                logger.warning("Background library hydration deferred: %s", exc)
            else:
                logger.exception("Background library hydration failed")
    finally:
        with _HYDRATION_REQUEST_LOCK:
            if settled:
                library_state["hydration_settled"] = True
            library_state["hydrate_in_progress"] = False


def _run_mbid_assertion_follow_up(logger, kwargs: dict[str, object], config: dict[str, object] | None = None) -> None:
    try:
        result = run_post_scan_artist_mbid_assertion_follow_up(**kwargs)
    except Exception:
        if logger is not None:
            logger.exception("Post-scan MBID assertion follow-up failed")
        return
    if config is not None and int((result or {}).get("artist_count") or 0):
        # Its upsert sets local_artists.name, which journals the artists' albums for relations (migration 0108).
        from music_app.services.gallery_projection_postgres import queue_journaled_relation_drain

        queue_journaled_relation_drain(config)
