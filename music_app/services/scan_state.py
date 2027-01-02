from __future__ import annotations

from music_app.services.log_history import resolve_media_host_history_scope

import time
from collections.abc import Mapping
from threading import Lock
from typing import Callable

from music_app.services.app_logging import log_app_event
from music_app.services.edit_state import rebuild_affected_albums_in_state
from music_app.services.foreground_requests import giving_the_interpreter_up
from music_app.services.gc_policy import without_full_passes
from music_app.services.library import build_albums_from_file_cache
from music_app.services.library_album_index import (
    LibraryAlbumIndex,
    merge_file_cache_entries,
    publish_library_albums,
)
from music_app.services.library_indexing import (
    ScanCancelled,
    finish_scan_stage,
    reset_scan_stage_timings,
    start_scan_stage,
)
from music_app.services.library_roots import library_root_cache_identity, pin_library_scan_roots
from music_app.services.library_watch_health import FORCED_FULL_SCAN_MODE
from music_app.services.local_cover_inventory import LocalCoverScanCheck
from music_app.services.progressive_scan_publication import ProgressiveScanPublisher, contiguous_revision
from music_app.services.musicbrainz_enrichment_triggers import schedule_after_scan
from music_app.services.scan_cache_persistence import (
    ScanCacheInventorySuperseded,
    ScanCachePublicationSuperseded,
    TARGETED_TAG_EDIT_FIELDS,
    select_scan_cache_adapter,
    ScanCacheReadStopped,
    stoppable_snapshot_read,
)
from music_app.services.separate_releases import load_separate_release_keys


def album_key_snapshot(albums) -> set[str]:
    return {
        str(getattr(album, "key", "") or "")
        for album in (albums or [])
        if str(getattr(album, "key", "") or "")
    }


# In a state just loaded from Postgres for one scan: what `stored_library_revisions` said before that load.
LOADED_REVISIONS_KEY = "_loaded_library_revisions"


def _scan_cache_adapter(config: dict[str, object]):
    return select_scan_cache_adapter(config)


def _stored_revisions(adapter) -> tuple[int | None, int | None]:
    """The cover and the inventory revision; None where the adapter keeps none."""
    cover, inventory = (getattr(adapter, name, None) for name in (
        "load_cover_mutation_revision", "load_inventory_mutation_revision"))
    return int(cover()) if callable(cover) else None, int(inventory()) if callable(inventory) else None


def stored_library_revisions(config: dict[str, object]) -> tuple[str, int | None, int | None]:
    """What the stored library's files and covers are at: unchanged, a library loaded after this is the stored one."""
    return library_root_cache_identity(config), *_stored_revisions(_scan_cache_adapter(config))


_ACTIVE_SCAN_PREVIEW_KEY = "active_scan_preview_state"
# The identity of roots saved while a scan ran; one scan of them starts when that scan ends.
QUEUED_ROOT_CHANGE_KEY = "queued_root_change"
_SCAN_PREVIEW_BROWSE_FIELDS = (
    "file_cache",
    "albums",
    "separate_release_keys",
)
_REQUEST_LOCAL_RELATION_CACHE_FIELDS = (
    "casefold_alias_to_canonical",
    "casefold_canonical_to_aliases",
)


def _build_scan_browse_snapshot(
    publication_state: Mapping[str, object],
) -> dict[str, object]:
    file_cache = publication_state.get("file_cache")
    albums = publication_state.get("albums")
    separate_release_keys = publication_state.get("separate_release_keys")
    return {
        "file_cache": {} if file_cache is None else file_cache,
        "albums": [] if albums is None else albums,
        "separate_release_keys": (
            set() if separate_release_keys is None else separate_release_keys
        ),
    }


def resolve_active_scan_browse_state(
    library_state: dict[str, object],
) -> dict[str, object]:
    if not library_state.get("scan_in_progress"):
        return library_state

    preview = library_state.get(_ACTIVE_SCAN_PREVIEW_KEY)
    if not isinstance(preview, Mapping):
        return library_state
    if int(preview.get("scan_generation") or 0) != int(
        library_state.get("scan_generation") or 0
    ):
        return library_state
    if not isinstance(preview.get("publication_state"), Mapping):
        return library_state

    browse_snapshot = preview.get("browse_snapshot")
    if not isinstance(browse_snapshot, Mapping) or any(
        field not in browse_snapshot for field in _SCAN_PREVIEW_BROWSE_FIELDS
    ):
        return library_state

    resolved_state = dict(library_state)
    resolved_state.pop(_ACTIVE_SCAN_PREVIEW_KEY, None)
    for field in _SCAN_PREVIEW_BROWSE_FIELDS:
        resolved_state[field] = browse_snapshot[field]

    relation_views = library_state.get("relation_views")
    if isinstance(relation_views, Mapping):
        request_relation_views = dict(relation_views)
        for field in _REQUEST_LOCAL_RELATION_CACHE_FIELDS:
            request_relation_views.pop(field, None)
        resolved_state["relation_views"] = request_relation_views
    return resolved_state


def _preview_matches_scan(
    library_state: dict[str, object],
    *,
    scan_generation: int,
    publication_state: dict[str, object],
) -> bool:
    preview = library_state.get(_ACTIVE_SCAN_PREVIEW_KEY)
    return (
        isinstance(preview, Mapping)
        and int(preview.get("scan_generation") or 0) == scan_generation
        and preview.get("publication_state") is publication_state
    )


def _clear_matching_scan_preview(
    library_state: dict[str, object],
    *,
    scan_generation: int,
    publication_state: dict[str, object],
) -> None:
    if _preview_matches_scan(
        library_state,
        scan_generation=scan_generation,
        publication_state=publication_state,
    ):
        library_state.pop(_ACTIVE_SCAN_PREVIEW_KEY, None)


def finalize_post_scan_actions(
    library_state: dict[str, object],
    *,
    config: dict[str, object],
    logger,
    previous_album_keys: set[str],
    start_manual_cover_refresh: Callable[..., dict[str, object]],
    start_background_cover_refresh: Callable[..., None],
    finish_scan_cover_lookup: Callable[[list[object]], None] | None = None,
) -> None:
    pending_cover_refresh = bool(library_state.get("pending_cover_refresh_after_scan"))
    pending_cover_force_search = bool(library_state.get("pending_cover_refresh_force_search"))
    if pending_cover_refresh:
        library_state["pending_cover_refresh_after_scan"] = False
        library_state["pending_cover_refresh_force_search"] = False
        log_app_event(
            config,
            logger,
            "Cover art refresh queued after indexing",
            level="info",
            reason="pending_manual_cover_refresh",
            force_search=pending_cover_force_search,
        )
        start_manual_cover_refresh(force_search=pending_cover_force_search)
        return

    # The albums this scan added join the cover lookup the scan started with (on a first scan that is every
    # album), which searches them now instead of at the next scan (owner, 2026-12-04); handing them over ends
    # the scan's part, so the lookup carries on as the cover phase without a gap.
    added_albums = [
        album for album in library_state.get("albums") or []
        if str(getattr(album, "key", "") or "") and str(album.key) not in previous_album_keys
    ]
    if added_albums:
        log_app_event(
            config,
            logger,
            "Cover art refresh queued after indexing",
            level="info",
            added_album_count=len(added_albums),
        )
    if finish_scan_cover_lookup is not None:
        finish_scan_cover_lookup(added_albums)


# A full scan of a slow library can take hours; any watcher or tag-edit
# publication meanwhile used to discard the whole scan (sandbox2 2026-11-05).
_SUPERSEDED_SCAN_REPUBLISH_ATTEMPTS = 5
_SUPERSEDED_SCAN_CLOCK_MARGIN_SECONDS = 60.0


def _published_entry_is_newer(published: object, scanned: object, at_start: object = None) -> bool:
    if not isinstance(scanned, dict):
        return True
    if not isinstance(published, dict):
        return False

    def version(entry: dict) -> int:
        value = entry.get("metadata_schema_version")
        return value if isinstance(value, int) and not isinstance(value, bool) else 0

    if version(published) < version(scanned):
        return False
    try:
        published_time, scanned_time = float(published.get("mtime") or 0), float(scanned.get("mtime") or 0)
    except (TypeError, ValueError):
        return False
    if published_time != scanned_time or not isinstance(at_start, dict):
        return published_time > scanned_time
    # Equal times say nothing: a drive can keep them to the second or two. A tag changed in the record since the
    # scan began was saved meanwhile; a record nobody touched gives way, so a Full Rescan repairs it.
    for field in TARGETED_TAG_EDIT_FIELDS:
        # The plain comparison first: it settles nearly every song of a Full Rescan, which holds the save lock here.
        if published.get(field) != scanned.get(field) and _tag_text(published, field) not in (
            _tag_text(at_start, field), _tag_text(scanned, field)
        ):
            return True
    return False


def _tag_text(entry: dict, field: str) -> str:
    return str(entry.get(field) or "").strip()


def _entries_saved_since(
    live: Mapping[str, dict[str, object]],
    at_start: Mapping[str, dict[str, object]],
    loaded: Mapping[str, dict[str, object]],
) -> dict[str, dict[str, object]]:
    """The live entries a save replaced after a scan took its copy `at_start` and that are newer than the stored
    library it `loaded`: publishing that library would put the older tags back until the scan's end."""
    return {
        path: entry for path, entry in live.items()
        if entry is not at_start.get(path)
        and _published_entry_is_newer(entry, loaded.get(path), at_start.get(path))
    }


def publish_scan_folders(
    publish_folders: Callable[..., dict[str, object]],
    root_id: str,
    entries: dict[str, dict[str, object]],
    expected_cover_mutation_revision: int | None,
    *,
    at_start: Mapping[str, dict[str, object]] | None = None,
) -> dict[str, object]:
    """One progressive scan batch, published under the inventory lock.

    Newer publications of these files win over the scan's older read (FTC-TAGS-061), and so do covers saved
    since the scan began (`expected_cover_mutation_revision`): the cover lookup runs during scans (P9-CI-033).
    """
    return publish_folders(
        root_id=root_id,
        active_file_entries=entries,
        rebase_under_lock=lambda latest: _without_newer_publications(entries, latest, at_start),
        expected_cover_mutation_revision=expected_cover_mutation_revision,
        caller="scan_batch",
    )


def _adopt_saves_made_meanwhile(
    adapter,
    publication_state: dict[str, object],
    *,
    since: float,
    inventory_revision: int | None,
    cover_revision: int | None,
    separate_release_keys,
) -> None:
    """What was saved while a first scan ran is stored already, and its batches left it alone; the scan's own copy,
    which becomes this process's library, takes it too. Asked after the scan's end, which saves pass as well; that end
    advances the inventory revision once itself. Nothing is read where nobody saved anything."""
    if inventory_revision is not None and int(adapter.load_inventory_mutation_revision()) != inventory_revision + 1:
        _merge_newer_published_inventory(
            adapter, publication_state, since=since, separate_release_keys=separate_release_keys)
    if cover_revision is not None and int(adapter.load_cover_mutation_revision()) != cover_revision:
        _adopt_newer_cover_selections(
            adapter, publication_state, since_revision=cover_revision, separate_release_keys=separate_release_keys)


def _stores_no_file(adapter, logger) -> bool:
    """Whether the library stores no file at all, a missing one included. An empty scan cache does not say so: after
    a change of the library's folders, or a first scan that was interrupted, files are stored that only a scan's
    whole publication settles."""
    stores_any_file = getattr(adapter, "stores_any_file", None)
    if not callable(stores_any_file):
        return False
    try:
        return not stores_any_file()
    except Exception:
        logger.exception("Could not read whether the library stores any file; its scan publishes in full.")
        return False


def _without_newer_publications(
    scanned: Mapping[str, dict[str, object]],
    latest: Mapping[str, object],
    at_start: Mapping[str, dict[str, object]] | None = None,
) -> dict[str, dict[str, object]]:
    """The scanned entries no other publication rewrote after the scan read them.

    A progressive batch publishes a folder up to seconds after reading it: a tag edit saved in between wrote
    newer tags (and a later mtime), which the batch's older read must not put back (FTC-TAGS-061). ``at_start`` is
    the library as the scan began with it; it decides at equal times.
    """
    return {
        path: entry for path, entry in scanned.items()
        if not _published_entry_is_newer(latest.get(path), entry, (at_start or {}).get(path))
    }


def _merge_newer_published_inventory(
    adapter,
    publication_state: dict[str, object],
    *,
    since: float,
    separate_release_keys,
    at_start: Mapping[str, dict[str, object]] | None = None,
) -> int | None:
    """Adopt files other publications genuinely changed after the scan read them.

    A publication's row counts as newer only for a file the scan did not see
    or one whose mtime is later than the scan's read (a watcher or tag edit
    rewrote it). A save that rewrote stored rows also refreshes last_seen, so
    publication time alone proves nothing: adopting by it put stale v2 rows
    over a repair scan's fresh reads (sandbox2 2026-11-05).
    """
    load_revision = getattr(adapter, "load_inventory_mutation_revision", None)
    load_published = getattr(adapter, "load_inventory_published_since", None)
    if not callable(load_revision) or not callable(load_published):
        return None
    # Read the revision first: a change after it supersedes the retry again.
    revision = int(load_revision())
    published, removed = load_published(since)
    load_removed = getattr(adapter, "load_removed_unpublished_paths", None)
    if callable(load_removed):
        removed = set(removed) | load_removed(publication_state.get("file_cache") or {})
    file_cache = {
        path: entry
        for path, entry in dict(publication_state.get("file_cache") or {}).items()
        if path not in removed
    }
    file_cache.update({
        path: entry for path, entry in published.items()
        if _published_entry_is_newer(entry, file_cache.get(path), (at_start or {}).get(path))
    })
    publication_state["file_cache"] = file_cache
    publication_state["albums"] = build_albums_from_file_cache(
        file_cache, set(separate_release_keys or set()),
    )
    return revision


def _adopt_newer_cover_selections(
    adapter,
    publication_state: dict[str, object],
    *,
    since_revision: int,
    separate_release_keys,
) -> int | None:
    """A cover a user (or a cover run) set while the scan ran wins over what the scan read (owner, 2026-12-01).

    Only the albums whose cover changed after the scan's revision are read, by their indexed change rows, and only
    their cover fields replace the scanned ones. The scan then publishes everything else it found.
    """
    load_changes = getattr(adapter, "load_cover_changes_since", None)
    if not callable(load_changes):
        return None
    revision, changes = load_changes(since_revision)
    file_cache = dict(publication_state.get("file_cache") or {})
    for path, cover in changes.items():
        entry = file_cache.get(path)
        if isinstance(entry, dict):
            adopted = {**entry, **{field: value for field, value in cover.items() if value is not None}}
            for field, value in cover.items():
                if value is None:
                    adopted.pop(field, None)
            file_cache[path] = adopted
    publication_state["file_cache"] = file_cache
    publication_state["albums"] = build_albums_from_file_cache(
        file_cache, set(separate_release_keys or set()),
    )
    return int(revision)


@giving_the_interpreter_up()
def refresh_library_state(
    library_state: dict[str, object],
    *,
    config: dict[str, object],
    logger,
    force: bool,
    cache_lock: Lock,
    scan_music_incremental: Callable[..., tuple[dict[str, dict[str, object]], float]],
    refresh_relation_views: Callable[..., None],
    finish_quick_scan: Callable[..., None] | None = None,
    start_manual_cover_refresh: Callable[..., dict[str, object]],
    start_background_cover_refresh: Callable[..., None],
    finish_scan_cover_lookup: Callable[[list[object]], None] | None = None,
    queue_problematic_albums_prewarm: Callable[[], None] | None = None,
    queue_utility_rules_prewarm: Callable[[], None] | None = None,
    queue_mbid_assertion_follow_up: Callable[..., object] | None = None,
    queue_musicbrainz_enrichment: object | None = None,
    recover_library_watch_health: Callable[..., int] | None = None,
    request_relation_catch_up: Callable[[], object] | None = None,
) -> None:
    """``request_relation_catch_up`` (the Postgres runtime): relations a scan finds missing or stale are handed,
    without waiting, to the owner that already repairs them (start-up readiness, its retry, or the keyed
    reconciliation), and the scan publishes only what it changed. A scan never rebuilds every relation itself;
    only a Full Rescan's final publication does, as the user asked for it (owner, 2026-12-04)."""
    history_scope = resolve_media_host_history_scope(config)

    relations_handed_off = False

    def repair_stale_relations(**options: object) -> None:
        nonlocal relations_handed_off
        if request_relation_catch_up is not None:
            request_relation_catch_up()
            relations_handed_off = True
        else:
            refresh_relation_views(**options)

    cfg = config
    log_app_event(cfg, logger, "Library indexing started", level="info", force=force)

    def _can_skip_scan_with_cache(last_scan_value: float, file_cache_value: dict[str, object]) -> bool:
        if force:
            return False
        if not file_cache_value:
            return False
        if not last_scan_value:
            return False
        if cache_max_age <= 0:
            return True
        cache_age = time.time() - last_scan_value
        return cache_age < cache_max_age

    scan_separate_release_keys = load_separate_release_keys(cfg)
    # One settings read: every walk, load and publication of this run uses these roots and this identity.
    scan_roots, root_identity = pin_library_scan_roots(cfg)
    with cache_lock:
        library_state["scan_root_identity"] = root_identity
        library_state.pop("published_root_identity", None)
        requested_scan_mode = str(
            library_state.get("scan_mode") or "background"
        )
        scan_started_at = time.time()
        reset_scan_stage_timings(library_state)
        library_state["scan_generation"] = int(library_state.get("scan_generation") or 0) + 1
        scan_generation = int(library_state.get("scan_generation") or 0)
        library_state["last_error"] = None
        library_state["scan_outcome"] = "running"
        library_state["_file_error_history_counts"] = {}
        cache_max_age = cfg["CACHE_MAX_AGE_SECONDS"]
        scan_cache_adapter = _scan_cache_adapter(cfg)
        loaded_revisions = library_state.pop(LOADED_REVISIONS_KEY, None)
        existing_cache = dict(library_state.get("file_cache") or {})
        previous_album_keys = album_key_snapshot(library_state.get("albums", []))
        previous_albums = list(library_state.get("albums") or [])
        last_scan = float(library_state.get("last_scan") or 0.0)
        projection_explicitly_stale = (
            library_state.get("relation_projection_ready") is False
            and library_state.get("relation_projection_rebuild_reason") != "not_checked"
        )
        relations_need_refresh = (
            not library_state.get("relation_views", {}).get("artists")
            or projection_explicitly_stale
        )
        if _can_skip_scan_with_cache(last_scan, existing_cache):
            library_state["separate_release_keys"] = scan_separate_release_keys
            library_state["scan_in_progress"] = False
            library_state["scan_current_path"] = ""
            library_state["scan_phase"] = "idle"
            library_state["scan_mode"] = "idle"
            library_state["scan_outcome"] = "completed"
            log_app_event(cfg, logger, "Library indexing skipped", level="info", reason="cache_fresh")
            should_refresh_relations = relations_need_refresh
            skip_scan = True
            ignore_existing_cache = False
        else:
            should_refresh_relations = False
            skip_scan = False
            library_state["scan_in_progress"] = True
            scan_started_at = time.time()
            library_state["scan_started_at"] = scan_started_at
            ignore_existing_cache = bool(library_state.pop("rescan_ignore_existing_cache", False))

    if skip_scan:
        if should_refresh_relations:
            try:
                repair_stale_relations(expected_scan_generation=scan_generation)
            except ScanCancelled:
                return
        if queue_problematic_albums_prewarm is not None and library_state.get("albums") and library_state.get("file_cache"):
            queue_problematic_albums_prewarm()
        if queue_utility_rules_prewarm is not None and library_state.get("albums") and library_state.get("file_cache"):
            queue_utility_rules_prewarm()
        return

    expected_cover_mutation_revision, expected_inventory_mutation_revision = _stored_revisions(scan_cache_adapter)
    relations_refreshed_from_disk = False
    # A state loaded for this scan (the worker's) is read again only if something was published since that load;
    # the scan then starts from the new read, whatever its scan time says.
    published_since_load = loaded_revisions is not None and loaded_revisions != (
        str(root_identity), expected_cover_mutation_revision, expected_inventory_mutation_revision)
    file_cache, disk_last_scan, disk_relation_views, disk_relations_last_built, disk_error = {}, 0.0, {}, 0.0, None
    if loaded_revisions is None or published_since_load or not existing_cache:
        snapshot_started_at = time.perf_counter()
        try:
            # A scan cancelled during this read (a Cancel, a stopping worker) leaves it at its next pause.
            with without_full_passes(), stoppable_snapshot_read(
                    lambda: int(library_state.get("scan_generation") or 0) != scan_generation):
                file_cache, disk_last_scan, disk_relation_views, disk_relations_last_built, disk_error = (
                    scan_cache_adapter.load_snapshot(root_identity))
        except ScanCacheReadStopped:
            return  # as the generation check below returns once the read is over
        logger.info("Library scan cache loaded file_count=%d elapsed_ms=%.1f", len(file_cache or {}),
                    (time.perf_counter() - snapshot_started_at) * 1000)
    if disk_error:
        with cache_lock:
            if int(library_state.get("scan_generation") or 0) == scan_generation:
                library_state["last_error"] = disk_error
        log_app_event(
            cfg,
            logger,
            "Library scan cache load failed",
            level="error",
            history=True,
            error=disk_error,
            scan_generation=scan_generation,
         history_scope=history_scope)

    # Asked once, before the first batch: a library that stores no file yet has nothing a scan could miss.
    first_scan = (not ignore_existing_cache and not existing_cache and not file_cache and not disk_error
                  and _stores_no_file(scan_cache_adapter, logger))
    library_at_start = existing_cache
    if file_cache and (not existing_cache or published_since_load or disk_last_scan > last_scan):
        library_at_start = dict(file_cache)  # its own copy: below it becomes the live library, which saves write into
        albums_started_at = time.perf_counter()
        with without_full_passes():
            rebuilt_albums = build_albums_from_file_cache(file_cache, set(scan_separate_release_keys or set()))
        logger.info("Library scan cache grouped album_count=%d elapsed_ms=%.1f", len(rebuilt_albums),
                    (time.perf_counter() - albums_started_at) * 1000)
        previous_album_keys = album_key_snapshot(rebuilt_albums)
        # Before the lock, which requests take: nobody else holds this list yet.
        rebuilt_index = LibraryAlbumIndex(rebuilt_albums, pausing=True)
        with cache_lock:
            if int(library_state.get("scan_generation") or 0) == scan_generation:
                saved = _entries_saved_since(library_state.get("file_cache") or {}, existing_cache, file_cache)
                library_state["file_cache"] = file_cache
                library_state["last_scan"] = disk_last_scan
                publish_library_albums(library_state, rebuilt_albums, index=rebuilt_index)
                if saved:
                    replaced = {path: file_cache[path] for path in saved if path in file_cache}
                    file_cache = merge_file_cache_entries(library_state, saved)
                    rebuild_affected_albums_in_state(
                        library_state, replaced, file_cache, set(saved), set(scan_separate_release_keys or ()))
                if disk_relation_views:
                    library_state["relation_views"] = disk_relation_views
                if disk_relations_last_built:
                    library_state["relations_last_built"] = disk_relations_last_built
                from music_app.services.problematic_albums import invalidate_problematic_albums_payload_cache
                from music_app.services.utility_rules import invalidate_utility_rules_payload_cache
                invalidate_problematic_albums_payload_cache(library_state)
                invalidate_utility_rules_payload_cache(library_state)
        with cache_lock:
            generation_is_current = (
                int(library_state.get("scan_generation") or 0) == scan_generation
            )
        if not generation_is_current:
            return
        if (
            disk_relation_views.get("artists")
            and not projection_explicitly_stale
        ):
            relations_refreshed_from_disk = True
        else:
            try:
                repair_stale_relations(
                    expected_scan_generation=scan_generation,
                )
            except ScanCancelled:
                return
            relations_refreshed_from_disk = True
        existing_cache = file_cache
        last_scan = disk_last_scan
    if _can_skip_scan_with_cache(last_scan, existing_cache):
        with cache_lock:
            if int(library_state.get("scan_generation") or 0) == scan_generation:
                library_state["separate_release_keys"] = scan_separate_release_keys
                library_state["scan_in_progress"] = False
                library_state["scan_current_path"] = ""
                library_state["scan_phase"] = "idle"
                library_state["scan_mode"] = "idle"
                library_state["scan_outcome"] = "completed"
        log_app_event(
            cfg,
            logger,
            "Library indexing skipped",
            level="info",
            reason="cache_fresh_on_disk",
        )
        if relations_need_refresh and not relations_refreshed_from_disk:
            try:
                repair_stale_relations(expected_scan_generation=scan_generation)
            except ScanCancelled:
                return
        if queue_problematic_albums_prewarm is not None and library_state.get("albums") and library_state.get("file_cache"):
            queue_problematic_albums_prewarm()
        if queue_utility_rules_prewarm is not None and library_state.get("albums") and library_state.get("file_cache"):
            queue_utility_rules_prewarm()
        return

    # The scan's one cover lookup runs alongside it, from the library as saved, and takes the albums the scan
    # adds; a cover it saves meanwhile is kept by this scan's save (save_snapshot).
    start_background_cover_refresh(scan_generation=scan_generation)
    with cache_lock:
        if (
            int(library_state.get("scan_generation") or 0) != scan_generation
            or not library_state.get("scan_in_progress")
        ):
            return
        current_authoritative_albums = library_state.get("albums")
        publication_state = {
            "file_cache": existing_cache,
            "last_scan": last_scan,
            "separate_release_keys": scan_separate_release_keys,
            "albums": (
                []
                if current_authoritative_albums is None
                else current_authoritative_albums
            ),
            "last_error": library_state.get("last_error"),
            "scan_library_roots": scan_roots,
            "scan_root_identity": root_identity,
        }
        library_state[_ACTIVE_SCAN_PREVIEW_KEY] = {
            "scan_generation": scan_generation,
            "publication_state": publication_state,
            "browse_snapshot": _build_scan_browse_snapshot(publication_state),
        }

    def publish_current_browse_snapshot() -> None:
        with cache_lock:
            if (
                int(library_state.get("scan_generation") or 0) != scan_generation
                or not library_state.get("scan_in_progress")
                or not _preview_matches_scan(
                    library_state,
                    scan_generation=scan_generation,
                    publication_state=publication_state,
                )
            ):
                raise ScanCancelled("Library indexing cancelled")
            preview = library_state.get(_ACTIVE_SCAN_PREVIEW_KEY)
            if not isinstance(preview, dict):
                raise ScanCancelled("Library indexing cancelled")
            preview["browse_snapshot"] = _build_scan_browse_snapshot(
                publication_state
            )

    local_cover_inventory = cfg.get("_LOCAL_COVER_INVENTORY")
    cover_check = None
    if local_cover_inventory is not None:
        load_checked_at = getattr(scan_cache_adapter, "load_cover_inventory_checked_at", None)
        try:
            checked_at = load_checked_at() if callable(load_checked_at) else {}
        except Exception:
            # The scan still runs, on changed tracks alone.
            logger.exception("Could not read when the cover inventory was last checked.")
            checked_at = None
        cover_check = LocalCoverScanCheck(scan_started_at, checked_at, full_rescan=ignore_existing_cache)
        publication_state["cover_inventory_check"] = cover_check

    publication_state["_load_known_cue_sheets"] = getattr(scan_cache_adapter, "load_active_cue_sheets", None)

    # Albums publish as their folders finish reading; the final publication
    # below then writes only what the batches did not, plus stale-marking.
    publish_folders = getattr(scan_cache_adapter, "persist_targeted_inventory_mutation", None)

    def publish_batch(root_id, entries):
        if library_state.get(QUEUED_ROOT_CHANGE_KEY):
            # A batch carries no identity: once the roots changed, the queued scan publishes instead.
            return {}
        result = publish_scan_folders(
            publish_folders, root_id, entries, expected_cover_mutation_revision, at_start=library_at_start)
        revision = int((result or {}).get("inventory_mutation_revision") or 0)
        with cache_lock:
            # Status carries the live revision: open pages refresh the published albums while the scan still reads.
            if revision > int(library_state.get("inventory_mutation_revision") or 0):
                library_state["inventory_mutation_revision"] = revision
        return result

    progressive_publisher = (
        ProgressiveScanPublisher(
            publish_batch,
            logger=logger,
        ).start()
        if callable(publish_folders) else None
    )
    scan_completed_successfully = False
    try:
        try:
            new_file_cache, new_last_scan = scan_music_incremental(
                use_existing_cache=not ignore_existing_cache,
                expected_scan_generation=scan_generation,
                publication_state=publication_state,
                publish_partial_snapshot=publish_current_browse_snapshot,
                **({"on_entries_ready": progressive_publisher.submit} if progressive_publisher else {}),
            )
        except BaseException:
            if progressive_publisher is not None:
                progressive_publisher.close(cancel=True)
            raise
        if progressive_publisher is not None:
            progressive_publisher.close()
            # A failed batch is published again here, once. The final publication writes only what differs from
            # the stored rows, so it would not redo a batch whose files read the same as before: a publication
            # that cannot write (FTC-OPS-003G, a revoked privilege) fails the scan here instead of being lost.
            for root_id, entries in progressive_publisher.failed:
                result = publish_batch(root_id, entries)
                revision = int((result or {}).get("inventory_mutation_revision") or 0)
                if revision:
                    progressive_publisher.revisions.append(revision)
            # The scan's own batches advanced the revision; another writer's
            # interleaved commit still supersedes the final publication.
            expected_inventory_mutation_revision, _ = contiguous_revision(
                expected_inventory_mutation_revision, progressive_publisher.revisions,
            )
            library_state["scan_progressive_publication"] = {
                "batches": len(progressive_publisher.batches),
                "failed_batches": progressive_publisher.failed_batches,
                "first_published_at": progressive_publisher.first_published_at,
                "max_batch_seconds": max((batch["seconds"] for batch in progressive_publisher.batches), default=0.0),
            }
        # A quick scan (the status button: cached entries, no Full Rescan) publishes only what changed (owner,
        # 2026-12-01): its batches wrote each folder with a file whose stat changed or that the folder cover rule
        # changed, and its end only marks the files it no longer found. A new library's first scan ends the same way:
        # its batches wrote every folder. Writing them all once more held every save for the length of that write.
        ends_as_first_scan = first_scan and not projection_explicitly_stale  # stale relations are rebuilt whole
        quick_publication = bool(
            finish_quick_scan is not None and progressive_publisher is not None and (existing_cache or ends_as_first_scan)
            and not ignore_existing_cache and requested_scan_mode != "manual_full_rescan"
            # Stale relations go to their owner (below), not into a full publication of this scan.
            and (not relations_need_refresh or request_relation_catch_up is not None)
            # Batches skipped for a queued root change published nothing: the queued scan publishes in full.
            and not library_state.get(QUEUED_ROOT_CHANGE_KEY)
        )
        new_separate_release_keys = load_separate_release_keys(cfg)
        # The walk's last step built these albums from this cache with the scan's keys; a whole-library build is
        # about a minute at 160k files, so it runs again only when the separate releases changed meanwhile.
        rebuilt_albums = (
            publication_state["albums"]
            if set(new_separate_release_keys or ()) == set(scan_separate_release_keys or ())
            and publication_state.get("file_cache") == new_file_cache
            else build_albums_from_file_cache(new_file_cache, set(new_separate_release_keys or set()))
        )
        with cache_lock:
            generation_is_current = (
                int(library_state.get("scan_generation") or 0) == scan_generation
            )
        if not generation_is_current:
            return
        publication_state.update({
            "file_cache": new_file_cache,
            "last_scan": new_last_scan,
            "separate_release_keys": new_separate_release_keys,
            "last_error": None,
            # A root left unchanged as incomplete still needs its repair.
            "scan_metadata_repair_required": bool(publication_state.get("scan_incomplete_root_ids")),
        })
        if rebuilt_albums is not publication_state.get("albums"):
            # The walk already published these albums and their index (about 0.8 s of work at 160k files).
            publish_library_albums(publication_state, rebuilt_albums,
                                   index=LibraryAlbumIndex(rebuilt_albums, pausing=True))
        publish_current_browse_snapshot()
        with cache_lock:
            if int(library_state.get("scan_generation") or 0) == scan_generation:
                library_state["scan_phase"] = "finalizing"
                start_scan_stage(library_state, "relations")
        readable_root_ids = (
            set(publication_state.get("observed_library_root_ids") or ())
            - set(publication_state.get("scan_incomplete_root_ids") or ())
        )
        if cover_check is not None:
            del publication_state["cover_inventory_check"]
            # Before publishing: a failed invalidation must not advance its roots' check times.
            publication_state["cover_inventory_checked_at"] = cover_check.apply(
                local_cover_inventory,
                previous=existing_cache,
                scanned=new_file_cache,
                readable_root_ids=readable_root_ids,
            )
        if quick_publication:
            finish_quick_scan(
                expected_scan_generation=scan_generation,
                publication_state=publication_state,
                previous_file_cache=existing_cache,
                first_scan=ends_as_first_scan,
            )
            if ends_as_first_scan:
                _adopt_saves_made_meanwhile(
                    scan_cache_adapter, publication_state,
                    since=scan_started_at - _SUPERSEDED_SCAN_CLOCK_MARGIN_SECONDS,
                    inventory_revision=expected_inventory_mutation_revision,
                    cover_revision=expected_cover_mutation_revision,
                    separate_release_keys=new_separate_release_keys,
                )
                rebuilt_albums = publication_state["albums"]
                new_file_cache = publication_state["file_cache"]
            # A quick scan with stale relations runs only with their owner to hand them to (the gate above), once
            # per scan: an owner already handed them (a newer disk snapshot) has them, and its state has moved on.
            if relations_need_refresh and not relations_handed_off:
                request_relation_catch_up()
        else:
            relation_refresh_options: dict[str, object] = {
                "final_scan_publication": True,
                "expected_scan_generation": scan_generation,
                "publication_state": publication_state,
            }
            if expected_cover_mutation_revision is not None:
                relation_refresh_options["expected_cover_mutation_revision"] = (
                    expected_cover_mutation_revision
                )
            if expected_inventory_mutation_revision is not None:
                relation_refresh_options["expected_inventory_mutation_revision"] = (
                    expected_inventory_mutation_revision
                )
            publication_started_at = time.perf_counter()
            for republish_attempt in range(_SUPERSEDED_SCAN_REPUBLISH_ATTEMPTS + 1):
                try:
                    refresh_relation_views(**relation_refresh_options)
                    logger.info("Library scan published elapsed_ms=%.1f",
                                (time.perf_counter() - publication_started_at) * 1000)
                    break
                except ScanCacheInventorySuperseded:
                    if republish_attempt == _SUPERSEDED_SCAN_REPUBLISH_ATTEMPTS:
                        raise
                    revision = _merge_newer_published_inventory(
                        scan_cache_adapter,
                        publication_state,
                        since=scan_started_at - _SUPERSEDED_SCAN_CLOCK_MARGIN_SECONDS,
                        separate_release_keys=new_separate_release_keys,
                        at_start=library_at_start,
                    )
                    if revision is None:
                        raise
                    relation_refresh_options["expected_inventory_mutation_revision"] = revision
                    rebuilt_albums = publication_state["albums"]
                    new_file_cache = publication_state["file_cache"]
                    log_app_event(
                        cfg, logger,
                        "Library scan republishing over newer watcher or tag-edit changes",
                        level="info", attempt=republish_attempt + 1,
                    )
                except ScanCachePublicationSuperseded:
                    prepared_revision = relation_refresh_options.get("expected_cover_mutation_revision")
                    if republish_attempt == _SUPERSEDED_SCAN_REPUBLISH_ATTEMPTS or prepared_revision is None:
                        raise
                    revision = _adopt_newer_cover_selections(
                        scan_cache_adapter,
                        publication_state,
                        since_revision=int(prepared_revision),
                        separate_release_keys=new_separate_release_keys,
                    )
                    if revision is None:
                        raise
                    relation_refresh_options["expected_cover_mutation_revision"] = revision
                    rebuilt_albums = publication_state["albums"]
                    new_file_cache = publication_state["file_cache"]
                    log_app_event(
                        cfg, logger,
                        "Library scan republishing with covers chosen while it ran",
                        level="info", attempt=republish_attempt + 1,
                    )
        publication_state.pop("cover_inventory_checked_at", None)
        publication_state.pop("scan_library_roots", None)
        publication_state.pop("_known_cue_sheets", None)
        with cache_lock:
            library_state["published_root_identity"] = root_identity
        if ignore_existing_cache and local_cover_inventory is not None:
            # An unreadable root is unavailable storage: its stored folders stay.
            # The walk names its roots as text, whatever type the settings stored.
            local_cover_inventory.rescan(
                [root["path"] for root in scan_roots if str(root.get("id") or "").strip() in readable_root_ids],
                configured=[root["path"] for root in scan_roots],
            )
        finish_scan_stage(library_state, "relations")
        library_state["scan_elapsed_seconds"] = max(0.0, time.time() - scan_started_at)
        with cache_lock:
            generation_is_current = (
                int(library_state.get("scan_generation") or 0) == scan_generation
            )
            if generation_is_current:
                library_state.update(publication_state)
                _clear_matching_scan_preview(
                    library_state,
                    scan_generation=scan_generation,
                    publication_state=publication_state,
                )
                from music_app.services.problematic_albums import invalidate_problematic_albums_payload_cache
                from music_app.services.utility_rules import invalidate_utility_rules_payload_cache
                invalidate_problematic_albums_payload_cache(library_state)
                invalidate_utility_rules_payload_cache(library_state)
        if not generation_is_current:
            return
        log_app_event(
            cfg,
            logger,
            "Library indexing completed",
            level="info",
            file_count=len(new_file_cache),
            album_count=len(rebuilt_albums),
            elapsed_seconds=round(time.time() - scan_started_at, 1),
        )
        if queue_problematic_albums_prewarm is not None and library_state.get("albums") and library_state.get("file_cache"):
            queue_problematic_albums_prewarm()
        if queue_utility_rules_prewarm is not None and library_state.get("albums") and library_state.get("file_cache"):
            queue_utility_rules_prewarm()
        scan_completed_successfully = True
        with cache_lock:
            if int(library_state.get("scan_generation") or 0) == scan_generation:
                library_state["scan_outcome"] = "completed"
    except (ScanCancelled, ScanCachePublicationSuperseded) as exc:
        with cache_lock:
            if int(library_state.get("scan_generation") or 0) == scan_generation:
                library_state["scan_outcome"] = "cancelled"
        log_app_event(cfg, logger, "Library indexing cancelled", level="info",
                      reason=type(exc).__name__, detail=str(exc))
    except Exception as exc:
        with cache_lock:
            if int(library_state.get("scan_generation") or 0) == scan_generation:
                log_app_event(
                    cfg,
                    logger,
                    "Library indexing failed",
                    level="error",
                    history=True,
                    id=f"library-status-error:{scan_generation}",
                    error=str(exc),
                    scan_generation=scan_generation,
                    scan_phase=str(library_state.get("scan_phase") or ""),
                    scan_outcome="failed",
                 history_scope=history_scope)
                library_state["last_error"] = str(exc)
                library_state["scan_outcome"] = "failed"
        raise
    finally:
        for stage in ("discover", "metadata", "relations"):
            finish_scan_stage(library_state, stage)
        with cache_lock:
            _clear_matching_scan_preview(
                library_state,
                scan_generation=scan_generation,
                publication_state=publication_state,
            )
            if int(library_state.get("scan_generation") or 0) == scan_generation:
                library_state["scan_current_path"] = ""
                library_state["post_scan_cover_refresh_pending"] = bool(
                    scan_completed_successfully
                )
                library_state["post_scan_cover_refresh_pending_generation"] = (
                    scan_generation if scan_completed_successfully else 0
                )
                library_state["scan_in_progress"] = False
                library_state["scan_phase"] = "idle"
                library_state["scan_mode"] = "idle"
                library_state.pop("scan_committed_generation", None)

    try:
        if scan_completed_successfully and int(library_state.get("scan_generation") or 0) == scan_generation:
            # A forced scan (the startup metadata repair) walks every root
            # like a manual full rescan; both clear the roots they observed.
            if (
                (requested_scan_mode == "manual_full_rescan" or force)
                and recover_library_watch_health is not None
            ):
                observed_root_ids = publication_state.get(
                    "observed_library_root_ids"
                )
                if isinstance(observed_root_ids, set):
                    # A root the walk could not fully read is not proven healthy.
                    observed_root_ids = observed_root_ids - set(
                        publication_state.get("scan_incomplete_root_ids") or ()
                    )
                try:
                    recover_library_watch_health(
                        scan_mode=(
                            requested_scan_mode
                            if requested_scan_mode == "manual_full_rescan"
                            else FORCED_FULL_SCAN_MODE
                        ),
                        scan_started_at=scan_started_at,
                        observed_root_ids=(
                            observed_root_ids
                            if isinstance(observed_root_ids, (set, list, tuple))
                            else ()
                        ),
                    )
                except Exception:
                    logger.exception(
                        "Unable to clear recovered library watcher health."
                    )
            if queue_musicbrainz_enrichment is not None:
                try:
                    schedule_after_scan(
                        queue_musicbrainz_enrichment,
                        scan_mode=requested_scan_mode,
                        added_album_count=len(
                            album_key_snapshot(publication_state.get("albums", []))
                            - previous_album_keys
                        ),
                        publication_succeeded=True,
                        superseded=False,
                    )
                except Exception:
                    logger.warning("MusicBrainz enrichment scheduling failed safely.")
            finalize_post_scan_actions(
                library_state,
                config=cfg,
                logger=logger,
                previous_album_keys=previous_album_keys,
                start_manual_cover_refresh=start_manual_cover_refresh,
                start_background_cover_refresh=start_background_cover_refresh,
                finish_scan_cover_lookup=finish_scan_cover_lookup,
            )
            if queue_mbid_assertion_follow_up is not None:
                try:
                    queue_mbid_assertion_follow_up(
                        library_state,
                        previous_albums=previous_albums,
                    )
                except Exception as exc:
                    log_app_event(
                        cfg,
                        logger,
                        "Post-scan MBID assertion follow-up hook failed",
                        level="warning",
                        reason="post_scan_mbid_assertion_hook_failed",
                        error=str(exc),
                    )
    finally:
        with cache_lock:
            if int(library_state.get("post_scan_cover_refresh_pending_generation") or 0) == scan_generation:
                library_state["post_scan_cover_refresh_pending"] = False
                library_state["post_scan_cover_refresh_pending_generation"] = 0
