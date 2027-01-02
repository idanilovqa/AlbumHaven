from __future__ import annotations

from contextlib import ExitStack, contextmanager
import base64
import binascii
from copy import deepcopy
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime
import fnmatch
from functools import lru_cache, partial
import hashlib
import json
import uuid
import logging
from pathlib import Path
from os.path import basename, normcase
import re
import unicodedata
from threading import Event, Lock, Timer
from time import perf_counter, thread_time
from types import SimpleNamespace
from typing import Any, TypeVar
from starlette.datastructures import QueryParams

from config import PERSISTENCE_BACKEND_POSTGRES
from music_app.routes.api_rules_helpers import (
    artist_alias_problem_reason,
    text_problem_reason,
    year_problem_reason,
)
from music_app.services.album_bonus_joins import joined_disc_titles_sql
from music_app.services.album_local_extras import BONUS_FROM_ANOTHER_EDITION_SECTION, LOCAL_EXTRAS_SECTION
from music_app.services.album_ratings_postgres import PostgresAlbumRatingsService
from music_app.services.album_types_postgres import ALBUM_TYPE_COLUMN, type_fields
from music_app.services.artist_family_cards import artist_family_payload, family_with_all_albums
from music_app.services.credited_guests import GUEST_CREDITS_CTE, GUEST_TARGET_ARTISTS_SQL, credited_guest_albums
from music_app.services.artist_family_links import (
    AlbumArtistFamily, family_related_albums_sql, load_album_artist_family,
)
from music_app.services.discogs_album_matches_postgres import discogs_edition_sql, discogs_release_id_sql
from music_app.services.album_details_facts import album_facts
from music_app.services.album_details_facts_postgres import ALBUM_FACTS_COLUMN
from music_app.services.discogs_edition_display import shown_release_sql, with_bonus_tracks
from music_app.services.edited_songs import shown_file_mark
from music_app.services.edition_title_normalization import reviewable_edition_title, split_edition
from music_app.services.file_lock_keys import local_path_key
from music_app.services.search_alias_maps import include_alias_names
from music_app.services.gallery_display import (
    DEFAULT_GALLERY_DISPLAY_MODE,
    DEFAULT_GALLERY_SCALE_PERCENT,
    normalize_gallery_display_mode,
    normalize_gallery_scale_percent,
)
from music_app.services.gallery_playback_context import (
    build_gallery_playback_context,
    gallery_has_playable_albums,
)
from music_app.services.gallery_scope import (
    entry_visible_in_categories,
    normalize_gallery_scope,
    normalize_visible_categories,
)
from music_app.services.artist_credits import deduplicate_repeated_album_artist_members
from music_app.services import foobar_track_numbers
from music_app.services.lastfm_track_numbers import track_numbers_sql
from music_app.services.artist_credit_parts import credit_artists_sql
from music_app.services.loose_album_scope import out_of_scope_decision_sql
from music_app.services.musicbrainz_cover_credits_postgres import TRACK_COVERS_SQL
from music_app.services.library_inventory_postgres import (
    MAX_NON_ALBUM_CANDIDATE_LIMIT,
    PostgresLibraryInventoryRepository,
    local_inventory_identity_key,
    read_without_sequential_scans,
)
from music_app.services.listen_through import (
    apply_album_preference_overlay,
    default_album_preference_overlay,
)
from music_app.services.library_roots import (
    build_root_provenance_payload,
    configured_library_root_paths_snapshot,
    open_directory_ref,
    summarize_root_provenance_payloads,
)
from music_app.services.musicbrainz_album_filing import FILED, album_artist_sql
from music_app.services.ordered_cover_presentation import project_ordered_covers_for_browse
from music_app.services import foreground_requests
from music_app.services.postgres_connections import (
    end_read, execute_on_one_plan, pooled_connection as _pooled_connection,
)
from music_app.services.opinion_read_seams import (
    build_popularity_browse_payload,
    build_viewer_opinion_preferences_payload,
)
from music_app.services.metadata import (
    NON_ALBUM_EXCEPTION_VALUES,
    TRACK_ARTIST_UNREADABLE_REASON,
    text_correction_reason,
    build_text_repairs_for_entry,
    normalize_exception_value,
)
from music_app.services.multi_album_folders import strict_multi_album_folders_sql
from music_app.services.relation_projection_builder import COMPATIBILITY_SEMANTICS_SQL
from music_app.services.album_local_membership import (
    KEPT_LOOSE_LABEL,
    artist_tag_missing,
    current_membership_label,
    local_album_membership_ctes_sql,
    missing_album_identity_tags,
    physical_album_folder_sql,
)
from music_app.services.non_album_view_payloads import (
    build_non_album_track_list,
    has_meaningful_album_name,
    is_loose_track_album_value,
)
from music_app.services import missing_relationships, musicbrainz_problem_labels, problematic_index
from music_app.services.runtime_shutdown import create_daemon_executor
from music_app.services.track_songs_postgres import (
    ALBUM_MACHINE_TITLE_COLUMN,
    TITLE_LANGUAGES_COLUMN,
    ALBUM_SONGS_COLUMN,
    ALBUM_TRACKS_CTE,
    apply_english_titles,
    with_work_sections,
)
from music_app.services.track_transliteration import latin_search_key
from music_app.services.tracklist_sections import local_disc_number, repeats_track_number, untagged_disc
from music_app.services.utility_rule_fallbacks import fallback_version_album_payload
from music_app.services.utils import (
    MOJIBAKE_CANDIDATE_PATTERN,
    MOJIBAKE_ENCODING_CANDIDATE_CHARS,
    artist_collation_key,
    format_duration,
)
from version import RELEASE_VERSION

from music_app.services.postgres_connections import leased_connection as _leased_connection

try:  # pragma: no cover - exercised only when the optional runtime driver exists.
    import psycopg
except ImportError:  # pragma: no cover - keeps the module importable without psycopg.
    psycopg = None


_APP_DATABASE_URL_KEY = "ALBUM_HAVEN_APP_DATABASE_URL"
_UTILITY_PROJECTION_PREWARM_CONFIG_KEY = "ALBUM_HAVEN_UTILITY_PROJECTION_PREWARM_ENABLED"
_LIBRARY_BROWSE_SEAM_ID = "library_browse"
_SOURCE_TELEMETRY = "postgres_library_browse"
# A search answer checks at most this many loose tracks that its indexed lookup finds (decision A).
LOOSE_SEARCH_MATCH_TRACK_LIMIT = 50
_DISPLAY_COVER_VARIANT_SIZE = 480
_DISPLAY_COVER_QUEUE_LIMIT = 2
_SEARCH_ALL_ARTISTS_DISPLAY_COVER_QUEUE_LIMIT = 2
_SEARCH_PREVIEW_ALBUM_LIMIT = 8
_STARTUP_PREVIEW_ARTIST_LIMIT = 6
_UTILITY_PROJECTION_CACHE_LOCK = Lock()
# Built Problematic Files first pages, by limit, until the complete list is cached.
_PROBLEMATIC_LOOSE_TRACKS_KEY_PREFIX = "loose-source::"
_PROBLEMATIC_PAGE_ALBUMS_KEY = "_page_albums"
# Databases without migration 0112's stored path projection (same pattern as
# the pre-prefilter search fallback): use the inline expressions there.
_PROBLEMATIC_PATH_COLUMN_FALLBACK_DATABASES: set[str] = set()
_UTILITY_PROJECTION_CACHE: dict[tuple[str, str], dict[str, object]] = {}
_UTILITY_PROJECTION_PREWARM_INFLIGHT: set[tuple[str, str]] = set()
_UTILITY_PROJECTION_SINGLEFLIGHT: dict[tuple[str, str], Event] = {}
_UTILITY_PROJECTION_GENERATIONS: dict[tuple[str, str], int] = {}
# The cached projections that show cover state. A cover change leaves them cached
# and notes the changed track paths here, each with a token for that change; the
# next read reloads only those albums. Problematic Files is not one: its persisted
# index re-evaluates the albums the database journal marks.
_COVER_DEPENDENT_KINDS = ("rules",)
_UTILITY_COVER_CHANGES: dict[tuple[str, str], dict[str, object]] = {}
# The last complete Problematic Files list survives invalidation so the first
# page and early search answer at once while the fresh list rebuilds.
# A list someone opened is rebuilt in the background after each library change,
# so the next open answers from memory instead of rebuilding on the click.
_REWARMED_UTILITY_KINDS = frozenset({"rules"})
_UTILITY_PROJECTION_REWARM: dict[tuple[str, str], Callable[[], None]] = {}
_UTILITY_PROJECTION_REWARM_PENDING: set[tuple[str, str]] = set()
_UTILITY_PROJECTION_REWARM_DELAY_SECONDS = 5.0


def _problematic_loose_group_key(identity: object) -> str:
    value = str(identity or "")
    if not value:
        raise RuntimeError("Loose-track group is missing its SQL identity.")
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]
    return f"{_PROBLEMATIC_LOOSE_TRACKS_KEY_PREFIX}{digest}"


def _is_problematic_loose_tracks_key(value: object) -> bool:
    return str(value or "").startswith(_PROBLEMATIC_LOOSE_TRACKS_KEY_PREFIX)
# Candidate album ids per (cache key, generation); one whole-library pass
# serves both the bounded first page and searches before the list completes.
# Migration 0117's stored last complete list: read once per process when no
# list is in memory; databases without the table skip it.
_SEARCH_UTF8_FALLBACK_DATABASES: set[str] = set()
_LOCALE_INDEPENDENT_TRIGRAM = re.compile(r"[A-Za-z0-9]{3}")
_UTILITY_PROJECTION_PREWARM_EXECUTOR = create_daemon_executor(
    max_workers=1,
    thread_name_prefix="albumhaven-postgres-utility-prewarm",
)


class _SearchPreviewRows(list[object]):
    def __init__(self, rows: Iterable[object]) -> None:
        row_list = list(rows)
        active_album_ids = {
            _row_mapping(row).get("album_id")
            for row in row_list
            if _row_mapping(row).get("search_partition") == "active"
        }
        super().__init__(
            row
            for row in row_list
            if _row_mapping(row).get("search_partition") != "missing"
        )
        self.missing_album_rows = [
            row
            for row in row_list
            if _row_mapping(row).get("search_partition") == "missing"
            and _row_mapping(row).get("album_id") not in active_album_ids
        ]


def invalidate_postgres_utility_projection_cache(
    *,
    database_url: object | None = None,
    kinds: Iterable[str] | None = None,
) -> None:
    normalized_database_url = str(database_url or "").strip()
    normalized_kinds = {
        str(kind or "").strip()
        for kind in (_UTILITY_PROJECTION_KINDS if kinds is None else kinds)
        if str(kind or "").strip()
    }
    if not normalized_kinds:
        return
    rewarms = []
    with _UTILITY_PROJECTION_CACHE_LOCK:
        if normalized_database_url:
            affected_keys = {
                (normalized_database_url, kind)
                for kind in normalized_kinds
            }
        else:
            affected_keys = {
                key
                for key in (
                    set(_UTILITY_PROJECTION_CACHE)
                    | set(_UTILITY_PROJECTION_SINGLEFLIGHT)
                    | set(_UTILITY_PROJECTION_PREWARM_INFLIGHT)
                    | set(_UTILITY_PROJECTION_GENERATIONS)
                )
                if key[1] in normalized_kinds
            }
        for cache_key in affected_keys:
            _UTILITY_COVER_CHANGES.pop(cache_key, None)
            _UTILITY_PROJECTION_GENERATIONS[cache_key] = (
                _UTILITY_PROJECTION_GENERATIONS.get(cache_key, 0) + 1
            )
            _UTILITY_PROJECTION_CACHE.pop(cache_key, None)
            rewarm = _UTILITY_PROJECTION_REWARM.get(cache_key)
            if rewarm is not None and cache_key not in _UTILITY_PROJECTION_REWARM_PENDING:
                _UTILITY_PROJECTION_REWARM_PENDING.add(cache_key)
                rewarms.append((cache_key, rewarm))
    for cache_key, rewarm in rewarms:
        # Let the invalidating write commit (and bursts settle) before rebuilding.
        timer = Timer(
            _UTILITY_PROJECTION_REWARM_DELAY_SECONDS, _run_utility_projection_rewarm, (cache_key, rewarm),
        )
        timer.daemon = True
        timer.start()


_UTILITY_PROJECTION_KINDS = (
    "rules", "duplicate-absence", "relation-alias-maps", "loose-tracks",
)


_DUPLICATE_PROJECTION_KINDS = ("duplicate-absence",)


def schedule_musicbrainz_correction_refresh(database_url: object) -> None:
    """Tags may have changed: refresh stored MusicBrainz data corrections (S4) in the
    background; only albums whose tag signature moved are compared again."""
    from music_app.services.musicbrainz_corrections_postgres import AFTER_SAVE_SECONDS, schedule_correction_refresh

    if str(database_url or "").strip():
        schedule_correction_refresh(database_url, after_seconds=AFTER_SAVE_SECONDS)


def refresh_postgres_utility_projections_after_edit(
    config: Mapping[str, object],
    *,
    track_paths: Iterable[str],
    previous_entries: Iterable[Mapping[str, object]] | None = None,
) -> None:
    """After a tag save or watcher edit: invalidate the utility projections and let the
    Problematic Files index evaluate the albums the database marked.

    A tag save passes the edited files' previous entries: its duplicate projections then keep
    every album the edit cannot affect (FTC-TAGS-015). A watcher edit invalidates them whole.
    """
    database_url = str(config.get(_APP_DATABASE_URL_KEY) or "").strip()
    if database_url:
        problematic_index.queue_maintenance(PostgresLibraryBrowseRepository(dict(config)))
        schedule_musicbrainz_correction_refresh(database_url)
    if previous_entries is None or not database_url:
        invalidate_postgres_utility_projection_cache(database_url=database_url or None)
        return
    invalidate_postgres_utility_projection_cache(
        database_url=database_url,
        kinds=[kind for kind in _UTILITY_PROJECTION_KINDS if kind not in _DUPLICATE_PROJECTION_KINDS],
    )
    try:
        retain_duplicate_projections_after_tag_save(
            config, track_paths=track_paths, previous_entries=previous_entries,
        )
    except Exception:
        invalidate_postgres_utility_projection_cache(
            database_url=database_url, kinds=_DUPLICATE_PROJECTION_KINDS,
        )
        raise


def _fingerprint_at_most_one_save_behind(cached: Mapping[str, object], fingerprint: Mapping[str, object]) -> bool:
    """At most this save changed the inventory since the entry was cached: roots and overrides
    are unchanged and the inventory revision moved by one, or not at all when the save's
    finalize refreshes again after its persistence step did."""
    old, new = tuple(cached.get("fingerprint") or ()), tuple(fingerprint.get("fingerprint") or ())
    if len(old) != len(new) or len(new) < 2 or old[:1] + old[2:] != new[:1] + new[2:]:
        return False
    try:
        # A library no save has touched yet has no revision: count it as revision 0.
        return int(new[1] or 0) - int(old[1] or 0) in (0, 1)
    except (TypeError, ValueError):
        return False


def _edited_duplicate_scope(
    connection: Any, paths: list[str],
) -> tuple[set[int], set[str], set[tuple[str, str, int]]]:
    """The albums now holding the edited files, and those files' current identities."""
    from music_app.services.library import _duplicate_album_identity_values

    rows = connection.execute(
        """
        select albums.id as album_id, albums.album_key,
          files.scan_file_album_artist as album_artist, files.scan_file_album as album,
          files.scan_file_year as year
        from library.local_track_files files
        join library.local_tracks tracks on tracks.id = files.track_id
        join library.local_albums albums on albums.id = tracks.album_id
        where files.private_path = any(%(paths)s::text[]) and files.scan_cache_stale is false
        """,
        {"paths": paths},
    ).fetchall() if paths else []
    album_ids: set[int] = set()
    album_keys: set[str] = set()
    identities: set[tuple[str, str, int]] = set()
    for row in rows:
        payload = _row_mapping(row)
        album_ids.add(_coerce_int(payload.get("album_id")))
        album_keys.add(str(payload.get("album_key") or ""))
        identity = _duplicate_album_identity_values(
            payload.get("album_artist"), payload.get("album"), payload.get("year"),
        )
        if identity:
            identities.add(identity)
    return album_ids, album_keys, identities


def retain_duplicate_projections_after_tag_save(
    config: Mapping[str, object],
    *,
    track_paths: Iterable[str],
    previous_entries: Iterable[Mapping[str, object]],
) -> None:
    """Move the duplicate projections past one tag save, dropping only what it can change.

    An album gains or loses a duplicate only when an edited file carried or now carries its
    identity, so the edited albums and every album holding one of those identities (old or
    new) are dropped and all others stay valid. Anything else changed meanwhile invalidates
    the projection whole. The work is bounded by the edited albums, not the library.
    """
    from music_app.services.library import _duplicate_album_identity_values

    repository = PostgresLibraryBrowseRepository(dict(config))
    cache_keys = {kind: repository._utility_projection_cache_key(kind) for kind in _DUPLICATE_PROJECTION_KINDS}
    with _UTILITY_PROJECTION_CACHE_LOCK:
        cached = {kind: _UTILITY_PROJECTION_CACHE.get(key) for kind, key in cache_keys.items() if key}
    if not any(cached.values()):
        return
    affected_identities = {
        identity
        for entry in previous_entries
        if isinstance(entry, Mapping)
        and (identity := _duplicate_album_identity_values(
            entry.get("album_artist"), entry.get("album"), entry.get("year"),
        ))
    }
    paths = sorted({str(path) for path in track_paths if str(path or "").strip()})
    absence_entry = cached.get("duplicate-absence")
    with repository._connect_to_database() as connection:
        fingerprint = _duplicate_inventory_fingerprint(connection)
        _edited_album_ids, edited_keys, current_identities = _edited_duplicate_scope(connection, paths)
        affected_identities |= current_identities
    replacements: dict[str, dict[str, object] | None] = {}
    if absence_entry:
        replacements["duplicate-absence"] = (
            {**fingerprint, "albums": {
                key: entry for key, entry in absence_entry["albums"].items()
                if key not in edited_keys
                and isinstance(entry.get("_identities"), list)
                and not any(tuple(identity) in affected_identities for identity in entry["_identities"])
            }}
            if fingerprint and _fingerprint_at_most_one_save_behind(absence_entry, fingerprint)
            else None
        )
    with _UTILITY_PROJECTION_CACHE_LOCK:
        for kind, replacement in replacements.items():
            cache_key = cache_keys[kind]
            _UTILITY_PROJECTION_GENERATIONS[cache_key] = _UTILITY_PROJECTION_GENERATIONS.get(cache_key, 0) + 1
            # A projection replaced meanwhile (an interleaved save's retention, say) was derived without this
            # save's edits, so it is dropped rather than kept with this save's albums still in it.
            if replacement is None or _UTILITY_PROJECTION_CACHE.get(cache_key) is not cached[kind]:
                _UTILITY_PROJECTION_CACHE.pop(cache_key, None)
            else:
                _UTILITY_PROJECTION_CACHE[cache_key] = replacement


def forget_duplicate_absence(repository: "PostgresLibraryBrowseRepository", album_keys: Iterable[str]) -> None:
    """Drop the cached "no duplicate" of ``album_keys``: the journal marked them, so an input the inventory
    fingerprint does not cover (an Artist Family link, owner 2026-12-07) may have changed. Every other album's
    entry stays; the work is bounded by the keys."""
    cache_key = repository._utility_projection_cache_key("duplicate-absence")
    keys = set(album_keys)
    if not cache_key or not keys:
        return
    with _UTILITY_PROJECTION_CACHE_LOCK:
        cached = _UTILITY_PROJECTION_CACHE.get(cache_key)
        if not cached or keys.isdisjoint(cached.get("albums") or {}):
            return
        _UTILITY_PROJECTION_GENERATIONS[cache_key] = _UTILITY_PROJECTION_GENERATIONS.get(cache_key, 0) + 1
        _UTILITY_PROJECTION_CACHE[cache_key] = {
            **cached, "albums": {key: entry for key, entry in cached["albums"].items() if key not in keys},
        }


def _run_utility_projection_rewarm(cache_key: tuple[str, str], rewarm: Callable[[], None]) -> None:
    with _UTILITY_PROJECTION_CACHE_LOCK:
        _UTILITY_PROJECTION_REWARM_PENDING.discard(cache_key)
    rewarm()


def record_cover_change_in_utility_projections(
    *,
    database_url: object,
    track_paths: Iterable[str],
) -> None:
    """A committed cover change alters only its albums' rows of the projections
    that show covers; every other projection keeps what it cached."""
    normalized_database_url = str(database_url or "").strip()
    if not normalized_database_url:
        return
    changes = dict.fromkeys(track_paths, object())
    with _UTILITY_PROJECTION_CACHE_LOCK:
        for kind in _COVER_DEPENDENT_KINDS:
            cache_key = (normalized_database_url, kind)
            # With nothing cached or being built, the next build reads this change itself.
            if cache_key in _UTILITY_PROJECTION_CACHE or cache_key in _UTILITY_PROJECTION_SINGLEFLIGHT:
                _UTILITY_COVER_CHANGES.setdefault(cache_key, {}).update(changes)


def _request_flag(value: object) -> bool:
    return str(value or "").strip().casefold() in {"1", "true", "yes", "on"}


def _root_gallery_request_needs_support_state(
    query_params: Mapping[str, object] | None,
) -> bool:
    params = query_params or {}
    return not (
        str(params.get("gallery_anchor_artist") or "").strip()
        or str(params.get("gallery_cursor") or "").strip()
    )


def _should_load_non_album_tracks(query_params: Mapping[str, object] | None) -> bool:
    params = query_params or {}
    return _request_flag(params.get("include_non_album")) or _request_flag(
        params.get("include_library_wide_non_album")
    )


def is_library_browse_postgres_available(config: dict[str, object] | None) -> bool:
    if not isinstance(config, dict):
        return False
    database_url = str(config.get(_APP_DATABASE_URL_KEY) or "").strip()
    return bool(database_url) and psycopg is not None and callable(getattr(psycopg, "connect", None))


def _preferred_duplicate_source(
    sources: list[dict[str, object]], *, album_artist: object
) -> dict[str, object]:
    owner = str(album_artist or "").strip().casefold()

    def credit_score(source: dict[str, object]) -> int:
        return sum(
            1
            for track in source.get("tracks", []) or []
            if str(track.get("artist") or "").strip()
            and str(track.get("artist") or "").strip().casefold() != owner
        )

    # Among equally credited copies the most complete one is the album: a partial second copy (loose
    # files beside the album folder) never stands for it.
    return max(sources, key=lambda source: (credit_score(source), _coerce_int(source.get("track_count"))))


def _card_copy_source(
    album: Mapping[str, object], sources: list[dict[str, object]], track_rows: int,
) -> dict[str, object] | None:
    """The copy whose tracks a card counts (DUP-COUNT-01), or None when no copy stands for the album.

    A card counts one copy, never the copies summed. Sources can include a linked edition's copies, so the
    card takes a copy of its own edition, and a copy larger than the album's own track rows is another album's."""
    if not sources:
        return None
    edition = str(album.get("edition") or "").strip().casefold()
    source = _preferred_duplicate_source([
        candidate for candidate in sources
        if all(str(track.get("edition") or "").strip().casefold() == edition for track in candidate["tracks"])
    ] or sources, album_artist=album.get("album_artist"))
    return source if 0 < _coerce_int(source.get("track_count")) <= track_rows else None


def _log_search_payload_timing(
    *,
    elapsed_ms: float,
    thread_cpu_ms: float,
    phase_ms: Mapping[str, float],
    payload: Mapping[str, object],
    exact_artist_match: bool,
    omit_sidebar: bool,
    matched_album_count: int | None = None,
) -> None:
    artist_groups = payload.get("artist_groups") or []
    if not isinstance(artist_groups, list):
        artist_groups = []
    artists_sidebar = payload.get("artists_sidebar") or []
    if not isinstance(artists_sidebar, list):
        artists_sidebar = []
    logging.getLogger(__name__).info(
        "Search payload preparation completed %s",
        json.dumps(
            {
                "album_count": sum(
                    len(group.get("albums") or [])
                    for group in artist_groups
                    if isinstance(group, Mapping)
                ),
                "artist_count": sum(
                    1 for group in artist_groups if isinstance(group, Mapping)
                ),
                "elapsed_ms": round(float(elapsed_ms), 2),
                "exact_artist_match": bool(exact_artist_match),
                # Every album the search matched, shown or not; none when this answer did not read them.
                "matched_album_count": matched_album_count,
                "omit_sidebar": bool(omit_sidebar),
                "phase_ms": {
                    str(key): round(float(value), 2)
                    for key, value in sorted(phase_ms.items())
                },
                # The length alone: this line never holds what was searched.
                "query_length": len(str(payload.get("query") or "")),
                "sidebar_artist_count": len(artists_sidebar),
                "thread_cpu_ms": round(float(thread_cpu_ms), 2),
            },
            sort_keys=True,
        ),
    )


# Home's root view parameters; anything else (News tabs, client surface) never shapes the root read.
_HOME_ROOT_PARAMS = frozenset({
    "gallery_scope", "gallery_display", "gallery_display_mode", "gallery_scale_percent",
    "category", "omit_sidebar", "include_non_album", "include_library_wide_non_album",
})


class GalleryProjectionPending(RuntimeError):
    """Gallery awaits a valid persisted membership projection. A root artist tree's miss carries the gallery's
    ``publication_revision`` (0416) read in the same snapshot, so its reader asks again once /status reports a
    later publication instead of on a timer."""

    def __init__(self, message: str, *, publication_revision: int | None = None) -> None:
        super().__init__(message)
        self.publication_revision = publication_revision


class SearchProjectionPending(RuntimeError):
    """Search awaits a valid persisted relationship projection."""


def _tell_cover_not_found(detail: dict[str, object], album: Mapping[str, object], rows: Iterable[object]) -> None:
    """Marks a missing cover that was searched for without finding one, from the detail's own rows."""
    if "Missing cover art" in (detail.get("problem_reasons") or ()) and any(
            row.get("album_cover_not_found") is True and str(row.get("album_key") or "") == album.get("_persisted_album_key")
            for row in map(_row_mapping, rows)):
        detail["cover_not_found"] = True


class PostgresLibraryBrowseRepository:
    def __init__(
        self,
        config: dict[str, object],
        *,
        connect: Callable[[str], Any] | None = None,
        album_ratings_service: Any | None = None,
    ) -> None:
        self._config = config
        self._database_url = str(config.get(_APP_DATABASE_URL_KEY) or "").strip()
        prewarm_enabled = str(
            config.get(_UTILITY_PROJECTION_PREWARM_CONFIG_KEY, "0")
        ).strip().casefold() not in {"0", "false", "no"}
        self._allow_background_prewarm = connect is None and prewarm_enabled
        self._use_shared_connection_pool = connect is None
        self.last_problematic_page_phase_ms: dict[str, float] = {}
        self._connect = connect or _connect
        self._inventory_repository = PostgresLibraryInventoryRepository(
            config,
            connect=self._connect,
        )
        self._album_ratings_service = (
            album_ratings_service
            if album_ratings_service is not None
            else PostgresAlbumRatingsService(config, connect=self._connect)
        )

    def _attach_duplicate_sources(
        self,
        albums: Iterable[dict[str, object]],
        *,
        connection: Any | None = None,
        defer_source_payloads: bool = False,
        indexed: bool = False,
        evaluate_marks: bool = True,
        stored: tuple[dict[str, dict[str, object]], bool] | None = None,
    ) -> bool:
        """Overlay each album's duplicate state. Gallery and search cards pass ``indexed``: they
        read the persisted per-album results (FTC-TAGS-015) by key, on ``connection`` when the
        caller has one, and never compute them. A caller that already read them
        (``_indexed_duplicate_results``) passes that read as ``stored``."""
        albums = list(albums)
        keys = list({str(album.get("_persisted_album_key") or album.get("key") or album.get("album_ref") or "") for album in albums} - {""})
        if not keys:
            return True

        def load(active_connection: Any) -> dict[str, dict[str, object]] | None:
            kind = "duplicate-absence"
            fingerprint = _duplicate_inventory_fingerprint(active_connection)
            cached = self._get_cached_utility_projection(kind, copy_payload=False) if fingerprint else None
            absent = cached["albums"] if cached and cached.get("fingerprint") == fingerprint.get("fingerprint") else {}
            known = {
                key: {field: deepcopy(value) for field, value in absent[key].items() if field != "_identities"}
                for key in keys if key in absent
            }
            pending = [key for key in keys if key not in known]
            if not pending:
                return known
            cache_key = self._utility_projection_cache_key(kind)
            with _UTILITY_PROJECTION_CACHE_LOCK:
                generation = _UTILITY_PROJECTION_GENERATIONS.setdefault(cache_key, 0) if cache_key else 0
            candidate_ids = _load_duplicate_candidate_album_ids(active_connection, pending, repository=self)
            duplicates = {}
            duplicate_rows = []
            if candidate_ids:
                cursor = active_connection.execute(
                    _duplicate_source_rows_for_album_ids_sql(),
                    {"album_ids": candidate_ids},
                )
                duplicate_rows = list(cursor.fetchall())
                duplicates = _duplicate_sources_from_rows(
                    duplicate_rows,
                    defer_source_payloads=defer_source_payloads,
                    artist_family=_artist_family_for_rows(active_connection, duplicate_rows),
                )
            if fingerprint:
                absent = dict(absent)
                identities_by_key = _duplicate_identities_by_album_key(duplicate_rows)
                # Only requested albums have every matching identity loaded.
                # Incidental container companions may have unqueried identities.
                for key in pending:
                    result = duplicates.get(key, {})
                    if result.get("has_duplicate_files") or result.get("duplicate_sources"):
                        continue
                    # The album's own identities let a tag save keep this entry unless it touched them.
                    absent[key] = {"duplicate_sources": [], "_identities": identities_by_key.get(key)}
                    provenance = result.get("_root_provenance_by_year")
                    if provenance:
                        absent[key]["_root_provenance_by_year"] = deepcopy(provenance)
                _cache_compact_inventory_payload(active_connection, self, kind, fingerprint, {"albums": absent}, generation)
            return {**duplicates, **known}

        settled = True
        journaled: set[int] = set()
        if stored is not None:
            duplicates, settled = stored
        elif indexed:
            duplicates, settled = self._indexed_duplicate_results(
                keys, evaluate_marks=evaluate_marks, connection=connection,
                album_ids={album_id for album in albums if (album_id := _coerce_int(album.get("album_id")))},
                journaled=journaled,
            )
        elif connection is None:
            with self._connect_to_database() as owned_connection:
                duplicates = load(owned_connection)
        else:
            duplicates = load(connection)
        # A card whose album waits in the relation journal shows what the journal's drain has not published yet
        # (FTC-TAGS-033: a save answers before its drain, which can trail a replay). Only that card asks again.
        for album in albums:
            if _coerce_int(album.get("album_id")) in journaled:
                album["duplicate_state_pending"] = True
        if not settled:
            # The stored results may predate marked albums the background pass has not evaluated yet (more
            # than a read evaluates inline, as after a large rescan, or the first backfill): the client asks
            # again for these cards instead of keeping their duplicate state until a reload.
            for album in albums:
                album["duplicate_state_pending"] = True
        if duplicates is None:
            from music_app.services.library import _track_album_container

            for album in albums:
                if album.get("preview_only"):
                    continue
                physical_containers = {
                    normcase(_track_album_container(str(track.get("path") or "")))
                    for track in album.get("tracks", [])
                    if isinstance(track, Mapping) and str(track.get("path") or "")
                }
                if len(physical_containers) > 1:
                    album["preview_only"] = True
            return False
        for album in albums:
            result = duplicates.get(str(album.get("_persisted_album_key") or album.get("key") or album.get("album_ref") or ""), {})
            sources = _duplicate_sources_for_projected_album(album, result)
            has_duplicates = bool(sources)
            if defer_source_payloads:
                has_duplicates = bool(result.get("has_duplicate_files"))
                if (
                    album.get("_persisted_album_key")
                    and album.get("key") != album.get("_persisted_album_key")
                ):
                    has_duplicates = {_coerce_int(album.get("year"))} in result.get(
                        "_duplicate_source_years", []
                    )
            album["has_duplicate_files"] = has_duplicates
            materializer = result.get("_duplicate_source_materializer")
            if callable(materializer):
                album["_duplicate_source_materializer"] = materializer
            provenance = _duplicate_provenance_for_projected_album(album, result)
            if provenance is not None:
                album["root_provenance"] = provenance
            if sources and album.get("preview_only"):
                # A compact card's stored track count is every track row of the album, so copies would sum.
                source = _card_copy_source(album, sources, _coerce_int(album.get("track_count_preview")))
                if source is not None:
                    album["track_count_preview"] = source["track_count"]
                    album["total_duration_seconds"] = source["total_duration_seconds"]
                    album["total_duration_display"] = source["total_duration_display"]
            if sources:
                if not album.get("preview_only"):
                    album["duplicate_sources"] = sources
                    # A logical album queue must never concatenate physical copies.
                    own_tracks = {str(track.get("path") or ""): track for track in album.get("tracks", [])}
                    own_paths = set(own_tracks)
                    matching_sources = [
                        candidate
                        for candidate in sources
                        if any(
                            str(track.get("path")) in own_paths
                            for track in candidate["tracks"]
                        )
                    ]
                    source = _preferred_duplicate_source(
                        matching_sources or sources,
                        album_artist=album.get("album_artist"),
                    )
                    album["tracks"] = [
                        {**track, **own_tracks.get(str(track.get("path") or ""), {})}
                        for track in source["tracks"]
                    ]
                    album["track_count_preview"] = source["track_count"]
                    album["total_duration_seconds"] = source["total_duration_seconds"]
                    album["total_duration_display"] = source["total_duration_display"]
        return True

    def _indexed_duplicate_results(
        self, album_keys: list[str], *, evaluate_marks: bool = True, connection: Any | None = None,
        album_ids: Iterable[int] = (), journaled: set[int] | None = None,
    ) -> tuple[dict[str, dict[str, object]] | None, bool]:
        """The persisted duplicate results of ``album_keys`` (None while no index is readable), and whether
        they are settled: no marked album waits for the background pass, whose evaluation may change them.

        They are read by key in the caller's snapshot, beside its card rows: with no mark waiting
        that one statement is the whole read. Marks waiting outside a library scan are the few
        albums a change just marked (FTC-TAGS-015, FTC-TAGS-033): unless the caller passes
        ``evaluate_marks=False`` (the root gallery, Album Details), they are evaluated and the results read again
        on a lease, since the caller's snapshot predates that evaluation. Otherwise, and during a
        scan, they go to the background pass and the cards ask again.

        The same statement fills ``journaled`` with those of ``album_ids`` (the cards' albums) that wait in the
        relation journal, by its primary key: never whether the journal holds anything at all, which would
        make every open page ask again through a whole rescan's replay.
        """
        if not problematic_index.duplicate_results_readable(self, evaluate=False):
            # Unsettled while their backfill runs; settled for a repository that keeps no index at all.
            return None, not problematic_index.keeps_index(self)

        def read(connection: Any) -> dict[str, object]:
            return _row_mapping(connection.execute(
                f"""with library_scope as materialized (select ({_LOCAL_LIBRARY_ID_SQL}) as library_id)
                    select coalesce((
                             select jsonb_object_agg(results.album_key, results.result)
                             from library.album_duplicate_results results
                             where results.library_id = library_scope.library_id
                               and results.album_key = any(%(album_keys)s::text[])
                               and results.result <> '{{}}'::jsonb), '{{}}'::jsonb) as results,
                           exists (select 1 from library.problematic_index_dirty_albums dirty
                                   where dirty.library_id = library_scope.library_id
                                     and dirty.album_id <> 0) as marks_waiting,
                           array(select journal.album_id from library.local_relation_dirty_albums journal
                                 where journal.library_id = library_scope.library_id
                                   and journal.album_id = any(%(album_ids)s::bigint[])) as journaled_album_ids
                    from library_scope""",
                {"album_keys": sorted(album_keys), "album_ids": sorted(album_ids)},
            ).fetchone())

        if connection is not None:
            row = read(connection)
        else:
            with self._browse_connection_context() as leased:
                row = read(leased)
        if (row.get("marks_waiting") and evaluate_marks
                and not problematic_index.scan_running_anywhere(self)):
            problematic_index.refresh(self)
            with self._browse_connection_context() as leased:
                row = read(leased)
        if row.get("marks_waiting"):
            problematic_index.queue_maintenance(self)  # the background pass evaluates them; the cards ask again
        if journaled is not None:
            journaled.update(int(album_id) for album_id in row.get("journaled_album_ids") or ())
        return (
            {str(key): _decode_duplicate_result(result) for key, result in _row_json_mapping(row.get("results")).items()},
            not row.get("marks_waiting"),
        )

    def compute_duplicate_results_for_album_keys(
        self,
        connection: Any,
        album_keys: Iterable[str],
        *,
        candidate_album_ids: list[int] | None = None,
        artist_family: AlbumArtistFamily | None = None,
    ) -> dict[str, dict[str, object]]:
        """The duplicate results the Problematic Files index stores for ``album_keys``: the
        same rule the card overlay applied live, kept only where it changes a card. Each
        names the other albums it was computed from, whose changes must refresh it.

        A tag save passes its affected scope as ``candidate_album_ids``, so it never loads
        the whole identity index, which Postgres 17 needs to find candidates itself. A
        whole-library pass passes the ``artist_family`` it read once; otherwise one keyed
        read loads the candidates' own."""
        from music_app.services.edit_tag_timings import persistence_stage

        keys = sorted({str(key) for key in album_keys} - {""})
        if candidate_album_ids is not None:
            candidate_ids = candidate_album_ids
        else:
            candidate_ids = _load_duplicate_candidate_album_ids(connection, keys, repository=self) if keys else []
        with persistence_stage("duplicate_results.source_rows"):
            rows = connection.execute(
                _duplicate_source_rows_for_album_ids_sql(), {"album_ids": candidate_ids},
            ).fetchall() if candidate_ids else []
        if artist_family is None and rows:
            with persistence_stage("duplicate_results.artist_family"):
                artist_family = _artist_family_for_rows(connection, rows)
        with persistence_stage("duplicate_results.build"):
            duplicates = _duplicate_sources_from_rows(rows, artist_family=artist_family)
            linked = _linked_duplicate_album_ids(rows, duplicates)
        return {
            key: {**duplicates[key], "_linked_album_ids": linked.get(key, [])}
            for key in keys
            if key in duplicates and _duplicate_result_changes_a_card(duplicates[key])
        }

    def _apply_private_album_rating_overlays(
        self,
        albums: Iterable[dict[str, object]],
        *,
        source_rows: Iterable[object] = (),
        connection: Any | None = None,
        ensure_gallery_summary: bool = False,
        include_disc_ratings: bool = False,
    ) -> None:
        albums_by_key: dict[str, list[dict[str, object]]] = {}
        for album in albums:
            album_key = str(album.get("key") or album.get("album_ref") or "").strip()
            if album_key:
                albums_by_key.setdefault(album_key, []).append(album)
        if not albums_by_key:
            return

        tag_ratings_by_key: dict[str, tuple[object, object]] = {}
        for row in source_rows:
            row_payload = _row_mapping(row)
            album_key = str(row_payload.get("album_key") or "").strip()
            if not album_key or album_key in tag_ratings_by_key:
                continue
            metadata = _row_json_mapping(row_payload.get("album_metadata"))
            tag_rating = metadata.get("tag_album_rating")
            tag_ratings_by_key[album_key] = (
                tag_rating,
                (
                    str(metadata.get("tag_album_rating_source") or "file_tag")
                    if tag_rating is not None
                    else None
                ),
            )

        rating_rows = (
            self._album_ratings_service.load_album_ratings(
                albums_by_key,
                connection=connection,
            )
            if connection is not None
            else self._album_ratings_service.load_album_ratings(albums_by_key)
        )
        disc_ratings_by_key = (
            self._album_ratings_service.load_album_disc_ratings(
                albums_by_key,
                connection=connection,
            )
            if include_disc_ratings
            else {}
        )
        for album_key, matching_albums in albums_by_key.items():
            rating_row = rating_rows.get(album_key)
            for album in matching_albums:
                tag_rating, tag_rating_source = tag_ratings_by_key.get(
                    album_key,
                    (None, None),
                )
                album["tag_album_rating"] = tag_rating
                album["tag_album_rating_source"] = tag_rating_source
                overlay = default_album_preference_overlay()
                if rating_row is not None:
                    overlay["rating"] = rating_row.get("rating")
                    overlay["provenance"] = rating_row.get("provenance")
                    overlay["can_edit"] = True
                if album_key in disc_ratings_by_key:
                    overlay["disc_ratings"] = disc_ratings_by_key[album_key]
                apply_album_preference_overlay(
                    album,
                    overlay,
                    ensure_gallery_summary=ensure_gallery_summary,
                )

    def build_custom_collection_catalog_payload(
        self,
        *,
        query_params: Mapping[str, object] | None = None,
    ) -> dict[str, object]:
        """Custom Collection names and track counts for the navigation tree.

        One grouped query over the effective exception of each active file counts the collections. The
        Loose Tracks and Interviews totals come from the Loose Tracks store (case 64): its tallies (0361), or a
        search's own matches; they are unknown (None) while the store is preparing, so the tree never shows
        a wrong number. The Artist tree selection is ignored.
        """
        categories = list(_root_sidebar_view_state(query_params).get("visible_library_categories") or [])
        query = str((query_params or {}).get("q") or "").strip()
        if query:
            loose_tracks = self._catalog_loose_tracks(query_params)
            # A search's tree (owner 2026-11-17): only collections with a matching track, counted from the
            # searched Loose Tracks themselves, so the tree's numbers always match the searched table. Until
            # the store can answer, the tree is not known yet: never the unsearched catalog, whose full counts
            # contradicted the search (owner 2026-11-21).
            if loose_tracks is None:
                return {
                    "custom_collections": [], "loose_tracks_count": None, "interviews_count": None,
                    "deferred": True, "query": query,
                }
            counts: dict[str, int] = {}
            for track in loose_tracks:
                name = str(track.get("custom_collection_name") or "").strip()
                if name and normalize_exception_value(track.get("exception_type")) == "Custom Collection":
                    counts[name] = counts.get(name, 0) + 1
            return {
                "custom_collections": [{"name": name, "count": count} for name, count in sorted(counts.items())],
                **_loose_track_catalog_totals(loose_tracks),
                "query": query,
            }
        with self._connect_to_database() as connection:
            # A few hundred rows: parallel worker startup would cost more than the query.
            connection.execute("set local max_parallel_workers_per_gather = 0")
            rows = connection.execute(_custom_collection_catalog_sql()).fetchall()
            loose_totals = _loose_track_tally_totals(connection, categories)
        counts = {}
        for row in rows:
            mapping = _row_mapping(row)
            name = str(mapping.get("collection_name") or "").strip()
            if (
                not name
                or normalize_exception_value(mapping.get("exception_type")) != "Custom Collection"
                or not entry_visible_in_categories(mapping, categories)
            ):
                continue
            counts[name] = counts.get(name, 0) + int(mapping.get("track_count") or 0)
        return {
            "custom_collections": [{"name": name, "count": count} for name, count in sorted(counts.items())],
            **loose_totals,
        }

    def _catalog_loose_tracks(self, query_params: Mapping[str, object] | None) -> list[dict[str, object]] | None:
        """The library-wide Loose Tracks a search's page would list for these sources, or None while the store
        cannot say all of them yet."""
        params: Mapping[str, object] = query_params or {}
        if "artist" in params:
            if hasattr(params, "multi_items"):
                from starlette.datastructures import QueryParams

                params = QueryParams([(key, value) for key, value in params.multi_items() if key != "artist"])
            else:
                params = {key: value for key, value in params.items() if key != "artist"}
        payload = self._read_library_loose_tracks(query_params=params)
        if payload.get("non_album_tracks_deferred") or payload.get("non_album_tracks_partial"):
            return None
        return list(payload.get("library_non_album_tracks") or [])

    def build_library_loose_tracks_payload(
        self,
        *,
        query_params: Mapping[str, object] | None = None,
        rebuild_missing_snapshot: bool = False,
    ) -> dict[str, object]:
        """Loose Tracks alone: no gallery is built or sent (owner PERF-1). Read from the case 64 store.

        A track carries the Problematic Files "!" only when Problematic Files lists it, with that entry's
        reasons, read per track from the persisted index after the store read has left its lease. While no
        ready index can say, no track carries one.

        ``rebuild_missing_snapshot`` is accepted for earlier callers: a read never builds the store (its
        start-up owner, LooseTrackStoreOwner, does)."""
        del rebuild_missing_snapshot
        started_at = perf_counter()
        phase_ms: dict[str, float] = {}
        payload = self._read_library_loose_tracks(query_params=query_params, phase_ms=phase_ms)
        tracks = [*payload.get("library_non_album_tracks", ()), *payload.get("non_album_tracks", ())]
        if tracks:
            problems_started_at = perf_counter()
            listed = problematic_index.listed_track_problems(self, (track["path"] for track in tracks)) or {}
            for track in tracks:
                entry = listed.get(track["path"])
                track["is_problematic"] = entry is not None
                if entry is not None:
                    track["problem_reasons"] = entry["problem_reasons"]
            phase_ms["problems"] = (perf_counter() - problems_started_at) * 1000
        logging.getLogger(__name__).info("Loose Tracks payload prepared %s", json.dumps({
            "artist_scope": bool(str((query_params or {}).get("artist") or "").strip()),
            "collection_scope": bool(payload.get("collection")),
            "track_count": len(tracks),
            "elapsed_ms": round((perf_counter() - started_at) * 1000, 2),
            "phase_ms": {key: round(value, 2) for key, value in phase_ms.items()},
        }))
        return payload

    def loose_tracks_preparation(self) -> dict[str, int] | None:
        """For /status: the one-time Loose Tracks store build's progress while it is needed; one keyed read."""
        return self.loose_tracks_status()["loose_tracks_preparation"]

    def loose_tracks_status(self) -> dict[str, object]:
        """For /status: the one-time build's progress while it is needed, and the Loose Tracks list's own revision
        (loose_track_store.revision), so an open Loose Tracks page reads again only when its list changed, never
        for album-only work that moves the inventory revision. One keyed state read, plus one keyed probe of the
        waiting marks once the store is ready."""
        from music_app.services import loose_track_store

        try:
            with self._browse_connection_context() as connection:
                state = loose_track_store.load_state(connection)
                waiting = loose_track_store.is_ready(state) and bool(
                    loose_track_store.waiting_marks(connection, at_most=1))
                return {
                    "loose_tracks_preparation": loose_track_store.preparation(state),
                    "loose_tracks_revision": loose_track_store.revision(state, waiting=waiting),
                }
        except Exception:
            # Status stays observational: an unreadable store state shows no note rather than failing the poll.
            logging.getLogger(__name__).warning("Loose Tracks preparation state could not be read.", exc_info=True)
            return {"loose_tracks_preparation": None, "loose_tracks_revision": None}

    def artist_tree_status(self) -> dict[str, str | None]:
        """For /status, from one keyed read:

        - ``artist_tree_revision``, what the published trees list (``gallery_tree_revision``): the gallery's
          source generation, marked while a published header lags it. It moves only when what the tree lists can
          change (albums, artists, roots, relations) and once more when the last lagging header catches up, never
          for album-only work such as a cover lookup or a gallery catch-up batch, so an open tree reads again only
          when it may differ (owner, 2026-12-08: the whole tree, 531 KB, was read on every inventory advance;
          2026-12-17: the last published list updates in place once the rebuild finishes).
        - ``gallery_publication_revision``, the count of gallery publications (0416). Only a tree whose scope was
          not yet published watches it, and asks again when it moves (owner, 2026-12-16)."""
        from music_app.services.gallery_projection_postgres import gallery_projection_context, gallery_tree_revision

        try:
            with self._browse_connection_context() as connection:
                gallery = gallery_projection_context(connection)
                tree_revision = gallery_tree_revision(connection, gallery) if gallery else None
        except Exception:
            # Status stays observational: without the revision the page falls back to the inventory revision.
            logging.getLogger(__name__).warning("The artist tree revision could not be read.", exc_info=True)
            gallery = tree_revision = None
        return {
            "artist_tree_revision": tree_revision,
            "gallery_publication_revision": str(gallery["publication_revision"]) if gallery else None,
        }

    def _read_library_loose_tracks(
        self,
        *,
        query_params: Mapping[str, object] | None = None,
        phase_ms: dict[str, float] | None = None,
    ) -> dict[str, object]:
        phase_ms = {} if phase_ms is None else phase_ms
        phase_started_at = perf_counter()

        def phase_done(name: str) -> None:
            nonlocal phase_started_at
            now = perf_counter()
            phase_ms[name] = phase_ms.get(name, 0.0) + (now - phase_started_at) * 1000
            phase_started_at = now

        params = query_params or {}
        view_state = _root_sidebar_view_state(query_params)
        selected_artist = str(params.get("artist") or "").strip()
        # One collection's page (or "@interviews"): only its own rows, by their collection key (builder 5).
        collection = "" if selected_artist else str(params.get("collection") or "").strip()
        query = str(params.get("q") or "")
        from music_app.services import loose_track_store
        from music_app.services.view_search import fold_search_accents

        browse_only = bool(self._config.get("SHARED_LIBRARY_BROWSE_ONLY"))
        family_context = None
        # Whether marked tracks still wait for the drain after this read (None: this read does not say).
        waiting: bool | None = None
        # The library-wide list is read one page at a time (owner, 2026-12-08): where the next page starts, and
        # the whole list's counts from the tallies. A search, an artist and a collection read their keyed rows.
        page: dict[str, object] | None = None
        with self._browse_connection_context() as connection:
            state = loose_track_store.load_state(connection)
            ready = loose_track_store.is_ready(state)
            relation_alias_maps = None
            if not state:
                candidates = []
            elif collection:
                # The marked tracks are read fresh by key, as for an artist; this read never drains or commits.
                candidates, waiting = self._read_stored_loose_candidates(
                    connection, None, {}, {}, ready=ready,
                    keys=["c:" + collection], with_waiting=True,
                )
            elif selected_artist:
                # An artist reads only its own rows, by their scope keys (0300): the library-wide list is capped,
                # so an artist past the cap read nothing from it. Its marked tracks are read fresh by key, so
                # this read never drains or commits.
                relation_alias_maps = self._load_keyed_alias_maps(query, connection=connection)
                include_alias_names(relation_alias_maps, [selected_artist])
                family_context = _selected_artist_family_context_from_state(
                    selected_artist,
                    config=self._config,
                    connect=self._connect,
                    alias_to_canonical=relation_alias_maps["alias_to_canonical"],
                    canonical_to_aliases=relation_alias_maps["canonical_to_aliases"],
                    include_alias_names=relation_alias_maps.get("include_names"),
                    connection=connection,
                )
                visible_artist_names = _expanded_artist_name_list(
                    [selected_artist, *family_context["family_artists"]],
                    family_context["alias_to_canonical"],
                    family_context["canonical_to_aliases"],
                )
                candidates, _waiting = self._read_stored_loose_candidates(
                    connection,
                    visible_artist_names,
                    family_context["alias_to_canonical"],
                    family_context["canonical_to_aliases"],
                    ready=ready,
                    with_waiting=True,
                )
            else:
                # On the writer, an inline drain of at most INLINE_DRAIN_LIMIT marked tracks (each by key) in this
                # browse lease; more wait for the background drain.
                if ready and not browse_only:
                    marks = loose_track_store.waiting_marks(
                        connection, at_most=loose_track_store.INLINE_DRAIN_LIMIT + 1,
                    )
                    waiting = marks > 0
                    if 0 < marks <= loose_track_store.INLINE_DRAIN_LIMIT:
                        loose_track_store.drain(
                            self._inventory_repository, connection, limit=loose_track_store.INLINE_DRAIN_LIMIT,
                        )
                        connection.commit()
                        # The drain moved the list's revision when it changed a row: answer with the new one.
                        state, waiting = loose_track_store.load_state(connection), False
                    elif marks:
                        self.queue_utility_projection_prewarm("loose-tracks")  # the background drain, never a build
                # Root activity, the loader's cap and order, and the alias maps apply here, at read. While the
                # store builds (or waits to retry), the rows stored so far are shown as partial (owner, 2026-11-22).
                # A search reads only the tracks its indexes can match, never the library-wide list.
                if fold_search_accents(query.strip()):
                    # The aliases the query can match, by key (BI-18): never the whole map.
                    relation_alias_maps = self._load_keyed_alias_maps(query, connection=connection)
                    candidates, _more = self._loose_search_candidates(
                        connection, query, relation_alias_maps, limit=MAX_NON_ALBUM_CANDIDATE_LIMIT,
                    )
                else:
                    after = loose_track_store.decode_cursor(params.get("after"))
                    limit = _loose_tracks_page_size(params.get("page_size"))
                    through = str(params.get("through") or "").strip()
                    if through:
                        # A cleared search's found track further down: this page reaches it (LOOSE-SEARCH-CLEAR-01).
                        limit = loose_track_store.page_rows_through(
                            connection, after=after, path=through, limit=limit, at_most=MAX_NON_ALBUM_CANDIDATE_LIMIT,
                        )
                    candidates, next_after, totals = loose_track_store.read_page(
                        connection,
                        after=after,
                        limit=limit,
                        categories=view_state.get("visible_library_categories") or [],
                    )
                    page = {
                        "after": loose_track_store.encode_cursor(next_after) if next_after else None,
                        "totals": _loose_tracks_totals(totals),
                    }
            phase_done("store_read")
            # Every answer that read the store's state names its revision, a search's included: a search sent
            # before the first status poll asked with none, and its answer is what the client keys it by.
            revision = (
                {"loose_tracks_revision": loose_track_store.revision(state, waiting=waiting)}
                if waiting is not None else {}
            )
            failed = bool(state) and state.get("status") == "failed"
            not_ready_flags = (
                {} if ready
                else {"non_album_tracks_partial": True, **({"non_album_tracks_failed": True} if failed else {})}
            )
            if not ready and not candidates:
                # Preparing, or a failed build with its own retry: never built or queued by a read.
                if _request_flag(params.get("availability")):
                    return {
                        "non_album_track_count": 0,
                        "non_album_tracks_deferred": True,
                        **({"non_album_tracks_failed": True} if failed else {}),
                    }
                deferred_key = (
                    "non_album_tracks" if selected_artist else "library_non_album_tracks"
                )
                return {
                    deferred_key: [],
                    "non_album_tracks_deferred": True,
                    **({"non_album_tracks_failed": True} if failed else {}),
                    "non_album_exception_values": sorted(set(NON_ALBUM_EXCEPTION_VALUES.values())),
                }
            # By key: the names the query can match and the candidates' own artists (owner, 12-04).
            relation_alias_maps = relation_alias_maps or self._load_keyed_alias_maps(query, connection=connection)
            _include_loose_candidate_artists(relation_alias_maps.get("include_names"), candidates)
            phase_done("alias_maps")
            loaded = _non_album_entries_from_inventory_candidates(
                candidates,
                visible_library_categories=[],
                alias_to_canonical=relation_alias_maps["alias_to_canonical"],
                canonical_to_aliases=relation_alias_maps["canonical_to_aliases"],
                visible_artist_names=[],
                query="",
                include_library_wide=True,
            )
            entries = loaded[1] if isinstance(loaded, tuple) else loaded
            phase_done("entries")
            configured_root_paths = (
                configured_library_root_paths_snapshot(self._config, connection=connection)
                if entries else ()
            )
            tracks = build_non_album_track_list(
                entries,
                config=self._config,
                configured_root_paths=configured_root_paths,
            )
            phase_done("track_list")
            if family_context is not None:
                tracks = _filter_non_album_snapshot_tracks(
                    tracks,
                    visible_library_categories=list(
                        view_state.get("visible_library_categories") or []
                    ),
                    visible_artist_names=visible_artist_names,
                    alias_to_canonical=family_context["alias_to_canonical"],
                    canonical_to_aliases=family_context["canonical_to_aliases"],
                )
                if _request_flag(params.get("availability")):
                    return {"non_album_track_count": len(tracks), **not_ready_flags}
                return {
                    "non_album_tracks": tracks,
                    "non_album_tracks_deferred": False,
                    **not_ready_flags,
                    "non_album_exception_values": sorted(set(NON_ALBUM_EXCEPTION_VALUES.values())),
                }
            tracks = _filter_non_album_snapshot_tracks(
                tracks,
                visible_library_categories=list(
                    view_state.get("visible_library_categories") or []
                ),
                alias_to_canonical=relation_alias_maps["alias_to_canonical"],
                canonical_to_aliases=relation_alias_maps["canonical_to_aliases"],
                query=query,
            )
            if collection:
                # As the page decides (trackBelongsToLooseTracksPage): a fresh or overlaid row that left it goes.
                tracks = [
                    track for track in tracks
                    if loose_track_store.collection_key(track.get("exception_type"), track.get("custom_collection_name"))
                    == "c:" + collection
                ]
            if page is not None:
                # In the stored list order, so each page continues the one before it.
                order = {str(candidate.get("private_path") or ""): str(candidate.get("_list_key") or "")
                         for candidate in candidates}
                tracks.sort(key=lambda track: order.get(str(track.get("path") or ""), ""))
            return {
                "library_non_album_tracks": tracks,
                "non_album_tracks_deferred": False,
                **({"collection": collection} if collection else {}),
                **({"loose_tracks_page": {"after": page["after"]}, "loose_tracks_totals": page["totals"]}
                   if page is not None else {}),
                **revision,
                **not_ready_flags,
                "non_album_exception_values": sorted(set(NON_ALBUM_EXCEPTION_VALUES.values())),
            }

    def _library_loose_tracks_search_match(
        self,
        connection: Any,
        query_params: Mapping[str, object] | None,
    ) -> bool | None:
        """Whether any loose track of the library matches the search (decision A, owner 2026-11-29), so the search
        answer carries it and the Loose Tracks dot shows with its first results frame. An indexed lookup in the
        Loose Tracks store (0318 search text, 0300 artist keys for alias names) finds at most
        LOOSE_SEARCH_MATCH_TRACK_LIMIT candidate tracks; the Loose Tracks read's own matcher decides. None when
        the store cannot answer from its rows (not ready, tracks waiting for the drain, or more candidates than
        the lookup checks): the page's Loose Tracks read answers then, as before."""
        from music_app.services import loose_track_store
        from music_app.services.view_search import fold_search_accents

        query = str((query_params or {}).get("q") or "").strip()
        folded_query = fold_search_accents(query)
        if not folded_query:
            return None
        if not loose_track_store.is_ready(loose_track_store.load_state(connection)):
            return None
        if loose_track_store.waiting_marks(connection, at_most=1):
            return None
        # Keyed: the alias names the query can match, then the candidates' own artists.
        relation_alias_maps = self._load_keyed_alias_maps(query, connection=connection)
        alias_to_canonical = relation_alias_maps["alias_to_canonical"]
        canonical_to_aliases = relation_alias_maps["canonical_to_aliases"]
        candidates, more = self._loose_search_candidates(
            connection, query, relation_alias_maps, limit=LOOSE_SEARCH_MATCH_TRACK_LIMIT,
        )
        if candidates:
            _include_loose_candidate_artists(relation_alias_maps.get("include_names"), candidates)
            _entries, library_entries = _non_album_entries_from_inventory_candidates(
                candidates,
                visible_library_categories=[],
                alias_to_canonical=alias_to_canonical,
                canonical_to_aliases=canonical_to_aliases,
                include_library_wide=True,
            )
            if _filter_non_album_snapshot_tracks(
                build_non_album_track_list(library_entries, config=self._config),
                visible_library_categories=list(
                    _root_sidebar_view_state(query_params).get("visible_library_categories") or []
                ),
                alias_to_canonical=alias_to_canonical,
                canonical_to_aliases=canonical_to_aliases,
                query=query,
            ):
                return True
        return None if more else False

    @staticmethod
    def _loose_search_candidates(
        connection: Any,
        query: str,
        relation_alias_maps: Mapping[str, object],
        *,
        limit: int,
    ) -> tuple[list[dict[str, object]], bool]:
        """The stored candidates of at most ``limit`` loose tracks a search can match, by the store's
        indexes (0318 search text, 0300 artist keys for alias names), and whether more can."""
        from music_app.services import loose_track_store
        from music_app.services.view_search import fold_search_accents

        folded_query = fold_search_accents(query.strip())
        alias_to_canonical = relation_alias_maps["alias_to_canonical"]
        canonical_to_aliases = relation_alias_maps["canonical_to_aliases"]
        alias_names = {str(name) for name in (*alias_to_canonical, *alias_to_canonical.values(), *canonical_to_aliases)}
        matched_names = [name for name in alias_names if folded_query in fold_search_accents(name)]
        artist_keys = {
            "a:" + key
            for key in map(
                local_inventory_identity_key,
                _expanded_artist_name_list(matched_names, alias_to_canonical, canonical_to_aliases),
            )
            if key
        }
        return loose_track_store.read_search_candidates(
            connection,
            folded_pattern=_like_contains(folded_query),
            plain_pattern=_like_contains(query.strip().lower()),
            artist_keys=artist_keys,
            limit=limit,
        )

    def _stored_loose_candidates_in_scope(
        self,
        connection: Any | None,
        visible_artist_names: Iterable[object],
        alias_to_canonical: Mapping[str, object],
        canonical_to_aliases: Mapping[str, object],
    ) -> list[dict[str, object]] | None:
        """The Loose Tracks store rows (case 64) of the artists ``visible_artist_names``, read by their scope keys
        (0300). None while the store is not ready at its current builder version: a request never computes loose tracks itself, the store's start-up owner prepares
        them.

        The query keys are the matcher's keys of the family, expanded through the aliases, so a track whose
        own name is an alias of a family artist is found as the matcher finds it by its canonical name.
        Read on the caller's connection (a browse lease without one), which may hold a snapshot, so nothing is
        drained or committed here. The tracks marked for the drain are read fresh by key instead of as stored (a
        track that has just become loose has no stored row yet); with more marked than one inline drain takes,
        the rows are served as stored while the background drain catches up (never the loader's path scan).
        """
        if connection is None:
            with self._browse_connection_context() as leased:
                return self._stored_loose_candidates_in_scope(
                    leased, visible_artist_names, alias_to_canonical, canonical_to_aliases,
                )
        from music_app.services import loose_track_store

        if not loose_track_store.is_ready(loose_track_store.load_state(connection)):
            return None
        return self._read_stored_loose_candidates(
            connection, visible_artist_names, alias_to_canonical, canonical_to_aliases, ready=True,
        )

    def _read_stored_loose_candidates(
        self,
        connection: Any,
        visible_artist_names: Iterable[object],
        alias_to_canonical: Mapping[str, object],
        canonical_to_aliases: Mapping[str, object],
        *,
        ready: bool,
        keys: Iterable[str] | None = None,
        with_waiting: bool = False,
    ) -> list[dict[str, object]] | tuple[list[dict[str, object]], bool]:
        """The stored rows in scope (see ``_stored_loose_candidates_in_scope``), or with ``keys`` the rows stored
        under those scope keys (a collection's). While the store is not ready the rows stored so far are returned
        as stored: nothing is queued and no mark is read fresh. ``with_waiting`` also says whether marked tracks
        wait for the drain."""
        from music_app.services import loose_track_store

        marked = (
            loose_track_store.marked_track_ids(connection, at_most=loose_track_store.INLINE_DRAIN_LIMIT + 1)
            if ready else []
        )
        if marked and not self._config.get("SHARED_LIBRARY_BROWSE_ONLY"):
            self.queue_utility_projection_prewarm("loose-tracks")  # the background drain, never a build
        rows = self._stored_loose_rows(connection, visible_artist_names, alias_to_canonical, canonical_to_aliases,
                                       keys=keys, marked=marked)
        return (rows, bool(marked)) if with_waiting else rows

    def _stored_loose_rows(
        self,
        connection: Any,
        visible_artist_names: Iterable[object] | None,
        alias_to_canonical: Mapping[str, object],
        canonical_to_aliases: Mapping[str, object],
        *,
        keys: Iterable[str] | None,
        marked: list[int],
    ) -> list[dict[str, object]]:
        from music_app.services import loose_track_store

        if keys is not None:
            stored = loose_track_store.read_scoped_candidates(connection, keys, limit=MAX_NON_ALBUM_CANDIDATE_LIMIT)
        elif visible_artist_names is None:
            stored = loose_track_store.read_candidates(connection, limit=MAX_NON_ALBUM_CANDIDATE_LIMIT)
        else:
            names = list(visible_artist_names)
            artist_keys, path_parts = _non_album_artist_scope(names, alias_to_canonical, canonical_to_aliases)
            artist_keys |= {
                local_inventory_identity_key(name)
                for name in _expanded_artist_name_list(names, alias_to_canonical or {}, canonical_to_aliases or {})
            }
            stored = loose_track_store.read_scoped_candidates(
                connection, _non_album_scope_query_keys(artist_keys, path_parts), limit=MAX_NON_ALBUM_CANDIDATE_LIMIT,
            )
        if not marked or len(marked) > loose_track_store.INLINE_DRAIN_LIMIT:
            return stored
        fresh = self._inventory_repository.load_non_album_candidates(
            track_ids=marked, connection=connection, limit=MAX_NON_ALBUM_CANDIDATE_LIMIT,
        )
        waiting = set(marked)
        return [row for row in stored if _coerce_int(row.get("track_id")) not in waiting] + list(fresh)

    def _load_non_album_entries(
        self,
        *,
        view_state: Mapping[str, object],
        alias_to_canonical: Mapping[str, object],
        canonical_to_aliases: Mapping[str, object],
        visible_artist_names: Iterable[object] = (),
        query: object = "",
        connection: Any | None = None,
        include_library_wide: bool = False,
        include_alias_names: Callable[[Iterable[object]], None] | None = None,
    ) -> list[dict[str, object]] | tuple[list[dict[str, object]], list[dict[str, object]]]:
        """Loose-track entries from the Loose Tracks store only: the loader's whole-library scan never runs on
        a request. An artist reads its own rows by their scope keys; the library-wide list (no artist, or
        ``include_library_wide``) is a search's indexed candidates, or else the 0361 first keyset page: never the
        whole store (review 2026-12-11)."""
        scoped_artist_names = [
            str(value).strip()
            for value in visible_artist_names
            if str(value or "").strip()
        ]
        options = dict(
            visible_library_categories=list(view_state.get("visible_library_categories") or []),
            alias_to_canonical=alias_to_canonical,
            canonical_to_aliases=canonical_to_aliases,
            query=query,
        )
        artist_entries = library_entries = None
        if scoped_artist_names:
            rows = self._stored_loose_candidates_in_scope(
                connection, scoped_artist_names, alias_to_canonical, canonical_to_aliases) or []
            _include_loose_candidate_artists(include_alias_names, rows)
            artist_entries = _non_album_entries_from_inventory_candidates(
                rows, visible_artist_names=scoped_artist_names, **options)
        if include_library_wide or not scoped_artist_names:
            rows = self._library_wide_loose_candidates(
                connection, view_state, str(query or ""), alias_to_canonical, canonical_to_aliases)
            _include_loose_candidate_artists(include_alias_names, rows)
            library_entries = _non_album_entries_from_inventory_candidates(rows, **options)
        if not include_library_wide:
            return artist_entries if artist_entries is not None else library_entries
        # Separate dicts: callers enrich each list independently.
        own = artist_entries if artist_entries is not None else [dict(entry) for entry in library_entries]
        return own, library_entries

    def _library_wide_loose_candidates(
        self,
        connection: Any | None,
        view_state: Mapping[str, object],
        query: str,
        alias_to_canonical: Mapping[str, object],
        canonical_to_aliases: Mapping[str, object],
    ) -> list[dict[str, object]]:
        """The library-wide stored loose candidates a page shows, as /library/loose-tracks reads them: a search's
        candidates by the store's search indexes, or else the first page of the 0361 keyset list of the visible
        categories. Nothing while the store is not ready; its start-up owner prepares it."""
        if connection is None:
            with self._browse_connection_context() as leased:
                return self._library_wide_loose_candidates(
                    leased, view_state, query, alias_to_canonical, canonical_to_aliases)
        from music_app.services import loose_track_store
        from music_app.services.view_search import fold_search_accents

        if not loose_track_store.is_ready(loose_track_store.load_state(connection)):
            return []
        if fold_search_accents(query.strip()):
            candidates, _more = self._loose_search_candidates(
                connection, query,
                {"alias_to_canonical": alias_to_canonical, "canonical_to_aliases": canonical_to_aliases},
                limit=MAX_NON_ALBUM_CANDIDATE_LIMIT,
            )
            return candidates
        candidates, _next, _totals = loose_track_store.read_page(
            connection, after=None, limit=loose_track_store.PAGE_SIZE,
            categories=view_state.get("visible_library_categories") or [],
        )
        return candidates

    def build_root_counts_payload(
        self,
        *,
        query_params: Mapping[str, object] | None = None,
    ) -> dict[str, object]:
        """Home's counts from the scope's last published gallery header (missing albums included), never from the
        library; GalleryProjectionPending until its owners first publish it (audit 2026-12-09 H3)."""
        from music_app.services.gallery_projection_postgres import load_gallery_projection_counts

        with self._browse_connection_context() as connection:
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            counts = load_gallery_projection_counts(connection, _root_sidebar_view_state(query_params))
        if counts is None:
            raise GalleryProjectionPending("Gallery is being prepared.")
        artist_count, album_count = counts
        payload = {"album_count": album_count, "show_all_artists_sidebar_link": True}
        if artist_count is not None:
            # Not yet counted on this header (migration 0371): omitted, so the client keeps the count it holds, as
            # when a page omits the tree.
            payload["artist_count"] = artist_count
        return payload

    def build_artist_tree_window_payload(
        self,
        *,
        query_params: Mapping[str, object] | None = None,
    ) -> dict[str, object]:
        """A window of the scope's artist tree (0374), read by rank over its counted blocks, never whole: from
        ``start`` (a rank), or around ``artist`` (a name: the window that starts ``before`` rows above it). The
        artist count comes from the scope's header. GalleryProjectionPending until the scope's tree is built."""
        params = query_params or {}
        with self._browse_connection_context() as connection:
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            return _read_artist_tree_window(connection, params, artist=str(params.get("artist") or "").strip())

    def build_root_source_totals_payload(self) -> dict[str, object]:
        from music_app.services.gallery_projection_postgres import (
            gallery_projection_context,
            load_gallery_projection_counts,
        )

        # Published scope headers only: a short read on the browse pool.
        connection_stack = ExitStack()
        connection = connection_stack.enter_context(self._browse_connection_context())
        try:
            connection.execute(
                "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
            )
            context = gallery_projection_context(connection)
            if not context:
                raise GalleryProjectionPending("Gallery source totals are being prepared.")
            sources = ("main_library", "new_arrivals", "hoard")
            totals: dict[str, dict[str, int]] = {
                "": {"artist_count": 0, "album_count": 0},
            }
            # A scope no owner has published yet is pending; home never counts the library itself (6.5).
            pending: list[str] = []
            for mask in range(1, 2 ** len(sources)):
                scope = [
                    source for index, source in enumerate(sources)
                    if mask & (1 << index)
                ]
                key = "|".join(sorted(scope))
                projection = load_gallery_projection_counts(
                    connection,
                    {"gallery_scope": "all", "visible_library_categories": scope},
                    context=context,
                )
                if projection is None:
                    pending.append(key)
                else:
                    artist_count, album_count = projection
                    totals[key] = {"artist_count": int(artist_count or 0), "album_count": album_count}
        finally:
            try:
                end_read(connection)
            finally:
                connection_stack.close()
        return {"source_totals_by_scope": totals, "pending_source_scopes": pending}

    def build_home_payload(
        self,
        *,
        query_params: QueryParams,
        library_state: Mapping[str, object] | None = None,
    ) -> dict[str, object]:
        """Home's payload: the root view state, sidebar and counts from the published gallery, never library groups.
        GalleryProjectionPending until its owners first publish it."""
        omit_sidebar = _request_flag(query_params.get("omit_sidebar"))
        # The sidebar (or the counts) below answers the tree; the preview reads the header without its window.
        root_params = QueryParams([
            ("surface", "albums"),
            ("gallery_page_size", "1"),
            ("omit_sidebar", "1"),
            *((key, value) for key, value in query_params.multi_items()
              if key in _HOME_ROOT_PARAMS and key != "omit_sidebar"),
        ])
        payload = self.build_root_startup_preview_payload(query_params=root_params, library_state=library_state)
        payload.pop("gallery_page", None)
        payload.update({
            "surface": _build_view_surface_payload("home"),
            "shell_layout": _build_shell_layout_payload(
                active_surface="home", selected_artist="", local_tree_submode="",
            ),
            "artist_groups": [],
            "primary_artist_groups": [],
            "family_artist_groups": [],
            "selected_artist": "",
            "all_artists_active": False,
            "payload_tier": "full",
            "initial_view_partial": False,
        })
        if omit_sidebar and _request_flag(query_params.get("include_non_album")):
            # Loose Tracks reads only its tracks from this follow-up; counting every track froze it.
            payload.pop("artists_sidebar", None)
            return payload
        sidebar_payload = (
            self.build_root_counts_payload(query_params=query_params)
            if omit_sidebar
            else self.build_root_sidebar_payload(query_params=query_params)
        )
        for field in ("artists_sidebar", "artists_sidebar_start", "artist_count", "album_count",
                      "show_all_artists_sidebar_link"):
            if field in sidebar_payload:
                payload[field] = sidebar_payload[field]
        if omit_sidebar:
            payload.pop("artists_sidebar", None)
        return payload

    def build_root_sidebar_payload(
        self,
        *,
        query_params: Mapping[str, object] | None = None,
    ) -> dict[str, object]:
        view_state = _root_sidebar_view_state(query_params)
        connection_stack = ExitStack()
        connection = connection_stack.enter_context(self._browse_connection_context())
        try:
            connection.execute(
                "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
            )
            _plan_keyed_reads(connection)
            # Owner REC-007: the published gallery header holds the complete tree, as the page load uses it. A
            # header an edit has moved the generation past answers until its owner republishes it; a scope not yet
            # published answers pending (6.5) before anything else is read. Never a recount of the library (audit
            # 2026-12-09 H2).
            projected_sidebar = _load_root_tree_projection(connection, view_state, allow_stale=True)
            relation_alias_maps = self._load_keyed_alias_maps(connection=connection)
            root_alias_to_canonical = _root_alias_view(relation_alias_maps)
            support_state = self._inventory_repository.load_support_state(
                connection=connection,
            )
            preview_artists = [item["artist"] for item in projected_sidebar[0][:_STARTUP_PREVIEW_ARTIST_LIMIT]]
            include_alias_names(relation_alias_maps, preview_artists)
            candidate_artists = _expanded_artist_name_list(
                preview_artists,
                root_alias_to_canonical,
                relation_alias_maps["canonical_to_aliases"] if root_alias_to_canonical else {},
            )
            preview_rows = _canonicalize_artist_rows(
                _with_alias_names(relation_alias_maps, self._load_root_startup_preview_rows(
                    view_state, candidate_artists=candidate_artists, connection=connection,
                )),
                root_alias_to_canonical,
            )
            preview_artist_groups = _root_album_browse_artist_groups(preview_rows)[:_STARTUP_PREVIEW_ARTIST_LIMIT]
            # Only the previewed artists' missing albums (audit 2026-12-09 S5); the header counts the others.
            missing_albums = _missing_album_projection_payloads(
                self._load_missing_album_rows(artist_names=candidate_artists, connection=connection),
                view_state=view_state,
            )
            _include_missing_album_artists(relation_alias_maps, missing_albums)
            _merge_missing_albums_into_artist_groups(
                preview_artist_groups,
                missing_albums,
                alias_to_canonical=root_alias_to_canonical,
            )
            self._attach_duplicate_sources(
                _album_payloads_from_groups(preview_artist_groups),
                indexed=True,
                connection=connection,
            )
            self._apply_private_album_rating_overlays(
                _album_payloads_from_groups(preview_artist_groups),
                source_rows=preview_rows,
                connection=connection,
            )
        finally:
            try:
                end_read(connection)
            finally:
                connection_stack.close()
        # The projection already counts missing albums under their artists; the tree's first window only.
        artists_sidebar, album_count, artist_count = projected_sidebar
        return self._root_preview_payload(
            view_state, preview_artist_groups, artists_sidebar=artists_sidebar, album_count=album_count,
            artist_count=artist_count, support_state=support_state, payload_tier="sidebar",
        )

    def _root_preview_payload(
        self, view_state, preview_artist_groups, *, artists_sidebar, album_count, artist_count, support_state,
        payload_tier,
    ) -> dict[str, object]:
        """The root's partial first screen: these artist groups under the tree's first rows."""
        payload = {
            "surface": _build_view_surface_payload("albums"),
            "shell_layout": _build_shell_layout_payload(
                active_surface="albums",
                selected_artist="",
                local_tree_submode="",
            ),
            "artist_groups": preview_artist_groups,
            "primary_artist_groups": preview_artist_groups,
            "family_artist_groups": [],
            "related_artists": [],
            "artist_family_filters": [],
            "artists_sidebar": artists_sidebar,
            "artists_sidebar_start": 0,
            "album_count": album_count,
            "artist_count": artist_count,
            "query": "",
            "search_filters": _build_search_filter_state(),
            "search_filter_contract": _build_search_filter_contract(),
            "search_query_contract": _build_search_query_contract(),
            "selected_artist": "",
            "all_artists_active": False,
            "show_all_artists_sidebar_link": True,
            "related_filter_artists": [],
            "primary_filter_active": False,
            "gallery_scope": view_state["gallery_scope"],
            "gallery_display_mode": view_state["gallery_display_mode"],
            "gallery_scale_percent": view_state["gallery_scale_percent"],
            "local_tree_submode": "",
            "visible_library_categories": view_state["visible_library_categories"],
            "app_name": str(self._config_value("APP_NAME", "Album Haven")),
            "app_version": str(self._config_value("APP_VERSION", RELEASE_VERSION)),
            "ignored_version_keys": support_state["ignored_version_keys"],
            "manual_version_links": support_state["manual_version_links"],
            # As on the paged root gallery, Loose Tracks load on request (about a
            # second on a large library), not with every tree.
            "non_album_tracks": [],
            "non_album_tracks_deferred": True,
            "non_album_exception_values": sorted(set(NON_ALBUM_EXCEPTION_VALUES.values())),
            "viewer_opinion_preferences": build_viewer_opinion_preferences_payload({}),
            "popularity_browse": build_popularity_browse_payload(viewer_opinion_preferences={}),
            "payload_tier": payload_tier,
            "initial_view_partial": True,
            "persistence_backend": PERSISTENCE_BACKEND_POSTGRES,
            "persistence_seam": _LIBRARY_BROWSE_SEAM_ID,
            "view_data_source": _SOURCE_TELEMETRY,
        }
        _queue_display_cover_variants_for_groups(
            self._config,
            preview_artist_groups,
        )
        return payload

    def build_first_start_preview_payload(
        self,
        *,
        query_params: Mapping[str, object] | None = None,
    ) -> dict[str, object] | None:
        """The root's first screen before its gallery is first published (FTC-GALLERY-STARTUP-008P): the first
        artists in sort order, read through their index (0379) until six have a visible album, and a few of their
        albums by key. None when the library has no such artist. The page replaces it once the gallery is
        published; it never counts or sorts the library (audit 2026-12-09 H4)."""
        view_state = _root_sidebar_view_state(query_params)
        connection_stack = ExitStack()
        connection = connection_stack.enter_context(self._browse_connection_context())
        try:
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            _plan_keyed_reads(connection)
            preview_artists = [
                str(_row_mapping(row).get("artist_name") or "").strip()
                for row in connection.execute(
                    _first_start_artist_names_sql(_STARTUP_PREVIEW_ARTIST_LIMIT), _root_sidebar_params(view_state),
                ).fetchall()
            ]
            preview_artists = [artist for artist in preview_artists if artist]
            if not preview_artists:
                return None
            relation_alias_maps = self._load_keyed_alias_maps(connection=connection)
            root_alias_to_canonical = _root_alias_view(relation_alias_maps)
            include_alias_names(relation_alias_maps, preview_artists)
            preview_rows = _canonicalize_artist_rows(
                _with_alias_names(relation_alias_maps, self._load_selected_artist_preview_rows(
                    preview_artists, view_state, keep_split_groups=True, connection=connection,
                )),
                root_alias_to_canonical,
            )
            preview_artist_groups = _root_album_browse_artist_groups(preview_rows)[:_STARTUP_PREVIEW_ARTIST_LIMIT]
            artists_sidebar = [
                {"artist": group["artist"], "artist_display": group["artist_display"], "count": len(group["albums"])}
                for group in preview_artist_groups
            ]
            _keep_preview_albums(preview_artist_groups, _SEARCH_PREVIEW_ALBUM_LIMIT)
            self._attach_duplicate_sources(
                _album_payloads_from_groups(preview_artist_groups), indexed=True, connection=connection,
            )
            self._apply_private_album_rating_overlays(
                _album_payloads_from_groups(preview_artist_groups), source_rows=preview_rows, connection=connection,
            )
            support_state = self._inventory_repository.load_support_state(connection=connection)
        finally:
            try:
                end_read(connection)
            finally:
                connection_stack.close()
        if not preview_artist_groups:
            return None
        return self._root_preview_payload(
            view_state, preview_artist_groups, artists_sidebar=artists_sidebar,
            album_count=sum(len(group["albums"]) for group in preview_artist_groups),
            artist_count=len(preview_artist_groups), support_state=support_state, payload_tier="startup_preview",
        )

    def build_projected_root_sidebar_payload(
        self,
        *,
        query_params: Mapping[str, object] | None = None,
        allow_stale: bool = False,
    ) -> dict[str, object]:
        """The tree's first window with the scope's counts; for a selected artist (``artist``) deeper in the tree,
        the window around it, so the selection shows without the whole tree. With ``allow_stale``, a header an edit
        has moved the generation past answers until its owner republishes it."""
        params = query_params or {}
        artist = str(params.get("artist") or "").strip()
        with self._browse_connection_context() as connection:
            connection.execute(
                "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
            )
            artists_sidebar, album_count, artist_count = _load_root_tree_projection(
                connection, _root_sidebar_view_state(params), allow_stale=allow_stale)
            window = None
            if artist and (artist_count or 0) > len(artists_sidebar) and not any(
                    item.get("artist") == artist for item in artists_sidebar):
                window = _read_artist_tree_window(connection, {**params, "before": _ARTIST_TREE_REVEAL_BEFORE},
                                                  artist=artist)
        payload = {
            "artists_sidebar": artists_sidebar,
            "artists_sidebar_start": 0,
            "artist_count": artist_count,
            "album_count": album_count,
            "show_all_artists_sidebar_link": True,
        }
        if window is not None and window.get("artist_rank") is not None:
            payload["artists_sidebar"], payload["artists_sidebar_start"] = window["artists"], window["start"]
        return payload

    def build_root_startup_preview_payload(
        self,
        *,
        query_params: Mapping[str, object] | None = None,
        library_state: Mapping[str, object] | None = None,
    ) -> dict[str, object]:
        """One page of the root gallery from its published projection. Unpaged, the root counted and grouped the
        whole library (audit 2026-12-09 H4, H6); every caller pages."""
        started_at = perf_counter()
        started_cpu = thread_time()
        phase_ms = {}
        phase_started_at = started_at
        view_state = _root_sidebar_view_state(query_params)
        if (query_params or {}).get("gallery_page_size") is None:
            raise ValueError("The root gallery is read by page (gallery_page_size).")
        include_non_album_tracks = _should_load_non_album_tracks(query_params)
        _root_gallery_page_size(query_params or {})
        from music_app.services.gallery_projection_postgres import (
            gallery_projection_context, load_gallery_projection_page,
        )
        gallery_page = None
        non_album_entries = []
        configured_root_paths = ()
        connection_stack = ExitStack()
        connection = connection_stack.enter_context(self._browse_connection_context())
        phase_ms["connection"] = (perf_counter() - phase_started_at) * 1000
        phase_started_at = perf_counter()
        try:
            connection.execute(
                "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
            )
            _plan_keyed_reads(connection)
            projection_context = gallery_projection_context(connection)
            cached_page = load_gallery_projection_page(
                connection, view_state, query_params or {}, context=projection_context,
                allow_stale=True, include_sidebar=not _request_flag((query_params or {}).get("omit_sidebar")),
            ) if projection_context else None
            projection_stale = bool(cached_page and cached_page[3].get("projection_stale"))
            # Every scope is built at startup and refreshed by its owners (scans, the watcher, tag saves); a request
            # never builds one (6.5), also without a projection state row or on a browse-only instance (audit
            # 2026-12-09 H5). A scope still missing answers pending until they publish it.
            if cached_page is None:
                raise GalleryProjectionPending("Gallery is being prepared.")
            projection_hit = cached_page is not None
            phase_ms["projection_lookup"] = (perf_counter() - phase_started_at) * 1000
            phase_started_at = perf_counter()
            # By key: the names the page's rows show (owner, 12-04).
            relation_alias_maps = self._load_keyed_alias_maps(connection=connection)
            root_alias_to_canonical = _servable_root_alias_to_canonical(relation_alias_maps)
            phase_ms["aliases"] = (perf_counter() - phase_started_at) * 1000
            phase_started_at = perf_counter()
            support_state = (
                self._inventory_repository.load_support_state(connection=connection)
                if _root_gallery_request_needs_support_state(query_params)
                else None
            )
            phase_ms["support"] = (perf_counter() - phase_started_at) * 1000
            phase_started_at = perf_counter()
            page, artists_sidebar, album_count, gallery_page = cached_page
            # The page holds the tree's first window only; the tree's count comes with it.
            artist_count = gallery_page.pop("artist_count", None)
            missing_keys = list({str(row["missing_album_key"]) for row in page if row.get("missing_album_key")})
            missing_by_key = {album["key"]: album for album in _missing_album_projection_payloads(
                self._load_missing_album_rows(album_keys=missing_keys, connection=connection), view_state=view_state
            )} if missing_keys else {}
            for occurrence in page:
                if occurrence.get("missing_album_key"):
                    occurrence["missing_album"] = missing_by_key.get(occurrence["missing_album_key"])
            album_ids = list({row["album_id"] for row in page if row.get("album_id") is not None})
            preview_rows = _canonicalize_artist_rows(_with_alias_names(relation_alias_maps, _with_track_rollups(
                _rows_with_artist_facts(connection, _root_gallery_page_rows_sql, {
                    **_root_sidebar_params(view_state), "gallery_album_ids": album_ids}, album_ids=album_ids),
                page,
            )), root_alias_to_canonical) if album_ids else []
            hydrated = {}
            hydrated_by_id = {}
            artist_musicbrainz_by_identity = {}
            for group in _root_album_browse_artist_groups(preview_rows):
                if group.get("artist_musicbrainz") is not None:
                    artist_musicbrainz_by_identity[
                        _row_artist_identity({"artist_name": group.get("artist")})
                    ] = group["artist_musicbrainz"]
                for album in group["albums"]:
                    hydrated[str(album.get("key") or "")] = album
                    if album.get("album_id") is not None:
                        hydrated_by_id[album["album_id"]] = album
            groups = {}
            for occurrence in page:
                artist = occurrence["artist_name"]
                album = (
                    occurrence.get("missing_album")
                    or hydrated_by_id.get(occurrence.get("album_id"))
                    or hydrated.get(occurrence["album_key"])
                )
                if album is None:
                    # A stale projection is served until its refresh publishes and can
                    # still list an album deleted since; drop it instead of a restart the
                    # same stale page would repeat.
                    if projection_stale:
                        continue
                    raise ValueError("Gallery changed; restart required.")
                album = _copy_album_for_artist_occurrence(album, occurrence)
                group = groups.setdefault(occurrence["artist_id"], dict(artist=artist,
                    artist_display=_artist_tree_display_value(artist), albums=[], sections=[]))
                artist_musicbrainz = artist_musicbrainz_by_identity.get(occurrence["artist_id"])
                if artist_musicbrainz is not None:
                    group["artist_musicbrainz"] = artist_musicbrainz
                group["albums"].append(album)
            if projection_stale and page and not groups:
                # Every album on the stale page is gone: wait for its refresh to publish.
                raise GalleryProjectionPending("Gallery is being prepared.")
            preview_artist_groups = list(groups.values())
            # The page's cards carry their duplicate warnings, read by key from the stored results. The
            # default gallery's read evaluates nothing: waiting marks go to the background pass.
            self._attach_duplicate_sources(
                _album_payloads_from_groups(preview_artist_groups), indexed=True, evaluate_marks=False,
                connection=connection,
            )
            phase_ms["page_hydration"] = (perf_counter() - phase_started_at) * 1000
            phase_started_at = perf_counter()
            if include_non_album_tracks and not (query_params or {}).get("gallery_cursor"):
                non_album_entries = self._load_non_album_entries(
                    view_state=view_state,
                    include_alias_names=relation_alias_maps.get("include_names"),
                    alias_to_canonical=relation_alias_maps["alias_to_canonical"],
                    canonical_to_aliases=relation_alias_maps["canonical_to_aliases"],
                    connection=connection,
                )
                if non_album_entries:
                    configured_root_paths = configured_library_root_paths_snapshot(
                        self._config, connection=connection,
                    )
            self._apply_private_album_rating_overlays(
                _album_payloads_from_groups(preview_artist_groups),
                source_rows=preview_rows,
                connection=connection,
            )
        finally:
            try:
                end_read(connection)
            finally:
                connection_stack.close()

        payload = {
            "surface": _build_view_surface_payload("albums"),
            "shell_layout": _build_shell_layout_payload(
                active_surface="albums",
                selected_artist="",
                local_tree_submode="",
            ),
            "artist_groups": preview_artist_groups,
            "primary_artist_groups": [],
            "family_artist_groups": [],
            "related_artists": [],
            "artist_family_filters": [],
            "artists_sidebar": artists_sidebar,
            "artists_sidebar_start": 0,
            "album_count": album_count,
            "artist_count": artist_count,
            "query": "",
            "search_filters": _build_search_filter_state(),
            "search_filter_contract": _build_search_filter_contract(),
            "search_query_contract": _build_search_query_contract(),
            "selected_artist": "",
            "all_artists_active": False,
            "show_all_artists_sidebar_link": True,
            "related_filter_artists": [],
            "primary_filter_active": False,
            "gallery_scope": view_state["gallery_scope"],
            "gallery_display_mode": view_state["gallery_display_mode"],
            "gallery_scale_percent": view_state["gallery_scale_percent"],
            "local_tree_submode": "",
            "visible_library_categories": view_state["visible_library_categories"],
            "app_name": str(self._config_value("APP_NAME", "Album Haven")),
            "app_version": str(self._config_value("APP_VERSION", RELEASE_VERSION)),
            "non_album_tracks": build_non_album_track_list(
                non_album_entries, config=self._config, configured_root_paths=configured_root_paths,
            ),
            "non_album_tracks_deferred": not include_non_album_tracks,
            "non_album_exception_values": sorted(set(NON_ALBUM_EXCEPTION_VALUES.values())),
            "viewer_opinion_preferences": build_viewer_opinion_preferences_payload({}),
            "popularity_browse": build_popularity_browse_payload(viewer_opinion_preferences={}),
            "payload_tier": "startup_preview",
            "initial_view_partial": True,
            "persistence_backend": PERSISTENCE_BACKEND_POSTGRES,
            "persistence_seam": _LIBRARY_BROWSE_SEAM_ID,
            "view_data_source": _SOURCE_TELEMETRY,
        }
        if support_state is not None:
            payload.update({
                "ignored_version_keys": support_state["ignored_version_keys"],
                "manual_version_links": support_state["manual_version_links"],
            })
        if gallery_page is not None:
            payload["gallery_page"] = gallery_page
            payload["initial_view_partial"] = False
            payload["payload_tier"] = "gallery_page"
            payload["all_artists_active"] = _request_flag((query_params or {}).get("all_artists"))
            if _request_flag((query_params or {}).get("include_library_wide_non_album")):
                payload["library_non_album_tracks"] = payload.get("non_album_tracks", [])
            if not include_non_album_tracks or (query_params or {}).get("gallery_cursor"):
                payload.pop("non_album_tracks", None)
            if _request_flag((query_params or {}).get("omit_sidebar")):
                payload.pop("artists_sidebar", None)
                payload.pop("artists_sidebar_start", None)
                if artists_sidebar is None:
                    # The membership page did not read the sidebar it was told to omit, so it has no count:
                    # the client keeps the one it holds, as it does for the sidebar.
                    payload.pop("artist_count", None)
        _queue_display_cover_variants_for_groups(
            self._config,
            preview_artist_groups,
        )
        phase_ms["overlays_and_payload"] = (perf_counter() - phase_started_at) * 1000
        if not (query_params or {}).get("gallery_cursor"):
            logging.getLogger(__name__).info(
                "Root gallery preparation completed %s",
                json.dumps({
                    "paged": True,
                    "projection_hit": projection_hit,
                    "elapsed_ms": round((perf_counter() - started_at) * 1000, 2),
                    "thread_cpu_ms": round((thread_time() - started_cpu) * 1000, 2),
                    "phase_ms": {key: round(value, 2) for key, value in phase_ms.items()},
                    "page_occurrence_count": sum(len(group["albums"]) for group in preview_artist_groups),
                    "album_count": album_count,
                    "artist_count": None if artists_sidebar is None else len(artists_sidebar),
                }, sort_keys=True),
            )
        return payload

    def build_selected_artist_payload(
        self,
        *,
        query_params: Mapping[str, object] | None = None,
        library_state: Mapping[str, object] | None = None,
        _relation_alias_maps: Mapping[str, object] | None = None,
        _search_sidebar_artist_groups: list[dict[str, object]] | None = None,
        _selected_artist_preview_rows: list[object] | None = None,
        _search_missing_album_rows: list[object] | None = None,
        _exclude_primary_from_family_preview: bool = False,
        _search_phase_ms: dict[str, float] | None = None,
        _connection: Any | None = None,
    ) -> dict[str, object]:
        if _connection is None:
            with self._browse_connection_context() as connection:
                connection.execute(
                    "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
                )
                payload = self.build_selected_artist_payload(
                    query_params=query_params,
                    library_state=library_state,
                    _relation_alias_maps=_relation_alias_maps,
                    _search_sidebar_artist_groups=_search_sidebar_artist_groups,
                    _selected_artist_preview_rows=_selected_artist_preview_rows,
                    _search_missing_album_rows=_search_missing_album_rows,
                    _exclude_primary_from_family_preview=(
                        _exclude_primary_from_family_preview
                    ),
                    _search_phase_ms=_search_phase_ms,
                    _connection=connection,
                )
                if str((query_params or {}).get("q") or "").strip():
                    payload["library_non_album_search_match"] = self._library_loose_tracks_search_match(
                        connection, query_params,
                    )
                return payload
        selected_payload_started_at = (
            perf_counter() if _search_phase_ms is not None else None
        )
        selected_subphase_ms: dict[str, float] | None = (
            {} if _search_phase_ms is not None else None
        )
        view_state = _root_sidebar_view_state(query_params)
        query = str((query_params or {}).get("q") or "").strip()
        requested_artist = str((query_params or {}).get("artist") or "").strip()

        relation_alias_maps = dict(
            _relation_alias_maps
            or self._load_keyed_alias_maps(connection=_connection)
        )
        include_alias_names(relation_alias_maps, [requested_artist])
        if selected_subphase_ms is not None:
            support_state_started_at = perf_counter()
        support_state = self._inventory_repository.load_support_state(
            connection=_connection,
        )
        if selected_subphase_ms is not None:
            selected_subphase_ms["selected_support_state"] = (
                perf_counter() - support_state_started_at
            ) * 1000
        # Keyed alias maps grow as this payload loads rows, so they are used as they are, never copied.
        keyed_aliases = callable(relation_alias_maps.get("include_names"))
        alias_to_canonical = (
            relation_alias_maps["alias_to_canonical"] if keyed_aliases
            else dict(relation_alias_maps.get("alias_to_canonical") or {})
        )
        canonical_to_aliases = (
            relation_alias_maps["canonical_to_aliases"] if keyed_aliases
            else dict(relation_alias_maps.get("canonical_to_aliases") or {})
        )
        selected_artist_alias_to_canonical = _root_alias_view(relation_alias_maps)
        selected_artist = _canonical_artist_name(
            requested_artist,
            selected_artist_alias_to_canonical,
        )
        selected_artist_scope = _expanded_primary_artist_names(
            selected_artist,
            selected_artist_alias_to_canonical,
            canonical_to_aliases,
        )
        selected_artist_name_matches_query = _artist_name_matches_search_query(
            query,
            selected_artist,
            canonical_to_aliases.get(selected_artist, []),
        )
        query_search_rows: list[object] | None = None
        loaded_search_rows: _SearchPreviewRows | None = None
        if query and selected_artist and (
            not selected_artist_name_matches_query
            or _search_missing_album_rows is None
        ):
            loaded_search_rows = _with_alias_names(relation_alias_maps, self._load_search_rows(
                query,
                view_state,
                alias_to_canonical=alias_to_canonical,
                canonical_to_aliases=canonical_to_aliases,
                include_missing=True,
                connection=_connection,
            ))
            if _search_missing_album_rows is None:
                _search_missing_album_rows = list(
                    getattr(loaded_search_rows, "missing_album_rows", [])
                )
            if not selected_artist_name_matches_query:
                query_search_rows = _canonicalize_artist_rows(
                    loaded_search_rows,
                    selected_artist_alias_to_canonical,
                )
        if selected_subphase_ms is not None:
            family_context_started_at = perf_counter()
        family_context = _selected_artist_family_context_from_state(
            selected_artist,
            config=self._config,
            connect=self._connect,
            alias_to_canonical=alias_to_canonical,
            canonical_to_aliases=canonical_to_aliases,
            connection=_connection,
            include_alias_names=relation_alias_maps.get("include_names"),
        )
        if _family_all_albums(query_params):
            family_context = {**family_context, "family": family_with_all_albums(family_context.get("family"))}
        if selected_subphase_ms is not None:
            selected_subphase_ms["selected_family_context"] = (
                perf_counter() - family_context_started_at
            ) * 1000
        selected_scope_keys = {
            local_inventory_identity_key(artist) for artist in selected_artist_scope
        }
        related_artist_name_query = bool(
            query_search_rows is not None
            and not any(
                local_inventory_identity_key(str(_row_mapping(row).get("artist_name") or ""))
                in selected_scope_keys
                for row in query_search_rows
            )
            and any(
                _artist_name_matches_search_query(
                    query, artist, family_context["canonical_to_aliases"].get(artist, []),
                )
                for artist in family_context["family_artists"]
            )
        )
        omit_sidebar = _request_flag((query_params or {}).get("omit_sidebar"))
        use_preview_albums = bool(query)
        gallery_summary = str((query_params or {}).get("payload_tier") or "").strip().casefold() == "gallery_summary"
        use_summary_albums = use_preview_albums or gallery_summary
        hydrate_query_primary_albums = bool(
            query
            and selected_artist
            and _request_flag((query_params or {}).get("primary_filter"))
        )
        if use_summary_albums and not hydrate_query_primary_albums:
            rows = (
                _selected_artist_preview_rows
                if _selected_artist_preview_rows is not None
                else [
                    row
                    for row in query_search_rows
                    if local_inventory_identity_key(
                        str(_row_mapping(row).get("artist_name") or "")
                    )
                    in {
                        local_inventory_identity_key(artist)
                        for artist in selected_artist_scope
                    }
                ]
                if query_search_rows is not None and not related_artist_name_query
                else _with_alias_names(relation_alias_maps, self._load_selected_artist_preview_rows(
                    selected_artist_scope,
                    view_state,
                    credited_guests=True,
                    connection=_connection,
                ))
            )
        else:
            rows = _with_alias_names(relation_alias_maps, self._load_selected_artist_rows(
                selected_artist_scope,
                view_state,
                credited_guests=True,
                connection=_connection,
            ))
        rows = _canonicalize_artist_rows(
            rows,
            selected_artist_alias_to_canonical,
        )
        artist_display = _selected_artist_display_name(rows, selected_artist)
        albums = (
            _root_album_browse_album_payloads(
                rows, artist_display,
                include_total_duration_seconds=gallery_summary,
                include_artist_members=gallery_summary,
            )
            if use_summary_albums and not hydrate_query_primary_albums
            else _selected_artist_album_payloads(rows, artist_display)
        )
        # Every tier's rows carry the projection columns, so the primary group takes
        # the artist's own in the first payload too (summary and preview albums
        # carry no per-album projection, and the header pills must not wait).
        preview_artist_musicbrainz = _artist_musicbrainz_projection_from_rows(rows, artist=artist_display)

        selected_artist_keys = {
            _artist_display_dedupe_key(artist)
            for artist in selected_artist_scope
        }
        missing_albums = [
            album
            for album in _missing_album_projection_payloads(
                (
                    _search_missing_album_rows
                    if _search_missing_album_rows is not None
                    else _with_alias_names(relation_alias_maps, self._load_missing_album_rows(
                        artist_names=selected_artist_scope,
                        connection=_connection,
                    ))
                ),
                view_state=view_state,
                query=(
                    query
                    if not hydrate_query_primary_albums and not selected_artist_name_matches_query
                    and not related_artist_name_query
                    else ""
                ),
                alias_to_canonical=alias_to_canonical,
                canonical_to_aliases=canonical_to_aliases,
            )
            if _artist_display_dedupe_key(str(album.get("album_artist") or ""))
            in selected_artist_keys
        ]
        _replace_active_albums_with_missing(albums, missing_albums)
        if not use_summary_albums or hydrate_query_primary_albums:
            _annotate_album_payload_problematic_tracks(albums, rows)
        if gallery_summary:
            for album in albums:
                album["can_play"] = bool(album.get("track_count_preview"))
        family_artists = list(family_context["family_artists"])
        full_family_artist_scope = _expanded_artist_name_list(
            [artist_display, *family_artists],
            family_context["alias_to_canonical"],
            family_context["canonical_to_aliases"],
        )
        load_non_album_tracks = _should_load_non_album_tracks(query_params)
        loaded_non_album_entries = (
            self._load_non_album_entries(
                view_state=view_state,
                include_alias_names=relation_alias_maps.get("include_names"),
                alias_to_canonical=family_context["alias_to_canonical"],
                canonical_to_aliases=family_context["canonical_to_aliases"],
                visible_artist_names=full_family_artist_scope,
                query=query,
                connection=_connection,
                include_library_wide=_request_flag(
                    (query_params or {}).get("include_library_wide_non_album")
                ),
            )
            if load_non_album_tracks
            else []
        )
        # An artist's own loose tracks are never the library's: library-wide Loose Tracks are sent only when asked
        # for (owner NEW-LOOSE-RETURN-01: after an artist, library-wide Loose Tracks showed only that artist's).
        library_non_album_entries = None
        if isinstance(loaded_non_album_entries, tuple):
            non_album_entries, library_non_album_entries = loaded_non_album_entries
        else:
            non_album_entries = loaded_non_album_entries
        non_album_tracks = build_non_album_track_list(
            non_album_entries,
            config=self._config,
        )
        if selected_subphase_ms is not None:
            family_preview_started_at = perf_counter()
        family_preview_rows = (
            _with_alias_names(relation_alias_maps, self._load_artist_preview_rows(
                [
                    artist
                    for artist in _expanded_artist_name_list(
                        family_artists,
                        alias_to_canonical,
                        canonical_to_aliases,
                    )
                    if not _exclude_primary_from_family_preview
                    or local_inventory_identity_key(artist)
                    not in selected_scope_keys
                ],
                view_state,
                connection=_connection,
                family_only=True,
            ))
            if family_artists
            else []
        )
        selected_is_search_top = bool(
            query_search_rows is not None
            and not _query_param_list(query_params, "related_artist")
            and not _request_flag((query_params or {}).get("primary_filter"))
            and local_inventory_identity_key(_typed_search_selected_artist(
                loaded_search_rows,
                _search_missing_album_rows,
                query=query,
                view_state=view_state,
                alias_to_canonical=alias_to_canonical,
                canonical_to_aliases=canonical_to_aliases,
            )) in selected_scope_keys
        )
        if query_search_rows is not None and not selected_is_search_top:
            query_album_pairs = {
                (
                    _row_mapping(row).get("source_artist_id") or _row_mapping(row).get("artist_id"),
                    _row_mapping(row).get("album_id"),
                )
                for row in query_search_rows
            }
            family_preview_rows = [
                row for row in family_preview_rows
                if (
                    _row_mapping(row).get("source_artist_id") or _row_mapping(row).get("artist_id"),
                    _row_mapping(row).get("album_id"),
                )
                in query_album_pairs
            ]
        if selected_subphase_ms is not None:
            family_preview_elapsed_ms = (
                perf_counter() - family_preview_started_at
            ) * 1000
        primary_artist_groups = _selected_artist_primary_groups(
            artist_display,
            albums,
            use_preview_albums=use_preview_albums,
            artist_musicbrainz=preview_artist_musicbrainz,
            alias_to_canonical=family_context["alias_to_canonical"],
            canonical_to_aliases=family_context["canonical_to_aliases"],
        )
        reusable_primary_artist_groups = list(primary_artist_groups)
        if selected_subphase_ms is not None:
            family_preview_grouping_started_at = perf_counter()
        family_artist_groups = _selected_artist_family_groups_from_preview_rows(
            family_artists,
            family_preview_rows,
            alias_to_canonical=family_context["alias_to_canonical"],
            canonical_to_aliases=family_context["canonical_to_aliases"],
            album_lineups=(family_context.get("family") or {}).get("album_lineups"),
        )
        sidebar_family_artist_groups = list(family_artist_groups)
        if selected_subphase_ms is not None:
            selected_subphase_ms["selected_family_preview"] = (
                family_preview_elapsed_ms
                + (perf_counter() - family_preview_grouping_started_at) * 1000
            )
        requested_related_artists = _query_param_list(query_params, "related_artist")
        primary_filter_requested = _request_flag(
            (query_params or {}).get("primary_filter")
        )
        selected_artist_family_filter_state = _derive_selected_artist_family_filter_state(
            family_artists=family_artists,
            requested_related_artists=requested_related_artists,
            requested_primary_filter=primary_filter_requested,
        )
        family_artists = list(selected_artist_family_filter_state["family_artists"])
        related_filter_artists = list(
            selected_artist_family_filter_state["related_filter_artists"]
        )
        primary_filter_active = bool(
            selected_artist_family_filter_state["primary_filter_active"]
        )
        renderable_family_artist_keys = {
            _selected_artist_family_group_filter_key(
                group,
                family_context["alias_to_canonical"],
                family_artists,
            )
            for group in family_artist_groups
            if _selected_artist_family_group_filter_key(
                group,
                family_context["alias_to_canonical"],
                family_artists,
            )
        }
        family_artists = [
            artist
            for artist in family_artists
            if _artist_display_dedupe_key(artist) in renderable_family_artist_keys
        ]
        related_filter_artists = [
            artist
            for artist in related_filter_artists
            if _artist_display_dedupe_key(artist) in renderable_family_artist_keys
        ]
        visible_family_artist_keys = {
            _artist_display_dedupe_key(artist)
            for artist in (
                related_filter_artists if related_filter_artists else family_artists
            )
            if _artist_display_dedupe_key(artist)
        }
        if primary_filter_active and not related_filter_artists:
            visible_family_artist_keys = set()
        if related_filter_artists and not primary_filter_active:
            primary_artist_groups = []
        family_artist_groups = [
            group
            for group in family_artist_groups
            if _selected_artist_family_group_filter_key(
                group,
                family_context["alias_to_canonical"],
                family_artists,
            )
            in visible_family_artist_keys
        ]
        if (query and artist_display and not selected_artist_name_matches_query and not selected_is_search_top
                and not related_artist_name_query and not related_filter_artists):
            family_artist_groups = []
        artist_groups = (
            _render_selected_artist_artist_groups(
                primary_artist_groups,
                family_artist_groups,
                family_display_mode=_selected_artist_family_display_mode(query_params),
            )
            if not use_preview_albums
            else []
        )
        search_sidebar_artist_groups: list[dict[str, object]] = []
        # A selected artist opened with its query (a reload or a shared link) builds the tree the
        # typed search built: an exact-artist query keeps only the same artists (FTC-SEARCH-NAV-003).
        exact_search_tree: tuple[str, list[object]] | None = None
        if query and not omit_sidebar:
            if _search_sidebar_artist_groups is not None:
                search_sidebar_artist_groups = list(_search_sidebar_artist_groups)
            else:
                if loaded_search_rows is None:
                    loaded_search_rows = _with_alias_names(relation_alias_maps, self._load_search_rows(
                        query,
                        view_state,
                        alias_to_canonical=alias_to_canonical,
                        canonical_to_aliases=canonical_to_aliases,
                        include_missing=True,
                        connection=_connection,
                    ))
                canonical_query_rows = _canonicalize_artist_rows(loaded_search_rows, alias_to_canonical)
                query_missing_album_rows = list(getattr(loaded_search_rows, "missing_album_rows", []))
                search_sidebar_artist_groups = _search_tree_artist_groups(
                    canonical_query_rows,
                    query_missing_album_rows,
                    query=query,
                    view_state=view_state,
                    alias_to_canonical=alias_to_canonical,
                    canonical_to_aliases=canonical_to_aliases,
                )
                exact_artist_match = self._exact_search_artist_match(
                    query,
                    relation_alias_maps,
                    view_state,
                    connection=_connection,
                )
                if exact_artist_match and (
                    not _multi_values(query_params or {}, "category")
                    or _search_rows_include_artist(canonical_query_rows, exact_artist_match)
                ):
                    exact_search_tree = (
                        exact_artist_match,
                        [
                            *canonical_query_rows,
                            *_canonicalize_artist_rows(query_missing_album_rows, alias_to_canonical),
                        ],
                    )
        if selected_subphase_ms is not None:
            duplicate_overlay_started_at = perf_counter()
        self._attach_duplicate_sources(
            _album_payloads_from_groups([
                *artist_groups,
                *reusable_primary_artist_groups,
                *sidebar_family_artist_groups,
            ]),
            indexed=True,
            connection=_connection,
        )
        if selected_subphase_ms is not None:
            selected_subphase_ms["selected_duplicate_overlay"] = (
                perf_counter() - duplicate_overlay_started_at
            ) * 1000
            rating_overlay_started_at = perf_counter()
        self._apply_private_album_rating_overlays(
            _album_payloads_from_groups(
                [
                    *artist_groups,
                    *reusable_primary_artist_groups,
                    *sidebar_family_artist_groups,
                ]
            ),
            source_rows=[*rows, *family_preview_rows],
            connection=_connection,
            ensure_gallery_summary=use_summary_albums,
        )
        if selected_subphase_ms is not None:
            selected_subphase_ms["selected_rating_overlay"] = (
                perf_counter() - rating_overlay_started_at
            ) * 1000
        selected_artist_family_filters = _selected_artist_family_filter_payloads(
            artist_display,
            family_artists,
            family_context["alias_to_canonical"],
            family_context["canonical_to_aliases"],
        )
        artist_page = _build_artist_page_seam(
            artist_display,
            page_mode=(query_params or {}).get("page_mode"),
            family_display_mode=(query_params or {}).get("family_display")
            or (query_params or {}).get("selected_artist_family_display_mode"),
            gallery_display_mode=view_state["gallery_display_mode"],
            gallery_scale_percent=view_state["gallery_scale_percent"],
            timeline_at=(query_params or {}).get("timeline_at"),
        )
        artist_page["gallery_payload"] = _build_artist_page_gallery_payload(artist_display)
        playback_context = None if use_preview_albums else _selected_artist_playback_context(albums)
        search_filters = _build_search_filter_state()
        payload = {
            "surface": _build_view_surface_payload("albums"),
            "shell_layout": _build_shell_layout_payload(
                active_surface="albums",
                selected_artist=artist_display,
                local_tree_submode="",
            ),
            "artist_groups": artist_groups,
            "primary_artist_groups": primary_artist_groups,
            "family_artist_groups": family_artist_groups,
            "related_filter_base_primary_groups": reusable_primary_artist_groups,
            "related_filter_base_family_groups": sidebar_family_artist_groups,
            "related_artists": family_artists,
            "artist_family_filters": selected_artist_family_filters,
            "artist_family": artist_family_payload(
                family_context.get("family"), artist_display, family_artists,
                partial(_canonical_artist_name, alias_to_canonical=family_context["alias_to_canonical"])),
            "album_count": (
                len(_selected_artist_included_album_payloads(primary_artist_groups, family_artist_groups))
                if artist_display
                else len(albums)
            ),
            "artist_count": len(_selected_artist_visible_artist_names(primary_artist_groups, family_artist_groups)),
            "query": query,
            "search_filters": search_filters,
            "search_filter_contract": _build_search_filter_contract(),
            "search_query_contract": _build_search_query_contract(),
            "selected_artist": artist_display,
            "all_artists_active": False,
            "show_all_artists_sidebar_link": True,
            "related_filter_artists": related_filter_artists,
            "primary_filter_active": primary_filter_active,
            "gallery_scope": view_state["gallery_scope"],
            "gallery_display_mode": view_state["gallery_display_mode"],
            "gallery_scale_percent": view_state["gallery_scale_percent"],
            "local_tree_submode": "",
            "visible_library_categories": view_state["visible_library_categories"],
            "app_name": str(self._config_value("APP_NAME", "Album Haven")),
            "app_version": str(self._config_value("APP_VERSION", RELEASE_VERSION)),
            "ignored_version_keys": support_state["ignored_version_keys"],
            "manual_version_links": support_state["manual_version_links"],
            "non_album_tracks": non_album_tracks,
            **({"library_non_album_tracks": build_non_album_track_list(library_non_album_entries, config=self._config)}
               if library_non_album_entries is not None else {}),
            "non_album_tracks_deferred": not load_non_album_tracks,
            "non_album_exception_values": sorted(set(NON_ALBUM_EXCEPTION_VALUES.values())),
            "listen_through_scope_candidates": _selected_artist_listen_through_scope_candidates(
                selected_artist=artist_display,
                primary_artist_groups=primary_artist_groups,
                family_artist_groups=family_artist_groups,
                selected_artist_family_filters=selected_artist_family_filters,
            ) if artist_display else {},
            **({"playback_context": playback_context} if playback_context else {}),
            "viewer_opinion_preferences": build_viewer_opinion_preferences_payload({}),
            "popularity_browse": build_popularity_browse_payload(viewer_opinion_preferences={}),
            "selected_artist_family_display_mode": _selected_artist_family_display_mode(query_params),
            "artist_page": artist_page,
            "payload_tier": "full",
            "persistence_backend": PERSISTENCE_BACKEND_POSTGRES,
            "persistence_seam": _LIBRARY_BROWSE_SEAM_ID,
            "view_data_source": _SOURCE_TELEMETRY,
        }
        search_context = _build_legacy_search_context(
            committed_query=query,
            selected_artist=artist_display,
            requested_artist=str((query_params or {}).get("artist") or "").strip(),
            requested_all_artists=False,
            direct_match_artists=[artist_display] if artist_display else [],
            related_match_artists=[],
            search_filters=search_filters,
            artist_name_match_artists=(
                [artist_display]
                if artist_display and selected_artist_name_matches_query
                else []
            ),
        )
        if search_context is not None:
            payload["search_context"] = search_context
        if query and not omit_sidebar:
            rendered_selected_family_groups = _render_selected_artist_artist_groups(
                primary_artist_groups,
                sidebar_family_artist_groups,
                family_display_mode=_selected_artist_family_display_mode(query_params),
            )
            sidebar_groups = (
                _exact_search_tree_groups(
                    exact_search_tree[0],
                    rendered_selected_family_groups,
                    search_sidebar_artist_groups,
                    exact_search_tree[1],
                    query=query,
                    canonical_to_aliases=canonical_to_aliases,
                )
                if exact_search_tree is not None
                else _merge_artist_groups_for_sidebar(
                    rendered_selected_family_groups,
                    search_sidebar_artist_groups,
                )
            )
            payload["artists_sidebar"] = _artists_sidebar_from_groups(sidebar_groups, alphabetical=True)
            payload["artist_count"] = len(sidebar_groups)
            selected_family_keys = {
                _artist_display_dedupe_key(str(group.get("artist") or "").strip())
                for group in rendered_selected_family_groups
                if str(group.get("artist") or "").strip()
            }
            payload["show_all_artists_sidebar_link"] = any(
                _artist_display_dedupe_key(str(group.get("artist") or "").strip())
                not in selected_family_keys
                for group in sidebar_groups
                if str(group.get("artist") or "").strip()
            )
            if _search_sidebar_artist_groups is None:
                _queue_display_cover_variants_for_groups(
                    self._config,
                    [
                        group
                        for group in search_sidebar_artist_groups
                        if _artist_display_dedupe_key(
                            str(group.get("artist") or "").strip()
                        )
                        not in selected_family_keys
                    ],
                    limit=_SEARCH_ALL_ARTISTS_DISPLAY_COVER_QUEUE_LIMIT,
                )
        _queue_display_cover_variants_for_groups(
            self._config,
            (
                [*primary_artist_groups, *sidebar_family_artist_groups]
                if query
                else artist_groups if artist_groups else [*primary_artist_groups, *family_artist_groups]
            ),
        )
        if (
            _search_phase_ms is not None
            and selected_subphase_ms is not None
            and selected_payload_started_at is not None
        ):
            _search_phase_ms.update(selected_subphase_ms)
            _search_phase_ms["selected_remaining"] = max(
                0.0,
                (perf_counter() - selected_payload_started_at) * 1000
                - sum(selected_subphase_ms.values()),
            )
        return payload

    def load_selected_cover_artwork(
        self, *, album_id: int, library_id: int,
    ) -> dict[str, object] | None:
        """Read a saved reference even when its album has no active local files.

        Active paths constrain local image access only. A saved remote source
        belongs to the persisted album, independently of the local inventory.
        """
        if any(type(value) is not int or not 0 < value < 2**63 for value in (album_id, library_id)):
            return None
        with self._browse_connection_context() as connection:
            row = connection.execute(
                """
                select albums.id as album_id, albums.library_id, albums.metadata,
                       coalesce(array_agg(distinct files.private_path)
                         filter (where files.scan_cache_stale is false
                                   and roots.is_active is true), array[]::text[]) as track_paths
                from library.local_albums albums
                left join library.local_tracks tracks
                  on tracks.album_id = albums.id and tracks.library_id = albums.library_id
                left join library.local_track_files files on files.track_id = tracks.id
                left join library.library_roots roots
                  on roots.id = files.library_root_id and roots.library_id = albums.library_id
                where albums.id = %(album_id)s and albums.library_id = %(library_id)s
                group by albums.id, albums.library_id
                """,
                {"album_id": album_id, "library_id": library_id},
            ).fetchone()
        return dict(_row_mapping(row)) if row is not None else None

    def build_album_detail_payload(
        self,
        album_key: object,
        *,
        client_surface_class: object = None,
    ) -> dict[str, object] | None:
        normalized_album_key = str(album_key or "").strip()
        if not normalized_album_key:
            return None
        with self._search_connection_context() as connection:
            return self._build_album_detail_payload_with_connection(
                normalized_album_key,
                client_surface_class=client_surface_class,
                connection=connection,
            )

    def build_album_detail_payload_by_id(
        self,
        album_id: object,
        *,
        client_surface_class: object = None,
    ) -> dict[str, object] | None:
        try:
            normalized_album_id = int(album_id)
        except (TypeError, ValueError):
            return None
        if normalized_album_id <= 0:
            return None
        with self._search_connection_context() as connection:
            row = connection.execute(
                """
                select album_key
                from library.local_albums
                where id = %(album_id)s
                """,
                {"album_id": normalized_album_id},
            ).fetchone()
            album_key = str(_row_mapping(row).get("album_key") or "").strip()
            if not album_key:
                return None
            return self._build_album_detail_payload_with_connection(
                album_key,
                client_surface_class=client_surface_class,
                connection=connection,
            )

    def album_cover_by_id(self, album_id: int) -> dict[str, object]:
        """The album's cover as Album Details names it, from its row alone. Empty when the album is gone."""
        with self._search_connection_context() as connection:
            return _row_mapping(connection.execute(
                """
                select cover_path, metadata ->> 'remote_cover_url' as remote_cover_url,
                  metadata ->> 'remote_cover_thumbnail_url' as remote_cover_thumbnail_url
                from library.local_albums
                where id = %(album_id)s
                """,
                {"album_id": album_id},
            ).fetchone())

    def load_album_covers(self, album_ids: Iterable[int], *, library_id: object) -> list[dict[str, object]]:
        """The cover of each of these albums as a whole view shows it, in one read by primary key. An id that is
        unknown or another library's has no row, and nothing says which it was."""
        with self._search_connection_context() as connection:
            rows = connection.execute(
                """
                /* album_covers_by_id */
                select id as album_id, cover_path, metadata
                from library.local_albums
                where id = any(%(album_ids)s::bigint[]) and library_id = %(library_id)s
                order by id
                """,
                {"album_ids": list(album_ids), "library_id": library_id},
            ).fetchall()
        return [
            {
                "album_id": row["album_id"],
                **_browse_album_cover_fields(
                    _row_json_mapping(row.get("metadata")), row.get("cover_path"),
                    album_id=row["album_id"], library_id=library_id,
                ),
            }
            for row in map(_row_mapping, rows)
        ]

    def _build_album_detail_payload_with_connection(
        self,
        normalized_album_key: str,
        *,
        client_surface_class: object,
        connection: Any,
    ) -> dict[str, object] | None:
        rows = self._load_album_detail_rows(normalized_album_key, connection=connection)
        has_persisted_identity = bool(rows)
        if not rows:
            base_album_key = re.sub(r"::year::\d{4}$", "", normalized_album_key)
            if base_album_key != normalized_album_key:
                rows = self._load_album_detail_rows(base_album_key, connection=connection)
        if not rows:
            missing_albums = _missing_album_projection_payloads(
                self._load_missing_album_rows(
                    album_key=normalized_album_key,
                    connection=connection,
                )
            )
            return (
                _missing_album_detail_payload(missing_albums[0])
                if missing_albums
                else None
            )
        first_row_payload = _row_mapping(rows[0])
        metadata = _row_json_mapping(first_row_payload.get("album_metadata"))
        artist_display = str(
            metadata.get("album_artist")
            or first_row_payload.get("artist_name")
            or ""
        ).strip()
        albums = _selected_artist_album_payloads(
            rows,
            artist_display,
            retain_rejected_if_empty=True,
        )
        if has_persisted_identity and len(albums) == 1:
            # A single persisted release keeps the identity advertised by the gallery.
            # Multiple virtual years still require an exact projected-key match.
            albums[0]["key"] = normalized_album_key
            albums[0]["album_ref"] = normalized_album_key
        detail_album = next(
            (
                album
                for album in albums
                if str(album.get("key") or album.get("album_ref") or "").strip() == normalized_album_key
            ),
            None,
        )
        if detail_album is None:
            return None
        # The copies, and the tracks' "Duplicate files" reasons, come from the album's stored duplicate result, which
        # the save, watcher and scan paths keep current through the change journal: opening Album Details never runs
        # the candidate, Artist Family or linking checks, nor evaluates waiting marks (the background pass does), as
        # a Problematic Files detail. Only until the results' backfill is done (a serving library never is: the
        # startup gate) are they computed.
        stored = None
        if problematic_index.duplicate_results_readable(self, evaluate=False):
            results, settled = self._indexed_duplicate_results(
                sorted({str(_row_mapping(row).get("album_key") or "") for row in rows} - {""}),
                evaluate_marks=False, connection=connection,
            )
            stored = (results, settled) if results is not None else None
        self._attach_duplicate_sources([detail_album], connection=connection, stored=stored)
        # "Ask again" is a gallery card's note, set while any album of the library waits for the background pass.
        # Album Details never reads it, and its answer's ETag names the album's own content: with the note in it,
        # another album's save made the next open of this one a whole new answer (FTC-ALBUM-DETAILS-045).
        detail_album.pop("duplicate_state_pending", None)
        detail_album["album_id"] = first_row_payload.get("album_id")
        detail_album["cover_candidate_snapshot"] = _cover_candidate_snapshot_summary(
            first_row_payload.get("cover_candidate_snapshot")
        )
        self._apply_private_album_rating_overlays(
            [detail_album],
            source_rows=rows,
            connection=connection,
            include_disc_ratings=True,
        )
        # Every MusicBrainz and Discogs block below, read in one statement.
        musicbrainz = _album_musicbrainz_detail(connection, first_row_payload.get("album_id"),
                                                credit_keys=_album_track_credit_keys(detail_album))
        # The header's type is the stored one: a type the user chose is there the next time the album opens.
        if album_type := musicbrainz.get("type"):
            detail_album.update(type_fields(album_type))
        musicbrainz_artist = _album_musicbrainz_artist(connection, first_row_payload.get("album_id"),
                                                       detail=musicbrainz)
        if musicbrainz_artist:
            detail_album["musicbrainz_artist"] = musicbrainz_artist
        musicbrainz_release = _album_musicbrainz_release(connection, first_row_payload.get("album_id"),
                                                         detail_album.get("tracks") or [], detail=musicbrainz)
        if musicbrainz_release:
            detail_album["musicbrainz_release"] = musicbrainz_release
        track_sections, release_links, release_discs = _album_release_pages(
            connection, first_row_payload.get("album_id"), detail=musicbrainz)
        if release_links:
            detail_album["external_links"] = release_links
        if facts := album_facts(musicbrainz.get("facts") or {}):
            detail_album["facts"] = facts
        if problem_labels := _album_problem_labels(musicbrainz.get("problems")):
            detail_album["problem_labels"] = problem_labels
        musicbrainz_series = _album_musicbrainz_series(connection, first_row_payload.get("album_id"),
                                                       detail=musicbrainz)
        if musicbrainz_series:
            detail_album["musicbrainz_series"] = musicbrainz_series
        # Applied MusicBrainz data corrections (S4) beside the tag values, never over them.
        from music_app.services.musicbrainz_correction_display import apply_correction_display

        apply_correction_display(connection, detail_album, album_id=first_row_payload.get("album_id"),
                                 shown=musicbrainz.get("shown") or [])
        _annotate_album_payload_problematic_tracks(
            [detail_album], rows, duplicate_results=stored[0] if stored is not None else None,
        )
        _annotate_album_tracks_with_outside_copies(
            connection, detail_album, library_id=first_row_payload.get("album_library_id"),
            album_id=first_row_payload.get("album_id"))
        detail_album["poor_art_quality"] = (
            "Poor art quality" in _problematic_album_reasons(detail_album)
        )
        detail_album.pop("_text_problem_reason_cache", None)
        from music_app.services.album_release_candidates import load_release_candidates
        detail_album.update(load_release_candidates(
            connection, detail_album, self._inventory_repository.load_support_state(connection=connection),
            resolved_releases=albums,
        ))

        from music_app.services.album_details import _attach_album_detail_track_rows
        from music_app.services.title_languages import hide_excluded_translations
        from music_app.services.track_transliteration import apply_track_transliterations

        detail_album = _link_track_credits(_apply_musicbrainz_track_artists(_apply_musicbrainz_track_covers(
            _apply_corrected_track_credits(_attach_album_detail_track_rows(
                detail_album,
                client_surface_class=client_surface_class,
                config=None,
                viewer_opinion_preferences={},
            ), (musicbrainz.get("release") or {}).get("media")))), musicbrainz.get("credit_galleries"))
        songs = musicbrainz.get("songs")
        detail_album = _apply_disc_names(_apply_edition_section(_apply_track_sections(detail_album, with_work_sections(
            track_sections, songs, (detail_album or {}).get("tracks"))), musicbrainz.get("pages") or {}), **release_discs)
        return hide_excluded_translations(apply_english_titles(apply_track_transliterations(
            connection, detail_album, album_id=first_row_payload.get("album_id")), songs,
            (musicbrainz.get("machine_title") or {}).get("english")), musicbrainz.get("title_languages"))

    def build_series_payload(self, *, query_params: Mapping[str, object] | None = None) -> dict[str, object]:
        """The Series view (Delivery 2, S6): one page of one MusicBrainz series' local albums, whatever their
        album artist, and the series' whole count, both from its persisted projection
        (``series_tree_projection.read_page``). Real series and lists or awards ("Featured In") share the view. The
        tree is the client's Series mode's own read (``build_series_tree``)."""
        from music_app.services import series_tree_projection
        from music_app.services.gallery_projection_postgres import gallery_projection_scope_key

        params = query_params or {}
        try:
            series_mbid = str(uuid.UUID(str(params.get("series") or "").strip()))
        except ValueError:
            series_mbid = ""
        page, rows = None, []
        with self._browse_connection_context() as connection, connection.transaction():
            _plan_keyed_reads(connection)
            try:
                # The stored MusicBrainz facts and Wikipedia introduction; a page load never asks either.
                page = series_tree_projection.read_page(
                    connection, series_mbid, params,
                    queue=lambda: series_tree_projection.queue_maintenance(self._config)) if series_mbid else None
            except series_tree_projection.SeriesPagesPending as error:
                raise GalleryProjectionPending(str(error)) from error
            album_ids = page["album_ids"] if page else []
            if album_ids:
                # The gallery's stored cards; an album not published there yet is still shown, from its own songs.
                rows = connection.execute(_SERIES_CARD_ROWS_SQL, {
                    "album_ids": album_ids,
                    "scope_key": gallery_projection_scope_key(_root_sidebar_view_state(params))}).fetchall()
                carded = {_row_mapping(row)["album_id"] for row in rows}
                if uncarded := [album_id for album_id in album_ids if album_id not in carded]:
                    rows += connection.execute(_series_page_rows_sql(), {"album_ids": uncarded}).fetchall()
        view = {
            "surface": {"active": "albums"},
            "query": "",
            "selected_artist": "",
            "all_artists_active": False,
            "selected_series": series_mbid,
            "series": None,
            "artist_groups": [],
            "primary_artist_groups": [],
            "family_artist_groups": [],
            "album_count": 0,
        }
        if page is None:
            return view
        stored = page["series"]
        series = {**_series_projection(stored), "disambiguation": stored["disambiguation"],
                  "member_count": stored["member_count"], "album_count": int(stored["album_count"])}
        if stored["extract"] and stored["url"]:
            series["wikipedia"] = {"extract": stored["extract"], "url": stored["url"]}
        order = {album_id: index for index, album_id in enumerate(album_ids)}
        albums = sorted(_root_album_browse_album_payloads(rows, series["name"], include_total_duration_seconds=True),
                        key=lambda album: order[album["album_id"]])
        return {**view, "series": series, "album_count": series["album_count"], "gallery_page": page["gallery_page"],
                "artist_groups": [{"artist": series["name"], "artist_display": series["name"], "albums": albums,
                                   "sections": [], "series": series}]}

    def build_series_tree(self, *, query_params: Mapping[str, object] | None = None) -> dict[str, object]:
        """The Series tree alone, counted like the Series view, for the Series mode, from its
        persisted projection (``series_tree_projection``): the tree switches without opening a
        gallery."""
        from music_app.services import series_tree_projection

        with self._connect_to_database() as connection:
            return series_tree_projection.read_tree(
                connection, query_params, queue=lambda: series_tree_projection.queue_maintenance(self._config))

    def build_album_top_payload(
        self, *, account_id: int, library_id: int, ref: str, query_params: Mapping[str, object] | None = None,
    ) -> dict[str, object] | None:
        """One page of an account's Album Top as a gallery: its albums in its own order, whatever their artist,
        from the root gallery's stored cards; each carries its number in the whole top. `rated=1` keeps the rated
        ones, `rated=0` the others. None when the account has no such list."""
        from music_app.services import playlist_import, saved_lists
        from music_app.services.gallery_projection_postgres import (
            gallery_projection_context, load_saved_list_occurrences,
        )

        params = query_params or {}
        view_state = _root_sidebar_view_state(params)
        cursor = str(params.get("gallery_cursor") or "")
        shown = str(params.get("rated") or "")
        rated = {"1": True, "0": False}.get(shown)
        with self._browse_connection_context() as connection:
            saved = saved_lists.find_list(connection, account_id, library_id, saved_lists.ALBUM_TOP, ref)
            if saved is None:
                return None
            if not cursor:
                playlist_import.relink(connection, saved["id"], library_id)
                connection.commit()
            _plan_keyed_reads(connection)
            context = gallery_projection_context(connection)
            page = load_saved_list_occurrences(connection, context, view_state, saved["id"], cursor=cursor, rated=rated)
            if page is None:
                raise GalleryProjectionPending("Gallery is being prepared.")
            numbered, following, kept = page
            occurrences = [occurrence for _number, occurrence in numbered]
            order = {}
            for number, occurrence in numbered:
                order.setdefault(occurrence["album_id"], number)
            rows = _with_track_rollups(connection.execute(_root_gallery_page_rows_sql(), {
                **_root_sidebar_params(view_state), "gallery_album_ids": list(order),
            }).fetchall(), occurrences) if order else []
            albums = sorted(_root_album_browse_album_payloads(rows, saved["title"], include_total_duration_seconds=True),
                            key=lambda album: order[album["album_id"]])
            for album in albums:
                album["album_top_number"] = order[album["album_id"]]
            # Sorted by artist, the albums can stand under the artists they were sorted by.
            grouped = saved["group_artists"] and saved["album_order"] == saved_lists.ARTIST
            artists = {row["album_id"]: row["artist_name"] for row in rows} if grouped else {}
            groups: dict[str, list[dict[str, object]]] = {}
            for album in albums:
                groups.setdefault(artists.get(album["album_id"]) or saved["title"], []).append(album)
            self._attach_duplicate_sources(albums, indexed=True, evaluate_marks=False, connection=connection)
            self._apply_private_album_rating_overlays(albums, source_rows=rows, connection=connection)
        return {
            "surface": {"active": "albums"},
            "query": "",
            "selected_artist": "",
            "all_artists_active": False,
            "selected_album_top": saved["ref"],
            "album_top": {"ref": saved["ref"], "title": saved["title"], "count": saved["count"],
                          "seconds": saved["playing_seconds"], "order": saved["album_order"], "arranged": saved["arranged"],
                          **{name: saved[name] for name in saved_lists.SWITCHES},
                          "rated": shown if rated is not None else "", "rated_count": kept},
            "artist_groups": [{"artist": name, "artist_display": name, "albums": listed, "sections": []}
                              for name, listed in groups.items()],
            "primary_artist_groups": [],
            "family_artist_groups": [],
            # The cursor is a place in the list's order, so a change elsewhere in the list never restarts the reading.
            "gallery_page": {"revision": saved["ref"], "has_previous": False, "previous_cursor": None,
                             "has_more": following is not None, "next_cursor": following},
            # The list's own count: no album is loaded or read to count them.
            "album_count": saved["count"],
        }

    def build_search_payload(
        self,
        *,
        query_params: Mapping[str, object] | None = None,
        library_state: Mapping[str, object] | None = None,
    ) -> dict[str, object]:
        with self._search_connection_context() as connection:
            connection.execute(
                "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
            )
            payload = self._build_search_payload_from_snapshot(
                query_params=query_params,
                library_state=library_state,
                connection=connection,
            )
            payload["library_non_album_search_match"] = self._library_loose_tracks_search_match(
                connection, query_params,
            )
            return payload

    def _build_search_payload_from_snapshot(
        self,
        *,
        query_params: Mapping[str, object] | None = None,
        library_state: Mapping[str, object] | None = None,
        connection: Any,
    ) -> dict[str, object]:
        started_at = perf_counter()
        started_cpu = thread_time()
        phase_ms: dict[str, float] = {}
        params = query_params or {}
        view_state = _root_sidebar_view_state(params)
        query = str(params.get("q") or "").strip()
        requested_all_artists = _request_flag(params.get("all_artists"))
        omit_sidebar = _request_flag(params.get("omit_sidebar"))

        aliases_started_at = started_at
        # By key: the names the query can match now, the names its rows show as they load (owner, 12-04).
        relation_alias_maps = self._load_keyed_alias_maps(query, connection=connection)
        alias_to_canonical = relation_alias_maps["alias_to_canonical"]
        canonical_to_aliases = relation_alias_maps["canonical_to_aliases"]
        search_rows: _SearchPreviewRows | None = None
        canonical_search_rows: list[object] | None = None
        selected_artist_preview_rows: list[object] | None = None
        exact_artist_match = ""
        if (
            relation_alias_maps.get("projection_stale_reason")
            == "projection_not_ready"
            and self._artist_search_projection_is_authoritative(
                connection=connection,
            )
        ):
            # A stale status alone does not invalidate matching source data.
            # Validate its builder and fingerprints in this same snapshot.
            relation_alias_maps = {
                **relation_alias_maps,
                "projection_stale_reason": "",
            }
        projection_stale_reason = str(
            relation_alias_maps.get("projection_stale_reason") or ""
        )
        rebuilding_complete_projection = bool(projection_stale_reason) and _relation_aliases_servable(
            relation_alias_maps
        )
        # No relations to serve (none published, removed, or only a scan's stale marker) while their runtime owner
        # (start-up readiness or its retry) builds them: a query searches the inventory ungrouped, as root browse
        # shows it then, instead of waiting out the build and the retry's backoff.
        runtime_rebuild_inventory_search = (
            bool(query)
            and not requested_all_artists
            and isinstance(library_state, Mapping)
            and library_state.get("relation_projection_ready") is False
        )
        if (
            projection_stale_reason
            and not rebuilding_complete_projection
            and not runtime_rebuild_inventory_search
        ):
            raise SearchProjectionPending("Artist relationships are being prepared.")
        phase_ms["aliases"] = (perf_counter() - aliases_started_at) * 1000
        if query and not requested_all_artists:
            exact_match_started_at = perf_counter()
            exact_match_search_rows_ms = 0.0
            exact_artist_match = self._exact_search_artist_match(
                query,
                relation_alias_maps,
                view_state,
                connection=connection,
            )
            if (
                not exact_artist_match
                and projection_stale_reason
                and not rebuilding_complete_projection
                and not runtime_rebuild_inventory_search
            ):
                raise SearchProjectionPending(
                    "Artist relationships are being prepared."
                )
            if exact_artist_match and _multi_values(params, "category"):
                search_rows_started_at = perf_counter()
                search_rows = _with_alias_names(relation_alias_maps, self._load_search_rows(
                    query,
                    view_state,
                    alias_to_canonical=alias_to_canonical,
                    canonical_to_aliases=canonical_to_aliases,
                    include_missing=True,
                    connection=connection,
                ))
                search_rows_elapsed_ms = (
                    perf_counter() - search_rows_started_at
                ) * 1000
                exact_match_search_rows_ms += search_rows_elapsed_ms
                phase_ms["search_rows"] = (
                    phase_ms.get("search_rows", 0.0) + search_rows_elapsed_ms
                )
                canonical_search_rows = _canonicalize_artist_rows(
                    search_rows,
                    alias_to_canonical,
                )
                if not _search_rows_include_artist(canonical_search_rows, exact_artist_match):
                    exact_artist_match = ""
            phase_ms["aliases"] += max(
                0.0,
                (perf_counter() - exact_match_started_at) * 1000
                - exact_match_search_rows_ms,
            )
        if exact_artist_match:
            sidebar_started_at = perf_counter()
            sidebar_search_rows_ms = 0.0
            sidebar_artist_groups = []
            search_missing_album_rows: list[object] | None = None
            if not omit_sidebar:
                exact_artist_scope = _expanded_artist_names(
                    exact_artist_match,
                    alias_to_canonical,
                    canonical_to_aliases,
                )
                if search_rows is None:
                    search_rows_started_at = perf_counter()
                    search_rows = (
                        _with_alias_names(relation_alias_maps, self._load_search_rows(
                            query,
                            view_state,
                            alias_to_canonical=alias_to_canonical,
                            canonical_to_aliases=canonical_to_aliases,
                            include_missing=True,
                            connection=connection,
                        ))
                        if any(character.isalnum() for character in query)
                        else _with_alias_names(relation_alias_maps, self._load_artist_preview_rows(
                            _expanded_artist_name_list(
                                exact_artist_scope,
                                alias_to_canonical,
                                canonical_to_aliases,
                            ),
                            view_state,
                            connection=connection,
                        ))
                    )
                    sidebar_search_rows_ms = (
                        perf_counter() - search_rows_started_at
                    ) * 1000
                    phase_ms["search_rows"] = (
                        phase_ms.get("search_rows", 0.0)
                        + sidebar_search_rows_ms
                    )
                if canonical_search_rows is None:
                    canonical_search_rows = _canonicalize_artist_rows(
                        search_rows,
                        alias_to_canonical,
                    )
                search_missing_album_rows = list(
                    getattr(search_rows, "missing_album_rows", [])
                )
                sidebar_artist_groups = _search_tree_artist_groups(
                    canonical_search_rows,
                    search_missing_album_rows,
                    query=query,
                    view_state=view_state,
                    alias_to_canonical=alias_to_canonical,
                    canonical_to_aliases=canonical_to_aliases,
                )
                exact_artist_key = local_inventory_identity_key(exact_artist_match)
                # A name MusicBrainz splits per album may keep no albums of its own
                # (every Twin Name album proven): its first split group stands in for it.
                if not any(
                    local_inventory_identity_key(str(group.get("artist") or "")) == exact_artist_key
                    for group in sidebar_artist_groups
                ):
                    exact_artist_match = next((
                        str(group.get("artist") or "")
                        for group in sidebar_artist_groups
                        if exact_artist_key in _split_label_base_keys(group.get("artist"))
                    ), exact_artist_match)
                    exact_artist_key = local_inventory_identity_key(exact_artist_match)
                selected_artist_preview_rows = [
                    row
                    for row in canonical_search_rows
                    if local_inventory_identity_key(
                        str(_row_mapping(row).get("artist_name") or "")
                    )
                    == exact_artist_key
                ]
            if not omit_sidebar:
                phase_ms["sidebar"] = max(
                    0.0,
                    (perf_counter() - sidebar_started_at) * 1000
                    - sidebar_search_rows_ms,
                )
            delegated_params = _clone_query_params_mapping(params)
            delegated_params["artist"] = exact_artist_match
            if "surface" not in delegated_params:
                delegated_params["surface"] = "albums"
            selected_payload_started_at = perf_counter()
            payload = self.build_selected_artist_payload(
                query_params=delegated_params,
                library_state=library_state,
                _relation_alias_maps=relation_alias_maps,
                _search_sidebar_artist_groups=sidebar_artist_groups,
                _selected_artist_preview_rows=selected_artist_preview_rows,
                _search_missing_album_rows=search_missing_album_rows,
                _exclude_primary_from_family_preview=True,
                _search_phase_ms=phase_ms,
                _connection=connection,
            )
            phase_ms["selected_payload"] = (
                perf_counter() - selected_payload_started_at
            ) * 1000
            finalize_started_at = perf_counter()
            search_context = payload.get("search_context")
            if isinstance(search_context, dict):
                search_context["selected_artist_source"] = "auto_top_match"
            primary_artist_groups = list(payload.get("primary_artist_groups") or [])
            family_artist_groups = list(payload.get("family_artist_groups") or [])
            rendered_artist_groups = _render_selected_artist_artist_groups(
                primary_artist_groups,
                family_artist_groups,
                family_display_mode=_selected_artist_family_display_mode(query_params),
            )
            payload["artist_groups"] = rendered_artist_groups
            if not omit_sidebar:
                sidebar_groups = _exact_search_tree_groups(
                    exact_artist_match,
                    rendered_artist_groups,
                    sidebar_artist_groups,
                    [
                        *canonical_search_rows,
                        *_canonicalize_artist_rows(search_missing_album_rows or [], alias_to_canonical),
                    ],
                    query=query,
                    canonical_to_aliases=canonical_to_aliases,
                )
                # The auto-selected best match leads the gallery; the tree stays alphabetical.
                payload["artists_sidebar"] = _artists_sidebar_from_groups(
                    sidebar_groups,
                    alphabetical=True,
                )
                payload["artist_count"] = len(sidebar_groups)
                selected_family_keys = {
                    _artist_display_dedupe_key(str(group.get("artist") or "").strip())
                    for group in rendered_artist_groups
                    if str(group.get("artist") or "").strip()
                }
                payload["show_all_artists_sidebar_link"] = any(
                    _artist_display_dedupe_key(str(group.get("artist") or "").strip())
                    not in selected_family_keys
                    for group in sidebar_groups
                    if str(group.get("artist") or "").strip()
                )
                _queue_display_cover_variants_for_groups(
                    self._config,
                    sidebar_artist_groups,
                    limit=_SEARCH_ALL_ARTISTS_DISPLAY_COVER_QUEUE_LIMIT,
                )
            phase_ms["finalize"] = (
                perf_counter() - finalize_started_at
            ) * 1000
            _log_search_payload_timing(
                elapsed_ms=(perf_counter() - started_at) * 1000,
                thread_cpu_ms=(thread_time() - started_cpu) * 1000,
                phase_ms=phase_ms,
                payload=payload,
                exact_artist_match=True,
                omit_sidebar=omit_sidebar,
                matched_album_count=None if search_rows is None else len(search_rows),
            )
            return payload
        support_state_started_at = perf_counter()
        support_state = self._inventory_repository.load_support_state(
            connection=connection,
        )
        phase_ms["support_state"] = (
            perf_counter() - support_state_started_at
        ) * 1000
        if search_rows is None:
            search_rows_started_at = perf_counter()
            search_rows = _with_alias_names(relation_alias_maps, self._load_search_rows(
                query,
                view_state,
                alias_to_canonical=alias_to_canonical,
                canonical_to_aliases=canonical_to_aliases,
                include_missing=True,
                connection=connection,
            ))
            phase_ms["search_rows"] = (
                phase_ms.get("search_rows", 0.0)
                + (perf_counter() - search_rows_started_at) * 1000
            )
        grouping_family_started_at = perf_counter()
        grouping_subphase_started_at = grouping_family_started_at
        rows = (
            canonical_search_rows
            if canonical_search_rows is not None
            else _canonicalize_artist_rows(search_rows, alias_to_canonical)
        )
        artist_groups = _search_artist_groups(rows, query=query)
        phase_ms["grouping_search_rows"] = (
            perf_counter() - grouping_subphase_started_at
        ) * 1000
        grouping_subphase_started_at = perf_counter()
        _merge_missing_albums_into_artist_groups(
            artist_groups,
            _missing_album_projection_payloads(
                list(getattr(search_rows, "missing_album_rows", [])),
                view_state=view_state,
                query=query,
                alias_to_canonical=alias_to_canonical,
                canonical_to_aliases=canonical_to_aliases,
            ),
            alias_to_canonical=alias_to_canonical,
        )
        phase_ms["grouping_missing_albums"] = (
            perf_counter() - grouping_subphase_started_at
        ) * 1000
        grouping_subphase_started_at = perf_counter()
        artist_groups.sort(key=lambda group: _search_artist_group_sort_key(
            str(group.get("artist") or ""), query=query,
        ))
        phase_ms["grouping_sort"] = (
            perf_counter() - grouping_subphase_started_at
        ) * 1000
        grouping_subphase_started_at = perf_counter()
        _queue_display_cover_variants_for_groups(
            self._config,
            artist_groups,
            limit=1,
            priority="interactive",
        )
        phase_ms["grouping_cover_queue"] = (
            perf_counter() - grouping_subphase_started_at
        ) * 1000
        grouping_subphase_started_at = perf_counter()
        selected_artist = "" if requested_all_artists else _top_search_selected_artist(
            artist_groups, query=query, canonical_to_aliases=canonical_to_aliases,
            kept_artist=str(params.get("keep_artist") or "").strip(),
        )
        family_context = _selected_artist_family_context_from_state(
            selected_artist,
            config=self._config,
            connect=self._connect,
            alias_to_canonical=alias_to_canonical,
            canonical_to_aliases=canonical_to_aliases,
            connection=connection,
            include_alias_names=relation_alias_maps.get("include_names"),
        ) if selected_artist else {
            "family_artists": [],
            "alias_to_canonical": {},
            "canonical_to_aliases": {},
        }
        if _family_all_albums(params):
            family_context = {**family_context, "family": family_with_all_albums(family_context.get("family"))}
        phase_ms["grouping_family_context"] = (
            perf_counter() - grouping_subphase_started_at
        ) * 1000
        grouping_subphase_started_at = perf_counter()
        family_artists = list(family_context["family_artists"])
        missing_family_artists = family_artists
        family_preview_rows = (
            _with_alias_names(relation_alias_maps, self._load_artist_preview_rows(
                _expanded_artist_name_list(
                    missing_family_artists,
                    alias_to_canonical,
                    canonical_to_aliases,
                ),
                view_state,
                connection=connection,
                family_only=True,
            ))
            if selected_artist and missing_family_artists
            else []
        )
        phase_ms["grouping_family_preview"] = (
            perf_counter() - grouping_subphase_started_at
        ) * 1000
        grouping_subphase_started_at = perf_counter()
        primary_artist_groups = (
            _selected_artist_groups_from_existing_groups(
                selected_artist,
                artist_groups,
                alias_to_canonical=family_context["alias_to_canonical"],
                canonical_to_aliases=family_context["canonical_to_aliases"],
            )
            if selected_artist and not requested_all_artists
            else []
        )

        family_artist_groups = (
            _selected_artist_family_groups_from_preview_rows(
                missing_family_artists,
                family_preview_rows,
                alias_to_canonical=family_context["alias_to_canonical"],
                canonical_to_aliases=family_context["canonical_to_aliases"],
                album_lineups=(family_context.get("family") or {}).get("album_lineups"),
            )
            if selected_artist and not requested_all_artists
            else []
        )
        selected_artist_family_filters = (
            _selected_artist_family_filter_payloads(
                selected_artist,
                family_artists,
                family_context["alias_to_canonical"],
                family_context["canonical_to_aliases"],
            )
            if selected_artist and not requested_all_artists
            else []
        )
        rendered_artist_groups = (
            _render_selected_artist_artist_groups(
                primary_artist_groups,
                family_artist_groups,
                family_display_mode=_selected_artist_family_display_mode(query_params),
            )
            if selected_artist and not requested_all_artists
            else artist_groups
        )
        phase_ms["grouping_family_render"] = (
            perf_counter() - grouping_subphase_started_at
        ) * 1000
        grouping_subphase_started_at = perf_counter()
        self._attach_duplicate_sources(
            _album_payloads_from_groups([
                *rendered_artist_groups,
                *primary_artist_groups,
                *family_artist_groups,
            ]),
            indexed=True,
            connection=connection,
        )
        phase_ms["grouping_duplicate_overlay"] = (
            perf_counter() - grouping_subphase_started_at
        ) * 1000
        grouping_subphase_started_at = perf_counter()
        self._apply_private_album_rating_overlays(
            _album_payloads_from_groups(
                [*rendered_artist_groups, *primary_artist_groups, *family_artist_groups]
            ),
            source_rows=[*rows, *family_preview_rows],
            connection=connection,
            ensure_gallery_summary=True,
        )
        phase_ms["grouping_rating_overlay"] = (
            perf_counter() - grouping_subphase_started_at
        ) * 1000
        grouping_subphase_started_at = perf_counter()
        non_album_scope_artists = (
            _expanded_artist_name_list(
                [selected_artist, *family_artists],
                family_context["alias_to_canonical"],
                family_context["canonical_to_aliases"],
            )
            if selected_artist and not requested_all_artists
            else [
                str(group.get("artist") or "").strip()
                for group in artist_groups
                if str(group.get("artist") or "").strip()
            ]
        )
        load_non_album_tracks = _should_load_non_album_tracks(params)
        include_library_wide_non_album = _request_flag(params.get("include_library_wide_non_album"))
        loaded_non_album_entries = (
            self._load_non_album_entries(
                view_state=view_state,
                include_alias_names=relation_alias_maps.get("include_names"),
                alias_to_canonical=(
                    family_context["alias_to_canonical"]
                    if selected_artist and not requested_all_artists
                    else alias_to_canonical
                ),
                canonical_to_aliases=(
                    family_context["canonical_to_aliases"]
                    if selected_artist and not requested_all_artists
                    else canonical_to_aliases
                ),
                visible_artist_names=non_album_scope_artists,
                query=query,
                connection=connection,
                include_library_wide=include_library_wide_non_album,
            )
            if load_non_album_tracks
            else []
        )
        library_non_album_entries = None
        if isinstance(loaded_non_album_entries, tuple):
            non_album_entries, library_non_album_entries = loaded_non_album_entries
        else:
            non_album_entries = loaded_non_album_entries
        non_album_tracks = build_non_album_track_list(
            non_album_entries,
            config=self._config,
        )
        phase_ms["grouping_non_album"] = (
            perf_counter() - grouping_subphase_started_at
        ) * 1000
        grouping_subphase_started_at = perf_counter()
        direct_match_artists = [str(group.get("artist") or "").strip() for group in artist_groups]
        album_count = (
            len(_selected_artist_included_album_payloads(primary_artist_groups, family_artist_groups))
            if selected_artist and not requested_all_artists
            else sum(len(group.get("albums") or []) for group in artist_groups)
        )
        search_filters = _build_search_filter_state()
        search_context = _build_legacy_search_context(
            committed_query=query,
            selected_artist=selected_artist,
            requested_artist="",
            requested_all_artists=requested_all_artists,
            direct_match_artists=direct_match_artists,
            related_match_artists=[],
            search_filters=search_filters,
            artist_name_match_artists=[
                artist
                for artist in direct_match_artists
                if _artist_name_matches_search_query(
                    query,
                    artist,
                    canonical_to_aliases.get(artist, []),
                )
            ],
        )
        phase_ms["grouping_context"] = (
            perf_counter() - grouping_subphase_started_at
        ) * 1000
        phase_ms["grouping_family"] = (
            perf_counter() - grouping_family_started_at
        ) * 1000
        finalize_started_at = perf_counter()
        selected_family_keys = {
            _artist_display_dedupe_key(str(family_artist or "").strip())
            for family_artist in [selected_artist, *family_artists]
            if str(family_artist or "").strip()
        }
        payload = {
            "surface": _build_view_surface_payload("albums"),
            "shell_layout": _build_shell_layout_payload(
                active_surface="albums",
                selected_artist=selected_artist,
                local_tree_submode="",
            ),
            "artist_groups": rendered_artist_groups,
            "primary_artist_groups": primary_artist_groups,
            "family_artist_groups": family_artist_groups,
            "related_artists": family_artists,
            "artist_family_filters": selected_artist_family_filters,
            "artist_family": artist_family_payload(
                family_context.get("family"), selected_artist, family_artists,
                partial(_canonical_artist_name, alias_to_canonical=family_context["alias_to_canonical"])),
            "album_count": album_count,
            "artist_count": (
                len(_selected_artist_visible_artist_names(primary_artist_groups, family_artist_groups))
                if selected_artist and not requested_all_artists
                else len(artist_groups)
            ),
            "query": query,
            "search_filters": search_filters,
            "search_filter_contract": _build_search_filter_contract(),
            "search_query_contract": _build_search_query_contract(),
            "selected_artist": selected_artist,
            "all_artists_active": requested_all_artists and not selected_artist,
            "show_all_artists_sidebar_link": (
                requested_all_artists
                or not selected_artist
                or any(
                    _artist_display_dedupe_key(str(group.get("artist") or "").strip())
                    not in selected_family_keys
                    for group in artist_groups
                    if str(group.get("artist") or "").strip()
                )
            ),
            "related_filter_artists": [],
            "primary_filter_active": False,
            "gallery_scope": view_state["gallery_scope"],
            "gallery_display_mode": view_state["gallery_display_mode"],
            "gallery_scale_percent": view_state["gallery_scale_percent"],
            "local_tree_submode": "",
            "visible_library_categories": view_state["visible_library_categories"],
            "app_name": str(self._config_value("APP_NAME", "Album Haven")),
            "app_version": str(self._config_value("APP_VERSION", RELEASE_VERSION)),
            "ignored_version_keys": support_state["ignored_version_keys"],
            "manual_version_links": support_state["manual_version_links"],
            "non_album_tracks": non_album_tracks,
            "non_album_tracks_deferred": not load_non_album_tracks,
            "non_album_exception_values": sorted(set(NON_ALBUM_EXCEPTION_VALUES.values())),
            "listen_through_scope_candidates": (
                _selected_artist_listen_through_scope_candidates(
                    selected_artist=selected_artist,
                    primary_artist_groups=primary_artist_groups,
                    family_artist_groups=family_artist_groups,
                    selected_artist_family_filters=selected_artist_family_filters,
                )
                if selected_artist and not requested_all_artists
                else {}
            ),
            "viewer_opinion_preferences": build_viewer_opinion_preferences_payload({}),
            "popularity_browse": build_popularity_browse_payload(viewer_opinion_preferences={}),
            **(
                {"selected_artist_family_display_mode": _selected_artist_family_display_mode(query_params)}
                if selected_artist else {}
            ),
            "payload_tier": "full",
            "persistence_backend": PERSISTENCE_BACKEND_POSTGRES,
            "persistence_seam": _LIBRARY_BROWSE_SEAM_ID,
            "view_data_source": _SOURCE_TELEMETRY,
        }
        if search_context is not None:
            payload["search_context"] = search_context
        if library_non_album_entries is not None:
            payload["library_non_album_tracks"] = build_non_album_track_list(
                library_non_album_entries,
                config=self._config,
            )
        phase_ms["finalize"] = (
            perf_counter() - finalize_started_at
        ) * 1000
        if not omit_sidebar:
            sidebar_started_at = perf_counter()
            sidebar_groups = (
                _merge_artist_groups_for_sidebar(
                    rendered_artist_groups,
                    artist_groups,
                )
                if selected_artist and not requested_all_artists
                else artist_groups
            )
            payload["artists_sidebar"] = _artists_sidebar_from_groups(
                sidebar_groups,
                alphabetical=True,
            )
            payload["artist_count"] = len(sidebar_groups)
            phase_ms["sidebar"] = (
                perf_counter() - sidebar_started_at
            ) * 1000
        finalize_started_at = perf_counter()
        _queue_display_cover_variants_for_groups(
            self._config,
            rendered_artist_groups if selected_artist and not requested_all_artists else artist_groups,
        )
        phase_ms["finalize"] += (
            perf_counter() - finalize_started_at
        ) * 1000
        _log_search_payload_timing(
            elapsed_ms=(perf_counter() - started_at) * 1000,
            thread_cpu_ms=(thread_time() - started_cpu) * 1000,
            phase_ms=phase_ms,
            payload=payload,
            exact_artist_match=False,
            omit_sidebar=omit_sidebar,
            matched_album_count=len(search_rows),
        )
        return payload

    def _build_utility_projection_once(
        self,
        kind: str,
        cached: Callable[[], dict[str, object] | None],
        build: Callable[[int | None], dict[str, object]],
    ) -> dict[str, object]:
        """Concurrent requests share one build of a projection: the others wait
        and read what it cached, or build again if it was invalidated meanwhile."""
        cache_key = self._utility_projection_cache_key(kind)
        while True:
            payload = cached()
            if payload is not None:
                return payload
            if cache_key is None:
                return build(None)
            with _UTILITY_PROJECTION_CACHE_LOCK:
                flight = _UTILITY_PROJECTION_SINGLEFLIGHT.get(cache_key)
                if flight is None:
                    flight = Event()
                    _UTILITY_PROJECTION_SINGLEFLIGHT[cache_key] = flight
                    generation = _UTILITY_PROJECTION_GENERATIONS.setdefault(cache_key, 0)
                    break
            flight.wait()
        try:
            return build(generation)
        finally:
            with _UTILITY_PROJECTION_CACHE_LOCK:
                if _UTILITY_PROJECTION_SINGLEFLIGHT.get(cache_key) is flight:
                    _UTILITY_PROJECTION_SINGLEFLIGHT.pop(cache_key, None)
                    flight.set()

    def build_problematic_files_payload(self, *, musicbrainz_owner: bool = False) -> dict[str, object]:
        """The complete list, read from the persisted index (or its indexing state); the index's MusicBrainz
        labels are the library owner's alone (``musicbrainz_owner``).

        A repository that does not use the index (its own connections: tools and
        tests) evaluates the library directly; the server never does.
        """
        indexed = self._indexed_problematic_list(musicbrainz_owner=musicbrainz_owner)
        if indexed is not None:
            return indexed
        payload = self._build_problematic_files_payload_uncached()
        payload["projection_cache_status"] = "evaluated"
        return payload

    def _build_problematic_files_payload_uncached(self) -> dict[str, object]:
        with self._connect_to_database() as connection:
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            connection.execute("SET LOCAL work_mem = '16MB'")
            connection.execute("SET LOCAL jit = off")
            payload = self._build_problematic_files_payload_from_rows(
                connection=connection,
                rows=_lay_pending_ignored_repairs(self._load_problematic_file_rows(connection=connection), connection),
            )
        return payload

    def build_problematic_files_page(
        self, *, limit: int, cursor: str = "", reasons: tuple[str, ...] = (), musicbrainz_owner: bool = False,
    ) -> dict[str, object]:
        """A page of the list; with ``reasons``, only albums with one of those filter reasons."""
        if limit < 1 or limit > 200:
            raise ValueError("Problematic Files page limit must be between 1 and 200.")
        indexed = self._indexed_problematic_page(limit=limit, cursor=cursor, reasons=reasons,
                                                 musicbrainz_owner=musicbrainz_owner)
        if indexed is not None:
            return indexed
        return self._evaluated_problematic_page(limit=limit, cursor=cursor, reasons=reasons)

    def _evaluated_problematic_page(
        self, *, limit: int, cursor: str, needle: str = "", reasons: tuple[str, ...] = (),
    ) -> dict[str, object]:
        """A page of the directly evaluated list, with the index's cursors."""
        scope = _problematic_cursor_scope(needle, reasons)
        after: tuple[str, str, str, str] | None = None
        if cursor:
            after = (
                _decode_problematic_search_cursor(cursor, scope) if scope
                else _decode_problematic_page_cursor(cursor)
            )[0]
        payload = self.build_problematic_files_payload()
        items = sorted(
            (item for item in payload["items"]
             if (not needle or _problematic_summary_matches_query(item, needle))
             and (not reasons or set(reasons) & {
                 _problematic_filter_reason(reason) for reason in item.get("problem_reasons") or ()})
             and (after is None or _problematic_summary_sort_key(item) > after)),
            key=_problematic_summary_sort_key,
        )
        has_more = len(items) > limit
        items = items[:limit]
        next_cursor = ""
        if has_more and items:
            last = _problematic_summary_sort_key(items[-1])
            next_cursor = (
                _encode_problematic_search_cursor(last, _PROBLEMATIC_INDEX_CURSOR_GENERATION, scope) if scope
                else _encode_problematic_page_cursor(last, _PROBLEMATIC_INDEX_CURSOR_GENERATION)
            )
        initial_detail = payload.get("initial_detail")
        return {
            **payload,
            "items": items,
            "count": len(items),
            "initial_detail": (
                initial_detail if not scope and after is None and items
                and isinstance(initial_detail, Mapping) and initial_detail.get("key") == items[0].get("key")
                else None
            ),
            "complete": bool(scope) and not has_more,
            "has_more": has_more,
            "next_cursor": next_cursor,
            "cursor_restarted": False,
            "total_candidate_count": None,
            "problem_reason_types": _problematic_filter_reason_types(items),
        }

    def _problematic_indexing_payload(self) -> dict[str, object] | None:
        """An empty answer with the backfill's progress while the index first fills."""
        progress = problematic_index.indexing_progress(self)
        if progress is None:
            return None
        return {
            "items": [],
            "count": 0,
            "initial_detail": None,
            "complete": False,
            "has_more": False,
            "next_cursor": "",
            "cursor_restarted": False,
            "total_candidate_count": None,
            "projection_cache_status": "indexing",
            "indexing": progress,
            "problem_reason_types": [],
            "persistence_backend": PERSISTENCE_BACKEND_POSTGRES,
            "persistence_seam": _LIBRARY_BROWSE_SEAM_ID,
            "view_data_source": _SOURCE_TELEMETRY,
        }

    def _indexed_problematic_list(self, *, musicbrainz_owner: bool = False) -> dict[str, object] | None:
        """The complete list from the persisted index, with the first item's detail."""
        items = problematic_index.read_page(self, limit=None, after=None, musicbrainz_owner=musicbrainz_owner)
        if items is None:
            return self._problematic_indexing_payload()
        initial_detail = self._indexed_initial_detail(items[0]) if items else None
        return {
            "items": items,
            "count": len(items),
            "initial_detail": initial_detail,
            "complete": True,
            "has_more": False,
            "next_cursor": "",
            "cursor_restarted": False,
            "total_candidate_count": len(items),
            "projection_cache_status": "indexed",
            "problem_reason_types": _problematic_filter_reason_types(items),
            "persistence_backend": PERSISTENCE_BACKEND_POSTGRES,
            "persistence_seam": _LIBRARY_BROWSE_SEAM_ID,
            "view_data_source": _SOURCE_TELEMETRY,
        }

    def _indexed_initial_detail(self, item: Mapping[str, object]) -> dict[str, object] | None:
        """The opened first item's detail, with the MusicBrainz labels its row carries."""
        detail = self.build_problematic_file_detail_payload(item["key"])
        return musicbrainz_problem_labels.carry_labels(item, detail) if isinstance(detail, dict) else detail

    def _indexed_problematic_page(
        self, *, limit: int, cursor: str, needle: str = "", reasons: tuple[str, ...] = (),
        musicbrainz_owner: bool = False,
    ) -> dict[str, object] | None:
        """A page (or search page) read from the persisted index; None until it is ready."""
        scope = _problematic_cursor_scope(needle, reasons)
        after: tuple[str, str, str, str] | None = None
        cursor_restarted = False
        if cursor:
            after, cursor_generation = (
                _decode_problematic_search_cursor(cursor, scope) if scope
                else _decode_problematic_page_cursor(cursor)
            )
            if cursor_generation != _PROBLEMATIC_INDEX_CURSOR_GENERATION:
                after, cursor_restarted = None, True
        opening = after is None and not scope
        # The first page's phases, for the route's timing line (owner, 2026-12-09: "PF is still seconds").
        phase_ms = self.last_problematic_page_phase_ms = {}
        answer: dict[str, object] = {}
        if opening:
            read = problematic_index.read_first_page(self, limit=limit, phase_ms=phase_ms,
                                                     musicbrainz_owner=musicbrainz_owner, answer=answer)
            items, reason_types, index_revision = read if read is not None else (None, [], None)
        else:
            index_revision = None
            items = problematic_index.read_page(self, limit=limit, after=after, needle=needle, reasons=reasons,
                                                musicbrainz_owner=musicbrainz_owner)
        if items is None:
            return self._problematic_indexing_payload()
        has_more = len(items) > limit
        items = items[:limit]
        next_cursor = ""
        if has_more and items:
            last = _problematic_summary_sort_key(items[-1])
            next_cursor = (
                _encode_problematic_search_cursor(last, _PROBLEMATIC_INDEX_CURSOR_GENERATION, scope) if scope
                else _encode_problematic_page_cursor(last, _PROBLEMATIC_INDEX_CURSOR_GENERATION)
            )
        # The first page opens on its first album's detail (no separate detail request), and names every
        # filter reason of the list, which no client holds in full.
        detail_started = perf_counter()
        initial_detail = self._indexed_initial_detail(items[0]) if items and opening else None
        phase_ms["initial_detail"] = round((perf_counter() - detail_started) * 1000, 2)
        return {
            **answer,
            "items": items,
            "count": len(items),
            "initial_detail": initial_detail,
            "complete": bool(scope) and not has_more,
            "has_more": has_more,
            "next_cursor": next_cursor,
            "cursor_restarted": cursor_restarted,
            "total_candidate_count": None,
            "projection_cache_status": "indexed",
            "problem_reason_types": reason_types if opening else _problematic_filter_reason_types(items),
            # The index revision the first page was read at: an open list reads again once /status reports another.
            "index_revision": index_revision,
            "persistence_backend": PERSISTENCE_BACKEND_POSTGRES,
            "persistence_seam": _LIBRARY_BROWSE_SEAM_ID,
            "view_data_source": _SOURCE_TELEMETRY,
        }

    def build_problematic_files_search(
        self,
        query: str,
        *,
        limit: int = 50,
        cursor: str = "",
        reasons: tuple[str, ...] = (),
        musicbrainz_owner: bool = False,
    ) -> dict[str, object]:
        """Every problematic album whose summary text contains ``query`` (and, with ``reasons``, that has one
        of those filter reasons), a page at a time."""
        needle = str(query or "").strip().lower()
        if not needle:
            raise ValueError("Problematic Files search needs a query.")
        if limit < 1 or limit > 200:
            raise ValueError("Problematic Files search limit must be between 1 and 200.")
        page = self._indexed_problematic_page(limit=limit, cursor=cursor, needle=needle, reasons=reasons,
                                              musicbrainz_owner=musicbrainz_owner)
        if page is None:
            page = self._evaluated_problematic_page(limit=limit, cursor=cursor, needle=needle, reasons=reasons)
        page.update(query=query, search_truncated=False)
        return page

    def _build_problematic_files_payload_from_rows(
        self,
        *,
        connection: Any,
        rows: list[object],
        missing_rows: list[object] | None = None,
        include_initial_detail: bool = True,
        cache_albums: bool = False,
        album_ids: Iterable[int] | None = None,
    ) -> dict[str, object]:
        """``album_ids``: only these albums (and loose groups) become items. ``rows`` also holds the other albums
        of their folders, evidence for the asked albums' copies and folders; those albums' own copies and labels
        were not read, so an item built for one would be incomplete.

        An album whose files are all missing is listed from ``missing_rows`` or not at all, never by the tags of
        an album without a cover or tracks."""
        resolved_missing_rows = (
            self._load_missing_album_rows(connection=connection)
            if missing_rows is None
            else missing_rows
        )
        missing_album_ids = {_row_mapping(row).get("album_id") for row in resolved_missing_rows} - {None}
        if missing_album_ids:
            rows = [row for row in rows if _row_mapping(row).get("album_id") not in missing_album_ids]
        albums = _problematic_album_projection_payloads(rows)
        if album_ids is not None:
            albums = _albums_asked_for(albums, rows, album_ids)
        duplicate_candidates = [album for album in albums if album.get("_duplicate_candidate")]
        if duplicate_candidates:
            self._attach_duplicate_sources(
                duplicate_candidates,
                connection=connection,
                defer_source_payloads=True,
            )
        projected_items = [
            (item, album)
            for album in albums
            if (item := _problematic_album_summary_payload(album)) is not None
        ]
        missing_albums = _missing_album_projection_payloads(resolved_missing_rows)
        for album in missing_albums:
            item = _problematic_album_summary_payload(album)
            if item is not None:
                projected_items.append((item, album))
        projected_items.sort(key=lambda projected_item: _problematic_summary_sort_key(projected_item[0]))
        items = [item for item, _album in projected_items]
        initial_detail = None
        if projected_items and include_initial_detail:
            first_album = projected_items[0][1]
            first_key = str(first_album.get("key") or "")
            first_album["_suggestion_aliases"] = self._suggestion_aliases([first_album], connection=connection)
            initial_detail = _problematic_album_detail_payload(first_album)
            if initial_detail is None:
                raise RuntimeError(
                    "Problematic Files summary/detail snapshot invariant failed for "
                    f"album {first_key!r}."
                )
        payload = {
            "items": items,
            "initial_detail": initial_detail,
            "count": len(items),
            "persistence_backend": PERSISTENCE_BACKEND_POSTGRES,
            "persistence_seam": _LIBRARY_BROWSE_SEAM_ID,
            "view_data_source": _SOURCE_TELEMETRY,
        }
        if cache_albums:
            payload[_PROBLEMATIC_PAGE_ALBUMS_KEY] = {
                str(album.get("key") or ""): album
                for album in (*albums, *missing_albums)
                if str(album.get("key") or "")
            }
        return payload

    def build_problematic_album_payload_by_track_paths(
        self,
        track_paths: set[str],
    ) -> dict[str, object] | None:
        normalized_paths = _normalized_track_paths(track_paths)
        if not normalized_paths:
            return None
        # Only the albums of these files: reading every file took tens of seconds.
        with self._browse_connection_context() as connection:
            album_ids = [
                int(_row_mapping(row)["album_id"])
                for row in connection.execute(
                    f"""select distinct tracks.album_id
                        from library.local_track_files files
                        join library.local_tracks tracks on tracks.id = files.track_id
                        where files.private_path = any(%(paths)s::text[])
                          and tracks.album_id is not null
                          and tracks.library_id = ({_LOCAL_LIBRARY_ID_SQL})""",
                    {"paths": sorted(normalized_paths)},
                ).fetchall()
            ]
            rows = _lay_pending_ignored_repairs(
                self._load_problematic_file_rows(connection=connection, album_ids=album_ids)
                if album_ids else
                self._load_problematic_loose_file_rows(
                    connection=connection, limit=None, private_paths=set(normalized_paths),
                ),
                connection,
            )
        albums = _problematic_album_projection_payloads(rows)
        for album in albums:
            album_track_paths = {
                str(track.get("path") or "").strip()
                for track in list(album.get("tracks") or [])
                if isinstance(track, Mapping)
            }
            if album_track_paths & normalized_paths:
                with self._browse_connection_context() as connection:
                    album["_suggestion_aliases"] = self._suggestion_aliases([album], connection=connection)
                return _problematic_album_detail_payload(album)
        return None

    def build_problematic_file_detail_payload_for_track_path(
        self,
        track_path: object,
    ) -> dict[str, object] | None:
        """Album Details opens a track's problem without waiting for the full
        Problematic Files list, which can take tens of seconds on a large library."""
        path = str(track_path or "").strip()
        if not path:
            return None
        with self._browse_connection_context() as connection:
            album_ids = [
                int(_row_mapping(row)["album_id"])
                for row in connection.execute(
                    """
                    select distinct library.local_albums.id as album_id
                    from library.local_track_files
                    join library.local_tracks
                      on library.local_tracks.id = library.local_track_files.track_id
                    join library.local_albums
                      on library.local_albums.id = library.local_tracks.album_id
                    join app.bootstrap_owners
                      on app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
                    join library.libraries
                      on library.libraries.id = library.local_tracks.library_id
                     and library.libraries.owner_account_id = app.bootstrap_owners.account_id
                     and library.libraries.name = 'Local Library'
                     and library.libraries.library_kind = 'local'
                    where library.local_track_files.private_path = %(path)s
                    """,
                    {"path": path},
                ).fetchall()
            ]
            rows = self._load_problematic_file_rows(
                album_ids=album_ids, connection=connection, cover_not_found=True) if album_ids else []
            # One read covers every album holding the path; aliases are read once, on a match.
            albums = [] if not album_ids else [
                album for album in _problematic_album_projection_payloads(
                    _lay_pending_ignored_repairs(rows, connection)
                )
                if path in {
                    str(track.get("path") or "").strip()
                    for track in album.get("tracks") or []
                    if isinstance(track, Mapping)
                }
            ]
            aliases = self._suggestion_aliases(albums, connection=connection) if albums else {}
            # The Discogs/MusicBrainz buttons open a known artist page instead of a search: one keyed read of the
            # stored identity, on this connection.
            musicbrainz_artist = (
                _album_musicbrainz_artist(connection, album_ids[0]) if albums and len(album_ids) == 1 else None
            )
        if not album_ids:
            # A loose track has no album: the indexed loose-track group that lists it answers instead.
            entry = (problematic_index.listed_track_problems(self, [path]) or {}).get(path)
            if entry is None or not _is_problematic_loose_tracks_key(entry["key"]):
                return None
            return problematic_index.loose_group_detail(self, entry["key"])
        for album in albums:
            album["_suggestion_aliases"] = aliases
            detail = _problematic_album_detail_payload(album)
            if detail is not None:
                if musicbrainz_artist:
                    detail["musicbrainz_artist"] = musicbrainz_artist
                _tell_cover_not_found(detail, album, rows)
                return detail
        return None

    def build_problematic_file_detail_payload(
        self, album_key: object, *, answer: dict[str, object] | None = None,
    ) -> dict[str, object] | None:
        """``answer`` receives what the detail's look at the index found beside the album
        (``problematic_index.listed_as_missing``)."""
        normalized_album_key = str(album_key or "")
        if normalized_album_key.startswith((problematic_index.CUE_SHEET_KEY_PREFIX,
                                            missing_relationships.ITEM_KEY_PREFIX,
                                            musicbrainz_problem_labels.ALBUM_ITEM_KEY_PREFIX)):
            # A CUE sheet without album, a relationship MusicBrainz lacks, or an album listed by its MusicBrainz
            # labels alone, has no problem detail to build: the client shows its entry.
            return None
        if answer is not None and _is_problematic_loose_tracks_key(normalized_album_key):
            # A loose group is no album: the MusicBrainz labels, raised by album key, cannot name it.
            answer["musicbrainz_unlabelled"] = True
        if _is_problematic_loose_tracks_key(normalized_album_key) and problematic_index.refresh(self):
            # While the index can be read it alone answers a loose group: the fallback below reads every
            # loose group's header in the library.
            return problematic_index.indexed_loose_group_detail(self, normalized_album_key)
        # The copies come from the stored duplicate results while they are readable: opening a detail never runs
        # the candidate, cross-artist, Artist Family or linking checks. Until their backfill is done the detail
        # computes them from its candidate rows, as before.
        stored_duplicates: dict[str, dict[str, object]] | None = (
            {} if problematic_index.duplicate_results_readable(self, evaluate=False) else None
        )

        def requested_album_ids(reading: Any, album_keys: list[str]) -> list[int]:
            album_ids, results = _albums_with_stored_duplicate_results(reading, album_keys)
            stored_duplicates.update(results)
            return album_ids

        # One pooled connection for every read (each new connection cost ~250 ms); an album
        # the index lists as present skips the missing-album query (~225 ms on a real library).
        with self._browse_connection_context() as connection:
            listed_missing = problematic_index.listed_as_missing(self, normalized_album_key, connection, answer)

            def missing_detail() -> dict[str, object] | None:
                missing_albums = _missing_album_projection_payloads(
                    self._load_missing_album_rows(album_key=normalized_album_key, connection=connection)
                )
                return _problematic_album_detail_payload(missing_albums[0]) if missing_albums else None

            if listed_missing is not False and (detail := missing_detail()) is not None:
                return detail
            rows = _lay_pending_ignored_repairs(
                self._load_problematic_file_rows(
                    album_key=normalized_album_key, connection=connection, musicbrainz_artist=True,
                    album_ids_for_keys=requested_album_ids if stored_duplicates is not None else None,
                ),
                connection,
            )
            albums = _problematic_album_projection_payloads(
                rows, duplicate_results=stored_duplicates,
            ) if stored_duplicates is not None else _problematic_album_projection_payloads(
                rows, artist_family=_artist_family_for_rows(connection, rows),
            )
            requested_keys = set(_problematic_album_key_candidates(normalized_album_key))
            matching_albums = [album for album in albums if str(album.get("key") or "") in requested_keys]
            for album in matching_albums:
                folder_context = _mixed_folder_context(connection, [
                    str(entry.get("path") or "") for entry in album.get("_file_entries") or ()
                    if isinstance(entry, Mapping) and entry.get("_mixed_album_folder") is True
                ])
                album["_mixed_folder_fields"] = folder_context["fields"]
                album["_mixed_folder_files"] = folder_context["files"]
            # One keyed alias read serves every matching album and its mixed-folder neighbours.
            aliases = self._suggestion_aliases(matching_albums, connection=connection) if matching_albums else {}
            for album in matching_albums:
                album["_suggestion_aliases"] = aliases
                detail = _problematic_album_detail_payload(album)
                if detail is not None:
                    # The Discogs/MusicBrainz buttons open a known artist page instead of a search.
                    musicbrainz_artist = next(filter(None, (
                        _musicbrainz_artist_identity(_row_mapping(row).get("album_musicbrainz_artist"))
                        for row in rows
                        if str(_row_mapping(row).get("album_key") or "") == album.get("_persisted_album_key")
                    )), None)
                    if musicbrainz_artist:
                        detail["musicbrainz_artist"] = musicbrainz_artist
                    _tell_cover_not_found(detail, album, rows)
                    # An album holding a disc of an edition other albums hold the rest of: Combine lists every
                    # member's folders, read by key for this one album (never in the index); the route signs them.
                    part_row = next((_row_mapping(row) for row in rows
                                     if str(_row_mapping(row).get("album_key") or "")
                                     == album.get("_persisted_album_key")
                                     and _row_mapping(row).get("album_edition_part") is True), None)
                    parts = musicbrainz_problem_labels.edition_parts_of_album(
                        connection, part_row.get("album_id")) if part_row is not None else None
                    if parts is not None:
                        # Imported here: album_folder_combine imports this module.
                        from music_app.services.album_folder_combine import folder_review_for
                        detail["edition_folder_sources"] = folder_review_for(
                            connection, parts["library_id"], parts["discs"])
                    return detail
            return missing_detail() if listed_missing is False else None

    def build_problem_suggestion_entries_by_paths(self, track_paths: set[str]) -> dict[str, dict[str, object]]:
        """Read original inventory tags, without presentation fallbacks, in this library."""
        paths = _normalized_track_paths(track_paths)
        return {
            str(row.get("file_private_path")): _problematic_file_entry_from_row(row)
            for item in self._load_album_rows_by_track_paths(paths)
            for row in [_row_mapping(item)]
            if str(row.get("file_private_path")) in paths
        } if paths else {}

    def build_album_payloads_by_track_paths(self, track_paths: set[str]) -> list[dict[str, object]]:
        normalized_paths = _normalized_track_paths(track_paths)
        if not normalized_paths:
            return []
        rows = self._load_album_rows_by_track_paths(normalized_paths)
        rows_by_artist: dict[str, list[object]] = {}
        for row in rows:
            artist_display = str(_row_mapping(row).get("artist_name") or "").strip()
            rows_by_artist.setdefault(artist_display, []).append(row)
        albums: list[dict[str, object]] = []
        for artist_display in sorted(rows_by_artist, key=lambda value: value.casefold()):
            albums.extend(_selected_artist_album_payloads(rows_by_artist[artist_display], artist_display))
        affected_albums = [
            album
            for album in albums
            if _album_payload_track_paths(album) & normalized_paths
        ]
        _annotate_album_payload_problematic_tracks(affected_albums, rows)
        self._attach_copy_track_counts(affected_albums)
        return affected_albums

    def _attach_copy_track_counts(self, albums: list[dict[str, object]]) -> None:
        """Give each full album the count and duration its gallery card shows (DUP-COUNT-01).

        A save's updated albums list every track row, copies included, so the page would count the copies
        summed. ``copy_track_count`` and its duration are the counted copy's, or None when the album has no copies;
        they are absent while no stored duplicate result is readable. One keyed read of the stored results."""
        keys = sorted({
            key for album in albums
            if (key := str(album.get("_persisted_album_key") or album.get("key") or album.get("album_ref") or ""))
        })
        # The save stored these albums' duplicate results before it committed (saved_duplicate_results), so the
        # stored rows are already its own. Its marks wait only for the Problematic Files items, which the
        # background pass evaluates: evaluating them here took 600-700 ms of every save (FTC-TAGS-031P/032P).
        results = self._indexed_duplicate_results(keys, evaluate_marks=False)[0] if keys else None
        if results is None:
            return
        for album in albums:
            result = results.get(str(album.get("_persisted_album_key") or album.get("key") or album.get("album_ref") or ""), {})
            source = _card_copy_source(
                album, _duplicate_sources_for_projected_album(album, result), len(album.get("tracks") or []),
            )
            album["copy_track_count"] = source["track_count"] if source is not None else None
            album["copy_total_duration_seconds"] = source["total_duration_seconds"] if source is not None else None
            album["copy_total_duration_display"] = source["total_duration_display"] if source is not None else None

    def albums_with_poor_art_page(
        self, *, minimum_edge: int, after: tuple[int, int], limit: int,
    ) -> list[tuple[tuple[int, int], str, set[str]]]:
        """One page of albums whose cover is missing or shorter than [minimum_edge] on a side, worst art first:
        each album's (shorter edge, id) position, key and current track files. The pages are keyset reads of
        the 0311 index, never a whole-library pass."""
        with self._browse_connection_context() as connection:
            return _albums_with_poor_art_page(connection, minimum_edge=minimum_edge, after=after, limit=limit)

    def poor_art_album_track_paths(self, *, minimum_edge: int, page_limit: int) -> set[str]:
        """The current track files of every album `albums_with_poor_art_page` names, paged over one lease."""
        paths: set[str] = set()
        after = (-1, 0)
        with self._browse_connection_context() as connection:
            while page := _albums_with_poor_art_page(
                connection, minimum_edge=minimum_edge, after=after, limit=page_limit,
            ):
                after = page[-1][0]
                paths.update(*(album_paths for _position, _key, album_paths in page))
        return paths

    def build_track_file_entries_by_paths(
        self,
        track_paths: set[str],
        *,
        missing: bool = False,
        album_tracks: bool = False,
        as_scanned: bool = False,
    ) -> dict[str, dict[str, object]]:
        """``missing`` returns the last-known entries of files a scan or watcher marked missing. ``album_tracks``
        also returns every other file of the albums holding them, from the same read. ``as_scanned`` keeps the title
        and album artist as the files' tags hold them, where the library's own are already made readable."""
        normalized_paths = _normalized_track_paths(track_paths)
        if not normalized_paths:
            return {}
        entries: dict[str, dict[str, object]] = {}
        load_rows = self._load_missing_album_rows_by_track_paths if missing else self._load_album_rows_by_track_paths
        for row in load_rows(normalized_paths):
            row_payload = _row_mapping(row)
            path = str(row_payload.get("file_private_path") or "").strip()
            if not path or (path not in normalized_paths and not album_tracks):
                continue
            file_entry = dict(_row_json_mapping(row_payload.get("file_entry")))
            scanned = {field: file_entry[field] for field in ("title", "album_artist") if file_entry.get(field)}
            album_cover_path = str(row_payload.get("album_cover_path") or "").strip()
            if album_cover_path:
                file_entry["cover_path"] = album_cover_path
            album_metadata = _row_json_mapping(row_payload.get("album_metadata"))
            album_cover_revision = str(
                album_metadata.get("cover_revision")
                or ""
            ).strip()
            if album_cover_revision:
                file_entry["cover_revision"] = album_cover_revision
            selected_local_source = str(
                album_metadata.get("selected_local_cover_source_path") or ""
            ).strip()
            if selected_local_source:
                file_entry["selected_local_cover_source_path"] = selected_local_source
            file_entry.update(
                {
                    "album_id": row_payload.get("album_id"),
                    "path": path,
                    "title": str(
                        _first_inventory_value(
                            row_payload.get("track_title"),
                            file_entry.get("title"),
                            "",
                        )
                        or ""
                    ).strip(),
                    "album": str(
                        _first_inventory_value(
                            file_entry.get("album"),
                            row_payload.get("album_title"),
                            "",
                        )
                        or ""
                    ).strip(),
                    "album_artist": str(
                        _first_inventory_value(
                            _row_json_mapping(
                                row_payload.get("album_metadata")
                            ).get("album_artist"),
                            file_entry.get("album_artist"),
                            row_payload.get("artist_name"),
                            "",
                        )
                        or ""
                    ).strip(),
                    "exception_type": normalize_exception_value(
                        row_payload.get("exception_type")
                        if "exception_type" in row_payload
                        else file_entry.get("exception_type")
                    ),
                    "custom_collection_name": str(
                        (
                            row_payload.get("custom_collection_name")
                            if "custom_collection_name" in row_payload
                            else file_entry.get("custom_collection_name")
                        )
                        or ""
                    ).strip(),
                }
            )
            if as_scanned:
                file_entry.update(scanned)
            entries[path] = file_entry
        unresolved_paths = normalized_paths - set(entries)
        if unresolved_paths and not missing:
            for row in self._inventory_repository.load_non_album_candidates(
                private_paths=unresolved_paths,
                limit=len(unresolved_paths),
            ):
                file_entry = _non_album_entry_from_inventory_candidate(row)
                path = str(file_entry.get("path") or "").strip()
                if path in unresolved_paths:
                    entries[path] = file_entry
        return entries

    def build_cover_state_entries_by_paths(
        self,
        track_paths: set[str],
    ) -> dict[str, dict[str, object]]:
        normalized_paths = _normalized_track_paths(track_paths)
        if not normalized_paths:
            return {}
        with self._browse_connection_context() as connection:
            rows = connection.execute(
                _cover_state_rows_by_track_paths_sql(),
                {"track_paths": sorted(normalized_paths)},
            ).fetchall()
        entries: dict[str, dict[str, object]] = {}
        for row in rows:
            row_payload = _row_mapping(row)
            path = str(row_payload.get("file_private_path") or "").strip()
            if path not in normalized_paths:
                continue
            file_entry = dict(_row_json_mapping(row_payload.get("file_entry")))
            album_cover_path = str(row_payload.get("album_cover_path") or "").strip()
            if album_cover_path:
                file_entry["cover_path"] = album_cover_path
            album_cover_revision = str(
                _row_json_mapping(row_payload.get("album_metadata")).get("cover_revision")
                or ""
            ).strip()
            if album_cover_revision:
                file_entry["cover_revision"] = album_cover_revision
            file_entry["path"] = path
            entries[path] = file_entry
        return entries

    def build_utility_rules_payload(self) -> dict[str, object]:
        kind = "rules"

        def cached() -> dict[str, object] | None:
            self._apply_cover_changes(kind, self._utility_rules_with_reloaded_covers)
            return self._get_cached_utility_projection(kind)

        def build(generation: int | None) -> dict[str, object]:
            payload = _utility_rules_projection_payload(self._load_utility_rules_rows())
            self._set_cached_utility_projection(kind, payload, expected_generation=generation)
            return deepcopy(payload)

        # One build at a time, so none can cache over a cover change applied meanwhile.
        return self._build_utility_projection_once(kind, cached, build)

    def _utility_rules_with_reloaded_covers(
        self,
        payload: Mapping[str, object],
        track_paths: set[str],
    ) -> dict[str, object]:
        """The cached Rules with the current covers of those albums' version exceptions."""
        with self._browse_connection_context() as connection:
            covers = {
                str(album["album_key"]): {
                    "cover_path": album.get("album_cover_path"),
                    "cover_revision": album.get("album_cover_revision"),
                }
                for album in _load_cover_change_albums(connection, track_paths)
            }
        return {**payload, "rules": [
            {**rule, "albums": [{**album, **covers.get(album["key"], {})} for album in rule["albums"]]}
            if "albums" in rule else rule
            for rule in payload["rules"]
        ]}

    def resolve_problem_exclusion_items(
        self,
        items: Iterable[object],
    ) -> list[dict[str, object]]:
        requested_items = tuple(items)
        album_keys = sorted({
            str(getattr(item, "album_key", "") or "").strip()
            for item in requested_items
            if str(getattr(item, "album_key", "") or "").strip()
        })
        file_paths = sorted({
            str(getattr(item, "path", "") or "").strip()
            for item in requested_items
            if str(getattr(item, "path", "") or "").strip()
        })
        if not album_keys and not file_paths:
            return []

        with self._connect_to_database() as connection:
            cursor = _execute_problematic_sql(
                connection,
                self._database_url,
                lambda path_columns: _problem_exclusion_candidates_sql(path_columns=path_columns),
                {"album_keys": album_keys, "file_paths": file_paths},
            )
            rows = list(cursor.fetchall())

        explicit_legacy_keys_by_album: dict[str, set[str]] = {}
        for row in rows:
            row_payload = _row_mapping(row)
            album_key = str(row_payload.get("album_key") or "").strip()
            explicit_legacy_keys_by_album.setdefault(album_key, set()).update(
                _row_string_list(row_payload.get("legacy_repair_keys"))
            )

        candidates_by_row_key: dict[str, dict[str, object]] = {}
        for row in rows:
            row_payload = _row_mapping(row)
            preprojected_row_key = str(
                row_payload.get("ignored_repair_key") or ""
            ).strip()
            if not preprojected_row_key:
                continue
            preprojected = _utility_problem_ignore_payload(row_payload)
            preprojected["album_key"] = str(
                row_payload.get("album_key") or ""
            ).strip()
            preprojected["legacy_row_keys"] = sorted(
                _row_string_list(row_payload.get("legacy_repair_keys"))
            )
            candidates_by_row_key[preprojected_row_key] = preprojected
        for album in _problematic_album_projection_payloads(rows):
            detail = _problematic_album_detail_payload(album)
            if detail is None:
                continue
            durable_album_key = str(
                album.get("_persisted_album_key") or album.get("key") or ""
            ).strip()
            common = {
                "album": str(detail.get("name") or "").strip(),
                "artist": str(detail.get("album_artist") or "").strip(),
                "year": str(detail.get("year") or ""),
                "album_group_key": " :: ".join(
                    value
                    for value in (
                        str(detail.get("album_artist") or "").strip(),
                        str(detail.get("name") or "").strip(),
                    )
                    if value
                ),
                "album_key": durable_album_key,
            }
            for problem_row in detail.get("album_problem_rows") or []:
                if not isinstance(problem_row, Mapping):
                    continue
                row_key = str(problem_row.get("row_key") or "").strip()
                reason = str(problem_row.get("reason") or "").strip()
                if not row_key or not reason:
                    continue
                candidates_by_row_key[row_key] = {
                    "row_key": row_key,
                    "scope": "album",
                    "path": "",
                    "filename": "",
                    "field": "problem-album",
                    **common,
                    "problem_reason": reason,
                    "legacy_row_keys": sorted(
                        explicit_legacy_keys_by_album.get(durable_album_key, set())
                        or _legacy_album_problem_row_keys(album, reason)
                    ),
                }
            for track_row in detail.get("track_problem_rows") or []:
                if not isinstance(track_row, Mapping):
                    continue
                for problem_row in track_row.get("ignorable_reasons") or []:
                    if not isinstance(problem_row, Mapping):
                        continue
                    row_key = str(problem_row.get("row_key") or "").strip()
                    path = str(problem_row.get("path") or "").strip()
                    reason = str(problem_row.get("reason") or "").strip()
                    if not row_key or not path or not reason:
                        continue
                    candidates_by_row_key[row_key] = {
                        "row_key": row_key,
                        "scope": "file",
                        "path": path,
                        "filename": str(track_row.get("filename") or Path(path).name),
                        "field": "problem-file",
                        **common,
                        "year": str(
                            next(
                                (
                                    entry.get("year")
                                    for entry in album.get("_file_entries") or []
                                    if isinstance(entry, Mapping)
                                    and str(entry.get("path") or "") == path
                                ),
                                detail.get("year") or "",
                            )
                            or ""
                        ),
                        "problem_reason": reason,
                        "legacy_row_keys": [],
                    }

        return [
            candidates_by_row_key[row_key]
            for item in requested_items
            if (row_key := str(getattr(item, "row_key", "") or "").strip())
            in candidates_by_row_key
        ]

    def _load_selected_artist_rows(
        self,
        selected_artists: list[str],
        view_state: Mapping[str, object],
        *,
        credited_guests: bool = False,
        connection: Any | None = None,
    ) -> list[object]:
        artist_keys, requested_keys, added_keys = _selected_artist_query_keys(selected_artists)
        params = {"artist_keys": artist_keys, **_root_sidebar_params(view_state)}
        rows = self._artist_facts_rows(connection, _selected_artist_sql, params, artist_keys,
                                       guests_of=selected_artists if credited_guests else ())
        return _selected_split_group_rows(rows, requested_keys, added_keys)

    def _artist_facts_rows(self, connection: Any | None, sql, params, artist_keys, *,
                           guests_of: Iterable[str] = ()) -> list[object]:
        """The statement's rows with their artists' facts, on the caller's connection or one leased for it. With
        ``guests_of``, also the albums whose corrected track credits alone name one of those artists: one read finds
        them, and the statement is the plain one when there are none."""
        if connection is None:
            with self._connect_to_database() as owned_connection:
                return self._artist_facts_rows(owned_connection, sql, params, artist_keys, guests_of=guests_of)
        if guests_of and (guests := credited_guest_albums(connection, guests_of)):
            sql, params = partial(sql, guests=True), {**params, **guests}
        return _rows_with_artist_facts(connection, sql, params, artist_keys=artist_keys)

    def _load_selected_artist_preview_rows(
        self,
        selected_artists: list[str],
        view_state: Mapping[str, object],
        *,
        keep_split_groups: bool = False,
        credited_guests: bool = False,
        connection: Any | None = None,
    ) -> list[object]:
        artist_keys, requested_keys, added_keys = _selected_artist_query_keys(selected_artists)
        params = {"artist_keys": artist_keys, **_root_sidebar_params(view_state)}
        rows = self._artist_facts_rows(connection, _selected_artist_preview_sql, params, artist_keys,
                                       guests_of=selected_artists if credited_guests else ())
        # Local names from the tree's start (not its labels) keep every group of a split name.
        return rows if keep_split_groups else _selected_split_group_rows(rows, requested_keys, added_keys)

    def _load_artist_preview_rows(
        self,
        artists: list[str],
        view_state: Mapping[str, object],
        *,
        connection: Any | None = None,
        family_only: bool = False,
    ) -> list[object]:
        normalized_artists = [str(artist or "").strip() for artist in artists if str(artist or "").strip()]
        if not normalized_artists:
            return []
        artist_keys, requested_keys, added_keys = _selected_artist_query_keys(normalized_artists)
        params = {
            "artist_names": normalized_artists,
            "artist_keys": artist_keys,
            **_root_sidebar_params(view_state),
        }
        rows = self._artist_facts_rows(
            connection, partial(_artist_preview_rows_sql, family_only=family_only), params, artist_keys)
        return _selected_split_group_rows(rows, requested_keys, added_keys)

    def _load_album_detail_rows(
        self,
        album_key: str,
        *,
        connection: Any | None = None,
    ) -> list[object]:
        def load_rows(active_connection: Any) -> list[object]:
            sql = _album_detail_sql().replace(
                "legacy_scrobble_counts as (",
                local_album_membership_ctes_sql(scope_album_key=True)
                + ", " + _ALBUM_DETAIL_STRICT_FOLDERS_SQL
                + ", legacy_scrobble_counts as (",
                1,
            )
            # A CUE logical track has no file entry of its own.
            sql = sql.replace(
                "then library.local_track_files.metadata #> '{scan_cache,file_entry}'\n          end as file_entry",
                "then (library.local_track_files.metadata #> '{scan_cache,file_entry}') || "
                "jsonb_build_object('local_album_membership_problem', "
                "(select problem from local_album_membership "
                "where file_id = library.local_track_files.id)) end as file_entry, "
                # The album's verdict by the strict rule, as the Problematic Files rows carry it.
                "exists (select 1 from strict_mixed_folders strict "
                "where strict.library_root_id = library.local_track_files.library_root_id "
                f"and strict.physical_parent = {physical_album_folder_sql('library.local_track_files.private_path')}"
                ") as file_mixed_album_folder",
                1,
            )
            # This statement and the MusicBrainz one after it take longer to plan than to run: one setting, which
            # ends with the page's transaction, keeps the plan the connection makes of each (execute_on_one_plan
            # sets and resets it around one statement).
            active_connection.execute("set local plan_cache_mode = force_generic_plan")
            return list(active_connection.execute(sql, {"album_key": album_key}, prepare=True).fetchall())

        if connection is not None:
            return load_rows(connection)
        with self._connect_to_database() as owned_connection:
            return load_rows(owned_connection)

    def _load_root_startup_preview_rows(
        self,
        view_state: Mapping[str, object],
        *,
        candidate_artists: list[str],
        connection: Any | None = None,
    ) -> list[object]:
        """The preview albums of the tree's first artists, read by their names from the published membership: each
        artist's first album, then the earliest of the others up to the preview's limit. Their track counts and
        durations come from the membership payloads (root-gallery-v7); no track or file is read."""
        from music_app.services.gallery_projection_postgres import load_gallery_projection_preview_entries

        if not candidate_artists:
            return []
        if connection is None:
            with self._browse_connection_context() as owned_connection:
                return self._load_root_startup_preview_rows(
                    view_state, candidate_artists=candidate_artists, connection=owned_connection)
        entries = load_gallery_projection_preview_entries(
            connection, view_state, candidate_artists, per_artist=_SEARCH_PREVIEW_ALBUM_LIMIT)
        chosen = _balanced_preview_entries(entries, _SEARCH_PREVIEW_ALBUM_LIMIT)
        album_ids = list(dict.fromkeys(entry["album_id"] for entry in chosen))
        if not album_ids:
            return []
        # The tree names a split group by its label; its rows are found by the local name under it.
        artist_keys, requested_keys, added_keys = _selected_artist_query_keys(candidate_artists)
        rows = _rows_with_artist_facts(connection, partial(_root_gallery_page_rows_sql, named_artists=True), {
            **_root_sidebar_params(view_state), "gallery_album_ids": album_ids, "artist_keys": artist_keys,
        }, album_ids=album_ids)
        return _with_track_rollups(_selected_split_group_rows(rows, requested_keys, added_keys), chosen)

    def _load_missing_album_rows(
        self,
        album_key: str | None = None,
        *,
        artist_names: list[str] | None = None,
        album_keys: list[str] | None = None,
        limit: int | None = None,
        after: tuple[str, str, str, str] | None = None,
        connection: Any | None = None,
    ) -> list[object]:
        options = dict(artist_names=artist_names, album_keys=album_keys, limit=limit, after=after)
        if connection is not None:
            return self._read_missing_album_rows(connection, album_key, **options)
        with self._browse_connection_context() as owned_connection:
            return self._read_missing_album_rows(owned_connection, album_key, **options)

    def _read_missing_album_rows(
        self,
        connection: Any,
        album_key: str | None = None,
        *,
        artist_names: list[str] | None = None,
        album_keys: list[str] | None = None,
        limit: int | None = None,
        after: tuple[str, str, str, str] | None = None,
    ) -> list[object]:
        params = {"album_key": str(album_key or "").strip() or None}
        if limit is not None:
            if limit < 1:
                raise ValueError("Missing-album limit must be positive.")
            params["limit"] = limit
        if album_keys is not None:
            params["album_keys"] = album_keys
        if artist_names is not None:
            params["artist_keys"] = [local_inventory_identity_key(artist) for artist in artist_names]

        selected_album_keys = album_keys
        use_exact_page_order = (
            limit is not None
            and params["album_key"] is None
            and album_keys is None
            and artist_names is None
        )
        if use_exact_page_order:
            selected_album_keys = [
                str(row.get("key") or "")
                for row in sorted(
                    (
                        _row_mapping(row)
                        for row in connection.execute(
                             _missing_album_order_sql(after=after is not None),
                             {
                                 "limit": limit,
                                 "after_name": (after or ("", "", "", ""))[0],
                                 "after_artist": (after or ("", "", "", ""))[1],
                                 "after_year": (after or ("", "", "", ""))[2],
                                 "after_key": (after or ("", "", "", ""))[3],
                             },
                        ).fetchall()
                    ),
                    key=_problematic_summary_sort_key,
                )[:limit]
            ]
            if not selected_album_keys:
                return []
            params["album_keys"] = selected_album_keys
        return list(connection.execute(
            _missing_albums_sql(
                scoped_artists=artist_names is not None,
                scoped_albums=selected_album_keys is not None,
                bounded=limit is not None and not use_exact_page_order,
            ),
            params,
        ).fetchall())

    def _load_search_rows(
        self,
        query: str,
        view_state: Mapping[str, object],
        *,
        alias_to_canonical: Mapping[str, object] | None = None,
        canonical_to_aliases: Mapping[str, object] | None = None,
        include_missing: bool = True,
        connection: Any | None = None,
    ) -> _SearchPreviewRows:
        query_utf8_prefilter = (
            query
            if "%" not in query
            and "_" not in query
            and len(query.encode("utf-8").hex()) >= 3
            else None
        )
        latin_key = latin_search_key(query) if "%" not in query and "_" not in query else ""
        params = {
            "query_like": f"%{query}%",
            "query_latin_like": f"%{latin_key}%" if latin_key else None,
            "include_missing": include_missing,
            "search_artist_keys": (
                _missing_album_search_artist_keys(
                    query,
                    alias_to_canonical or {},
                    canonical_to_aliases or {},
                )
                if include_missing
                else []
            ),
            **_root_sidebar_params(view_state),
        }
        if query_utf8_prefilter is not None:
            params["query_utf8_prefilter"] = query_utf8_prefilter
        # Three ASCII letters or digits in a row give trigrams in every locale, so the file-name trigram indexes
        # serve the query. The hex prefilter over the whole path matched every file under a matching folder through
        # hex trigrams common to almost every path, posting lists as long as the library (owner, 2026-12-09).
        file_names_indexed = _LOCALE_INDEPENDENT_TRIGRAM.search(query) is not None
        def load_rows(active_connection: Any) -> _SearchPreviewRows:
            with _UTILITY_PROJECTION_CACHE_LOCK:
                use_utf8_prefilter = (
                    query_utf8_prefilter is not None
                    and self._database_url not in _SEARCH_UTF8_FALLBACK_DATABASES
                )
            try:
                statement = _search_preview_sql(
                    _SEARCH_PREVIEW_ALBUM_LIMIT if not include_missing else None,
                    use_utf8_prefilter=use_utf8_prefilter,
                    use_path_utf8_prefilter=use_utf8_prefilter and not file_names_indexed,
                )
                # A text without trigrams to look up is planned for itself: a plan made for any text reads whole
                # indexes for it.
                cursor = (
                    execute_on_one_plan(active_connection, statement, params) if file_names_indexed
                    else active_connection.execute(statement, params)
                )
            except Exception as exc:
                if (
                    not use_utf8_prefilter
                    or getattr(exc, "sqlstate", None) != "42883"
                    or "library.search_utf8_hex" not in str(exc)
                ):
                    raise
                active_connection.rollback()
                with _UTILITY_PROJECTION_CACHE_LOCK:
                    _SEARCH_UTF8_FALLBACK_DATABASES.add(self._database_url)
                cursor = active_connection.execute(
                    _search_preview_sql(
                        _SEARCH_PREVIEW_ALBUM_LIMIT if not include_missing else None,
                        use_utf8_prefilter=False,
                    ),
                    params,
                )
            return _SearchPreviewRows(cursor.fetchall())

        if connection is not None:
            return load_rows(connection)
        with self._connect_to_database() as owned_connection:
            return load_rows(owned_connection)

    def plan_search_statements(self) -> None:
        """Makes this connection's kept plan of the search statement before a user waits for it. Every pattern is
        null, so no index or row is read for a match."""
        nothing = {
            "query_like": None, "query_latin_like": None, "query_utf8_prefilter": None, "include_missing": True,
            "search_artist_keys": [], **_root_sidebar_params({}),
        }
        with self._connect_to_database() as connection:
            execute_on_one_plan(connection, _search_preview_sql(
                use_utf8_prefilter=True, use_path_utf8_prefilter=False), nothing)

    def plan_album_detail_statements(self) -> None:
        """Makes this connection's plans of Album Details' two large statements before a user waits for them. No
        album has this key or id, so no album is read."""
        with self._connect_to_database() as connection:
            self._load_album_detail_rows("", connection=connection)
            _album_musicbrainz_detail(connection, -1)

    def _artist_search_projection_is_authoritative(
        self,
        *,
        connection: Any,
    ) -> bool:
        from music_app.services.relation_projection_postgres import (
            RELATION_PROJECTION_BUILDER_VERSION,
        )

        cursor = connection.execute(
            _artist_search_projection_authority_sql(),
            {"builder_version": RELATION_PROJECTION_BUILDER_VERSION},
        )
        row = cursor.fetchone() if hasattr(cursor, "fetchone") else None
        return _row_mapping(row).get("projection_authoritative") is True


    def _exact_search_artist_match(
        self,
        query: str,
        relation_alias_maps: Mapping[str, object],
        view_state: Mapping[str, object],
        *,
        connection: Any,
    ) -> str:
        """The artist a query names exactly: from the relation projection when it is current,
        otherwise from the inventory."""
        if not relation_alias_maps.get("projection_stale_reason"):
            return _exact_projected_artist_match(
                query,
                relation_alias_maps.get("alias_to_canonical") or {},
                relation_alias_maps.get("canonical_to_aliases") or {},
                identity_to_canonical=relation_alias_maps.get("identity_to_canonical"),
            )
        return self._load_exact_artist_match(query, view_state, connection=connection)

    def _load_exact_artist_match(
        self,
        query: str,
        view_state: Mapping[str, object],
        *,
        connection: Any | None = None,
    ) -> str:
        normalized_query = str(query or "").strip()
        if not normalized_query:
            return ""
        params = {
            "artist_name": normalized_query,
            "artist_key": local_inventory_identity_key(normalized_query),
            **_root_sidebar_params(view_state),
        }
        if connection is not None:
            cursor = connection.execute(_exact_artist_match_sql(), params)
            row = cursor.fetchone() if hasattr(cursor, "fetchone") else None
        else:
            with self._connect_to_database() as owned_connection:
                cursor = owned_connection.execute(
                _exact_artist_match_sql(),
                    params,
                )
                row = cursor.fetchone() if hasattr(cursor, "fetchone") else None
        return str(_row_mapping(row).get("artist_name") or "").strip() if row else ""

    def _suggestion_aliases(
        self, albums: Iterable[Mapping[str, object]], *, connection: Any,
    ) -> dict[str, object]:
        """The aliases Problematic Files suggestions look up for these albums: the artists their files and their
        mixed-folder neighbours name, as stored and as tagged, read by key in one batch (owner, 12-04)."""
        from music_app.services.metadata import entry_with_original_tag_text

        names: set[str] = set()
        for album in albums:
            entries = [entry for entry in album.get("_file_entries") or () if isinstance(entry, Mapping)]
            entries += [_row_json_mapping(file.get("file_entry")) for file in album.get("_mixed_folder_files") or ()]
            for entry in entries:
                for shown in (entry, entry_with_original_tag_text(dict(entry))):
                    names.update(
                        str(value).strip() for value in (shown.get("artist"), shown.get("album_artist"))
                        if str(value or "").strip()
                    )
        relation_alias_maps = self._load_keyed_alias_maps(connection=connection)
        include_alias_names(relation_alias_maps, names)
        return dict(relation_alias_maps.get("alias_to_canonical") or {})

    def alias_to_canonical_for_names(self, artist_names: Iterable[object]) -> dict[str, object]:
        """The relation aliases of ``artist_names`` (with their families), read by key (owner, 12-04)."""
        with self._browse_connection_context() as connection:
            relation_alias_maps = self._load_keyed_alias_maps(connection=connection)
            include_alias_names(relation_alias_maps, artist_names)
        return dict(relation_alias_maps.get("alias_to_canonical") or {})

    def canonical_gallery_artist_names(self, artist_names: Iterable[object]) -> dict[str, str]:
        """Map local artist names to the canonical artist the Gallery groups them under."""
        names = list(artist_names)
        with self._browse_connection_context() as connection:
            relation_alias_maps = self._load_keyed_alias_maps(connection=connection)
            include_alias_names(relation_alias_maps, names)
        aliases = _servable_root_alias_to_canonical(relation_alias_maps)
        normalized_aliases = _normalized_artist_aliases(aliases)
        return {
            str(name): _canonical_artist_name(
                name, aliases, normalized_alias_to_canonical=normalized_aliases,
            )
            for name in names
        }

    def _load_keyed_alias_maps(self, query: str = "", *, connection: Any) -> dict[str, object]:
        return load_keyed_alias_maps(connection, query)

    def _load_relation_alias_maps(self, *, connection: Any | None = None) -> dict[str, object]:
        if connection is not None:
            return self._read_relation_alias_maps(connection)
        with self._browse_connection_context() as owned_connection:
            return self._read_relation_alias_maps(owned_connection)

    def _read_relation_alias_maps(self, connection: Any) -> dict[str, object]:
        from music_app.services.relation_projection_postgres import (
            relation_projection_stale_reason,
        )

        def fetch_one(cursor: Any) -> object | None:
            if callable(getattr(cursor, "fetchone", None)):
                return cursor.fetchone()
            if callable(getattr(cursor, "fetchall", None)):
                rows = list(cursor.fetchall())
                return rows[0] if rows else None
            return None

        identity_row = fetch_one(
            connection.execute(_relation_alias_maps_cache_identity_sql())
        )
        identity_payload = _row_mapping(identity_row)
        fingerprint = (
            str(identity_payload.get("library_id") or ""),
            str(identity_payload.get("relation_alias_fingerprint") or ""),
        )
        cacheable = bool(fingerprint[0] and fingerprint[1])
        # Every caller reads these library-sized maps and none changes them, so a hit shares them.
        cached = (
            self._get_cached_utility_projection("relation-alias-maps", copy_payload=False)
            if cacheable
            else None
        )
        if cached and cached.get("fingerprint") == fingerprint:
            # A hit shares the read-only maps and copies only the envelope, so its
            # cost does not grow with the library's ~19k aliases.
            return dict(cached.get("relation_views") or {})

        generation = 0
        if cacheable:
            cache_key = self._utility_projection_cache_key("relation-alias-maps")
            with _UTILITY_PROJECTION_CACHE_LOCK:
                generation = (
                    _UTILITY_PROJECTION_GENERATIONS.setdefault(cache_key, 0)
                    if cache_key
                    else 0
                )
            row = fetch_one(connection.execute(_relation_alias_maps_sql()))
        else:
            row = identity_row
        payload = _row_mapping(row)
        relation_views = {
            "alias_to_canonical": _row_json_mapping(payload.get("alias_to_canonical")),
            "canonical_to_aliases": _row_json_mapping(payload.get("canonical_to_aliases")),
        }
        if payload.get("projection_structure_complete") is True:
            relation_views.update(
                {
                    "artists": [],
                    "artists_sidebar": [],
                }
            )
        relation_projection = _row_json_mapping(payload.get("relation_projection"))
        scan_cache = {
            "relation_views": relation_views,
            "relation_projection": relation_projection,
        }
        result = {
            "alias_to_canonical": _row_json_mapping(
                relation_views.get("alias_to_canonical")
            ),
            "canonical_to_aliases": _row_json_mapping(
                relation_views.get("canonical_to_aliases")
            ),
            "projection_stale_reason": relation_projection_stale_reason(scan_cache),
            "projection_structure_complete": (
                payload.get("projection_structure_complete") is True
            ),
            "projection_snapshot_missing": (
                payload.get("projection_snapshot_missing") is True
            ),
        }
        loaded_fingerprint = (
            str(payload.get("library_id") or fingerprint[0]),
            str(payload.get("relation_alias_fingerprint") or fingerprint[1]),
        )
        if cacheable:
            self._set_cached_utility_projection(
                "relation-alias-maps",
                {"fingerprint": loaded_fingerprint, "relation_views": result},
                expected_generation=generation,
            )
        return result

    def _load_live_relation_alias_maps(self, *, connection: Any) -> dict[str, object]:
        from music_app.services.relation_projection_builder import build_postgres_relation_alias_views
        from music_app.services.relation_projection_postgres import load_relation_alias_source_rows_sql

        rows = list(connection.execute(load_relation_alias_source_rows_sql()).fetchall())
        relation_views = build_postgres_relation_alias_views(rows)
        return {
            "alias_to_canonical": _row_json_mapping(
                relation_views.get("alias_to_canonical")
            ),
            "canonical_to_aliases": _row_json_mapping(
                relation_views.get("canonical_to_aliases")
            ),
            "projection_stale_reason": "live_fallback",
        }

    def _load_album_rows_by_track_paths(self, track_paths: set[str]) -> list[object]:
        # Cover Look Up runs this on every open; a fresh connection cost 150-350 ms, the query under 2 ms.
        with self._browse_connection_context() as connection:
            cursor = connection.execute(
                _album_rows_by_track_paths_sql(),
                {"track_paths": sorted(track_paths)},
            )
            return list(cursor.fetchall())

    def _load_missing_album_rows_by_track_paths(self, track_paths: set[str]) -> list[object]:
        with self._browse_connection_context() as connection:
            cursor = connection.execute(
                _album_rows_by_track_paths_sql(missing=True),
                {"track_paths": sorted(track_paths)},
            )
            return list(cursor.fetchall())

    def _load_problematic_file_rows(
        self,
        album_key: str | None = None,
        *,
        candidate_summary: bool = True,
        connection: Any | None = None,
        album_ids: list[int] | None = None,
        leave_seqscan_off: bool = False,
        musicbrainz_artist: bool = False,
        album_ids_for_keys: Callable[[Any, list[str]], list[int]] | None = None,
        cover_not_found: bool = False,
    ) -> list[object]:
        """``musicbrainz_artist`` adds each requested album's known artist to an album-key read's rows,
        ``cover_not_found`` whether a search for each album's cover ended without one; an album-key read has both.
        ``album_ids_for_keys`` names the albums an album-key read loads; by default the requested albums and
        every duplicate candidate (``_load_duplicate_candidate_album_ids``)."""
        normalized_album_key = re.sub(r"::year::\d{4}$", "", str(album_key or "").strip()) or None
        selected_album_ids = [int(album_id) for album_id in (album_ids or [])]
        use_selected_album_ids = candidate_summary and album_ids is not None
        use_candidate_summary = (
            candidate_summary
            and normalized_album_key is None
            and not use_selected_album_ids
        )
        candidate_params = {
            "mojibake_candidate_pattern": MOJIBAKE_CANDIDATE_PATTERN,
            "encoding_candidate_chars": MOJIBAKE_ENCODING_CANDIDATE_CHARS,
        }

        def load_rows(active_connection: Any) -> list[object]:
            if normalized_album_key or use_selected_album_ids:
                # The physical-parent expression index beats six full file scans for selected albums; the
                # setting ends with this read (unless the caller says otherwise), so later reads plan as usual.
                return read_without_sequential_scans(
                    active_connection, lambda: read_rows(active_connection), reset=not leave_seqscan_off,
                )
            return read_rows(active_connection)

        def read_rows(active_connection: Any) -> list[object]:
            def execute(build_sql: Callable[[bool], str], params: Mapping[str, object]) -> Any:
                return _execute_problematic_sql(active_connection, self._database_url, build_sql, params)

            def album_rows(cursor: Any) -> list[object]:
                return _attach_good_copies(active_connection, list(cursor.fetchall()))

            def standalone_rows() -> list[object]:
                return self._load_problematic_loose_file_rows(
                    connection=active_connection,
                    limit=None,
                    album_key=normalized_album_key,
                )

            if _is_problematic_loose_tracks_key(normalized_album_key):
                return standalone_rows()
            if use_selected_album_ids:
                if not selected_album_ids:
                    return []
                cursor = execute(
                    lambda path_columns: _problematic_files_sql(
                        candidate_summary=True,
                        selected_album_ids=True,
                        path_columns=path_columns,
                        cover_not_found=cover_not_found,
                    ),
                    {"album_ids": selected_album_ids},
                )
                return album_rows(cursor)
            if use_candidate_summary:
                cursor = execute(
                    lambda path_columns: _problematic_files_sql(candidate_summary=True, path_columns=path_columns),
                    candidate_params,
                )
                return [*album_rows(cursor), *standalone_rows()]
            if normalized_album_key is not None:
                requested_key = str(album_key or "").strip()
                # A year key a scan stored is its own album (a re-recording, say): read only that album.
                read_album_ids = album_ids_for_keys or (
                    lambda reading, keys: _load_duplicate_candidate_album_ids(reading, keys, repository=self)
                )
                duplicate_album_ids = (
                    read_album_ids(active_connection, [requested_key])
                    if requested_key != normalized_album_key else []
                )
                candidate_keys = [normalized_album_key]
                if not duplicate_album_ids and normalized_album_key != requested_key:
                    # Separate-release keys use canonical album metadata, which can differ from the durable
                    # persisted artist credit: the persisted index names the item's albums, read by key.
                    identities = problematic_index.separate_release_album_identities(
                        active_connection, requested_key, normalized_album_key,
                    )
                    candidate_keys = [
                        str(identity["album_key"])
                        for row in identities
                        if (identity := _row_mapping(row))
                        and _album_separate_release_key(
                            str(identity.get("album_artist") or ""),
                            str(identity.get("album_title") or ""),
                            identity.get("album_edition"),
                        ) == normalized_album_key
                    ]
                # No matching album has no duplicate identity: read no candidates (the empty-key call
                # would load the whole library's identity index).
                duplicate_album_ids = duplicate_album_ids or read_album_ids(
                    active_connection, candidate_keys,
                ) if candidate_keys else []
                cursor = execute(
                    lambda path_columns: _problematic_files_sql(
                        duplicate_candidates=True, path_columns=path_columns, musicbrainz_artist=musicbrainz_artist,
                        cover_not_found=musicbrainz_artist or cover_not_found,
                    ),
                    {"album_ids": duplicate_album_ids},
                )
                return album_rows(cursor)
            cursor = execute(
                lambda path_columns: _problematic_files_sql(path_columns=path_columns),
                {"album_key": normalized_album_key},
            )
            return [*album_rows(cursor), *standalone_rows()]

        if connection is not None:
            return load_rows(connection)
        # One album is a short read; the whole-library scan must not hold a shared browse connection.
        with (
            self._browse_connection_context()
            if normalized_album_key
            else self._owned_connection_context()
        ) as owned_connection:
            return load_rows(owned_connection)

    def _load_problematic_loose_file_rows(
        self,
        *,
        connection: Any,
        limit: int | None,
        private_paths: set[str] | None = None,
        seed_private_paths: set[str] | None = None,
        membership_group_ids: set[str] | None = None,
        album_key: str | None = None,
        album_keys: set[str] | None = None,
        after: tuple[str, str, str, str] | None = None,
        membership_folders: set[tuple[int, str]] | None = None,
        all_roots: bool = False,
    ) -> list[object]:
        """Loose files with a membership problem, by group. ``membership_folders`` (root id, folder) and
        ``all_roots`` are the Problematic Files drain's (case 55): it stores every root's groups and the read
        applies root activity."""
        selected_group_ids = sorted(membership_group_ids or ())
        if private_paths is None and not selected_group_ids and not membership_folders:
            headers = self._inventory_repository.load_membership_problem_group_headers(
                # The SQL prefix excludes earlier owners; Python applies the
                # hash-derived public key boundary exactly before slicing.
                limit=None if after is not None else limit,
                connection=connection,
                private_paths=seed_private_paths,
                after=after,
            )
            matching_keys = {
                str(value or "") for value in (album_keys or set())
                if str(value or "")
            }
            if album_key:
                matching_keys.add(album_key)
            ordered_headers = sorted(
                headers,
                key=lambda header: _problematic_summary_sort_key({
                    "name": "Loose Tracks",
                    "album_artist": header.get("album_artist"),
                    "year": header.get("year"),
                    "key": _problematic_loose_group_key(header.get("group_id")),
                }),
            )
            if after is not None:
                ordered_headers = [
                    header for header in ordered_headers
                    if _problematic_summary_sort_key({
                        "name": "Loose Tracks",
                        "album_artist": header.get("album_artist"),
                        "year": header.get("year"),
                        "key": _problematic_loose_group_key(header.get("group_id")),
                    }) > after
                ]
            if matching_keys:
                ordered_headers = [
                    header for header in ordered_headers
                    if _problematic_loose_group_key(header.get("group_id"))
                    in matching_keys
                ]
            elif limit is not None:
                ordered_headers = ordered_headers[:limit]
            selected_group_ids = [
                str(header.get("group_id") or "")
                for header in ordered_headers
            ]
            if not selected_group_ids:
                return []
        candidates = self._inventory_repository.load_non_album_candidates(
            private_paths=private_paths,
            limit=MAX_NON_ALBUM_CANDIDATE_LIMIT,
            connection=connection,
            unassigned_only=True,
            membership_problems_only=True,
            membership_group_ids=selected_group_ids,
            membership_folders=membership_folders,
            all_roots=all_roots,
        )
        rows = []
        for raw in candidates:
            row = dict(raw)
            entry = dict(_row_json_mapping(row.get("file_entry")))
            if row.get("album_id") is not None or not current_membership_label(entry.get("local_album_membership_problem")):
                continue
            private_path = row.get("private_path")
            membership_group_id = str(row.get("membership_group_id") or "")
            membership_group_folder = str(row.get("membership_group_folder") or "")
            if not membership_group_id:
                raise RuntimeError("Persisted loose-track row is missing its SQL group identity.")
            key = _problematic_loose_group_key(membership_group_id)
            if album_key is not None and key != album_key:
                continue
            row.update(
                album_key=key,
                file_private_path=private_path,
                track_title=row.get("title") or entry.get("title"),
                track_artist_name=entry.get("artist") or row.get("artist_name"),
                file_library_root_id=row.get("root_id"),
                file_library_root_category=row.get("library_root_category"),
                album_title="Loose Tracks",
                album_release_year=entry.get("year"),
                album_metadata={
                    "album_artist": entry.get("album_artist")
                    or entry.get("artist")
                    or "Unknown Artist"
                },
                loose_track_folder_path=membership_group_folder,
                loose_track_membership_group_id=membership_group_id,
                # A file without the tag reads as a placeholder ("Unknown Artist"); its card names only its folder.
                loose_track_artist=next((value for value in (entry.get("artist"), entry.get("album_artist"))
                                         if has_meaningful_album_name(value)), None),
                loose_track_album=entry.get("album") if has_meaningful_album_name(entry.get("album")) else None,
                file_size=row.get("file_size_bytes"),
                file_local_album_membership_problem=current_membership_label(entry["local_album_membership_problem"]),
                # A loose file forms no album, so no strict multi-album folder holds it as one.
                file_mixed_album_folder=False,
            )
            rows.append(row)
        _attach_loose_ignored_repair_keys(connection, rows)
        return _attach_good_copies(connection, rows)

    def _load_utility_rules_rows(self) -> list[object]:
        with self._browse_connection_context() as connection:
            from music_app.services.rule_state_postgres import ignored_repair_intents_with_failures

            pending, failed = ignored_repair_intents_with_failures(connection)
            cursor = connection.execute(_utility_rules_sql(), _utility_rules_params(pending, failed))
            # A failed intent's rules come back named, as source_kind "failed"; the Rules tab reports them apart.
            failures = {str(item["row_key"]): item for item in failed}
            rows = [
                {**row, **{key: failures[row["ignored_repair_key"]].get(key) for key in ("failure", "failure_kind", "failed_at")}}
                if isinstance(row, Mapping) and row.get("source_kind") == "failed" else row
                for row in cursor.fetchall()
            ]
            return _with_album_artist_rule_aliases(connection, rows)

    def wait_for_inventory_publication(self, *, timeout_seconds: float) -> bool:
        """Wait, at most ``timeout_seconds``, for a publication holding the inventory lock to commit.
        Takes and releases the lock in one short transaction; returns False when the wait ran out."""
        from music_app.services.relation_projection_postgres import inventory_publication_advisory_lock_sql
        from music_app.services.scan_cache_persistence import set_local_lock_wait

        try:
            with self._connect_to_database() as connection:
                set_local_lock_wait(connection, timeout_seconds)
                connection.execute(inventory_publication_advisory_lock_sql(caller="publication_wait"))
            return True
        except Exception as error:
            if getattr(error, "sqlstate", None) == "55P03":  # lock_not_available
                return False
            raise

    def _connect_to_database(self) -> Any:
        if not self._database_url:
            raise RuntimeError("ALBUM_HAVEN_APP_DATABASE_URL is required for Postgres library browse.")
        return self._connect(self._database_url)

    @contextmanager
    def _browse_connection_context(self) -> Any:
        """Short reads lease the small shared browse pool."""
        with self._undiagnosed_browse_connection() as connection:
            yield connection

    @contextmanager
    def _undiagnosed_browse_connection(self) -> Any:
        if self._use_shared_connection_pool:
            with _pooled_connection(self._database_url, workload="browse") as connection:
                yield connection
            return
        with self._owned_connection_context() as connection:
            yield connection

    @contextmanager
    def _owned_connection_context(self) -> Any:
        """A fresh connection, for writes and whole-library reads that must not starve the browse pool."""
        connection_resource = self._connect_to_database()
        if callable(getattr(connection_resource, "__enter__", None)):
            with connection_resource as connection:
                yield connection
            return
        try:
            yield connection_resource
        finally:
            close = getattr(connection_resource, "close", None)
            if callable(close):
                close()

    def _search_connection_context(self) -> Any:
        return self._browse_connection_context()

    def _config_value(self, key: str, default: object = "") -> object:
        return self._config.get(key, default)

    def _utility_projection_cache_key(self, kind: str) -> tuple[str, str] | None:
        if not self._database_url:
            return None
        normalized_kind = str(kind or "").strip()
        if not normalized_kind:
            return None
        return (self._database_url, normalized_kind)

    def _get_cached_utility_projection(
        self,
        kind: str,
        *,
        copy_payload: bool = True,
    ) -> dict[str, object] | None:
        cache_key = self._utility_projection_cache_key(kind)
        if cache_key is None:
            return None
        with _UTILITY_PROJECTION_CACHE_LOCK:
            payload = _UTILITY_PROJECTION_CACHE.get(cache_key)
            if payload is None:
                return None
            return deepcopy(payload) if copy_payload else payload

    def _apply_cover_changes(
        self,
        kind: str,
        reload_albums: Callable[[Mapping[str, object], set[str]], dict[str, object]],
    ) -> None:
        """Bring the cached projection up to the cover changes noted since it was built."""
        cache_key = self._utility_projection_cache_key(kind)
        while True:
            with _UTILITY_PROJECTION_CACHE_LOCK:
                payload = _UTILITY_PROJECTION_CACHE.get(cache_key)
                changes = dict(_UTILITY_COVER_CHANGES.get(cache_key) or {})
            if payload is None or not changes:
                return
            updated = reload_albums(payload, set(changes))
            with _UTILITY_PROJECTION_CACHE_LOCK:
                # Another read or a rebuild replaced the payload: apply to that one.
                if _UTILITY_PROJECTION_CACHE.get(cache_key) is not payload:
                    continue
                _UTILITY_PROJECTION_CACHE[cache_key] = updated
                pending = _UTILITY_COVER_CHANGES.get(cache_key, {})
                # A change noted during the reload waits for the next read.
                for path, change in changes.items():
                    if pending.get(path) is change:
                        del pending[path]
                return

    def _set_cached_utility_projection(
        self,
        kind: str,
        payload: dict[str, object],
        *,
        expected_generation: int | None = None,
    ) -> bool:
        """Cache ``payload`` unless the kind was invalidated since ``expected_generation``."""
        cache_key = self._utility_projection_cache_key(kind)
        if cache_key is None:
            return False
        with _UTILITY_PROJECTION_CACHE_LOCK:
            if (
                expected_generation is not None
                and _UTILITY_PROJECTION_GENERATIONS.get(cache_key, 0) != expected_generation
            ):
                return False
            _UTILITY_PROJECTION_CACHE[cache_key] = deepcopy(payload)
            if kind in _REWARMED_UTILITY_KINDS and self._allow_background_prewarm:
                _UTILITY_PROJECTION_REWARM[cache_key] = partial(
                    self.queue_utility_projection_prewarm, kind
                )
        return True

    def _problematic_candidate_album_ids(self, connection: Any) -> frozenset[int]:
        """Every album the complete list evaluates (the index backfill's whole-library pass)."""
        cursor = _execute_problematic_sql(
            connection,
            self._database_url,
            lambda path_columns: _problematic_files_sql(
                candidate_summary=True, candidate_ids_only=True, path_columns=path_columns,
            ),
            {
                "mojibake_candidate_pattern": MOJIBAKE_CANDIDATE_PATTERN,
                "encoding_candidate_chars": MOJIBAKE_ENCODING_CANDIDATE_CHARS,
            },
        )
        # Loose files without an album join the union as null album ids.
        return frozenset(
            int(album_id) for row in cursor.fetchall()
            if (album_id := _row_mapping(row)["album_id"]) is not None
        )

    def queue_settings_projection_prewarm(self) -> None:
        kinds = [] if self._config.get("SHARED_LIBRARY_BROWSE_ONLY") else ["loose-tracks"]
        kinds.append("rules")
        problematic_index.queue_maintenance(self)
        for kind in kinds:
            self.queue_utility_projection_prewarm(kind)

    def queue_utility_projection_prewarm(self, kind: str) -> None:
        required_loose_track_refresh = (
            kind == "loose-tracks"
            and self._use_shared_connection_pool
            and not self._config.get("SHARED_LIBRARY_BROWSE_ONLY")
        )
        if not self._allow_background_prewarm and not required_loose_track_refresh:
            return
        cache_key = self._utility_projection_cache_key(kind)
        if cache_key is None:
            return
        with _UTILITY_PROJECTION_CACHE_LOCK:
            if cache_key in _UTILITY_PROJECTION_CACHE:
                return
            if cache_key in _UTILITY_PROJECTION_PREWARM_INFLIGHT:
                return
            generation = _UTILITY_PROJECTION_GENERATIONS.setdefault(cache_key, 0)
            _UTILITY_PROJECTION_PREWARM_INFLIGHT.add(cache_key)
        _UTILITY_PROJECTION_PREWARM_EXECUTOR.submit(
            self._run_utility_projection_prewarm,
            kind,
            cache_key,
            generation,
        )

    def _run_utility_projection_prewarm(
        self,
        kind: str,
        cache_key: tuple[str, str],
        queued_generation: int,
    ) -> None:
        try:
            if kind == "rules":
                self.build_utility_rules_payload()
            elif kind == "loose-tracks":
                # Case 64: drains a ready store's waiting marks, never builds it: a request or a write queues
                # this, and only the start-up owner (LooseTrackStoreOwner) builds. Nothing is cached, so a
                # later queue always reaches the drain.
                from music_app.services import loose_track_store

                loose_track_store.drain_waiting(self._inventory_repository, self._owned_connection_context)
        finally:
            with _UTILITY_PROJECTION_CACHE_LOCK:
                _UTILITY_PROJECTION_PREWARM_INFLIGHT.discard(cache_key)
                replay = (
                    _UTILITY_PROJECTION_GENERATIONS.get(cache_key, 0)
                    != queued_generation
                    and cache_key not in _UTILITY_PROJECTION_CACHE
                )
            if replay:
                self.queue_utility_projection_prewarm(kind)


def _first_inventory_value(*values: object) -> object:
    for value in values:
        if value is not None:
            return value
    return None


def _non_album_entry_from_inventory_candidate(row: object) -> dict[str, object]:
    payload = _row_mapping(row)
    file_entry = dict(_row_json_mapping(payload.get("file_entry")))
    track_metadata = _row_json_mapping(payload.get("track_metadata"))
    album_metadata = _row_json_mapping(payload.get("album_metadata"))
    entry = dict(file_entry)
    entry.update({
        "album_id": payload.get("album_id"),
        "track_ref": str(payload.get("track_key") or ""),
        "track_preference_overlay": payload.get("track_preference_overlay"),
        "track_scrobble_count": payload.get("track_scrobble_count"),
        "track_popularity": payload.get("track_popularity"),
        **({"file_number": payload["file_number"]} if "file_number" in payload else {}),
        "path": str(
            _first_inventory_value(
                payload.get("private_path"),
                file_entry.get("path"),
                "",
            )
            or ""
        ),
        "artist": _first_inventory_value(
            payload.get("raw_file_artist"),
            file_entry.get("artist"),
            payload.get("raw_track_artist"),
            track_metadata.get("artist"),
            payload.get("artist_name"),
            "",
        ),
        "album_artist": _first_inventory_value(
            payload.get("raw_file_album_artist"),
            file_entry.get("album_artist"),
            payload.get("raw_track_album_artist"),
            payload.get("raw_album_artist"),
            album_metadata.get("album_artist"),
            payload.get("artist_name"),
            "",
        ),
        "album": _first_inventory_value(
            payload.get("raw_file_album"),
            file_entry.get("album"),
            payload.get("raw_track_album"),
            payload.get("album_title"),
            "",
        ),
        "title": _first_inventory_value(
            payload.get("raw_file_title"),
            file_entry.get("title"),
            payload.get("track_title"),
            "",
        ),
        "year": _first_inventory_value(
            file_entry.get("year"),
            payload.get("raw_track_year"),
            track_metadata.get("year"),
            payload.get("album_release_year"),
        ),
        "edition": _first_inventory_value(
            file_entry.get("edition"),
            payload.get("album_edition"),
            album_metadata.get("edition"),
            "",
        ),
        "track_number": _first_inventory_value(
            payload.get("track_number"),
            file_entry.get("track_number"),
        ),
        "disc_number": _first_inventory_value(
            payload.get("disc_number"),
            file_entry.get("disc_number"),
        ),
        "duration_seconds": _coerce_duration_seconds(
            _first_inventory_value(
                payload.get("duration_seconds"),
                file_entry.get("duration_seconds"),
            ),
        ),
        "cover_path": _first_inventory_value(
            payload.get("album_cover_path"),
            file_entry.get("cover_path"),
        ),
        "cover_revision": _first_inventory_value(
            payload.get("album_cover_revision"),
            album_metadata.get("cover_revision"),
            file_entry.get("cover_revision"),
        ),
        "library_root_id": payload.get("root_id"),
        "library_root_category": _first_inventory_value(
            payload.get("library_root_category"),
            file_entry.get("library_root_category"),
        ),
        "exception_type": normalize_exception_value(
            payload.get("exception_type")
            if payload.get("exception_override_present") is True
            else _first_inventory_value(
                payload.get("exception_type"),
                file_entry.get("exception_type"),
            )
        ),
        "custom_collection_name": str(
            (
                payload.get("custom_collection_name")
                if payload.get("exception_override_present") is True
                else _first_inventory_value(
                    payload.get("custom_collection_name"),
                    file_entry.get("custom_collection_name"),
                )
            )
            or ""
        ).strip(),
    })
    entry["raw_artist"] = entry.get("artist")
    entry["raw_album_artist"] = entry.get("album_artist")
    return entry


def _non_album_artist_scope(
    visible_artist_names: Iterable[object],
    alias_to_canonical: Mapping[str, object],
    canonical_to_aliases: Mapping[str, object],
) -> tuple[set[str], set[str]]:
    from music_app.services.view_search import normalize_search_text

    visible_artists = {
        str(artist or "").strip()
        for artist in visible_artist_names
        if str(artist or "").strip()
    }
    visible_artist_keys = {local_inventory_identity_key(artist) for artist in visible_artists}
    visible_path_parts = {
        normalize_search_text(alias)
        for alias in _expanded_artist_name_list(
            visible_artists,
            alias_to_canonical or {},
            canonical_to_aliases or {},
        )
        if normalize_search_text(alias)
    }
    return visible_artist_keys, visible_path_parts


def non_album_scope_keys(artist_names: Iterable[object], path: object) -> set[str]:
    """Every key the artist scope matches a loose track on: 'a:' + each tested name's identity key and
    'p:' + each folder of its path (normalized as search text). The matcher and the Loose Tracks store's
    stored keys (0300) both come from here."""
    from music_app.services.view_search import normalize_search_text

    keys = {"a:" + key for key in (local_inventory_identity_key(name) for name in artist_names) if key}
    keys.update(
        "p:" + part
        for part in (normalize_search_text(name) for name in Path(str(path or "")).parts[:-1])
        if part
    )
    return keys


def _non_album_scope_query_keys(visible_artist_keys: Iterable[str], visible_path_parts: Iterable[str]) -> set[str]:
    return {"a:" + key for key in visible_artist_keys if key} | {"p:" + part for part in visible_path_parts if part}


def _non_album_entry_is_in_artist_scope(
    artist_names: Iterable[object],
    path: object,
    visible_artist_keys: set[str],
    visible_path_parts: set[str],
) -> bool:
    if not visible_artist_keys:
        return True
    return bool(
        non_album_scope_keys(artist_names, path)
        & _non_album_scope_query_keys(visible_artist_keys, visible_path_parts)
    )


def _filter_non_album_snapshot_tracks(
    tracks: Iterable[object],
    *,
    visible_library_categories: list[str],
    visible_artist_names: Iterable[object] = (),
    alias_to_canonical: Mapping[str, object] | None = None,
    canonical_to_aliases: Mapping[str, object] | None = None,
    query: object = "",
) -> list[dict[str, object]]:
    visible_artist_keys, visible_path_parts = _non_album_artist_scope(
        visible_artist_names,
        alias_to_canonical or {},
        canonical_to_aliases or {},
    )
    query_text = str(query or "").strip()
    filtered = []
    # Owner (11-17): normalize the alias map once per request; per track it made main search take seconds.
    normalized_aliases = None
    for raw_track in tracks:
        track = dict(_row_mapping(raw_track))
        # A built row names its source as library_category (build_non_album_track_list).
        source = {"library_root_category": track.get("library_root_category") or track.get("library_category")}
        if not entry_visible_in_categories(source, visible_library_categories):
            continue
        if not _non_album_entry_is_in_artist_scope(
            (track.get("artist"), track.get("album_artist")),
            track.get("display_path") or track.get("path"),
            visible_artist_keys,
            visible_path_parts,
        ):
            continue
        if query_text:
            if normalized_aliases is None:
                normalized_aliases = _normalized_artist_aliases(alias_to_canonical or {})
            if not _non_album_entry_matches_query(
                track,
                query_text,
                artist_names=_expanded_artist_name_list(
                    (track.get("artist"), track.get("album_artist")),
                    alias_to_canonical or {},
                    canonical_to_aliases or {},
                    normalized_alias_to_canonical=normalized_aliases,
                ),
            ):
                continue
        filtered.append(track)
    return filtered


def _non_album_entry_matches_query(
    entry: Mapping[str, object],
    query: object,
    *,
    artist_names: Iterable[object] = (),
) -> bool:
    from music_app.services.view_search import fold_search_accents

    query_text = str(query or "")
    folded_query = fold_search_accents(query_text)
    if not folded_query:
        return True
    file_name = Path(str(entry.get("path") or "")).name
    return any(
        folded_query in fold_search_accents(str(value or ""))
        for value in (*artist_names, entry.get("album_artist"), entry.get("artist"))
    ) or any(
        query_text.lower() in str(value or "").strip().lower()
        for value in (
            entry.get("album"), entry.get("title"), file_name,
            Path(file_name).stem, entry.get("disc_subtitle"),
            # Owner (2026-11-23): the year and the exception type (a custom collection's name) too.
            entry.get("year"), normalize_exception_value(entry.get("exception_type")),
            # Owner (2026-11-17): a search covers Custom Collections by their names.
            entry.get("custom_collection_name"),
        )
    )


def non_album_search_text(candidates: Iterable[Mapping[str, object]]) -> tuple[str, str]:
    """The values ``_non_album_entry_matches_query`` tests in a track's files, as the Loose Tracks store keeps
    them for the indexed search lookup (0318): artist names folded as the matcher folds them, and the other
    values lowercased, one per line. A superset of what the matcher reads (raw and displayed forms), because the
    lookup only finds candidates; the matcher decides. Alias names are not stored: the lookup meets them
    through the artist scope keys."""
    from music_app.services.non_album_view_payloads import (
        _display_track_title,
        _normalized_artist,
        _normalized_year,
    )
    from music_app.services.view_search import fold_search_accents

    folded: set[str] = set()
    plain: set[str] = set()
    for candidate in candidates:
        entry = _non_album_entry_from_inventory_candidate(candidate)
        folded.update(
            fold_search_accents(str(value or ""))
            for value in (entry.get("artist"), entry.get("album_artist"), _normalized_artist(entry))
        )
        file_name = Path(str(entry.get("path") or "")).name
        plain.update(
            str(value or "").strip().lower()
            for value in (
                entry.get("album"), entry.get("title"), _display_track_title(entry), file_name,
                Path(file_name).stem, entry.get("disc_subtitle"), entry.get("year"),
                _normalized_year(entry.get("year")), normalize_exception_value(entry.get("exception_type")),
                entry.get("custom_collection_name"),
            )
        )
    return "\n".join(sorted(value for value in folded if value)), "\n".join(sorted(value for value in plain if value))


# A selected artist's window starts this many rows above it: half the client's rendered rows.
_ARTIST_TREE_REVEAL_BEFORE = 80


def _read_artist_tree_window(connection, params: Mapping[str, object], *, artist: str = "") -> dict[str, object]:
    """One window of the scope's artist tree by rank (gallery_artist_tree), with the header's artist count."""
    from music_app.services import gallery_artist_tree as tree
    from music_app.services.gallery_projection_postgres import (
        BUILDER_VERSION,
        SERVABLE_PREVIOUS_BUILDER_VERSIONS,
        gallery_projection_context,
        gallery_projection_scope_key,
        gallery_tree_revision,
    )

    size = _artist_tree_window_int(params.get("size"), tree.ARTIST_TREE_WINDOW_LIMIT, "size")
    context = gallery_projection_context(connection)
    if not context:
        raise GalleryProjectionPending("Gallery is being prepared.")
    library_id = context["library_id"]
    # As the page: a servable previous builder's tree answers until the running builder's is published.
    versions = (BUILDER_VERSION, *SERVABLE_PREVIOUS_BUILDER_VERSIONS)
    for builder_version in versions:
        scope_key = gallery_projection_scope_key(_root_sidebar_view_state(params), builder_version)
        try:
            header = tree.artist_tree_header(connection, library_id, scope_key)
            break
        except GalleryProjectionPending as pending:
            if builder_version != versions[-1]:
                continue
            # The page asks again once /status reports a later publication than this one (fetchArtistTree).
            raise GalleryProjectionPending(
                str(pending), publication_revision=context["publication_revision"]) from pending
    payload: dict[str, object] = {"artist_count": header["artist_count"], "revision": header["revision"]}
    if artist:
        rank = tree.artist_tree_rank(connection, library_id, scope_key, artist_name=artist)
        payload["artist_rank"] = rank
        payload["artist_found"] = rank is not None
        if rank is None:
            # Not in the published tree: said so, never answered with another window, which the page could not
            # tell from the artist's own. The tree revision read here tells a tree an edit has not published
            # yet (behind) from one that lists no such artist; the page asks once more when /status reports
            # another tree revision, never on a timer.
            revision = gallery_tree_revision(connection, context)
            payload.update({"artist_tree_revision": revision, "tree_behind": revision.endswith("-behind"),
                            "start": None, "artists": []})
            return payload
        before = _artist_tree_window_int(params.get("before"), 0, "before")
        start = max(rank - before, 0)
    else:
        start = _artist_tree_window_int(params.get("start"), 0, "start")
    rows = tree.artist_tree_window(connection, library_id, scope_key, rank=start, size=size)
    payload["start"] = start
    payload["artists"] = [{"artist": row["artist_name"], "artist_display": row["artist_display"],
                           "count": int(row["occurrence_count"])} for row in rows]
    return payload


class InvalidArtistTreeWindow(ValueError):
    """An artist tree window request whose start, size or offset is not a non-negative integer."""


def _artist_tree_window_int(value: object, default: int, name: str) -> int:
    if value is None or value == "":
        return default
    try:
        number = int(str(value))
    except ValueError:
        raise InvalidArtistTreeWindow(f"The artist window {name} must be a whole number.") from None
    if number < 0:
        raise InvalidArtistTreeWindow(f"The artist window {name} is never negative.")
    return number


def _like_contains(text: str) -> str:
    """A LIKE pattern that matches ``text`` anywhere, literally (the default escape is a backslash)."""
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _include_loose_candidate_artists(
    include_names: Callable[[Iterable[object]], None] | None, candidates: Iterable[object],
) -> None:
    """Keyed alias maps read the artists loose-track candidates show before they are grouped."""
    if callable(include_names):
        include_names({
            str(entry.get("album_artist") or entry.get("artist") or "").strip()
            for entry in map(_non_album_entry_from_inventory_candidate, map(_row_mapping, candidates))
        } - {""})


def is_listed_loose_entry(entry: Mapping[str, object], exception_type: str) -> bool:
    """Whether Loose Tracks lists a candidate file: it has an exception, a membership problem, or no meaningful
    album, its own or its folder's. The Loose Tracks store keys and counts exactly the files this lists
    (loose_track_store._list_fields)."""
    from music_app.services.untagged_folder_albums import held_album

    if exception_type or entry.get("local_album_membership_problem"):
        return True
    album = (held_album(entry) or {}).get("album") or entry.get("album")
    return not has_meaningful_album_name(album) or is_loose_track_album_value(album)


def _loose_tracks_page_size(value: object) -> int:
    """The tracks a library-wide page asks for: one page, or the rows already shown when an open list is read
    again, never more than the loader's cap."""
    from music_app.services import loose_track_store

    try:
        size = int(str(value or "").strip() or loose_track_store.PAGE_SIZE)
    except ValueError:
        size = loose_track_store.PAGE_SIZE
    return max(1, min(size, MAX_NON_ALBUM_CANDIDATE_LIMIT))


def _loose_track_tally_totals(connection: Any, categories: list[str]) -> dict[str, int | None]:
    """All Loose Tracks and Interviews for these sources, from the store's tallies (0361): a few rows, never the
    list. Unknown (None) while the store is not ready."""
    from music_app.services import loose_track_store

    if not loose_track_store.is_ready(loose_track_store.load_state(connection)):
        return {"loose_tracks_count": None, "interviews_count": None}
    totals = _loose_tracks_totals(loose_track_store.read_totals(connection, categories=categories))
    return {
        "loose_tracks_count": totals["track_count"],
        "interviews_count": sum(
            section["track_count"] for section in totals["sections"] if section["exception_type"] == "Interview"
        ),
    }


def _loose_tracks_totals(sections: Iterable[Mapping[str, object]]) -> dict[str, object]:
    """The whole library-wide list's track count and length, and each section's, in the page's section order."""
    from music_app.services.loose_track_store import section_order

    listed = sorted(
        ({
            "exception_type": str(row.get("exception_type") or ""),
            "custom_collection_name": str(row.get("collection_name") or ""),
            "track_count": int(row.get("tracks") or 0),
            "duration_seconds": float(row.get("duration_seconds") or 0),
        } for row in sections),
        key=lambda section: section_order(section["exception_type"], section["custom_collection_name"]),
    )
    return {
        "track_count": sum(section["track_count"] for section in listed),
        "duration_seconds": sum(section["duration_seconds"] for section in listed),
        "sections": listed,
    }


def _non_album_entries_from_inventory_candidates(
    rows: Iterable[object],
    *,
    visible_library_categories: list[str],
    alias_to_canonical: Mapping[str, object],
    canonical_to_aliases: Mapping[str, object],
    visible_artist_names: Iterable[object] = (),
    query: object = "",
    include_library_wide: bool = False,
) -> list[dict[str, object]] | tuple[list[dict[str, object]], list[dict[str, object]]]:
    """Loose-track entries visible to the artist scope; with ``include_library_wide``
    also the library-wide list, from one pass."""
    visible_artist_keys, visible_path_parts = _non_album_artist_scope(
        visible_artist_names,
        alias_to_canonical,
        canonical_to_aliases,
    )
    # Loose tracks follow the Gallery search rule (_search_preview_sql): the whole
    # query inside an artist (accents folded), album, title, file or CD name.
    query_text = str(query or "")
    normalized_alias_to_canonical = {
        local_inventory_identity_key(alias): canonical
        for alias, canonical in alias_to_canonical.items()
        if local_inventory_identity_key(alias)
    }
    entries: list[dict[str, object]] = []
    library_entries: list[dict[str, object]] = []
    for row in rows:
        payload = _row_mapping(row)
        entry = _non_album_entry_from_inventory_candidate(payload)
        exception_type = normalize_exception_value(entry.get("exception_type"))
        if not is_listed_loose_entry(entry, exception_type):
            continue
        entry_artist = str(entry.get("album_artist") or entry.get("artist") or "").strip()
        canonical_artist = _canonical_artist_name(
            entry_artist,
            alias_to_canonical,
            normalized_alias_to_canonical=normalized_alias_to_canonical,
        )
        entry["album_artist"] = canonical_artist or entry_artist
        entry["exception_type"] = exception_type
        if not entry_visible_in_categories(entry, visible_library_categories):
            continue
        relative_path = str(
            payload.get("relative_path") or payload.get("private_path") or ""
        ).strip()
        in_artist_scope = _non_album_entry_is_in_artist_scope(
            (entry_artist, canonical_artist),
            relative_path,
            visible_artist_keys,
            visible_path_parts,
        )
        if not in_artist_scope and not include_library_wide:
            continue
        if not _non_album_entry_matches_query(
            entry,
            query_text,
            artist_names=(entry_artist, canonical_artist),
        ):
            continue
        if include_library_wide:
            library_entries.append(entry)
        if in_artist_scope:
            # Separate dicts: callers enrich each list independently.
            entries.append(dict(entry) if include_library_wide else entry)
    return (entries, library_entries) if include_library_wide else entries

def _connect(database_url: str) -> Any:
    return _leased_connection(database_url)


def _row_mapping(row: object) -> Mapping[str, object]:
    if isinstance(row, Mapping):
        return row
    if isinstance(row, (tuple, list)) and len(row) >= 3:
        return {"artist_name": row[0], "sort_name": row[1], "album_count": row[2]}
    return {}


def _has_album_title_identity(album_key: object) -> bool:
    key = str(album_key or "").strip()
    if not key:
        return False
    parts = key.split("::")
    return len(parts) < 2 or bool(parts[1].strip())


def _paced(items: Iterable[_T], cooperative: bool) -> Iterable[_T]:
    """A background builder's whole-library loop steps aside for requests in flight every 250 rows. Start-up's
    gallery scope preparation ran beside the first saves after a restore and held them up to 800 ms
    (FTC-TAGS-032P, 2026-12-07). Other code passes False: it loops at full speed, except a scan's publication, which
    gives way at each row (republishing one gallery slowed small requests to 0.6 s for 2 to 4 s)."""
    if not cooperative:
        return foreground_requests.giving_way(items)
    return _paced_items(items)


def _paced_items(items: Iterable[_T]) -> Iterable[_T]:
    for count, item in enumerate(items, start=1):
        foreground_requests.pause_every(count)
        yield item


def _prepare_root_gallery_snapshot(
    rows: Iterable[object], missing_albums: list[dict[str, object]],
    aliases: Mapping[str, object], view_state: Mapping[str, object],
    *, revision_namespace: str = "", cooperative: bool = False,
) -> dict[str, object]:
    """Prepare the existing complete canonical membership and content revision. A background builder passes
    `cooperative` so its loops step aside for requests (`_paced`)."""
    occurrences = {}
    candidates = []
    missing_keys = {str(item.get("key") or item.get("album_ref") or "") for item in missing_albums}
    normalized_aliases = _normalized_artist_aliases(aliases)
    canonical_names = {}
    artist_identities = {}
    for source in _paced(rows, cooperative):
        row = dict(_row_mapping(source))
        key = str(row.get("album_key") or "")
        if not _has_album_title_identity(key) or key in missing_keys:
            continue
        source_artist = str(row.get("artist_name") or "").strip()
        if source_artist not in canonical_names:
            canonical_names[source_artist] = _canonical_artist_name(source_artist, aliases,
                normalized_alias_to_canonical=normalized_aliases)
        artist = canonical_names[source_artist]
        if artist not in artist_identities:
            artist_identities[artist] = _row_artist_identity({"artist_name": artist})
        identity = artist_identities[artist]
        # Root canonicalization intentionally sorts by the canonical display,
        # matching _canonicalize_artist_rows for non-expanded source rows.
        row.update(artist_name=artist, artist_id=identity, artist_sort_name=artist.casefold())
        candidates.append(row)
    candidates = _suppress_split_release_composite_owner_rows(
        candidates, alias_to_canonical=aliases, cooperative=cooperative,
    )
    for album in missing_albums:
        artist = _canonical_artist_name(album.get("album_artist") or "Unknown Artist", aliases, normalized_alias_to_canonical=normalized_aliases)
        key = str(album.get("key") or album.get("album_ref") or "")
        identity = _row_artist_identity({"artist_name": artist})
        candidates.append(dict(artist_name=artist, artist_id=identity,
            album_key=key, album_title=album.get("name"), album_release_year=album.get("year"),
            missing_album=album))
    displays = {}
    sort_names = {}
    for row in _paced(candidates, cooperative):
        identity, display = row["artist_id"], row["artist_name"]
        if identity not in displays or (display != displays[identity] and _prefer_artist_display(display, displays[identity])):
            displays[identity] = display
        sort_name = str(row.get("artist_sort_name") or display)
        if identity not in sort_names or (sort_name != sort_names[identity] and _prefer_artist_display(sort_name, sort_names[identity])):
            sort_names[identity] = sort_name
    for row in _paced(candidates, cooperative):
        row["artist_name"] = displays[row["artist_id"]]
        row["artist_sort_name"] = sort_names[row["artist_id"]]
        occurrence_key = (row["artist_id"], row["album_key"])
        existing = occurrences.get(occurrence_key)
        if existing is None or (
            _album_artist_relationship([existing]) == "featured"
            and _album_artist_relationship([row]) == "owned"
        ):
            occurrences[occurrence_key] = row
    positions = {key: (
        artist_collation_key(row["artist_sort_name"]),
        artist_collation_key(row["artist_name"]), str(row["artist_id"]),
        _coerce_int(row.get("album_release_year")) if row.get("album_release_year") else 9999,
        str(row.get("album_title") or "").casefold(), row["album_key"])
        for key, row in _paced(occurrences.items(), cooperative)}
    ordered = [occurrences[key] for key in sorted(positions, key=positions.__getitem__)]
    # Membership and order are the revision authority. Cover/rating changes do not
    # invalidate a continuation; each bounded hydration reads their current value.
    # The digest of one JSON list, [view state, [entries]], made entry by entry so that a background builder can pause.
    text = partial(json.dumps, sort_keys=True, ensure_ascii=False, default=str)
    view = text({key: view_state.get(key) for key in ("gallery_scope", "visible_library_categories")})
    entries = [text(
        [row["artist_id"], row["artist_name"], row["artist_sort_name"], row["album_key"],
         str(row.get("album_release_year") or ""), str(row.get("album_title") or ""),
         _album_artist_relationship([row])])
        for row in _paced(ordered, cooperative)]
    revision = hashlib.sha256(f"[{view}, [{', '.join(entries)}]]".encode()).hexdigest()
    if revision_namespace:
        revision = hashlib.sha256(f"{revision_namespace}:{revision}".encode()).hexdigest()
    sidebar = {}
    for row in ordered:
        identity = row["artist_id"]
        if identity not in sidebar:
            sidebar[identity] = dict(artist=row["artist_name"],
                artist_display=_artist_tree_display_value(row["artist_name"]), count=0)
        sidebar[identity]["count"] += 1
    return {"ordered": ordered, "artist_aliases": dict(aliases), "sidebar": list(sidebar.values()),
            "album_count": len({row["album_key"] for row in ordered}),
            "occurrence_count": len(ordered), "revision": revision}


# A keyed cursor carries its entry's artist id and album key besides the revision.
_ROOT_GALLERY_CURSOR_MAX_LENGTH = 2048


def _root_gallery_page_size(params: Mapping[str, object]) -> int:
    raw_size = str(params.get("gallery_page_size", "50"))
    if not raw_size.isdecimal() or not 1 <= int(raw_size) <= 100:
        raise ValueError("Invalid gallery page size.")
    return int(raw_size)


def _root_gallery_page_bounds(
    params: Mapping[str, object],
    revision: str,
    count: int,
    *,
    anchor_offset: int | None = None,
) -> tuple[int, int]:
    size = _root_gallery_page_size(params)
    if str(params.get("gallery_page_direction") or "") not in {"", "previous"}:
        raise ValueError("Invalid gallery page direction.")
    offset = 0
    cursor = params.get("gallery_cursor")
    if cursor:
        token = _root_gallery_cursor_token(cursor)
        if token[1] != revision:
            raise ValueError("Gallery changed; restart required.")
        offset = token[2]
        if not 0 <= offset <= count:
            raise ValueError("Invalid gallery cursor.")
    elif anchor_offset is not None:
        leading_context = max(1, size // 3)
        offset = max(0, min(anchor_offset - leading_context, max(0, count - size)))
    return size, offset


def _root_gallery_cursor_token(cursor: object) -> list:
    """A cursor's [1, revision, offset] or, from the incremental membership, [1, revision, offset, key]: the key
    of the entry at that offset, (artist id, album key), or (artist id, None) for the artist's first entry.
    A previous page's cursor adds where that page ends, the first entry of the page that named it:
    [1, revision, offset, key or None, end]."""
    try:
        if not isinstance(cursor, str) or len(cursor) > _ROOT_GALLERY_CURSOR_MAX_LENGTH:
            raise ValueError
        token = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        if not isinstance(token, list) or len(token) not in (3, 4, 5) or token[0] != 1 or type(token[2]) is not int:
            raise ValueError
        if len(token) >= 4 and not (
            (token[3] is None and len(token) == 5)
            or (isinstance(token[3], list) and len(token[3]) == 2 and isinstance(token[3][0], str)
                and (token[3][1] is None or isinstance(token[3][1], str)))
        ):
            raise ValueError
        if len(token) == 5 and type(token[4]) is not int:
            raise ValueError
    except (ValueError, TypeError, binascii.Error, UnicodeError) as error:
        raise ValueError("Invalid gallery cursor.") from error
    return token


def _root_gallery_cursor_key(params: Mapping[str, object]) -> tuple[str, str | None] | None:
    """The entry key a cursor carries; None without a cursor or for a cursor without one."""
    cursor = params.get("gallery_cursor")
    token = _root_gallery_cursor_token(cursor) if cursor else []
    return tuple(token[3]) if len(token) >= 4 and token[3] is not None else None


def _root_gallery_previous_end(params: Mapping[str, object], offset: int, count: int) -> int | None:
    """Where a previous page ends: the first entry of the page whose cursor asked for it. None for any other
    page, and for a previous cursor issued before cursors carried it."""
    cursor = params.get("gallery_cursor")
    if params.get("gallery_page_direction") != "previous" or not cursor:
        return None
    token = _root_gallery_cursor_token(cursor)
    if len(token) < 5:
        return None
    if not offset < token[4] <= count:
        raise ValueError("Invalid gallery cursor.")
    return token[4]


def _root_gallery_page_metadata(
    revision: str, count: int, size: int, offset: int, length: int,
    *, next_key: tuple[str, str | None] | None = None,
) -> dict[str, object]:
    end = offset + length
    has_more = end < count
    next_cursor = _root_gallery_cursor(revision, end, next_key) if has_more else None
    return {"next_cursor": next_cursor, "has_more": has_more, "revision": revision, "page_size": size}


def _root_gallery_cursor(
    revision: str, offset: int, key: tuple[str, str | None] | None = None, *, end: int | None = None,
) -> str:
    token = [1, revision, offset]
    if key is not None or end is not None:
        token.append(None if key is None else list(key))
    if end is not None:
        token.append(end)
    return base64.urlsafe_b64encode(json.dumps(token).encode()).decode().rstrip("=")


def _root_gallery_group_page_interval(
    ordered: list[dict[str, object]],
    nominal_offset: int,
    size: int,
    *,
    required_offset: int | None = None,
) -> tuple[int, int]:
    count = len(ordered)
    if not count:
        return 0, 0
    offset = min(max(0, nominal_offset), count - 1)
    artist_id = ordered[offset].get("artist_id")
    while offset > 0 and ordered[offset - 1].get("artist_id") == artist_id:
        offset -= 1
    required_end = (required_offset + 1) if required_offset is not None else 0
    end = min(count, max(offset + size, required_end))
    if end:
        artist_id = ordered[end - 1].get("artist_id")
        while end < count and ordered[end].get("artist_id") == artist_id:
            end += 1
    return offset, end


def _root_gallery_previous_cursor(
    ordered: list[dict[str, object]], revision: str, size: int, offset: int,
) -> str | None:
    if offset <= 0:
        return None
    previous_offset, _ = _root_gallery_group_page_interval(
        ordered, max(0, offset - size), size,
    )
    return _root_gallery_cursor(revision, previous_offset, end=offset) if previous_offset < offset else None


def _root_gallery_anchor_metadata(page, anchor_artist: str, anchor_offset: int | None, *, requested_artist: str = ""):
    if anchor_offset is None:
        return {}
    anchor = next((
        item for item in page
        if str(item.get("artist_name") or "") == anchor_artist
    ), None)
    if anchor is None:
        raise ValueError("Gallery artist anchor is unavailable.")
    anchor_identity = anchor.get("artist_id")
    rendered_group = next((
        item for item in page if item.get("artist_id") == anchor_identity
    ), anchor)
    return {
        "anchor_artist": requested_artist or anchor_artist,
        "anchor_offset": anchor_offset,
        "anchor_group_artist": str(rendered_group.get("artist_name") or anchor_artist),
    }


def _select_root_gallery_snapshot_page(snapshot: Mapping[str, object], params: Mapping[str, object]):
    ordered = snapshot["ordered"]
    anchor_artist = str(params.get("gallery_anchor_artist") or "").strip()
    requested_artist = anchor_artist
    if anchor_artist:
        anchor_artist = _canonical_artist_name(anchor_artist, snapshot.get("artist_aliases") or {})
    anchor_offset = next((
        index for index, item in enumerate(ordered)
        if str(item.get("artist_name") or "") == anchor_artist
    ), None) if anchor_artist and not params.get("gallery_cursor") else None
    if anchor_artist and not params.get("gallery_cursor") and anchor_offset is None:
        raise ValueError("Gallery artist anchor is unavailable.")
    size, nominal_offset = _root_gallery_page_bounds(
        params,
        snapshot["revision"],
        len(ordered),
        anchor_offset=anchor_offset,
    )
    group_bounded = bool(anchor_artist or params.get("gallery_page_direction") == "previous")
    previous_end = _root_gallery_previous_end(params, nominal_offset, len(ordered))
    if previous_end is not None:
        # A previous page ends where the page that issued its cursor starts, an artist's first entry, and
        # starts at the artist holding the entry one page length above it; any other cursor is refused.
        if _root_gallery_group_page_interval(ordered, max(0, previous_end - size), size)[0] != nominal_offset or (
                previous_end < len(ordered)
                and ordered[previous_end - 1].get("artist_id") == ordered[previous_end].get("artist_id")):
            raise ValueError("Invalid gallery cursor.")
        offset, end = nominal_offset, previous_end
    elif group_bounded:
        offset, end = _root_gallery_group_page_interval(
            ordered,
            nominal_offset,
            size,
            required_offset=anchor_offset,
        )
    else:
        offset = nominal_offset
        end = min(len(ordered), offset + size)
    page = ordered[offset:end]
    metadata = _root_gallery_page_metadata(
        snapshot["revision"], len(ordered), size, offset, len(page))
    if group_bounded:
        previous_cursor = _root_gallery_previous_cursor(
            ordered, snapshot["revision"], size, offset,
        )
        metadata.update({"previous_cursor": previous_cursor, "has_previous": previous_cursor is not None})
    metadata.update(_root_gallery_anchor_metadata(page, anchor_artist, anchor_offset, requested_artist=requested_artist))
    return page, snapshot["sidebar"], snapshot["album_count"], metadata


def _coerce_int(value: object) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _coerce_duration_seconds(value: object) -> int:
    try:
        return max(0, int(float(value or 0)))
    except (TypeError, ValueError):
        return 0


def _row_json_mapping(value: object) -> Mapping[str, object]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            return {}
    return value if isinstance(value, Mapping) else {}


def _row_string_list(value: object) -> list[str]:
    if isinstance(value, str):
        values = [value]
    elif isinstance(value, (list, tuple, set)):
        values = list(value)
    else:
        values = []
    return [str(item or "").strip() for item in values if str(item or "").strip()]


def _normalized_track_paths(track_paths: set[str]) -> set[str]:
    return {str(path or "").strip() for path in track_paths if str(path or "").strip()}


def _album_payload_track_paths(album: Mapping[str, object]) -> set[str]:
    return {
        str(track.get("path") or "").strip()
        for track in list(album.get("tracks") or [])
        if isinstance(track, Mapping) and str(track.get("path") or "").strip()
    }


def _separate_release_album_key(base_key: str, year: object) -> str:
    year_text = str(year or "").strip().lower()
    return f"{base_key}::year::{year_text}" if year_text else base_key


def _album_separate_release_key(album_artist: str, album_name: str, edition: object | None = None) -> str:
    parts = [album_artist.strip().lower(), album_name.strip().lower()]
    edition_text = str(edition or "").strip()
    if edition_text:
        parts.append(edition_text.lower())
    return "::".join(parts)


def _row_album_identity(
    row_payload: Mapping[str, object],
    artist_display: str,
    *,
    metadata: Mapping[str, object] | None = None,
    separate_release_keys: set[str] | None = None,
    base_key: str | None = None,
) -> tuple[object, str, object]:
    persisted_album_key = str(row_payload.get("album_key") or "").strip()
    if _is_problematic_loose_tracks_key(persisted_album_key):
        return persisted_album_key, persisted_album_key, None
    resolved_metadata = (
        metadata
        if metadata is not None
        else _problematic_album_metadata_from_row(row_payload)
    )
    album_name = str(row_payload.get("album_title") or "").strip()
    album_artist = str(resolved_metadata.get("album_artist") or artist_display).strip()
    edition = resolved_metadata.get("edition", row_payload.get("album_edition"))
    resolved_base_key = base_key or _album_separate_release_key(
        album_artist,
        album_name,
        edition,
    )
    resolved_separate_release_keys = (
        separate_release_keys
        if separate_release_keys is not None
        else set(_row_string_list(row_payload.get("separate_release_keys")))
    )
    file_entry = _row_json_mapping(row_payload.get("file_entry"))
    split_year = file_entry.get(
        "year",
        row_payload.get("file_year", row_payload.get("album_release_year")),
    )
    if resolved_base_key in resolved_separate_release_keys and str(split_year or "").strip():
        split_key = _separate_release_album_key(resolved_base_key, split_year)
        return split_key, split_key, split_year

    album_id = row_payload.get("album_id")
    album_key = str(row_payload.get("album_key") or "").strip()
    album_identity = album_id if album_id is not None else album_key
    return album_identity, album_key, row_payload.get("album_release_year")


def _problematic_album_key_candidates(album_key: str) -> list[str]:
    raw_key = str(album_key or "")
    candidates = [raw_key]
    try:
        repaired_key = raw_key.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        repaired_key = ""
    if repaired_key and repaired_key not in candidates:
        candidates.append(repaired_key)
    return candidates


def _effective_row_exception_type(row_payload: Mapping[str, object]) -> str:
    file_entry = _row_json_mapping(row_payload.get("file_entry"))
    if row_payload.get("exception_override_present") is True:
        effective_exception_value = row_payload.get("exception_type")
    elif row_payload.get("exception_override_present") is False:
        effective_exception_value = file_entry.get("exception_type")
    else:
        effective_exception_value = _first_inventory_value(
            row_payload.get("exception_type"),
            file_entry.get("exception_type"),
        )
    return normalize_exception_value(effective_exception_value)


_OUTSIDE_COPY_REASON = "Duplicate track outside album folder"
# One file under two paths (design 2026-12-08, section 6): indexed twice before the scan prevented it (both rows
# stay), or another path the scan withheld.
FILE_IDENTITY_ALIAS_REASON = "Same file found under another path"

# The copies of one album's tracks: files the scan classified as a duplicate outside their album folder, found
# through the album's own duplicate identities (0093 index), and the live files of the albums linked to it as
# incomplete copies of it (copy_folder_links), whatever their label: a copy under another title, a loose track
# among them (0415's owner index). Never by reading the library.
_OUTSIDE_COPIES_SQL = """
    with own as materialized (
      select distinct library.duplicate_identity_text(files.scan_file_album_artist) as artist_identity,
        library.duplicate_identity_text(files.scan_file_album) as album_identity,
        library.duplicate_identity_year(files.scan_file_year) as album_year
      from library.local_track_files files
      where files.private_path = any(%(paths)s::text[]) and files.scan_cache_stale is false
    )
    select copies.private_path,
      copies.metadata #>> '{scan_cache,file_entry,title}' as title,
      coalesce(nullif(copies.metadata #>> '{scan_cache,file_entry,artist}', ''),
               copies.metadata #>> '{scan_cache,file_entry,album_artist}') as artist,
      tracks.duration_seconds
    from own
    cross join lateral (
      select files.private_path, files.metadata, files.track_id
      from library.local_track_files files
      where library.duplicate_identity_text(files.scan_file_album_artist) = own.artist_identity
        and library.duplicate_identity_text(files.scan_file_album) = own.album_identity
        and library.duplicate_identity_year(files.scan_file_year) = own.album_year
        and files.scan_cache_stale is false
        and files.scan_file_entry_is_object is true  -- the 0093 index's predicate, so the planner uses it
        and files.metadata #>> '{scan_cache,file_entry,local_album_membership_problem}' = %(reason)s
        and files.private_path <> all(%(paths)s::text[])
      offset 0
    ) copies
    join library.local_tracks tracks on tracks.id = copies.track_id
    where own.artist_identity <> '' and own.album_identity <> ''
    union all
    select copies.private_path,
      copies.metadata #>> '{scan_cache,file_entry,title}' as title,
      coalesce(nullif(copies.metadata #>> '{scan_cache,file_entry,artist}', ''),
               copies.metadata #>> '{scan_cache,file_entry,album_artist}') as artist,
      tracks.duration_seconds
    from (
      select linked.id from library.local_albums linked
      where linked.library_id = %(library_id)s::bigint
        and linked.metadata #>> '{incomplete_copy_of,album_id}' = %(album_id)s::bigint::text
      offset 0
    ) linked
    join library.local_tracks tracks on tracks.album_id = linked.id
    join library.local_track_files copies on copies.track_id = tracks.id and copies.scan_cache_stale is false
"""


# Album Details decides its album's folders by the strict multi-album rule over the files the membership CTEs
# already scoped to them (local_membership_candidate_file_ids: the album's files and its folders' files).
_ALBUM_DETAIL_STRICT_FOLDERS_SQL = strict_multi_album_folders_sql(
    f"""select tracks.library_id, files.library_root_id,
         {physical_album_folder_sql("files.private_path")} as physical_parent, files.id as file_id, tracks.album_id,
         coalesce(nullif(tracks.disc_number, 0), 1) as disc_number,
         case when tracks.track_number > 0 then tracks.track_number end as track_number,
         membership.problem as membership_problem
       from local_membership_candidate_file_ids candidates
       join library.local_track_files files on files.id = candidates.file_id and files.scan_cache_stale is false
       join library.local_tracks tracks on tracks.id = files.track_id
       left join local_album_membership membership on membership.file_id = files.id""",
    physical_album_folder_sql,
)


def _annotate_album_tracks_with_outside_copies(connection: Any, album: dict[str, object], *, library_id: object,
                                               album_id: object) -> None:
    """Owner (2026-11-24): an album track with a copy outside the album folder shows the Problematic Files
    icon, and it leads to the copy's entry. Matched by the membership rule's own track signature."""
    from music_app.services.album_local_membership import _duration, _text

    tracks = [track for track in album.get("tracks") or [] if isinstance(track, dict) and track.get("path")]
    if not tracks:
        return
    copies: dict[tuple[str, str, int], str] = {}
    for row in connection.execute(_OUTSIDE_COPIES_SQL, {
        "paths": [str(track["path"]) for track in tracks], "reason": _OUTSIDE_COPY_REASON,
        "library_id": library_id, "album_id": album_id,
    }).fetchall():
        payload = _row_mapping(row)
        signature = (_text(payload.get("title")), _text(payload.get("artist")), _duration(payload.get("duration_seconds")))
        path = str(payload.get("private_path") or "")
        if path and (signature not in copies or path < copies[signature]):
            copies[signature] = path
    for track in tracks:
        if track.get("is_problematic"):
            continue
        copy = copies.get((_text(track.get("title")), _text(track.get("artist") or track.get("album_artist")),
                           _duration(track.get("duration_seconds"))))
        if copy:
            track.update(is_problematic=True, problem_reasons=[_OUTSIDE_COPY_REASON], problem_track_path=copy)


def _annotate_album_payload_problematic_tracks(
    albums: list[dict[str, object]],
    rows: list[object],
    *,
    duplicate_results: Mapping[str, Mapping[str, object]] | None = None,
) -> None:
    """``duplicate_results`` (the rows' stored results) replaces computing their copies from ``rows``."""
    non_album_track_paths = {
        str(row_payload.get("file_private_path") or "").strip()
        for row in rows
        if (row_payload := _row_mapping(row))
        and bool(_effective_row_exception_type(row_payload))
        and str(row_payload.get("file_private_path") or "").strip()
    }
    # Album Details shows these reasons on the track's Problematic Files icon,
    # so hovering it never needs a Problematic Files request.
    problem_reasons_by_path: dict[str, list[str]] = {}
    for problematic_album in _problematic_album_projection_payloads(rows, duplicate_results=duplicate_results):
        for problem_row in _problematic_track_problem_rows(problematic_album):
            path = str(problem_row.get("path") or "").strip()
            if path and path not in non_album_track_paths:
                reasons = problem_reasons_by_path.setdefault(path, [])
                reasons.extend(
                    str(reason) for reason in problem_row.get("reasons") or []
                    if str(reason) not in reasons
                )
    for album in albums:
        for track in album.get("tracks") or []:
            if isinstance(track, dict):
                reasons = problem_reasons_by_path.get(str(track.get("path") or "").strip())
                track["is_problematic"] = reasons is not None
                if reasons:
                    track["problem_reasons"] = list(reasons)


def _stray_duplicate_owner_id(payload: Mapping[str, object]) -> int:
    """The album whose identity this row's tracks take while its album is that one's stray copy, or an incomplete
    copy of it (copy_folder_links: linked, never folded)."""
    metadata = _row_json_mapping(payload.get("album_metadata"))
    for link in ("stray_duplicate_of", "incomplete_copy_of"):
        if owner_id := _coerce_int(
                (_row_json_mapping(payload.get(link)) or _row_json_mapping(metadata.get(link))).get("album_id")):
            return owner_id
    return 0


def _is_incomplete_copy(payload: Mapping[str, object]) -> bool:
    """Whether this row's album is linked as an incomplete copy of a fuller album (copy_folder_links)."""
    return bool(_row_json_mapping(payload.get("incomplete_copy_of"))
                or _row_json_mapping(_row_json_mapping(payload.get("album_metadata")).get("incomplete_copy_of")))


def _linked_duplicate_album_ids(
    rows: Iterable[object],
    duplicates: Mapping[str, Mapping[str, object]],
) -> dict[str, list[int]]:
    """Per album key, the other albums its result was computed from: those holding its source
    tracks and those tied to it by a stray-copy link, in either direction."""
    album_id_by_key: dict[str, int] = {}
    album_id_by_path: dict[str, int] = {}
    stray_links: dict[int, set[int]] = {}
    for payload in map(_row_mapping, rows):
        album_id = _coerce_int(payload.get("album_id"))
        album_id_by_key[str(payload.get("album_key") or "")] = album_id
        album_id_by_path[str(payload.get("file_private_path") or "").strip()] = album_id
        if owner_id := _stray_duplicate_owner_id(payload):
            stray_links.setdefault(album_id, set()).add(owner_id)
            stray_links.setdefault(owner_id, set()).add(album_id)
    linked: dict[str, list[int]] = {}
    for key, result in duplicates.items():
        album_id = album_id_by_key.get(key, 0)
        related = set(stray_links.get(album_id, ()))
        for source in result.get("duplicate_sources") or []:
            related.update(album_id_by_path.get(str(track.get("path") or ""), 0) for track in source["tracks"])
        linked[key] = sorted(related - {0, album_id})
    return linked


def _duplicate_result_changes_a_card(result: Mapping[str, object]) -> bool:
    """An album without duplicates and with one year shows its own tracks and provenance; any
    other result changes its card (a year-split card takes its year's provenance)."""
    return bool(
        result.get("has_duplicate_files")
        or result.get("duplicate_sources")
        or len(result.get("_root_provenance_by_year") or {}) > 1
    )


def encode_duplicate_result(result: Mapping[str, object]) -> str:
    """The stored form of one album's duplicate result (library.album_duplicate_results)."""
    return json.dumps({
        "has_duplicate_files": bool(result.get("has_duplicate_files")),
        "duplicate_sources": list(result.get("duplicate_sources") or []),
        "root_provenance_by_year": [
            [year, provenance] for year, provenance in (result.get("_root_provenance_by_year") or {}).items()
        ],
        **({"root_provenance": result["root_provenance"]} if "root_provenance" in result else {}),
    }, default=str)


def _decode_duplicate_result(value: object) -> dict[str, object]:
    stored = _row_json_mapping(value)
    return {
        "has_duplicate_files": bool(stored.get("has_duplicate_files")),
        "duplicate_sources": list(stored.get("duplicate_sources") or []),
        "_root_provenance_by_year": {
            _coerce_int(year): provenance for year, provenance in stored.get("root_provenance_by_year") or []
        },
        **({"root_provenance": stored["root_provenance"]} if "root_provenance" in stored else {}),
    }


def _duplicate_sources_for_projected_album(album: Mapping[str, object], result: Mapping[str, object]) -> list[dict[str, object]]:
    sources = result.get("duplicate_sources", [])
    if album.get("_persisted_album_key") and album.get("key") != album["_persisted_album_key"]:
        sources = [source for source in sources if all(_coerce_int(track.get("year")) == _coerce_int(album.get("year")) for track in source["tracks"])]
    return sources


def _duplicate_provenance_for_projected_album(album: Mapping[str, object], result: Mapping[str, object]) -> object:
    if album.get("_persisted_album_key") and album.get("key") != album["_persisted_album_key"]:
        return result.get("_root_provenance_by_year", {}).get(_coerce_int(album.get("year")), album.get("root_provenance"))
    return result.get("root_provenance", album.get("root_provenance"))


def _duplicate_inventory_fingerprint(connection: Any) -> dict[str, object]:
    # Transaction-start timestamps can commit out of order. Compare every root
    # and override row version so an unchanged maximum cannot hide a late edit.
    row = connection.execute("""
        select libraries.id as library_id,
          libraries.metadata ->> 'inventory_mutation_revision' as inventory_revision,
          jsonb_agg(jsonb_build_array(roots.id, roots.xmin::text, roots.updated_at) order by roots.id)
            filter (where roots.id is not null) as root_versions,
          count(roots.id) as root_count,
          (select jsonb_agg(jsonb_build_array(overrides.id, overrides.xmin::text, overrides.updated_at) order by overrides.id)
           from library.exception_overrides overrides where overrides.library_id = libraries.id) as override_versions,
          (select count(*) from library.exception_overrides where library_id = libraries.id) as override_count,
          transaction_timestamp() as observed_at
        from app.bootstrap_owners owners
        join library.libraries libraries on libraries.owner_account_id = owners.account_id
          and libraries.name = 'Local Library' and libraries.library_kind = 'local'
        left join library.library_roots roots on roots.library_id = libraries.id
        where owners.owner_key = 'local-bootstrap-owner'
        group by libraries.id
    """, {}).fetchone()
    payload = _row_mapping(row)
    if not payload.get("library_id") or not payload.get("observed_at"):
        return {}
    return {"fingerprint": tuple(payload.get(key) for key in (
        "library_id", "inventory_revision", "root_versions", "root_count", "override_versions", "override_count",
    )), "observed_at": payload["observed_at"]}


def _load_duplicate_candidate_album_ids(
    connection: Any,
    album_keys: list[str],
    *,
    repository: PostgresLibraryBrowseRepository,
) -> list[int]:
    # Compare only compact tag identities before loading full file metadata. The
    # keyed read returns a superset of Python's NFC/casefold rule on every server
    # (see its PostgreSQL 17 arm); callers verify each candidate exactly.
    if not album_keys:
        return []
    _require_duplicate_identity_helpers(connection, repository._database_url)
    return _load_duplicate_candidate_album_ids_for_keys(connection, album_keys)


def _albums_with_stored_duplicate_results(
    connection: Any, album_keys: list[str],
) -> tuple[list[int], dict[str, dict[str, object]]]:
    """The albums stored under ``album_keys`` and their stored duplicate results (migration 0268), in one keyed
    read. The save, watcher and scan paths keep those results current album by album through the change journal,
    cross-artist and Artist Family copies included, so a Problematic Files detail lists its copies from them
    instead of running the candidate, family and linking checks on open. An album without a stored result has
    no copy that changes its card."""
    if not album_keys:
        return [], {}
    rows = connection.execute(
        f"""select albums.id as album_id, albums.album_key, results.result
            from library.local_albums albums
            left join library.album_duplicate_results results
              on results.library_id = albums.library_id and results.album_id = albums.id
            where albums.library_id = ({_LOCAL_LIBRARY_ID_SQL}) and albums.album_key = any(%(album_keys)s::text[])""",
        {"album_keys": sorted(set(album_keys))},
    ).fetchall()
    album_ids: list[int] = []
    results: dict[str, dict[str, object]] = {}
    for row in rows:
        payload = _row_mapping(row)
        album_ids.append(int(payload["album_id"]))
        if payload.get("result") is not None:
            results[str(payload["album_key"])] = _decode_duplicate_result(payload["result"])
    return sorted(album_ids), results


def _stored_duplicate_result_for_projection(result: Mapping[str, object]) -> dict[str, object]:
    """A stored duplicate result as the detail projection reads a computed one: each listed copy's years tell
    a year-split album whether a copy of its own year exists (the computed result's source groups)."""
    return {**result, "_duplicate_source_years": [
        {_coerce_int(track.get("year")) for track in source.get("tracks") or () if isinstance(track, Mapping)}
        for source in result.get("duplicate_sources") or () if isinstance(source, Mapping)
    ]}


def _artist_family_for_rows(connection: Any, rows: Iterable[object]) -> AlbumArtistFamily:
    """The stored Artist Family among the albums of duplicate source rows: one keyed read, and none unless two
    albums share a title under different album artists, the only copies a family link can join."""
    from music_app.services.library import _duplicate_identity_text

    albums_by_title: dict[str, dict[int, set[str]]] = {}
    for row in rows:
        payload = _row_mapping(row)
        if not (album_id := _coerce_int(payload.get("album_id"))):
            continue
        file_entry = _row_json_mapping(payload.get("file_entry"))
        artists = {_duplicate_identity_text(value) for value in (file_entry.get("album_artist"), payload.get("artist_name"))}
        for title in (file_entry.get("album"), payload.get("album_title")):
            albums_by_title.setdefault(_duplicate_identity_text(title), {}).setdefault(album_id, set()).update(artists)
    related_candidates = {
        album_id
        for title, albums in albums_by_title.items()
        if title and len(albums) > 1 and len(set().union(*albums.values()) - {""}) > 1
        for album_id in albums
    }
    return load_album_artist_family(connection, related_candidates)


def _duplicate_identities_by_album_key(rows: Iterable[object]) -> dict[str, list[list[object]]]:
    """Each album's duplicate identities, from the source rows a duplicate lookup loaded."""
    from music_app.services.library import _duplicate_album_identity_values

    identities: dict[str, set[tuple[str, str, int]]] = {}
    for row in rows:
        payload = _row_mapping(row)
        key = str(payload.get("album_key") or "")
        if not key:
            continue
        file_entry = _row_json_mapping(payload.get("file_entry"))
        # The tag fields the duplicate identity index reads (scan_file_album_artist, ...).
        identity = _duplicate_album_identity_values(
            file_entry.get("album_artist"), file_entry.get("album"), file_entry.get("year"),
        )
        bucket = identities.setdefault(key, set())
        if identity:
            bucket.add(identity)
    return {key: sorted([list(identity) for identity in values]) for key, values in identities.items()}


def _duplicate_identity_helpers_available(connection: Any) -> bool:
    row = _row_mapping(connection.execute("""
        select (
          to_regprocedure('library.duplicate_identity_text(text)') is not null
          and to_regprocedure('library.duplicate_identity_year(text)') is not null
        ) as available
    """).fetchone())
    return bool(row and row.get("available") is True)


# Databases whose duplicate identity helpers this process has seen: checked once per database, not per read.
_DUPLICATE_IDENTITY_HELPERS_READY: set[str] = set()


def _require_duplicate_identity_helpers(connection: Any, database_url: str) -> None:
    """Fails loudly, once per process and database, when the keyed duplicate read cannot run."""
    if database_url in _DUPLICATE_IDENTITY_HELPERS_READY:
        return
    if not _duplicate_identity_helpers_available(connection):
        raise RuntimeError(
            "Album Haven cannot read duplicate albums: library.duplicate_identity_text and "
            f"library.duplicate_identity_year are missing. Apply migrations {problematic_index.DUPLICATE_IDENTITY_MIGRATIONS}."
        )
    _DUPLICATE_IDENTITY_HELPERS_READY.add(database_url)


def _load_duplicate_candidate_album_ids_for_keys(
    connection: Any,
    album_keys: list[str],
) -> list[int]:
    # A few keyed lookups. The PostgreSQL 17 arm's table scan, left behind a one-time filter on 18, planned as a
    # parallel Gather whose workers cost 100-900 ms per Problematic Files detail on Windows; the server version
    # the connection already knows decides the arm when the statement is written, so 18 plans no Gather.
    server_version = getattr(getattr(connection, "info", None), "server_version", None)
    rows = connection.execute(
        _duplicate_candidate_album_ids_for_keys_sql(
            pg17=server_version < 180000 if isinstance(server_version, int) and server_version > 0 else None,
        ),
        {"album_keys": album_keys},
    ).fetchall()
    return sorted({
        album_id
        for row in rows
        if (album_id := _coerce_int(_row_mapping(row).get("album_id"))) > 0
    })


# The characters Python's casefold() and lower() fold differently, plus capital sigma (lower() makes it
# final ς at a word's end, casefold() always σ), as a regex class. Text without them folds alike; the
# PostgreSQL 17 duplicate arm reads only text holding one. A test keeps it equal to Python's own tables.
_CASEFOLD_SENSITIVE_CLASS = "[" + (
    "\u00b5\u00df\u0149\u017f\u01f0\u0345\u0390\u03a3\u03b0\u03c2\u03d0-\u03d1\u03d5-\u03d6"
    "\u03f0-\u03f1\u03f5\u0587\u13a0-\u13f5\u13f8-\u13fd\u1c80-\u1c88\u1e96-\u1e9b\u1e9e\u1f50\u1f52"
    "\u1f54\u1f56\u1f80-\u1faf\u1fb2-\u1fb4\u1fb6-\u1fb7\u1fbc\u1fbe\u1fc2-\u1fc4\u1fc6-\u1fc7\u1fcc"
    "\u1fd2-\u1fd3\u1fd6-\u1fd7\u1fe2-\u1fe4\u1fe6-\u1fe7\u1ff2-\u1ff4\u1ff6-\u1ff7\u1ffc"
    "\uab70-\uabbf\ufb00-\ufb06\ufb13-\ufb17"
) + "]"


def _duplicate_candidate_album_ids_for_keys_sql(*, pg17: bool | None = None) -> str:
    """``pg17`` writes the server's major version into the PostgreSQL 17 arm's filter; None asks the server."""
    casefold_sensitive = _CASEFOLD_SENSITIVE_CLASS
    is_pg17 = "current_setting('server_version_num')::integer < 180000" if pg17 is None else str(pg17).lower()
    physical_container = _physical_album_container_sql("files.private_path")
    return f"""
        with target_library as materialized (
          select libraries.id as library_id
          from app.bootstrap_owners owners
          join library.libraries libraries
            on libraries.owner_account_id = owners.account_id
           and libraries.name = 'Local Library'
           and libraries.library_kind = 'local'
          where owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ), requested_albums as materialized (
          select albums.library_id, albums.id as album_id, albums.metadata,
            albums.artist_id, albums.title, albums.release_year
          from target_library
          join library.local_albums albums
            on albums.library_id = target_library.library_id
          where albums.album_key = any(%(album_keys)s::text[])
        ), requested_identities as materialized (
          select
            requested_albums.library_id,
            library.duplicate_identity_text(files.scan_file_album_artist)
              as album_artist_identity,
            library.duplicate_identity_text(files.scan_file_album)
              as album_identity,
            library.duplicate_identity_year(files.scan_file_year)
              as album_year,
            -- PostgreSQL 17 arm only: whether this identity's text holds a
            -- character casefold() and lower() treat differently.
            bool_or(
              {is_pg17}
              and (files.scan_file_album_artist ~ '{casefold_sensitive}'
                   or files.scan_file_album ~ '{casefold_sensitive}')
            ) as pg17_casefold_sensitive
          from requested_albums
          join library.local_tracks tracks
            on tracks.library_id = requested_albums.library_id
           and tracks.album_id = requested_albums.album_id
          join library.local_track_files files
            on files.track_id = tracks.id
          where files.scan_cache_stale is false
            and files.scan_file_entry_is_object is true
            and library.duplicate_identity_text(files.scan_file_album_artist) <> ''
            and library.duplicate_identity_text(files.scan_file_album) <> ''
            and library.duplicate_identity_year(files.scan_file_year)
              between 1000 and 9999
          group by 1, 2, 3, 4
        ), cross_artist_files as materialized (
          -- Owner, 2026-12-06: one release under two album artists, where one's album artist is the
          -- other's track artist, may be one album copied twice. Both directions are keyed lookups:
          -- the 0093 index by the requested track artists as album artist, 0355's by the requested
          -- album artist as track artist. Python's exact track-list check decides each candidate.
          select requested.library_id, files.track_id
          from (
            select distinct requested_albums.library_id,
              library.duplicate_identity_text(files.scan_file_artist) as track_artist_identity,
              library.duplicate_identity_text(files.scan_file_album_artist) as album_artist_identity,
              library.duplicate_identity_text(files.scan_file_album) as album_identity,
              library.duplicate_identity_year(files.scan_file_year) as album_year
            from requested_albums
            join library.local_tracks tracks
              on tracks.library_id = requested_albums.library_id
             and tracks.album_id = requested_albums.album_id
            join library.local_track_files files on files.track_id = tracks.id
            where files.scan_cache_stale is false
              and files.scan_file_entry_is_object is true
          ) requested
          cross join lateral (
            select files.track_id
            from library.local_track_files files
            where library.duplicate_identity_text(files.scan_file_album_artist) = requested.track_artist_identity
              and library.duplicate_identity_text(files.scan_file_album) = requested.album_identity
              and library.duplicate_identity_year(files.scan_file_year) = requested.album_year
              and files.scan_cache_stale is false
              and files.scan_file_entry_is_object is true
              and requested.track_artist_identity <> requested.album_artist_identity
            union all
            select files.track_id
            from library.local_track_files files
            where library.duplicate_identity_text(files.scan_file_artist) = requested.album_artist_identity
              and library.duplicate_identity_text(files.scan_file_album) = requested.album_identity
              and library.duplicate_identity_year(files.scan_file_year) = requested.album_year
              and files.scan_cache_stale is false
              and files.scan_file_entry_is_object is true
              and library.duplicate_identity_text(files.scan_file_album_artist) <> requested.album_artist_identity
          ) files
          where requested.track_artist_identity <> '' and requested.album_artist_identity <> ''
            and requested.album_identity <> '' and requested.album_year between 1000 and 9999
        ), pg17_casefold_files as materialized (
          -- PostgreSQL 17 only (one-time filter on 18): the casefold-sensitive
          -- files, found by a regex over their text before any per-row year
          -- function runs, read once per statement.
          select
            files.track_id,
            files.library_root_id,
            {physical_container} as folder,
            library.duplicate_identity_year(files.scan_file_year) as album_year
          from library.local_track_files files
          where {is_pg17}
            and files.scan_cache_stale is false
            and files.scan_file_entry_is_object is true
            and (files.scan_file_album ~ '{casefold_sensitive}'
                 or files.scan_file_album_artist ~ '{casefold_sensitive}')
        ), identity_files as (
          select
            requested_identities.library_id,
            requested_identities.album_artist_identity,
            requested_identities.album_identity,
            requested_identities.album_year,
            files.track_id,
            files.library_root_id,
            {physical_container} as folder,
            false as pg17_superset
          from requested_identities
          join library.local_track_files files
            on library.duplicate_identity_text(files.scan_file_album_artist)
                 = requested_identities.album_artist_identity
           and library.duplicate_identity_text(files.scan_file_album)
                 = requested_identities.album_identity
           and library.duplicate_identity_year(files.scan_file_year)
                 = requested_identities.album_year
           and files.scan_cache_stale is false
           and files.scan_file_entry_is_object is true
          union all
          -- CI-only path for PostgreSQL 17; delete this arm when CI runs
          -- PostgreSQL 18 (P9-CI-024), with the next one, pg17_casefold_files
          -- and pg17_casefold_sensitive. Below 18
          -- duplicate_identity_text folds with lower(), not casefold(), so
          -- identities holding a character the two treat differently (ß/ss,
          -- final ς/σ, ligatures: the class below) can differ from Python's
          -- rule; any other text folds alike. Within the requested year, every
          -- file is a candidate when the requested identity holds such a
          -- character, else every file whose album or album-artist text does.
          -- A superset: callers accept no candidate without Python's exact
          -- identity check. pg17_superset counts these rows apart.
          select
            requested_identities.library_id,
            requested_identities.album_artist_identity,
            requested_identities.album_identity,
            requested_identities.album_year,
            files.track_id,
            files.library_root_id,
            {physical_container} as folder,
            true as pg17_superset
          from requested_identities
          cross join lateral (
            -- Only for a casefold-sensitive requested identity (a one-time
            -- filter: no scan otherwise).
            select files.track_id, files.library_root_id, files.private_path
            from library.local_track_files files
            where requested_identities.pg17_casefold_sensitive
              and library.duplicate_identity_year(files.scan_file_year)
                    = requested_identities.album_year
              and files.scan_cache_stale is false
              and files.scan_file_entry_is_object is true
            offset 0
          ) files
          union all
          select
            requested_identities.library_id,
            requested_identities.album_artist_identity,
            requested_identities.album_identity,
            requested_identities.album_year,
            files.track_id,
            files.library_root_id,
            files.folder,
            true as pg17_superset
          from requested_identities
          join pg17_casefold_files files
            on files.album_year = requested_identities.album_year
        ), candidate_containers as materialized (
          select distinct
            identity_files.album_artist_identity,
            identity_files.album_identity,
            identity_files.album_year,
            tracks.album_id,
            identity_files.library_root_id,
            identity_files.folder,
            identity_files.pg17_superset
          from identity_files
          join library.local_tracks tracks
            on tracks.id = identity_files.track_id
           and tracks.library_id = identity_files.library_id
          join library.library_roots roots
            on roots.id = identity_files.library_root_id
           and roots.library_id = identity_files.library_id
           and roots.is_active is true
        ), duplicate_identities as (
          select album_artist_identity, album_identity, album_year
          from candidate_containers
          group by album_artist_identity, album_identity, album_year
          having count(distinct (library_root_id, folder)) > 1
        ), candidate_album_ids as (
          select requested_albums.album_id, false as pg17_superset
          from requested_albums
          union
          select distinct candidate_containers.album_id, candidate_containers.pg17_superset
          from candidate_containers
          join duplicate_identities using (
            album_artist_identity, album_identity, album_year
          )
          union
          select tracks.album_id, false
          from cross_artist_files
          join library.local_tracks tracks
            on tracks.id = cross_artist_files.track_id
           and tracks.library_id = cross_artist_files.library_id
          where tracks.album_id is not null
          union
          -- Owner, 2026-12-07: the same release under a related album artist (the stored Artist Family).
          select related_albums.id, false
          from requested_albums requested
          {family_related_albums_sql("requested")}
          union
          -- Stray-copy and incomplete-copy links in both directions, each a keyed lookup (primary key; 0269's and
          -- 0415's owner indexes).
          select linked.id, false
          from requested_albums
          cross join (values ('stray_duplicate_of'), ('incomplete_copy_of')) links(name)
          join lateral (
            select linked.id from library.local_albums linked
            where linked.library_id = requested_albums.library_id
              and linked.id = case
                when requested_albums.metadata #>> array[links.name, 'album_id'] ~ '^[0-9]{{1,18}}$'
                then (requested_albums.metadata #>> array[links.name, 'album_id'])::bigint end
            offset 0
          ) linked on true
          where requested_albums.metadata #>> array[links.name, 'album_id'] is not null
          union
          select copied.id, false
          from requested_albums
          join lateral (
            select copied.id from library.local_albums copied
            where copied.library_id = requested_albums.library_id
              and (copied.metadata #>> '{{stray_duplicate_of,album_id}}' = requested_albums.album_id::text
                   or copied.metadata #>> '{{incomplete_copy_of,album_id}}' = requested_albums.album_id::text)
            offset 0
          ) copied on true
        )
        select album_id, bool_and(pg17_superset) as pg17_superset
        from candidate_album_ids
        group by album_id
        order by album_id;
    """

def _cache_compact_inventory_payload(
    connection: Any, repository: PostgresLibraryBrowseRepository, kind: str,
    fingerprint: dict[str, object], payload: dict[str, object], generation: int,
) -> None:
    # READ COMMITTED callers can observe publication during the load; older
    # repeatable-read callers can finish after a newer snapshot has cached.
    cache_key = repository._utility_projection_cache_key(kind)
    if cache_key and _duplicate_inventory_fingerprint(connection) == fingerprint:
        with _UTILITY_PROJECTION_CACHE_LOCK:
            current = _UTILITY_PROJECTION_CACHE.get(cache_key)
            if (
                _UTILITY_PROJECTION_GENERATIONS.get(cache_key, 0) == generation
                and (not current or current["observed_at"] <= fingerprint["observed_at"])
            ):
                _UTILITY_PROJECTION_CACHE[cache_key] = {**fingerprint, **payload}


def _held_without_artist(entry: Mapping[str, object], problem: object, album_artist: object) -> bool:
    """Whether a song without an artist tag is on its album all the same: the scan put it there with its folder's songs
    (``folder_album_identities``), so it carries no membership label, and that album has an artist."""
    return bool(artist_tag_missing(entry.get("album_artist")) and not artist_tag_missing(album_artist)
                and not current_membership_label(problem) and missing_album_identity_tags(entry) == "Missing artist")


def _duplicate_sources_from_rows(
    rows: list[object],
    *,
    file_entries_by_path: Mapping[str, dict[str, object]] | None = None,
    defer_source_payloads: bool = False,
    artist_family: AlbumArtistFamily | None = None,
) -> dict[str, dict[str, object]]:
    """Use the domain's physical-container identity for every read projection. ``artist_family``: the
    stored Artist Family of the rows' albums (``_artist_family_for_rows``), whose related album artists'
    copies join; none relates no artists."""
    from music_app.models.library import Album, Track
    from music_app.services.library import _duplicate_identity_text, _link_duplicate_album_sources
    from music_app.services.album_local_membership import rejected_local_album_paths

    album_artist_identities: dict[int, set[str]] = {}
    albums = {}
    linked_copy_keys: set[str] = set()
    seen_paths = set()
    rows_by_path = {}
    entries_by_path = {}
    cover_paths = {}
    file_entries_by_path = file_entries_by_path or {}
    # SQL row order is unspecified; provenance preserves first encounter order.
    # Use physical-path identity for stable results across equivalent projections.
    payloads = sorted((_row_mapping(row) for row in rows), key=lambda payload: (
        str(payload.get("file_private_path") or "").casefold(),
        str(payload.get("file_private_path") or ""),
        str(payload.get("album_key") or ""),
    ))
    source_identities = {}
    for payload in payloads:
        file_entry = _row_json_mapping(payload.get("file_entry"))
        album_id = _coerce_int(payload.get("album_id"))
        if album_id and album_id not in source_identities:
            source_identities[album_id] = {
                "album": file_entry.get("album") or payload.get("album_title"),
                "album_artist": (
                    file_entry.get("album_artist") or payload.get("artist_name")
                ),
                "year": file_entry.get("year") or payload.get("album_release_year"),
            }
    prepared_entries = []
    for payload in payloads:
        file_entry = _row_json_mapping(payload.get("file_entry"))
        entry = file_entries_by_path.get(str(payload.get("file_private_path") or "").strip())
        if entry is None:
            entry = _problematic_file_entry_from_row(payload)
        else:
            entry = dict(entry)
        source_identity = source_identities.get(_stray_duplicate_owner_id(payload))
        if source_identity:
            entry.update(source_identity)
        if payload.get("file_entry_is_object") is not True and not file_entry:
            entry.update(album=None, album_artist=None, year=None)
        entry["duration_seconds"] = _coerce_duration_seconds(payload.get("duration_seconds"))
        entry["library_root_id"] = payload.get("file_library_root_id") or entry.get("library_root_id")
        prepared_entries.append((payload, entry))
    # An untagged file is a loose track, never an album member (c72277e26), but its album identity is
    # unknown, not absent: it stays in its folder, so that folder is never claimed as a duplicate copy.
    untagged_paths = {
        str(entry.get("path") or "") for _, entry in prepared_entries if missing_album_identity_tags(entry)
    }
    rejected_paths = set(rejected_local_album_paths([entry for _, entry in prepared_entries])) - untagged_paths
    # Two paths of one stored file are one copy, not two (design 2026-12-08, section 6): the first path wins.
    path_key_by_identity: dict[tuple[object, object], str] = {}
    for payload, entry in prepared_entries:
        file_entry = _row_json_mapping(payload.get("file_entry"))
        key = str(payload.get("album_key") or "")
        path = str(entry.get("path") or "")
        membership_problem = (
            entry["local_album_membership_problem"] if "local_album_membership_problem" in entry
            else payload["local_album_membership_problem"] if "local_album_membership_problem" in payload
            else file_entry.get("local_album_membership_problem")
        )
        membership_problem = current_membership_label(membership_problem)
        if _held_without_artist(entry, membership_problem, payload.get("artist_name")):
            entry["album_artist"] = payload["artist_name"]
        # A copy linked to another album (its stray copy, or an incomplete copy: copy_folder_links) is its owner's
        # duplicate whatever label its file carries: a loose track among unrelated files is still the copy of its
        # album's song.
        linked_copy = bool(_stray_duplicate_owner_id(payload))
        if normalize_exception_value(entry.get("exception_type")) or (
                not linked_copy and (path in rejected_paths or str(membership_problem or "").strip())):
            continue
        if not key or not path or (key, path) in seen_paths:
            continue
        file_identity = (payload.get("file_volume_id"), payload.get("file_object_id"))
        if None not in file_identity and (
            path_key_by_identity.setdefault(file_identity, local_path_key(path)) != local_path_key(path)
        ):
            continue
        seen_paths.add((key, path))
        if linked_copy:
            linked_copy_keys.add(key)
        rows_by_path[path] = payload
        entries_by_path[path] = entry
        album = albums.get(key)
        if album is None:
            album = albums[key] = Album(key=key, name=str(entry.get("album") or ""), album_artist=str(entry.get("album_artist") or ""))
        cover_path = entry.get("cover_path")
        if cover_path:
            if type(cover_path) is str:
                if cover_path not in cover_paths:
                    cover_paths[cover_path] = Path(cover_path)
                cover_path = cover_paths[cover_path]
            else:
                cover_path = Path(cover_path)
        # The duplicate linker treats paths as string-like and parses one parent per
        # physical container; keep this transient track from reparsing every file.
        album.tracks.append(Track(
            path=path, title=str(entry.get("title") or ""),  # type: ignore[arg-type]
            album=entry.get("album"), album_artist=entry.get("album_artist"),
            artist=entry.get("artist"), year=entry.get("year"),
            disc_number=entry.get("disc_number"),
            disc_number_raw=entry.get("disc_number_raw"),
            total_discs=entry.get("total_discs"),
            disc_subtitle=entry.get("disc_subtitle"),
            track_number=entry.get("track_number"),
            duration_seconds=_coerce_duration_seconds(payload.get("duration_seconds")),
            edition=entry.get("edition"), album_type=entry.get("album_type"), release_date=entry.get("release_date"),
            cover_path=cover_path if cover_path else None,
            library_root_id=payload.get("file_library_root_id") or file_entry.get("library_root_id"),
            library_root_category=payload.get("file_library_root_category") or file_entry.get("library_root_category"),
        ))
        if artist_family is not None and (album_id := _coerce_int(payload.get("album_id"))):
            album_artist_identities.setdefault(album_id, set()).add(_duplicate_identity_text(entry.get("album_artist")))
    album_values = list(albums.values())
    duplicate_contexts = _link_duplicate_album_sources(
        album_values,
        defer_source_payloads=True,
        related_artists=artist_family.related_identity_pairs(album_artist_identities) if artist_family else frozenset(),
        separate_copy_keys=linked_copy_keys,
    )

    def attach_track_references(sources: list[dict[str, object]]) -> list[dict[str, object]]:
        for source in sources:
            for track in source["tracks"]:
                row = rows_by_path[track["path"]]
                track["key"] = row.get("track_key")
                track["track_ref"] = row.get("track_key")
                entry = entries_by_path[track["path"]]
                for field in ("codec", "bitrate", "sample_rate", "bit_depth"):
                    track[field] = entry.get(field)
                # A stray copy (a one-track guest copy owned by this album, stray_duplicate_of) is listed under
                # its owner's duplicates with the owner's identity; the flag keeps it recognizable.
                if _stray_duplicate_owner_id(row):
                    track["stray_copy"] = True
        return sources

    results = {}
    for (key, album), context in zip(albums.items(), duplicate_contexts):
        materialize_sources = context["materialize_sources"]

        def materialize_sources_with_track_references(
            materialize_sources=materialize_sources,
        ) -> list[dict[str, object]]:
            return attach_track_references(materialize_sources())

        sources = (
            []
            if defer_source_payloads
            else materialize_sources_with_track_references()
        )
        provenance_by_year = {}
        for track in album.tracks:
            provenance_by_year.setdefault(_coerce_int(track.year), []).append(
                build_root_provenance_payload(track.library_root_id, track.library_root_category)
            )
        for track in context["linked_tracks"]:
            provenance_by_year.setdefault(_coerce_int(track.year), []).append(
                build_root_provenance_payload(track.library_root_id, track.library_root_category)
            )
        results[key] = {
            "has_duplicate_files": bool(context["has_duplicate_files"]),
            "duplicate_sources": sources,
            "_root_provenance_by_year": {year: summarize_root_provenance_payloads(values) for year, values in provenance_by_year.items()},
            **({"root_provenance": album.root_provenance} if context["has_duplicate_files"] else {}),
            **({
                "_duplicate_source_materializer": materialize_sources_with_track_references,
                "_duplicate_source_years": [
                    {_coerce_int(track.year) for track in tracks}
                    for tracks in context["source_track_groups"]
                ],
            } if defer_source_payloads and context["has_duplicate_files"] else {}),
        }
    return results


def _albums_asked_for(
    albums: list[dict[str, object]], rows: list[object], album_ids: Iterable[int],
) -> list[dict[str, object]]:
    """The projected ``albums`` that hold a row of ``album_ids`` or of no album (a loose group). A separate release
    can hold several albums' rows, so its files decide too, not its first row's album alone."""
    asked_ids = set(album_ids)
    asked = [payload for row in rows
             if (album_id := (payload := _row_mapping(row)).get("album_id")) is None or int(album_id) in asked_ids]
    keys = {str(payload.get("album_key") or "").strip() for payload in asked} - {""}
    paths = {str(payload.get("file_private_path") or "").strip() for payload in asked} - {""}
    return [album for album in albums if album.get("_persisted_album_key") in keys
            or any(track.get("path") in paths for track in album.get("tracks") or ())]


def _problematic_album_projection_payloads(
    rows: list[object], *, artist_family: AlbumArtistFamily | None = None,
    duplicate_results: Mapping[str, Mapping[str, object]] | None = None,
) -> list[dict[str, object]]:
    """``artist_family`` (``_artist_family_for_rows``) lets a detail read list a related album artist's copy.
    ``duplicate_results`` (album key -> stored result, ``_albums_with_stored_duplicate_results``) replaces
    computing the copies from ``rows``."""
    albums: dict[object, dict[str, object]] = {}
    seen_track_paths_by_album: dict[object, set[str]] = {}
    metadata_by_persisted_album: dict[object, dict[str, object]] = {}
    base_key_by_persisted_album: dict[object, str] = {}
    string_set_cache: dict[tuple[str, ...], set[str]] = {}
    text_problem_reason_cache: dict[tuple[str, str, bool], str | None] = {}
    previous_ignored_value: object = object()
    previous_ignored_keys: set[str] = set()
    previous_separate_value: object = object()
    previous_separate_keys: set[str] = set()
    for row in rows:
        row_payload = _row_mapping(row)
        persisted_album_id = row_payload.get("album_id")
        persisted_album_key = str(row_payload.get("album_key") or "").strip()
        if persisted_album_id is None and not persisted_album_key:
            continue
        persisted_identity = (
            persisted_album_id
            if persisted_album_id is not None
            else persisted_album_key
        )
        metadata = metadata_by_persisted_album.get(persisted_identity)
        if metadata is None:
            metadata = _problematic_album_metadata_from_row(row_payload)
            metadata_by_persisted_album[persisted_identity] = metadata
        ignored_value = row_payload.get("ignored_repair_keys")
        if ignored_value == previous_ignored_value:
            ignored_repair_keys = previous_ignored_keys
        else:
            ignored_repair_key_values = tuple(_row_string_list(ignored_value))
            ignored_repair_keys = string_set_cache.setdefault(
                ignored_repair_key_values,
                set(ignored_repair_key_values),
            )
            previous_ignored_value = ignored_value
            previous_ignored_keys = ignored_repair_keys
        separate_value = row_payload.get("separate_release_keys")
        if separate_value == previous_separate_value:
            separate_release_keys = previous_separate_keys
        else:
            separate_release_key_values = tuple(_row_string_list(separate_value))
            separate_release_keys = string_set_cache.setdefault(
                separate_release_key_values,
                set(separate_release_key_values),
            )
            previous_separate_value = separate_value
            previous_separate_keys = separate_release_keys
        artist_display = str(row_payload.get("artist_name") or "").strip()
        base_key = base_key_by_persisted_album.get(persisted_identity)
        if base_key is None:
            base_key = _album_separate_release_key(
                str(metadata.get("album_artist") or artist_display),
                str(row_payload.get("album_title") or ""),
                metadata.get("edition", row_payload.get("album_edition")),
            )
            base_key_by_persisted_album[persisted_identity] = base_key
        album_identity, album_key, album_year = _row_album_identity(
            row_payload,
            artist_display,
            metadata=metadata,
            separate_release_keys=separate_release_keys,
            base_key=base_key,
        )
        if not album_identity:
            continue
        album = albums.get(album_identity)
        if album is None:
            artists = metadata.get("artists")
            if not isinstance(artists, list):
                artists = [artist_display] if artist_display else []
            album = {
                "_text_problem_reason_cache": text_problem_reason_cache,
                "key": album_key,
                "album_ref": album_key,
                "_persisted_album_key": persisted_album_key,
                "name": str(row_payload.get("album_title") or "").strip(),
                "album_artist": str(metadata.get("album_artist") or artist_display).strip(),
                "loose_track_folder_path": str(
                    row_payload.get("loose_track_folder_path") or ""
                ).strip(),
                "_loose_group_identity": (
                    str(row_payload.get("loose_track_membership_group_id") or "")
                    if persisted_album_id is None
                    and str(row_payload.get("loose_track_membership_group_id") or "")
                    else None
                ),
                "loose_track_artist": str(
                    row_payload.get("loose_track_artist") or ""
                ).strip(),
                "loose_track_album": str(
                    row_payload.get("loose_track_album") or ""
                ).strip(),
                "artists": [str(artist or "").strip() for artist in artists if str(artist or "").strip()],
                "is_compilation": bool(metadata.get("is_compilation")),
                # An incomplete copy of a fuller album (copy_folder_links) lacks its other songs by nature.
                "_incomplete_copy": _is_incomplete_copy(row_payload),
                "cover_path": row_payload.get("album_cover_path"),
                "spotify_cover_quota_exceeded": bool(row_payload.get("spotify_cover_quota_exceeded")),
                "cover_revision": metadata.get("cover_revision"),
                "cover_selection_origin": (
                    str(metadata.get("cover_selection_origin") or "").strip().casefold()
                    if str(metadata.get("cover_selection_origin") or "").strip().casefold()
                    in {"user", "automatic"}
                    else None
                ),
                "local_cover_width": _nullable_int(metadata.get("local_cover_width")),
                "local_cover_height": _nullable_int(metadata.get("local_cover_height")),
                "remote_cover_url": metadata.get("remote_cover_url"),
                "remote_cover_thumbnail_url": metadata.get("remote_cover_thumbnail_url"),
                "remote_cover_source": metadata.get("remote_cover_source"),
                "remote_cover_source_label": metadata.get("remote_cover_source_label"),
                "remote_cover_album_url": metadata.get("remote_cover_album_url"),
                "remote_cover_width": _nullable_int(metadata.get("remote_cover_width")),
                "remote_cover_height": _nullable_int(metadata.get("remote_cover_height")),
                "year": album_year,
                "release_date": metadata.get("release_date"),
                "edition": metadata.get("edition"),
                "album_rating": _coerce_int(metadata.get("album_rating")),
                "root_provenance": dict(_row_json_mapping(metadata.get("root_provenance"))),
                "tracks": [],
                "_file_entries": [],
                "_ignored_repair_keys": set(ignored_repair_keys),
                "_separate_release_keys": set(separate_release_keys),
                "_duplicate_file_counts": {},
                "_duplicate_candidate": bool(row_payload.get("duplicate_candidate")),
            }
            albums[album_identity] = album
            seen_track_paths_by_album[album_identity] = set()
        else:
            for field in (
                "loose_track_folder_path",
                "loose_track_artist",
                "loose_track_album",
            ):
                if not album.get(field) and row_payload.get(field):
                    album[field] = str(row_payload[field]).strip()
            album["_ignored_repair_keys"].update(ignored_repair_keys)
            album["_separate_release_keys"].update(separate_release_keys)
            album["_duplicate_candidate"] = bool(
                album.get("_duplicate_candidate")
                or row_payload.get("duplicate_candidate")
            )

        if (
            row_payload.get("cue_source_status") not in (None, "", "online")
            or row_payload.get("cue_source_problems")
        ):
            album["_cue_source_problem"] = True

        track_path = str(row_payload.get("file_private_path") or "").strip()
        if not track_path or track_path in seen_track_paths_by_album[album_identity]:
            continue
        seen_track_paths_by_album[album_identity].add(track_path)
        file_entry = _problematic_file_entry_from_row(row_payload)
        album["_file_entries"].append(file_entry)
        duplicate_count = _coerce_int_or_default(row_payload.get("duplicate_file_count"), 1)
        album["_duplicate_file_counts"][track_path] = duplicate_count
        cue_metadata = _row_json_mapping(row_payload.get("cue_metadata_correction"))
        album["tracks"].append(
            {
                "key": str(row_payload.get("track_key") or "").strip(),
                "track_ref": str(row_payload.get("track_key") or "").strip(),
                "path": track_path,
                **shown_file_mark(row_payload, track_path),
                "title": str(row_payload.get("track_title") or "").strip(),
                "disc_number": cue_metadata.get("disc_number", row_payload.get("disc_number")),
                "track_number": cue_metadata.get("track_number", row_payload.get("track_number")),
                # The file's current year (None when erased): Edit Tags must
                # never fall back to the album summary's possibly older year.
                "year": file_entry.get("year") or None,
                "duration_seconds": _coerce_duration_seconds(row_payload.get("duration_seconds")),
                "exception_type": file_entry["exception_type"],
            }
        )
    projected_albums = list(albums.values())
    duplicates = {
        key: _stored_duplicate_result_for_projection(result) for key, result in duplicate_results.items()
    } if duplicate_results is not None else _duplicate_sources_from_rows(
        rows,
        file_entries_by_path={
            str(entry["path"]): entry
            for album in albums.values()
            for entry in album["_file_entries"]
        },
        defer_source_payloads=True,
        artist_family=artist_family,
    )
    for album in projected_albums:
        duplicate_result = duplicates.get(str(album.get("_persisted_album_key") or album.get("key")), {})
        sources = _duplicate_sources_for_projected_album(album, duplicate_result)
        album.update(duplicate_result)
        track_keys = [track["key"] for track in album["tracks"] if track["key"]]
        album.update(
            duplicate_sources=sources,
            has_duplicate_files=(
                bool(duplicate_result.get("has_duplicate_files"))
                if not album.get("_persisted_album_key")
                or album.get("key") == album.get("_persisted_album_key")
                else {_coerce_int(album.get("year"))}
                in duplicate_result.get("_duplicate_source_years", [])
            ) or len(track_keys) != len(set(track_keys)),
        )
        album["root_provenance"] = _duplicate_provenance_for_projected_album(album, duplicate_result)
        album["tracks"].sort(
            key=lambda track: (
                track.get("disc_number") is None,
                _coerce_int_or_default(track.get("disc_number"), 0),
                track.get("track_number") is None,
                _coerce_int_or_default(track.get("track_number"), 0),
                str(track.get("title") or "").casefold(),
                str(track.get("path") or "").casefold(),
            )
        )
        album["_file_entries"].sort(key=lambda entry: str(entry.get("path") or "").casefold())
    return projected_albums


def _missing_album_query_pattern(query: str) -> re.Pattern[str]:
    # Match the existing SQL LIKE search, using fnmatch's atomic star groups to
    # prevent repeated user-supplied wildcards from causing regex backtracking.
    pattern: list[str] = []
    escaped = False
    for character in f"%{query.lower()}%":
        if not escaped and character == "\\":
            escaped = True
            continue
        if not escaped and character in ("%", "_"):
            pattern.append("*" if character == "%" else "?")
        else:
            pattern.append({"*": "[*]", "?": "[?]", "[": "[[]"}.get(character, character))
        escaped = False
    return re.compile(fnmatch.translate("".join(pattern)))


@lru_cache(maxsize=131072)
def _folded_search_identity(name: str) -> str:
    from music_app.services.view_search import fold_search_accents

    return fold_search_accents(local_inventory_identity_key(name))


def _missing_album_search_artist_keys(
    query: str,
    alias_to_canonical: Mapping[str, object],
    canonical_to_aliases: Mapping[str, object],
) -> list[str]:
    normalized_query = _folded_search_identity(query)
    query_pattern = (
        _missing_album_query_pattern(query)
        if "%" in query or "_" in query
        else None
    )

    def matches(name: str) -> bool:
        # Every search walks all ~19k alias names; their folded form never changes.
        normalized_name = name.casefold() if query_pattern is not None else _folded_search_identity(name)
        return (
            bool(query_pattern.fullmatch(normalized_name))
            if query_pattern is not None
            else normalized_query in normalized_name
        )

    matching_keys: set[str] = set()
    matched_canonicals: set[str] = set()
    for canonical, aliases in canonical_to_aliases.items():
        canonical_name = str(canonical or "").strip()
        family_names = {
            canonical_name,
            *(
                str(alias or "").strip()
                for alias in aliases or []
            ),
        }
        family_names.discard("")
        if not any(matches(name) for name in family_names):
            continue
        matched_canonicals.add(canonical_name)
        for name in family_names:
            if identity_key := local_inventory_identity_key(name):
                matching_keys.add(identity_key)
    for alias, canonical in alias_to_canonical.items():
        alias_name = str(alias or "").strip()
        canonical_name = str(canonical or alias_name).strip()
        if not alias_name or canonical_name in matched_canonicals:
            continue
        if not matches(alias_name) and not matches(canonical_name):
            continue
        for name in (alias_name, canonical_name):
            if identity_key := local_inventory_identity_key(name):
                matching_keys.add(identity_key)
    return sorted(matching_keys)


def _missing_album_projection_payloads(
    rows: list[object],
    *,
    view_state: Mapping[str, object] | None = None,
    query: str = "",
    alias_to_canonical: Mapping[str, object] | None = None,
    canonical_to_aliases: Mapping[str, object] | None = None,
) -> list[dict[str, object]]:
    """Classify complete stale inventories before applying browse visibility."""

    grouped: dict[str, list[dict[str, object]]] = {}
    query_pattern = _missing_album_query_pattern(query) if query else None
    for row in rows:
        payload = _row_mapping(row)
        album_key = str(payload.get("album_key") or "").strip()
        if album_key:
            grouped.setdefault(album_key, []).append(payload)
    missing_albums: list[dict[str, object]] = []
    for album_key, album_rows in grouped.items():
        if not album_rows or not all(
            row.get("file_scan_cache_stale") is True for row in album_rows
        ):
            continue
        # Every source, New Arrivals included, keeps the missing-album warning until the owner
        # confirms removal (owner 2026-11-18). Untouched New Arrivals albums never get here:
        # missing_album_auto_removal removes them when their files are deleted.
        first = album_rows[0]
        metadata = _problematic_album_metadata_from_row(first)
        artists = metadata.get("artists")
        if not isinstance(artists, list):
            artists = []
        visible_categories = list((view_state or {}).get("visible_library_categories") or [])
        if not any(
            entry_visible_in_categories(
                {"library_root_category": row.get("file_library_root_category")},
                visible_categories,
            )
            for row in album_rows
        ):
            continue
        if query_pattern is not None:
            artist_fields = [
                first.get("artist_name"),
                metadata.get("album_artist"),
                *artists,
                *(first.get("album_featured_artist_names") or []),
            ]
            search_fields = [
                first.get("album_title"),
                *artist_fields,
                *(
                    name
                    for artist in artist_fields
                    for name in _expanded_artist_names(
                        artist, alias_to_canonical or {}, canonical_to_aliases or {},
                    )
                ),
                *(row.get("track_title") for row in album_rows),
            ]
            for row in album_rows:
                filename = str(row.get("file_private_path") or "").replace("\\", "/").rsplit("/", 1)[-1]
                search_fields.extend((filename, filename.rsplit(".", 1)[0]))
            if not any(
                query_pattern.fullmatch(str(value or "").strip().lower())
                for value in search_fields
            ):
                continue
        stale_timestamps = sorted(
            str(row.get("file_stale_marked_at") or "").strip()
            for row in album_rows
            if str(row.get("file_stale_marked_at") or "").strip()
        )
        album_artist = str(
            metadata.get("album_artist") or first.get("artist_name") or ""
        ).strip()
        missing_albums.append(
            {
                "album_id": first.get("album_id"),
                **project_ordered_covers_for_browse(
                    metadata, album_id=first.get("album_id"),
                    library_id=first.get("album_library_id"),
                ),
                "key": album_key,
                "album_ref": album_key,
                "_persisted_album_key": album_key,
                "name": str(first.get("album_title") or "").strip(),
                "album_artist": album_artist,
                "artists": [
                    str(artist).strip()
                    for artist in artists
                    if str(artist).strip()
                ] or ([album_artist] if album_artist else []),
                "year": first.get("album_release_year"),
                "edition": str(metadata.get("edition") or "").strip(),
                "release_type": str(metadata.get("release_type") or "ALBUM").strip() or "ALBUM",
                "cover_path": None,
                "inventory_status": "missing",
                "missing_since": stale_timestamps[0] if stale_timestamps else None,
                "missing_reason": _album_missing_reason(album_rows),
                "_missing_kept": _missing_album_is_kept(metadata, album_rows),
                "track_count_preview": 0,
                "total_duration_seconds": 0,
                "tracks": [],
                "open_directory_ref": [],
                "_file_entries": [],
            }
        )
    return missing_albums


def _album_missing_reason(album_rows: list[Mapping[str, object]]) -> str | None:
    """"unreachable" when any file's drive or share was unreachable, "deleted" when every file
    was deleted, otherwise unknown (files marked missing before reasons were recorded)."""
    reasons = {str(row.get("file_missing_reason") or "") for row in album_rows}
    if "unreachable" in reasons:
        return "unreachable"
    return "deleted" if reasons == {"deleted"} else None


def _missing_album_is_kept(metadata: Mapping[str, object], album_rows: list[Mapping[str, object]]) -> bool:
    """Whether the user kept this missing album and its files are as they were then: none went missing after it, and
    the reason they are missing is the same. "Keep" of an earlier build recorded no reason, and hides nothing."""
    if "missing_kept_reason" not in metadata or metadata["missing_kept_reason"] != _album_missing_reason(album_rows):
        return False
    try:
        kept_at = datetime.fromisoformat(str(metadata["missing_kept_at"]))
        return all(datetime.fromisoformat(str(marked)) <= kept_at
                   for row in album_rows if (marked := row.get("file_stale_marked_at")))
    except (KeyError, TypeError, ValueError):
        return False


def _missing_album_reasons(album: Mapping[str, object]) -> list[str]:
    """"Files missing", but not while the drive or share holding them is unreachable, nor after the user's "Keep"."""
    if album.get("missing_reason") == "unreachable" or album.get("_missing_kept"):
        return []
    return [musicbrainz_problem_labels.FILES_MISSING_REASON]


def _missing_album_detail_payload(album: Mapping[str, object]) -> dict[str, object]:
    payload = dict(album)
    payload.update(
        {
            "inventory_status": "missing",
            "tracks": [],
            "open_directory_ref": [],
            "playback_available": False,
            "file_actions_available": False,
            "warning": (
                "It seems this album was deleted or is not found under the current "
                "library roots."
            ),
        }
    )
    payload.pop("file_private_path", None)
    payload.pop("track_paths", None)
    return payload


def _album_is_split_release(metadata: Mapping[str, Any]) -> bool:
    """A split release for its header and family credit (owner, 2026-12-01): two consecutive blocks of about
    half the tracks, one artist each, as the scan records in ``split_release``. A row from a scan before
    that rule keeps its own split flag's answer only when that scan predates split detection as well."""
    if "split_release" in metadata:
        return bool(metadata.get("split_release"))
    if "is_split_album" in metadata:
        return any(str(metadata.get(field) or "").strip().casefold() == "split" for field in ("release_type", "edition"))
    return _album_is_split(metadata)


def _album_is_split(metadata: Mapping[str, Any]) -> bool:
    """Split releases: two or more equally main artists, each on their own tracks.

    Rows persisted by the current scan carry ``is_split_album``. Rows persisted before split
    detection existed lack the key; for those, a compilation credited "A / B" to exactly its
    member artists is a split (a collaboration credits every track to both, so it is not a
    compilation)."""
    if "is_split_album" in metadata:
        return bool(metadata.get("is_split_album"))
    if any(str(metadata.get(field) or "").strip().casefold() == "split" for field in ("release_type", "edition")):
        return True
    if not metadata.get("is_compilation"):
        return False
    artists = {str(name or "").strip().casefold() for name in metadata.get("artists") or []} - {""}
    credited = {part.strip().casefold() for part in re.split(r"\s+/\s+", str(metadata.get("album_artist") or ""))} - {""}
    return len(artists) >= 2 and credited == artists


def _nullable_int(value: object) -> int | None:
    if value in (None, ""):
        return None
    return _coerce_int(value)


def _problematic_album_metadata_from_row(
    row_payload: Mapping[str, object],
) -> dict[str, object]:
    metadata = dict(_row_json_mapping(row_payload.get("album_metadata")))
    if metadata:
        return metadata
    artists = row_payload.get("album_artists")
    if isinstance(artists, str):
        try:
            artists = json.loads(artists)
        except (TypeError, ValueError):
            artists = []
    if not isinstance(artists, list):
        artists = []
    return {
        "album_artist": row_payload.get("album_artist"),
        "artists": artists,
        "is_compilation": row_payload.get("album_is_compilation"),
        "cover_revision": row_payload.get("album_cover_revision"),
        "cover_selection_origin": row_payload.get("album_cover_selection_origin"),
        "local_cover_width": row_payload.get("album_local_cover_width"),
        "local_cover_height": row_payload.get("album_local_cover_height"),
        "remote_cover_url": row_payload.get("album_remote_cover_url"),
        "remote_cover_thumbnail_url": row_payload.get("album_remote_cover_thumbnail_url"),
        "remote_cover_source": row_payload.get("album_remote_cover_source"),
        "remote_cover_source_label": row_payload.get("album_remote_cover_source_label"),
        "remote_cover_album_url": row_payload.get("album_remote_cover_album_url"),
        "remote_cover_width": row_payload.get("album_remote_cover_width"),
        "remote_cover_height": row_payload.get("album_remote_cover_height"),
        "release_date": row_payload.get("album_release_date"),
        "edition": row_payload.get("album_edition"),
        "album_rating": row_payload.get("album_rating"),
        "root_provenance": row_payload.get("album_root_provenance"),
    }


def _problematic_file_entry_from_row(row_payload: Mapping[str, object]) -> dict[str, object]:
    raw_file_entry = row_payload.get("file_entry")
    file_entry = _row_json_mapping(raw_file_entry)
    track_path = str(row_payload.get("file_private_path") or file_entry.get("path") or "").strip()
    compact_scan_entry_present = row_payload.get("file_entry_is_object") is True
    hydrated_scan_entry_present = isinstance(raw_file_entry, Mapping)
    if isinstance(raw_file_entry, str):
        try:
            hydrated_scan_entry_present = isinstance(json.loads(raw_file_entry), Mapping)
        except (TypeError, ValueError):
            hydrated_scan_entry_present = False
    scan_entry_present = compact_scan_entry_present or hydrated_scan_entry_present

    def required_text_value(
        entry_field: str,
        compact_field: str,
        canonical_value: object,
    ) -> str:
        if scan_entry_present:
            raw_value = (
                row_payload.get(compact_field)
                if compact_scan_entry_present
                else file_entry.get(entry_field)
            )
        else:
            raw_value = canonical_value
        return str(raw_value or "").strip()

    if compact_scan_entry_present:
        raw_track_number = row_payload.get("file_track_number")
        raw_year = row_payload.get("file_year")
    elif hydrated_scan_entry_present:
        raw_track_number = file_entry.get("track_number")
        raw_year = file_entry.get("year")
    else:
        raw_track_number = row_payload.get("track_number")
        raw_year = row_payload.get("album_release_year")
    return {
        "path": track_path,
        "mtime": file_entry.get("mtime"),
        "size": file_entry.get("size"),
        "_physical_file_size": row_payload.get("file_size"),
        "_mixed_album_folder": row_payload.get("file_mixed_album_folder") is True,
        "_file_identity_alias": row_payload.get("file_identity_alias") is True,
        "album": required_text_value("album", "file_album", row_payload.get("album_title")),
        "album_artist": required_text_value(
            "album_artist",
            "file_album_artist",
            row_payload.get("artist_name"),
        ),
        "artist": required_text_value("artist", "file_artist", row_payload.get("artist_name")),
        "title": required_text_value("title", "file_title", row_payload.get("track_title")),
        "genre": str(file_entry.get("genre") or "").strip(),
        "track_number": raw_track_number,
        "disc_number": file_entry.get("disc_number", row_payload.get("disc_number")),
        "disc_number_raw": file_entry.get("disc_number_raw"),
        "total_discs": file_entry.get("total_discs"),
        "disc_subtitle": file_entry.get("disc_subtitle"),
        "duration_seconds": file_entry.get("duration_seconds", row_payload.get("duration_seconds")),
        "codec": file_entry.get("codec"),
        "bitrate": file_entry.get("bitrate"),
        "sample_rate": file_entry.get("sample_rate"),
        "bit_depth": file_entry.get("bit_depth"),
        "cover_path": file_entry.get("cover_path", row_payload.get("album_cover_path")),
        "cover_revision": file_entry.get("cover_revision", row_payload.get("album_cover_revision")),
        "year": raw_year,
        "edition": file_entry.get("edition"),
        "album_type": file_entry.get("album_type"),
        "album_rating": file_entry.get("album_rating"),
        "exception_type": _effective_row_exception_type(row_payload),
        "_text_mojibake_candidate": row_payload.get("file_text_mojibake_candidate"),
        "text_corrections": _row_json_mapping(row_payload.get("file_text_corrections")) or file_entry.get("text_corrections"),
        "audio_read_problem": (_row_json_mapping(row_payload.get("file_audio_read_problem"))
                               or file_entry.get("audio_read_problem")),
        "_good_copy": row_payload.get("good_copy"),
        "local_album_membership_problem": current_membership_label(
            row_payload["local_album_membership_problem"]
            if "local_album_membership_problem" in row_payload
            else file_entry.get("local_album_membership_problem")
        ),
    }


def _normalized_problem_year(value: object) -> int | None:
    try:
        normalized_year = int(value)
    except (TypeError, ValueError):
        return None
    return normalized_year if normalized_year > 0 else None


def _album_file_year_mismatch(album: Mapping[str, object]) -> bool:
    album_year = _normalized_problem_year(album.get("year"))
    if album_year is None:
        return False
    ignored_repair_keys = set(album.get("_ignored_repair_keys") or set())
    for entry in album.get("_file_entries") or []:
        if not isinstance(entry, Mapping):
            continue
        path = str(entry.get("path") or "")
        if f"{path}::year" in ignored_repair_keys:
            continue
        file_year = _normalized_problem_year(entry.get("year"))
        if file_year is not None and file_year != album_year:
            return True
    return False


ALBUM_ARTIST_TRACK_ARTIST_REASON = "Album artist does not match track artist"
# The separators between the artists of one credit ("A feat. B", "A & B", "A / B"), as whole words.
_CREDIT_SEPARATORS = re.compile(r"\s*(?:[;,/&+]|\b(?:and|feat\.?|ft\.?|featuring|with|vs\.?|x)(?=\s))\s*")


def _album_artist_differs_from_track_artist(album: Mapping[str, object]) -> bool:
    """Owner (2026-12-06): every track names one track artist and the album artist is another (ДДТ's album
    with Юрий Шевчук on every track). Never for a compilation or Various Artists, and never when one credit
    names the other's artist (a featured guest or a collaboration)."""
    from music_app.services.library import _duplicate_identity_text, _is_various_artist
    from music_app.services.music_identity_matching import same_artist_credit_spelling

    entries = [entry for entry in album.get("_file_entries") or [] if isinstance(entry, Mapping)]
    if album.get("is_compilation") or len(entries) < 2:
        return False
    album_artists = {_duplicate_identity_text(entry.get("album_artist")) for entry in entries}
    track_artists = {_duplicate_identity_text(entry.get("artist")) for entry in entries}
    if len(album_artists) != 1 or len(track_artists) != 1 or "" in album_artists | track_artists:
        return False
    album_artist, track_artist = next(iter(album_artists)), next(iter(track_artists))
    if album_artist == track_artist or _is_various_artist(album_artist):
        return False
    album_members = [member for member in _CREDIT_SEPARATORS.split(album_artist) if member]
    track_members = [member for member in _CREDIT_SEPARATORS.split(track_artist) if member]
    return not any(same_artist_credit_spelling(left, right) for left in album_members for right in track_members)


# The label of a file that holds no bytes or no sound, and the two labels it replaced: a filter saved under one of
# them asks for this label, and a file excluded under one stays excluded.
BROKEN_FILES_REASON = "Broken Files"
_FORMER_BROKEN_FILES_REASONS = ("Empty audio file", "Damaged audio file")


def _file_is_empty(entry: Mapping[str, object]) -> bool:
    # Cached scan entries can synthesize size=0 when the canonical size is unknown.
    size = entry.get("_physical_file_size")
    return type(size) is int and size == 0


def _broken_file_sentence(entry: Mapping[str, object]) -> str | None:
    """What an open entry says about a broken file; None for a file that is not broken."""
    if _file_is_empty(entry):
        return "The file is empty."
    return "The file is damaged." if entry.get("audio_read_problem") else None


def _attach_good_copies(connection: Any, rows: list[object]) -> list[object]:
    """Each broken file's row with the good copy beside it in its folder (``broken_file_copies``)."""
    from music_app.services.broken_file_copies import load_good_copies

    broken = {}
    for index, row in enumerate(rows):
        payload = _row_mapping(row)
        if _file_is_empty({"_physical_file_size": payload.get("file_size")}) or payload.get("file_audio_read_problem") \
                or _row_json_mapping(payload.get("file_entry")).get("audio_read_problem"):
            broken[index] = str(payload.get("file_private_path") or "")
    good = load_good_copies(connection, broken.values())
    for index, path in broken.items():
        if path in good:
            rows[index] = {**_row_mapping(rows[index]), "good_copy": good[path]}
    return rows


def _good_copy_pairs(album: Mapping[str, object]) -> list[tuple[str, Mapping[str, object]]]:
    """(broken file, its good copy) of the album's files whose "Broken Files" is not excluded: a file the user
    excluded is not listed again as a duplicate."""
    ignored = set(album.get("_ignored_repair_keys") or ())
    identity = str(album.get("album_ref") or album.get("key") or "")
    return [
        (path, entry["_good_copy"]) for entry in album.get("_file_entries") or ()
        if isinstance(entry, Mapping) and entry.get("_good_copy") and _broken_file_sentence(entry)
        and not _problem_reason_is_ignored(ignored, path := str(entry.get("path") or ""), BROKEN_FILES_REASON, scope="file")
        and not _problem_reason_is_ignored(ignored, identity, BROKEN_FILES_REASON, scope="album")
    ]


def _file_tags_unreadable(entry: Mapping[str, object]) -> bool:
    """Whether the file's blank tags say nothing: it is empty, or neither its audio nor a tag could be read."""
    problem = entry.get("audio_read_problem")
    return _file_is_empty(entry) or (
        bool(problem) and _row_json_mapping(problem).get("tags_read") is not True)


def _album_tags_unreadable(album: Mapping[str, object]) -> bool:
    """Whether no file of the album has a tag to judge, so what the album lacks is not a problem of its own."""
    entries = [entry for entry in album.get("_file_entries") or () if isinstance(entry, Mapping)]
    return bool(entries) and all(map(_file_tags_unreadable, entries))


_PROBLEM_REASON_IDENTITY_CODES = {
    TRACK_ARTIST_UNREADABLE_REASON: "track-artist-unreadable",
    BROKEN_FILES_REASON: "empty-audio-file",  # the code stored exclusions already hold
    FILE_IDENTITY_ALIAS_REASON: "file-indexed-twice",
    "Mixed album metadata in one folder": "mixed-album-folder",
    "Missing artist": "missing-artist",
    "Missing album": "missing-album",
    "Missing artist and album": "missing-artist-and-album",
    "Missing track title": "missing-track-title",
    "Missing track artist": "missing-track-artist",
    "Missing album artist": "missing-album-artist",
    "Missing year": "missing-year",
    "Invalid year": "invalid-year",
    "Missing track number": "missing-track-number",
    "Invalid track number": "invalid-track-number",
    "Missing cover art": "missing-cover-art",
    "Poor art quality": "poor-art-quality",
    "Duplicate files": "duplicate-files",
    "Album name mismatch": "album-name-mismatch",
    "Album artist mismatch": "album-artist-mismatch",
    ALBUM_ARTIST_TRACK_ARTIST_REASON: "album-artist-track-artist-mismatch",
    "Year mismatch": "year-mismatch",
    "Different ratings": "different-ratings",
    "Album in multiple folders": "album-in-multiple-folders",
    "Inconsistent year": "inconsistent-year",
    "Undecoded characters": "undecoded-characters",
    "Encoding problem": "encoding-problem",
}
_PROBLEM_REASON_BY_IDENTITY_CODE = {
    code: reason for reason, code in _PROBLEM_REASON_IDENTITY_CODES.items()
}
_ENCODED_PROBLEM_REASON_PREFIX = "reason-b64-"


def _encoded_problem_reason_identity(reason: str) -> str:
    encoded_reason = base64.urlsafe_b64encode(reason.encode("utf-8")).decode("ascii")
    return f"{_ENCODED_PROBLEM_REASON_PREFIX}{encoded_reason.rstrip('=')}"


def _decoded_problem_reason_identity(reason_code: str) -> str:
    if not reason_code.startswith(_ENCODED_PROBLEM_REASON_PREFIX):
        return ""
    encoded_reason = reason_code.removeprefix(_ENCODED_PROBLEM_REASON_PREFIX)
    padding = "=" * (-len(encoded_reason) % 4)
    try:
        decoded_reason = base64.b64decode(
            f"{encoded_reason}{padding}",
            altchars=b"-_",
            validate=True,
        )
        return decoded_reason.decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return ""


def _problem_reason_identity_code(reason: object) -> str:
    normalized_reason = str(reason or "").strip()
    code = _PROBLEM_REASON_IDENTITY_CODES.get(normalized_reason)
    if code is not None:
        return code
    return _encoded_problem_reason_identity(normalized_reason)


# The other names a stored exclusion of "Broken Files" can hold, from before the two labels were one.
_FORMER_BROKEN_FILES_CODES = (
    "damaged-audio-file", *map(_encoded_problem_reason_identity, _FORMER_BROKEN_FILES_REASONS))


_LOOSE_IGNORED_REPAIRS_SQL = """
    select identities.identity, library.ignored_repairs.repair_key
    from library.ignored_repairs
    join app.bootstrap_owners on app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
    join library.libraries
      on library.libraries.id = library.ignored_repairs.library_id
     and library.libraries.owner_account_id = app.bootstrap_owners.account_id
     and library.libraries.name = 'Local Library' and library.libraries.library_kind = 'local'
    join unnest(%(identities)s::text[]) identities(identity)
      on left(library.ignored_repairs.repair_key, length(identities.identity) + 2) = identities.identity || '::'
"""


def _attach_loose_ignored_repair_keys(connection: Any, rows: list[dict[str, object]]) -> None:
    """A loose group's exclusions, as an album row carries its own: a file rule names the file's path, a
    group rule the group's key. A rule key is the identity, then "::" (a group key holds "::" itself, so the
    identity is matched as a whole prefix). One read for these rows only."""
    if not rows:
        return
    identities = sorted({str(row.get("file_private_path") or "") for row in rows}
                        | {str(row.get("album_key") or "") for row in rows} - {""})
    by_identity: dict[str, list[str]] = {}
    for found in connection.execute(_LOOSE_IGNORED_REPAIRS_SQL, {"identities": identities}).fetchall():
        identity, key = (found["identity"], found["repair_key"]) if isinstance(found, Mapping) else found[:2]
        by_identity.setdefault(str(identity), []).append(str(key))
    for row in rows:
        row["ignored_repair_keys"] = sorted({
            *by_identity.get(str(row.get("file_private_path") or ""), ()),
            *by_identity.get(str(row.get("album_key") or ""), ()),
        })


def _lay_pending_ignored_repairs(rows: list[object], connection: Any) -> list[object]:
    """Each problem row's ignored repairs with the pending intents laid over them (6.5: overlay at read
    time). The row loaders return stored rules only, so the persisted index never stores an intent; each read
    lays them itself. An added album rule counts for the rows of the album it names, an added file rule for that file's
    rows, as the stored rules reach rows in SQL. One indexed read of only the intents these rows' albums and
    files name, from a table that is empty unless a publication held an Ignore back."""
    from music_app.services.rule_state_postgres import ignored_repair_identity, pending_ignored_repairs

    identities = {
        str(value) for row in rows if isinstance(row, Mapping)
        for value in (row.get("album_key"), row.get("album_ref"), row.get("file_private_path")) if value
    }
    pending = pending_ignored_repairs(connection, identities) if identities else None
    if not pending:
        return rows
    laid: list[object] = []
    for row in rows:
        if not isinstance(row, Mapping):
            laid.append(row)
            continue
        album_key = str(row.get("album_key") or "")
        path = str(row.get("file_private_path") or "")
        stored = set(_row_string_list(row.get("ignored_repair_keys"))) if pending.keeps_stored else set()
        added = {
            key for key, named_album in pending.added.items()
            if (named_album == album_key if named_album else ignored_repair_identity(key) == path)
        }
        laid.append({**row, "ignored_repair_keys": sorted(stored.difference(pending.removed) | added)})
    return laid


def _problem_identity_row_key(
    path: object,
    reason: object,
    *,
    scope: str,
) -> str:
    return "::".join(
        (
            str(path or ""),
            f"problem-{scope}",
            _problem_reason_identity_code(reason),
        )
    )


def _problem_reason_is_ignored(
    ignored_repair_keys: set[str],
    path: object,
    reason: object,
    *,
    scope: str,
    legacy_field: str | None = None,
) -> bool:
    if not ignored_repair_keys:
        return False
    if _problem_identity_row_key(path, reason, scope=scope) in ignored_repair_keys:
        return True
    if reason == BROKEN_FILES_REASON and any(
            f"{str(path or '')}::problem-{scope}::{code}" in ignored_repair_keys
            for code in _FORMER_BROKEN_FILES_CODES):
        return True
    return bool(
        legacy_field
        and f"{str(path or '')}::{legacy_field}" in ignored_repair_keys
    )


def duplicate_copy_ratings(sources: object) -> list[int | None]:
    """Each listed duplicate copy's rating: the album rating its files' tags carry (its first rated file), or
    None for an unrated copy. Copies may carry different ratings; Album Details shows each
    copy's own, and Problematic Files flags "Different ratings"."""
    ratings: list[int | None] = []
    for source in sources if isinstance(sources, list) else ():
        tracks = source.get("tracks") if isinstance(source, Mapping) else None
        ratings.append(next((
            rating for track in tracks or () if isinstance(track, Mapping)
            for rating in (_coerce_int(track.get("album_rating")),) if 1 <= rating <= 10
        ), None))
    return ratings


ALBUM_IN_MULTIPLE_FOLDERS_REASON = "Album in multiple folders"


def _album_folder_sources(album: Mapping[str, object]) -> list[dict[str, object]]:
    """The album's folders as Combine lists them, one per album folder (its disc and
    nested folders included) with that folder's tracks, in path order; none unless the album is one album in
    two or more album folders. Decided by the folder rule from the album's own tracks, nothing read. A file in
    a folder that holds other albums' files too is that folder's problem, never a folder Combine joins."""
    from music_app.services.album_folder_combine import folder_sources
    from music_app.services.album_local_membership import physical_album_folder
    from music_app.services.album_separation import album_folder_groups

    tracks = [track for track in album.get("tracks") or () if isinstance(track, Mapping) and track.get("path")]
    if len(tracks) < 2 or any(isinstance(entry, Mapping) and entry.get("_mixed_album_folder") is True
                              for entry in album.get("_file_entries") or ()):
        return []
    groups = album_folder_groups({**track, "folder": physical_album_folder(track["path"])} for track in tracks)
    return folder_sources(tracks, groups) if len(groups) >= 2 else []


def _album_in_multiple_folders(album: Mapping[str, object]) -> bool:
    """One album whose tracks sit in folders that are not one album folder (Combine
    joins them)."""
    return bool(_album_folder_sources(album))


def _listed_duplicate_sources(album: Mapping[str, object]) -> list[object]:
    """The album's listed copies, read through its stored listing's materializer when a card deferred them."""
    sources = album.get("duplicate_sources")
    if isinstance(sources, list):
        return sources
    materializer = album.get("_duplicate_source_materializer")
    return _duplicate_sources_for_projected_album(album, {"duplicate_sources": materializer()}) if callable(materializer) else []


def _problematic_album_reasons(album: Mapping[str, object]) -> list[str]:
    cached_reasons = album.get("_problematic_reasons")
    if isinstance(cached_reasons, list):
        return list(cached_reasons)
    if album.get("inventory_status") == "missing":
        return _missing_album_reasons(album)
    reasons: list[str] = []
    ignored_repair_keys = set(album.get("_ignored_repair_keys") or set())
    file_entries = [entry for entry in album.get("_file_entries") or [] if isinstance(entry, dict)]
    album_problem_identity = str(
        album.get("album_ref") or album.get("key") or ""
    )

    def add(reason: str | None) -> None:
        if (
            reason
            and reason not in reasons
            and not _problem_reason_is_ignored(
                ignored_repair_keys,
                album_problem_identity,
                reason,
                scope="album",
            )
        ):
            reasons.append(reason)

    tags_unreadable = _album_tags_unreadable(album)
    if not tags_unreadable:
        add(_cached_problematic_text_reason(album, "Artist", str(album.get("album_artist") or "")))
        add(_cached_problematic_text_reason(album, "Album", str(album.get("name") or "")))
        add(year_problem_reason(album.get("year")))

    if album.get("spotify_cover_quota_exceeded"):
        add("Spotify cover search quota exceeded")

    if not album.get("cover_path"):
        if not tags_unreadable:
            add("Missing cover art")
    else:
        width = _coerce_int(album.get("local_cover_width"))
        height = _coerce_int(album.get("local_cover_height"))
        if width > 0 and height > 0 and (width < 600 or height < 600):
            add("Poor art quality")

    if album.get("has_duplicate_files"):
        add("Duplicate files")
        if len({rating for rating in duplicate_copy_ratings(_listed_duplicate_sources(album)) if rating}) > 1:
            add("Different ratings")
    elif _album_in_multiple_folders(album):
        add(ALBUM_IN_MULTIPLE_FOLDERS_REASON)

    album_values = {str(entry.get("album") or "").strip().casefold() for entry in file_entries if str(entry.get("album") or "").strip()}
    artist_values = {
        str(entry.get("album_artist") or "").strip().casefold()
        for entry in file_entries
        if str(entry.get("album_artist") or "").strip()
    }
    valid_years = {
        int(entry.get("year"))
        for entry in file_entries
        if str(entry.get("year") or "").strip().isdigit()
    }
    raw_years = {str(entry.get("year") or "").strip() for entry in file_entries if str(entry.get("year") or "").strip()}
    if len(album_values) > 1:
        add("Album name mismatch")
    if len(artist_values) > 1 and not bool(album.get("is_compilation")):
        add("Album artist mismatch")
    if _album_artist_differs_from_track_artist(album):
        add(ALBUM_ARTIST_TRACK_ARTIST_REASON)
    if len(valid_years) > 1:
        add("Year mismatch")
    elif len(raw_years) > 1 and not valid_years:
        add("Inconsistent year")
    if _album_file_year_mismatch(album):
        add("Year mismatch")

    good_copies = dict(_good_copy_pairs(album))
    for entry in file_entries:
        path = str(entry.get("path") or "")
        for reason in _physical_file_problem_reasons(entry, good_copies):
            if not _problem_reason_is_ignored(
                ignored_repair_keys, path, reason, scope="file",
            ):
                add(reason)
        if _file_tags_unreadable(entry):
            continue
        for field_name, label in (
            ("album", "Album"),
            ("title", "Track title"),
            ("artist", "Track artist"),
            ("album_artist", "Album artist"),
        ):
            if f"{path}::{field_name}" in ignored_repair_keys:
                continue
            add(
                _cached_problematic_text_reason(
                    album,
                    label,
                    str(entry.get(field_name) or ""),
                    detect_encoding=entry.get("_text_mojibake_candidate") is not False,
                )
            )
        if f"{path}::year" not in ignored_repair_keys:
            add(year_problem_reason(entry.get("year")))
        if f"{path}::track_number" not in ignored_repair_keys:
            add(_track_number_problem(entry.get("track_number")))

    for track_order_issue in _track_order_issues(album):
        add(_track_order_issue_reason(track_order_issue))

    if _problematic_encoding_repair_preview(album, include_preview_rows=False)["has_repairs"]:
        add("Encoding problem")
    if isinstance(album, dict):
        album["_problematic_reasons"] = list(reasons)
    return reasons


def _problematic_album_scope_reasons(album: Mapping[str, object]) -> list[str]:
    """Return only problems owned by the album-level exclusion surface."""
    if album.get("inventory_status") == "missing":
        return _missing_album_reasons(album)
    reasons: list[str] = []
    ignored_repair_keys = set(album.get("_ignored_repair_keys") or set())
    album_problem_identity = str(
        album.get("album_ref") or album.get("key") or ""
    )

    def add(reason: str | None) -> None:
        if (
            reason
            and reason not in reasons
            and not _problem_reason_is_ignored(
                ignored_repair_keys,
                album_problem_identity,
                reason,
                scope="album",
            )
        ):
            reasons.append(reason)

    tags_unreadable = _album_tags_unreadable(album)
    if not tags_unreadable:
        add(_cached_problematic_text_reason(album, "Artist", str(album.get("album_artist") or "")))
        add(_cached_problematic_text_reason(album, "Album", str(album.get("name") or "")))
        add(year_problem_reason(album.get("year")))
    if album.get("_cue_source_problem"):
        add("Invalid CUE")

    if album.get("spotify_cover_quota_exceeded"):
        add("Spotify cover search quota exceeded")

    if not album.get("cover_path"):
        if not tags_unreadable:
            add("Missing cover art")
    else:
        width = _coerce_int(album.get("local_cover_width"))
        height = _coerce_int(album.get("local_cover_height"))
        if width > 0 and height > 0 and (width < 600 or height < 600):
            add("Poor art quality")

    if album.get("has_duplicate_files"):
        add("Duplicate files")
        if len({rating for rating in duplicate_copy_ratings(_listed_duplicate_sources(album)) if rating}) > 1:
            add("Different ratings")
    elif _album_in_multiple_folders(album):
        add(ALBUM_IN_MULTIPLE_FOLDERS_REASON)

    file_entries = [
        entry
        for entry in album.get("_file_entries") or []
        if isinstance(entry, dict)
    ]
    album_values = {
        str(entry.get("album") or "").strip().casefold()
        for entry in file_entries
        if str(entry.get("album") or "").strip()
    }
    artist_values = {
        str(entry.get("album_artist") or "").strip().casefold()
        for entry in file_entries
        if str(entry.get("album_artist") or "").strip()
    }
    valid_years = {
        int(entry.get("year"))
        for entry in file_entries
        if str(entry.get("year") or "").strip().isdigit()
    }
    raw_years = {
        str(entry.get("year") or "").strip()
        for entry in file_entries
        if str(entry.get("year") or "").strip()
    }
    if len(album_values) > 1:
        add("Album name mismatch")
    if len(artist_values) > 1 and not bool(album.get("is_compilation")):
        add("Album artist mismatch")
    if _album_artist_differs_from_track_artist(album):
        add(ALBUM_ARTIST_TRACK_ARTIST_REASON)
    if len(valid_years) > 1:
        add("Year mismatch")
    elif len(raw_years) > 1 and not valid_years:
        add("Inconsistent year")
    if _album_file_year_mismatch(album):
        add("Year mismatch")
    return reasons


def _problematic_album_reason_display(
    album: Mapping[str, object],
    reason: str,
) -> str:
    """Explain album tag problems without changing their canonical identity."""
    tag_candidates = (
        (
            "Album",
            album.get("name"),
            _cached_problematic_text_reason(
                album,
                "Album",
                str(album.get("name") or ""),
            ),
        ),
        (
            "Artist",
            album.get("album_artist"),
            _cached_problematic_text_reason(
                album,
                "Artist",
                str(album.get("album_artist") or ""),
            ),
        ),
        ("Year", album.get("year"), year_problem_reason(album.get("year"))),
    )
    for field, value, candidate_reason in tag_candidates:
        if candidate_reason == reason:
            return f'{reason} ("{str(value or "").strip()}" in {field})'
    return reason


def _text_problem_reason_fast(
    label: str,
    value: str,
    *,
    detect_encoding: bool = True,
) -> str | None:
    normalized_value = str(value or "")
    return text_problem_reason(
        label,
        normalized_value,
        detect_encoding=detect_encoding and not normalized_value.isascii(),
    )


def _cached_problematic_text_reason(
    album: Mapping[str, object],
    label: str,
    value: str,
    *,
    detect_encoding: bool = True,
) -> str | None:
    cache = album.setdefault("_text_problem_reason_cache", {}) if isinstance(album, dict) else {}
    cache_key = (label, value, detect_encoding)
    if cache_key not in cache:
        cache[cache_key] = _text_problem_reason_fast(
            label,
            value,
            detect_encoding=detect_encoding,
        )
    return cache[cache_key]


def _track_number_problem(value: object) -> str | None:
    if value in (None, ""):
        return "Missing track number"
    try:
        if int(value) <= 0:
            return "Invalid track number"
    except Exception:
        return "Invalid track number"
    return None


def _positive_track_number(value: object) -> int | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _leading_filename_track_number(path: object) -> int | None:
    filename = Path(str(path or "")).name
    match = re.match(r"^(\d+)(?:\.|\s*-\s*)", filename)
    if match is None:
        return None
    return _positive_track_number(match.group(1))


def _effective_track_order_number(
    track: Mapping[str, object],
    file_entry: Mapping[str, object],
) -> int | None:
    return (
        _positive_track_number(track.get("track_number"))
        or _positive_track_number(file_entry.get("track_number"))
        or _leading_filename_track_number(
            track.get("path") or file_entry.get("path")
        )
    )


def _has_incomplete_track_order(album: Mapping[str, object]) -> bool:
    return bool(_track_order_issues(album))


def _track_order_issue_reason(issue: Mapping[str, object]) -> str:
    missing_numbers = ", ".join(
        str(number)
        for number in issue.get("missing_track_numbers") or []
    )
    return (
        "Incomplete track order: "
        f"Disc {issue.get('disc_number')} missing {missing_numbers}"
    )


def _track_order_issues(album: Mapping[str, object]) -> list[dict[str, object]]:
    if _is_problematic_loose_tracks_key(album.get("key")) or album.get("_incomplete_copy"):
        return []
    cached_issues = album.get("_track_order_issues")
    if isinstance(cached_issues, list):
        return cached_issues
    file_entries_by_path = {
        str(entry.get("path") or ""): entry
        for entry in album.get("_file_entries") or []
        if isinstance(entry, Mapping)
    }
    track_numbers_by_disc: dict[int, set[int]] = {}
    for track in album.get("tracks") or []:
        if not isinstance(track, Mapping):
            continue
        if normalize_exception_value(track.get("exception_type")):
            continue
        path = str(track.get("path") or "")
        file_entry = file_entries_by_path.get(path, {})
        effective_track_number = _effective_track_order_number(track, file_entry)
        if effective_track_number is None:
            continue
        disc_number = (
            _positive_track_number(track.get("disc_number"))
            or _positive_track_number(file_entry.get("disc_number"))
            or 1
        )
        track_numbers_by_disc.setdefault(disc_number, set()).add(
            effective_track_number
        )
    issues: list[dict[str, object]] = []
    for disc_number, track_numbers in sorted(track_numbers_by_disc.items()):
        if not track_numbers:
            continue
        missing_numbers = sorted(set(range(1, max(track_numbers) + 1)) - track_numbers)
        if missing_numbers:
            issues.append(
                {
                    "disc_number": disc_number,
                    "missing_track_numbers": missing_numbers,
                }
            )
    if isinstance(album, dict):
        album["_track_order_issues"] = issues
    return issues


def _coerce_int_or_default(value: object, default: int) -> int:
    try:
        return int(value or default)
    except (TypeError, ValueError):
        try:
            return int(float(value or default))
        except (TypeError, ValueError):
            return int(default)


def _problematic_encoding_repair_preview(
    album: Mapping[str, object],
    *,
    include_preview_rows: bool,
) -> dict[str, object]:
    cached_preview = album.get("_encoding_repair_preview_full")
    if isinstance(cached_preview, dict):
        if include_preview_rows:
            return cached_preview
        return {**cached_preview, "preview_rows": []}
    ignored_repair_keys = set(album.get("_ignored_repair_keys") or set())
    file_entries = [entry for entry in album.get("_file_entries") or [] if isinstance(entry, dict)]
    preview_rows: list[dict[str, object]] = []
    has_repairs = False
    raw_name = ""
    raw_album_artist = ""
    for entry in file_entries:
        path = str(entry.get("path") or "")
        if not raw_name:
            raw_name = str(entry.get("album") or "").strip()
        if not raw_album_artist:
            raw_album_artist = str(entry.get("album_artist") or "").strip()
        repair_values = (
            str(entry.get("album") or ""),
            str(entry.get("album_artist") or ""),
            str(entry.get("artist") or ""),
            str(entry.get("title") or ""),
        )
        repairs = (
            {}
            if entry.get("_text_mojibake_candidate") is False
            or all(value.isascii() for value in repair_values)
            else build_text_repairs_for_entry(entry)
        )
        for field_name, repaired in repairs.items():
            original = str(entry.get(field_name) or "").strip()
            if not original or f"{path}::{field_name}" in ignored_repair_keys:
                continue
            has_repairs = True
            preview_rows.append(
                {
                    "row_key": f"{path}::{field_name}",
                    "path": path,
                    "track_title": str(entry.get("title") or "").strip() or Path(path).stem,
                    "field": field_name,
                    "original": original,
                    "repaired": repaired,
                }
            )
    preview_rows.sort(
        key=lambda item: (
            str(item.get("track_title") or "").casefold(),
            str(item.get("field") or ""),
            str(item.get("original") or "").casefold(),
        )
    )
    result = {
        "has_repairs": bool(preview_rows) or has_repairs,
        "raw_name": raw_name or str(album.get("name") or ""),
        "raw_album_artist": raw_album_artist or str(album.get("album_artist") or ""),
        "preview_rows": preview_rows,
    }
    if isinstance(album, dict):
        album["_encoding_repair_preview_full"] = result
    return result if include_preview_rows else {**result, "preview_rows": []}


def _physical_file_problem_reasons(entry: Mapping[str, object], good_copies: Mapping[str, object]) -> Iterable[str]:
    """``good_copies``: the album's ``_good_copy_pairs`` by broken file."""
    if _broken_file_sentence(entry):
        yield BROKEN_FILES_REASON
        if str(entry.get("path") or "") in good_copies:
            yield "Duplicate files"
    # A proven copy is a duplicate, whatever its folder holds (owner, 2026-11-24).
    proven_copy = entry.get("local_album_membership_problem") == _OUTSIDE_COPY_REASON
    if entry.get("_mixed_album_folder") is True and not proven_copy:
        yield "Mixed album metadata in one folder"
    if entry.get("_file_identity_alias") is True:
        yield FILE_IDENTITY_ALIAS_REASON
    if _file_tags_unreadable(entry):
        return  # the rest judges tags; this file's could not be read
    label = current_membership_label(entry.get("local_album_membership_problem"))
    if label and label != KEPT_LOOSE_LABEL:
        yield label
    if reviewable_edition_title(entry.get("album"), entry.get("edition")):
        yield "Edition descriptor in album name"
    yield from _text_correction_problem_reasons(entry.get("text_corrections"))


def _text_correction_problem_reasons(corrections: object) -> Iterable[str]:
    """Problems the app corrects for display but the tags still carry."""
    for field, correction in (corrections.items() if isinstance(corrections, Mapping) else ()):
        yield text_correction_reason(field, correction.get("kind") if isinstance(correction, Mapping) else None)


def problematic_detail_folders(detail: Mapping[str, object]) -> dict[str, list[str]]:
    """The folders an open Problematic Files entry names, from its own payload (owner, 2026-11-25, round 12):
    one list of every unique folder of the entry's tracks and, with a duplicate problem, of its duplicate
    sources, once each. Paths are private: callers add these only for path readers."""
    from music_app.services.library import _track_album_container

    paths = [track.get("path") for track in detail.get("tracks") or [] if isinstance(track, Mapping)]
    paths += [row.get("path") for row in detail.get("track_problem_rows") or [] if isinstance(row, Mapping)]
    if set(detail.get("problem_reasons") or ()) & {_OUTSIDE_COPY_REASON, "Duplicate files"}:
        paths += [
            track.get("path")
            for source in detail.get("duplicate_sources") or () if isinstance(source, Mapping)
            for track in source.get("tracks") or () if isinstance(track, Mapping)
        ]
    unique: dict[str, str] = {}
    for path in paths:
        if folder := _track_album_container(str(path or "")):
            unique.setdefault(normcase(folder), folder)
    return {"album_folders": sorted(unique.values(), key=str.casefold)}


def _album_problem_tracks(
    album: Mapping[str, object], entries: list[dict[str, object]],
) -> dict[str, list[tuple[str, str]]]:
    """The tracks that carry an album-level problem, where the files say which (owner, 2026-11-24): an
    open entry lists them in its per-track table, as Incomplete track order lists its tracks."""
    tracks: dict[str, list[tuple[str, str]]] = {}

    def mark(paths: Iterable[str], reason: str, field: str) -> None:
        for path in paths:
            tracks.setdefault(path, []).append((reason, field))

    def differing_from_album(field: str, album_value: object) -> list[str]:
        # The files whose tag differs from the album's own value; none when no file carries that value.
        values = {str(entry.get(field) or "").strip().casefold() for entry in entries}
        values.discard("")
        reference = str(album_value or "").strip().casefold()
        if len(values) < 2 or reference not in values:
            return []
        return [str(entry.get("path") or "") for entry in entries
                if str(entry.get(field) or "").strip().casefold() not in ("", reference)]

    mark(differing_from_album("album", album.get("name")), "Album name mismatch", "album")
    if not album.get("is_compilation"):
        mark(differing_from_album("album_artist", album.get("album_artist")), "Album artist mismatch", "album_artist")
    if _album_artist_differs_from_track_artist(album):
        mark((str(entry.get("path") or "") for entry in entries), ALBUM_ARTIST_TRACK_ARTIST_REASON, "album_artist")
    if album.get("has_duplicate_files"):
        counts = album.get("_duplicate_file_counts") or {}
        key_counts = Counter(str(track.get("key") or "") for track in album.get("tracks") or []
                             if isinstance(track, Mapping))
        repeated = {key for key, count in key_counts.items() if key and count > 1}
        mark((str(track.get("path") or "") for track in album.get("tracks") or []
              if isinstance(track, Mapping) and (str(track.get("key") or "") in repeated
                                                 or _coerce_int(counts.get(track.get("path"))) > 1)),
             "Duplicate files", "duplicate")
    return tracks


def _iter_problematic_track_reasons(
    album: Mapping[str, object],
    *,
    track_order_issues: list[dict[str, object]],
    include_repair_metadata: bool,
) -> Iterable[tuple[str, str, list[str], dict[str, str] | None]]:
    ignored_repair_keys = set(album.get("_ignored_repair_keys") or set())
    album_problem_identity = str(album.get("album_ref") or album.get("key") or "")
    album_year = _normalized_problem_year(album.get("year"))
    include_complete_repair_scope = bool(track_order_issues)
    track_order_issue_by_disc = {
        int(issue["disc_number"]): issue
        for issue in track_order_issues
    }
    tracks_by_path = {
        str(track.get("path") or ""): track
        for track in album.get("tracks") or []
        if isinstance(track, Mapping) and str(track.get("path") or "")
    } if include_complete_repair_scope else {}
    entries_by_path = {
        str(entry.get("path") or ""): entry
        for entry in album.get("_file_entries") or []
        if isinstance(entry, dict) and str(entry.get("path") or "")
    }
    ordered_entries = [
        entries_by_path.pop(str(track.get("path") or ""))
        for track in album.get("tracks") or []
        if isinstance(track, Mapping)
        and str(track.get("path") or "") in entries_by_path
    ]
    ordered_entries.extend(
        sorted(
            entries_by_path.values(),
            key=lambda entry: str(entry.get("path") or "").casefold(),
        )
    )
    from music_app.services.album_local_membership import rejected_local_album_paths

    # The full physical scan preserves mixed-folder membership. Within this
    # album's diagnostic scope, also retain independently proven song copies.
    mixed_paths = {
        str(entry.get("path") or "") for entry in ordered_entries
        if entry.get("_mixed_album_folder") is True
    }
    duplicate_problem_by_path = (
        rejected_local_album_paths(ordered_entries) if mixed_paths else {}
    )
    album_problem_tracks = _album_problem_tracks(album, ordered_entries)
    good_copies = dict(_good_copy_pairs(album))
    for entry in ordered_entries:
        if not isinstance(entry, dict):
            continue
        path = str(entry.get("path") or "")
        if not path:
            continue
        reasons: list[str] = []
        reason_fields: dict[str, str] | None = {} if include_repair_metadata else None

        def add(reason: str | None, field: str) -> None:
            if (
                reason
                and reason not in reasons
                and not _problem_reason_is_ignored(
                    ignored_repair_keys,
                    album_problem_identity,
                    reason,
                    scope="album",
                )
                and not _problem_reason_is_ignored(
                    ignored_repair_keys,
                    path,
                    reason,
                    scope="file",
                    legacy_field=field,
                )
            ):
                reasons.append(reason)
                if reason_fields is not None:
                    reason_fields[reason] = field

        for reason in _physical_file_problem_reasons(entry, good_copies):
            add(reason, "problem-file")
        if _file_tags_unreadable(entry):
            if reasons:
                yield path, basename(path) or Path(path).name, reasons, reason_fields
            continue
        if path in mixed_paths and duplicate_problem_by_path.get(path) == "Duplicate track outside album folder":
            add("Duplicate track outside album folder", "problem-file")
        for reason, field in album_problem_tracks.get(path, ()):
            add(reason, field)
        for field_name, label in (
            ("album", "Album"),
            ("title", "Track title"),
            ("artist", "Track artist"),
            ("album_artist", "Album artist"),
        ):
            if f"{path}::{field_name}" in ignored_repair_keys:
                continue
            add(
                _cached_problematic_text_reason(album, label, str(entry.get(field_name) or "")),
                field_name,
            )
        if f"{path}::year" not in ignored_repair_keys:
            add(year_problem_reason(entry.get("year")), "year")
            file_year = _normalized_problem_year(entry.get("year"))
            if (
                album_year is not None
                and file_year is not None
                and file_year != album_year
            ):
                add("Year mismatch", "year")
        if f"{path}::track_number" not in ignored_repair_keys:
            add(_track_number_problem(entry.get("track_number")), "track_number")
        if include_complete_repair_scope:
            track = tracks_by_path.get(path, {})
            effective_disc_number = (
                _positive_track_number(track.get("disc_number"))
                or _positive_track_number(entry.get("disc_number"))
                or 1
            )
            issue = track_order_issue_by_disc.get(effective_disc_number)
            if issue is not None:
                add(_track_order_issue_reason(issue), "track_number")
        if not reasons and not include_complete_repair_scope:
            continue
        filename = basename(path)
        if filename in ("", "."):
            filename = Path(path).name
        yield path, filename, reasons, reason_fields


# The tag fields a row's problems concern, shown as its current values (owner, 2026-11-25).
_CURRENT_VALUE_LABELS = {
    "album_artist": "Album artist", "album": "Album", "year": "Year", "artist": "Artist", "title": "Title",
    "track_number": "Track number",
}
# What the mixed-folder rule compares (multi_album_folders._album_identity), and the release year.
_MIXED_FOLDER_FIELDS = ("album_artist", "album", "year")
_MIXED_REASON = "Mixed album metadata in one folder"


def _current_tag_value(entry: Mapping[str, object], field: str) -> object:
    if field == "album_artist":
        return entry.get("album_artist") or entry.get("artist") or None
    value = entry.get(field)
    return None if value in (None, "") else value


def _differing_fields(values: Iterable[Mapping[str, object]]) -> list[str]:
    values = list(values)
    return [field for field in _MIXED_FOLDER_FIELDS
            if len({" ".join(str(value.get(field) or "").casefold().split()) for value in values}) > 1]


def _mixed_entry_fields(
    album: Mapping[str, object], entries_by_path: Mapping[str, Mapping[str, object]],
) -> dict[str, list[str]]:
    """The fields that differ across each mixed folder: from the folder read the detail laid, else from
    the entry's own files (a loose folder group holds the whole folder)."""
    laid = album.get("_mixed_folder_fields")
    if isinstance(laid, Mapping) and laid:
        return {str(path): list(fields) for path, fields in laid.items()}
    mixed = [entry for entry in entries_by_path.values() if entry.get("_mixed_album_folder") is True
             or entry.get("local_album_membership_problem") == _MIXED_REASON]
    fields = _differing_fields({field: _current_tag_value(entry, field) for field in _MIXED_FOLDER_FIELDS}
                               for entry in mixed)
    return {str(entry.get("path") or ""): fields for entry in mixed}


def _problem_row_current_values(
    entry: Mapping[str, object], reasons: Iterable[str], reason_fields: Mapping[str, str],
    mixed_fields: Mapping[str, list[str]],
) -> list[dict[str, object]]:
    """A row's current tag values for the fields its problems concern; a mixed-folder row shows the
    fields that differ across its folder, or the compared identity when its folder read showed none."""
    fields: list[str] = []
    for reason in reasons:
        if reason == _MIXED_REASON:
            fields += mixed_fields.get(str(entry.get("path") or "")) or ["album_artist", "album"]
        elif reason == ALBUM_ARTIST_TRACK_ARTIST_REASON:
            fields += ["album_artist", "artist"]
        elif (field := reason_fields.get(reason)) in _CURRENT_VALUE_LABELS:
            fields.append(field)
    return [
        {"field": field, "label": _CURRENT_VALUE_LABELS[field], "value": _current_tag_value(entry, field)}
        for field in dict.fromkeys(fields)
    ]


_MIXED_FOLDER_PARENTS_SQL = """
    select files.private_path, files.library_root_id, __PARENT__ as physical_parent
    from library.local_track_files files
    where files.private_path = any(%(paths)s::text[]) and files.scan_cache_stale is false
"""
_MIXED_FOLDER_VALUES_SQL = """
    select folders.library_root_id, folders.physical_parent, files.private_path,
      files.metadata #>> '{scan_cache,file_entry,album}' as album,
      coalesce(nullif(files.metadata #>> '{scan_cache,file_entry,album_artist}', ''),
               files.metadata #>> '{scan_cache,file_entry,artist}') as album_artist,
      files.metadata #>> '{scan_cache,file_entry,year}' as year,
      files.metadata -> 'scan_cache' -> 'file_entry' as file_entry,
      tracks.album_id, tracks.track_key, tracks.title as track_title, tracks.track_number,
      albums.album_key, albums.title as album_title, albums.release_year as album_year,
      array(
        select ignored.repair_key from library.ignored_repairs ignored
        where ignored.library_id = tracks.library_id
          and ((ignored.repair_key ~ '::problem-album::[^:]+$'
                and nullif(ignored.metadata ->> 'album_key', '') = albums.album_key)
               or (ignored.repair_key !~ '::problem-album::[^:]+$'
                   and split_part(ignored.repair_key, '::', 1) = files.private_path))
      ) as ignored_repair_keys
    from unnest(%(roots)s::bigint[], %(parents)s::text[]) as folders(library_root_id, physical_parent)
    cross join lateral (
      select files.metadata, files.private_path, files.track_id
      from library.local_track_files files
      where files.library_root_id = folders.library_root_id
        and __FILE_PARENT__ = folders.physical_parent
        and files.scan_cache_stale is false
      offset 0
    ) files
    left join library.local_tracks tracks on tracks.id = files.track_id
    left join library.local_albums albums on albums.id = tracks.album_id
"""


def _mixed_folder_context(connection: Any, paths: list[str]) -> dict[str, object]:
    """The folders of ``paths``, read by folder (the 0088 physical-parent index), never the library: the fields
    that differ across each folder, by path, and every file of those folders with its own album and tags."""
    paths = sorted({path for path in paths if path})
    if not paths:
        return {"fields": {}, "files": []}
    parents = {
        str(row["private_path"]): (int(row["library_root_id"]), str(row["physical_parent"]))
        for row in map(_row_mapping, connection.execute(
            _MIXED_FOLDER_PARENTS_SQL.replace("__PARENT__", _physical_parent_sql("files.private_path")),
            {"paths": paths},
        ).fetchall())
    }
    folders = sorted(set(parents.values()))
    if not folders:
        return {"fields": {}, "files": []}
    values_by_folder: dict[tuple[int, str], list[dict[str, object]]] = {}
    for row in map(_row_mapping, connection.execute(
        _MIXED_FOLDER_VALUES_SQL.replace("__FILE_PARENT__", _physical_parent_sql("files.private_path")),
        {"roots": [root for root, _parent in folders], "parents": [parent for _root, parent in folders]},
    ).fetchall()):
        values_by_folder.setdefault((int(row["library_root_id"]), str(row["physical_parent"])), []).append(dict(row))
    fields_by_folder = {folder: _differing_fields(values) for folder, values in values_by_folder.items()}
    files = [value for values in values_by_folder.values() for value in values]
    fields = {path: fields_by_folder.get(folder, []) for path, folder in parents.items()}
    fields.update({
        str(value["private_path"]): fields_by_folder[folder]
        for folder, values in values_by_folder.items() for value in values if value.get("private_path")
    })
    return {"fields": fields, "files": files}


def _mixed_folder_neighbor_rows(album: Mapping[str, object]) -> list[dict[str, object]]:
    """The rows of the other albums in this entry's mixed folders (owner, 2026-11-25): each album's own
    problems, values and suggestions, after this entry's rows, from the folder read the detail laid."""
    own = {str(entry.get("path") or "") for entry in album.get("_file_entries") or () if isinstance(entry, Mapping)}
    groups: dict[str, list[Mapping[str, object]]] = {}
    for file in album.get("_mixed_folder_files") or ():
        path = str(file.get("private_path") or "")
        if path and path not in own:
            groups.setdefault(str(file.get("album_key") or ""), []).append(file)
    rows: list[dict[str, object]] = []
    for album_key, files in sorted(groups.items(), key=lambda item: str(item[1][0].get("album_title") or "").casefold()):
        entries = [{**_row_json_mapping(file.get("file_entry")), "path": str(file["private_path"]),
                    "_mixed_album_folder": True} for file in files]
        first = files[0]
        neighbor = {
            "key": album_key, "album_ref": album_key, "name": str(first.get("album_title") or first.get("album") or ""),
            "album_artist": str(first.get("album_artist") or ""), "year": first.get("album_year"),
            "tracks": [{"key": str(file.get("track_key") or ""), "path": str(file["private_path"]),
                        "title": str(file.get("track_title") or ""), "track_number": file.get("track_number")}
                       for file in files],
            "_file_entries": entries,
            "_ignored_repair_keys": {str(key) for file in files for key in file.get("ignored_repair_keys") or ()},
            "_mixed_folder_fields": album.get("_mixed_folder_fields") or {},
            "_text_problem_reason_cache": {},
        }
        from music_app.services.problem_suggestions import build_problem_suggestions

        titles = {str(file["private_path"]): file for file in files}
        entries_by_path = {entry["path"]: entry for entry in entries}
        aliases = album.get("_suggestion_aliases")
        for row in _problematic_track_problem_rows(neighbor):
            path = str(row.get("path") or "")
            file = titles.get(path, {})
            rows.append({**row, "album_key": album_key, "album_title": neighbor["name"],
                         "track_title": str(file.get("track_title") or ""), "track_number": file.get("track_number"),
                         # Shown beside the row; they are applied from that album's own entry.
                         "suggested_edits": [] if _file_tags_unreadable(entries_by_path.get(path) or {})
                         else build_problem_suggestions(path, entries_by_path.get(path) or {},
                                                        alias_to_canonical=aliases)})
    return rows


def _problematic_track_problem_rows(
    album: Mapping[str, object], *, include_repair_metadata: bool = True,
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    track_order_issues = _track_order_issues(album)
    entries_by_path = {
        str(entry.get("path") or ""): entry for entry in album.get("_file_entries") or () if isinstance(entry, Mapping)
    }
    mixed_fields = _mixed_entry_fields(album, entries_by_path) if include_repair_metadata else {}
    for path, filename, reasons, reason_fields in _iter_problematic_track_reasons(
        album,
        track_order_issues=track_order_issues,
        include_repair_metadata=include_repair_metadata,
    ):
        row = {"path": path, "filename": filename, "reasons": reasons}
        if reason_fields is not None:
            file_path = Path(path)
            row.update({
                "current_values": _problem_row_current_values(
                    entries_by_path.get(path) or {}, reasons, reason_fields, mixed_fields),
                **({"problem_sentence": _broken_file_sentence(entries_by_path.get(path) or {})}
                   if BROKEN_FILES_REASON in reasons else {}),
                "file_type": file_path.suffix.lstrip(".").upper(),
                "ignorable_reasons": [
                    {
                        "reason": reason,
                        "field": reason_fields[reason],
                        "path": path,
                        "row_key": _problem_identity_row_key(
                            path,
                            reason,
                            scope="file",
                        ),
                    }
                    for reason in reasons
                ],
            })
        rows.append(row)
    if track_order_issues:
        return rows
    return sorted(rows, key=lambda row: str(row.get("filename") or "").casefold())


# The app rating wins over a file's rating tag, so a differing tag is no problem (the tag stays readable as
# tag_album_rating).
RETIRED_FILE_RATING_REASON = "File rating mismatch"


def _problematic_filter_reason(value: object) -> str:
    """A problem reason as the filter names it (0368's library.problematic_filter_reason; the client's
    normalizeProblemFilterReason). Only here and in the client, a filter saved under a retired name
    asks for the one that replaced it, and one saved for the retired file rating reason is dropped."""
    reason = str(value or "").strip()
    if reason == "Inconsistent year" or reason.startswith("Year mismatch"):
        return "Year mismatch"
    if reason in musicbrainz_problem_labels.RETIRED_REASONS:
        return musicbrainz_problem_labels.RETIRED_REASONS[reason]
    if reason in _FORMER_BROKEN_FILES_REASONS:
        return BROKEN_FILES_REASON
    if reason == RETIRED_FILE_RATING_REASON:
        return ""
    return "Incomplete track order" if reason.startswith("Incomplete track order:") else reason


def _problematic_cursor_scope(needle: str, reasons: tuple[str, ...]) -> str:
    """What a filtered page's cursor is bound to: its query and its filter reasons."""
    return needle if not reasons else "\x1f".join((needle, *sorted(reasons)))


def _problematic_filter_reasons(reasons: Iterable[object]) -> list[str]:
    filter_reasons: list[str] = []
    for value in reasons:
        filter_reason = _problematic_filter_reason(value)
        if filter_reason and filter_reason not in filter_reasons:
            filter_reasons.append(filter_reason)
    return filter_reasons


def _problematic_summary_sort_key(item: Mapping[str, object]) -> tuple[str, str, str, str]:
    return (
        str(item.get("name") or "").lower(),
        str(item.get("album_artist") or "").lower(),
        str(item.get("year") or ""),
        str(item.get("key") or "").lower(),
    )


def _encode_problematic_page_cursor(
    sort_key: tuple[str, str, str, str],
    generation: int,
) -> str:
    raw = json.dumps(
        {"after": list(sort_key), "generation": int(generation)},
        separators=(",", ":"),
    ).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_problematic_page_cursor(cursor: str) -> tuple[tuple[str, str, str, str], int]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
        after = payload["after"]
        if not isinstance(after, list) or len(after) != 4:
            raise ValueError
        return tuple(str(value) for value in after), int(payload["generation"])
    except (ValueError, TypeError, KeyError, json.JSONDecodeError, UnicodeDecodeError, binascii.Error) as error:
        raise ValueError("Invalid Problematic Files page cursor.") from error


def _encode_problematic_search_cursor(
    sort_key: tuple[str, str, str, str],
    generation: int,
    needle: str,
) -> str:
    raw = json.dumps(
        {
            "after": list(sort_key),
            "generation": int(generation),
            "query": hashlib.sha256(needle.encode("utf-8")).hexdigest()[:16],
        },
        separators=(",", ":"),
    ).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_problematic_search_cursor(
    cursor: str,
    needle: str,
) -> tuple[tuple[str, str, str, str], int]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
        after = payload["after"]
        query_hash = hashlib.sha256(needle.encode("utf-8")).hexdigest()[:16]
        if (
            not isinstance(after, list)
            or len(after) != 4
            or payload.get("query") != query_hash
        ):
            raise ValueError
        return tuple(str(value) for value in after), int(payload["generation"])
    except (ValueError, TypeError, KeyError, json.JSONDecodeError, UnicodeDecodeError, binascii.Error) as error:
        raise ValueError("Invalid Problematic Files search cursor.") from error


def _problematic_filter_reason_types(items: Iterable[object]) -> list[str]:
    # Only problems the listed albums actually have (owner decision 2026-11-16): a type
    # no album has is never offered as a filter.
    reasons: list[object] = []
    for item in items:
        if isinstance(item, Mapping):
            reasons.extend(item.get("problem_reasons") or ())
    return sorted(_problematic_filter_reasons(reasons))


def _problematic_surviving_reasons(
    album: Mapping[str, object],
    *,
    album_scope_reasons: list[str] | None = None,
    track_problem_rows: list[dict[str, object]] | None = None,
) -> list[str]:
    """Return ordered distinct reasons that still have a visible scoped owner."""
    reasons: list[str] = []

    def add(reason: object) -> None:
        value = str(reason or "")
        if value and value not in reasons:
            reasons.append(value)

    for reason in (
        album_scope_reasons
        if album_scope_reasons is not None
        else _problematic_album_scope_reasons(album)
    ):
        add(reason)
    if track_problem_rows is not None:
        for row in track_problem_rows:
            for reason in row.get("reasons") or []:
                add(reason)
        return reasons

    track_order_issues = _track_order_issues(album)
    first_positions: dict[str, tuple[str, int, int]] = {}
    for row_index, (_, filename, row_reasons, _) in enumerate(_iter_problematic_track_reasons(
        album, track_order_issues=track_order_issues, include_repair_metadata=False,
    )):
        filename_key = "" if track_order_issues else filename.casefold()
        for reason_index, reason in enumerate(row_reasons):
            if reason in reasons:
                continue
            position = (filename_key, row_index, reason_index)
            previous = first_positions.get(reason)
            if previous is None or position < previous:
                first_positions[reason] = position
    # Match the stable detail-row order while sorting only distinct reasons.
    reasons.extend(sorted(first_positions, key=first_positions.__getitem__))
    return reasons


_PROBLEMATIC_OPTIONAL_SUMMARY_FIELDS = frozenset(
    {
        "cover_path",
        "cover_revision",
        "local_cover_width",
        "local_cover_height",
        "remote_cover_url",
        "remote_cover_thumbnail_url",
        "remote_cover_source",
        "remote_cover_source_label",
        "remote_cover_album_url",
        "remote_cover_width",
        "remote_cover_height",
        "year",
        "release_date",
        "edition",
        "album_rating",
        "cover_width",
        "cover_height",
        "raw_name",
        "raw_album_artist",
    }
)


def _problematic_summary_matches_query(album: Mapping[str, object], needle: str) -> bool:
    """The Problematic Files list filter (getFilteredProblematicAlbums), server side."""
    return needle in _problematic_summary_search_text(album)


def _problematic_summary_search_text(album: Mapping[str, object]) -> str:
    """The lowered text the list filter searches (also stored by the persisted index)."""
    haystack = [
        str(album.get(key) or "")
        for key in ("name", "raw_name", "album_artist", "raw_album_artist", "year")
    ]
    haystack.append(str(album.get("search_text") or ""))
    haystack += [str(track.get("title") or "") for track in album.get("tracks") or [] if isinstance(track, Mapping)]
    for row in album.get("repair_preview_rows") or []:
        if isinstance(row, Mapping):
            haystack += [str(row.get(key) or "") for key in ("track_title", "original", "repaired")]
    return "\n".join(haystack).lower()


# Cursors of pages read from the persisted index stay valid across its updates
# (keyset by sort key); in-memory generations never reach this value.
_PROBLEMATIC_INDEX_CURSOR_GENERATION = -1


_T = TypeVar("_T")


_LOCAL_LIBRARY_ID_SQL = """
    select libraries.id
    from app.bootstrap_owners owners
    join library.libraries libraries
      on libraries.owner_account_id = owners.account_id
     and libraries.name = 'Local Library'
     and libraries.library_kind = 'local'
    where owners.owner_key = 'local-bootstrap-owner'
    limit 1
"""


def _custom_collection_catalog_sql() -> str:
    # Same effective-exception rule as the Loose Tracks entries: an override that carries
    # exception_type wins (path match before track match, then lowest id); otherwise the
    # file's stored exception applies, with the override's name preferred.
    file_entry = "files.metadata #> '{scan_cache,file_entry}'"
    return f"""
        with overrides as (
          select files.id as file_id, overrides.override_payload,
                 overrides.track_key = files.private_path as by_path, overrides.id as override_id
          from library.exception_overrides overrides
          join library.local_track_files files
            on files.private_path = overrides.track_key and files.scan_cache_stale is false
          where overrides.library_id = ({_LOCAL_LIBRARY_ID_SQL})
          union all
          select files.id, overrides.override_payload, false, overrides.id
          from library.exception_overrides overrides
          join library.local_track_files files
            on files.track_id = overrides.track_id and files.scan_cache_stale is false
          where overrides.library_id = ({_LOCAL_LIBRARY_ID_SQL})
        ), effective_override as (
          select distinct on (file_id) file_id, override_payload
          from overrides
          order by file_id, by_path desc, override_id
        ), candidate_ids as (
          select file_id from effective_override
          union
          select files.id
          from library.local_track_files files
          where files.scan_cache_stale is false
            and coalesce(files.metadata #>> '{{scan_cache,file_entry,custom_collection_name}}', '') <> ''
        )
        select
          case when effective_override.override_payload ? 'exception_type'
            then effective_override.override_payload ->> 'custom_collection_name'
            else coalesce(nullif(effective_override.override_payload ->> 'custom_collection_name', ''),
                          {file_entry} ->> 'custom_collection_name')
          end as collection_name,
          case when effective_override.override_payload ? 'exception_type'
            then effective_override.override_payload ->> 'exception_type'
            else {file_entry} ->> 'exception_type'
          end as exception_type,
          coalesce(files.metadata ->> 'library_root_category', {file_entry} ->> 'library_root_category')
            as library_root_category,
          count(distinct files.track_id) as track_count
        from library.local_track_files files
        left join effective_override on effective_override.file_id = files.id
        -- An id array keeps this a primary-key lookup of the few candidates.
        where files.id = any(array(select file_id from candidate_ids))
        group by 1, 2, 3
    """


def _loose_track_catalog_totals(tracks: list[dict[str, object]]) -> dict[str, int]:
    """All Loose Tracks (owner 2026-11-16) and Interviews, a Loose Tracks category the tree lists beside the
    collections (owner 2026-11-21)."""
    return {
        "loose_tracks_count": len(tracks),
        "interviews_count": sum(
            1 for track in tracks if normalize_exception_value(track.get("exception_type")) == "Interview"
        ),
    }


def _path_file_type(path: object) -> str:
    filename = re.split(r"[\\/]", str(path or ""))[-1]
    _stem, separator, suffix = filename.rpartition(".")
    return suffix.upper() if separator and suffix else ""


def _problematic_album_summary_payload(
    album: Mapping[str, object],
    *,
    album_scope_reasons: list[str] | None = None,
    track_problem_rows: list[dict[str, object]] | None = None,
) -> dict[str, object] | None:
    resolved_track_problem_rows = (
        track_problem_rows
        if track_problem_rows is not None
        else _problematic_track_problem_rows(album, include_repair_metadata=False)
    )
    reasons = _problematic_surviving_reasons(
        album,
        album_scope_reasons=album_scope_reasons,
        track_problem_rows=resolved_track_problem_rows,
    )
    repair_preview = _problematic_encoding_repair_preview(album, include_preview_rows=False)
    # An exception (Interview, Non-album rarity, Custom Collection) is the owner's intent, not a problem: an album
    # is listed only for a real problem with a stated reason, or a repair (owner, 2026-11-30).
    if not reasons and not repair_preview["has_repairs"]:
        return None
    tracks = [
        {
            "path": str(track.get("path") or ""),
            "title": str(track.get("title") or ""),
        }
        for track in album.get("tracks") or []
        if isinstance(track, Mapping) and str(track.get("path") or "")
    ]
    problematic_track_paths = {
        str(row.get("path") or "") for row in resolved_track_problem_rows
    }
    payload = {
        "key": str(album.get("key") or ""),
        "name": str(album.get("name") or ""),
        "album_artist": str(album.get("album_artist") or ""),
        "loose_track_folder_path": str(
            album.get("loose_track_folder_path") or ""
        ),
        "loose_track_artist": str(album.get("loose_track_artist") or ""),
        "loose_track_album": str(album.get("loose_track_album") or ""),
        "artists": list(album.get("artists") or []),
        "is_compilation": bool(album.get("is_compilation")),
        "cover_path": album.get("cover_path") or None,
        "cover_revision": album.get("cover_revision") or None,
        "local_cover_width": album.get("local_cover_width"),
        "local_cover_height": album.get("local_cover_height"),
        "remote_cover_url": album.get("remote_cover_url"),
        "remote_cover_thumbnail_url": album.get("remote_cover_thumbnail_url"),
        "remote_cover_source": album.get("remote_cover_source"),
        "remote_cover_source_label": album.get("remote_cover_source_label"),
        "remote_cover_album_url": album.get("remote_cover_album_url"),
        "remote_cover_width": album.get("remote_cover_width"),
        "remote_cover_height": album.get("remote_cover_height"),
        "year": album.get("year"),
        "release_date": album.get("release_date"),
        "edition": album.get("edition"),
        "album_rating": _coerce_int(album.get("album_rating")),
        "problem_reasons": reasons,
        "issue_count": len(reasons),
        "cover_width": _coerce_int(album.get("local_cover_width")),
        "cover_height": _coerce_int(album.get("local_cover_height")),
        "has_encoding_repairs": bool(repair_preview.get("has_repairs")),
        "raw_name": repair_preview.get("raw_name"),
        "raw_album_artist": repair_preview.get("raw_album_artist"),
        "track_count": len(tracks),
        "track_paths": [str(track.get("path") or "") for track in tracks],
        "file_types": sorted(
            {
                file_type
                for track in tracks
                if (file_type := _path_file_type(track.get("path")))
            }
        ),
        "search_text": "\n".join(
            str(track.get("title") or "")
            for track in tracks
            if track.get("path") in problematic_track_paths
            and str(track.get("title") or "").strip()
        ),
        "detail_loaded": False,
    }
    if album.get("inventory_status") == "missing":
        payload["inventory_status"] = "missing"
        payload["missing_since"] = album.get("missing_since")
        payload["missing_reason"] = album.get("missing_reason")
        payload["track_paths"] = []
        payload["tracks"] = []
    return {
        key: value
        for key, value in payload.items()
        if key not in _PROBLEMATIC_OPTIONAL_SUMMARY_FIELDS
        or value not in (None, "", [])
    }


def _stray_copy_problem_rows(
    album: Mapping[str, object], track_problem_rows: list[dict[str, object]],
) -> list[dict[str, object]]:
    """SMALL-SOUNDTRACK-GUEST (owner, 2026-11-10): a guest copy kept off the gallery is listed in its owner's
    open entry, beside the owner's own tracks, as a duplicate file. Read from the entry's duplicate sources
    (keyed by the album's duplicate identities), never from the library."""
    if not album.get("has_duplicate_files"):
        return []
    listed = {str(row.get("path") or "") for row in track_problem_rows}
    listed.update(str(track.get("path") or "") for track in album.get("tracks") or () if isinstance(track, Mapping))
    rows: list[dict[str, object]] = []
    for source in album.get("duplicate_sources") or ():
        for track in (source.get("tracks") or ()) if isinstance(source, Mapping) else ():
            path = str(track.get("path") or "") if isinstance(track, Mapping) else ""
            if not path or not track.get("stray_copy") or path in listed:
                continue
            listed.add(path)
            rows.append({
                "path": path,
                "filename": Path(path).name,
                "reasons": ["Duplicate files"],
                "file_type": Path(path).suffix.lstrip(".").upper(),
                "ignorable_reasons": [{
                    "reason": "Duplicate files",
                    "field": "duplicate",
                    "path": path,
                    "row_key": _problem_identity_row_key(path, "Duplicate files", scope="file"),
                }],
            })
    return rows


def _problematic_album_detail_payload(album: Mapping[str, object]) -> dict[str, object] | None:
    from music_app.services.broken_file_copies import copy_sources
    from music_app.services.problem_suggestions import build_problem_suggestions

    duplicate_source_materializer = album.get("_duplicate_source_materializer")
    if callable(duplicate_source_materializer):
        album = {
            **album,
            "duplicate_sources": _duplicate_sources_for_projected_album(
                album,
                {"duplicate_sources": duplicate_source_materializer()},
            ),
        }
    album_scope_reasons = _problematic_album_scope_reasons(album)
    track_problem_rows = _problematic_track_problem_rows(album)
    summary = _problematic_album_summary_payload(
        album,
        album_scope_reasons=album_scope_reasons,
        track_problem_rows=track_problem_rows,
    )
    if summary is None:
        return None
    track_problem_rows = [*track_problem_rows, *_stray_copy_problem_rows(album, track_problem_rows)]
    repair_preview = _problematic_encoding_repair_preview(album, include_preview_rows=True)
    reasons = list(summary.get("problem_reasons") or [])
    album_problem_identity = str(
        album.get("album_ref") or album.get("key") or ""
    )
    detail = {
        **summary,
        "has_duplicate_files": bool(album.get("has_duplicate_files")),
        "duplicate_sources": [*(album.get("duplicate_sources") or []), *copy_sources(_good_copy_pairs(album))],
        "problem_reasons": reasons,
        "issue_count": len(reasons),
        "album_problem_rows": [
            ({
                "row_key": (
                    f"{album_problem_identity}::album-not-found"
                    if reason == musicbrainz_problem_labels.FILES_MISSING_REASON
                    else _problem_identity_row_key(
                        album_problem_identity,
                        reason,
                        scope="album",
                    )
                ),
                "album_key": str(
                    album.get("_persisted_album_key")
                    or album.get("key")
                    or ""
                ),
                "reason": reason,
                "display_reason": _problematic_album_reason_display(album, reason),
            } | ({"excludable": False} if reason == musicbrainz_problem_labels.FILES_MISSING_REASON else {}))
            for reason in album_scope_reasons
        ],
        "album_ref": str(album.get("album_ref") or album.get("key") or ""),
        "root_provenance": dict(_row_json_mapping(album.get("root_provenance"))),
        "tracks": list(album.get("tracks") or []),
        "repair_preview_rows": repair_preview.get("preview_rows", []),
        "suggested_edits": [
            proposal
            for entry in album.get("_file_entries", [])
            if isinstance(entry, dict) and not _file_tags_unreadable(entry)
            for proposal in build_problem_suggestions(str(entry.get("path") or ""), entry, alias_to_canonical=album.get("_suggestion_aliases"))
            if not _problem_reason_is_ignored(set(album.get("_ignored_repair_keys") or ()), proposal['path'], proposal['reason'], scope="file", legacy_field=proposal['field'])
            and not _problem_reason_is_ignored(set(album.get("_ignored_repair_keys") or ()), album_problem_identity, proposal['reason'], scope="album")
        ],
        "track_problem_rows": track_problem_rows,
        "folder_neighbor_rows": _mixed_folder_neighbor_rows(album),
        "folder_sources": (_album_folder_sources(album)
                           if ALBUM_IN_MULTIPLE_FOLDERS_REASON in album_scope_reasons else []),
        "track_order_issues": _track_order_issues(album),
        "problematic_track_paths": [
            str(row.get("path") or "")
            for row in track_problem_rows
        ],
        "separate_release_candidate": None,
        "detail_loaded": True,
        "persistence_backend": PERSISTENCE_BACKEND_POSTGRES,
        "persistence_seam": _LIBRARY_BROWSE_SEAM_ID,
        "view_data_source": _SOURCE_TELEMETRY,
    }
    if album.get("inventory_status") == "missing":
        detail["inventory_status"] = "missing"
        detail["missing_since"] = album.get("missing_since")
        detail["missing_reason"] = album.get("missing_reason")
        detail["tracks"] = []
        detail["problematic_track_paths"] = []
    return detail


def _legacy_album_problem_row_keys(
    album: Mapping[str, object],
    reason: str,
) -> set[str]:
    legacy_fields: set[str] = set()
    if _cached_problematic_text_reason(
        album,
        "Album",
        str(album.get("name") or ""),
    ) == reason:
        legacy_fields.add("album")
    if _cached_problematic_text_reason(
        album,
        "Artist",
        str(album.get("album_artist") or ""),
    ) == reason:
        legacy_fields.add("album_artist")
    if year_problem_reason(album.get("year")) == reason:
        legacy_fields.add("year")
    if not legacy_fields:
        return set()
    ignored_repair_keys = set(album.get("_ignored_repair_keys") or set())
    return {
        legacy_row_key
        for track in album.get("tracks") or []
        if isinstance(track, Mapping)
        and (path := str(track.get("path") or "").strip())
        for field_name in legacy_fields
        if (legacy_row_key := f"{path}::{field_name}") in ignored_repair_keys
    }


def _utility_rules_projection_payload(rows: list[object]) -> dict[str, object]:
    ignored_version_keys: set[str] = set()
    version_albums_by_key: dict[str, dict[str, object]] = {}
    problem_items_by_key: dict[str, dict[str, object]] = {}
    failed_ignores: list[dict[str, object]] = []
    for row in rows:
        row_payload = _row_mapping(row)
        if row_payload.get("source_kind") == "failed":
            failed_ignores.append({
                **_utility_problem_ignore_payload(row_payload),
                **{key: row_payload.get(key) for key in ("failure", "failure_kind", "failed_at")},
            })
            continue
        ignored_version_key = str(row_payload.get("ignored_version_key") or "").strip()
        if ignored_version_key:
            ignored_version_keys.add(ignored_version_key)
            if row_payload.get("album_id") is not None or str(row_payload.get("album_key") or "").strip():
                version_albums_by_key[ignored_version_key] = _utility_version_album_payload(row_payload)
        ignored_repair_key = str(row_payload.get("ignored_repair_key") or "").strip()
        if ignored_repair_key:
            problem_items_by_key[ignored_repair_key] = _utility_problem_ignore_payload(row_payload)

    version_albums = [
        version_albums_by_key.get(key)
        or fallback_version_album_payload(key)
        for key in sorted(ignored_version_keys)
    ]
    problem_ignores = [
        problem_items_by_key[key]
        for key in sorted(problem_items_by_key)
    ]
    album_problem_ignores = [
        item for item in problem_ignores if item.get("scope") == "album"
    ]
    file_problem_ignores = [
        item for item in problem_ignores if item.get("scope") == "file"
    ]
    return {
        "ok": True,
        "failed_ignored_repairs": failed_ignores,
        "rules": [
            {
                "key": "version-exceptions",
                "title": "Version exceptions",
                "description": "Albums that should not be counted as versions of another album with the same title.",
                "count": len(version_albums),
                "albums": version_albums,
            },
            {
                "key": "problem-ignores",
                "title": "Problem exclusions",
                "description": "Album or file problems excluded from Problematic Files.",
                "count": len(problem_ignores),
                "items": problem_ignores,
                "album_items": album_problem_ignores,
                "file_items": file_problem_ignores,
            },
        ],
        "ignored_version_keys": sorted(ignored_version_keys),
        "persistence_backend": PERSISTENCE_BACKEND_POSTGRES,
        "persistence_seam": _LIBRARY_BROWSE_SEAM_ID,
        "view_data_source": _SOURCE_TELEMETRY,
    }


def _utility_version_album_payload(row_payload: Mapping[str, object]) -> dict[str, object]:
    metadata = _row_json_mapping(row_payload.get("album_metadata"))
    artist_display = str(metadata.get("album_artist") or row_payload.get("artist_name") or "").strip()
    artists = metadata.get("artists")
    if not isinstance(artists, list):
        artists = [artist_display] if artist_display else []
    return {
        "key": str(row_payload.get("album_key") or row_payload.get("ignored_version_key") or ""),
        "album_ref": str(row_payload.get("album_key") or row_payload.get("ignored_version_key") or ""),
        "name": str(row_payload.get("album_title") or "").strip(),
        "album_artist": artist_display,
        "artists": [str(artist or "").strip() for artist in artists if str(artist or "").strip()],
        "cover_path": row_payload.get("album_cover_path"),
        "cover_revision": metadata.get("cover_revision"),
        "year": row_payload.get("album_release_year") or "",
        "release_date": metadata.get("release_date"),
        "edition": metadata.get("edition") or "",
        "album_rating": _coerce_int(metadata.get("album_rating")),
        "tracks": [],
    }


def _utility_problem_ignore_payload(row_payload: Mapping[str, object]) -> dict[str, object]:
    row_key = str(row_payload.get("ignored_repair_key") or "").strip()
    album_identity, album_marker, album_reason_code = row_key.rpartition(
        "::problem-album::"
    )
    file_identity, file_marker, file_reason_code = row_key.rpartition(
        "::problem-file::"
    )
    if album_marker:
        identity = album_identity
        structured_scope = "problem-album"
        reason_code = album_reason_code
        field = structured_scope
        scope = "album"
    elif file_marker:
        identity = file_identity
        structured_scope = "problem-file"
        reason_code = file_reason_code
        field = structured_scope
        scope = "file"
    else:
        identity, _, field = row_key.rpartition("::")
        structured_scope = ""
        reason_code = ""
        scope = "file"
    entry = _problematic_file_entry_from_row(row_payload)
    album_name = str(entry.get("album") or row_payload.get("album_title") or "").strip()
    artist_name = str(entry.get("album_artist") or entry.get("artist") or "").strip()
    alias_to_canonical = _row_json_mapping(row_payload.get("alias_to_canonical"))
    reason = ""
    if field == "year":
        reason = year_problem_reason(entry.get("year")) or ""
    elif field == "album_artist":
        reason = (
            artist_alias_problem_reason(entry.get("album_artist"), dict(alias_to_canonical))
            or _text_problem_reason_fast("Album artist", str(entry.get("album_artist") or ""))
            or ""
        )
    elif field == "artist":
        reason = _text_problem_reason_fast("Track artist", str(entry.get("artist") or "")) or ""
    elif field == "title":
        reason = _text_problem_reason_fast("Track title", str(entry.get("title") or "")) or ""
    elif field == "album":
        reason = _text_problem_reason_fast("Album", str(entry.get("album") or "")) or ""
    elif structured_scope.startswith("problem-"):
        reason = BROKEN_FILES_REASON if reason_code in _FORMER_BROKEN_FILES_CODES else (
            _PROBLEM_REASON_BY_IDENTITY_CODE.get(reason_code, "")
            or _decoded_problem_reason_identity(reason_code)
        )
        if not reason and reason_code.startswith("incomplete-track-order-disc-"):
            reason = "Incomplete track order"
    album_group_key = " :: ".join(
        part for part in [artist_name.strip(), album_name.strip()] if part
    ) or (identity if scope == "album" else str(Path(identity).parent))
    path = "" if scope == "album" else identity
    target_missing = (
        row_payload.get("album_id") is None if scope == "album" else not str(row_payload.get("file_private_path") or "")
    )
    if target_missing and scope == "file" and row_payload.get("rule_id") is not None:
        # Its path names no track of the library, so the track reference boundary could only send it as null:
        # it is keyed by its rule's id, which the Revert rule route reads back (problem_exclusions.rule_row_key).
        from music_app.services.problem_exclusions import rule_row_key

        row_key, path = rule_row_key(row_payload["rule_id"]), ""
    return {
        "row_key": row_key,
        "scope": scope,
        "path": path,
        "filename": Path(identity).name if scope == "file" else "",
        "field": field or "problem",
        "album": album_name,
        "artist": artist_name,
        "year": str(entry.get("year") or ""),
        "problem_reason": reason,
        "album_group_key": album_group_key,
        # Owner (11-24): the rule's album or file is no longer in the library, told by the same read's joins.
        "target_missing": target_missing,
        # The name kept with the rule, else (rules from before names were kept) the file's folder and
        # name, or the album's normalized key; never a name inferred for an old rule.
        "missing_name": (
            str(row_payload.get("rule_label") or "").strip()
            or (identity if scope == "album" else "/".join(part for part in (Path(identity).parent.name, Path(identity).name) if part))
        ) if target_missing else "",
    }


def _load_root_tree_projection(connection, view_state, *, allow_stale=False):
    """The first window of the scope's published artist tree, its album count and its artist count
    (``load_gallery_projection_sidebar``). A scope not yet published raises GalleryProjectionPending
    with the publication revision of the same snapshot; its owners (startup, scans, the watcher, saves) publish it,
    a request never does (6.5). With ``allow_stale``, as for the page, a header an edit has moved the generation past
    still answers until its owner republishes it."""
    from music_app.services.gallery_projection_postgres import gallery_projection_context, load_gallery_projection_sidebar

    context = gallery_projection_context(connection)
    tree = load_gallery_projection_sidebar(connection, view_state, context=context, allow_stale=allow_stale)
    if tree is None:
        raise GalleryProjectionPending(
            "Gallery is being prepared.", publication_revision=context["publication_revision"] if context else None)
    return tree


def _root_sidebar_view_state(query_params: Mapping[str, object] | None) -> dict[str, object]:
    params = query_params or {}
    gallery_scope = normalize_gallery_scope(params.get("gallery_scope"))
    return {
        "gallery_scope": gallery_scope,
        "gallery_display_mode": normalize_gallery_display_mode(
            params.get("gallery_display") or params.get("gallery_display_mode") or DEFAULT_GALLERY_DISPLAY_MODE,
        ),
        "gallery_scale_percent": normalize_gallery_scale_percent(
            params.get("gallery_scale_percent") or DEFAULT_GALLERY_SCALE_PERCENT,
        ),
        "visible_library_categories": normalize_visible_categories(
            _multi_values(params, "category"),
            gallery_scope,
        ),
    }


def _multi_values(params: Mapping[str, object], key: str) -> list[object]:
    getlist = getattr(params, "getlist", None)
    if callable(getlist):
        return list(getlist(key))
    value = params.get(key)
    if isinstance(value, (list, tuple, set)):
        return list(value)
    if value is None:
        return []
    return [value]


def _clone_query_params_mapping(params: Mapping[str, object]) -> dict[str, object]:
    keys = list(params.keys()) if hasattr(params, "keys") else []
    if not keys:
        return dict(params)
    cloned: dict[str, object] = {}
    for key in keys:
        values = _multi_values(params, str(key))
        if not values:
            continue
        cloned[str(key)] = values if len(values) > 1 else values[0]
    return cloned


def _artist_display_dedupe_key(value: object) -> str:
    from music_app.services.artist_sidebar import artist_display_dedupe_key

    return artist_display_dedupe_key(value) or str(value or "").strip().casefold()


def _artist_tree_display_value(value: object) -> str:
    raw_value = str(value or "").strip()
    deduplicated_members = deduplicate_repeated_album_artist_members(raw_value)
    return " / ".join(deduplicated_members) if deduplicated_members else raw_value


def _prefer_artist_display(candidate: str, existing: str) -> bool:
    candidate_key = (
        1 if candidate.islower() else 0,
        len(candidate),
        sum(1 for character in candidate if character.isupper()),
        candidate.casefold(),
    )
    existing_key = (
        1 if existing.islower() else 0,
        len(existing),
        sum(1 for character in existing if character.isupper()),
        existing.casefold(),
    )
    return candidate_key < existing_key


def _row_artist_identity(row_payload: Mapping[str, object]) -> str:
    artist_name = str(row_payload.get("artist_name") or "").strip()
    dedupe_key = _artist_display_dedupe_key(
        _artist_tree_display_value(artist_name)
    )
    return f"name:{dedupe_key}" if dedupe_key else ""


def _split_label_base_keys(artist: object) -> list[str]:
    """Identity keys of every local name a split group label ("Twin Name (Poland)",
    "Twin Name (US band, 1964-1975)") may have been made from; none for other names."""
    text = str(artist or "").strip()
    if not text.endswith(")"):
        return []
    return [
        local_inventory_identity_key(text[:index])
        for index in range(1, len(text))
        if text.startswith(" (", index)
    ]


def _selected_artist_query_keys(artists: list[str]) -> tuple[list[str], set[str], set[str]]:
    """The artist keys a selection query matches, the requested keys, and the local names
    added for split labels: a split group is addressed by its label, so its local name
    is loaded too and ``_selected_split_group_rows`` keeps only the label's albums."""
    requested = [local_inventory_identity_key(artist) for artist in artists]
    added = [
        key
        for artist in artists
        for key in _split_label_base_keys(artist)
        if key not in requested
    ]
    return requested + list(dict.fromkeys(added)), set(requested), set(added)


def _selected_split_group_rows(
    rows: list[object], requested_keys: set[str], added_keys: set[str],
) -> list[object]:
    """A split album answers only to its group label; its name's undecided albums only to
    the plain name, so "Twin Name", "Twin Name (Poland)" and "Twin Name (Spain)" stay apart.
    Rows of every artist MusicBrainz does not split pass unchanged. The trade-off of
    addressing groups by label: an old ``artist=Twin Name`` link (or a label that a later
    match renames) falls back like a link to a renamed artist, showing only what that
    name still holds."""
    def wanted(payload: Mapping[str, object]) -> bool:
        if payload.get("artist_group_label"):
            return local_inventory_identity_key(payload.get("artist_name")) in requested_keys
        return not added_keys or local_inventory_identity_key(payload.get("artist_name")) not in added_keys

    return [row for row in rows if wanted(_row_mapping(row))]


def _normalized_artist_aliases(alias_to_canonical: Mapping[str, object]) -> dict[str, object]:
    normalized: dict[str, object] = {}
    for alias, canonical in alias_to_canonical.items():
        normalized.setdefault(local_inventory_identity_key(alias), canonical)
    return normalized


def _canonical_artist_name(
    artist: object,
    alias_to_canonical: Mapping[str, object],
    *,
    normalized_alias_to_canonical: Mapping[str, object] | None = None,
) -> str:
    artist_name = str(artist or "").strip()
    canonical = alias_to_canonical.get(artist_name)
    if canonical is None:
        artist_key = local_inventory_identity_key(artist_name)
        normalized_aliases = normalized_alias_to_canonical
        if normalized_aliases is None:
            normalized_aliases = _normalized_artist_aliases(alias_to_canonical)
        canonical = normalized_aliases.get(artist_key, artist_name)
    return str(canonical or artist_name).strip()


def _relation_aliases_servable(relation_alias_maps: Mapping[str, object]) -> bool:
    """Whether browse may group artists with these alias maps.

    A complete projection marked stale (a watcher event or album move queued
    its rebuild) keeps serving its last published families until the
    background rebuild publishes the replacement; artists it does not know
    yet stay ungrouped. Only a missing or partial projection serves none.
    """
    return (
        not relation_alias_maps.get("projection_stale_reason")
        or relation_alias_maps.get("projection_structure_complete") is True
    )


def _servable_root_alias_to_canonical(
    relation_alias_maps: Mapping[str, object],
) -> Mapping[str, object]:
    if not _relation_aliases_servable(relation_alias_maps):
        return {}
    return _root_alias_view(relation_alias_maps)


class _RootBrowseAliasView(Mapping):
    """``_root_browse_alias_to_canonical`` of keyed alias maps, kept live as they grow."""

    def __init__(self, alias_to_canonical: Mapping[str, object]) -> None:
        self._source = alias_to_canonical

    def __getitem__(self, alias: str) -> object:
        from music_app.services.selected_artist_membership import collaboration_alias_of

        canonical = self._source[alias]
        if not str(alias or "").strip() or collaboration_alias_of(alias, canonical):
            raise KeyError(alias)
        return canonical

    def __iter__(self):
        from music_app.services.selected_artist_membership import collaboration_alias_of

        return (
            alias for alias, canonical in list(self._source.items())
            if str(alias or "").strip() and not collaboration_alias_of(alias, canonical)
        )

    def __len__(self) -> int:
        return sum(1 for _alias in self)


def _root_browse_alias_to_canonical(
    alias_to_canonical: Mapping[str, object],
) -> dict[str, object]:
    from music_app.services.selected_artist_membership import collaboration_alias_of

    return {
        str(alias or "").strip(): canonical
        for alias, canonical in alias_to_canonical.items()
        if str(alias or "").strip()
        and not collaboration_alias_of(alias, canonical)
    }


def _expanded_artist_names(
    artist: object,
    alias_to_canonical: Mapping[str, object],
    canonical_to_aliases: Mapping[str, object],
    *,
    normalized_alias_to_canonical: Mapping[str, object] | None = None,
) -> list[str]:
    canonical = _canonical_artist_name(
        artist, alias_to_canonical,
        normalized_alias_to_canonical=normalized_alias_to_canonical,
    )
    values = [canonical]
    aliases = canonical_to_aliases.get(canonical)
    if isinstance(aliases, (list, tuple, set)):
        values.extend(aliases)
    seen: set[str] = set()
    expanded: list[str] = []
    for value in values:
        text = str(value or "").strip()
        key = local_inventory_identity_key(text)
        if not text or key in seen:
            continue
        seen.add(key)
        expanded.append(text)
    return expanded


def _expanded_primary_artist_names(
    artist: object,
    alias_to_canonical: Mapping[str, object],
    canonical_to_aliases: Mapping[str, object],
) -> list[str]:
    from music_app.services.selected_artist_membership import collaboration_alias_of

    canonical = _canonical_artist_name(artist, alias_to_canonical)
    return [
        value
        for value in _expanded_artist_names(
            canonical,
            alias_to_canonical,
            canonical_to_aliases,
        )
        if value == canonical or not collaboration_alias_of(value, canonical)
    ]


def _expanded_artist_name_list(
    artists: Iterable[object],
    alias_to_canonical: Mapping[str, object],
    canonical_to_aliases: Mapping[str, object],
    *,
    normalized_alias_to_canonical: Mapping[str, object] | None = None,
) -> list[str]:
    values: list[str] = []
    seen: set[str] = set()
    normalized_aliases = normalized_alias_to_canonical
    for artist in artists:
        if normalized_aliases is None and alias_to_canonical.get(str(artist or "").strip()) is None:
            normalized_aliases = _normalized_artist_aliases(alias_to_canonical)
        for value in _expanded_artist_names(
            artist,
            alias_to_canonical,
            canonical_to_aliases,
            normalized_alias_to_canonical=normalized_aliases,
        ):
            key = local_inventory_identity_key(value)
            if key in seen:
                continue
            seen.add(key)
            values.append(value)
    return values


def _exact_projected_artist_match(
    query: object,
    alias_to_canonical: Mapping[str, object],
    canonical_to_aliases: Mapping[str, object],
    *,
    identity_to_canonical: Mapping[str, object] | None = None,
) -> str:
    requested = str(query or "").strip()
    requested_key = local_inventory_identity_key(requested)
    if not requested_key:
        return ""
    if isinstance(identity_to_canonical, Mapping):
        return str(identity_to_canonical.get(requested_key) or "").strip()
    for alias, canonical in alias_to_canonical.items():
        if local_inventory_identity_key(alias) == requested_key:
            return str(canonical or "").strip()
    for canonical, aliases in canonical_to_aliases.items():
        canonical_name = str(canonical or "").strip()
        if local_inventory_identity_key(canonical_name) == requested_key:
            return canonical_name
        if isinstance(aliases, (list, tuple, set)) and any(
            local_inventory_identity_key(alias) == requested_key for alias in aliases
        ):
            return canonical_name
    return ""


def _artist_identity_to_canonical(
    alias_to_canonical: Mapping[str, object],
    canonical_to_aliases: Mapping[str, object],
) -> dict[str, str]:
    identity_to_canonical: dict[str, str] = {}
    for alias, canonical in alias_to_canonical.items():
        identity_key = local_inventory_identity_key(alias)
        canonical_name = str(canonical or "").strip()
        if identity_key and canonical_name:
            identity_to_canonical.setdefault(identity_key, canonical_name)
    for canonical, aliases in canonical_to_aliases.items():
        canonical_name = str(canonical or "").strip()
        if not canonical_name:
            continue
        canonical_key = local_inventory_identity_key(canonical_name)
        if canonical_key:
            identity_to_canonical.setdefault(canonical_key, canonical_name)
        if not isinstance(aliases, (list, tuple, set)):
            continue
        for alias in aliases:
            identity_key = local_inventory_identity_key(alias)
            if identity_key:
                identity_to_canonical.setdefault(identity_key, canonical_name)
    return identity_to_canonical


def load_keyed_alias_maps(connection: Any, query: str = "") -> dict[str, object]:
    """The alias maps of a request, read by key (owner, 12-04): the names a search query can match now, and the
    names the request's rows, family and chips show as it loads them (``include_names``). A projection not
    proven current serves no aliases, as library.local_relation_views does (0312 retired the legacy copy).
    No request loads the whole maps (BI-18)."""
    from music_app.services.relation_projection_postgres import relation_projection_stale_reason
    from music_app.services.search_alias_maps import KeyedAliasMaps

    cursor = connection.execute(_relation_alias_maps_sql(include_sections=False))
    if callable(getattr(cursor, "fetchone", None)):
        status = _row_mapping(cursor.fetchone())
    else:
        status = _row_mapping(next(iter(getattr(cursor, "fetchall", list)() or []), None))
    current = status.get("projection_current") is True
    structure_complete = current or status.get("projection_structure_complete") is True
    maps = KeyedAliasMaps(connection, publication=status.get("relation_publication")) if current else None
    if maps is not None and query:
        maps.include_query(query)
    alias_to_canonical = maps.alias_to_canonical if maps is not None else {}
    canonical_to_aliases = maps.canonical_to_aliases if maps is not None else {}
    relation_views: dict[str, object] = {
        "alias_to_canonical": alias_to_canonical,
        "canonical_to_aliases": canonical_to_aliases,
    }
    if structure_complete:
        relation_views.update({
            "artists": [], "artists_sidebar": [],
        })
    return {
        "alias_to_canonical": alias_to_canonical,
        "canonical_to_aliases": canonical_to_aliases,
        "projection_stale_reason": relation_projection_stale_reason({
            "relation_views": relation_views,
            "relation_projection": _row_json_mapping(status.get("relation_projection")),
        }),
        "projection_structure_complete": structure_complete,
        "projection_snapshot_missing": status.get("projection_snapshot_missing") is True,
        **({"include_names": maps.include_names, "keyed_alias_maps": maps} if maps is not None else {}),
    }


def _root_alias_view(relation_alias_maps: Mapping[str, object]) -> Mapping[str, object]:
    """Root browse's alias map (collaboration-form aliases dropped) of ``relation_alias_maps``: a live view of
    keyed maps, which grow as the request loads rows; a derived copy of whole maps."""
    if callable(relation_alias_maps.get("include_names")):
        return _RootBrowseAliasView(relation_alias_maps["alias_to_canonical"])
    return _root_browse_alias_to_canonical(relation_alias_maps.get("alias_to_canonical") or {})


def _include_missing_album_artists(
    relation_alias_maps: Mapping[str, object], missing_albums: Iterable[Mapping[str, object]],
) -> None:
    include_alias_names(relation_alias_maps, {
        str(album.get("album_artist") or "").strip() for album in missing_albums
    } - {""})


def _with_alias_names(relation_alias_maps: Mapping[str, object] | None, rows: _T) -> _T:
    """``rows``, after keyed alias maps have read the names they show (whole maps already hold them)."""
    from music_app.services.search_alias_maps import row_artist_names

    if callable((relation_alias_maps or {}).get("include_names")):
        include_alias_names(relation_alias_maps, row_artist_names(
            _row_mapping(row) for row in [*(rows or []), *getattr(rows, "missing_album_rows", [])]
        ))
    return rows


def _canonicalize_artist_rows(
    rows: list[object],
    alias_to_canonical: Mapping[str, object],
) -> list[object]:
    normalized_alias_to_canonical: dict[str, object] | None = None
    canonical_rows: list[object] = []
    unfound_credit_ids: set[int] = set()
    for row in rows:
        payload = _row_mapping(row)
        if not payload:
            canonical_rows.append(row)
            continue
        featured_artists = payload.get("album_featured_artists")
        if isinstance(featured_artists, str):
            try:
                featured_artists = json.loads(featured_artists)
            except (TypeError, ValueError):
                featured_artists = None
        credited_payloads = [
            {**payload, **credit}
            for credit in featured_artists
            if isinstance(credit, Mapping)
        ] if isinstance(featured_artists, list) else []
        if credited_payloads and all(credit.get("found_by_search") is False for credit in credited_payloads):
            # Only the album itself matched and no artist owns it: it is found under its album artist.
            credited_payloads = []
        expanded_featured_artists = bool(credited_payloads)
        for credited_payload in credited_payloads or [payload]:
            artist_name = str(credited_payload.get("artist_name") or "").strip()
            if artist_name not in alias_to_canonical and normalized_alias_to_canonical is None:
                normalized_alias_to_canonical = {}
                for alias, canonical in alias_to_canonical.items():
                    normalized_alias_to_canonical.setdefault(
                        local_inventory_identity_key(alias),
                        canonical,
                    )
            canonical_name = _canonical_artist_name(
                artist_name,
                alias_to_canonical,
                normalized_alias_to_canonical=normalized_alias_to_canonical or {},
            )
            next_payload = dict(credited_payload)
            # This row now represents one credit. A delegated artist request
            # must not expand the album's other credits back into that scope.
            next_payload.pop("album_featured_artists", None)
            next_payload.setdefault("source_artist_id", credited_payload.get("artist_id"))
            next_payload["artist_name"] = canonical_name
            if expanded_featured_artists and canonical_name == artist_name:
                next_payload["sort_name"] = str(
                    credited_payload.get("artist_sort_name") or canonical_name
                )
            else:
                next_payload["artist_id"] = None
                next_payload["artist_sort_name"] = canonical_name.casefold()
                next_payload["sort_name"] = canonical_name.casefold()
            if next_payload.pop("found_by_search", None) is False:
                unfound_credit_ids.add(id(next_payload))
            canonical_rows.append(next_payload)
    # A split release is recognized by all its credits; only those the search matched are then results. One
    # matched only through its joint credit keeps the artists that credit folds into: the album is never lost.
    credited_rows = _suppress_split_release_composite_owner_rows(
        canonical_rows,
        alias_to_canonical=alias_to_canonical,
    )
    if not unfound_credit_ids:
        return credited_rows
    found_albums = {
        _row_mapping(row).get("album_id") for row in credited_rows if id(row) not in unfound_credit_ids
    }
    return [
        row
        for row in credited_rows
        if id(row) not in unfound_credit_ids or _row_mapping(row).get("album_id") not in found_albums
    ]


def _suppress_split_release_composite_owner_rows(
    rows: list[object],
    *,
    alias_to_canonical: Mapping[str, object],
    cooperative: bool = False,
) -> list[object]:
    rows_by_album: dict[tuple[str, object], list[object]] = {}
    for row in _paced(rows, cooperative):
        payload = _row_mapping(row)
        album_id = payload.get("album_id")
        album_key = str(payload.get("album_key") or "").strip()
        if album_id is not None:
            identity = ("id", album_id)
        elif album_key:
            identity = ("key", album_key)
        else:
            continue
        rows_by_album.setdefault(identity, []).append(row)

    suppressed_row_ids: set[int] = set()
    for album_rows in rows_by_album.values():
        track_artist_keys = {
            _artist_display_dedupe_key(str(payload.get("artist_name") or ""))
            for payload in map(_row_mapping, album_rows)
            if str(payload.get("featured_kind") or "").strip().casefold()
            == "featured_track_artist"
            and _artist_display_dedupe_key(str(payload.get("artist_name") or ""))
        }
        if len(track_artist_keys) < 2:
            continue
        for row in album_rows:
            payload = _row_mapping(row)
            if str(payload.get("featured_kind") or "").strip().casefold() != "owner":
                continue
            owner_name = str(payload.get("artist_name") or "").strip()
            owner_members = [
                _canonical_artist_name(member, alias_to_canonical)
                for member in re.split(r"\s+/\s+", owner_name)
                if member.strip()
            ]
            owner_member_keys = {
                _artist_display_dedupe_key(member)
                for member in owner_members
                if _artist_display_dedupe_key(member)
            }
            if len(owner_members) >= 2 and owner_member_keys == track_artist_keys:
                suppressed_row_ids.add(id(row))

    return [row for row in rows if id(row) not in suppressed_row_ids]


def _row_album_id_set(row_payload: Mapping[str, object]) -> set[object]:
    album_ids = row_payload.get("album_ids")
    if not isinstance(album_ids, (list, tuple, set)):
        return set()
    return {album_id for album_id in album_ids if album_id is not None}


def _album_identity_set(rows: Iterable[object]) -> set[object]:
    identities: set[object] = set()
    for row in rows:
        payload = _row_mapping(row)
        album_id = payload.get("album_id")
        album_key = str(payload.get("album_key") or "").strip()
        if album_id is not None:
            identities.add(("id", album_id))
        elif album_key:
            identities.add(("key", album_key))
    return identities


def _group_rows_by_artist_identity(rows: list[object]) -> list[tuple[str, list[object]]]:
    rows_by_artist: dict[str, list[object]] = {}
    artist_displays: dict[str, str] = {}
    artist_sort_values: dict[str, str] = {}

    for row in rows:
        row_payload = _row_mapping(row)
        artist_display = str(row_payload.get("artist_name") or "").strip()
        if not artist_display:
            continue
        artist_identity = _row_artist_identity(row_payload)
        if not artist_identity:
            continue
        rows_by_artist.setdefault(artist_identity, []).append(row)
        existing_display = artist_displays.get(artist_identity, "")
        if not existing_display or _prefer_artist_display(artist_display, existing_display):
            artist_displays[artist_identity] = artist_display
        sort_value = str(
            row_payload.get("artist_sort_name")
            or row_payload.get("sort_name")
            or artist_display
            or ""
        ).strip()
        existing_sort = artist_sort_values.get(artist_identity, "")
        if sort_value and (not existing_sort or _prefer_artist_display(sort_value, existing_sort)):
            artist_sort_values[artist_identity] = sort_value

    ordered_artist_ids = sorted(
        rows_by_artist,
        key=lambda artist_identity: (
            artist_collation_key(
                artist_sort_values.get(
                    artist_identity,
                    artist_displays.get(artist_identity, artist_identity),
                )
            ),
            artist_collation_key(
                artist_displays.get(artist_identity, artist_identity)
            ),
        ),
    )
    return [
        (artist_displays.get(artist_identity, ""), rows_by_artist[artist_identity])
        for artist_identity in ordered_artist_ids
    ]


def _root_sidebar_params(view_state: Mapping[str, object]) -> dict[str, object]:
    visible_categories = [
        str(category or "").strip()
        for category in list(view_state.get("visible_library_categories") or [])
        if str(category or "").strip()
    ]
    all_categories = ["main_library", "hoard", "new_arrivals"]
    filter_categories = [] if visible_categories == all_categories else visible_categories
    return {
        "category_count": len(filter_categories),
        "visible_categories": filter_categories,
    }


def _build_search_filter_state() -> dict[str, object]:
    from music_app.services.view_search import build_search_filter_state

    return build_search_filter_state()


def _build_search_filter_contract() -> dict[str, object]:
    from music_app.services.view_search import build_search_filter_contract

    return build_search_filter_contract()


def _build_search_query_contract() -> dict[str, object]:
    from music_app.services.view_search import build_search_query_contract

    return build_search_query_contract()


def _selected_artist_family_context_from_state(
    selected_artist: str,
    *,
    config: dict[str, object],
    connect: Callable[[str], Any] | None = None,
    alias_to_canonical: Mapping[str, object] | None = None,
    canonical_to_aliases: Mapping[str, object] | None = None,
    connection: Any | None = None,
    include_alias_names: Callable[[Iterable[object]], None] | None = None,
) -> dict[str, object]:
    artist = str(selected_artist or "").strip()
    if not artist:
        return {
            "family_artists": [],
            "relation_views": {},
            "alias_to_canonical": {},
            "canonical_to_aliases": {},
        }
    artist_family_postgres = __import__(
        "music_app.services.artist_family_postgres",
        fromlist=["load_selected_artist_family_projection"],
    )
    projection_artist = _canonical_artist_name(
        artist,
        alias_to_canonical or {},
    )
    postgres_family_projection = artist_family_postgres.load_selected_artist_family_projection(
        config,
        projection_artist,
        connect=connect,
        connection=connection,
        include_alias_maps=alias_to_canonical is None or canonical_to_aliases is None,
        alias_names=tuple((canonical_to_aliases or {}).get(projection_artist, ())),
    )
    postgres_alias_to_canonical = {
        str(alias or "").strip(): str(canonical or "").strip()
        for alias, canonical in dict(postgres_family_projection.get("alias_to_canonical") or {}).items()
        if str(alias or "").strip() and str(canonical or "").strip()
    }
    postgres_canonical_to_aliases = {
        str(canonical or "").strip(): [
            str(alias or "").strip()
            for alias in list(aliases or [])
            if str(alias or "").strip()
        ]
        for canonical, aliases in dict(postgres_family_projection.get("canonical_to_aliases") or {}).items()
        if str(canonical or "").strip()
    }
    # Caller maps are already normalized; copying the complete projection blocks search.
    effective_alias_to_canonical = (
        alias_to_canonical
        if alias_to_canonical is not None
        else postgres_alias_to_canonical
    )
    effective_canonical_to_aliases = (
        canonical_to_aliases
        if canonical_to_aliases is not None
        else postgres_canonical_to_aliases
    )
    postgres_family_artists = list(postgres_family_projection.get("family_artists") or [])
    if include_alias_names is not None:
        # Keyed alias maps read the family's names before anything groups them.
        include_alias_names([artist, projection_artist, *postgres_family_artists])
    postgres_projection_loaded = bool(postgres_family_projection.get("loaded"))
    family_artists = (
        _membership_selected_artist_family_artists(
            artist,
            postgres_family_artists,
            effective_canonical_to_aliases,
            effective_alias_to_canonical,
        )
        if postgres_projection_loaded and postgres_family_artists
        else []
    )
    return {
        "family_artists": family_artists,
        "relation_views": {},
        "alias_to_canonical": effective_alias_to_canonical,
        "canonical_to_aliases": effective_canonical_to_aliases,
        "family": postgres_family_projection.get("family"),
    }


def _queue_display_cover_variants_for_groups(
    config: Mapping[str, object] | None,
    artist_groups: list[dict[str, object]] | None,
    *,
    limit: int = _DISPLAY_COVER_QUEUE_LIMIT,
    priority: str = "background",
) -> None:
    if not isinstance(config, Mapping) or config.get("SHARED_LIBRARY_BROWSE_ONLY") is True:
        return
    remaining = max(0, int(limit or 0))
    if remaining <= 0:
        return
    try:
        from music_app.services.covers import (
            display_cover_variant_cache_root,
            display_variant_awaits_relocation,
            normalize_cover_variant_revision,
            queue_cover_display_variant_generation,
        )
    except Exception:
        return

    priority_options = (
        {}
        if str(priority or "").strip().casefold() == "background"
        else {"priority": priority}
    )
    # A running preview move may still hold a preview in its source root.
    storage_policy = config.get("_GENERATED_PREVIEW_STORAGE_POLICY")
    seen_cover_paths: set[str] = set()
    for group in list(artist_groups or []):
        if not isinstance(group, Mapping):
            continue
        for album in list(group.get("albums") or []):
            if remaining <= 0:
                return
            if not isinstance(album, Mapping):
                continue
            cover_path = str(album.get("cover_path") or "").strip()
            if not cover_path or cover_path in seen_cover_paths:
                continue
            seen_cover_paths.add(cover_path)
            try:
                source_path = Path(cover_path)
                cover_revision = normalize_cover_variant_revision(album.get("cover_revision"))
                revision_options = (
                    {"revision": cover_revision} if cover_revision else {}
                )
                preview_policy = storage_policy
                if not display_variant_awaits_relocation(
                    source_path,
                    storage_policy=preview_policy,
                    max_size=_DISPLAY_COVER_VARIANT_SIZE,
                    revision=cover_revision or None,
                ):
                    inventory_options = {}
                    recorder = config.get("_GENERATED_PREVIEW_INVENTORY_QUEUE")
                    if recorder is not None and preview_policy is not None:
                        inventory_options["on_published"] = recorder
                    queue_cover_display_variant_generation(
                        source_path,
                        cache_root=display_cover_variant_cache_root(
                            source_path,
                            data_dir=config.get("DATA_DIR"),
                            storage_policy=preview_policy,
                        ),
                        max_size=_DISPLAY_COVER_VARIANT_SIZE,
                        **revision_options,
                        **priority_options,
                        **inventory_options,
                    )
            except Exception:
                continue
            remaining -= 1


def _selected_artist_primary_groups(
    selected_artist: str,
    albums: list[dict[str, object]],
    *,
    use_preview_albums: bool,
    alias_to_canonical: dict[str, str],
    canonical_to_aliases: dict[str, list[str]],
    artist_musicbrainz: dict[str, object] | None = None,
) -> list[dict[str, object]]:
    if not selected_artist or not albums:
        return []
    primary_artist_group = {
        "artist": selected_artist,
        "artist_display": _artist_tree_display_value(selected_artist),
        "albums": albums,
        "sections": [] if use_preview_albums else _selected_artist_sections(albums),
    }
    artist_musicbrainz = artist_musicbrainz or _artist_group_musicbrainz_projection(
        [(album.get("album_artist"), album.get("artist_musicbrainz")) for album in albums],
        artist=selected_artist,
    )
    if artist_musicbrainz is not None:
        primary_artist_group["artist_musicbrainz"] = artist_musicbrainz
    return _decorate_selected_artist_group_payloads(
        [primary_artist_group],
        alias_to_canonical=alias_to_canonical,
        canonical_to_aliases=canonical_to_aliases,
    )


def _selected_artist_groups_from_existing_groups(
    selected_artist: str,
    artist_groups: list[dict[str, object]],
    *,
    alias_to_canonical: dict[str, str],
    canonical_to_aliases: dict[str, list[str]],
) -> list[dict[str, object]]:
    target_key = _artist_display_dedupe_key(selected_artist)
    primary_groups = [
        dict(group)
        for group in list(artist_groups or [])
        if _artist_display_dedupe_key(str(group.get("artist") or "").strip()) == target_key
    ]
    return _decorate_selected_artist_group_payloads(
        primary_groups,
        alias_to_canonical=alias_to_canonical,
        canonical_to_aliases=canonical_to_aliases,
    )


def _selected_artist_family_groups_from_preview_rows(
    family_artists: list[str],
    rows: list[object],
    *,
    alias_to_canonical: dict[str, str],
    canonical_to_aliases: dict[str, list[str]],
    album_lineups: Mapping[str, str] | None = None,
) -> list[dict[str, object]]:
    from music_app.services.selected_artist_membership import cached_album_matches_group_artist

    normalized_family_artists = [str(artist or "").strip() for artist in family_artists if str(artist or "").strip()]
    if not normalized_family_artists or not rows:
        return []
    # The album's own lineup decides whether a band's member is on it (0625): an album without them is no album
    # of theirs. The band's card says how many are left out and how many nobody can tell.
    lineups = album_lineups or {}
    family_album_payloads = [
        payload for payload in _root_album_browse_album_payloads(rows, "", include_artist_members=True)
        if lineups.get(str(payload.get("key") or "")) != "not_on"
    ]
    if not family_album_payloads:
        return []
    payloads_by_key = {
        str(payload.get("key") or payload.get("album_ref") or "").strip(): payload
        for payload in family_album_payloads
        if str(payload.get("key") or payload.get("album_ref") or "").strip()
    }
    album_objects = [
        SimpleNamespace(**payload)
        for payload in family_album_payloads
        if str(payload.get("key") or payload.get("album_ref") or "").strip()
    ]
    match_cache: dict[tuple[str, str], object] = {}
    family_artist_groups = _membership_build_artist_membership_groups(
        album_objects,
        normalized_family_artists,
        alias_to_canonical,
        canonical_to_aliases,
        exact_group_matches=True,
        matches_group_artist_for_album=lambda album, artist: cached_album_matches_group_artist(
            album, artist, alias_to_canonical, match_cache,
        ),
        album_serializer=lambda album: dict(payloads_by_key.get(str(getattr(album, "key", "") or "").strip(), {})),
    )
    family_artist_groups = _membership_merge_duplicate_artist_groups(family_artist_groups)
    family_artist_groups = _restore_selected_artist_family_group_labels(
        family_artist_groups,
        normalized_family_artists,
        alias_to_canonical=alias_to_canonical,
    )
    _attach_family_group_musicbrainz_projections(family_artist_groups, rows, alias_to_canonical)
    return _expose_selected_artist_family_group_filter_variations(
        _decorate_selected_artist_group_payloads(
            family_artist_groups,
            alias_to_canonical=alias_to_canonical,
            canonical_to_aliases=canonical_to_aliases,
        ),
        alias_to_canonical,
        normalized_family_artists,
    )


def _attach_family_group_musicbrainz_projections(
    family_artist_groups: list[dict[str, object]],
    rows: list[object],
    alias_to_canonical: Mapping[str, str],
) -> None:
    """Give each family member the same MusicBrainz projection a primary group gets."""
    normalized_aliases = _normalized_artist_aliases(alias_to_canonical)

    def canonical_key(name: object) -> str:
        return local_inventory_identity_key(_canonical_artist_name(
            str(name or "").strip(), alias_to_canonical, normalized_alias_to_canonical=normalized_aliases,
        ))

    projections_by_artist: dict[str, list[tuple[object, object]]] = {}
    for row in rows:
        payload = _row_mapping(row)
        projections_by_artist.setdefault(canonical_key(payload.get("artist_name")), []).append(
            (payload.get("artist_name"), _artist_musicbrainz_projection(payload))
        )
    for group in family_artist_groups:
        artist = str(group.get("artist") or "").strip()
        artist_musicbrainz = _artist_group_musicbrainz_projection(
            projections_by_artist.get(canonical_key(artist), []), artist=artist,
        )
        if artist_musicbrainz is not None:
            group["artist_musicbrainz"] = artist_musicbrainz


def _restore_selected_artist_family_group_labels(
    family_artist_groups: list[dict[str, object]],
    family_artists: list[str],
    *,
    alias_to_canonical: Mapping[str, str] | None = None,
) -> list[dict[str, object]]:
    from music_app.services.selected_artist_membership import collaboration_alias_of

    preferred_by_key = {
        _artist_display_dedupe_key(artist): artist
        for artist in family_artists
        if _artist_display_dedupe_key(artist)
    }
    restored_groups: list[dict[str, object]] = []
    for group in family_artist_groups:
        group_artist = str(group.get("artist") or "").strip()
        canonical_group_artist = str(
            (alias_to_canonical or {}).get(group_artist, group_artist) or ""
        ).strip()
        preferred_artist = preferred_by_key.get(
            _artist_display_dedupe_key(canonical_group_artist)
        )
        if not preferred_artist:
            restored_groups.append(group)
            continue
        if (
            group_artist != canonical_group_artist
            and collaboration_alias_of(group_artist, canonical_group_artist)
        ):
            restored_groups.append(group)
            continue
        restored_group = dict(group)
        restored_group["artist"] = preferred_artist
        restored_group["artist_display"] = preferred_artist
        restored_groups.append(restored_group)
    return restored_groups


def _selected_artist_family_group_filter_key(
    group: Mapping[str, object],
    alias_to_canonical: Mapping[str, str],
    family_artists: Iterable[object],
) -> str:
    from music_app.services.selected_artist_membership import collaboration_alias_of

    group_artist = str(group.get("artist") or "").strip()
    group_key = _artist_display_dedupe_key(group_artist)
    family_artist_entries = [
        (artist, key)
        for artist in family_artists
        if (key := _artist_display_dedupe_key(artist))
    ]
    family_artist_keys = {key for _, key in family_artist_entries}
    collaboration_family_keys = {
        key
        for artist, key in family_artist_entries
        if collaboration_alias_of(group_artist, artist)
    }
    if len(collaboration_family_keys) == 1:
        return next(iter(collaboration_family_keys))
    if group_key in family_artist_keys:
        return group_key
    canonical_artist = str(
        alias_to_canonical.get(group_artist, group_artist) or ""
    ).strip()
    return _artist_display_dedupe_key(canonical_artist)


def _expose_selected_artist_family_group_filter_variations(
    family_artist_groups: list[dict[str, object]],
    alias_to_canonical: Mapping[str, str],
    family_artists: list[str],
) -> list[dict[str, object]]:
    artists_by_key = {
        _artist_display_dedupe_key(artist): artist
        for artist in family_artists
        if _artist_display_dedupe_key(artist)
    }
    for group in family_artist_groups:
        filter_key = _selected_artist_family_group_filter_key(
            group,
            alias_to_canonical,
            family_artists,
        )
        filter_artist = artists_by_key.get(filter_key)
        if not filter_artist:
            continue
        variation_names = group.get("variation_names")
        group["variation_names"] = list(dict.fromkeys([
            *(variation_names if isinstance(variation_names, list) else []),
            filter_artist,
        ]))
    return family_artist_groups


def _artist_match_rank(query: str, canonical_artist: str, aliases: set[str]) -> tuple[int, int, str]:
    from music_app.services.view_search import artist_match_rank

    return artist_match_rank(query, canonical_artist, aliases)


def _artist_name_matches_search_query(
    query: str,
    canonical_artist: str,
    aliases: Iterable[object],
) -> bool:
    from music_app.services.view_search import (
        artist_alias_matches_query,
        split_search_terms,
    )

    query_terms = split_search_terms(query)
    return bool(
        query_terms
        and artist_alias_matches_query(
            canonical_artist,
            {
                str(alias or "").strip()
                for alias in aliases
                if str(alias or "").strip()
            },
            query_terms,
        )
    )


def _build_legacy_search_context(**kwargs: object) -> dict[str, object] | None:
    from music_app.services.view_search import build_legacy_search_context

    return build_legacy_search_context(**kwargs)


def _build_view_surface_payload(active_surface: str) -> dict[str, object]:
    from music_app.services.playlist_read_seams import build_view_surface_payload

    return build_view_surface_payload(active_surface)


def _build_shell_layout_payload(**kwargs: object) -> dict[str, object]:
    from music_app.services.shell_layout_seams import build_shell_layout_payload

    return build_shell_layout_payload(**kwargs)


def _build_artist_page_seam(artist_ref: object, **kwargs: object) -> dict[str, object]:
    from music_app.services.page_resource_seams import build_artist_page_seam

    return build_artist_page_seam(artist_ref, **kwargs)


def _membership_selected_artist_family_artists(
    selected_artist: str,
    related_artists: list[str],
    canonical_to_aliases: dict[str, list[str]],
    alias_to_canonical: dict[str, str],
) -> list[str]:
    from music_app.services.selected_artist_membership import selected_artist_family_artists

    return selected_artist_family_artists(
        selected_artist,
        related_artists,
        canonical_to_aliases,
        alias_to_canonical,
    )


def _membership_build_artist_membership_groups(
    albums: list[object],
    artists: list[str],
    alias_to_canonical: dict[str, str],
    canonical_to_aliases: dict[str, list[str]],
    **kwargs: object,
) -> list[dict[str, object]]:
    from music_app.services.selected_artist_membership import build_artist_membership_groups

    return build_artist_membership_groups(
        albums,
        artists,
        alias_to_canonical,
        canonical_to_aliases,
        **kwargs,
    )


def _membership_merge_duplicate_artist_groups(
    groups: list[dict[str, object]],
) -> list[dict[str, object]]:
    from music_app.services.selected_artist_membership import merge_duplicate_artist_groups

    return merge_duplicate_artist_groups(groups)


def _decorate_selected_artist_group_payloads(
    artist_groups: list[dict[str, object]],
    *,
    alias_to_canonical: dict[str, str],
    canonical_to_aliases: dict[str, list[str]],
) -> list[dict[str, object]]:
    from music_app.services.view_payloads import _decorate_selected_artist_group_payloads as decorate

    return decorate(
        artist_groups,
        alias_to_canonical=alias_to_canonical,
        canonical_to_aliases=canonical_to_aliases,
    )


def _selected_artist_family_filter_payloads(
    selected_artist: object,
    family_artists: list[str],
    alias_to_canonical: dict[str, str],
    canonical_to_aliases: dict[str, list[str]],
) -> list[dict[str, object]]:
    from music_app.services.view_payloads import _selected_artist_family_filter_payloads as build_filters

    return build_filters(
        selected_artist,
        family_artists,
        alias_to_canonical,
        canonical_to_aliases,
    )


def _derive_selected_artist_family_filter_state(
    *,
    family_artists: list[str],
    requested_related_artists: list[str],
    requested_primary_filter: bool,
) -> dict[str, object]:
    from music_app.services.view_payloads import (
        _derive_selected_artist_family_filter_state as build_filter_state,
    )

    return build_filter_state(
        family_artists=family_artists,
        requested_related_artists=requested_related_artists,
        requested_primary_filter=requested_primary_filter,
    )


def _selected_artist_listen_through_scope_candidates(
    *,
    selected_artist: object,
    primary_artist_groups: list[dict[str, object]],
    family_artist_groups: list[dict[str, object]],
    selected_artist_family_filters: list[dict[str, object]],
) -> dict[str, object]:
    from music_app.services.view_payloads import (
        _selected_artist_listen_through_scope_candidates as build_candidates,
    )

    return build_candidates(
        selected_artist=selected_artist,
        primary_artist_groups=primary_artist_groups,
        family_artist_groups=family_artist_groups,
        selected_artist_family_filters=selected_artist_family_filters,
    )


def _selected_artist_visible_artist_names(
    primary_artist_groups: list[dict[str, object]],
    family_artist_groups: list[dict[str, object]],
) -> set[str]:
    from music_app.services.view_payloads import _selected_artist_visible_artist_names as visible_names

    return visible_names(primary_artist_groups, family_artist_groups)


def _selected_artist_included_album_payloads(
    primary_artist_groups: list[dict[str, object]],
    family_artist_groups: list[dict[str, object]],
) -> list[dict[str, object]]:
    from music_app.services.view_payloads import _selected_artist_included_album_payloads as included_payloads

    return included_payloads(primary_artist_groups, family_artist_groups)


def _render_selected_artist_artist_groups(
    primary_artist_groups: list[dict[str, object]],
    family_artist_groups: list[dict[str, object]],
    *,
    family_display_mode: object,
) -> list[dict[str, object]]:
    from music_app.services.view_payloads import _render_selected_artist_artist_groups as render_groups

    return render_groups(
        primary_artist_groups,
        family_artist_groups,
        family_display_mode=family_display_mode,
    )


def _selected_artist_display_name(rows: list[object], fallback: str) -> str:
    grouped_rows = _group_rows_by_artist_identity(rows)
    fallback_key = _artist_display_dedupe_key(fallback)
    if fallback_key:
        for artist_display, _artist_rows in grouped_rows:
            if _artist_display_dedupe_key(artist_display) == fallback_key:
                return artist_display
    if grouped_rows:
        return grouped_rows[0][0]
    return fallback


def _query_param_list(query_params: Mapping[str, object] | None, key: str) -> list[str]:
    if query_params is None:
        return []
    getlist = getattr(query_params, "getlist", None)
    if callable(getlist):
        return [str(value or "").strip() for value in getlist(key) if str(value or "").strip()]
    value = (query_params or {}).get(key)
    if isinstance(value, (list, tuple, set)):
        return [str(item or "").strip() for item in value if str(item or "").strip()]
    text = str(value or "").strip()
    return [text] if text else []


def _browse_album_cover_fields(
    metadata: Mapping[str, object], cover_path: object, *, album_id: object, library_id: object,
) -> dict[str, object]:
    """Every field a browse card shows its cover from, for a whole view and for the covers read alone."""
    return {
        **project_ordered_covers_for_browse(metadata, album_id=album_id, library_id=library_id),
        "cover_path": cover_path,
        "cover_revision": metadata.get("cover_revision"),
        **_cover_file_sha256_field(metadata, cover_path),
        "cover_selection_origin": (
            str(metadata.get("cover_selection_origin") or "").strip().casefold()
            if str(metadata.get("cover_selection_origin") or "").strip().casefold()
            in {"user", "automatic"}
            else None
        ),
        "local_cover_width": _nullable_int(metadata.get("local_cover_width")),
        "local_cover_height": _nullable_int(metadata.get("local_cover_height")),
        "remote_cover_url": metadata.get("remote_cover_url"),
        "remote_cover_thumbnail_url": metadata.get("remote_cover_thumbnail_url"),
        "remote_cover_source": metadata.get("remote_cover_source"),
        "remote_cover_source_label": metadata.get("remote_cover_source_label"),
        "remote_cover_album_url": metadata.get("remote_cover_album_url"),
        "remote_cover_width": _nullable_int(metadata.get("remote_cover_width")),
        "remote_cover_height": _nullable_int(metadata.get("remote_cover_height")),
    }


def _cover_file_sha256_field(metadata: Mapping[str, object], cover_path: object) -> dict[str, str]:
    """{"cover_file_sha256": hash} when a cover URL needs it, else {}.

    The hash the local cover inventory published for the album's current cover file versions its cover
    URLs only when the album has no cover_revision; a hash recorded for an earlier cover path names other
    bytes and is ignored. Payloads carry nothing otherwise, so gallery pages do not grow.
    """
    recorded = metadata.get("cover_file_hash")
    if (
        str(metadata.get("cover_revision") or "").strip()
        or not isinstance(recorded, Mapping)
        or not cover_path
        or recorded.get("path") != cover_path
    ):
        return {}
    sha256 = str(recorded.get("sha256") or "").strip()
    return {"cover_file_sha256": sha256} if sha256 else {}


def _selected_artist_album_payloads(
    rows: list[object],
    artist_display: str,
    *,
    retain_rejected_if_empty: bool = False,
) -> list[dict[str, object]]:
    from music_app.services.album_local_membership import rejected_local_album_paths
    from music_app.services.untagged_folder_albums import in_its_folders_album

    membership_entries = []
    for row in rows:
        payload = _row_mapping(row)
        entry = dict(_row_json_mapping(payload.get("file_entry")))
        entry.update(path=payload.get("file_private_path"),
                     title=entry.get("title") or payload.get("track_title"),
                     album=entry.get("album") or payload.get("album_title"),
                     album_artist=entry.get("album_artist") or artist_display,
                     artist=entry.get("artist") or payload.get("track_artist_name") or artist_display,
                     duration_seconds=entry.get("duration_seconds") or payload.get("duration_seconds"))
        if _held_without_artist(entry, entry.get("local_album_membership_problem"), artist_display):
            entry["album_artist"] = artist_display
        membership_entries.append(entry)
    rejected_paths = rejected_local_album_paths(membership_entries)
    all_rows_rejected = retain_rejected_if_empty and bool(rows) and all(
        str(payload.get("file_private_path") or "") in rejected_paths
        or current_membership_label(_row_json_mapping(payload.get("file_entry")).get(
            "local_album_membership_problem"
        ))
        for payload in (_row_mapping(row) for row in rows)
    )
    albums: dict[object, dict[str, object]] = {}
    track_ids_by_album: dict[object, set[object]] = {}
    artist_musicbrainz_rows_by_album: dict[object, list[Mapping[str, object]]] = {}
    stored_track_counts_by_album: dict[object, int] = {}
    stored_durations_by_album: dict[object, int] = {}
    directory_paths_by_album: dict[object, list[str]] = {}
    seen_directory_paths_by_album: dict[object, set[str]] = {}
    for row in rows:
        row_payload = _row_mapping(row)
        persisted_album_id = row_payload.get("album_id")
        persisted_album_key = str(row_payload.get("album_key") or "").strip()
        if persisted_album_id is None and not persisted_album_key:
            continue
        file_entry = _row_json_mapping(row_payload.get("file_entry"))
        if (
            str(row_payload.get("file_private_path") or "") in rejected_paths
            or current_membership_label(file_entry.get("local_album_membership_problem"))
        ) and not (retain_rejected_if_empty and all_rows_rejected):
            continue
        exception_type = _effective_row_exception_type(row_payload)
        if exception_type:
            continue
        album_identity, album_key, album_year = _row_album_identity(row_payload, artist_display)
        if not album_identity:
            continue
        album = albums.get(album_identity)
        if album is None:
            metadata = _row_json_mapping(row_payload.get("album_metadata"))
            root_provenance = _row_json_mapping(metadata.get("root_provenance"))
            raw_album_artist = str(metadata.get("album_artist") or artist_display).strip()
            deduplicated_album_artist_members = deduplicate_repeated_album_artist_members(raw_album_artist)
            album_artist = (
                " / ".join(deduplicated_album_artist_members)
                if deduplicated_album_artist_members
                else raw_album_artist
            )
            artists = metadata.get("artists")
            if not isinstance(artists, list):
                artists = [artist_display] if artist_display else []
            album = {
                # The card's own release: a shared key alone can name several (FTC-ALBUM-DETAILS-029).
                "album_id": persisted_album_id,
                **_browse_album_cover_fields(
                    metadata, row_payload.get("album_cover_path"),
                    album_id=persisted_album_id, library_id=row_payload.get("album_library_id"),
                ),
                "key": album_key,
                "album_ref": album_key,
                "_persisted_album_key": persisted_album_key,
                # INT-036: Album Details asks for this release's own track rows by its id (a key can name several).
                **({"album_id": album_id} if (album_id := _coerce_int(row_payload.get("album_id"))) else {}),
                "name": str(row_payload.get("album_title") or "").strip(),
                "album_artist": album_artist,
                "artists": [str(artist or "").strip() for artist in artists if str(artist or "").strip()],
                "year": album_year,
                "release_date": metadata.get("release_date"),
                "edition": metadata.get("edition"),
                "is_split_album": _album_is_split(metadata),
                "root_provenance": dict(root_provenance),
                "library_root_id": row_payload.get("file_library_root_id"),
                "library_root_category": row_payload.get("file_library_root_category"),
                "track_count_preview": 0,
                "total_duration_seconds": 0,
                "total_duration_display": format_duration(0),
                "tracks": [],
                "open_directory_ref": [],
                "preview_only": False,
                "artist_relationship": _album_artist_relationship([row_payload]),
                # Loose tracks alone: no genre is shown for single tracks (such an album has no card).
                **({} if all_rows_rejected else _album_genre_payload(row_payload)),
            }
            albums[album_identity] = album
            track_ids_by_album[album_identity] = set()
            artist_musicbrainz_rows_by_album[album_identity] = []
            stored_track_counts_by_album[album_identity] = 0
            stored_durations_by_album[album_identity] = 0
            directory_paths_by_album[album_identity] = []
            seen_directory_paths_by_album[album_identity] = set()
        elif _album_artist_relationship([row_payload]) == "owned":
            album["artist_relationship"] = "owned"
        artist_musicbrainz_rows_by_album[album_identity].append(row_payload)
        stored_track_counts_by_album[album_identity] = max(
            stored_track_counts_by_album[album_identity],
            _coerce_int(row_payload.get("track_count")),
        )
        stored_durations_by_album[album_identity] = max(
            stored_durations_by_album[album_identity],
            _coerce_int(row_payload.get("total_duration_seconds")),
        )
        track_id = row_payload.get("track_id")
        track_key = str(row_payload.get("track_key") or "").strip()
        track_identity = track_id if track_id is not None else track_key
        if track_identity and track_identity not in track_ids_by_album[album_identity]:
            duration_seconds = _coerce_duration_seconds(row_payload.get("duration_seconds"))
            track_metadata = _row_json_mapping(row_payload.get("track_metadata"))
            cue_metadata = _row_json_mapping(row_payload.get("cue_metadata_correction"))
            cue_start_frame = _coerce_int(row_payload.get("cue_effective_start_frame"))
            cue_end_frame = _coerce_int(row_payload.get("cue_effective_end_frame"))
            if (
                row_payload.get("cue_segment_ref")
                and cue_start_frame is not None
                and cue_end_frame is not None
                and cue_end_frame > cue_start_frame
            ):
                duration_seconds = (cue_end_frame - cue_start_frame) / 75
            track_ids_by_album[album_identity].add(track_identity)
            track_payload = {
                "key": track_key,
                "track_ref": track_key,
                "cue_segment_ref": row_payload.get("cue_segment_ref"),
                "source_kind": row_payload.get("cue_source_kind"),
                "title": str(cue_metadata.get("title") or row_payload.get("track_title") or "").strip(),
                # A song without an artist tag names the artist its folder's album gives it, not the placeholder.
                "artist": str(
                    cue_metadata.get("artist")
                    or in_its_folders_album(file_entry).get("artist")
                    or track_metadata.get("artist")
                    or row_payload.get("track_artist_name")
                    or album.get("album_artist")
                    or artist_display
                ).strip(),
                "album_artist": str(cue_metadata.get("album_artist") or album.get("album_artist") or artist_display).strip(),
                "album": str(cue_metadata.get("album") or album.get("name") or "").strip(),
                "secondary_credit": str(track_metadata.get("secondaryCredit") or "").strip(),
                "genre": str(cue_metadata.get("genre") or file_entry.get("genre") or "").strip(),
                "year": cue_metadata.get("year", file_entry.get("year", album.get("year"))),
                "cover_path": album.get("cover_path"),
                "cover_revision": album.get("cover_revision"),
                # A CUE track's own corrected disc and number win, as in the track loader.
                "disc_number": cue_metadata.get("disc_number", row_payload.get("disc_number")),
                "disc_number_raw": file_entry.get("disc_number_raw"),
                "total_discs": file_entry.get("total_discs"),
                "disc_subtitle": file_entry.get("disc_subtitle"),
                # UI-037 (owner): Edit Tags reads the Album Type the files hold.
                "album_type": file_entry.get("album_type"),
                "track_number": cue_metadata.get("track_number", row_payload.get("track_number")),
                "duration_seconds": duration_seconds,
                "duration_display": format_duration(round(duration_seconds)),
                # The rate the scan read, so a press opens its stream at it the first time.
                "sample_rate": _nullable_int(file_entry.get("sample_rate")),
                "path": row_payload.get("file_private_path"),
                **shown_file_mark(row_payload, row_payload.get("file_private_path")),
                "track_scrobble_count": int(row_payload.get("track_scrobble_count") or 0),
                **({"track_lastfm": row_payload["track_lastfm"]} if row_payload.get("track_lastfm") else {}),
                **({"track_foobar": row_payload["track_foobar"]} if row_payload.get("track_foobar") else {}),
                "track_preference_overlay": {
                    "rating": row_payload.get("track_preference_rating"),
                    "love_tier": row_payload.get("track_preference_love_tier"),
                },
            }
            if exception_type:
                track_payload["exception_type"] = exception_type
            album["tracks"].append(track_payload)
            album["total_duration_seconds"] = int(album["total_duration_seconds"]) + duration_seconds
        directory_path = _directory_path(row_payload.get("file_private_path"))
        if directory_path and directory_path not in seen_directory_paths_by_album[album_identity]:
            seen_directory_paths_by_album[album_identity].add(directory_path)
            directory_paths_by_album[album_identity].append(
                open_directory_ref(row_payload.get("file_private_path"), directory_path)
            )
    for album_identity, album in albums.items():
        artist_musicbrainz = _artist_musicbrainz_projection_from_rows(
            artist_musicbrainz_rows_by_album[album_identity]
        )
        if artist_musicbrainz is not None:
            album["artist_musicbrainz"] = artist_musicbrainz
        album["tracks"] = sorted(
            list(album["tracks"]),
            key=lambda track: (
                _coerce_int(track.get("disc_number")),
                _coerce_int(track.get("track_number")),
                str(track.get("title") or "").casefold(),
            ),
        )
        album["track_count_preview"] = (
            len(track_ids_by_album[album_identity])
            or stored_track_counts_by_album[album_identity]
        )
        if not track_ids_by_album[album_identity]:
            album["total_duration_seconds"] = stored_durations_by_album[album_identity]
        album["total_duration_display"] = format_duration(int(album["total_duration_seconds"]))
        album["open_directory_ref"] = directory_paths_by_album[album_identity]
    return sorted(
        (
            album
            for album in albums.values()
            if album.get("tracks") or _coerce_int(album.get("track_count_preview")) > 0
        ),
        key=lambda album: (
            _coerce_int(album.get("year")) if album.get("year") else 9999,
            str(album.get("name") or "").casefold(),
            str(album.get("key") or "").casefold(),
        ),
    )


def _root_album_browse_album_payloads(
    rows: list[object],
    artist_display: str,
    *,
    include_artist_members: bool = False,
    include_total_duration_seconds: bool = False,
) -> list[dict[str, object]]:
    albums: dict[object, dict[str, object]] = {}
    for row in rows:
        row_payload = _row_mapping(row)
        album_id = row_payload.get("album_id")
        album_key = str(row_payload.get("album_key") or "").strip()
        if not _has_album_title_identity(album_key):
            continue
        album_identity = album_id if album_id is not None else album_key
        matched_artist = (
            str(row_payload.get("artist_name") or "").strip()
            if include_artist_members
            else ""
        )
        if album_identity in albums:
            if _album_artist_relationship([row_payload]) == "owned":
                albums[album_identity]["artist_relationship"] = "owned"
            if matched_artist:
                existing_artists = albums[album_identity].setdefault("artists", [])
                existing_artist_keys = {
                    _artist_display_dedupe_key(artist)
                    for artist in existing_artists
                    if _artist_display_dedupe_key(artist)
                }
                if _artist_display_dedupe_key(matched_artist) not in existing_artist_keys:
                    existing_artists.append(matched_artist)
            continue
        metadata = _row_json_mapping(row_payload.get("album_metadata"))
        stored_cover_selection_origin = str(
            metadata.get("cover_selection_origin") or ""
        ).strip().casefold()
        raw_album_artist = str(metadata.get("album_artist") or artist_display).strip()
        deduplicated_album_artist_members = deduplicate_repeated_album_artist_members(
            raw_album_artist
        )
        album_artist = (
            " / ".join(deduplicated_album_artist_members)
            if deduplicated_album_artist_members
            else raw_album_artist
        )
        artists = metadata.get("artists")
        if not isinstance(artists, list):
            artists = [album_artist] if album_artist else []
        duration_seconds = _coerce_duration_seconds(row_payload.get("total_duration_seconds"))
        ordered_covers = (
            project_ordered_covers_for_browse(
                metadata,
                album_id=album_id,
                library_id=row_payload.get("album_library_id"),
            )
            if "selected_covers" in metadata
            else {}
        )
        cover_candidate_snapshot = _cover_candidate_snapshot_summary(
            row_payload.get("cover_candidate_snapshot")
        )
        album_payload = {
            "album_id": album_id,
            **ordered_covers,
            "key": album_key,
            "name": str(row_payload.get("album_title") or "").strip(),
            "album_artist": album_artist,
            "cover_path": row_payload.get("album_cover_path"),
            "cover_revision": metadata.get("cover_revision"),
            **_cover_file_sha256_field(metadata, row_payload.get("album_cover_path")),
            "cover_selection_origin": (
                stored_cover_selection_origin
                if stored_cover_selection_origin in {"user", "automatic"}
                else None
            ),
            "year": row_payload.get("album_release_year"),
            "edition": metadata.get("edition"),
            "is_split_album": _album_is_split(metadata),
            # Sent only for a split release: grouping reads it, and every other album would only grow the payload.
            **({"is_split_release": True} if _album_is_split_release(metadata) else {}),
            "root_provenance": dict(_row_json_mapping(metadata.get("root_provenance"))),
            "library_root_category": metadata.get("library_root_category"),
            "track_count_preview": _coerce_int(row_payload.get("track_count")),
            "total_duration_display": format_duration(duration_seconds),
            "preview_only": True,
            "artist_relationship": _album_artist_relationship([row_payload]),
            **_album_genre_payload(row_payload),
        }
        if cover_candidate_snapshot is not None:
            album_payload["cover_candidate_snapshot"] = cover_candidate_snapshot
        if include_total_duration_seconds:
            album_payload["total_duration_seconds"] = duration_seconds
        if include_artist_members:
            album_payload["artists"] = [
                str(artist or "").strip()
                for artist in artists
                if str(artist or "").strip()
            ]
            if (
                matched_artist
                and _artist_display_dedupe_key(matched_artist)
                not in {
                    _artist_display_dedupe_key(artist)
                    for artist in album_payload["artists"]
                    if _artist_display_dedupe_key(artist)
                }
            ):
                album_payload["artists"].append(matched_artist)
            album_payload["is_compilation"] = bool(metadata.get("is_compilation"))
            album_payload["release_date"] = metadata.get("release_date")
        albums[album_identity] = album_payload
    return sorted(
        albums.values(),
        key=lambda album: (
            _coerce_int(album.get("year")) if album.get("year") else 9999,
            str(album.get("name") or "").casefold(),
            str(album.get("key") or "").casefold(),
        ),
    )


def _album_genre_payload(row_payload: Mapping[str, object]) -> dict[str, list[str]]:
    """The card's genre pills, sent only when the album has some (see ``_album_genre_sql``)."""
    raw = row_payload.get("album_genres")
    genres = [str(genre).strip() for genre in raw if str(genre or "").strip()] if isinstance(raw, (list, tuple)) else []
    return {"musicbrainz_genres": genres} if genres else {}


def _album_artist_relationship(rows: Iterable[object]) -> str:
    from music_app.services.selected_artist_membership import album_artist_relationship

    payloads = [_row_mapping(row) for row in rows]
    kinds = {
        str(payload.get("featured_kind") or "").strip().casefold()
        for payload in payloads
    }
    if "owner" in kinds or not kinds & {"featured_member", "featured_track_artist"}:
        return "owned"
    for payload in payloads:
        album_artist = _row_json_mapping(payload.get("album_metadata")).get("album_artist")
        if album_artist and album_artist_relationship(
            SimpleNamespace(album_artist=album_artist),
            str(payload.get("artist_name") or ""), {},
        ) == "owned":
            return "owned"
    return "featured"


def _copy_album_for_artist_occurrence(
    album: Mapping[str, object],
    occurrence: Mapping[str, object],
) -> dict[str, object]:
    copied = dict(album)
    copied["artist_relationship"] = _album_artist_relationship([occurrence])
    return copied


def _cover_candidate_snapshot_summary(value: object) -> dict[str, object] | None:
    snapshot = _row_json_mapping(value)
    if not snapshot:
        return None
    search_kind = str(snapshot.get("search_kind") or "").strip().casefold()
    automatic_improvement_revision = _coerce_int(
        snapshot.get("automatic_improvement_revision")
    )
    seen_automatic_improvement_revision = _coerce_int(
        snapshot.get("seen_automatic_improvement_revision")
    )
    return {
        "search_kind": search_kind if search_kind in {"automatic", "manual"} else None,
        "automatic_improvement_revision": automatic_improvement_revision,
        "seen_automatic_improvement_revision": seen_automatic_improvement_revision,
        "has_unseen_automatic_improvement": (
            automatic_improvement_revision > seen_automatic_improvement_revision
        ),
    }


def _root_album_browse_artist_groups(rows: list[object]) -> list[dict[str, object]]:
    artist_groups = []
    for artist_display, artist_rows in _group_rows_by_artist_identity(rows):
        albums = _root_album_browse_album_payloads(artist_rows, artist_display)
        if not albums:
            continue
        artist_group = {
            "artist": artist_display,
            "artist_display": _artist_tree_display_value(artist_display),
            "albums": albums,
            # The root all-artists grid renders directly from albums and does not
            # consume compatibility sections, so avoid serializing the same album
            # list twice during startup hydration.
            "sections": [],
        }
        artist_musicbrainz = _artist_musicbrainz_projection_from_rows(artist_rows, artist=artist_display)
        if artist_musicbrainz is not None:
            artist_group["artist_musicbrainz"] = artist_musicbrainz
        artist_groups.append(artist_group)
    return artist_groups


def _album_discogs_release_id_sql(album: str, *,
                                  decisions: str = "library.local_album_musicbrainz_releases") -> str:
    """The Discogs release that stands in for MusicBrainz for ``album`` (a local_albums alias): the
    artist fallback's, else a per-album lookup's found one, and only while MusicBrainz has no release
    or release group for the album (the Edits Queue's own choice). Three primary-key reads; ``decisions`` names
    the album's decision where the statement has read it already."""
    return f"""(
        select {discogs_release_id_sql(album)}
        where not exists (
          select 1 from {decisions} musicbrainz
          where musicbrainz.library_id = {album}.library_id and musicbrainz.album_key = {album}.album_key
            and musicbrainz.state in ('release', 'release_group')))"""


# Album details' MusicBrainz and Discogs blocks, each a JSON column of one statement keyed by the album
# (``_album_musicbrainz_detail``): the album's artist, its release decision, its release pages, its series
# and its shown corrections. A column is null when the album has none, and an album with none of them
# returns no row, so an album without MusicBrainz data costs one statement and no row. The columns share one read of
# the album's release decision, with whether it is out of scope; the decisions of the bonus albums joined to it, which
# may name their discs, are in the same read.
_ALBUM_DECISION_CTE = f"""
        read_decisions as materialized (
          select decision.*
          from library.local_album_musicbrainz_releases decision
          where decision.library_id = (select library_id from library.local_albums where id = %(album_id)s)
            and decision.album_key = any (array(
              select album_key from library.local_albums where id = %(album_id)s
              union all
              select joins.bonus_album_key
              from library.local_albums main
              join library.album_bonus_joins joins
                on joins.library_id = main.library_id and joins.main_album_key = main.album_key
              where main.id = %(album_id)s and joins.state = 'joined' and joins.applied_at is not null))
        ), album_decision as materialized (
          select decision.*, {out_of_scope_decision_sql("decision", "album")} as out_of_scope
          from library.local_albums album
          join read_decisions decision
            on decision.library_id = album.library_id and decision.album_key = album.album_key
          where album.id = %(album_id)s
        )"""
_ALBUM_ARTIST_COLUMN = """(
      select jsonb_build_object('mbid', identity.artist_mbid::text, 'canonical_name', artist.canonical_name,
                                'discogs_artist_id', artist.discogs_artist_id, 'tag_differs', identity.tag_differs,
                                'group_label', artist_group.group_label)
      from library.local_album_artist_identities identity
      join integration.musicbrainz_artists artist on artist.mbid = identity.artist_mbid
      -- The split name's group this album belongs to: "Twin Name (Poland)" (D2 S2), labelled
      -- as the tree labels it; only the album's own artist is read.
      left join split_album_groups artist_group on artist_group.album_id = album.id
      where identity.library_id = album.library_id and identity.album_key = album.album_key
      limit 1)"""
# The other local album of the same artist whose release group this album is decided to as a bonus disc
# (album_bonus_discs): its key and title, with the disc's position and MusicBrainz title. Read through the
# decisions' release-group index (0408) and the albums' key; null for every other album.
BONUS_DISC_OF_SQL = """(case when decision.diagnostic = 'bonus_disc_of_local_album' and decision.disc_position is not null then (
          select jsonb_build_object('album_key', main.album_key, 'title', main.title,
                                    'disc_position', decision.disc_position,
                                    'disc_title', (select nullif(btrim(medium ->> 'title'), '')
                                                   from jsonb_array_elements(coalesce(release.media, '[]'::jsonb)) medium
                                                   where (medium ->> 'position')::integer = decision.disc_position
                                                   limit 1))
          from library.local_album_musicbrainz_releases main_decision
          join library.local_albums main
            on main.library_id = main_decision.library_id and main.album_key = main_decision.album_key
          where main_decision.release_group_mbid = decision.release_group_mbid
            and main_decision.library_id = decision.library_id and main_decision.state = 'release'
            and main_decision.disc_position is null and main_decision.album_key <> decision.album_key
            and main.artist_id is not distinct from album.artist_id
          order by main.album_key limit 1) end)"""
_ALBUM_RELEASE_COLUMN = """(
      select jsonb_build_object(
               'state', decision.state, 'release_group_mbid', decision.release_group_mbid::text,
               'release_mbid', decision.release_mbid::text, 'main_disc_count', decision.main_disc_count,
               'main_disc_source', decision.main_disc_source, 'track_artists', decision.track_artists,
               'original_year', decision.original_year, 'edition_year', decision.edition_year,
               'primary_type', release_group.primary_type, 'secondary_types', release_group.secondary_types,
               'artist_credit', release.artist_credit, 'local_title', album.title, 'release_title', release.title,
               'local_artist', (select owner.name from library.local_artists owner where owner.id = album.artist_id),
               'signals', decision.signals, 'artist_names', decision.artist_names,
               'album_key', album.album_key,
               'group_title', release_group.title, 'media', release.media, 'track_pairing', decision.track_pairing,
               'match_quality', decision.match_quality, 'track_order_differs', decision.track_order_differs,
               'disc_position', decision.disc_position,
               'bonus_disc_of', """ + BONUS_DISC_OF_SQL + """,
               -- Each covered track's original band, by key (0762).
               'track_covers', """ + TRACK_COVERS_SQL + """,
               'credit_artists', """ + credit_artists_sql("release.artist_credit", "album.library_id") + """)
      from album_decision decision
      join integration.musicbrainz_release_groups release_group
        on release_group.mbid = decision.release_group_mbid
      left join integration.musicbrainz_releases release on release.mbid = decision.release_mbid
      where decision.state <> 'unresolved' and not decision.out_of_scope)"""
# The library artists with a gallery (credited on an album, their own or another's) that the album's track credits
# name, by artist key, and by MusicBrainz artist where a corrected track's release credit names one matched to a
# library artist under another spelling. The names: those the tags credit, by key, the
# matched release's one-artist track credits, and each name of a track's shown corrected artist (the album's own
# tracks, by its key; whole between guest markers, "/" and ";", and split at "&" and "," as well), keyed as
# local_inventory_identity_key keys them.
_ALBUM_CREDIT_GALLERIES_COLUMN = r"""(
      select jsonb_object_agg(galleries.key, galleries.name order by galleries.name)
      from (select array(
              select unnest(%(credit_keys)s::text[])
              union
              select lower(regexp_replace(btrim(item ->> 'artist'), '\s+', ' ', 'g'))
              from album_decision decision
              cross join lateral jsonb_array_elements(case when jsonb_typeof(decision.track_artists) = 'array'
                                                           then decision.track_artists else '[]' end) item
              where decision.state = 'release' and jsonb_array_length(coalesce(item -> 'artist_mbids', '[]')) = 1
              union
              select lower(regexp_replace(btrim(name), '\s+', ' ', 'g'))
              from album_tracks corrected
              -- Each name, whole and at "&" and ",": a release joins two guests with them, and a band may hold one.
              cross join lateral unnest(array['\s+(?:feat\.?|featuring|with)\s+|\s*[/;]\s*',
                                             '\s+(?:feat\.?|featuring|with)\s+|\s*[/;,]\s*|\s+&\s+']) split(pattern)
              cross join lateral regexp_split_to_table(corrected.corrected_artist, split.pattern, 'i') name
              where corrected.corrected_artist is not null
            ) as keys, array(
              select distinct (part ->> 'artist_mbid')::uuid
              from album_decision decision
              join integration.musicbrainz_releases release on release.mbid = decision.release_mbid
              cross join lateral jsonb_array_elements(
                case when jsonb_typeof(release.media) = 'array' then release.media else '[]' end) medium
              cross join lateral jsonb_array_elements(
                case when jsonb_typeof(medium -> 'tracks') = 'array' then medium -> 'tracks' else '[]' end) track
              cross join lateral (values (track -> 'recording_artist_credit'), (track -> 'artist_credit')) found(credit)
              cross join lateral jsonb_array_elements(
                case when jsonb_typeof(found.credit) = 'array' then found.credit else '[]' end) part
              where part ->> 'artist_mbid' ~* '^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$'
                and exists (select 1 from album_tracks corrected where corrected.corrected_artist is not null)
            ) as mbids offset 0) credited
      -- The names' artists by key, none read without a name: joined, the planner may walk every artist.
      cross join lateral (
        select named.key, named.name from (
          select keyed.id, keyed.artist_key as key, keyed.name from library.local_artists keyed
          where cardinality(credited.keys) > 0
            and keyed.library_id = album.library_id and keyed.artist_key = any(credited.keys)
          union all
          select keyed.id, matches.artist_mbid::text, keyed.name
          from library.local_artist_musicbrainz_matches matches
          join library.local_artists keyed on keyed.id = matches.local_artist_id
          where cardinality(credited.mbids) > 0 and matches.library_id = album.library_id
            and matches.artist_mbid = any(credited.mbids) and matches.state = 'matched'
          offset 0
        ) named
        where exists (
          select 1 from library.local_album_featured_artists credits where credits.artist_id = named.id offset 0)
        offset 0) galleries)"""
_ALBUM_PAGES_COLUMN = f"""(
      select case when decision.state in ('release', 'release_group') or discogs.discogs_release_id is not null
                       or leftovers.rows <> '[]'::jsonb
                       -- An album without any release may hold a join's songs too: their own numbers decided it.
                       or joined.rows <> '[]'::jsonb then jsonb_build_object(
               'track_sections', coalesce(case when decision.state = 'release'
                                               then nullif(decision.track_sections, '[]'::jsonb) end,
                                          discogs_fallback.track_sections),
               'edition_own_tracks', case
                 when decision.state = 'release'
                 then case when decision.edition_placement = 'after' then decision.edition_own_tracks end
                 when discogs.discogs_release_id is not null and {discogs_edition_sql("album", "edition_placement")} = 'after'
                 then {discogs_edition_sql("album", "edition_own_tracks")} end,
               'state', decision.state, 'release_mbid', decision.release_mbid::text,
               'release_group_mbid', decision.release_group_mbid::text,
               'discogs_release_id', discogs.discogs_release_id, 'leftover_rows', leftovers.rows,
               'joined_rows', joined.rows,
               'disc_names', case when decision.state = 'release' and decision.disc_position is null
                                  then decision.disc_names end,
               -- What the album's release calls the one disc of it the album is.
               'own_disc_name', case when decision.state = 'release' then (
                 select own_name.item ->> 'name' from jsonb_array_elements(decision.disc_names) as own_name(item)
                 where own_name.item ->> 'position' = decision.disc_position::text limit 1) end,
               'track_pairing', case when decision.state = 'release' then decision.track_pairing end,
               'media_counts', (select coalesce(jsonb_agg(coalesce((item ->> 'track_count')::int,
                                                                  jsonb_array_length(coalesce(item -> 'tracks', '[]'::jsonb)))
                                                         order by ordinality), '[]'::jsonb)
                                from jsonb_array_elements(released.media) with ordinality as media(item, ordinality))) end
      from (select) as one
      left join album_decision decision on not decision.out_of_scope
      -- The artist fallback's release (with its sub-sections), else the one a per-album lookup found: the one
      -- order of discogs_release_id_sql, so Album Details shows the release the Edits Queue compares.
      cross join lateral (select {discogs_release_id_sql("album")} as discogs_release_id) discogs
      left join library.local_album_discogs_releases discogs_fallback
        on discogs_fallback.library_id = album.library_id and discogs_fallback.album_key = album.album_key
      left join integration.musicbrainz_releases released on released.mbid = decision.release_mbid
      cross join lateral (
        select coalesce(jsonb_agg(jsonb_build_object(
                 'path', files.private_path, 'outcome', leftovers.outcome,
                 'release_mbid', leftovers.release_mbid::text,
                 'disc_position', leftovers.disc_position, 'disc_title', medium.title,
                 'release_title', edition.title, 'release_type', release_group.primary_type,
                 -- A set on the album's Discogs release (0449): that release, by id and title.
                 'discogs_release_id', leftovers.discogs_release_id, 'discogs_title', discogs_set.title)
                 order by files.private_path), '[]'::jsonb) as rows
        from library.local_album_musicbrainz_leftovers leftovers
        cross join lateral unnest(leftovers.track_ids) as leftover(track_id)
        join library.local_track_files files
          on files.track_id = leftover.track_id and files.scan_cache_stale is false
        left join integration.musicbrainz_releases edition on edition.mbid = leftovers.release_mbid
        left join integration.musicbrainz_release_groups release_group
          on leftovers.outcome = 'own_release' and release_group.mbid = edition.release_group_mbid
        left join integration.discogs_releases discogs_set
          on leftovers.outcome = 'other_release' and discogs_set.id = leftovers.discogs_release_id
        left join lateral (
          select nullif(btrim(item ->> 'title'), '') as title
          from jsonb_array_elements(edition.media) as media(item)
          where leftovers.outcome = 'edition_disc' and item ->> 'position' = leftovers.disc_position::text
          limit 1) medium on true
        where leftovers.library_id = album.library_id and leftovers.album_key = album.album_key
          and leftovers.outcome in ('none', 'edition_disc', 'own_release', 'other_edition', 'other_release')
      ) leftovers
      -- The bonus songs a bonus-only join put on this album (album_bonus_joins, applied), each with its place on
      -- the join's edition: read by the main album's key, the songs by id.
      cross join lateral (
        select coalesce(jsonb_agg(jsonb_build_object(
                 'path', files.private_path, 'join_id', joins.id, 'release_mbid', joins.release_mbid::text,
                 'position', (place.item ->> 'position')::integer,
                 'track_number', joined_track.track_number, 'bonus_disc', joins.bonus_disc,
                 'disc_title', medium.title, 'discs_before', medium.before,
                 'disc_subtitle', nullif(btrim(joined_track.metadata ->> 'disc_subtitle'), ''),
                 'bonus_title', bonus.title, 'main_title', album.title,
                 'main_edition', coalesce(album.corrected_edition, nullif(btrim(album.metadata ->> 'edition'), '')),
                 'joined_under', joins.main_title,
                 'edition', coalesce(bonus.corrected_edition, nullif(btrim(bonus.metadata ->> 'edition'), '')))
                 order by files.private_path), '[]'::jsonb) as rows
        from library.album_bonus_joins joins
        {joined_disc_titles_sql("read_decisions")}
        cross join lateral unnest(joins.bonus_track_ids) as song(track_id)
        join library.local_tracks joined_track on joined_track.id = song.track_id and joined_track.album_id = album.id
        join library.local_track_files files
          on files.track_id = song.track_id and files.scan_cache_stale is false
        left join library.local_albums bonus
          on bonus.library_id = joins.library_id and bonus.album_key = joins.bonus_album_key
        left join lateral (
          select places.item from jsonb_array_elements(joins.bonus_places) as places(item)
          where places.item ->> 'track_id' = song.track_id::text
          limit 1) place on true
        where joins.library_id = album.library_id and joins.main_album_key = album.album_key
          and joins.state = 'joined' and joins.applied_at is not null
      ) joined)"""
_ALBUM_DISCOGS_COLUMN = f"""(
      select jsonb_build_object('formats', discogs_release.formats, 'album_key', album.album_key)
      from integration.discogs_releases discogs_release
      where discogs_release.id = {_album_discogs_release_id_sql("album", decisions="album_decision")})"""
_ALBUM_DISCOGS_SHOWN_COLUMN = shown_release_sql("album")
# The labels Problematic Files lists the album under: its stored index items, read by the album's id (0188's album
# index), in the list's order; none while no index of this builder is ready. Nothing is evaluated here, and pending
# ignores are not laid over: the list does both when it opens.
_ALBUM_PROBLEMS_COLUMN = """(
      select jsonb_agg(coalesce(items.item -> 'problem_reasons', '[]'::jsonb)
                       order by items.sort_name, items.sort_artist, items.sort_year, items.sort_key)
      from library.problematic_index_items items
      where items.library_id = album.library_id and items.album_id = album.id
        and exists (select 1 from library.problematic_index_state ready
                    where ready.library_id = album.library_id and ready.status = 'ready'
                      and ready.builder_version = %(problem_index_version)s))"""
_ALBUM_SERIES_COLUMN = """(
      select jsonb_agg(jsonb_build_object(
               'series_mbid', membership.series_mbid::text, 'series_name', membership.series_name,
               'series_type', membership.series_type, 'series_kind', membership.series_kind,
               'ordering_number', membership.ordering_number)
             order by lower(membership.series_name), membership.series_mbid)
      from library.local_album_musicbrainz_series membership
      where membership.library_id = album.library_id and membership.album_key = album.album_key
        -- An album of loose tracks alone shows no release, so none of its release's series either.
        and not exists (select 1 from album_decision decision where decision.out_of_scope))"""


def _album_musicbrainz_detail(connection: Any, album_id: object, *,
                              credit_keys: Iterable[str] = ()) -> dict[str, object]:
    """Album details' MusicBrainz and Discogs blocks of one album, read in one statement:
    {"artist", "release", "pages", "series", "shown", "credit_galleries", "discogs", "discogs_shown", "web_pages", "songs", "facts", "machine_title",
    "title_languages",
    "problems", "type"}, each None when the album has none.
    ``credit_galleries`` names the gallery of each name its tracks credit (``credit_keys``, and the matched
    release's one-artist track credits), by artist key, or by MusicBrainz artist for a corrected track's.
    Kept on one plan by the setting ``_load_album_detail_rows`` makes for the page's transaction."""
    from music_app.services.album_research_postgres import ALBUM_WEB_PAGES_COLUMN
    from music_app.services.musicbrainz_corrections_postgres import shown_rows_column_sql

    if not album_id:
        return {}
    rows = connection.execute(
        "with " + _split_album_groups_cte_sql(
            "select library_id from library.local_albums where id = %(album_id)s",
            artist_filter_sql=" and split_match.local_artist_id ="
                              " (select artist_id from library.local_albums where id = %(album_id)s)")
        + "," + _ALBUM_DECISION_CTE + "," + ALBUM_TRACKS_CTE + f"""
        select detail.* from (
          select {ALBUM_TYPE_COLUMN} as type, {_ALBUM_ARTIST_COLUMN} as artist, {_ALBUM_RELEASE_COLUMN} as release,
                 {_ALBUM_PAGES_COLUMN} as pages, {_ALBUM_SERIES_COLUMN} as series,
                 {shown_rows_column_sql()} as shown, {_ALBUM_CREDIT_GALLERIES_COLUMN} as credit_galleries,
                 {_ALBUM_DISCOGS_COLUMN} as discogs, {_ALBUM_DISCOGS_SHOWN_COLUMN} as discogs_shown,
                 {ALBUM_WEB_PAGES_COLUMN} as web_pages, {ALBUM_SONGS_COLUMN} as songs,
                 {ALBUM_MACHINE_TITLE_COLUMN} as machine_title,
                 {TITLE_LANGUAGES_COLUMN} as title_languages,
                 {ALBUM_FACTS_COLUMN} as facts,
                 {_ALBUM_PROBLEMS_COLUMN} as problems
          from library.local_albums album
          where album.id = %(album_id)s
        ) detail
        where coalesce(detail.type, detail.artist, detail.release, detail.pages, detail.series, detail.shown,
                       detail.credit_galleries, detail.discogs, detail.discogs_shown, detail.web_pages,
                       detail.songs, detail.facts, detail.machine_title, detail.problems) is not null
        """,
        {"album_id": album_id, "credit_keys": sorted(set(credit_keys) - {""}),
         "problem_index_version": problematic_index.BUILDER_VERSION},
        prepare=True,
    ).fetchall()
    return {key: _json_value(value) for key, value in _row_mapping(rows[0]).items()} if rows else {}


def _album_problem_labels(items: object) -> list[str]:
    """Each label of the album's Problematic Files items once, in the list's order."""
    labels: list[str] = []
    for reasons in items if isinstance(items, list) else ():
        labels.extend(str(reason) for reason in reasons or () if reason and str(reason) not in labels)
    return labels


def _json_value(value: object) -> object:
    return json.loads(value) if isinstance(value, str) else value


def _album_musicbrainz_artist(connection: Any, album_id: object, *,
                              detail: Mapping[str, object] | None = None) -> dict[str, object] | None:
    """The MusicBrainz artist the album certainly belongs to, for album details."""
    if not album_id:
        return None
    if detail is None:
        detail = _album_musicbrainz_detail(connection, album_id)
    row = detail.get("artist") or {}
    if not row.get("mbid"):
        return None
    projection = {
        "artist_mbid": row["mbid"], "musicbrainz_url": f"https://musicbrainz.org/artist/{row['mbid']}",
        "canonical_name": row.get("canonical_name"), "tag_differs": bool(row.get("tag_differs"))}
    if row.get("group_label"):
        projection["group_label"] = row["group_label"]
    if discogs_url := _discogs_artist_url(row.get("discogs_artist_id")):
        projection["discogs_url"] = discogs_url
    return projection


def _artist_alternative_names(row: Mapping[str, object], local_mbid: object) -> list[str]:
    """``artist_alternative_names`` of a release decision: the names the matcher stored with it (0458) for a release
    accepted as the artist's though credited otherwise, each once, but the local artist's own; else, where the
    matcher accepted the credit as the band the local artist plays in, or its member (``related_artist``), the local
    name the tags still hold; else the release credit's other names of the local artist (``alternative_names``)."""
    from music_app.services.artist_credits import alternative_names
    from music_app.services.musicbrainz_evidence import name_keys
    from music_app.services.musicbrainz_release_identity import credit_text

    local = str(row.get("local_artist") or "").strip()
    stored = [str(item.get("name") or "").strip() for item in _json_value(row.get("artist_names")) or ()
              if isinstance(item, Mapping)]
    if any(stored):
        return list(dict.fromkeys(name for name in stored if name and not name_keys(name) & name_keys(local)))
    if "related_artist" in (row.get("signals") or ()):
        return [local] if local and not name_keys(local) & name_keys(credit_text(row.get("artist_credit") or [])) \
            else []
    return alternative_names(local, row.get("artist_credit") or [], local_mbid=local_mbid)


def _album_musicbrainz_release(connection: Any, album_id: object, tracks: list[object], *,
                               detail: Mapping[str, object] | None = None) -> dict[str, object] | None:
    """The album's MusicBrainz release decision for album details: where the main album
    ends (as the last main disc number), the release type and the track artists shown for
    tags that lost them; for an album MusicBrainz has no release for, its Discogs release's type
    (``discogs_album_details``). Display only; tags never change here."""
    from music_app.services.discogs_album_details import discogs_album_details
    from music_app.services.musicbrainz_correction_display import credit_links, credited_artist_name
    from music_app.services.musicbrainz_release_identity import release_type_label
    from music_app.services.musicbrainz_tag_warnings import editor_values

    if not album_id:
        return None
    if detail is None:
        detail = _album_musicbrainz_detail(connection, album_id)
    row = detail.get("release") or {}
    if not row.get("release_group_mbid"):
        # Discogs stands in where MusicBrainz has no release for the album.
        return discogs_album_details(detail.get("discogs"))
    discs = sorted({_positive_number(track.get("disc_number") if isinstance(track, Mapping)
                                     else getattr(track, "disc_number", None)) or 1 for track in tracks})
    count = _positive_number(row.get("main_disc_count")) or 0
    track_artists = row.get("track_artists")
    if isinstance(track_artists, str):
        track_artists = json.loads(track_artists)
    return {
        "state": row["state"], "release_group_mbid": row["release_group_mbid"],
        "release_mbid": row.get("release_mbid") or None,
        # Discs after this number are bonus discs; absent keeps the local guess.
        "last_main_disc_number": discs[count - 1] if 0 < count <= len(discs) and count < len(discs) else None,
        # Absent keeps the local tag's type.
        "type_label": release_type_label(row.get("primary_type"), row.get("secondary_types")),
        "track_artists": [item for item in track_artists or [] if isinstance(item, Mapping) and item.get("artist")],
        "track_covers": [item for item in _json_list(row.get("track_covers"))
                         if isinstance(item, Mapping) and item.get("original_artist")],
        "credited_artist": credited_artist_name(row.get("artist_credit")) if row["state"] == "release" else None,
        # Each credited artist with its library gallery, for a credit of several.
        "credit_links": credit_links(row.get("artist_credit"), row.get("credit_artists")) if row["state"] == "release" else None,
        "alternative_titles": _alternative_album_titles(
            row.get("local_title"), (row.get("release_title"), row.get("group_title"))),
        # The release credit's other names of the album's artist ("Calloway" for "Rhys Calloway"), or the local name
        # beside the band a membership credits ("Hedgehog Choir [a.k.a. Rhys Calloway]"), for the header. Display only.
        "artist_alternative_names": _artist_alternative_names(row, (detail.get("artist") or {}).get("mbid"))
        if row["state"] == "release" else [],
        # A remaster or remix year, shown beside the original year (musicbrainz_correction_display).
        "original_year": row.get("original_year"), "edition_year": row.get("edition_year"),
        # What Edit Tags warns against as you type (Delivery 2 tag warnings).
        "tag_values": editor_values(row, [track for track in tracks if isinstance(track, Mapping)]),
        # The other local album this one is the bonus disc of, until the Edits Queue item adds it there.
        "bonus_disc_of": row.get("bonus_disc_of") or None,
    }


def _album_release_pages(connection: Any, album_id: object, *, detail: Mapping[str, object] | None = None,
                         ) -> tuple[list[dict[str, object]], list[dict[str, str]], dict[str, list]]:
    """The album's tracklist sub-sections (S8), the MusicBrainz release's else the Discogs
    fallback release's; the release pages shown under the album art: the matched
    MusicBrainz release, or its release group when no single release is certain, then the
    Discogs release (the fallback's, else a per-album lookup's, else the best-fitting edition), then the web pages that prove
    the album; and the matched release's CD names with what places each track on its CD (``_apply_disc_names``). Display only; one keyed read."""
    from music_app.services.album_research_postgres import web_page_links

    no_discs = {"disc_names": [], "pairing": [], "media_counts": []}
    if not album_id:
        return [], [], no_discs
    if detail is None:
        detail = _album_musicbrainz_detail(connection, album_id)
    row = detail.get("pages") or {}
    sections = row.get("track_sections")
    if isinstance(sections, str):
        sections = json.loads(sections)
    leftovers = row.get("leftover_rows") or []
    if isinstance(leftovers, str):
        leftovers = json.loads(leftovers)
    # Song sets the matched release lacks (0288). One found nowhere stays in the album under LOCAL EXTRAS, which
    # the table lists last; one on another edition shows as that edition's disc, the edition itself unnamed;
    # one that is another release shows under that release's title and type (until it gets its own card).
    placed = with_bonus_tracks([_leftover_placement(item) for item in leftovers],
                               (detail.get("discogs_shown") or {}).get("bonus"),
                               section=BONUS_FROM_ANOTHER_EDITION_SECTION, released=row.get("state") == "release")
    joined = row.get("joined_rows") or []
    joined = json.loads(joined) if isinstance(joined, str) else joined
    placed += joined_bonus_placements(joined)
    links = []
    if row.get("state") == "release" and row.get("release_mbid"):
        links.append({"provider": "musicbrainz", "url": f"https://musicbrainz.org/release/{row['release_mbid']}"})
    elif row.get("state") == "release_group" and row.get("release_group_mbid"):
        links.append({"provider": "musicbrainz",
                      "url": f"https://musicbrainz.org/release-group/{row['release_group_mbid']}"})
    if discogs_release := (detail.get("discogs_shown") or {}).get("id"):
        links.append({"provider": "discogs", "url": f"https://www.discogs.com/release/{discogs_release}"})
    links += web_page_links(detail.get("web_pages") or [], links)
    sections = [item for item in sections or [] if isinstance(item, Mapping) and item.get("section")]
    def stored(column: str) -> list:
        value = row.get(column)
        return (json.loads(value) if isinstance(value, str) else value) or []

    discs = {"disc_names": stored("disc_names"), "pairing": stored("track_pairing"),
             "media_counts": stored("media_counts")}
    main_discs = _main_disc_names(joined, row.get("own_disc_name"))
    return sections + placed, links, {**(discs if discs["disc_names"] else no_discs),
                                      **({"main_discs": main_discs} if main_discs else {})}


def _main_disc_names(joined: list[Mapping[str, object]], own_disc_name: object) -> dict[int, list[str]]:
    """The names of the album's own discs beside a joined bonus disc, by how many discs the album has: its one
    disc's by its own tags (one part of a common title, "Ember" of "Ember/Ash"), else by the release it is matched
    to, else by the join's edition, whose discs before the bonus disc are the album's. A bare "CD 1" names none."""
    from music_app.services.album_bonus_joins import own_disc_name as named_by_tags
    from music_app.services.disc_album_title import is_disc_label

    songs = [song for song in joined if _positive_number(song.get("bonus_disc"))]
    if not songs:
        return {}
    song = min(songs, key=lambda song: int(song["bonus_disc"]))
    edition = [str(title or "").strip() for title in song.get("discs_before") or []]
    names = {len(edition): ["" if is_disc_label(title) else title for title in edition]} if edition else {}
    own = named_by_tags(song.get("main_title"), song.get("main_title"), song.get("main_edition")) \
        or str(own_disc_name or "").strip()
    if own:
        names[1] = [own]
    return {count: titles for count, titles in names.items() if any(titles)}


def _apply_disc_names(album: dict[str, object] | None, disc_names: list[dict[str, object]],
                      pairing: list[dict[str, object]], media_counts: list[int],
                      main_discs: Mapping[int, list[str]] | None = None) -> dict[str, object] | None:
    """Name each track row's CD from the matched release ("Verse", "Chorus": a CD
    name, never a sub-section): ``release_disc`` and ``disc_name``. A row's CD is the release
    disc it is paired with; without a stored pairing, its own disc tag on a multi-disc album, or
    on one local disc exactly as long as the release, the medium its place falls in. A song set
    placed apart (``_apply_track_sections``) keeps its own heading. Beside a joined bonus disc an album the
    release names no CD of has its own discs' names (``main_discs``, _main_disc_names). Track rows only; tags never
    change."""
    names = {int(item["position"]): str(item["name"]) for item in disc_names or [] if item.get("name")}
    rows = [row for row in (album or {}).get("track_rows") or []
            if not (row.get("local_extra") or row.get("release_set") or row.get("edition_disc"))]
    if not (names or main_discs) or not rows:
        return album
    untagged = untagged_disc(row.get("disc_number") for row in rows)

    def address(row: dict[str, object]) -> tuple[int, int]:
        return local_disc_number(row.get("disc_number"), untagged), _positive_number(row.get("track_number")) or 0

    paired = {(int(item["disc_number"]), int(item["track_number"])): int(item["release_disc"])
              for item in pairing or [] if item.get("release_disc")}
    discs = {address(row)[0] for row in rows}
    ends = [sum(media_counts[:index + 1]) for index in range(len(media_counts))]
    by_place = len(discs) == 1 and len(media_counts) > 1 and ends and len(rows) == ends[-1]
    for row in rows:
        disc, number = address(row)
        if paired:
            release_disc = paired.get((disc, number))
        elif by_place:
            release_disc = next((index for index, end in enumerate(ends, start=1) if number <= end), None)
        else:
            release_disc = disc if len(discs) > 1 else None
        if release_disc in names:
            row["release_disc"], row["disc_name"] = release_disc, names[release_disc]
    own_names = (main_discs or {}).get(len(discs))
    if own_names and not any(row.get("disc_name") for row in rows):
        by_disc = dict(zip(sorted(discs), enumerate(own_names, start=1)))
        for row in rows:
            place, name = by_disc[address(row)[0]]
            if name:
                row["release_disc"], row["disc_name"] = place, name
    return album


def _title_form(value: object) -> str:
    """A title without case, accents, spacing or punctuation."""
    decomposed = unicodedata.normalize("NFKD", str(value or "")).casefold()
    return "".join(character for character in decomposed if character.isalnum())


def _alternative_album_titles(local_title: object, titles: Iterable[object]) -> list[str]:
    """Other names of the album (shown as "Title (a.k.a. Other title)"): only MusicBrainz's
    own titles, the matched release's and release group's. The local title must name one of
    them (spelled differently, or with or without an edition suffix such as "… (Live)"); the
    others are its alternatives. A tag that names none of them, a typo or a wrong match, has
    no alternative title: that difference is a Data Correction, not another name. An edition is
    left out first, so a subtitle MusicBrainz adds ("Harbour: A Sea Story") is never one."""
    local = _title_form(split_edition(local_title)[0])
    others: dict[str, str] = {}
    named = False
    for title in titles:
        if form := _title_form(title):
            if form in local or local in form:
                named = True
            else:
                others.setdefault(form, str(title).strip())
    return list(others.values()) if local and named else []


_SERIES_TYPE_LABELS = {"Release group series": "Album series", "Release series": "Album series"}


def _series_projection(row: Mapping[str, object]) -> dict[str, object]:
    """A MusicBrainz series for display. Its kind is "series" for a real
    album series and "featured_in" for a list, award or collection; the label is "Featured
    In" for those, else "Album series" for MusicBrainz's release group and
    release series, MusicBrainz's own type otherwise."""
    series_type = row.get("series_type") or None
    kind = "featured_in" if row.get("series_kind") == "featured_in" else "series"
    return {"mbid": str(row["series_mbid"]), "name": row["series_name"], "type": series_type, "kind": kind,
            "type_label": "Featured In" if kind == "featured_in"
            else _SERIES_TYPE_LABELS.get(series_type, series_type or "Series"),
            "musicbrainz_url": f"https://musicbrainz.org/series/{row['series_mbid']}"}


def _album_musicbrainz_series(connection: Any, album_id: object, *,
                              detail: Mapping[str, object] | None = None) -> list[dict[str, object]]:
    """The MusicBrainz series the album is part of, for album details (none: no block)."""
    if not album_id:
        return []
    if detail is None:
        detail = _album_musicbrainz_detail(connection, album_id)
    series = []
    for row in detail.get("series") or []:
        projection = _series_projection(row)
        series.append({**{key: projection[key] for key in ("mbid", "name", "type", "kind", "type_label")},
                       "number": row.get("ordering_number") or None,
                       "musicbrainz_url": projection["musicbrainz_url"]})
    return series


def _series_album_memberships_sql(series_mbid_sql: str) -> str:
    """The decided local albums of the series ``series_mbid_sql`` names, through their
    release group or their certain release (``level`` 1 or 2), without the editions it does not show in the
    query's categories (0957; one whose shown edition just left is no longer hidden)."""
    return f"""
          select listed.* from (
            select decisions.library_id, albums.id as album_id, links.ordering_key, 1 as level
            from integration.musicbrainz_release_group_series links
            join library.local_album_musicbrainz_releases decisions
              on decisions.release_group_mbid = links.release_group_mbid and decisions.state <> 'unresolved'
            join library.local_albums albums
              on albums.library_id = decisions.library_id and albums.album_key = decisions.album_key
            where links.series_mbid = {series_mbid_sql}
            union all
            select decisions.library_id, albums.id, links.ordering_key, 2
            from integration.musicbrainz_release_series links
            join library.local_album_musicbrainz_releases decisions
              on decisions.release_mbid = links.release_mbid and decisions.state = 'release'
            join library.local_albums albums
              on albums.library_id = decisions.library_id and albums.album_key = decisions.album_key
            where links.series_mbid = {series_mbid_sql}
          ) listed
          where not exists (
            select 1 from library.series_hidden_editions hidden
            join library.series_tree_albums shown
              on shown.library_id = hidden.library_id and shown.album_id = hidden.shown_album_id
             and shown.series_mbid = hidden.series_mbid
            where hidden.library_id = listed.library_id and hidden.album_id = listed.album_id
              and hidden.series_mbid = {series_mbid_sql}
              and (%(category_count)s = 0 or hidden.behind && %(visible_categories)s::text[]))
    """


# A series page's albums by key, each with the song count and length its stored gallery card carries: no track or
# file is read. An album without such a card in the scope is left out. The artist is read by each album's key
# (offset 0): joined as a table, the planner read every artist of the library to hash them.
_SERIES_CARD_ROWS_SQL = """
    select artists.id as artist_id, artists.name as artist_name, artists.sort_name as artist_sort_name,
           'owner' as featured_kind, albums.id as album_id, albums.album_key, albums.title as album_title,
           albums.release_year as album_release_year, albums.cover_path as album_cover_path,
           albums.metadata as album_metadata, (card.payload ->> 'track_count')::integer as track_count,
           coalesce((card.payload ->> 'total_duration_seconds')::numeric, 0)::integer as total_duration_seconds
    from library.local_albums albums
    cross join lateral (
      select entries.payload from library.gallery_membership_entries entries
      where entries.library_id = albums.library_id and entries.scope_key = %(scope_key)s
        and entries.album_key = albums.album_key
        and entries.payload ? 'track_count' and not (entries.payload ? 'missing_album_key')
      limit 1
    ) card
    left join lateral (
      select keyed.id, keyed.name, keyed.sort_name from library.local_artists keyed
      where keyed.library_id = albums.library_id and keyed.id = albums.artist_id offset 0
    ) artists on true
    where albums.id = any(%(album_ids)s::bigint[])
"""


def _series_page_rows_sql() -> str:
    """The albums ``%(album_ids)s`` names, each read by its key, with their eligible tracks added up."""
    return f"""
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ),
        search_candidate_album_ids as materialized (
          select library.local_albums.library_id, library.local_albums.id as album_id
          from library.local_albums
          join bootstrap_context on bootstrap_context.library_id = library.local_albums.library_id
          where library.local_albums.id = any(%(album_ids)s::bigint[])
        ),
        {_eligible_album_tracks_cte_sql(candidate_albums_only=True)},
        track_rollups as (
          select eligible_album_tracks.album_id,
                 count(distinct eligible_album_tracks.track_id)::integer as track_count,
                 coalesce(sum(eligible_album_tracks.duration_seconds), 0)::integer as total_duration_seconds
          from eligible_album_tracks
          group by eligible_album_tracks.album_id
        )
        select artists.id as artist_id, artists.name as artist_name, artists.sort_name as artist_sort_name,
               'owner' as featured_kind, albums.id as album_id, albums.album_key, albums.title as album_title,
               albums.release_year as album_release_year, albums.cover_path as album_cover_path,
               albums.metadata as album_metadata, track_rollups.track_count, track_rollups.total_duration_seconds
        from track_rollups
        join library.local_albums albums on albums.id = track_rollups.album_id
        left join lateral (
          select keyed.id, keyed.name, keyed.sort_name from library.local_artists keyed
          where keyed.library_id = albums.library_id and keyed.id = albums.artist_id offset 0
        ) artists on true
    """


def _positive_number(value: object) -> int | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _json_list(value: object) -> list[object]:
    if isinstance(value, str):
        value = json.loads(value)
    return value if isinstance(value, list) else []


def _apply_musicbrainz_track_covers(album: dict[str, object] | None) -> dict[str, object] | None:
    """A track whose matched recording covers a work names the work's original band, "(Ironvale cover)" after
    its title (0762): display only, never a tag."""
    covers = {(_positive_number(item.get("disc_number")) or 0, _positive_number(item.get("track_number")) or 0):
              str(item["original_artist"])
              for item in ((album or {}).get("musicbrainz_release") or {}).get("track_covers") or []}
    if not covers:
        return album
    from music_app.services.musicbrainz_correction_kinds import plain_letters
    from music_app.services.track_rows import _extract_terminal_featured_credit

    def band_key(name: object) -> str:
        # Accents, case and punctuation make no other band; a name of signs alone is compared as it is.
        text = str(name or "").strip()
        return plain_letters(text) or text

    rows = album.get("track_rows") or []
    # A row carries no artist of its own: the album's tracks do.
    performers = {str(track.get("path") or ""): str(track.get("display_artist") or track.get("artist") or "")
                  for track in album.get("tracks") or [] if isinstance(track, Mapping)}
    untagged = untagged_disc(row.get("disc_number") for row in rows)
    for row in rows:
        band = covers.get((local_disc_number(row.get("disc_number"), untagged),
                           _positive_number(row.get("track_number")) or 0))
        # A band playing its own song is no cover, however MusicBrainz marks the recording.
        performer = performers.get(str(row.get("path") or ""), "")
        names = (performer, _extract_terminal_featured_credit(performer)[0], album.get("album_artist"))
        if band and band_key(band) not in {band_key(name) for name in names}:
            row["cover_of_artist"] = band
    return album


_GUEST_JOIN = re.compile(r"\b(?:feat|featuring|ft|with)\b", re.IGNORECASE)


def _release_credit_parts(credit: list[dict[str, object]], album: Mapping[str, object]) -> list[dict[str, str]]:
    """A release track's artist credit as the parts of a credit line: each credited name a part of its own, joined
    as the release joins them ("&", ","). The album's own artist leading the credit is not repeated: what follows a
    guest marker after it reads "feat. …"."""
    from music_app.services.musicbrainz_release_identity import collapsed_credit

    owner = local_inventory_identity_key(album.get("album_artist") or album.get("artist") or "")
    names = [(str(part.get("name") or part.get("artist_name") or "").strip(), str(part.get("join_phrase") or ""),
              str(part.get("artist_mbid") or "")) for part in collapsed_credit(credit)]
    names = [part for part in names if part[0]]
    lead = ""
    while len(names) > 1 and owner and local_inventory_identity_key(names[0][0]) == owner:
        lead = "feat. " if _GUEST_JOIN.search(names.pop(0)[1]) else ""
    return [{**({"lead": lead} if index == 0 and lead else {}), "name": name,
             "join": join if index + 1 < len(names) else "", **({"artist_mbid": mbid} if mbid else {})}
            for index, (name, join, mbid) in enumerate(names)]


def corrected_credit_parts(corrected: str, credits: Iterable[list[dict[str, object]]], album: Mapping[str, object],
                           track: Mapping[str, object] | None = None) -> list[dict[str, str]]:
    """The names of a track's corrected artist, each a part of its own: those of the release's credit that reads so
    (``credits``), else as a tag of the same text would be split."""
    from music_app.services.musicbrainz_release_identity import credit_text
    from music_app.services.track_rows import _track_row_display_values

    credit = next((credit for credit in credits if credit_text(credit) == corrected), None)
    return _release_credit_parts(credit, album) if credit else _track_row_display_values(
        {**(track or {}), "artist": corrected, "secondary_credit": ""}, album=album)[1]


def _apply_corrected_track_credits(album: dict[str, object] | None,
                                   media: object = None) -> dict[str, object] | None:
    """A track whose shown artist is a correction (``display_artist``) gets its credit line from that artist: a
    guest the correction adds shows as "feat. …" under the title though the tag names the album artist alone, and
    each name is a part of its own to link. The names are the matched release's own list for that credit, a track's or
    its recording's, as the correction took it (``media``, read with the album's detail), so two guests joined by "&"
    or "," are two names; a corrected artist neither credits is split as a tag of the same text would be. Track rows
    only; the tags stay."""
    from music_app.services.musicbrainz_release_identity import credit_text
    from music_app.services.track_rows import secondary_credit_text

    corrected = {str(track.get("path") or ""): track for track in (album or {}).get("tracks") or []
                 if isinstance(track, Mapping) and track.get("display_artist")}
    if not corrected:
        return album
    credits = {credit_text(track[kind]): track[kind]
               for medium in (media if isinstance(media, list) else []) if isinstance(medium, Mapping)
               for track in medium.get("tracks") or [] if isinstance(track, Mapping)
               for kind in ("recording_artist_credit", "artist_credit") if isinstance(track.get(kind), list)}
    for row in album.get("track_rows") or []:
        track = corrected.get(str(row.get("path") or ""))
        if track is None:
            continue
        text = str(track["display_artist"])
        parts = corrected_credit_parts(text, [credits[text]] if text in credits else [], album, track)
        row["secondary_artist"] = secondary_credit_text(parts)
        row["secondary_credit"] = [{key: value for key, value in part.items() if key != "artist_mbid"}
                                   for part in parts] or None
        row["corrected_credit_mbids"] = [part.get("artist_mbid", "") for part in parts]
    return album


def _apply_musicbrainz_track_artists(album: dict[str, object] | None) -> dict[str, object] | None:
    """Show the matched release's credit for tracks whose artist tag was lost ("??"):
    nothing when it is the album artist, the credit otherwise. Track rows only, so the
    tag editor still sees the tags as they are."""
    release = (album or {}).get("musicbrainz_release") or {}
    credits = {(int(item.get("disc_number") or 0), int(item.get("track_number") or 0)): item
               for item in release.get("track_artists") or []}
    if not credits:
        return album
    album_artist = str(album.get("album_artist") or "").strip().casefold()
    rows = album.get("track_rows") or []
    untagged = untagged_disc(row.get("disc_number") for row in rows)
    for row in rows:
        item = credits.get((local_disc_number(row.get("disc_number"), untagged),
                            _positive_number(row.get("track_number")) or 0))
        if item is None:
            continue
        credit = str(item["artist"])
        shown = credit.strip().casefold() != album_artist
        row["secondary_artist"] = credit if shown else None
        # A credit of one artist is one name to link; a joined credit stays text.
        row["secondary_credit"] = [{"name": credit, "join": ""}] if shown and len(item.get("artist_mbids") or []) == 1 else None
    return album


def _album_track_credit_keys(album: Mapping[str, object]) -> list[str]:
    """The keys of the names the album's track tags credit, for ``_album_musicbrainz_detail``'s credit galleries."""
    from music_app.services.track_rows import _track_row_display_values

    return sorted({local_inventory_identity_key(part["name"]) for track in album.get("tracks") or []
                   for part in _track_row_display_values(track, album=album)[1]} - {""})


def _link_track_credits(album: dict[str, object] | None,
                        galleries: Mapping[str, object] | None) -> dict[str, object] | None:
    """Each name on a track's credit line that has a gallery in the library opens it: the library artist matched to
    the credited MusicBrainz artist, else the one of that name, else, for a name a correction or the song's title
    shows, the gallery of that name. The galleries come with the album's MusicBrainz detail statement, so this reads
    nothing."""
    from music_app.services.track_rows import title_guest_name

    galleries = galleries or {}
    titles = {str(track.get("path") or ""): track.get("title") for track in (album or {}).get("tracks") or []
              if isinstance(track, Mapping)}
    for row in (album or {}).get("track_rows") or []:
        parts, mbids = row.get("secondary_credit") or [], row.pop("corrected_credit_mbids", None)
        title_guest = local_inventory_identity_key(title_guest_name(titles.get(str(row.get("path") or ""))) or "")
        for part, mbid in zip(parts, mbids or [""] * len(parts)):
            key = local_inventory_identity_key(part["name"])
            # A name a corrected line or a title shows always has a gallery: this album is in it (credited_guests).
            part["artist"] = (galleries.get(mbid) or galleries.get(key)
                              or (part["name"] if mbids is not None or key == title_guest else None))
    return album


# A bonus disc of a join whose edition gives the disc no name.
BONUS_DISC_TITLE = "Bonus Disc"
# This many loose bonus songs of one join stand under a heading; fewer close the track list without one.
BONUS_SUBSECTION_FROM = 4


def joined_bonus_placements(joined: list[Mapping[str, object]]) -> list[dict[str, object]]:
    """Where Album Details shows the bonus songs a bonus-only join put on the album (``joined_rows``), never
    inside a main disc's list:

    - a bonus disc (``bonus_disc``, the matcher's): that disc, after the main discs, named by the bonus album's
      title when that is a name of its own ("Bonus EP"), else by MusicBrainz' title for it, else by its files' disc
      name tag, else "Bonus Disc";
    - loose bonus songs, four or more: after the album's songs, numbered on, under "<EDITION> BONUS TRACKS", or
      "BONUS FROM ANOTHER EDITION" when the bonus album names no edition. Always in capitals;
    - one to three: after the album's songs, numbered on, without a heading.

    Each is marked ``joined_bonus`` with its place in the edition's order, else by the files' own numbers
    (``joined_position``), which the page lists and numbers it by; an album-wide rename in Edit Tags leaves its album
    tag alone, and the edition tag of a disc with a name of its own (``named_disc``). Tags are not changed."""
    from music_app.services.album_bonus_joins import joined_disc_name

    by_join: dict[object, list[Mapping[str, object]]] = {}
    for item in joined:
        if item.get("path"):
            by_join.setdefault(item.get("join_id"), []).append(item)
    placed = []
    for songs in by_join.values():
        songs = sorted(songs, key=lambda song: (
            _positive_number(song.get("position")) or 0, _positive_number(song.get("track_number")) or 0,
            str(song["path"])))
        disc = _positive_number(songs[0].get("bonus_disc"))
        disc_title = _bonus_disc_title(songs) if disc else ""
        edition = str(songs[0].get("edition") or "").strip()
        section = "" if len(songs) < BONUS_SUBSECTION_FROM else (
            f"{edition} bonus tracks".upper() if edition else BONUS_FROM_ANOTHER_EDITION_SECTION)
        for place, song in enumerate(songs, start=1):
            mark = {"path": song["path"], "joined_bonus": True, "joined_position": place}
            if disc:
                placed.append({**mark, "named_disc": bool(joined_disc_name(song)),
                               "edition_disc": {"number": disc, "title": disc_title}})
            else:
                placed.append({**mark, "section": section, "release_set": True,
                               "edition_release_mbid": song.get("release_mbid")})
    return placed


def _bonus_disc_title(songs: list[Mapping[str, object]]) -> str:
    from music_app.services.album_bonus_joins import joined_disc_name
    from music_app.services.disc_album_title import is_disc_label

    tagged = (str(song.get("disc_subtitle") or "").strip() for song in songs)
    return joined_disc_name(songs[0]) or str(songs[0].get("disc_title") or "").strip() \
        or next((name for name in tagged if name and not is_disc_label(name)), BONUS_DISC_TITLE)


def _leftover_placement(item: Mapping[str, object]) -> dict[str, object]:
    if item["outcome"] == "none":
        return {"path": item["path"], "section": LOCAL_EXTRAS_SECTION, "local_extra": True}
    if item["outcome"] == "edition_disc":
        return {"path": item["path"], "edition_disc": {"number": item["disc_position"], "title": item["disc_title"] or ""}}
    if item["outcome"] == "other_release":
        # On the album's Discogs release only: headed by its title, the heading linking it on Discogs.
        title = str(item.get("discogs_title") or "").strip()
        return {"path": item["path"], "section": f"EXTRA - Discogs ({title})" if title else "EXTRA - Discogs",
                "release_set": True, "edition_discogs_release_id": item["discogs_release_id"]}
    if item["outcome"] == "other_edition":
        # Placed like another release's songs, under one heading, each row linking the edition.
        return {"path": item["path"], "section": BONUS_FROM_ANOTHER_EDITION_SECTION, "release_set": True,
                "edition_release_mbid": item["release_mbid"]}
    heading = " • ".join(str(part).strip() for part in (item.get("release_title"), item.get("release_type"))
                         if str(part or "").strip())
    return {"path": item["path"], "section": heading or "Another release", "release_set": True}


def _apply_track_sections(album: dict[str, object] | None,
                          sections: list[dict[str, object]]) -> dict[str, object] | None:
    """Name each track row's sub-section heading ("Bonus EP"); the track table
    shows it between rows inside the disc. Track rows only: tags never change.
    A disc whose own rows (leftover sets are placed apart) repeat a track number has no
    by-position sections, even ones stored before that rule (``repeats_track_number``)."""
    by_path = {str(item["path"]): item for item in sections if item.get("path")}  # leftover sets (0288)
    by_position = {(int(item.get("disc_number") or 0), int(item.get("track_number") or 0)): str(item["section"])
                   for item in sections if not item.get("path")}
    if not album or not (by_position or by_path):
        return album
    rows = album.get("track_rows") or []
    untagged = untagged_disc(row.get("disc_number") for row in rows)
    discs: dict[int, list[dict[str, object]]] = {}
    for row in rows:
        if str(row.get("path") or "") not in by_path:
            discs.setdefault(local_disc_number(row.get("disc_number"), untagged), []).append(row)
    repeating = {disc for disc, disc_rows in discs.items() if repeats_track_number(disc_rows)}
    by_position = {key: section for key, section in by_position.items() if key[0] not in repeating}
    for row in rows:
        leftover = by_path.get(str(row.get("path") or ""))
        if leftover:
            if leftover.get("joined_bonus"):
                row["joined_bonus"], row["joined_position"] = True, leftover["joined_position"]
                if leftover.get("named_disc"):
                    row["named_disc"] = True
            if leftover.get("local_extra") or leftover.get("release_set"):
                row["section"] = str(leftover["section"])
                row["local_extra" if leftover.get("local_extra") else "release_set"] = True
                for edition in ("edition_release_mbid", "edition_discogs_release_id"):
                    if leftover.get(edition):
                        row[edition] = leftover[edition]
            else:
                row["edition_disc"] = dict(leftover["edition_disc"])
            continue
        section = by_position.get((local_disc_number(row.get("disc_number"), untagged),
                                   _positive_number(row.get("track_number")) or 0))
        if section:
            row["section"] = section
    return album


_BARE_BONUS_HEADING = re.compile(r"bonus(?: (?:tracks?|songs?|material))?\s*:?", re.IGNORECASE)


def _apply_edition_section(album: dict[str, object] | None, pages: Mapping[str, object]) -> dict[str, object] | None:
    """Songs only the album's edition has, after its main ones (``edition_own_tracks``, 0765, 0777), stand under
    "<edition> bonus tracks", linking that edition on MusicBrainz, else on Discogs; a heading that already names them
    ("Bonus EP") stays and takes the link. ``edition_on_tracks``: a heading names the edition, so the header does not. Track rows only."""
    if not album:
        return album
    album["edition_on_tracks"] = False
    edition = str(album.get("display_edition") or album.get("edition") or "").strip()
    own = pages.get("edition_own_tracks") or []
    own = {tuple(place) for place in (json.loads(own) if isinstance(own, str) else own)}
    rows = album.get("track_rows") or []
    untagged = untagged_disc(row.get("disc_number") for row in rows)
    placed = [(place, row) for row in rows
              if not (row.get("local_extra") or row.get("release_set") or row.get("edition_disc"))
              and (place := (local_disc_number(row.get("disc_number"), untagged),
                             _positive_number(row.get("track_number")) or 0)) in own]
    # One file at each place: of two, which one is the edition's own is not known.
    if not edition or not own or sorted(place for place, _row in placed) != sorted(own):
        return album
    shared = {row.get("section") for row in rows if not any(row is one for _place, one in placed)}
    for _place, row in placed:
        if not row.get("section") or _BARE_BONUS_HEADING.fullmatch(str(row["section"]).strip()):
            row["section"] = f"{edition} bonus tracks"
            album["edition_on_tracks"] = True
        elif row["section"] in shared:  # A heading over main songs too is not the edition's.
            continue
        if pages.get("state") == "release":
            row["edition_release_mbid"] = pages.get("release_mbid")
        else:
            row["edition_discogs_release_id"] = pages.get("discogs_release_id")
    return album


def _album_musicbrainz_artist_sql(album_filter: str) -> str:
    """One row per album holding its certain MusicBrainz artist; the Problematic Files detail
    reads it inside its keyed row read."""
    return f"""
        select distinct on (album.id) album.id as album_id, identity.artist_mbid::text as mbid,
               artist.canonical_name, artist.disambiguation, artist.discogs_artist_id, identity.tag_differs,
               artist_match.state = 'per_album' as split
        from library.local_albums album
        join library.local_album_artist_identities identity
          on identity.library_id = album.library_id and identity.album_key = album.album_key
        join integration.musicbrainz_artists artist on artist.mbid = identity.artist_mbid
        left join library.local_artist_musicbrainz_matches artist_match
          on artist_match.library_id = album.library_id and artist_match.local_artist_id = album.artist_id
        where {album_filter}
        order by album.id
        """


def _musicbrainz_artist_identity(row: Mapping[str, object] | None) -> dict[str, object] | None:
    if not row or not row.get("mbid"):
        return None
    identity = {"artist_mbid": row["mbid"], "musicbrainz_url": f"https://musicbrainz.org/artist/{row['mbid']}",
                "canonical_name": row.get("canonical_name"), "disambiguation": row.get("disambiguation") or None,
                "tag_differs": bool(row.get("tag_differs")), "split": bool(row.get("split"))}
    if discogs_url := _discogs_artist_url(row.get("discogs_artist_id")):
        identity["discogs_url"] = discogs_url
    return identity


def _discogs_artist_url(discogs_artist_id: object) -> str | None:
    if isinstance(discogs_artist_id, int) and not isinstance(discogs_artist_id, bool) and discogs_artist_id > 0:
        return f"https://www.discogs.com/artist/{discogs_artist_id}"
    return None


def _projected_identities(identities: object) -> list[dict[str, object]]:
    if isinstance(identities, str):
        identities = json.loads(identities)
    return [
        {"artist_mbid": str(item.get("artist_mbid")),
         "musicbrainz_url": f"https://musicbrainz.org/artist/{item.get('artist_mbid')}",
         "canonical_name": item.get("canonical_name"), "disambiguation": item.get("disambiguation") or None,
         "album_count": int(item.get("album_count") or 0)}
        for item in identities or [] if isinstance(item, Mapping) and item.get("artist_mbid")
    ] if isinstance(identities, list) else []


def _projected_collaboration(credit: object) -> list[dict[str, object]]:
    """A settled collaboration's members, in credit order, each with its join phrase and link."""
    return [
        {"name": str(part.get("name") or part.get("artist_name") or ""), "join_phrase": str(part.get("join_phrase") or ""),
         "musicbrainz_url": f"https://musicbrainz.org/artist/{part.get('artist_mbid')}"}
        for part in credit or [] if isinstance(part, Mapping) and part.get("artist_mbid")
    ] if isinstance(credit, list) else []


def _artist_musicbrainz_projection(
    row: Mapping[str, object],
) -> dict[str, object] | None:
    artist_mbid = str(row.get("artist_mbid") or "").strip().lower()
    if not artist_mbid:
        identities = _projected_identities(row.get("artist_identities"))
        # A local name whose albums belong to several MusicBrainz artists.
        if identities:
            return {"identities": identities}
        members = _projected_collaboration(row.get("artist_collaboration"))
        if members:
            return {"collaboration": members}
        return _artist_discogs_projection(row)
    raw_genres = row.get("artist_genres")
    genres = (
        [
            str(genre).strip()
            for genre in raw_genres
            if str(genre or "").strip()
        ][:3]
        if isinstance(raw_genres, (list, tuple))
        else []
    )
    projection = {
        "artist_mbid": artist_mbid,
        "musicbrainz_url": f"https://musicbrainz.org/artist/{artist_mbid}",
        "canonical_name": str(row.get("artist_canonical_name") or "").strip()
        or None,
        "native_name": str(row.get("artist_native_name") or "").strip() or None,
        "country": str(row.get("artist_country") or "").strip() or None,
        "genres": genres or ["Genre unavailable"],
    }
    credit_name = str(row.get("artist_credit_name") or "").strip()
    if credit_name:
        # Matched through a release credit: "credited as 3 Crows".
        projection["credited_as"] = credit_name
    discogs_artist_id = row.get("artist_discogs_artist_id")
    if isinstance(discogs_artist_id, int) and not isinstance(discogs_artist_id, bool) and discogs_artist_id > 0:
        projection["discogs_url"] = f"https://www.discogs.com/artist/{discogs_artist_id}"
    return projection


def _artist_discogs_projection(row: Mapping[str, object]) -> dict[str, object] | None:
    """An artist MusicBrainz lacks, with a certain Discogs identity: Discogs stands in for MusicBrainz in
    the Gallery header (country, top genres) and the Artist info panel, whose Discogs link labels it."""
    discogs_artist_id = row.get("artist_discogs_identity_id")
    if not isinstance(discogs_artist_id, int) or isinstance(discogs_artist_id, bool) or discogs_artist_id <= 0:
        return None
    raw_genres = row.get("artist_discogs_genres")
    genres = [str(genre).strip() for genre in raw_genres if str(genre or "").strip()][:3] \
        if isinstance(raw_genres, (list, tuple)) else []
    return {"source": "discogs", "discogs_url": f"https://www.discogs.com/artist/{discogs_artist_id}",
            "country": str(row.get("artist_discogs_country") or "").strip() or None, "genres": genres}


def _artist_musicbrainz_projection_from_rows(
    rows: list[object],
    *,
    artist: str = "",
) -> dict[str, object] | None:
    return _artist_group_musicbrainz_projection(
        [
            (payload.get("artist_name"), _artist_musicbrainz_projection(payload))
            for payload in map(_row_mapping, rows)
        ],
        artist=artist,
    )


def _artist_group_musicbrainz_projection(
    entries: list[tuple[object, object]],
    *,
    artist: str = "",
) -> dict[str, object] | None:
    """The Gallery artist's projection from (local artist name, projection) rows.

    The one all rows agree on; otherwise, when an alias-combined group mixes
    artists (Rhapsody with Luca Turilli's Rhapsody), the one of the group's own
    local artist, then the one MusicBrainz names like the group itself.
    """
    consistent = _consistent_artist_musicbrainz_projection([projection for _name, projection in entries])
    if consistent is not None or not artist:
        return consistent
    artist_key = local_inventory_identity_key(artist)
    own = _consistent_artist_musicbrainz_projection([
        projection for name, projection in entries
        if local_inventory_identity_key(str(name or "")) == artist_key
    ])
    if own is not None:
        return own
    return _consistent_artist_musicbrainz_projection([
        projection for _name, projection in entries
        if isinstance(projection, dict) and artist_key in {
            local_inventory_identity_key(projection.get("canonical_name") or ""),
            local_inventory_identity_key(projection.get("native_name") or ""),
        }
    ])


def _consistent_artist_musicbrainz_projection(
    projections: list[object],
) -> dict[str, object] | None:
    projection = None
    for candidate in projections:
        if not isinstance(candidate, dict):
            continue
        if projection is None:
            projection = candidate
        elif candidate != projection:
            return None
    return projection


def _merge_missing_albums_into_artist_groups(
    artist_groups: list[dict[str, object]],
    missing_albums: list[dict[str, object]],
    *,
    alias_to_canonical: Mapping[str, object] | None = None,
) -> None:
    groups_by_artist = {
        _artist_display_dedupe_key(str(group.get("artist") or "")): group
        for group in artist_groups
    }
    for album in missing_albums:
        artist = _canonical_artist_name(
            album.get("album_artist") or "Unknown Artist", alias_to_canonical or {},
        )
        artist_key = _artist_display_dedupe_key(artist)
        group = groups_by_artist.get(artist_key)
        if group is None:
            group = {
                "artist": artist,
                "artist_display": _artist_tree_display_value(artist),
                "albums": [],
                "sections": [],
            }
            groups_by_artist[artist_key] = group
            artist_groups.append(group)
        albums = group.setdefault("albums", [])
        if isinstance(albums, list):
            _replace_active_albums_with_missing(albums, [album])
            albums.sort(
                key=lambda item: (
                    _coerce_int(item.get("year")) if item.get("year") else 9999,
                    str(item.get("name") or "").casefold(),
                )
            )
    artist_groups.sort(
        key=lambda group: artist_collation_key(group.get("artist") or "")
    )


def _replace_active_albums_with_missing(
    albums: list[dict[str, object]],
    missing_albums: list[dict[str, object]],
) -> None:
    missing_keys = {
        str(album.get("key") or album.get("album_ref") or "").strip()
        for album in missing_albums
    }
    albums[:] = [
        album
        for album in albums
        if str(album.get("key") or album.get("album_ref") or "").strip()
        not in missing_keys
    ]
    albums.extend(missing_albums)
    albums.sort(
        key=lambda item: (
            _coerce_int(item.get("year")) if item.get("year") else 9999,
            str(item.get("name") or "").casefold(),
            str(item.get("key") or item.get("album_ref") or "").casefold(),
        )
    )


def _album_payloads_from_groups(
    artist_groups: Iterable[Mapping[str, object]],
) -> list[dict[str, object]]:
    albums: list[dict[str, object]] = []
    seen_album_objects: set[int] = set()
    for group in artist_groups:
        for album in group.get("albums") or []:
            if not isinstance(album, dict) or id(album) in seen_album_objects:
                continue
            seen_album_objects.add(id(album))
            albums.append(album)
    return albums


def _search_artist_group_sort_key(artist_display: str, *, query: str) -> tuple[object, ...]:
    artist = str(artist_display or "").strip()
    return (
        _artist_match_rank(query, artist, set()),
        artist.casefold(),
    )


def _search_artist_groups(rows: list[object], *, query: str = "") -> list[dict[str, object]]:
    artist_groups = []
    grouped_rows = sorted(
        _group_rows_by_artist_identity(rows),
        key=lambda grouped: _search_artist_group_sort_key(grouped[0], query=query),
    )
    for artist_display, artist_rows in grouped_rows:
        albums = _root_album_browse_album_payloads(
            artist_rows,
            artist_display,
            include_total_duration_seconds=True,
        )
        if not albums:
            continue
        artist_group = {
            "artist": artist_display,
            "artist_display": _artist_tree_display_value(artist_display),
            "albums": albums,
            # Query-scoped gallery results only need preview cards; they do not
            # consume duplicate section payloads during the initial render.
            "sections": [],
        }
        artist_musicbrainz = _artist_musicbrainz_projection_from_rows(artist_rows, artist=artist_display)
        if artist_musicbrainz is not None:
            artist_group["artist_musicbrainz"] = artist_musicbrainz
        artist_groups.append(artist_group)
    return artist_groups


def _top_search_selected_artist(
    artist_groups: list[dict[str, object]],
    *,
    query: str,
    canonical_to_aliases: Mapping[str, object] | None = None,
    kept_artist: str = "",
) -> str:
    """The artist a search auto-selects.

    A refresh of a search names the artist it had selected (``kept_artist``):
    while that artist still matches, the search keeps it, so a tag save that
    changes which owner ranks first does not move the search to another artist.

    A query naming an artist keeps the ranked best match. A title-only query
    ("Divine Comedy") names nobody, so every group ties and the alphabetical
    first, often one track artist of a compilation, would hide the rest:
    select the artist owning the most matching albums instead, counting each
    album once for its owner (a compilation's album owner, not its credits).
    """
    if not str(query or "").strip():
        return ""
    artists = [str(group.get("artist") or "").strip() for group in artist_groups]
    artists = [artist for artist in artists if artist]
    if not artists:
        return ""
    kept_key = _artist_display_dedupe_key(kept_artist) if str(kept_artist or "").strip() else ""
    if kept_key:
        for artist in artists:
            if _artist_display_dedupe_key(artist) == kept_key:
                return artist
    aliases_by_artist = canonical_to_aliases or {}

    def aliases(artist: str) -> list[object]:
        value = aliases_by_artist.get(artist)
        return list(value) if isinstance(value, (list, tuple, set)) else []

    if any(_artist_name_matches_search_query(query, artist, aliases(artist)) for artist in artists):
        return artists[0]
    def owned_album_count(group: Mapping[str, object]) -> int:
        # A group lists every matching album its artist appears on; it owns
        # those whose album artist is that artist (or one of its aliases).
        artist = str(group.get("artist") or "").strip()
        names = {_artist_display_dedupe_key(name) for name in [artist, *aliases(artist)] if str(name or "").strip()}
        return sum(
            1 for album in group.get("albums") or []
            if isinstance(album, Mapping) and _artist_display_dedupe_key(str(album.get("album_artist") or "")) in names
        )

    counts = [owned_album_count(group) for group in artist_groups if str(group.get("artist") or "").strip()]
    best = max(counts)
    # Ties keep the existing group order. When no artist owns a matching album (the
    # title is only a track on someone else's compilation), no artist is selected.
    return artists[counts.index(best)] if best else ""


def _typed_search_selected_artist(
    search_rows: list[object] | None,
    missing_album_rows: list[object] | None,
    *,
    query: str,
    view_state: Mapping[str, object],
    alias_to_canonical: Mapping[str, object],
    canonical_to_aliases: Mapping[str, object],
) -> str:
    """The artist typing this search selects, from names alone; a URL naming it shows what typing shows."""
    found = [artist for artist, _ in _group_rows_by_artist_identity(
        _canonicalize_artist_rows(list(search_rows or []), alias_to_canonical),
    )]
    found.extend(
        _canonical_artist_name(album.get("album_artist") or "Unknown Artist", alias_to_canonical)
        for album in _missing_album_projection_payloads(
            list(missing_album_rows or []),
            view_state=view_state,
            query=query,
            alias_to_canonical=alias_to_canonical,
            canonical_to_aliases=canonical_to_aliases,
        )
    )
    return min(found, key=lambda artist: _search_artist_group_sort_key(artist, query=query), default="")


def _artists_sidebar_from_groups(
    artist_groups: list[dict[str, object]],
    *,
    alphabetical: bool = False,
) -> list[dict[str, object]]:
    sidebar = [
        {
            "artist": str(group.get("artist") or "").strip(),
            "artist_display": _artist_tree_display_value(
                group.get("artist_display") or group.get("artist")
            ),
            "count": len(group.get("albums") or []),
        }
        for group in artist_groups
        if str(group.get("artist") or "").strip()
    ]
    # Search ranks artists to choose its best match; the Artist Tree itself
    # always keeps the library's normal alphabetical order.
    if alphabetical:
        sidebar.sort(key=lambda item: (
            artist_collation_key(item["artist_display"] or item["artist"]),
            artist_collation_key(item["artist"]),
        ))
    return sidebar


def _merge_artist_groups_for_sidebar(
    primary_groups: list[dict[str, object]],
    extra_groups: list[dict[str, object]],
    *,
    artists: Iterable[object] | None = None,
) -> list[dict[str, object]]:
    merged: list[dict[str, object]] = []
    seen_keys: set[str] = set()
    selected_keys = {
        _artist_display_dedupe_key(artist)
        for artist in (artists or [])
        if str(artist or "").strip()
    }
    for group in [*list(primary_groups or []), *list(extra_groups or [])]:
        group_artist = str(group.get("artist") or "").strip()
        if not group_artist:
            continue
        artist_key = _artist_display_dedupe_key(group_artist)
        if selected_keys and artist_key not in selected_keys:
            continue
        if artist_key in seen_keys:
            continue
        seen_keys.add(artist_key)
        merged.append(group)
    return merged


def _search_rows_include_artist(rows: Iterable[object], artist: str) -> bool:
    artist_key = local_inventory_identity_key(artist)
    return bool(artist_key) and any(
        local_inventory_identity_key(str(_row_mapping(row).get("artist_name") or "")) == artist_key
        for row in rows
    )


def _search_tree_artist_groups(
    canonical_rows: list[object],
    missing_album_rows: list[object],
    *,
    query: str,
    view_state: Mapping[str, object],
    alias_to_canonical: Mapping[str, str],
    canonical_to_aliases: Mapping[str, list[str]],
) -> list[dict[str, object]]:
    groups = _search_artist_groups(canonical_rows, query=query)
    _merge_missing_albums_into_artist_groups(
        groups,
        _missing_album_projection_payloads(
            missing_album_rows,
            view_state=view_state,
            query=query,
            alias_to_canonical=alias_to_canonical,
            canonical_to_aliases=canonical_to_aliases,
        ),
        alias_to_canonical=alias_to_canonical,
    )
    return groups


def _exact_search_tree_groups(
    exact_artist_match: str,
    selected_groups: list[dict[str, object]],
    search_groups: list[dict[str, object]],
    evidence_rows: Iterable[object],
    *,
    query: str,
    canonical_to_aliases: Mapping[str, list[str]],
) -> list[dict[str, object]]:
    """The tree of a query that names an artist exactly: that artist, the groups the selection
    renders, and each other artist whose name matches the query or whose own content does (a
    track its album credits to the album's artist, or its own album's title). Another artist's
    credit on an album never adds that album."""
    direct_content_artists = set()
    for row in evidence_rows:
        evidence = _row_mapping(row)
        source_artist_id = _coerce_int(evidence.get("source_artist_id"))
        if (
            source_artist_id > 0 and source_artist_id in (evidence.get("search_matched_track_artist_ids") or [])
            or evidence.get("search_album_title_match") is True
            and _album_artist_relationship([evidence]) == "owned"
        ):
            direct_content_artists.add(_artist_display_dedupe_key(evidence.get("artist_name")))
    matching_artists = [
        str(group.get("artist") or "").strip()
        for group in search_groups
        if _artist_display_dedupe_key(group.get("artist")) in direct_content_artists
        or _artist_name_matches_search_query(
            query,
            str(group.get("artist") or "").strip(),
            canonical_to_aliases.get(str(group.get("artist") or "").strip(), []),
        )
    ]
    return _merge_artist_groups_for_sidebar(
        selected_groups,
        search_groups,
        artists=[
            exact_artist_match,
            *(group.get("artist") for group in selected_groups),
            *matching_artists,
        ],
    )


def _directory_path(value: object) -> str:
    path = str(value or "").strip()
    if not path:
        return ""
    last_separator = max(path.rfind("\\"), path.rfind("/"))
    return path[:last_separator] if last_separator > 0 else ""


def _selected_artist_sections(albums: list[dict[str, object]]) -> list[dict[str, object]]:
    return [{"title": "Albums", "albums": albums}] if albums else []


def _selected_artist_playback_context(albums: list[dict[str, object]]) -> dict[str, object] | None:
    if not gallery_has_playable_albums(albums):
        return None
    return build_gallery_playback_context(
        kind="artist_page",
        ordered_albums=albums,
    )


def _family_all_albums(query_params: Mapping[str, object] | None) -> bool:
    """The viewer's choice (a saved preference the page sends): the family's bands show every album of theirs."""
    return str((query_params or {}).get("family_albums") or "").strip().casefold() == "all"


def _selected_artist_family_display_mode(query_params: Mapping[str, object] | None) -> str:
    value = (query_params or {}).get("selected_artist_family_display_mode") or (query_params or {}).get("family_display")
    normalized = str(value or "").strip().casefold()
    return normalized if normalized == "chronological" else "grouped"


def _build_artist_page_gallery_payload(artist_ref: str) -> dict[str, object]:
    return {
        "artist_ref": artist_ref,
        "payload_source": "top_level_selected_artist_payload",
        "artist_groups_field": "artist_groups",
        "primary_artist_groups_field": "primary_artist_groups",
        "family_artist_groups_field": "family_artist_groups",
        "related_artists_field": "related_artists",
        "artist_family_filters_field": "artist_family_filters",
        "album_count_field": "album_count",
        "artist_count_field": "artist_count",
        "playback_context_field": "playback_context",
        "listen_through_scope_candidates_field": "listen_through_scope_candidates",
    }


def _visible_album_clause(
    album_ref: str,
    *,
    category_count: str = "%(category_count)s",
    visible_categories: str = "%(visible_categories)s::text[]",
) -> str:
    """The album visibility predicate. Its default text (bind parameters) is pinned; the gallery header
    batch passes column references to decide every header's visibility in one statement."""
    return f"""
             not ({album_ref}.metadata ? 'stray_duplicate_of')
             and (
             {category_count} = 0
             or ({album_ref}.metadata #>> '{{root_provenance,primary_category}}') = any({visible_categories})
             or exists (
               select 1
               from jsonb_array_elements_text(
                 coalesce(
                   {album_ref}.metadata #> '{{root_provenance,categories}}',
                   '[]'::jsonb
                 )
               ) as root_categories(category)
               where root_categories.category = any({visible_categories})
             )
             or (
               'main_library' = any({visible_categories})
               and coalesce({album_ref}.metadata #>> '{{root_provenance,primary_category}}', '') = ''
               and coalesce(
                 jsonb_array_length(
                   coalesce(
                     {album_ref}.metadata #> '{{root_provenance,categories}}',
                     '[]'::jsonb
                   )
                 ),
                 0
               ) = 0
             )
             )
    """.strip()


def _headers_visible_albums_sql() -> str:
    """For each gallery header's category set (%(headers)s: jsonb rows of scope_key, category_count and
    visible_categories), the given albums it shows: one statement for every header of a publication."""
    return f"""
        select headers.scope_key, album.id as album_id
        from jsonb_to_recordset(%(headers)s) as headers(
          scope_key text, category_count integer, visible_categories text[])
        cross join lateral (
          select keyed.* from library.local_albums keyed
          where keyed.id = any(%(gallery_album_ids)s::bigint[])
          offset 0
        ) album
        where ({_visible_album_clause(
            "album", category_count="headers.category_count", visible_categories="headers.visible_categories")})
    """


def _file_root_active_sql(file_ref: str, *, cue_media_ref: str | None = None) -> str:
    """A file is shown unless its root was removed (inactive): kept for its return, never shown
    (FTC-LIBROOTS-026). One primary-key lookup per file. A CUE logical track has no file row; with
    ``cue_media_ref`` its media source's root decides instead."""
    root_id = (
        f"coalesce({file_ref}.library_root_id, {cue_media_ref}.library_root_id)"
        if cue_media_ref else f"{file_ref}.library_root_id"
    )
    return f"""not exists (
            select 1 from library.library_roots as inactive_root
            where inactive_root.id = {root_id}
              and inactive_root.is_active is false
          )"""


def _eligible_album_tracks_cte_sql(
    *,
    materialized: bool = True,
    candidate_albums_only: bool = False,
    include_track_override_defaults: bool = True,
) -> str:
    materialization = "materialized" if materialized else "not materialized"
    track_override_defaults = (
        """
        track_override_defaults as materialized (
          select distinct on (
            library.exception_overrides.library_id,
            library.exception_overrides.track_id
          )
            library.exception_overrides.library_id,
            library.exception_overrides.track_id,
            library.exception_overrides.override_payload
          from library.exception_overrides
          where library.exception_overrides.track_id is not null
          order by
            library.exception_overrides.library_id,
            library.exception_overrides.track_id,
            library.exception_overrides.id
        ),
        """
        if include_track_override_defaults
        else ""
    )
    track_grouping = """
          group by
            library.local_tracks.library_id,
            library.local_tracks.album_id,
            library.local_tracks.id
    """
    sql = f"""
        {track_override_defaults}
        eligible_album_tracks as {materialization} (
          select
            library.local_tracks.library_id,
            library.local_tracks.album_id,
            library.local_tracks.id as track_id, max(library.local_tracks.duration_seconds) as duration_seconds
{_LIBRARY_ELIGIBLE_TRACKS_FROM}
          left join library.cue_track_segments
            on library.cue_track_segments.track_id = library.local_tracks.id
          left join library.cue_programs
            on library.cue_programs.id = library.cue_track_segments.program_id
           and library.cue_programs.library_id = library.local_tracks.library_id
           and library.cue_programs.is_active is true
           and library.cue_programs.is_valid is true
          left join library.cue_media_sources
            on library.cue_media_sources.id = library.cue_track_segments.media_source_id
           and library.cue_media_sources.library_id = library.local_tracks.library_id
          left join lateral jsonb_to_record(
            case when library.local_track_files.scan_file_entry_is_object is true
              then library.local_track_files.metadata #> '{{scan_cache,file_entry}}'
              else '{{}}'::jsonb end
          ) as source_file_classification(exception_type text, local_album_membership_problem text) on true
          left join library.exception_overrides as path_override
            on path_override.library_id = library.local_tracks.library_id
           and path_override.track_key = library.local_track_files.private_path
          left join track_override_defaults as track_override
            on track_override.library_id = library.local_tracks.library_id
           and track_override.track_id = library.local_tracks.id
           and path_override.id is null
          where lower(btrim(coalesce(
            case
              when path_override.override_payload ? 'exception_type'
              then path_override.override_payload ->> 'exception_type'
              when track_override.override_payload ? 'exception_type'
              then track_override.override_payload ->> 'exception_type'
              else source_file_classification.exception_type
            end,
            ''
          ))) not in ('interview', 'non-album rarity', 'non album rarity', 'custom collection')
          and coalesce(source_file_classification.local_album_membership_problem, '') = ''
          and {_file_root_active_sql("library.local_track_files", cue_media_ref="library.cue_media_sources")}
          and (
            (
              library.cue_programs.id is not null
              and library.cue_media_sources.id is not null
            )
            or (
              library.local_track_files.id is not null
              and not exists (
                select 1
                from library.cue_media_sources active_cue_media
                join library.cue_track_segments active_cue_segment
                  on active_cue_segment.media_source_id = active_cue_media.id
                join library.cue_programs active_cue_program
                  on active_cue_program.id = active_cue_segment.program_id
                 and active_cue_program.library_id = active_cue_media.library_id
                 and active_cue_program.is_active is true
                 and active_cue_program.is_valid is true
                where active_cue_media.library_id = library.local_tracks.library_id
                  and active_cue_media.private_path = library.local_track_files.private_path
              )
            )
          )
          {track_grouping}
        )
    """.strip()
    if not candidate_albums_only:
        return sql
    # The named albums' tracks, then each track's files, each read through its index (offset 0 keeps every
    # lookup keyed): cost follows the albums asked for. A join let the planner, misjudging the eligible rows,
    # pair each candidate album with a full read of the library's files: 2.3 billion comparisons for 14,671
    # albums (measured 2026-12-01).
    return sql.replace(_LIBRARY_ELIGIBLE_TRACKS_FROM, _CANDIDATE_ELIGIBLE_TRACKS_FROM, 1).replace(
        "library.local_tracks.", "candidate_track.").replace("library.local_track_files.", "candidate_file.")


_LIBRARY_ELIGIBLE_TRACKS_FROM = """
          from library.local_tracks
          join bootstrap_context
            on bootstrap_context.library_id = library.local_tracks.library_id

          left join library.local_track_files
            on library.local_track_files.track_id = library.local_tracks.id
           and library.local_track_files.scan_cache_stale is false""".strip("\n")
# Tracks by album alone: an album's tracks are its library's, and a library_id predicate let the
# planner, without statistics, AND in the library_id-prefixed index and walk the library.
_CANDIDATE_ELIGIBLE_TRACKS_FROM = """
          from search_candidate_album_ids
          join bootstrap_context
            on bootstrap_context.library_id = search_candidate_album_ids.library_id
          cross join lateral (
            select keyed.* from library.local_tracks keyed
            where keyed.album_id = search_candidate_album_ids.album_id
            offset 0
          ) as candidate_track
          left join lateral (
            select keyed.* from library.local_track_files keyed
            where keyed.track_id = candidate_track.id and keyed.scan_cache_stale is false
            offset 0
          ) as candidate_file on true""".strip("\n")


# Reads the split groups of the named albums' own artists only (_split_album_groups_cte_sql).
_GALLERY_ALBUM_ARTISTS_FILTER = """
              and split_match.local_artist_id in (
                select keyed.artist_id from library.local_albums keyed
                where keyed.id = any(%(gallery_album_ids)s::bigint[]))"""


# Reads the split groups of the statement's own artists only (its ``target_artists``): every row such a statement
# joins the groups on is one of them, so a request for artists none of whom is split reads no split artist's albums.
_TARGET_ARTISTS_SPLIT_FILTER = """
              and split_match.local_artist_id in (select target_artists.id from target_artists)"""


def _root_gallery_membership_sql(*, candidate_albums_only: bool = False) -> str:
    # Reuse the exact eligibility predicate; membership returns identities, ordering fields and each album's
    # eligible track count and duration (root-gallery-v7), which page cards and previews read from the payload
    # instead of the album's tracks and files.
    eligible_tracks = _eligible_album_tracks_cte_sql(
        materialized=True,
        candidate_albums_only=candidate_albums_only,
    )
    album_rollups = """
        select library_id, album_id, count(*)::integer as track_count,
          coalesce(sum(duration_seconds), 0)::integer as total_duration_seconds
        from eligible_album_tracks group by library_id, album_id
    """
    candidate_albums = """
        search_candidate_album_ids as (
          select library_id, id as album_id from library.local_albums
          where id = any(%(gallery_album_ids)s::bigint[])
        ),
    """ if candidate_albums_only else ""
    if candidate_albums_only:
        # A publication's affected albums: start from those with an eligible track and read each album, its
        # featured artists and each artist by key in a lateral lookup (offset 0), so the read stays with those
        # albums even on tables with no statistics yet (case 55's shape). Same rows as the library-wide form
        # below. The eligible tracks are already only the candidates' (their CTE joins them): driving from
        # their distinct albums needs no semi-join, which the planner ran as a nested loop over the
        # materialized tracks (estimated one row): 22 million comparisons for 2,000 albums, over 2 h for a
        # 14,671-album journal replay (measured 2026-12-01).
        # A split name's labels (D2 S2) are read for the candidates' own album artists only: a label
        # depends on all of its artist's albums, never on another artist's.
        split_groups = _split_album_groups_cte_sql(artist_filter_sql=_GALLERY_ALBUM_ARTISTS_FILTER)
        return f"""
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library' and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner' limit 1
        ), {split_groups}, {candidate_albums} {eligible_tracks}
        select distinct artist.id as artist_id,
          coalesce(artist_group.group_label, artist.name) as artist_name,
          artist.sort_name as artist_sort_name, featured.featured_kind,
          album.id as album_id, album.album_key,
          album.title as album_title, album.release_year as album_release_year,
          candidate.track_count, candidate.total_duration_seconds
        from ({album_rollups}) candidate
        join bootstrap_context on bootstrap_context.library_id = candidate.library_id
        join lateral (
          select keyed.* from library.local_albums keyed
          where keyed.id = candidate.album_id and keyed.library_id = bootstrap_context.library_id
          offset 0
        ) album on true
        join lateral (
          select keyed.* from library.local_album_featured_artists keyed
          where keyed.library_id = album.library_id and keyed.album_id = album.id
          offset 0
        ) featured on true
        join lateral (
          select keyed.* from library.local_artists keyed
          where keyed.id = featured.artist_id and keyed.library_id = album.library_id
          offset 0
        ) artist on true
        {_split_album_group_join_sql(album_id="album.id", artist_id="artist.id")}
        where ({_visible_album_clause("album")});
    """
    return f"""
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library' and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner' limit 1
        ), {_split_album_groups_cte_sql()}, {candidate_albums} {eligible_tracks}
        select distinct artist.id as artist_id,
          coalesce(artist_group.group_label, artist.name) as artist_name,
          artist.sort_name as artist_sort_name, featured.featured_kind,
          album.id as album_id, album.album_key,
          album.title as album_title, album.release_year as album_release_year,
          rollup.track_count, rollup.total_duration_seconds
        from library.local_artists artist
        join bootstrap_context on bootstrap_context.library_id = artist.library_id
        join library.local_album_featured_artists featured
          on featured.library_id = artist.library_id and featured.artist_id = artist.id
        join library.local_albums album on album.id = featured.album_id
          and album.library_id = artist.library_id
        {_split_album_group_join_sql(album_id="album.id", artist_id="artist.id")}
        join ({album_rollups}) rollup
          on rollup.library_id = album.library_id and rollup.album_id = album.id
        where ({_visible_album_clause("album")});
    """


def _split_album_groups_cte_sql(
    library_ids_sql: str = "select library_id from bootstrap_context", *, artist_filter_sql: str = "",
) -> str:
    """Same-name artists MusicBrainz splits per album (D2 S2, "Twin Name (Poland)"): each proven
    album's group label, as the 0192 view ``library.local_album_artist_groups`` labels it.

    The view itself is not read: the planner builds it over every album and identity before
    filtering (about 60 ms and 5.5k buffers per query on a 14,851-album library). This starts
    from the few ``per_album`` artists and reads only their albums, so every other artist pays
    one probe of this small set and keeps its name. A Postgres test keeps the labels equal to
    the view's proven albums; its labels follow the rules below, which the view predates.
    ``library_ids_sql`` selects the libraries read (the browse queries' own); ``artist_filter_sql``
    narrows the artists further (album details read only the album's own)."""
    from music_app.services.country_names import country_names_sql_literal

    country_names = country_names_sql_literal()
    return f"""
        split_album_groups as materialized (
          with split_artists as (
            select split_match.library_id, split_match.local_artist_id as artist_id
            from library.local_artist_musicbrainz_matches split_match
            where split_match.state = 'per_album'
              and split_match.library_id in ({library_ids_sql}){artist_filter_sql}
          ), proven as (
            select albums.id as album_id, albums.artist_id, identities.artist_mbid
            from split_artists
            join library.local_albums albums
              on albums.library_id = split_artists.library_id and albums.artist_id = split_artists.artist_id
            join library.local_album_artist_identities identities
              on identities.library_id = albums.library_id and identities.album_key = albums.album_key
          ), described as (
            select distinct proven.artist_id, proven.artist_mbid,
                   nullif(btrim(remote.disambiguation), '') as disambiguation,
                   -- The place: the country, else the area MusicBrainz gives ("Springfield", 0257).
                   coalesce(country.name, nullif(btrim(remote.area_name), '')) as country,
                   case remote.artist_kind
                     when 'Person' then 'Person' when 'Group' then 'Band' when 'Orchestra' then 'Orchestra'
                     when 'Choir' then 'Choir' when 'Character' then 'Character'
                   end as kind
            from proven
            join integration.musicbrainz_artists remote on remote.mbid = proven.artist_mbid
            left join lateral (
              select coalesce({country_names} ->> upper(countries.country_code),
                              countries.country_name, countries.country_code) as name
              from integration.musicbrainz_artist_countries countries
              where countries.artist_mbid = proven.artist_mbid
              order by countries.country_code
              limit 1
            ) country on true
          ), candidates as (
            -- Each identity's
            -- labels in order of preference. With a known place (the full country name, else the
            -- area MusicBrainz gives): the place, then
            -- the type ("Person", "Band"), then MusicBrainz's disambiguation, then both country
            -- and disambiguation. Without one: the type, then the disambiguation. Last, the
            -- MBID's start. Everyone starts at their first choice;
            -- only labels that collide within the name step down, round by round.
            select artist_id, artist_mbid, 1 as choice,
                   array_remove(case when country is not null
                     then array[country, kind, disambiguation, country || ', ' || disambiguation]
                     else array[kind, disambiguation] end
                     || left(artist_mbid::text, 8), null) as choices
            from described
          ), round_1 as (
            select artist_id, artist_mbid, choices,
                   case when choice < cardinality(choices)
                             and count(*) over (partition by artist_id, choices[choice]) > 1
                        then choice + 1 else choice end as choice
            from candidates
          ), round_2 as (
            select artist_id, artist_mbid, choices,
                   case when choice < cardinality(choices)
                             and count(*) over (partition by artist_id, choices[choice]) > 1
                        then choice + 1 else choice end as choice
            from round_1
          ), round_3 as (
            select artist_id, artist_mbid, choices,
                   case when choice < cardinality(choices)
                             and count(*) over (partition by artist_id, choices[choice]) > 1
                        then choice + 1 else choice end as choice
            from round_2
          ), round_4 as (
            select artist_id, artist_mbid, choices,
                   case when choice < cardinality(choices)
                             and count(*) over (partition by artist_id, choices[choice]) > 1
                        then choice + 1 else choice end as choice
            from round_3
          ), qualified as (
            select artist_id, artist_mbid, choices[choice] as qualifier from round_4
          )
          select proven.album_id, proven.artist_id,
                 split_artist.name || ' (' || qualified.qualifier || ')' as group_label,
                 proven.artist_mbid
          from proven
          join qualified on qualified.artist_id = proven.artist_id and qualified.artist_mbid = proven.artist_mbid
          -- By key: joined, the planner may read every artist, although most libraries split none.
          cross join lateral (select keyed.name from library.local_artists keyed
                              where keyed.id = proven.artist_id offset 0) split_artist
        )
    """.strip()


def _split_album_group_join_sql(*, album_id: str, artist_id: str) -> str:
    """``artist_group``: the album's split group when ``artist_id`` owns it, else nulls;
    the row's artist name is then ``coalesce(artist_group.group_label, <name>)``."""
    return f"""
        left join split_album_groups artist_group
          on artist_group.album_id = {album_id}
         and artist_group.artist_id = {artist_id}
    """.strip()


# Facts few artists have, each with its own block of a gallery statement: a name MusicBrainz splits per album, a
# settled collaboration, a Discogs identity standing in for MusicBrainz.
_ARTIST_FACTS = frozenset({"split", "collaboration", "discogs"})


def _page_artist_facts(connection: Any, *, album_ids: list[int] | None = None,
                       artist_keys: list[str] | None = None) -> dict[object, Mapping[str, object]]:
    """The facts of the named albums' artists, or of the named artists, by artist id; an artist without one is left
    out."""
    return {fact["artist_id"]: fact for fact in connection.execute(_PAGE_ARTIST_FACTS_SQL, {
        "facts_album_ids": album_ids or [], "facts_artist_keys": artist_keys or []}).fetchall()}


def _rows_with_artist_facts(connection: Any, build_sql: Callable[..., str], params: Mapping[str, object], *,
                            album_ids: list[int] | None = None, artist_keys: list[str] | None = None) -> list[object]:
    """The rows of a gallery statement for the named albums or artists, as ``build_sql()`` with every block answers
    them. Planning the blocks of ``_ARTIST_FACTS`` cost each page more than reading it, so one keyed read finds the few
    artists that have such a fact: a collaboration and a Discogs identity belong to the artist and are filled in from
    it; a split name decides each album's label, order and MusicBrainz artist, so its block runs where one is shown."""
    facts = _page_artist_facts(connection, album_ids=album_ids, artist_keys=artist_keys)
    blocks = frozenset({"split"} if any(fact["split"] for fact in facts.values()) else ())
    rows = list(connection.execute(build_sql(facts=blocks), params).fetchall())
    if not facts:
        return rows
    return [{**row, **{column: facts[row["artist_id"]][column] for column in _ARTIST_FACT_COLUMNS}}
            if row["artist_id"] in facts else row for row in rows]


_ARTIST_FACT_COLUMNS = (
    "artist_collaboration", "artist_discogs_identity_id", "artist_discogs_country", "artist_discogs_genres",
)
# One row for each artist that has a fact, so most pages read none.
_PAGE_ARTIST_FACTS_SQL = """
    with active_library as materialized (
      select library.libraries.id as library_id
      from app.bootstrap_owners
      join library.libraries
        on library.libraries.owner_account_id = app.bootstrap_owners.account_id
       and library.libraries.name = 'Local Library' and library.libraries.library_kind = 'local'
      where app.bootstrap_owners.owner_key = 'local-bootstrap-owner' limit 1
    ), page_artists as materialized (
      select featured.library_id, featured.artist_id
      from active_library
      cross join unnest(%(facts_album_ids)s::bigint[]) as named(album_id)
      cross join lateral (
        select keyed.library_id, keyed.artist_id from library.local_album_featured_artists keyed
        where keyed.library_id = active_library.library_id and keyed.album_id = named.album_id offset 0
      ) featured
      union
      select artists.library_id, artists.id
      from active_library
      join library.local_artists artists
        on artists.library_id = active_library.library_id and artists.artist_key = any(%(facts_artist_keys)s::text[])
    )
    select page_artists.artist_id,
           coalesce(artist_match.state = 'per_album', false) as split,
           collaboration.credit as artist_collaboration,
           discogs.discogs_artist_id as artist_discogs_identity_id,
           discogs.country as artist_discogs_country,
           discogs.genres as artist_discogs_genres
    from page_artists
    left join lateral (
      select keyed.state from library.local_artist_musicbrainz_matches keyed
      where keyed.library_id = page_artists.library_id and keyed.local_artist_id = page_artists.artist_id offset 0
    ) artist_match on true
    left join lateral (
      select keyed.credit from library.local_artist_musicbrainz_collaborations keyed
      where artist_match.state = 'collaboration' and keyed.status = 'auto'
        and keyed.library_id = page_artists.library_id and keyed.local_artist_id = page_artists.artist_id offset 0
    ) collaboration on true
    left join lateral (
      select keyed.discogs_artist_id, keyed.genres,
             (select remote.country from integration.discogs_artists remote where remote.id = keyed.discogs_artist_id)
               as country
      from library.local_artist_discogs_identities keyed
      where keyed.library_id = page_artists.library_id and keyed.local_artist_id = page_artists.artist_id
        and keyed.state = 'found' and keyed.certainty_tier is null offset 0
    ) discogs on true
    where artist_match.state = 'per_album' or collaboration.credit is not null or discogs.discogs_artist_id is not null
"""


def _split_name_columns_sql(artist_name: str, facts: frozenset[str]) -> str:
    """The row's artist name, a split group's label in its place, and that label."""
    if "split" not in facts:
        return f"""{artist_name} as artist_name,
          null::text as artist_group_label,"""
    return f"""coalesce(artist_group.group_label, {artist_name}) as artist_name,
          artist_group.group_label as artist_group_label,"""


def _split_groups_cte_for(facts: frozenset[str], **options: str) -> str:
    return f"{_split_album_groups_cte_sql(**options)}," if "split" in facts else ""


def _artist_mbid_sql(facts: frozenset[str]) -> str:
    # A split name's proven album takes its own MusicBrainz artist.
    return ("coalesce(artist_match.artist_mbid, artist_group.artist_mbid)" if "split" in facts
            else "artist_match.artist_mbid")


def _artist_musicbrainz_projection_columns_sql(facts: frozenset[str] = _ARTIST_FACTS) -> str:
    identities = "artist_identities.identities" if "split" in facts else "null::jsonb"
    collaboration = "artist_collaboration.credit" if "collaboration" in facts else "null::jsonb"
    discogs = (("discogs_identity.discogs_artist_id", "discogs_identity_artist.country", "discogs_identity.genres")
               if "discogs" in facts else ("null::bigint", "null::text", "null::text[]"))
    return f"""
          {_artist_mbid_sql(facts)}::text as artist_mbid,
          musicbrainz_artist.canonical_name as artist_canonical_name,
          musicbrainz_artist.preferred_native_name as artist_native_name,
          musicbrainz_artist.discogs_artist_id as artist_discogs_artist_id,
          artist_match.credit_name as artist_credit_name,
          {identities} as artist_identities,
          {collaboration} as artist_collaboration,
          coalesce(artist_country.country_name, artist_country.country_code)
            as artist_country,
          coalesce(artist_genres.names, array[]::text[]) as artist_genres,
          {discogs[0]} as artist_discogs_identity_id,
          {discogs[1]} as artist_discogs_country,
          {discogs[2]} as artist_discogs_genres,
    """.strip()


def _artist_fact_joins_sql(*, library_id: str, artist_id: str, facts: frozenset[str] = _ARTIST_FACTS) -> str:
    """The two facts that hang on the artist alone, each at most one row by its key: the certain Discogs identity
    that stands in for an artist MusicBrainz lacks, and a settled collaboration's credit (D2, 0399), whose members
    each link to MusicBrainz on their own. Only those named in ``facts``."""
    discogs = f"""
        left join library.local_artist_discogs_identities discogs_identity
          on discogs_identity.library_id = {library_id}
         and discogs_identity.local_artist_id = {artist_id}
         and discogs_identity.state = 'found'
         and discogs_identity.certainty_tier is null
        left join integration.discogs_artists discogs_identity_artist
          on discogs_identity_artist.id = discogs_identity.discogs_artist_id
    """.strip() if "discogs" in facts else ""
    collaboration = f"""
        left join library.local_artist_musicbrainz_matches collaboration_match
          on collaboration_match.library_id = {library_id}
         and collaboration_match.local_artist_id = {artist_id}
         and collaboration_match.state = 'collaboration'
        left join library.local_artist_musicbrainz_collaborations artist_collaboration
          on artist_collaboration.library_id = collaboration_match.library_id
         and artist_collaboration.local_artist_id = collaboration_match.local_artist_id
         and artist_collaboration.status = 'auto'
    """.strip() if "collaboration" in facts else ""
    return f"{discogs}\n        {collaboration}".strip()


# The facts that hang on the artist alone (_artist_fact_joins_sql).
_TARGET_ARTIST_FACTS = frozenset({"discogs", "collaboration"})


def _target_artist_facts_cte_for(facts: frozenset[str]) -> str:
    """For a statement with ``target_artists``: the artist facts its page needs, read once per artist of the request
    and not once per album row. Every row such a statement joins them on is one of those artists."""
    if not facts & _TARGET_ARTIST_FACTS:
        return ""
    columns = [*(("discogs_identity.discogs_artist_id", "discogs_identity.genres", "discogs_identity_artist.country")
                 if "discogs" in facts else ()),
               *(("artist_collaboration.credit",) if "collaboration" in facts else ())]
    joins = _artist_fact_joins_sql(library_id="target_artists.library_id", artist_id="target_artists.id", facts=facts)
    return f"""
        target_artist_facts as materialized (
          select target_artists.id as local_artist_id, {", ".join(columns)}
          from target_artists
          {joins}
        ),"""


def _target_artist_fact_joins_sql(*, artist_id: str, facts: frozenset[str]) -> str:
    """The aliases the projection columns read, filled from the statement's target_artist_facts."""
    if not facts & _TARGET_ARTIST_FACTS:
        return ""
    # The projection columns name the row discogs_identity for the Discogs facts.
    row = "discogs_identity" if "discogs" in facts else "artist_collaboration"
    joins = f"""
        left join target_artist_facts {row}
          on {row}.local_artist_id = {artist_id}
    """.strip()
    if "discogs" in facts:
        joins += "\n        left join lateral (select discogs_identity.country) discogs_identity_artist on true"
        if "collaboration" in facts:
            joins += "\n        left join lateral (select discogs_identity.credit) artist_collaboration on true"
    return joins


def _artist_musicbrainz_projection_joins_sql(
    *,
    library_id: str,
    artist_id: str,
    album_id: str,
    facts: frozenset[str] = _ARTIST_FACTS,
    target_artist_facts: bool = False,
) -> str:
    # With "split" in ``facts`` the query defines split_album_groups (_split_album_groups_cte_sql).
    artist_mbid = _artist_mbid_sql(facts)
    split_join = _split_album_group_join_sql(album_id=album_id, artist_id=artist_id) if "split" in facts else ""
    artist_fact_joins = (_target_artist_fact_joins_sql(artist_id=artist_id, facts=facts) if target_artist_facts
                         else _artist_fact_joins_sql(library_id=library_id, artist_id=artist_id, facts=facts))
    identities_joins = f"""
        left join library.local_artist_musicbrainz_matches split_match
          on split_match.library_id = {library_id}
         and split_match.local_artist_id = {artist_id}
         and split_match.state = 'per_album'
        left join lateral (
          -- The MusicBrainz artists a split local name's albums belong to (Amarok).
          select jsonb_agg(jsonb_build_object(
                   'artist_mbid', grouped.artist_mbid, 'canonical_name', grouped.canonical_name,
                   'disambiguation', grouped.disambiguation, 'album_count', grouped.album_count)
                 order by grouped.album_count desc, grouped.canonical_name, grouped.artist_mbid) as identities
          from (
            select identity.artist_mbid::text as artist_mbid, identity_artist.canonical_name,
                   identity_artist.disambiguation, count(*) as album_count
            from library.local_albums identity_album
            join library.local_album_artist_identities identity
              on identity.library_id = identity_album.library_id
             and identity.album_key = identity_album.album_key
            join integration.musicbrainz_artists identity_artist
              on identity_artist.mbid = identity.artist_mbid
            -- The first tests depend only on the outer row: other artists, and a split
            -- name's proven albums (their own artist above), skip the scan.
            where split_match.local_artist_id is not null
              and artist_group.artist_mbid is null
              and identity_album.library_id = {library_id}
              and identity_album.artist_id = {artist_id}
              -- Not a bonus album whose songs a bonus-only join put on its main album (album_bonus_joins).
              and not exists (
                select 1 from library.album_bonus_joins joins
                where joins.library_id = identity_album.library_id and joins.bonus_album_key = identity_album.album_key
                  and joins.state = 'joined' and joins.applied_at is not null)
            group by 1, 2, 3
          ) grouped
        ) artist_identities on true
    """.strip() if "split" in facts else ""
    return f"""
        {split_join}
        left join library.local_artist_musicbrainz_matches artist_match
          on artist_match.library_id = {library_id}
         and artist_match.local_artist_id = {artist_id}
         and artist_match.state = 'matched'
         and artist_match.artist_mbid is not null
        -- The artist's own MusicBrainz row, by key: joined on the two-sided key above, the planner hashes or
        -- merges every stored artist against the rows, a read that grows with the artists MusicBrainz data holds.
        left join lateral (
          select keyed.* from integration.musicbrainz_artists keyed where keyed.mbid = {artist_mbid} offset 0
        ) musicbrainz_artist on true
        {artist_fact_joins}
        left join lateral (
          select
            (array_agg(countries.country_code order by countries.country_code))[1] as country_code,
            (array_agg(countries.country_name order by countries.country_code))[1] as country_name
          from integration.musicbrainz_artist_countries countries
          where countries.artist_mbid = {artist_mbid}
        ) artist_country on true
        left join lateral (
          select array_agg(
            display_genres.tag_name order by display_genres.display_rank
          ) as names
          from integration.musicbrainz_artist_display_genres display_genres
          where display_genres.artist_mbid = {artist_mbid}
            and display_genres.display_rank <= 3
        ) artist_genres on true
        {identities_joins}
    """.strip()


def _album_source_genre_sql(album: str) -> str:
    """The genres ``album`` (an alias with library_id and album_key) has of its own outside its MusicBrainz release
    group, as the card shows them, or null: its matched Discogs release's stored names (0966: which names and how
    spelled is that migration's function), whether or not MusicBrainz knows the album. Three primary-key reads. A
    further per-album source is added here, after this one, and nowhere else."""
    return f"""(
              select nullif(discogs_release.genre_pill_names, '{{}}'::text[])
              from integration.discogs_releases discogs_release
              where discogs_release.id = {discogs_release_id_sql(album)}
            )"""


def _album_genre_sql(album_id: str, *, album: str = "") -> str:
    """The gallery card's genre pills (A2): the matched MusicBrainz release group's genres,
    most-voted first (as stored), then its other tags that a stored class (0412) calls a genre, by votes, under
    the genre they name (moods, junk and unclassified tags never show, nor a name voted below zero); each name once,
    at most 20. Else the album's own genres from another source (``_album_source_genre_sql``). Else the album
    artist's first MusicBrainz genre: an album's own genres, wherever from, say more than its artist's one. Keyed
    lookups per album (the classes by primary key); each later source is read only when the one before has none.
    ``album`` names the caller's own local_albums row, which is then not read again."""
    genre_album = (f"(select {album}.library_id, {album}.album_key, {album}.artist_id) genre_album" if album
                   else f"library.local_albums genre_album where genre_album.id = {album_id}")
    return f"""(
          select coalesce(
            (
              select nullif(array(
                select shown.name from (
                  select distinct on (lower(candidate.name)) candidate.*
                  from (
                    select btrim(genre.value ->> 'name') as name, 0 as source, 0 as votes, genre.position
                    from jsonb_array_elements(case when jsonb_typeof(release_group.genres) = 'array'
                                                   then release_group.genres else '[]'::jsonb end)
                      with ordinality as genre(value, position)
                    -- A name voted below zero is one its listeners turned down: not shown (as for the artist's genre).
                    where coalesce((genre.value ->> 'count')::integer, 0) >= 0
                    union all
                    select coalesce(classes.genre_name, btrim(tag.value ->> 'name')), 1,
                           coalesce((tag.value ->> 'count')::integer, 0), tag.position
                    from jsonb_array_elements(case when jsonb_typeof(release_group.tags) = 'array'
                                                   then release_group.tags else '[]'::jsonb end)
                      with ordinality as tag(value, position)
                    join integration.musicbrainz_tag_classes classes
                      on classes.tag_normalized = lower(normalize(btrim(tag.value ->> 'name'), NFC))
                    where classes.tag_class = 'genre' and coalesce((tag.value ->> 'count')::integer, 0) >= 0
                  ) candidate
                  where candidate.name <> ''
                  order by lower(candidate.name), candidate.source, candidate.votes desc, candidate.position
                ) shown
                order by shown.source, shown.votes desc, shown.position limit 20
              ), '{{}}'::text[])
              from library.local_album_musicbrainz_releases genre_decision
              join integration.musicbrainz_release_groups release_group
                on release_group.mbid = genre_decision.release_group_mbid
              where genre_decision.library_id = genre_album.library_id
                and genre_decision.album_key = genre_album.album_key
            ),
            {_album_source_genre_sql("genre_album")},
            (
              select array[artist_genre.tag_name]
              from library.local_artist_musicbrainz_matches genre_match
              -- The first name of the display genres view (0171), by the artist's key: the view, joined here, ranks
              -- every artist's tags for each album asked.
              cross join lateral (
                select tags.tag_name from integration.musicbrainz_artist_tags tags
                where tags.artist_mbid = genre_match.artist_mbid and tags.is_genre and tags.vote_count >= 0
                order by tags.vote_count desc, tags.tag_normalized limit 1
              ) artist_genre
              where genre_match.library_id = genre_album.library_id
                and genre_match.local_artist_id = genre_album.artist_id
                and genre_match.state = 'matched'
            )
          )
          from {genre_album}
        ) as album_genres"""


def _plan_keyed_reads(connection) -> None:
    """Every read of a root page, sidebar or preview transaction is keyed by the page's albums, the tree's first
    window or the previewed artists. On a small or freshly seeded library the planner would rather scan whole
    tables, which reads more than the keyed rows (0374, 0323); sequential scans stay off to the transaction's end."""
    connection.execute("SET LOCAL enable_seqscan = off")


# The first-start preview's artist order; 0379 indexes these expressions verbatim (test_postgres_migrations).
_FIRST_START_ARTIST_ORDER = (
    "regexp_replace(translate(lower(coalesce(nullif(sort_name, ''), name)), U&'\\2018\\2019', U&'\\0027\\0027'), "
    "'^[[:punct:][:space:]]+', '')",
    "coalesce(nullif(sort_name, ''), name)",
    "regexp_replace(translate(lower(name), U&'\\2018\\2019', U&'\\0027\\0027'), '^[[:punct:][:space:]]+', '')",
    "name",
)


def _first_start_artist_names_sql(limit: int) -> str:
    """The first ``limit`` artists in sort order with a visible album, walking 0379's index: each candidate's
    albums are looked up by key (offset 0), and the walk stops at the last one kept."""
    return f"""
        select name as artist_name
        from library.local_artists
        where library_id = (
            select library.libraries.id
            from app.bootstrap_owners
            join library.libraries
              on library.libraries.owner_account_id = app.bootstrap_owners.account_id
             and library.libraries.name = 'Local Library'
             and library.libraries.library_kind = 'local'
            where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
            limit 1
          )
          and exists (
            select 1
            from library.local_album_featured_artists featured
            join library.local_albums album
              on album.id = featured.album_id
             and ({_visible_album_clause("album")})
            where featured.artist_id = library.local_artists.id
            offset 0
          )
        order by {", ".join(_FIRST_START_ARTIST_ORDER)}
        limit {max(1, int(limit))}
    """


def _keep_preview_albums(artist_groups: list[dict[str, object]], limit: int) -> None:
    """Each artist's first album, then the others in their groups' order, ``limit`` albums in all."""
    kept = [group["albums"][:1] for group in artist_groups]
    room = limit - sum(len(albums) for albums in kept)
    for group, albums in zip(artist_groups, kept):
        extra = group["albums"][1:1 + max(0, room)]
        room -= len(extra)
        group["albums"] = albums + extra


def _balanced_preview_entries(entries, limit: int) -> list[dict[str, object]]:
    """Each artist's first entry, then the earliest others by year, title and key, ``limit`` albums in all."""
    first, others = {}, []
    for entry in entries:
        if entry.get("album_id") is None:
            continue
        if entry["artist_id"] not in first:
            first[entry["artist_id"]] = entry
        else:
            others.append(entry)
    required = list(first.values())[:limit]
    taken = {entry["album_id"] for entry in required}
    others.sort(key=lambda entry: (_coerce_int(entry.get("album_release_year")) or 9999,
                                   str(entry.get("album_title") or "").casefold(), str(entry["album_key"])))
    for entry in others:
        if len(required) >= limit:
            break
        if entry["album_id"] not in taken:
            taken.add(entry["album_id"])
            required.append(entry)
    return required


def _with_track_rollups(rows, occurrences) -> list[dict[str, object]]:
    """Album rows with the eligible track count and duration their membership payloads carry (root-gallery-v7)."""
    rollups = {occurrence["album_id"]: occurrence for occurrence in occurrences if occurrence.get("album_id") is not None}
    return [{**row, "track_count": int(rollups.get(row["album_id"], {}).get("track_count") or 0),
             "total_duration_seconds": int(rollups.get(row["album_id"], {}).get("total_duration_seconds") or 0)}
            for row in rows]


def _root_gallery_page_rows_sql(*, named_artists: bool = False, facts: frozenset[str] = _ARTIST_FACTS) -> str:
    """The page's albums by key, with their artists, covers and MusicBrainz facts; with ``named_artists``, only
    the artists whose keys ``artist_keys`` holds. Each album's eligible track count and duration ride in its
    membership payload (root-gallery-v7): no track or file is read."""
    artist_clause = (
        "and library.local_artists.artist_key = any(%(artist_keys)s::text[])" if named_artists else "")
    shown_name = ("coalesce(artist_group.group_label, album_rows.artist_name)" if "split" in facts
                  else "album_rows.artist_name")
    return f"""
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ),
        {_split_groups_cte_for(facts, artist_filter_sql=_GALLERY_ALBUM_ARTISTS_FILTER)}
        album_rows as (
          select distinct
            library.local_artists.id as artist_id,
            library.local_artists.name as artist_name,
            library.local_artists.sort_name as artist_sort_name,
            featured.featured_kind,
            library.local_albums.library_id,
            library.local_albums.library_id as album_library_id,
            library.local_albums.id as album_id,
            library.local_albums.album_key,
            library.local_albums.title as album_title,
            library.local_albums.release_year as album_release_year,
            library.local_albums.cover_path as album_cover_path,
            library.local_albums.metadata as album_metadata
          from library.local_albums
          join bootstrap_context
            on bootstrap_context.library_id = library.local_albums.library_id
          -- Each named album's artists by key: joined, the planner reads every album's artists once.
          cross join lateral (
            select keyed.* from library.local_album_featured_artists keyed
            where keyed.library_id = library.local_albums.library_id and keyed.album_id = library.local_albums.id
            offset 0
          ) as featured
          join library.local_artists
            on library.local_artists.library_id = featured.library_id
           and library.local_artists.id = featured.artist_id
          where library.local_albums.id = any(%(gallery_album_ids)s::bigint[])
            and ({_visible_album_clause("library.local_albums")})
            {artist_clause}
        )
        select
          album_rows.artist_id,
          {_split_name_columns_sql("album_rows.artist_name", facts)}
          album_rows.artist_sort_name,
          album_rows.featured_kind,
          album_rows.album_id,
          album_rows.album_key,
          album_rows.album_title,
          album_rows.album_release_year,
          album_rows.album_cover_path,
          album_rows.album_library_id,
          album_rows.album_metadata,
          {_album_genre_sql("album_rows.album_id")},
          {_artist_musicbrainz_projection_columns_sql(facts)}
          case
            when cover_candidate_snapshots.album_id is null then null
            else jsonb_build_object(
              'search_kind', cover_candidate_snapshots.search_kind,
              'automatic_improvement_revision',
                cover_candidate_snapshots.automatic_improvement_revision,
              'seen_automatic_improvement_revision',
                cover_candidate_snapshots.seen_automatic_improvement_revision
            )
          end as cover_candidate_snapshot
        from album_rows
        left join library.local_album_cover_candidate_snapshots cover_candidate_snapshots
          on cover_candidate_snapshots.album_id = album_rows.album_id
        {_artist_musicbrainz_projection_joins_sql(
            library_id="album_rows.library_id",
            artist_id="album_rows.artist_id",
            album_id="album_rows.album_id",
            facts=facts,
        )}
        order by
          coalesce(nullif(album_rows.artist_sort_name, ''), album_rows.artist_name),
          {shown_name},
          album_rows.album_release_year nulls last,
          album_rows.album_title,
          album_rows.album_key;
    """


def _selected_artist_sql(facts: frozenset[str] = _ARTIST_FACTS, *, guests: bool = False) -> str:
    """The selected artists' visible albums with their tracks; with ``guests``, also those ``credited_guest_albums``
    found (its parameters)."""
    credits = "guest_credits" if guests else "library.local_album_featured_artists"
    return f"""
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ),
        target_artists as (
          select
            library.local_artists.id,
            library.local_artists.library_id,
            library.local_artists.name,
            library.local_artists.sort_name{", library.local_artists.artist_key" if guests else ""}
          from library.local_artists
          join bootstrap_context
            on bootstrap_context.library_id = library.local_artists.library_id
          where library.local_artists.artist_key = any(%(artist_keys)s::text[]){GUEST_TARGET_ARTISTS_SQL if guests else ""}
        ),{GUEST_CREDITS_CTE if guests else ""}
        {_split_groups_cte_for(facts, artist_filter_sql=_TARGET_ARTISTS_SPLIT_FILTER)}
        {_target_artist_facts_cte_for(facts)}
        selected_artist_albums as (
          select distinct
            target_artists.id as artist_id,
            target_artists.name as artist_name,
            target_artists.sort_name as artist_sort_name,
            {credits}.featured_kind,
            library.local_albums.library_id,
            library.local_albums.id as album_id,
            library.local_albums.album_key,
            library.local_albums.title as album_title,
            library.local_albums.release_year as album_release_year,
            library.local_albums.cover_path as album_cover_path,
            library.local_albums.library_id as album_library_id,
            library.local_albums.metadata as album_metadata,
            {_album_genre_sql("library.local_albums.id", album="library.local_albums")}
          from target_artists
          join {credits}
            on {credits}.library_id = target_artists.library_id
           and {credits}.artist_id = target_artists.id
          join library.local_albums
            on library.local_albums.id = {credits}.album_id
           and ({_visible_album_clause("library.local_albums")})
        )
        select
          selected_artist_albums.artist_id,
          {_split_name_columns_sql("selected_artist_albums.artist_name", facts)}
          selected_artist_albums.artist_sort_name,
          selected_artist_albums.featured_kind,
          selected_artist_albums.album_id,
          selected_artist_albums.album_key,
          selected_artist_albums.album_title,
          selected_artist_albums.album_release_year,
          selected_artist_albums.album_cover_path,
          selected_artist_albums.album_library_id,
          selected_artist_albums.album_metadata,
          selected_artist_albums.album_genres,
          {_artist_musicbrainz_projection_columns_sql(facts)}
          library.local_tracks.id as track_id,
          library.local_tracks.track_key,
            coalesce(
                (select c.payload->'fields'->>'title'
                 from library.cue_corrections c
                 where c.library_id = library.local_tracks.library_id
                   and c.track_id = library.local_tracks.id
                   and c.base_program_id = library.cue_programs.id
                   and c.correction_kind = 'metadata' and c.status = 'active'
                 order by c.updated_at desc, c.id desc limit 1),
                library.local_tracks.title
            ) as track_title,
          library.local_tracks.disc_number,
          library.local_tracks.track_number,
          library.local_tracks.duration_seconds,
          case when library.cue_programs.id is not null
            then library.local_tracks.track_key end as cue_segment_ref,
          library.cue_programs.source_kind as cue_source_kind,
          library.cue_programs.source_status as cue_source_status,
            (select c.payload->'fields'
             from library.cue_corrections c
             where c.library_id = library.local_tracks.library_id
               and c.track_id = library.local_tracks.id
               and c.base_program_id = library.cue_programs.id
               and c.correction_kind = 'metadata' and c.status = 'active'
             order by c.updated_at desc, c.id desc limit 1) as cue_metadata_correction,
            coalesce(
                (select (c.payload->>'start_frame')::bigint
                 from library.cue_corrections c
                 where c.library_id = library.local_tracks.library_id
                   and c.track_id = library.local_tracks.id
                   and c.base_program_id = library.cue_programs.id
                   and c.correction_kind = 'boundary' and c.status = 'active'
                 order by c.updated_at desc, c.id desc limit 1),
                library.cue_track_segments.start_frame
            ) as cue_effective_start_frame,
            coalesce(
                (select (c.payload->>'start_frame')::bigint
                 from library.cue_track_segments next_segment
                 join library.cue_corrections c on c.track_id = next_segment.track_id
                 where next_segment.program_id = library.cue_track_segments.program_id
                   and next_segment.program_ordinal = library.cue_track_segments.program_ordinal + 1
                   and c.library_id = library.local_tracks.library_id
                   and c.base_program_id = library.cue_programs.id
                   and c.correction_kind = 'boundary' and c.status = 'active'
                 order by c.updated_at desc, c.id desc limit 1),
                library.cue_track_segments.end_frame
            ) as cue_effective_end_frame,
          case when library.cue_programs.id is null
            then library.local_track_files.private_path end as file_private_path,
          library.local_track_files.file_volume_id || ':' || library.local_track_files.file_object_id as file_number,
          case when library.cue_programs.id is null
            then library.local_track_files.metadata #> '{{scan_cache,file_entry}}'
          end as file_entry,
          coalesce(
            library.local_track_files.library_root_id,
            library.cue_media_sources.library_root_id
          ) as file_library_root_id,
          library.local_track_files.metadata ->> 'library_root_category' as file_library_root_category,
          exception_override.override_payload ->> 'exception_type' as exception_type,
          exception_override.override_payload ->> 'custom_collection_name' as custom_collection_name,
          coalesce(
            exception_override.override_payload ? 'exception_type',
            false
          ) as exception_override_present
        from selected_artist_albums
        {_artist_musicbrainz_projection_joins_sql(
            library_id="selected_artist_albums.library_id",
            artist_id="selected_artist_albums.artist_id",
            album_id="selected_artist_albums.album_id",
            facts=facts,
            target_artist_facts=True,
        )}
        join library.local_tracks
          on library.local_tracks.library_id = selected_artist_albums.library_id
         and library.local_tracks.album_id = selected_artist_albums.album_id
        left join library.local_track_files
          on library.local_track_files.track_id = library.local_tracks.id
         and library.local_track_files.scan_cache_stale is false
        left join library.cue_track_segments
          on library.cue_track_segments.track_id = library.local_tracks.id
        left join library.cue_programs
          on library.cue_programs.id = library.cue_track_segments.program_id
         and library.cue_programs.library_id = library.local_tracks.library_id
         and library.cue_programs.is_active is true
         and library.cue_programs.is_valid is true
        left join library.cue_media_sources
          on library.cue_media_sources.id = library.cue_track_segments.media_source_id
         and library.cue_media_sources.library_id = library.local_tracks.library_id
        left join lateral (
          select library.exception_overrides.override_payload
          from library.exception_overrides
          where library.exception_overrides.library_id = selected_artist_albums.library_id
            and (
              library.exception_overrides.track_key = library.local_track_files.private_path
              or library.exception_overrides.track_id = library.local_tracks.id
            )
          order by
            case
              when library.exception_overrides.track_key = library.local_track_files.private_path then 0
              when library.exception_overrides.track_id = library.local_tracks.id then 1
              else 2
            end,
            library.exception_overrides.id
          limit 1
        ) exception_override on true
        where (
          (
            library.cue_programs.id is not null
            and library.cue_media_sources.id is not null
          )
          or (
            library.local_track_files.id is not null
            and not exists (
              select 1
              from library.cue_media_sources active_cue_media
              join library.cue_track_segments active_cue_segment
                on active_cue_segment.media_source_id = active_cue_media.id
              join library.cue_programs active_cue_program
                on active_cue_program.id = active_cue_segment.program_id
                 and active_cue_program.library_id = active_cue_media.library_id
               and active_cue_program.is_active is true
               and active_cue_program.is_valid is true
              where active_cue_media.library_id = library.local_tracks.library_id
                and active_cue_media.private_path = library.local_track_files.private_path
            )
          )
        )
        order by
          selected_artist_albums.album_release_year nulls last,
          selected_artist_albums.album_title,
          selected_artist_albums.album_key,
          library.local_tracks.disc_number nulls last,
          library.local_tracks.track_number nulls last,
          library.local_tracks.title,
          library.local_tracks.track_key;
    """


def _album_detail_sql() -> str:
    query = """
        with bootstrap_context as (
          select
            library.libraries.id as library_id,
            app.bootstrap_owners.account_id as account_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ),
        __SPLIT_ALBUM_GROUPS__,
        -- The album's genres, once: as a column of the rows they were worked out again for each song.
        opened_album_genres as materialized (
          select __ALBUM_GENRE__
          from library.local_albums opened_album
          join bootstrap_context on bootstrap_context.library_id = opened_album.library_id
          where opened_album.album_key = %(album_key)s
        ),
        legacy_scrobble_counts as (
          select
            integration.listen_history.track_key,
            count(*)::int as scrobble_count
          from integration.listen_history
          join bootstrap_context
            on bootstrap_context.library_id = integration.listen_history.library_id
           and bootstrap_context.account_id = integration.listen_history.account_id
          join library.local_tracks
            on library.local_tracks.library_id = integration.listen_history.library_id
           and library.local_tracks.track_key = integration.listen_history.track_key
          join library.local_albums
            on library.local_albums.library_id = library.local_tracks.library_id
           and library.local_albums.id = library.local_tracks.album_id
           and library.local_albums.album_key = %(album_key)s
          where integration.listen_history.source_family in (
            'runtime_listen_history_adapter',
            'phase_6_json_file_backfill'
          )
            and integration.listen_history.scrobble_status = 'scrobbled'
          group by integration.listen_history.track_key
        ),
        measured_scrobble_counts as (
          select t.track_key,count(*)::int as scrobble_count
          from integration.listen_history h
          join bootstrap_context b on b.library_id=h.library_id and b.account_id=h.account_id
          join library.local_tracks t on t.id=h.track_id and t.library_id=h.library_id
          join library.local_albums
            on library.local_albums.library_id = t.library_id
           and library.local_albums.id = t.album_id
           and library.local_albums.album_key = %(album_key)s
          where h.source_family='rendered_local_listen_session' and h.scrobble_status='scrobbled'
          group by t.track_key
        ),
        scrobble_counts as (
          select track_key,sum(scrobble_count)::int as scrobble_count
          from (select * from legacy_scrobble_counts union all select * from measured_scrobble_counts) counts
          group by track_key
        ),
        track_preferences as (
          select
            app.track_preferences.track_key,
            app.track_preferences.rating,
            app.track_preferences.love_tier
          from app.track_preferences
          join bootstrap_context
            on bootstrap_context.library_id = app.track_preferences.library_id
           and bootstrap_context.account_id = app.track_preferences.account_id
          join library.local_tracks
            on library.local_tracks.library_id = app.track_preferences.library_id
           and library.local_tracks.track_key = app.track_preferences.track_key
          join library.local_albums
            on library.local_albums.library_id = library.local_tracks.library_id
           and library.local_albums.id = library.local_tracks.album_id
           and library.local_albums.album_key = %(album_key)s
        ),
        ignored_repair_rollup as (
          select
            library.local_track_files.private_path as file_private_path,
            array_agg(
              library.ignored_repairs.repair_key
              order by library.ignored_repairs.repair_key
            ) as ignored_repair_keys
          from library.local_track_files
          join library.local_tracks
            on library.local_tracks.id = library.local_track_files.track_id
          join bootstrap_context
            on bootstrap_context.library_id = library.local_tracks.library_id
          join library.local_albums
            on library.local_albums.id = library.local_tracks.album_id
           and library.local_albums.library_id = library.local_tracks.library_id
          join library.ignored_repairs
            on library.ignored_repairs.library_id = library.local_albums.library_id
           and (
                (
                  library.ignored_repairs.repair_key ~ '::problem-album::[^:]+$'
                  and library.local_albums.album_key = nullif(
                    library.ignored_repairs.metadata ->> 'album_key',
                    ''
                  )
                )
                or (
                  library.ignored_repairs.repair_key !~ '::problem-album::[^:]+$'
                  and library.local_track_files.private_path = split_part(library.ignored_repairs.repair_key, '::', 1)
                )
           )
          where library.local_albums.album_key = %(album_key)s
            and library.local_track_files.scan_cache_stale is false
          group by library.local_track_files.private_path
        )
        select
          library.local_artists.id as artist_id,
          coalesce(
            nullif(library.local_albums.metadata ->> 'album_artist', ''),
            library.local_artists.name
          ) as artist_name,
          library.local_artists.sort_name as artist_sort_name,
          library.local_albums.id as album_id,
          library.local_albums.album_key,
          library.local_albums.title as album_title,
          library.local_albums.release_year as album_release_year,
          library.local_albums.cover_path as album_cover_path,
          library.local_albums.library_id as album_library_id,
          library.local_albums.metadata as album_metadata,
          (select opened_album_genres.album_genres from opened_album_genres),
          __ARTIST_MUSICBRAINZ_COLUMNS__
          (select array_agg(release_key) from library.separate_releases
           where library_id = library.local_albums.library_id) as separate_release_keys,
          case
            when cover_candidate_snapshots.album_id is null then null
            else jsonb_build_object(
              'search_kind', cover_candidate_snapshots.search_kind,
              'automatic_improvement_revision',
                cover_candidate_snapshots.automatic_improvement_revision,
              'seen_automatic_improvement_revision',
                cover_candidate_snapshots.seen_automatic_improvement_revision
            )
          end as cover_candidate_snapshot,
          library.local_tracks.id as track_id,
          library.local_tracks.track_key,
            coalesce(
                (select c.payload->'fields'->>'title'
                 from library.cue_corrections c
                 where c.library_id = library.local_tracks.library_id
                   and c.track_id = library.local_tracks.id
                   and c.base_program_id = library.cue_programs.id
                   and c.correction_kind = 'metadata' and c.status = 'active'
                 order by c.updated_at desc, c.id desc limit 1),
                library.local_tracks.title
            ) as track_title,
          library.local_tracks.metadata as track_metadata,
          track_artists.name as track_artist_name,
          library.local_tracks.disc_number,
          library.local_tracks.track_number,
          library.local_tracks.duration_seconds,
          case when library.cue_programs.id is not null
            then library.local_tracks.track_key end as cue_segment_ref,
          library.cue_programs.source_kind as cue_source_kind,
          library.cue_programs.source_status as cue_source_status,
            (select c.payload->'fields'
             from library.cue_corrections c
             where c.library_id = library.local_tracks.library_id
               and c.track_id = library.local_tracks.id
               and c.base_program_id = library.cue_programs.id
               and c.correction_kind = 'metadata' and c.status = 'active'
             order by c.updated_at desc, c.id desc limit 1) as cue_metadata_correction,
            coalesce(
                (select (c.payload->>'start_frame')::bigint
                 from library.cue_corrections c
                 where c.library_id = library.local_tracks.library_id
                   and c.track_id = library.local_tracks.id
                   and c.base_program_id = library.cue_programs.id
                   and c.correction_kind = 'boundary' and c.status = 'active'
                 order by c.updated_at desc, c.id desc limit 1),
                library.cue_track_segments.start_frame
            ) as cue_effective_start_frame,
            coalesce(
                (select (c.payload->>'start_frame')::bigint
                 from library.cue_track_segments next_segment
                 join library.cue_corrections c on c.track_id = next_segment.track_id
                 where next_segment.program_id = library.cue_track_segments.program_id
                   and next_segment.program_ordinal = library.cue_track_segments.program_ordinal + 1
                   and c.library_id = library.local_tracks.library_id
                   and c.base_program_id = library.cue_programs.id
                   and c.correction_kind = 'boundary' and c.status = 'active'
                 order by c.updated_at desc, c.id desc limit 1),
                library.cue_track_segments.end_frame
            ) as cue_effective_end_frame,
          case when library.cue_programs.id is null
            then library.local_track_files.private_path end as file_private_path,
          library.local_track_files.file_volume_id || ':' || library.local_track_files.file_object_id as file_number,
          case when library.cue_programs.id is null
            then library.local_track_files.metadata #> '{scan_cache,file_entry}'
          end as file_entry,
          coalesce(
            library.local_track_files.library_root_id,
            library.cue_media_sources.library_root_id
          ) as file_library_root_id,
          library.local_track_files.metadata ->> 'library_root_category' as file_library_root_category,
          exception_override.override_payload ->> 'exception_type' as exception_type,
          exception_override.override_payload ->> 'custom_collection_name' as custom_collection_name,
          coalesce(
            exception_override.override_payload ? 'exception_type',
            false
          ) as exception_override_present,
          coalesce(
            ignored_repair_rollup.ignored_repair_keys,
            array[]::text[]
          ) as ignored_repair_keys,
          coalesce(scrobble_counts.scrobble_count, 0) as track_scrobble_count,
          __TRACK_LASTFM__ as track_lastfm,
          __TRACK_FOOBAR__ as track_foobar,
          track_preferences.rating as track_preference_rating,
          track_preferences.love_tier as track_preference_love_tier
        from library.local_albums
        join bootstrap_context
          on bootstrap_context.library_id = library.local_albums.library_id
        left join library.local_artists
          on library.local_artists.library_id = library.local_albums.library_id
         and library.local_artists.id = library.local_albums.artist_id
        __ARTIST_MUSICBRAINZ_JOINS__
        left join library.local_album_cover_candidate_snapshots cover_candidate_snapshots
          on cover_candidate_snapshots.album_id = library.local_albums.id
        join library.local_tracks
          on library.local_tracks.library_id = library.local_albums.library_id
         and library.local_tracks.album_id = library.local_albums.id
        left join library.local_artists track_artists
          on track_artists.library_id = library.local_tracks.library_id
         and track_artists.id = library.local_tracks.artist_id
        left join library.local_track_files
          on library.local_track_files.track_id = library.local_tracks.id
         and library.local_track_files.scan_cache_stale is false
        left join library.cue_track_segments
          on library.cue_track_segments.track_id = library.local_tracks.id
        left join library.cue_programs
          on library.cue_programs.id = library.cue_track_segments.program_id
         and library.cue_programs.library_id = library.local_tracks.library_id
         and library.cue_programs.is_active is true
         and library.cue_programs.is_valid is true
        left join library.cue_media_sources
          on library.cue_media_sources.id = library.cue_track_segments.media_source_id
         and library.cue_media_sources.library_id = library.local_tracks.library_id
        left join lateral (
          select library.exception_overrides.override_payload
          from library.exception_overrides
          where library.exception_overrides.library_id = bootstrap_context.library_id
            and (
              library.exception_overrides.track_key = library.local_track_files.private_path
              or library.exception_overrides.track_id = library.local_tracks.id
            )
          order by
            case
              when library.exception_overrides.track_key = library.local_track_files.private_path then 0
              when library.exception_overrides.track_id = library.local_tracks.id then 1
              else 2
            end,
            library.exception_overrides.id
          limit 1
        ) exception_override on true
        left join scrobble_counts
          on scrobble_counts.track_key = library.local_tracks.track_key
        left join track_preferences
          on track_preferences.track_key = library.local_tracks.track_key
        left join ignored_repair_rollup
          on ignored_repair_rollup.file_private_path = library.local_track_files.private_path
        where library.local_albums.album_key = %(album_key)s
          and (
            (
              library.cue_programs.id is not null
              and library.cue_media_sources.id is not null
            )
            or (
              library.local_track_files.id is not null
              and not exists (
                select 1
                from library.cue_media_sources active_cue_media
                join library.cue_track_segments active_cue_segment
                  on active_cue_segment.media_source_id = active_cue_media.id
                join library.cue_programs active_cue_program
                  on active_cue_program.id = active_cue_segment.program_id
                 and active_cue_program.library_id = active_cue_media.library_id
                 and active_cue_program.is_active is true
                 and active_cue_program.is_valid is true
                where active_cue_media.library_id = library.local_tracks.library_id
                  and active_cue_media.private_path = library.local_track_files.private_path
              )
            )
          )
        order by
          library.local_tracks.disc_number nulls last,
          library.local_tracks.track_number nulls last,
          library.local_tracks.title,
          library.local_tracks.track_key;
    """
    return query.replace(
        "__TRACK_LASTFM__", track_numbers_sql("library.local_tracks.id", "bootstrap_context.account_id"),
    ).replace(
        "__TRACK_FOOBAR__", foobar_track_numbers.track_numbers_sql(
            "library.local_tracks.id", "bootstrap_context.account_id", "library.local_track_files.private_path"),
    ).replace(
        "__SPLIT_ALBUM_GROUPS__",
        _split_album_groups_cte_sql(),
    ).replace(
        # The gallery card's genre, which the Album Details header shows too.
        "__ALBUM_GENRE__",
        _album_genre_sql("opened_album.id", album="opened_album"),
    ).replace(
        "__ARTIST_MUSICBRAINZ_COLUMNS__",
        _artist_musicbrainz_projection_columns_sql(),
    ).replace(
        "__ARTIST_MUSICBRAINZ_JOINS__",
        _artist_musicbrainz_projection_joins_sql(
            library_id="library.local_artists.library_id",
            artist_id="library.local_artists.id",
            album_id="library.local_albums.id",
        ),
    )


def _artist_search_projection_authority_sql() -> str:
    return """
        with bootstrap_context as (
          select
            library.libraries.id as library_id,
            library.libraries.metadata #>>
              '{scan_cache,relation_projection,status}' as projection_status,
            library.libraries.metadata #>>
              '{scan_cache,relation_projection,builder_version}' as builder_version,
            library.libraries.metadata #>>
              '{scan_cache,relation_projection,source_fingerprint}' as source_fingerprint,
            library.libraries.metadata #>>
              '{scan_cache,relation_projection,built_from_fingerprint}' as built_from_fingerprint
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        )
        select (
          to_regclass('library.local_artist_search_projection_current') is not null
          and exists(select 1 from library.local_relation_compatibility_state compatibility
            join library.local_relation_projection_state state using(library_id)
            where state.library_id=bootstrap_context.library_id
              and """ + COMPATIBILITY_SEMANTICS_SQL + """
              and compatibility.source_fingerprint=state.source_fingerprint
              and compatibility.last_publication_xid=state.last_publication_xid)
          and bootstrap_context.projection_status in ('ready', 'stale')
          and bootstrap_context.builder_version = %(builder_version)s
          and bootstrap_context.source_fingerprint <> ''
          and bootstrap_context.source_fingerprint =
              bootstrap_context.built_from_fingerprint
        ) as projection_authoritative
        from bootstrap_context;
    """


def _exact_artist_match_sql() -> str:
    return f"""
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ),
        target_artists as materialized (
          select
            library.local_artists.id,
            library.local_artists.library_id,
            library.local_artists.artist_key,
            library.local_artists.name
          from library.local_artists
          join bootstrap_context
            on bootstrap_context.library_id = library.local_artists.library_id
          where library.local_artists.artist_key = %(artist_key)s
             or lower(library.local_artists.name) = lower(%(artist_name)s)
        ),
        search_candidate_album_ids as materialized (
          select distinct
            library.local_albums.library_id,
            library.local_albums.id as album_id
          from target_artists
          join library.local_album_featured_artists
            on library.local_album_featured_artists.library_id = target_artists.library_id
           and library.local_album_featured_artists.artist_id = target_artists.id
          join library.local_albums
            on library.local_albums.id = library.local_album_featured_artists.album_id
           and ({_visible_album_clause("library.local_albums")})
        ),
        {_eligible_album_tracks_cte_sql(
            materialized=False,
            candidate_albums_only=True,
        )},
        visible_artists as (
          select distinct
            target_artists.id,
            target_artists.artist_key,
            target_artists.name
          from target_artists
          join library.local_album_featured_artists
            on library.local_album_featured_artists.library_id = target_artists.library_id
           and library.local_album_featured_artists.artist_id = target_artists.id
          join library.local_albums
            on library.local_albums.id = library.local_album_featured_artists.album_id
           and ({_visible_album_clause("library.local_albums")})
          join eligible_album_tracks
            on eligible_album_tracks.library_id = library.local_albums.library_id
           and eligible_album_tracks.album_id = library.local_albums.id
        )
        select visible_artists.name as artist_name
        from visible_artists
        order by case when visible_artists.artist_key = %(artist_key)s then 0 else 1 end
        limit 1;
    """


def _selected_artist_preview_sql(facts: frozenset[str] = _ARTIST_FACTS, *, guests: bool = False) -> str:
    """Every visible album of the selected artists with its eligible track count and duration;
    with ``guests``, also those ``credited_guest_albums`` found (its parameters)."""
    credits = "guest_credits" if guests else "library.local_album_featured_artists"
    return f"""
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ),
        target_artists as (
          select
            library.local_artists.id,
            library.local_artists.library_id,
            library.local_artists.name,
            library.local_artists.sort_name{", library.local_artists.artist_key" if guests else ""}
          from library.local_artists
          join bootstrap_context
            on bootstrap_context.library_id = library.local_artists.library_id
          where library.local_artists.artist_key = any(%(artist_keys)s::text[]){GUEST_TARGET_ARTISTS_SQL if guests else ""}
        ),{GUEST_CREDITS_CTE if guests else ""}
        {_split_groups_cte_for(facts, artist_filter_sql=_TARGET_ARTISTS_SPLIT_FILTER)}
        {_target_artist_facts_cte_for(facts)}
        search_candidate_album_ids as materialized (
          select distinct
            library.local_albums.library_id,
            library.local_albums.id as album_id
          from target_artists
          -- Each artist's credits by its key (offset 0): a join lets the planner read every credit of the
          -- library and hash them to the few artists.
          cross join lateral (
            select featured.album_id
            from {credits} featured
            where featured.library_id = target_artists.library_id
              and featured.artist_id = target_artists.id
            offset 0
          ) as featured
          join library.local_albums
            on library.local_albums.id = featured.album_id
           and ({_visible_album_clause("library.local_albums")})
        ),
        {_eligible_album_tracks_cte_sql(candidate_albums_only=True)},
        matched_album_rows as (
          select distinct
            target_artists.id as artist_id,
            target_artists.name as artist_name,
            target_artists.sort_name as artist_sort_name,
            {credits}.featured_kind,
            library.local_albums.library_id,
            library.local_albums.id as album_id,
            library.local_albums.album_key,
            library.local_albums.title as album_title,
            library.local_albums.release_year as album_release_year,
            library.local_albums.cover_path as album_cover_path,
            library.local_albums.library_id as album_library_id,
            library.local_albums.metadata as album_metadata
          -- From the few chosen albums, each joined once: read from the artists, every chosen album would
          -- re-read the artists' credits.
          from search_candidate_album_ids
          join library.local_albums
            on library.local_albums.id = search_candidate_album_ids.album_id
           and ({_visible_album_clause("library.local_albums")})
          join {credits}
            on {credits}.album_id = library.local_albums.id
           and {credits}.library_id = library.local_albums.library_id
          join target_artists
            on target_artists.id = {credits}.artist_id
           and target_artists.library_id = {credits}.library_id
          -- An album with an eligible track, joined once per album rather than once per track.
          where exists (
            select 1 from eligible_album_tracks
            where eligible_album_tracks.library_id = library.local_albums.library_id
              and eligible_album_tracks.album_id = library.local_albums.id
          )
        ),
        track_rollups as (
          select
            eligible_album_tracks.album_id,
            count(distinct eligible_album_tracks.track_id)::integer as track_count,
            coalesce(sum(eligible_album_tracks.duration_seconds), 0)::integer as total_duration_seconds
          from eligible_album_tracks
          join (
            select distinct library_id, album_id from matched_album_rows
          ) as matched_albums
            on matched_albums.library_id = eligible_album_tracks.library_id
           and matched_albums.album_id = eligible_album_tracks.album_id
          group by eligible_album_tracks.album_id
        )
        select
          matched_album_rows.artist_id,
          {_split_name_columns_sql("matched_album_rows.artist_name", facts)}
          matched_album_rows.artist_sort_name,
          matched_album_rows.featured_kind,
          matched_album_rows.album_id,
          matched_album_rows.album_key,
          matched_album_rows.album_title,
          matched_album_rows.album_release_year,
          matched_album_rows.album_cover_path,
          matched_album_rows.album_library_id,
          matched_album_rows.album_metadata,
          {_album_genre_sql("matched_album_rows.album_id")},
          {_artist_musicbrainz_projection_columns_sql(facts)}
          coalesce(track_rollups.track_count, 0) as track_count,
          coalesce(track_rollups.total_duration_seconds, 0) as total_duration_seconds
        from matched_album_rows
        {_artist_musicbrainz_projection_joins_sql(
            library_id="matched_album_rows.library_id",
            artist_id="matched_album_rows.artist_id",
            album_id="matched_album_rows.album_id",
            facts=facts,
            target_artist_facts=True,
        )}
        left join track_rollups
          on track_rollups.album_id = matched_album_rows.album_id
        order by
          matched_album_rows.album_release_year nulls last,
          matched_album_rows.album_title,
          matched_album_rows.album_key;
    """


def _artist_preview_rows_sql(*, family_only: bool = False, facts: frozenset[str] = _ARTIST_FACTS) -> str:
    family_role_clause = (
        "and library.local_album_featured_artists.featured_kind in ('owner', 'featured_member')"
        if family_only else ""
    )
    return f"""
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ),
        target_artists as (
          select
            library.local_artists.id,
            library.local_artists.library_id,
            library.local_artists.name,
            library.local_artists.sort_name
          from library.local_artists
          join bootstrap_context
            on bootstrap_context.library_id = library.local_artists.library_id
          where library.local_artists.artist_key = any(%(artist_keys)s::text[])
        ),
        {_split_groups_cte_for(facts, artist_filter_sql=_TARGET_ARTISTS_SPLIT_FILTER)}
        {_target_artist_facts_cte_for(facts)}
        search_candidate_album_ids as materialized (
          select distinct
            library.local_albums.library_id,
            library.local_albums.id as album_id
          from target_artists
          join library.local_album_featured_artists
            on library.local_album_featured_artists.library_id = target_artists.library_id
           and library.local_album_featured_artists.artist_id = target_artists.id
           {family_role_clause}
          join library.local_albums
            on library.local_albums.id = library.local_album_featured_artists.album_id
           and ({_visible_album_clause("library.local_albums")})
        ),
        {_eligible_album_tracks_cte_sql(candidate_albums_only=True)},
        matched_album_rows as (
          select distinct
            target_artists.id as artist_id,
            target_artists.name as artist_name,
            target_artists.sort_name as artist_sort_name,
            library.local_album_featured_artists.featured_kind,
            library.local_albums.library_id,
            library.local_albums.id as album_id,
            library.local_albums.album_key,
            library.local_albums.title as album_title,
            library.local_albums.release_year as album_release_year,
            library.local_albums.cover_path as album_cover_path,
            library.local_albums.library_id as album_library_id,
            library.local_albums.metadata as album_metadata
          from target_artists
          join library.local_album_featured_artists
            on library.local_album_featured_artists.library_id = target_artists.library_id
           and library.local_album_featured_artists.artist_id = target_artists.id
           {family_role_clause}
          join library.local_albums
            on library.local_albums.id = library.local_album_featured_artists.album_id
           and ({_visible_album_clause("library.local_albums")})
          join eligible_album_tracks
            on eligible_album_tracks.library_id = library.local_albums.library_id
           and eligible_album_tracks.album_id = library.local_albums.id
        ),
        track_rollups as (
          select
            eligible_album_tracks.album_id,
            count(distinct eligible_album_tracks.track_id)::integer as track_count,
            coalesce(sum(eligible_album_tracks.duration_seconds), 0)::integer as total_duration_seconds
          from eligible_album_tracks
          join (
            select distinct library_id, album_id from matched_album_rows
          ) as matched_albums
            on matched_albums.library_id = eligible_album_tracks.library_id
           and matched_albums.album_id = eligible_album_tracks.album_id
          group by eligible_album_tracks.album_id
        )
        select
          matched_album_rows.artist_id,
          {_split_name_columns_sql("matched_album_rows.artist_name", facts)}
          matched_album_rows.artist_sort_name,
          matched_album_rows.featured_kind,
          matched_album_rows.album_id,
          matched_album_rows.album_key,
          matched_album_rows.album_title,
          matched_album_rows.album_release_year,
          matched_album_rows.album_cover_path,
          matched_album_rows.album_library_id,
          matched_album_rows.album_metadata,
          {_album_genre_sql("matched_album_rows.album_id")},
          {_artist_musicbrainz_projection_columns_sql(facts)}
          coalesce(track_rollups.track_count, 0) as track_count,
          coalesce(track_rollups.total_duration_seconds, 0) as total_duration_seconds
        from matched_album_rows
        {_artist_musicbrainz_projection_joins_sql(
            library_id="matched_album_rows.library_id",
            artist_id="matched_album_rows.artist_id",
            album_id="matched_album_rows.album_id",
            facts=facts,
            target_artist_facts=True,
        )}
        left join track_rollups
          on track_rollups.album_id = matched_album_rows.album_id
        order by
          coalesce(
            nullif(matched_album_rows.artist_sort_name, ''),
            matched_album_rows.artist_name
          ),
          matched_album_rows.artist_name,
          matched_album_rows.album_release_year nulls last,
          matched_album_rows.album_title,
          matched_album_rows.album_key;
    """


def _search_preview_sql(
    album_limit: int | None = None,
    *,
    use_utf8_prefilter: bool = False,
    use_path_utf8_prefilter: bool | None = None,
) -> str:
    if use_path_utf8_prefilter is None:
        use_path_utf8_prefilter = use_utf8_prefilter
    normalized_limit = max(int(album_limit or 0), 0)
    candidate_limit_sql = (
        f"limit {normalized_limit}"
        if normalized_limit
        else ""
    )

    track_title_prefilter_sql = (
        "library.search_utf8_hex("
        "lower(btrim(coalesce(library.local_tracks.title, '')))"
        ") like '%%' || "
        "library.search_utf8_hex(lower(%(query_utf8_prefilter)s)) || '%%' and "
        if use_utf8_prefilter
        else ""
    )
    # Applied MusicBrainz data corrections (S4) are
    # matched beside the tags in the same single scan, each through the same prefilter on its
    # own partial trigram index (the planner can combine them with a BitmapOr).
    corrected_title_prefilter_sql, corrected_artist_prefilter_sql = (
        (
            "library.search_utf8_hex("
            f"lower(btrim(coalesce(library.local_tracks.{column}, '')))"
            ") like '%%' || "
            "library.search_utf8_hex(lower(%(query_utf8_prefilter)s)) || '%%' and "
            if use_utf8_prefilter
            else ""
        )
        for column in ("corrected_title", "corrected_artist")
    )
    file_path_prefilter_sql = (
        "library.search_utf8_hex("
        "lower(coalesce(library.local_track_files.private_path, ''))"
        ") like '%%' || "
        "library.search_utf8_hex(lower(%(query_utf8_prefilter)s)) || '%%' and "
        if use_path_utf8_prefilter
        else ""
    )
    disc_subtitle_prefilter_sql = (
        "library.search_utf8_hex(lower(btrim("
        "library.local_track_files.metadata #>> '{scan_cache,file_entry,disc_subtitle}'"
        "))) like '%%' || "
        "library.search_utf8_hex(lower(%(query_utf8_prefilter)s)) || '%%' and "
        if use_utf8_prefilter
        else ""
    )
    preview_eligibility_sql = (
        f"""
        track_override_defaults as materialized (
          select distinct on (
            library.exception_overrides.library_id,
            library.exception_overrides.track_id
          )
            library.exception_overrides.library_id,
            library.exception_overrides.track_id,
            library.exception_overrides.override_payload
          from library.exception_overrides
          where library.exception_overrides.track_id is not null
          order by
            library.exception_overrides.library_id,
            library.exception_overrides.track_id,
            library.exception_overrides.id
        ),
        eligible_preview_album_ids as materialized (
          select distinct
            library.local_tracks.library_id,
            library.local_tracks.album_id
          from library.local_tracks
          join preview_candidate_album_ids
            on preview_candidate_album_ids.library_id = library.local_tracks.library_id
           and preview_candidate_album_ids.album_id = library.local_tracks.album_id
          join library.local_track_files
            on library.local_track_files.track_id = library.local_tracks.id
           and library.local_track_files.scan_cache_stale is false
          left join library.exception_overrides as path_override
            on path_override.library_id = library.local_tracks.library_id
           and path_override.track_key = library.local_track_files.private_path
          left join track_override_defaults as track_override
            on track_override.library_id = library.local_tracks.library_id
           and track_override.track_id = library.local_tracks.id
           and path_override.id is null
          where lower(btrim(coalesce(
            case
              when path_override.override_payload ? 'exception_type'
              then path_override.override_payload ->> 'exception_type'
              when track_override.override_payload ? 'exception_type'
              then track_override.override_payload ->> 'exception_type'
              else library.local_track_files.metadata
                #>> '{{scan_cache,file_entry,exception_type}}'
            end,
            ''
          ))) not in ('interview', 'non-album rarity', 'non album rarity', 'custom collection')
        ),
        """
        if normalized_limit
        else ""
    )
    candidate_eligibility_join_sql = (
        """
          join eligible_preview_album_ids
            on eligible_preview_album_ids.library_id = preview_candidate_album_ids.library_id
           and eligible_preview_album_ids.album_id = preview_candidate_album_ids.album_id
        """
        if normalized_limit
        else ""
    )
    return f"""
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ),
        {_split_album_groups_cte_sql()},
        -- The tag and corrected titles are planned alone: inside a union with the series arm
        -- Postgres stops combining their trigram indexes and walks every album.
        album_tag_title_matches as materialized (
          select
            library.local_albums.library_id,
            library.local_albums.id as album_id
          from library.local_albums
          where lower(btrim(coalesce(library.local_albums.title, '')))
            like lower(%(query_like)s) escape ''
             or (library.local_albums.corrected_title is not null
                 and lower(btrim(coalesce(library.local_albums.corrected_title, '')))
                 like lower(%(query_like)s) escape '')
        ),
        album_title_matches as materialized (
          select library_id, album_id from album_tag_title_matches
          union
          -- Every album of a MusicBrainz series whose name matches ("Example").
          select series_albums.library_id, series_albums.album_id
          from integration.musicbrainz_series
          cross join lateral ({_series_album_memberships_sql("integration.musicbrainz_series.mbid")}) series_albums
          where lower(btrim(integration.musicbrainz_series.name)) like lower(%(query_like)s) escape ''
            and coalesce(integration.musicbrainz_series.owner_kind, integration.musicbrainz_series.computed_kind) <> 'hidden'
        ),
        display_artist_matches as materialized (
          select
            library.local_artists.library_id,
            library.local_artists.id as artist_id
          from library.local_artists
          where library.fold_search_accents(library.local_artists.name)
                  like library.fold_search_accents(%(query_like)s) escape ''
             or library.local_artists.artist_key
                  = any(%(search_artist_keys)s::text[])
        ),
        credited_album_artist_matches as materialized (
          select
            library.local_albums.library_id,
            library.local_albums.id as album_id
          from library.local_albums
          where library.fold_search_accents(library.local_albums.metadata ->> 'album_artist')
                like library.fold_search_accents(%(query_like)s) escape ''
             or (library.local_albums.corrected_album_artist is not null
                 and lower(btrim(coalesce(library.local_albums.corrected_album_artist, '')))
                 like lower(%(query_like)s) escape '')
          -- And by the name the album's release credits, where that isn't the main one, written as
          -- 0275 indexes it: only the matching releases' albums are read.
          -- "union all": a "union" here would want the albums sorted, not found by their trigram index.
          -- Every reader of this CTE drops duplicates.
          union all
          select albums.library_id, albums.id
          from integration.musicbrainz_releases releases
          join library.local_album_musicbrainz_releases decision
            on decision.release_mbid = releases.mbid and decision.state = 'release'
          join library.local_albums albums
            on albums.library_id = decision.library_id and albums.album_key = decision.album_key
          where lower(btrim(coalesce(releases.artist_credit -> 0 ->> 'name', ''))) like lower(%(query_like)s) escape ''
            and jsonb_array_length(releases.artist_credit) = 1
            and releases.artist_credit -> 0 ->> 'name' is distinct from releases.artist_credit -> 0 ->> 'artist_name'
        ),
        credited_raw_artist_matches as materialized (
          select
            library.local_albums.library_id,
            library.local_albums.id as album_id
          from library.local_albums
          where library.fold_search_accents(library.local_albums.metadata ->> 'artists')
                like library.fold_search_accents(%(query_like)s) escape ''
            and exists (
                  select 1
                  from jsonb_array_elements_text(
                    case
                      when jsonb_typeof(library.local_albums.metadata -> 'artists') = 'array'
                        then library.local_albums.metadata -> 'artists'
                      else '[]'::jsonb
                    end
                  ) as search_raw_artist(name)
                  where library.fold_search_accents(search_raw_artist.name)
                    like library.fold_search_accents(%(query_like)s) escape ''
                )
        ),
        track_title_matches as materialized (
          select
            library.local_tracks.library_id,
            library.local_tracks.album_id,
            library.local_tracks.id as track_id,
            library.local_tracks.artist_id
          from library.local_tracks
          where ({track_title_prefilter_sql}lower(btrim(coalesce(library.local_tracks.title, '')))
                 like lower(%(query_like)s) escape '')
             or (library.local_tracks.corrected_title is not null
                 and {corrected_title_prefilter_sql}lower(btrim(coalesce(library.local_tracks.corrected_title, '')))
                 like lower(%(query_like)s) escape '')
             or (library.local_tracks.corrected_artist is not null
                 and {corrected_artist_prefilter_sql}lower(btrim(coalesce(library.local_tracks.corrected_artist, '')))
                 like lower(%(query_like)s) escape '')
        ),
        -- A track found by its Latin form ("Tiān mén"), folded like the query (0255): no
        -- query_latin_like (a query with nothing Latin to fold) finds none.
        latin_title_track_matches as materialized (
          select library.local_tracks.library_id, library.local_tracks.album_id, library.local_tracks.id as track_id,
                 library.local_tracks.artist_id
          from library.local_track_latin_titles
          join library.local_tracks on library.local_tracks.id = library.local_track_latin_titles.track_id
          where library.local_track_latin_titles.search_key is not null
            and library.local_track_latin_titles.search_key like %(query_latin_like)s
        ),
        -- An album found by its Latin title the same way (0256).
        latin_title_album_matches as materialized (
          select library.local_album_latin_titles.library_id, library.local_album_latin_titles.album_id
          from library.local_album_latin_titles
          where library.local_album_latin_titles.search_key is not null
            and library.local_album_latin_titles.search_key like %(query_latin_like)s
        ),
        file_name_matches as materialized (
            select
              library.local_track_files.track_id,
              library.local_track_files.library_root_id,
              library.local_track_files.scan_cache_stale
            from library.local_track_files
            where ({file_path_prefilter_sql}(
                lower(btrim(regexp_replace(coalesce(library.local_track_files.private_path, ''), '^.*[\\\\/]', ''))) like lower(%(query_like)s)
                  escape ''
                or lower(btrim(
                  regexp_replace(
                    regexp_replace(coalesce(library.local_track_files.private_path, ''), '^.*[\\\\/]', ''),
                    '\\.[^.]*$',
                    ''
                  )
                )) like lower(%(query_like)s) escape ''
              ))
            union
            -- A CD name match uses its own partial index (migration 0118).
            select
              library.local_track_files.track_id,
              library.local_track_files.library_root_id,
              library.local_track_files.scan_cache_stale
            from library.local_track_files
            where btrim(library.local_track_files.metadata #>> '{{scan_cache,file_entry,disc_subtitle}}') <> ''
              and {disc_subtitle_prefilter_sql}lower(btrim(
                library.local_track_files.metadata #>> '{{scan_cache,file_entry,disc_subtitle}}'
              )) like lower(%(query_like)s) escape ''
        ),
        matched_track_album_ids as materialized (
          select
            track_title_matches.library_id,
            track_title_matches.album_id,
            track_title_matches.track_id,
            track_title_matches.artist_id
          from track_title_matches
          union
          select library_id, album_id, track_id, artist_id from latin_title_track_matches
          union
          select
            library.local_tracks.library_id,
            library.local_tracks.album_id,
            file_name_matches.track_id,
            library.local_tracks.artist_id
          from file_name_matches
          join library.local_tracks
            on library.local_tracks.id = file_name_matches.track_id
          where file_name_matches.scan_cache_stale is false
        ),
        preview_candidate_album_ids as materialized (
          select
            album_title_matches.library_id,
            album_title_matches.album_id
          from album_title_matches
          union
          select library_id, album_id from latin_title_album_matches
          union
          select
            library.local_album_featured_artists.library_id,
            library.local_album_featured_artists.album_id
            from display_artist_matches
            join library.local_album_featured_artists
              on library.local_album_featured_artists.library_id = display_artist_matches.library_id
             and library.local_album_featured_artists.artist_id = display_artist_matches.artist_id
            union
            select
              library.local_albums.library_id,
              library.local_albums.id
            from display_artist_matches
            join library.local_albums
              on library.local_albums.library_id = display_artist_matches.library_id
             and library.local_albums.artist_id = display_artist_matches.artist_id
          union
          select
            credited_album_artist_matches.library_id,
            credited_album_artist_matches.album_id
          from credited_album_artist_matches
          union
          select
            credited_raw_artist_matches.library_id,
            credited_raw_artist_matches.album_id
          from credited_raw_artist_matches
          union
          select
            matched_track_album_ids.library_id,
            matched_track_album_ids.album_id
           from matched_track_album_ids
        ),
        {preview_eligibility_sql}
        search_candidate_album_ids as materialized (
          select
            preview_candidate_album_ids.library_id,
            preview_candidate_album_ids.album_id
          from preview_candidate_album_ids
          join bootstrap_context
            on bootstrap_context.library_id = preview_candidate_album_ids.library_id
          {candidate_eligibility_join_sql}
          join library.local_albums
            on library.local_albums.library_id = preview_candidate_album_ids.library_id
           and library.local_albums.id = preview_candidate_album_ids.album_id
          where ({_visible_album_clause("library.local_albums")})
          order by
            library.local_albums.release_year nulls last,
            library.local_albums.title,
            library.local_albums.album_key
          {candidate_limit_sql}
        ),
        {_eligible_album_tracks_cte_sql(
            candidate_albums_only=True,
            include_track_override_defaults=not normalized_limit,
        )},
        -- Eligible tracks only come from visible search candidates of this library, so their
        -- albums need no second visibility check (one album lookup per track before).
        visible_album_ids as materialized (
          select
            eligible_album_tracks.library_id,
            eligible_album_tracks.album_id,
            count(*)::integer as track_count,
            coalesce(sum(eligible_album_tracks.duration_seconds), 0)::integer as total_duration_seconds
          from eligible_album_tracks
          group by eligible_album_tracks.library_id, eligible_album_tracks.album_id
        ),
        eligible_matched_track_album_ids as materialized (
          select
            matched_track_album_ids.library_id,
            matched_track_album_ids.album_id,
            array_agg(distinct library.local_tracks.artist_id)
              filter (where library.local_tracks.artist_id is not null) as matched_artist_ids
          from matched_track_album_ids
          join eligible_album_tracks
            on eligible_album_tracks.library_id = matched_track_album_ids.library_id
           and eligible_album_tracks.album_id = matched_track_album_ids.album_id
           and eligible_album_tracks.track_id = matched_track_album_ids.track_id
          join library.local_tracks
            on library.local_tracks.library_id = matched_track_album_ids.library_id
           and library.local_tracks.id = matched_track_album_ids.track_id
          group by matched_track_album_ids.library_id, matched_track_album_ids.album_id
        ),
        -- The visible albums that anything matched, with their track counts. Postgres expects a handful of rows from
        -- each list here and may compare every pair of two joined ones (63 M pairs for a common word), so the lists
        -- are one hashed subquery: "is true" keeps it from becoming a join.
        matched_album_ids as materialized (
          select visible_album_ids.album_id, visible_album_ids.track_count, visible_album_ids.total_duration_seconds
          from visible_album_ids
          where (visible_album_ids.album_id in (
            select album_title_matches.album_id from album_title_matches
            union all
            select latin_title_album_matches.album_id from latin_title_album_matches
            union all
            select library.local_album_featured_artists.album_id
            from display_artist_matches
            join library.local_album_featured_artists
              on library.local_album_featured_artists.library_id = display_artist_matches.library_id
             and library.local_album_featured_artists.artist_id = display_artist_matches.artist_id
            union all
            select credited_album_artist_matches.album_id from credited_album_artist_matches
            union all
            select credited_raw_artist_matches.album_id from credited_raw_artist_matches
            union all
            select eligible_matched_track_album_ids.album_id from eligible_matched_track_album_ids
          )) is true
        ),
        -- Who the search found on each album. An album's other artists are not found by sharing it; its owner
        -- always is, since the album is theirs. One row per album and artist: the albums' rows look themselves up in
        -- it as one hashed list, where a join to a list per album was planned row by row (every found album
        -- against every other, for a word in thousands of titles).
        search_found_artists as materialized (
          select found.album_id, found.artist_id
          from (
            select library.local_album_featured_artists.album_id, library.local_album_featured_artists.artist_id
            from display_artist_matches
            join library.local_album_featured_artists
              on library.local_album_featured_artists.library_id = display_artist_matches.library_id
             and library.local_album_featured_artists.artist_id = display_artist_matches.artist_id
            union
            select eligible_matched_track_album_ids.album_id, matched_artist.artist_id
            from eligible_matched_track_album_ids
            cross join lateral unnest(eligible_matched_track_album_ids.matched_artist_ids) as matched_artist(artist_id)
            union
            select library.local_album_featured_artists.album_id, library.local_album_featured_artists.artist_id
            from album_title_matches
            join library.local_album_featured_artists
              on library.local_album_featured_artists.library_id = album_title_matches.library_id
             and library.local_album_featured_artists.album_id = album_title_matches.album_id
            join library.local_albums
              on library.local_albums.id = album_title_matches.album_id
            -- A shared release's title finds its performers (FTC-ARTIST-FAMILY-015), also an owned soundtrack
            -- the scan inferred to be a compilation (FTC-SEARCH-NAV-031); an unowned compilation's title finds
            -- only its members, never everyone who has a track on it.
            where library.local_album_featured_artists.featured_kind = 'featured_member'
               or (
                 (
                   library.local_albums.metadata ->> 'is_compilation' is distinct from 'true'
                   or library.local_albums.artist_id is not null
                 )
                 and lower(btrim(coalesce(library.local_albums.metadata ->> 'album_artist', '')))
                   not in ('various artists', 'various')
               )
          ) as found
        ),
        matched_album_rows as (
          select
            coalesce(
              case when featured_credits.filed_by_choice then featured_credits.owner_artist_id end,
              library.local_artists.id,
              featured_credits.owner_artist_id
            ) as artist_id,
            coalesce(
              case when featured_credits.filed_by_choice then featured_credits.owner_artist_name end,
              library.local_artists.name,
              featured_credits.owner_artist_name,
              nullif(btrim(library.local_albums.metadata ->> 'album_artist'), '')
            ) as display_artist,
            coalesce(
              case when featured_credits.filed_by_choice then featured_credits.owner_artist_sort_name end,
              library.local_artists.sort_name,
              featured_credits.owner_artist_sort_name
            ) as artist_sort_name,
            library.local_albums.library_id,
            library.local_albums.id as album_id,
            library.local_albums.album_key,
            library.local_albums.title as album_title,
            library.local_albums.release_year as album_release_year,
            library.local_albums.cover_path as album_cover_path,
            library.local_albums.library_id as album_library_id,
            library.local_albums.metadata as album_metadata,
            featured_credits.album_featured_artists,
            matched_album_ids.track_count,
            matched_album_ids.total_duration_seconds
          from matched_album_ids
          join library.local_albums
            on library.local_albums.id = matched_album_ids.album_id
          left join library.local_artists
            on library.local_artists.library_id = library.local_albums.library_id
           and library.local_artists.id = library.local_albums.artist_id
          left join lateral (
            select
              jsonb_agg(
                jsonb_build_object(
                   'artist_id', credited_artists.id,
                   'artist_name', coalesce(artist_group.group_label, credited_artists.name),
                   'artist_sort_name', credited_artists.sort_name,
                   'featured_kind', library.local_album_featured_artists.featured_kind,
                   'found_by_search', (
                     library.local_album_featured_artists.featured_kind = 'owner'
                     or coalesce((library.local_albums.id, credited_artists.id) in (
                       select search_found_artists.album_id, search_found_artists.artist_id
                       from search_found_artists
                     ), false)
                   ),
                   'artist_mbid', coalesce(artist_match.artist_mbid, artist_group.artist_mbid)::text,
                   'artist_canonical_name', musicbrainz_artist.canonical_name,
                   'artist_native_name', musicbrainz_artist.preferred_native_name,
                   'artist_discogs_artist_id', musicbrainz_artist.discogs_artist_id,
                   'artist_credit_name', artist_match.credit_name,
                   'artist_identities', artist_identities.identities,
                   'artist_country', coalesce(
                     artist_country.country_name,
                     artist_country.country_code
                   ),
                   'artist_genres', coalesce(
                     artist_genres.names,
                     array[]::text[]
                   )
                )
                order by
                  library.local_album_featured_artists.featured_kind,
                  coalesce(nullif(credited_artists.sort_name, ''), credited_artists.name),
                  credited_artists.id
              ) as album_featured_artists,
              (array_agg(
                credited_artists.id
                order by credited_artists.sort_name, credited_artists.name, credited_artists.id
              ) filter (
                where library.local_album_featured_artists.featured_kind = 'owner'
              ))[1] as owner_artist_id,
              (array_agg(
                credited_artists.name
                order by credited_artists.sort_name, credited_artists.name, credited_artists.id
              ) filter (
                where library.local_album_featured_artists.featured_kind = 'owner'
              ))[1] as owner_artist_name,
              (array_agg(
                credited_artists.sort_name
                order by credited_artists.sort_name, credited_artists.name, credited_artists.id
              ) filter (
                where library.local_album_featured_artists.featured_kind = 'owner'
              ))[1] as owner_artist_sort_name,
              -- A saved MusicBrainz release lists the album under its band, not under the tags' artist.
              bool_or(library.local_album_featured_artists.metadata ? '{FILED}') as filed_by_choice
            from library.local_album_featured_artists
             join library.local_artists as credited_artists
               on credited_artists.library_id = library.local_album_featured_artists.library_id
              and credited_artists.id = library.local_album_featured_artists.artist_id
             {_artist_musicbrainz_projection_joins_sql(
                 library_id="credited_artists.library_id",
                 artist_id="credited_artists.id",
                 album_id="library.local_albums.id",
             )}
             where library.local_album_featured_artists.library_id = library.local_albums.library_id
              and library.local_album_featured_artists.album_id = library.local_albums.id
          ) as featured_credits on true
        ),
          missing_album_ids as materialized (
            select
              search_candidate_album_ids.library_id,
              search_candidate_album_ids.album_id
            from search_candidate_album_ids
            join bootstrap_context
              on bootstrap_context.library_id = search_candidate_album_ids.library_id
            join library.local_tracks
              on library.local_tracks.library_id = search_candidate_album_ids.library_id
             and library.local_tracks.album_id = search_candidate_album_ids.album_id
            join library.local_track_files
              on library.local_track_files.track_id = library.local_tracks.id
             and library.local_track_files.scan_cache_stale is true
            where {_file_root_active_sql("library.local_track_files")}
              and not exists (
              select 1
              from library.local_tracks as active_tracks
              join library.local_track_files as active_files
                on active_files.track_id = active_tracks.id
               and active_files.scan_cache_stale is false
              where active_tracks.library_id = search_candidate_album_ids.library_id
                and active_tracks.album_id = search_candidate_album_ids.album_id
            )
            group by
              search_candidate_album_ids.library_id,
              search_candidate_album_ids.album_id
            union
            select
              library.local_tracks.library_id,
              library.local_tracks.album_id
            from file_name_matches
            join library.local_tracks
              on library.local_tracks.id = file_name_matches.track_id
            join bootstrap_context
              on bootstrap_context.library_id = library.local_tracks.library_id
            where file_name_matches.scan_cache_stale is true
              and {_file_root_active_sql("file_name_matches")}
              and not exists (
                select 1
                from library.local_tracks as active_tracks
                join library.local_track_files as active_files
                  on active_files.track_id = active_tracks.id
                 and active_files.scan_cache_stale is false
                where active_tracks.library_id = library.local_tracks.library_id
                  and active_tracks.album_id = library.local_tracks.album_id
              )
            group by
              library.local_tracks.library_id,
              library.local_tracks.album_id
          ),
          missing_album_featured_artists as (
            select
              missing_album_ids.library_id,
              missing_album_ids.album_id,
              array_agg(library.local_artists.name::text order by library.local_artists.name)
                as artist_names
            from missing_album_ids
            join library.local_album_featured_artists
              on library.local_album_featured_artists.library_id = missing_album_ids.library_id
             and library.local_album_featured_artists.album_id = missing_album_ids.album_id
            join library.local_artists
              on library.local_artists.library_id = missing_album_ids.library_id
             and library.local_artists.id = library.local_album_featured_artists.artist_id
            group by missing_album_ids.library_id, missing_album_ids.album_id
          ),
          active_preview_rows as (
            select
              'active'::text as search_partition,
              exists (
                select 1 from album_title_matches
                where album_title_matches.library_id = matched_album_rows.library_id
                  and album_title_matches.album_id = matched_album_rows.album_id
              ) as search_album_title_match,
              coalesce(eligible_matched_track_album_ids.matched_artist_ids, array[]::bigint[])
                as search_matched_track_artist_ids,
              matched_album_rows.artist_id,
              coalesce(artist_group.group_label, matched_album_rows.display_artist) as artist_name,
              matched_album_rows.artist_sort_name,
              matched_album_rows.album_id,
              matched_album_rows.album_key,
              matched_album_rows.album_title,
              matched_album_rows.album_release_year,
              matched_album_rows.album_cover_path,
              matched_album_rows.album_library_id,
              matched_album_rows.album_metadata,
              {_album_genre_sql("matched_album_rows.album_id")},
              {_artist_musicbrainz_projection_columns_sql()}
              matched_album_rows.album_featured_artists,
              array[]::text[] as album_featured_artist_names,
              null::bigint as track_id,
              null::text as track_key,
              null::text as track_title,
              null::integer as duration_seconds,
              null::text as file_private_path,
              null::boolean as file_scan_cache_stale,
              null::text as file_stale_marked_at,
              null::bigint as file_library_root_id,
              null::text as file_library_root_category,
              matched_album_rows.track_count,
              matched_album_rows.total_duration_seconds
            from matched_album_rows
            {_artist_musicbrainz_projection_joins_sql(
                library_id="matched_album_rows.library_id",
                artist_id="matched_album_rows.artist_id",
                album_id="matched_album_rows.album_id",
            )}
            left join eligible_matched_track_album_ids
              on eligible_matched_track_album_ids.library_id = matched_album_rows.library_id
             and eligible_matched_track_album_ids.album_id = matched_album_rows.album_id
          ),
          missing_preview_rows as (
            select
              'missing'::text as search_partition,
              exists (
                select 1 from album_title_matches
                where album_title_matches.library_id = missing_album_ids.library_id
                  and album_title_matches.album_id = missing_album_ids.album_id
              ) as search_album_title_match,
              case when exists (
                select 1 from matched_track_album_ids
                where matched_track_album_ids.library_id = missing_album_ids.library_id
                  and matched_track_album_ids.track_id = library.local_tracks.id
              ) then array[library.local_tracks.artist_id] else array[]::bigint[] end
                as search_matched_track_artist_ids,
              library.local_artists.id as artist_id,
              library.local_artists.name as artist_name,
              library.local_artists.sort_name as artist_sort_name,
              library.local_albums.id as album_id,
              library.local_albums.album_key,
              library.local_albums.title as album_title,
              library.local_albums.release_year as album_release_year,
              library.local_albums.cover_path as album_cover_path,
              library.local_albums.library_id as album_library_id,
              library.local_albums.metadata as album_metadata,
              null::text[] as album_genres,
              null::text as artist_mbid,
              null::text as artist_canonical_name,
              null::text as artist_native_name,
              null::bigint as artist_discogs_artist_id,
              null::text as artist_credit_name,
              null::jsonb as artist_identities,
              null::jsonb as artist_collaboration,
              null::text as artist_country,
              array[]::text[] as artist_genres,
              null::bigint as artist_discogs_identity_id,
              null::text as artist_discogs_country,
              null::text[] as artist_discogs_genres,
              null::jsonb as album_featured_artists,
              coalesce(missing_album_featured_artists.artist_names, array[]::text[])
                as album_featured_artist_names,
              library.local_tracks.id as track_id,
              library.local_tracks.track_key,
              library.local_tracks.title as track_title,
              library.local_tracks.duration_seconds,
              library.local_track_files.private_path as file_private_path,
              library.local_track_files.scan_cache_stale as file_scan_cache_stale,
              library.local_track_files.metadata #>> '{{scan_cache,stale_marked_at}}'
                as file_stale_marked_at,
              library.local_track_files.library_root_id as file_library_root_id,
              library.library_roots.root_kind as file_library_root_category,
              null::integer as track_count,
              null::integer as total_duration_seconds
            from missing_album_ids
            join library.local_albums
              on library.local_albums.library_id = missing_album_ids.library_id
             and library.local_albums.id = missing_album_ids.album_id
            left join library.local_artists
              on library.local_artists.library_id = missing_album_ids.library_id
             and library.local_artists.id = {album_artist_sql("library.local_albums")}
            left join missing_album_featured_artists
              on missing_album_featured_artists.library_id = missing_album_ids.library_id
             and missing_album_featured_artists.album_id = missing_album_ids.album_id
            join library.local_tracks
              on library.local_tracks.library_id = missing_album_ids.library_id
             and library.local_tracks.album_id = missing_album_ids.album_id
            join library.local_track_files
              on library.local_track_files.track_id = library.local_tracks.id
            left join library.library_roots
              on library.library_roots.id = library.local_track_files.library_root_id
            left join lateral (
              select library.exception_overrides.override_payload
              from library.exception_overrides
              where library.exception_overrides.library_id = missing_album_ids.library_id
                and (
                  library.exception_overrides.track_key = library.local_track_files.private_path
                  or library.exception_overrides.track_id = library.local_tracks.id
                )
              order by
                case
                  when library.exception_overrides.track_key = library.local_track_files.private_path then 0
                  else 1
                end,
                library.exception_overrides.id
              limit 1
            ) exception_override on true
            where lower(btrim(coalesce(
              case
                when exception_override.override_payload ? 'exception_type'
                  then exception_override.override_payload ->> 'exception_type'
                else library.local_track_files.metadata
                  #>> '{{scan_cache,file_entry,exception_type}}'
              end,
              ''
            ))) not in ('interview', 'non-album rarity', 'non album rarity', 'custom collection')
          ),
          search_result_rows as (
            select * from active_preview_rows
            union all
            select * from missing_preview_rows
          )
          select
            search_result_rows.*
          from search_result_rows
          where %(include_missing)s
             or search_result_rows.search_partition = 'active'
          order by
            search_result_rows.search_partition,
            search_result_rows.artist_name,
            search_result_rows.album_release_year nulls last,
            search_result_rows.album_title,
            search_result_rows.album_key,
            search_result_rows.track_id;
    """


def _cover_state_rows_by_track_paths_sql() -> str:
    return """
        with bootstrap_context as (
            select library.libraries.id as library_id
            from app.bootstrap_owners
            join library.libraries
              on library.libraries.owner_account_id = app.bootstrap_owners.account_id
             and library.libraries.name = 'Local Library'
             and library.libraries.library_kind = 'local'
            where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
            limit 1
        )
        select
            library.local_track_files.private_path as file_private_path,
            library.local_albums.cover_path as album_cover_path,
            library.local_albums.library_id as album_library_id,
            library.local_albums.metadata as album_metadata,
            coalesce(
                library.local_track_files.metadata #> '{scan_cache,file_entry}',
                '{}'::jsonb
            ) as file_entry
        from library.local_track_files
        join library.local_tracks
          on library.local_tracks.id = library.local_track_files.track_id
        left join library.local_albums
          on library.local_albums.id = library.local_tracks.album_id
         and library.local_albums.library_id = library.local_tracks.library_id
        join bootstrap_context
          on bootstrap_context.library_id = library.local_tracks.library_id
        where coalesce(
            (library.local_track_files.metadata #>> '{scan_cache,stale}')::boolean,
            false
        ) is false
          and library.local_track_files.private_path = any(%(track_paths)s::text[])
    """


def _albums_with_poor_art_page(
    connection: Any, *, minimum_edge: int, after: tuple[int, int], limit: int,
) -> list[tuple[tuple[int, int], str, set[str]]]:
    page: dict[tuple[int, int], tuple[str, set[str]]] = {}
    for row in connection.execute(_albums_with_poor_art_page_sql(), {
        "minimum_edge": int(minimum_edge), "after_edge": int(after[0]), "after_id": int(after[1]),
        "limit": int(limit),
    }):
        row = _row_mapping(row)
        _key, paths = page.setdefault((int(row["min_edge"]), int(row["album_id"])), (str(row["album_key"]), set()))
        if row["private_path"]:
            paths.add(str(row["private_path"]))
    return [(position, key, paths) for position, (key, paths) in page.items()]


def _albums_with_poor_art_page_sql() -> str:
    return """
        with page as (
          select library.local_albums.id as album_id, library.local_albums.album_key,
                 library.album_cover_min_edge(library.local_albums.cover_path, library.local_albums.metadata)
                   as min_edge
          from library.local_albums
          -- One library id, so the index scan walks (library, edge, id) in order and stops after the page.
          where library.local_albums.library_id = (
              select library.libraries.id
              from app.bootstrap_owners
              join library.libraries
                on library.libraries.owner_account_id = app.bootstrap_owners.account_id
               and library.libraries.name = 'Local Library'
               and library.libraries.library_kind = 'local'
              where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
              limit 1
            )
            and library.album_cover_min_edge(library.local_albums.cover_path, library.local_albums.metadata)
                < %(minimum_edge)s
            and (library.album_cover_min_edge(library.local_albums.cover_path, library.local_albums.metadata),
                 library.local_albums.id) > (%(after_edge)s, %(after_id)s)
          order by 3, 1
          limit %(limit)s
        )
        select page.album_id, page.album_key, page.min_edge, library.local_track_files.private_path
        from page
        left join library.local_tracks
          on library.local_tracks.album_id = page.album_id
        left join library.local_track_files
          on library.local_track_files.track_id = library.local_tracks.id
         and coalesce((library.local_track_files.metadata #>> '{scan_cache,stale}')::boolean, false) is false
        order by page.min_edge, page.album_id
    """


_ACTIVE_TRACK_FILE = "coalesce((library.local_track_files.metadata #>> '{scan_cache,stale}')::boolean, false) is false"
_MISSING_TRACK_FILE = "coalesce((library.local_track_files.metadata #>> '{scan_cache,stale}')::boolean, false) is true"


def _album_rows_by_track_paths_sql(*, missing: bool = False) -> str:
    """``missing`` reads only the requested files' last-known rows that a scan or watcher marked missing."""
    sql = """
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ),
        matched_album_ids as (
          select distinct library.local_tracks.album_id
          from library.local_tracks
          join bootstrap_context
            on bootstrap_context.library_id = library.local_tracks.library_id
          join library.local_track_files
            on library.local_track_files.track_id = library.local_tracks.id
           and __MATCHED_FILE_STATE__
          where library.local_track_files.private_path = any(%(track_paths)s::text[])
        ),
        ignored_repair_rollup as materialized (
          select
            library.local_track_files.private_path as file_private_path,
            array_agg(
              library.ignored_repairs.repair_key
              order by library.ignored_repairs.repair_key
            ) as ignored_repair_keys
          from library.local_track_files
          join library.local_tracks
            on library.local_tracks.id = library.local_track_files.track_id
          join bootstrap_context
            on bootstrap_context.library_id = library.local_tracks.library_id
          join matched_album_ids
            on matched_album_ids.album_id = library.local_tracks.album_id
          join library.local_albums
            on matched_album_ids.album_id = library.local_albums.id
           and library.local_albums.library_id = library.local_tracks.library_id
          join library.ignored_repairs
            on library.ignored_repairs.library_id = library.local_albums.library_id
           and (
                (
                  library.ignored_repairs.repair_key ~ '::problem-album::[^:]+$'
                  and library.local_albums.album_key = nullif(
                    library.ignored_repairs.metadata ->> 'album_key',
                    ''
                  )
                )
                or (
                  library.ignored_repairs.repair_key !~ '::problem-album::[^:]+$'
                  and library.local_track_files.private_path = split_part(library.ignored_repairs.repair_key, '::', 1)
                )
           )
          where coalesce(
                  (
                    library.local_track_files.metadata
                      #>> '{scan_cache,stale}'
                  )::boolean,
                  false
                ) is false
          group by library.local_track_files.private_path
        ),
        separate_release_rollup as (
          select
            library.separate_releases.library_id,
            array_agg(library.separate_releases.release_key order by library.separate_releases.release_key) as separate_release_keys
          from library.separate_releases
          join bootstrap_context
            on bootstrap_context.library_id = library.separate_releases.library_id
          group by library.separate_releases.library_id
        )
        select
          library.local_artists.id as artist_id,
          coalesce(
            nullif(library.local_albums.metadata ->> 'album_artist', ''),
            library.local_artists.name
          ) as artist_name,
          library.local_artists.sort_name as artist_sort_name,
          library.local_albums.id as album_id,
          library.local_albums.album_key,
          library.local_albums.title as album_title,
          library.local_albums.release_year as album_release_year,
          library.local_albums.cover_path as album_cover_path,
          library.local_albums.library_id as album_library_id,
          library.local_albums.metadata as album_metadata,
          library.local_tracks.id as track_id,
          library.local_tracks.track_key,
          library.local_tracks.title as track_title,
          library.local_tracks.disc_number,
          library.local_tracks.track_number,
          library.local_tracks.duration_seconds,
          library.local_track_files.private_path as file_private_path,
          library.local_track_files.file_volume_id || ':' || library.local_track_files.file_object_id as file_number,
          library.local_track_files.library_root_id as file_library_root_id,
          library.local_track_files.metadata ->> 'library_root_category' as file_library_root_category,
          coalesce(
            library.local_track_files.metadata #> '{scan_cache,file_entry}',
            '{}'::jsonb
          ) ||
          coalesce(exception_override.override_payload, '{}'::jsonb) as file_entry,
          coalesce(
            ignored_repair_rollup.ignored_repair_keys,
            array[]::text[]
          ) as ignored_repair_keys,
          coalesce(separate_release_rollup.separate_release_keys, array[]::text[]) as separate_release_keys
        from library.local_albums
        join bootstrap_context
          on bootstrap_context.library_id = library.local_albums.library_id
        join matched_album_ids
          on matched_album_ids.album_id = library.local_albums.id
        left join library.local_artists
          on library.local_artists.id = library.local_albums.artist_id
        left join library.local_tracks
          on library.local_tracks.library_id = library.local_albums.library_id
         and library.local_tracks.album_id = library.local_albums.id
        left join library.local_track_files
          on library.local_track_files.track_id = library.local_tracks.id
         and __JOINED_FILE_STATE__
        left join lateral (
          select library.exception_overrides.override_payload
          from library.exception_overrides
          where library.exception_overrides.library_id = bootstrap_context.library_id
            and (
              library.exception_overrides.track_key = library.local_track_files.private_path
              or library.exception_overrides.track_id = library.local_tracks.id
            )
          order by
            case
              when library.exception_overrides.track_key = library.local_track_files.private_path then 0
              when library.exception_overrides.track_id = library.local_tracks.id then 1
              else 2
            end,
            library.exception_overrides.id
          limit 1
        ) exception_override on true
        left join ignored_repair_rollup
          on ignored_repair_rollup.file_private_path =
            library.local_track_files.private_path
        left join separate_release_rollup
          on separate_release_rollup.library_id = library.local_albums.library_id
        order by
          coalesce(
            nullif(library.local_artists.sort_name, ''),
            coalesce(
              nullif(library.local_albums.metadata ->> 'album_artist', ''),
              library.local_artists.name
            )
          ),
          library.local_albums.release_year nulls last,
          library.local_albums.title,
          library.local_albums.album_key,
          library.local_tracks.disc_number nulls last,
          library.local_tracks.track_number nulls last,
          library.local_tracks.title,
          library.local_track_files.private_path;
    """
    matched, joined = (_ACTIVE_TRACK_FILE, _ACTIVE_TRACK_FILE) if not missing else (
        _MISSING_TRACK_FILE,
        f"{_MISSING_TRACK_FILE} and library.local_track_files.private_path = any(%(track_paths)s::text[])",
    )
    return sql.replace("__MATCHED_FILE_STATE__", matched).replace("__JOINED_FILE_STATE__", joined)


def _mojibake_candidate_signal_sql(text_expression: str) -> str:
    return f"""
        (
          btrim({text_expression}) = '?'
          or position('??' in {text_expression}) > 0
          or position(chr(65533) in {text_expression}) > 0
          or position('\u043f\u0457\u0455' in {text_expression}) > 0
          or case
            when {text_expression} !~ '[À-ÿ¨¸]' then false
            else {text_expression} ~ %(mojibake_candidate_pattern)s::text
              or (
                char_length({text_expression})
                  - char_length(translate({text_expression}, %(encoding_candidate_chars)s::text, ''))
              ) >= 3
              and (
                char_length({text_expression})
                  - char_length(translate({text_expression}, %(encoding_candidate_chars)s::text, ''))
              ) * 100 >= 45 * char_length(
                regexp_replace({text_expression}, '[^[:alpha:]À-ÿ¨¸]', '', 'g')
              )
          end
          or case
            when char_length({text_expression}) < 3 then false
            when {text_expression} !~ '[㐀-鿿]' then false
            else 3 <= (
              select count(*)
              from regexp_split_to_table({text_expression}, '') as candidate_character(value)
              where ascii(candidate_character.value) between 13312 and 40959
                and mod(ascii(candidate_character.value), 256) = 0
                and (
                  ascii(candidate_character.value) / 256 between 65 and 90
                  or ascii(candidate_character.value) / 256 between 97 and 122
                )
            )
          end
        )
    """


def _relation_alias_maps_cache_identity_sql() -> str:
    return """
        /* relation_alias_cache_identity */
        -- 0312: a scoped publication changes the indexed relation rows, not the library row's
        -- marker; its publication xid tells the cached maps apart.
        select
          library.libraries.id as library_id,
          md5(coalesce(
            library.libraries.metadata #> '{scan_cache,relation_projection}',
            '{}'::jsonb
          )::text || coalesce((select state.last_publication_xid::text
            from library.local_relation_projection_state state
            where state.library_id = library.libraries.id), '')) as relation_alias_fingerprint
        from app.bootstrap_owners
        join library.libraries
          on library.libraries.owner_account_id = app.bootstrap_owners.account_id
         and library.libraries.name = 'Local Library'
         and library.libraries.library_kind = 'local'
        where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
        limit 1;
    """


def _relation_alias_maps_sql(*, include_sections: bool = True) -> str:
    from music_app.services.relation_projection_builder import CURRENT_ALIAS_POLICY, LEGACY_ALIAS_POLICY

    # Only the two alias sections, read straight from their projection entries: building all
    # sections with library.local_relation_views cost 640 ms per cache miss on a 6k-artist library.
    # The case analysis is local_relation_views' own: a current projection serves its entries, a
    # projection that is not proven compatible serves nothing, and a library without one serves its
    # legacy metadata copy.
    sections = ("alias_to_canonical", "canonical_to_aliases")
    section_sql = ",\n".join(
        f"""      case
        when relation_snapshot.projection_current then coalesce((
          select jsonb_object_agg(entries.entry_key, entries.payload)
          from library.local_relation_projection_entries entries
          where entries.library_id = relation_snapshot.id and entries.section = '{section}'), '{{}}'::jsonb)
        when relation_snapshot.projection_started then '{{}}'::jsonb
        else coalesce(relation_snapshot.metadata #> '{{scan_cache,relation_views,{section}}}', '{{}}'::jsonb)
      end as {section}"""
        for section in (sections if include_sections else ())
    )
    if section_sql:
        section_sql += ","
    legacy_structure_sql = "\n        and ".join(
        f"jsonb_typeof(relation_snapshot.metadata #> '{{scan_cache,relation_views,{section}}}') = '{kind}'"
        for section, kind in (
            ("alias_to_canonical", "object"),
            ("canonical_to_aliases", "object"),
            ("artists", "array"),
            ("artists_sidebar", "array"),
        )
    )
    return f"""
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ), relation_snapshot as materialized (
          select library.libraries.id, library.libraries.metadata,
            exists(
              select 1 from library.local_relation_projection_state state
              join library.local_relation_compatibility_state compatibility using (library_id)
              where state.library_id = library.libraries.id
                and compatibility.current_semantics = '{CURRENT_ALIAS_POLICY}'
                and compatibility.legacy_semantics = '{LEGACY_ALIAS_POLICY}'
                and compatibility.source_fingerprint = state.source_fingerprint
                and compatibility.last_publication_xid = state.last_publication_xid
            ) as projection_current,
            exists(
              select 1 from library.local_relation_projection_state state
              where state.library_id = library.libraries.id
            ) as projection_started
          from library.libraries
          join bootstrap_context on bootstrap_context.library_id = library.libraries.id
        )
    select
      relation_snapshot.id as library_id,
      md5(coalesce(
        relation_snapshot.metadata #> '{{scan_cache,relation_projection}}',
        '{{}}'::jsonb
      )::text || coalesce((select state.last_publication_xid::text
        from library.local_relation_projection_state state
        where state.library_id = relation_snapshot.id), '')) as relation_alias_fingerprint,
      relation_snapshot.id::text || ':' || (select state.last_publication_xid::text
        from library.local_relation_projection_state state
        where state.library_id = relation_snapshot.id) as relation_publication,
      relation_snapshot.projection_current,
{section_sql}
      coalesce(
        relation_snapshot.metadata #> '{{scan_cache,relation_projection}}',
        '{{}}'::jsonb
      ) as relation_projection,
          (
            not jsonb_path_exists(
              relation_snapshot.metadata,
              '$.scan_cache.relation_views'
            )
            and not jsonb_path_exists(
              relation_snapshot.metadata,
              '$.scan_cache.relation_projection'
            )
          ) as projection_snapshot_missing,
      case
        when relation_snapshot.projection_current then true
        when relation_snapshot.projection_started then false
        else coalesce(
        {legacy_structure_sql},
        false)
      end as projection_structure_complete
        from relation_snapshot
        limit 1;
    """


def _mojibake_candidate_fields_sql(text_expressions: Iterable[str]) -> str:
    return "(\n" + "\n          or ".join(
        _mojibake_candidate_signal_sql(expression).strip()
        for expression in text_expressions
    ) + "\n        )"


def _missing_exception_override_lateral_sql(
    *, library_id: str, track_id: str, private_path: str
) -> str:
    return f"""
        left join lateral (
          select overrides.override_payload
          from library.exception_overrides overrides
          where overrides.library_id = {library_id}
            and (overrides.track_key = {private_path} or overrides.track_id = {track_id})
          order by case when overrides.track_key = {private_path} then 0 else 1 end,
                   overrides.updated_at desc,
                   overrides.id desc
          limit 1
        ) exception_override on true
    """


def _missing_reportable_exception_predicate_sql(file_metadata: str) -> str:
    return f"""lower(btrim(coalesce(
      case when exception_override.override_payload ? 'exception_type'
        then exception_override.override_payload ->> 'exception_type'
        else {file_metadata} #>> '{{scan_cache,file_entry,exception_type}}' end,
      ''
    ))) not in ('interview', 'non-album rarity', 'non album rarity', 'custom collection')"""


def _missing_album_order_sql(*, after: bool = False) -> str:
    after_clause = "" if not after else """
           and (
             lower(coalesce(albums.title, '') collate "und-x-icu") collate "C",
             lower(coalesce(nullif(albums.metadata ->> 'album_artist', ''),
                            artists.name, '') collate "und-x-icu") collate "C",
             coalesce(albums.release_year::text, '') collate "C",
             lower(coalesce(albums.album_key, '') collate "und-x-icu") collate "C"
           ) > (
             %(after_name)s collate "C", %(after_artist)s collate "C",
             %(after_year)s collate "C", %(after_key)s collate "C"
           )
    """
    return """
        with bootstrap_context as materialized (
          select libraries.id as library_id
          from app.bootstrap_owners owners
          join library.libraries libraries
            on libraries.owner_account_id = owners.account_id
           and libraries.name = 'Local Library'
           and libraries.library_kind = 'local'
          where owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ), stale_album_candidates as materialized (
          select distinct tracks.library_id, tracks.album_id
          from library.local_track_files files
          join library.local_tracks tracks on tracks.id = files.track_id
          join bootstrap_context on bootstrap_context.library_id = tracks.library_id
          where files.scan_cache_stale is true
        )
        select
          albums.album_key as key,
          coalesce(albums.title, '') as name,
          coalesce(nullif(albums.metadata ->> 'album_artist', ''), artists.name, '') as album_artist,
          coalesce(albums.release_year::text, '') as year
        from stale_album_candidates
        join library.local_albums albums
          on albums.id = stale_album_candidates.album_id
         and albums.library_id = stale_album_candidates.library_id
        left join library.local_artists artists
          on artists.id = albums.artist_id
         and artists.library_id = albums.library_id
        join library.local_tracks tracks
          on tracks.album_id = albums.id
         and tracks.library_id = albums.library_id
        join library.local_track_files files on files.track_id = tracks.id
        __EXCEPTION_OVERRIDE__
        where __ACTIVE_ROOT__
        group by albums.id, artists.name
        having bool_and(files.scan_cache_stale)
           and bool_or(__REPORTABLE_EXCEPTION__)
           __AFTER__
        order by
          lower(coalesce(albums.title, '') collate "und-x-icu") collate "C",
          lower(coalesce(nullif(albums.metadata ->> 'album_artist', ''),
                         artists.name, '') collate "und-x-icu") collate "C",
          coalesce(albums.release_year::text, '') collate "C",
          lower(coalesce(albums.album_key, '') collate "und-x-icu") collate "C"
        limit %(limit)s::integer
    """.replace(
        "__EXCEPTION_OVERRIDE__",
        _missing_exception_override_lateral_sql(
            library_id="albums.library_id",
            track_id="tracks.id",
            private_path="files.private_path",
        ),
    ).replace(
        "__REPORTABLE_EXCEPTION__",
        _missing_reportable_exception_predicate_sql("files.metadata"),
    ).replace(
        "__AFTER__",
        after_clause,
    ).replace("__ACTIVE_ROOT__", _file_root_active_sql("files"))


def _missing_albums_sql(
    *,
    scoped_artists: bool = False,
    scoped_albums: bool = False,
    bounded: bool = False,
) -> str:
    artist_scope = """
            and exists (
              select 1 from library.local_artists candidate_artist
              where candidate_artist.id = library.local_albums.artist_id
                and candidate_artist.library_id = library.local_albums.library_id
                and candidate_artist.artist_key = any(%(artist_keys)s::text[])
            )
    """ if scoped_artists else ""
    bounded_order = """
      order by
        lower(coalesce(library.local_albums.title, '')) collate "C",
        lower(coalesce(nullif(library.local_albums.metadata ->> 'album_artist', ''),
                       missing_album_artist.name, '')) collate "C",
        coalesce(library.local_albums.release_year::text, '') collate "C",
        lower(coalesce(library.local_albums.album_key, '')) collate "C"
      limit %(limit)s::integer
    """ if bounded else ""
    return """
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ),
        stale_album_candidates as materialized (
          __STALE_ALBUM_CANDIDATES__
        ),
        missing_albums as (
          select
            library.local_albums.id as album_id,
            library.local_albums.library_id,
            bool_and(library.local_track_files.scan_cache_stale) as all_files_stale,
            min(library.local_track_files.metadata #>> '{scan_cache,stale_marked_at}')
              as missing_since
          from library.local_albums
          left join library.local_artists missing_album_artist
            on missing_album_artist.id = library.local_albums.artist_id
          join bootstrap_context
            on bootstrap_context.library_id = library.local_albums.library_id
          join stale_album_candidates
            on stale_album_candidates.library_id = library.local_albums.library_id
           and stale_album_candidates.album_id = library.local_albums.id
          join library.local_tracks
            on library.local_tracks.album_id = library.local_albums.id
          join library.local_track_files
            on library.local_track_files.track_id = library.local_tracks.id
          where (%(album_key)s::text is null or library.local_albums.album_key = %(album_key)s::text)
            and __ACTIVE_ROOT__
          __ARTIST_SCOPE__
          group by library.local_albums.id, missing_album_artist.name
          having bool_and(library.local_track_files.scan_cache_stale)
          __BOUNDED_ORDER__
        ),
        missing_album_featured_artists as (
          select
            missing_albums.album_id,
            array_agg(library.local_artists.name::text) as artist_names
          from missing_albums
          join library.local_album_featured_artists
            on library.local_album_featured_artists.album_id = missing_albums.album_id
           and library.local_album_featured_artists.library_id = missing_albums.library_id
          join library.local_artists
            on library.local_artists.id = library.local_album_featured_artists.artist_id
           and library.local_artists.library_id = missing_albums.library_id
          group by missing_albums.album_id
        )
        select
          library.local_artists.id as artist_id,
          library.local_artists.name as artist_name,
          library.local_artists.sort_name as artist_sort_name,
          library.local_albums.id as album_id,
          library.local_albums.album_key,
          library.local_albums.title as album_title,
          library.local_albums.release_year as album_release_year,
          library.local_albums.cover_path as album_cover_path,
          library.local_albums.library_id as album_library_id,
          library.local_albums.metadata as album_metadata,
          coalesce(missing_album_featured_artists.artist_names, array[]::text[])
            as album_featured_artist_names,
          library.local_tracks.id as track_id,
          library.local_tracks.track_key,
          library.local_tracks.title as track_title,
          library.local_tracks.duration_seconds,
          library.local_track_files.private_path as file_private_path,
          library.local_track_files.scan_cache_stale as file_scan_cache_stale,
          library.local_track_files.metadata #>> '{scan_cache,stale_marked_at}'
            as file_stale_marked_at,
          library.local_track_files.metadata #>> '{scan_cache,missing_reason}'
            as file_missing_reason,
          library.local_track_files.library_root_id as file_library_root_id,
          library.library_roots.root_kind as file_library_root_category
        from missing_albums
        left join missing_album_featured_artists
          on missing_album_featured_artists.album_id = missing_albums.album_id
        join library.local_albums on library.local_albums.id = missing_albums.album_id
        left join library.local_artists on library.local_artists.id = library.local_albums.artist_id
        join library.local_tracks on library.local_tracks.album_id = library.local_albums.id
        join library.local_track_files on library.local_track_files.track_id = library.local_tracks.id
        left join library.library_roots on library.library_roots.id = library.local_track_files.library_root_id
        __EXCEPTION_OVERRIDE__
        where __REPORTABLE_EXCEPTION__
          and __ACTIVE_ROOT__
        order by library.local_albums.album_key, library.local_tracks.id;
    """.replace("__ACTIVE_ROOT__", _file_root_active_sql("library.local_track_files")).replace("__STALE_ALBUM_CANDIDATES__", """
          -- Keyed from the named albums: each step's predicates match only its key's index, so the read
          -- stays with those albums without statistics. A library_id filter on the tracks would match a
          -- library_id-prefixed index that, unanalysed, looks as selective and walks every track.
          -- One unique-key lookup per named album: as a single ``= any`` test the planner, unanalysed,
          -- answered it from a library_id-prefixed index and read every album of the library. A key
          -- named twice is looked up once. The lookups run only when some file is missing at all (one
          -- read of the missing-files index, ordered so that index is the one read): with none, which is
          -- the usual state, the named albums are not read.
          select scoped_album.library_id, scoped_album.id as album_id
          from bootstrap_context
          cross join (select distinct album_key from unnest(%(album_keys)s::text[]) as named(album_key)) wanted
          cross join lateral (
            select albums.library_id, albums.id from library.local_albums albums
            where albums.library_id = bootstrap_context.library_id and albums.album_key = wanted.album_key
            limit 1) scoped_album
          where (
            select any_stale.track_id from library.local_track_files any_stale
            where any_stale.scan_cache_stale is true order by any_stale.track_id limit 1) is not null
          and exists (
            select 1 from library.local_tracks stale_tracks
            join library.local_track_files stale_files
              on stale_files.track_id = stale_tracks.id and stale_files.scan_cache_stale is true
            where stale_tracks.album_id = scoped_album.id)
    """ if scoped_albums else """
          select distinct stale_tracks.library_id, stale_tracks.album_id
          from library.local_track_files stale_files
          join library.local_tracks stale_tracks on stale_tracks.id = stale_files.track_id
          join bootstrap_context on bootstrap_context.library_id = stale_tracks.library_id
          where stale_files.scan_cache_stale is true
    """).replace("__ARTIST_SCOPE__", artist_scope + (
        " and library.local_albums.album_key = any(%(album_keys)s::text[])" if scoped_albums else ""
    )).replace("__BOUNDED_ORDER__", bounded_order).replace(
        "__EXCEPTION_OVERRIDE__",
        _missing_exception_override_lateral_sql(
            library_id="missing_albums.library_id",
            track_id="library.local_tracks.id",
            private_path="library.local_track_files.private_path",
        ),
    ).replace(
        "__REPORTABLE_EXCEPTION__",
        _missing_reportable_exception_predicate_sql(
            "library.local_track_files.metadata"
        ),
    )


def _physical_parent_sql(path_expression: str) -> str:
    return f"""regexp_replace(
              case when library.local_path_style({path_expression}) = 'windows'
                then replace(library.local_path_key({path_expression}), chr(92), '/')
                else library.local_path_key({path_expression}) end,
              '/[^/]*$', ''
            )"""


def _physical_album_container_sql(path_expression: str) -> str:
    parent = f"regexp_replace(replace({path_expression}, chr(92), '/'), '/[^/]*$', '')"
    name = f"regexp_replace({parent}, '^.*/', '')"
    return f"""case when {name} ~* '(^|[^[:alnum:]])(cd|disc|disk)[[:space:]]*[-_.]?[[:space:]]*[0-9]{{1,2}}([^[:alnum:]]|$)'
        then regexp_replace({parent}, '/[^/]*$', '') else {parent} end"""


def _duplicate_source_rows_for_album_ids_sql() -> str:
    seed_container = _physical_album_container_sql("seed_files.private_path")
    scoped_container = _physical_album_container_sql("files.private_path")
    return f"""
        with bootstrap_context as materialized (
            select library.libraries.id as library_id
            from app.bootstrap_owners
            join library.libraries
              on library.libraries.owner_account_id = app.bootstrap_owners.account_id
             and library.libraries.name = 'Local Library'
             and library.libraries.library_kind = 'local'
            where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
            limit 1
        ),
        candidate_containers as materialized (
            -- Each step is a keyed lookup from the candidate ids (offset 0 keeps it one), so the read
            -- follows the candidates at any library size.
            select distinct
                albums.id as candidate_album_id,
                {seed_container} as folder
            from unnest(%(album_ids)s::bigint[]) as wanted(album_id)
            join lateral (
                select albums.id, albums.library_id from library.local_albums albums
                where albums.id = wanted.album_id offset 0
            ) albums on true
            join bootstrap_context
              on bootstrap_context.library_id = albums.library_id
            join lateral (
                select seed_tracks.id from library.local_tracks seed_tracks
                where seed_tracks.album_id = albums.id and seed_tracks.library_id = albums.library_id offset 0
            ) seed_tracks on true
            join lateral (
                select seed_files.private_path, seed_files.library_root_id from library.local_track_files seed_files
                where seed_files.track_id = seed_tracks.id and seed_files.scan_cache_stale is false offset 0
            ) seed_files on true
            join library.library_roots seed_roots
              on seed_roots.id = seed_files.library_root_id
             and seed_roots.library_id = albums.library_id
             and seed_roots.is_active is true
        ),
        candidate_prefixes as (
            select
                candidate_album_id,
                folder,
                folder || '/' as prefix,
                folder || '0' as upper_bound
            from candidate_containers
            union all
            select
                candidate_album_id,
                folder,
                replace(folder, '/', chr(92)) || chr(92) as prefix,
                replace(folder, '/', chr(92)) || ']' as upper_bound
            from candidate_containers
        ),
        scoped_files as materialized (
            select
                candidate_prefixes.candidate_album_id,
                files.id,
                files.track_id,
                files.private_path,
                files.library_root_id,
                files.metadata,
                files.file_volume_id,
                files.file_object_id
            from candidate_prefixes
            join lateral (
                select files.*
                from library.local_track_files files
                where files.private_path >= candidate_prefixes.prefix
                  and files.private_path < candidate_prefixes.upper_bound
                  and files.scan_cache_stale is false
                offset 0
            ) files on true
            where {scoped_container} = candidate_prefixes.folder
        )
        select
            albums.id as album_id,
            albums.album_key,
            albums.title as album_title,
            albums.release_year as album_release_year,
            albums.cover_path as album_cover_path,
            albums.metadata -> 'stray_duplicate_of' as stray_duplicate_of,
            albums.metadata -> 'incomplete_copy_of' as incomplete_copy_of,
            coalesce(
                nullif(albums.metadata ->> 'album_artist', ''),
                artists.name
            ) as artist_name,
            tracks.id as track_id,
            tracks.track_key,
            tracks.title as track_title,
            tracks.disc_number,
            tracks.track_number,
            tracks.duration_seconds,
            files.private_path as file_private_path,
            files.library_root_id as file_library_root_id,
            files.metadata ->> 'library_root_category' as file_library_root_category,
            files.metadata #> '{{scan_cache,file_entry}}' as file_entry,
            files.file_volume_id,
            files.file_object_id
        from scoped_files files
        -- Keyed reads of the candidates' own rows (offset 0 keeps each a per-row lookup): a hash join
        -- would read every track and artist of the library (6.5, 11-24).
        join lateral (
            select tracks.* from library.local_tracks tracks where tracks.id = files.track_id offset 0
        ) tracks on true
        join bootstrap_context
          on bootstrap_context.library_id = tracks.library_id
        join lateral (
            select albums.* from library.local_albums albums
            where albums.id = tracks.album_id and albums.library_id = tracks.library_id offset 0
        ) albums on true
        join library.library_roots roots
          on roots.id = files.library_root_id
         and roots.library_id = tracks.library_id
         and roots.is_active is true
        left join lateral (
            select artists.name from library.local_artists artists where artists.id = albums.artist_id offset 0
        ) artists on true;
    """

def _problematic_files_sql(
    *,
    candidate_summary: bool = False,
    candidate_ids_only: bool = False,
    candidate_ids_page: bool = False,
    candidate_ids_after: bool = False,
    selected_album_ids: bool = False,
    targeted_problem_owners: bool = False,
    duplicate_candidates: bool = False,
    duplicate_sources_only: bool = False,
    path_columns: bool = False,
    musicbrainz_artist: bool = False,
    cover_not_found: bool = False,
) -> str:
    album_flag_ctes = "" if duplicate_sources_only else """
        spotify_quota_albums as materialized (
          select tasks.task_key
          from ops.cover_lookup_tasks tasks
          join bootstrap_context on bootstrap_context.library_id = tasks.library_id
          where tasks.metadata ->> 'source_family' = 'automatic_cover_provider_outcomes_v1'
            and tasks.metadata ->> 'provider' = 'search_spotify'
            and tasks.metadata ->> 'category' = 'rate_limit_quota'
            and tasks.status = 'failed'
        ),
    """


    if duplicate_sources_only and (not duplicate_candidates or candidate_summary or targeted_problem_owners):
        raise ValueError("Duplicate source projection requires only duplicate_candidates=True.")
    if musicbrainz_artist and (not duplicate_candidates or duplicate_sources_only):
        raise ValueError("The album MusicBrainz artist rides only on the duplicate-candidate detail read.")
    if (candidate_ids_only or candidate_ids_page or selected_album_ids) and not candidate_summary:
        raise ValueError("Problematic candidate query modes require candidate_summary=True.")
    if sum((candidate_ids_only, candidate_ids_page, selected_album_ids)) > 1:
        raise ValueError("Problematic candidate query modes are mutually exclusive.")
    inventory_physical_context = candidate_summary and not selected_album_ids
    physical_scope_ctes = ""
    physical_scope_join = ""
    if not inventory_physical_context:
        physical_scope_ctes = r"""
        physical_seed_folders as materialized (
          select distinct selected_albums.library_id, seed_files.library_root_id,
            regexp_replace(case when library.local_path_style(seed_files.private_path) = 'windows'
              then replace(library.local_path_key(seed_files.private_path), chr(92), '/')
              else library.local_path_key(seed_files.private_path) end, '/[^/]*$', '') as physical_parent
          from selected_albums
          -- Each selected album's tracks by key: a join hashed every track of the library (BI-20).
          join lateral (
            select album_tracks.id
            from library.local_tracks album_tracks
            where album_tracks.album_id = selected_albums.id
              and album_tracks.library_id = selected_albums.library_id
            offset 0
          ) seed_tracks on true
          join library.local_track_files seed_files on seed_files.track_id = seed_tracks.id
          join library.library_roots seed_roots
            on seed_roots.id = seed_files.library_root_id
           and seed_roots.library_id = selected_albums.library_id
           and seed_roots.is_active is true
          where seed_files.scan_cache_stale is false
        ),
        physical_scope_file_ids as materialized (
          select distinct scoped_files.id
          from physical_seed_folders
          join lateral (
            -- Check each folder file's track by key; a join outside this lateral
            -- hashed every track in the library.
            select files.id
            from library.local_track_files files
            join library.local_tracks scoped_tracks
              on scoped_tracks.id = files.track_id
             and scoped_tracks.library_id = physical_seed_folders.library_id
            where files.library_root_id = physical_seed_folders.library_root_id
              and regexp_replace(case when library.local_path_style(files.private_path) = 'windows'
                then replace(library.local_path_key(files.private_path), chr(92), '/')
                else library.local_path_key(files.private_path) end, '/[^/]*$', '')
                = physical_seed_folders.physical_parent
              and files.scan_cache_stale is false
            offset 0
          ) scoped_files on true
        ),
        """
        physical_scope_join = "join physical_scope_file_ids on physical_scope_file_ids.id = library.local_track_files.id"
    # This context precedes album selection: an off-page album can share the
    # selected file's folder. Root identity and immediate parent remain distinct.
    physical_file_ctes = r"""
        active_problem_rows as materialized (
          select library.local_track_files.id as file_id,
            library.local_track_files.private_path,
            library.local_tracks.album_id, library.local_tracks.library_id,
            library.local_track_files.library_root_id,
            library.local_track_files.file_size_bytes as file_size,
            library.local_track_files.file_volume_id, library.local_track_files.file_object_id,
            __PHYSICAL_PARENT__ as physical_parent,
            __SOURCE_DIRECTORY__ as source_directory,
            __PHYSICAL_ALBUM_CONTAINER__ as physical_album_container,
            library.local_track_files.track_id,
            coalesce(nullif(library.local_tracks.disc_number, 0), 1) as disc_number,
            case when library.local_tracks.track_number > 0
              then library.local_tracks.track_number end as effective_track_number,
            (library.local_tracks.scan_title_problem_candidate is true
              or library.local_tracks.track_number is null
              or library.local_tracks.track_number <= 0) as track_problem,
            (library.local_track_files.scan_file_entry_is_object is true
              and (library.local_track_files.scan_file_text_mojibake_candidate is true
                or library.local_track_files.scan_file_metadata_problem_candidate is true
                or text_corrections.track_file_id is not null)) as file_problem,
            nullif(lower(btrim(library.local_track_files.scan_file_album)), '') as file_album,
            nullif(lower(btrim(library.local_track_files.scan_file_album_artist)), '') as file_album_artist,
            nullif(lower(btrim(library.local_track_files.scan_file_artist)), '') as file_artist,
            nullif(btrim(coalesce(library.local_track_files.scan_file_year, '')), '') as file_year,
            __FILE_ALBUM_IDENTITY__ as file_album_identity
          from library.local_track_files
          __PHYSICAL_SCOPE_JOIN__
          join library.local_tracks
            on library.local_tracks.id = library.local_track_files.track_id
          join bootstrap_context on bootstrap_context.library_id = library.local_tracks.library_id
          join library.library_roots roots
            on roots.id = library.local_track_files.library_root_id
           and roots.library_id = library.local_tracks.library_id
           and roots.is_active is true
          left join library.local_track_file_text_corrections text_corrections
            on text_corrections.track_file_id = library.local_track_files.id
          where library.local_track_files.scan_cache_stale is false
            and __PATH_KEY_PRESENT__
        ),
        __STRICT_MIXED_FOLDERS__,
        physical_file_context as materialized (
          select files.*,
            mixed.library_id is not null as file_mixed_album_folder,
            membership.problem as local_album_membership_problem,
            -- One file under two paths (design 2026-12-08, section 6): indexed twice before the scan prevented it,
            -- or another path the scan withheld (0360). Keyed probes: the identity index, the alias index.
            ((files.file_object_id is not null and exists (
              select 1 from library.local_track_files others
              where others.file_volume_id = files.file_volume_id
                and others.file_object_id = files.file_object_id
                and others.id <> files.file_id
                and others.scan_cache_stale is false
            )) or exists (
              select 1 from library.prevented_file_aliases prevented where prevented.track_file_id = files.file_id
            )) as file_identity_alias
          from active_problem_rows files
          left join local_album_membership membership on membership.file_id = files.file_id
          left join strict_mixed_folders mixed
            on mixed.library_id = files.library_id
           and mixed.library_root_id = files.library_root_id
           and mixed.physical_parent = files.physical_parent
        ),
        exception_override_files as materialized (
          -- The few files that carry an exception override, found first. Joining
          -- every active file to its folder companions before this filter made
          -- millions of rows on a real library (46 s of a 53 s cold request). One
          -- pass over the active files matches an override by track id or by path.
          select distinct
            exception_files.track_id,
            exception_files.library_id,
            exception_files.library_root_id,
            exception_files.physical_album_container,
            exception_files.file_album,
            exception_files.file_album_artist,
            exception_files.file_year
          from active_problem_rows exception_files
          where exception_files.file_album is not null
            and exception_files.file_album_artist is not null
            and (
              (exception_files.library_id, exception_files.track_id) in (
                select overrides.library_id, overrides.track_id
                from library.exception_overrides overrides
                where nullif(btrim(overrides.override_payload ->> 'exception_type'), '') is not null
              )
              or (exception_files.library_id, exception_files.private_path) in (
                select overrides.library_id, overrides.track_key
                from library.exception_overrides overrides
                where nullif(btrim(overrides.override_payload ->> 'exception_type'), '') is not null
              )
            )
        ),
        exception_source_tracks as materialized (
          select distinct
            source_files.album_id as source_album_id,
            exception_tracks.id,
            exception_tracks.library_id,
            exception_tracks.track_key,
            exception_tracks.title,
            exception_tracks.disc_number,
            exception_tracks.track_number,
            exception_tracks.duration_seconds
          from exception_override_files exception_files
          join library.local_tracks exception_tracks
            on exception_tracks.id = exception_files.track_id
           and exception_tracks.library_id = exception_files.library_id
          join active_problem_rows source_files
            on source_files.library_id = exception_files.library_id
           and source_files.library_root_id = exception_files.library_root_id
           and source_files.physical_album_container = exception_files.physical_album_container
           and source_files.file_album = exception_files.file_album
           and source_files.file_album_artist = exception_files.file_album_artist
           and source_files.file_year is not distinct from exception_files.file_year
           and source_files.album_id is not null
        ),
    """
    physical_file_ctes = (
        physical_scope_ctes
        + local_album_membership_ctes_sql(scope_file_ids=not inventory_physical_context)
        + ","
        + physical_file_ctes.replace(
            "__PHYSICAL_SCOPE_JOIN__", physical_scope_join,
        ).replace(
            # Computed once per row so the duplicate join can hash on it.
            "__PHYSICAL_ALBUM_CONTAINER__",
            "library.local_track_files.scan_physical_album_container" if path_columns
            else _physical_album_container_sql("library.local_track_files.private_path"),
        ).replace(
            "__PHYSICAL_PARENT__",
            "library.local_track_files.scan_physical_parent" if path_columns
            else _physical_parent_sql("library.local_track_files.private_path"),
        ).replace(
            "__SOURCE_DIRECTORY__",
            "library.local_track_files.scan_source_directory" if path_columns
            else "regexp_replace(replace(library.local_track_files.private_path, chr(92), '/'), '/[^/]*$', '')",
        ).replace(
            "__PATH_KEY_PRESENT__",
            "library.local_track_files.scan_path_key_present is true" if path_columns
            else "library.local_path_key(library.local_track_files.private_path) <> ''",
        ).replace(
            "__STRICT_MIXED_FOLDERS__",
            strict_multi_album_folders_sql(
                """select files.library_id, files.library_root_id, files.physical_parent, files.file_id,
                     files.album_id, files.disc_number, files.effective_track_number as track_number,
                     membership.problem as membership_problem
                   from active_problem_rows files
                   left join local_album_membership membership on membership.file_id = files.file_id""",
                (lambda path: path.replace("private_path", "scan_physical_parent")) if path_columns
                else _physical_parent_sql,
            ),
        ).replace(
            "__FILE_ALBUM_IDENTITY__",
            "library.local_track_files.scan_file_album_identity" if path_columns
            else "library.duplicate_identity_text(nullif(lower(btrim(library.local_track_files.scan_file_album)), ''))",
        )
    )
    candidate_ctes = ""
    selected_album_join = ""
    selected_album_filter = (
        "where (%(album_key)s::text is null or library.local_albums.album_key = %(album_key)s::text)"
    )
    if duplicate_candidates:
        selected_album_filter = "where library.local_albums.id = any(%(album_ids)s::bigint[])"
    if targeted_problem_owners:
        # The named albums and the owners of the named files, each found by key into a one-time array: an
        # "or exists" here read every album of the library and planned the folder scope over every file
        # (audit 2026-12-09, BI-20).
        selected_album_filter = """
          where library.local_albums.id = any(array(
            select keyed_albums.id
            from library.local_albums as keyed_albums
            join bootstrap_context on bootstrap_context.library_id = keyed_albums.library_id
            where keyed_albums.album_key = any(%(album_keys)s::text[])
            union
            select owner_tracks.album_id
            from library.local_track_files as owner_files
            join library.local_tracks as owner_tracks on owner_tracks.id = owner_files.track_id
            join bootstrap_context on bootstrap_context.library_id = owner_tracks.library_id
            where owner_files.private_path = any(%(file_paths)s::text[])
              and owner_files.scan_cache_stale is false
          ))
        """
    duplicate_album_ids_cte = """
        duplicate_album_ids as (
          -- Duplicate-source checks run only for these albums. PostgreSQL 18
          -- duplicate_identity_text is Python's NFC + casefold identity, so equal
          -- identities are complete; older servers only lower(), so they keep the
          -- broad superset as duplicate candidates too.
          -- One pass over the rows each, by window: a join of these rows to their own groups became a nested loop
          -- that rescanned every row per row when the planner had no statistics (a freshly written library).
          select distinct album_id
          from (
            -- The number of directories an identity is in: the highest dense rank of its source directories.
            select album_id, max(directory_rank) over identity as directories
            from (
              select album_id, file_year, file_album_identity,
                dense_rank() over (identity order by source_directory) as directory_rank
              from active_problem_rows
              where file_album_identity is not null and file_year is not null
              window identity as (partition by file_year, file_album_identity)
            ) ranked
            window identity as (partition by file_year, file_album_identity)
          ) identities
          where directories > 1
          union
          select album_id
          from (
            select album_id, file_year,
              bool_or(octet_length(file_album) <> length(file_album)) over (partition by file_year) as multibyte_year
            from active_problem_rows
            where current_setting('server_version_num')::integer < 180000
          ) years
          where file_year is not null and multibyte_year
        ),
    """
    if candidate_summary and not selected_album_ids:
        album_text_expressions = (
            "coalesce(library.local_albums.title, '')",
            "coalesce(nullif(library.local_albums.metadata ->> 'album_artist', ''), library.local_artists.name, '')",
        )
        candidate_sources = [
            "select album_id from active_candidate_ids",
            "select album_id from cue_problem_album_ids",
            "select album_id from active_problem_rows where file_size = 0",
            # "Broken Files": only a track without a length or of length 0 can have a read problem, so few stored
            # entries are opened.
            """select problem.album_id from library.local_tracks tracks
               join active_problem_rows problem on problem.track_id = tracks.id
               join library.local_track_files files on files.id = problem.file_id
               where (tracks.duration_seconds is null or tracks.duration_seconds <= 0)
                 and jsonb_typeof(files.metadata #> '{scan_cache,file_entry,audio_read_problem}') = 'object'""",
            "select album_id from physical_file_context where file_identity_alias",
            """select problem.album_id from active_problem_rows problem
               join strict_mixed_folders mixed
                 on mixed.library_id = problem.library_id
                and mixed.library_root_id = problem.library_root_id
                and mixed.physical_parent = problem.physical_parent""",
            """select problem.album_id from active_problem_rows problem
               join local_album_membership membership
                 on membership.file_id = problem.file_id""",
            "select album_id from required_text_missing_album_ids",
            """select album_id from active_problem_rows
               where file_album ~ '[])]$'
                 and (position('edition' in file_album) > 0
                   or position('издание' in file_album) > 0
                   or position('remaster' in file_album) > 0)""",
            "select album_id from duplicate_album_ids",
            # Copies the stored duplicate results hold wherever they sit (one folder's copies, linked copies).
            """select results.album_id from library.album_duplicate_results results
               join bootstrap_context on bootstrap_context.library_id = results.library_id
               where (results.result ->> 'has_duplicate_files')::boolean""",
            """select album_id from active_track_order_rollup
               where incomplete_track_order is true""",
            # A superset of "Album in multiple folders" (_album_in_multiple_folders decides): files in two or
            # more folders, disc folders of one album folder included.
            """select album_id from active_problem_rows group by album_id
               having count(distinct (library_root_id, physical_parent)) > 1""",
        ]
        candidate_ctes = duplicate_album_ids_cte + """
        active_album_rollup as (
          select
            active_problem_rows.album_id,
            bool_or(active_problem_rows.track_problem) as track_problem,
            bool_or(active_problem_rows.file_problem) as file_problem,
            min(active_problem_rows.file_album) as min_file_album,
            max(active_problem_rows.file_album) as max_file_album,
            count(active_problem_rows.file_album) < count(*) as has_blank_album,
            min(active_problem_rows.file_album_artist) as min_file_album_artist,
            max(active_problem_rows.file_album_artist) as max_file_album_artist,
            count(active_problem_rows.file_album_artist) < count(*) as has_blank_album_artist,
            -- A superset of "Album artist does not match track artist" (_album_artist_differs_from_track_artist):
            -- two or more files, every one naming both artists, and each its track artist another spelling.
            count(*) > 1 and count(active_problem_rows.file_artist) = count(*)
              and bool_and(active_problem_rows.file_artist <> active_problem_rows.file_album_artist)
              as track_artist_differs,
            min(active_problem_rows.file_year) as min_file_year,
            max(active_problem_rows.file_year) as max_file_year,
            -- A blank file year splits a release by year in Python ("Missing year").
            count(active_problem_rows.file_year) < count(*) as has_blank_year
          from active_problem_rows
          group by active_problem_rows.album_id
        ),
        required_text_missing_album_ids as (
          select distinct library.local_tracks.album_id
          from library.local_track_files
          join library.local_tracks
            on library.local_tracks.id = library.local_track_files.track_id
          where library.local_track_files.scan_cache_stale is false
            and library.local_track_files.scan_file_entry_is_object is true
            and (
              coalesce(library.local_track_files.scan_file_album, '') !~ '[^[:space:]]'
              or coalesce(library.local_track_files.scan_file_album_artist, '') !~ '[^[:space:]]'
              or coalesce(library.local_track_files.scan_file_artist, '') !~ '[^[:space:]]'
              or coalesce(library.local_track_files.scan_file_title, '') !~ '[^[:space:]]'
            )
            and (
              (select count(*) = 1 from library.libraries)
              or library.local_tracks.library_id = (
                select library_id from bootstrap_context
              )
            )
        ),
        active_candidate_ids as (
          select library.local_albums.id as album_id
          from active_album_rollup
          join library.local_albums
            on library.local_albums.id = active_album_rollup.album_id
          left join library.local_artists
            on library.local_artists.id = library.local_albums.artist_id
          where
            lower(btrim(coalesce(library.local_albums.title, ''))) in ('', 'unknown', 'unknown artist', 'unknown album', 'none', 'null')
            or lower(btrim(coalesce(
              nullif(library.local_albums.metadata ->> 'album_artist', ''),
              library.local_artists.name,
              ''
            ))) in ('', 'unknown', 'unknown artist', 'unknown album', 'none', 'null')
            or btrim(coalesce(library.local_albums.title, '')) = '?'
            or btrim(coalesce(
              nullif(library.local_albums.metadata ->> 'album_artist', ''),
              library.local_artists.name,
              ''
            )) = '?'
            or __ALBUM_MOJIBAKE_CANDIDATE__
            or library.local_albums.release_year is null
            or library.local_albums.release_year <= 0
            or nullif(btrim(coalesce(library.local_albums.cover_path, '')), '') is null
            or (library.local_albums.id::text || ':search_spotify') in (select task_key from spotify_quota_albums)
            or (
              case
                when btrim(coalesce(library.local_albums.metadata ->> 'local_cover_width', '')) ~ '^[+-]?[0-9]+$'
                  then btrim(library.local_albums.metadata ->> 'local_cover_width')::numeric
              end > 0
              and case
                when btrim(coalesce(library.local_albums.metadata ->> 'local_cover_height', '')) ~ '^[+-]?[0-9]+$'
                  then btrim(library.local_albums.metadata ->> 'local_cover_height')::numeric
              end > 0
              and (
                case
                  when btrim(coalesce(library.local_albums.metadata ->> 'local_cover_width', '')) ~ '^[+-]?[0-9]+$'
                    then btrim(library.local_albums.metadata ->> 'local_cover_width')::numeric
                end < 600
                or case
                  when btrim(coalesce(library.local_albums.metadata ->> 'local_cover_height', '')) ~ '^[+-]?[0-9]+$'
                    then btrim(library.local_albums.metadata ->> 'local_cover_height')::numeric
                end < 600
              )
            )
            or active_album_rollup.track_problem
            or library.local_albums.metadata ? 'stray_duplicate_of'
            or exists (
              select 1 from library.local_albums stray_album
              where stray_album.library_id=library.local_albums.library_id
                and stray_album.metadata #>> '{stray_duplicate_of,album_id}'
                    = library.local_albums.id::text
            )
            or library.local_albums.metadata ? 'incomplete_copy_of'
            or exists (
              select 1 from library.local_albums copy_album
              where copy_album.library_id=library.local_albums.library_id
                and copy_album.metadata #>> '{incomplete_copy_of,album_id}'
                    = library.local_albums.id::text
            )
            or library.local_artists.scan_name_problem_candidate is true
            or active_album_rollup.file_problem
             or library.local_albums.id in (
                 select exception_source_tracks.source_album_id
                 from exception_source_tracks
             )
            or least(
              active_album_rollup.min_file_album,
              case
                when active_album_rollup.has_blank_album
                  then lower(btrim(coalesce(library.local_albums.title, '')))
              end
            ) <> greatest(
              active_album_rollup.max_file_album,
              case
                when active_album_rollup.has_blank_album
                  then lower(btrim(coalesce(library.local_albums.title, '')))
              end
            )
            or (
              not coalesce((library.local_albums.metadata ->> 'is_compilation')::boolean, false)
              and least(
                active_album_rollup.min_file_album_artist,
                case
                  when active_album_rollup.has_blank_album_artist
                    then lower(btrim(coalesce(
                      nullif(library.local_albums.metadata ->> 'album_artist', ''),
                      library.local_artists.name,
                      ''
                    )))
                end
              ) <> greatest(
                active_album_rollup.max_file_album_artist,
                case
                  when active_album_rollup.has_blank_album_artist
                    then lower(btrim(coalesce(
                      nullif(library.local_albums.metadata ->> 'album_artist', ''),
                      library.local_artists.name,
                      ''
                    )))
                end
              )
            )
            or (
              not coalesce((library.local_albums.metadata ->> 'is_compilation')::boolean, false)
              and active_album_rollup.track_artist_differs
            )
            or active_album_rollup.min_file_year <> active_album_rollup.max_file_year
            or active_album_rollup.has_blank_year
            or (
              library.local_albums.release_year is not null
              and (
                (
                  active_album_rollup.min_file_year ~ '^[+-]?[0-9]+$'
                  and active_album_rollup.min_file_year::bigint
                    <> library.local_albums.release_year
                )
                or (
                  active_album_rollup.max_file_year ~ '^[+-]?[0-9]+$'
                  and active_album_rollup.max_file_year::bigint
                    <> library.local_albums.release_year
                )
              )
            )
        ),
        active_track_order_rollup as (
          -- Distinct numbers first so both aggregates hash instead of sorting.
          select
            track_numbers.album_id,
            track_numbers.disc_number,
            (
              min(track_numbers.effective_track_number) <> 1
              or count(*) <> max(track_numbers.effective_track_number)
            ) as incomplete_track_order
          from (
            select distinct album_id, disc_number, effective_track_number
            from active_problem_rows
            where effective_track_number is not null
          ) track_numbers
          group by track_numbers.album_id, track_numbers.disc_number
        ),
        -- Albums whose CUE logical tracks read a source that is offline or has problems (Invalid CUE).
        cue_problem_album_ids as (
          select distinct tracks.album_id
          from library.cue_programs programs
          join bootstrap_context on bootstrap_context.library_id = programs.library_id
          join library.cue_track_segments segments on segments.program_id = programs.id
          join library.local_tracks tracks on tracks.id = segments.track_id
          where programs.is_active is true
            and (
              programs.source_status <> 'online'
              or programs.source_problems <> '[]'::jsonb
            )
        ),
        __CANDIDATE_ALBUM_IDS_CTE__
        """
        candidate_ctes = (
            candidate_ctes
            .replace(
                "__ALBUM_MOJIBAKE_CANDIDATE__",
                _mojibake_candidate_fields_sql(album_text_expressions),
            )
        )
        if candidate_ids_page:
            def bounded_candidate_branch(source_sql: str) -> str:
                after_clause = "" if not candidate_ids_after else """
                    where (sort_name, sort_artist) >= (
                      %(after_name)s collate "C", %(after_artist)s collate "C"
                    )
                """
                return f"""(
                  select bounded_candidate.album_id
                  from (
                    select distinct
                      candidate_source.album_id,
                      lower(coalesce(candidate_album.title, '') collate "und-x-icu") collate "C" as sort_name,
                      lower(coalesce(nullif(candidate_album.metadata ->> 'album_artist', ''),
                                     candidate_artist.name, '') collate "und-x-icu") collate "C" as sort_artist,
                      coalesce(candidate_album.release_year::text, '') collate "C" as sort_year,
                      lower(coalesce(candidate_album.album_key, '') collate "und-x-icu") collate "C" as sort_key
                    from ({source_sql}) candidate_source
                    join library.local_albums candidate_album
                      on candidate_album.id = candidate_source.album_id
                    left join library.local_artists candidate_artist
                      on candidate_artist.id = candidate_album.artist_id
                     and candidate_artist.library_id = candidate_album.library_id
                  ) bounded_candidate
                  {after_clause}
                  order by sort_name, sort_artist, sort_year, sort_key
                  limit %(limit)s::integer
                )"""

            bounded_candidate_cte = (
                "candidate_album_ids as (\n"
                + "\nunion\n".join(
                    bounded_candidate_branch(source) for source in candidate_sources
                )
                + "\n        ),"
            )
            candidate_ctes = candidate_ctes.replace(
                "__CANDIDATE_ALBUM_IDS_CTE__",
                bounded_candidate_cte,
            )
        else:
            candidate_ctes = candidate_ctes.replace(
                "__CANDIDATE_ALBUM_IDS_CTE__",
                "candidate_album_ids as (\n"
                + "\nunion\n".join(candidate_sources)
                + "\n        ),",
            )
        # A one-time hashed array probe: the union's row estimate is far too
        # high, and a join plans a repeated nested scan of every candidate.
        selected_album_join = ""
        selected_album_filter = (
            "where library.local_albums.id = any(array(select album_id from candidate_album_ids))"
        )
    if candidate_ids_only:
        candidate_ctes_sql = candidate_ctes.rstrip()
        if candidate_ctes_sql.endswith(","):
            candidate_ctes_sql = candidate_ctes_sql[:-1]
        return f"""
            with bootstrap_context as (
              select library.libraries.id as library_id
              from app.bootstrap_owners
              join library.libraries
                on library.libraries.owner_account_id = app.bootstrap_owners.account_id
               and library.libraries.name = 'Local Library'
               and library.libraries.library_kind = 'local'
              where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
              limit 1
            ),
            {album_flag_ctes}
            {physical_file_ctes}
            {candidate_ctes_sql}
            select candidate_album_ids.album_id
            from candidate_album_ids;
        """
    if candidate_ids_page:
        candidate_ctes_sql = candidate_ctes.rstrip()
        if candidate_ctes_sql.endswith(","):
            candidate_ctes_sql = candidate_ctes_sql[:-1]
        return f"""
            with bootstrap_context as (
              select library.libraries.id as library_id
              from app.bootstrap_owners
              join library.libraries
                on library.libraries.owner_account_id = app.bootstrap_owners.account_id
               and library.libraries.name = 'Local Library'
               and library.libraries.library_kind = 'local'
              where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
              limit 1
            ),
            {album_flag_ctes}
            {physical_file_ctes}
            {candidate_ctes_sql}
            select library.local_albums.id as album_id
            from library.local_albums
            left join library.local_artists
              on library.local_artists.id = library.local_albums.artist_id
            where library.local_albums.id = any(
              array(select album_id from candidate_album_ids)
            )
            order by
              lower(coalesce(library.local_albums.title, '') collate "und-x-icu") collate "C",
              lower(coalesce(nullif(library.local_albums.metadata ->> 'album_artist', ''),
                             library.local_artists.name, '') collate "und-x-icu") collate "C",
              coalesce(library.local_albums.release_year::text, '') collate "C",
              lower(coalesce(library.local_albums.album_key, '') collate "und-x-icu") collate "C"
            limit %(limit)s::integer;
        """
    if selected_album_ids:
        # As the whole-library pass (active_problem_rows): an album lists only with a file under an active root,
        # so a removed root's albums leave the list (FTC-LIBROOTS-026). A missing album's stale files count.
        selected_album_filter = """
          where library.local_albums.id = any(%(album_ids)s::bigint[])
            and exists (
              select 1 from library.local_tracks selected_track
              join library.local_track_files selected_file on selected_file.track_id = selected_track.id
              join library.library_roots selected_root
                on selected_root.id = selected_file.library_root_id and selected_root.is_active is true
              where selected_track.album_id = library.local_albums.id
                and selected_track.library_id = library.local_albums.library_id
            )
        """
    if duplicate_sources_only:
        selected_album_projection = """
            library.local_albums.id,
            library.local_albums.library_id,
            library.local_albums.artist_id,
            library.local_albums.album_key,
            library.local_albums.title,
            library.local_albums.release_year,
            library.local_albums.cover_path,
            library.local_albums.metadata -> 'stray_duplicate_of' as stray_duplicate_of,
            library.local_albums.metadata -> 'incomplete_copy_of' as incomplete_copy_of,
            library.local_albums.metadata ->> 'album_artist' as album_artist
        """
        album_result_projection = "selected_albums.stray_duplicate_of, selected_albums.incomplete_copy_of,"
        file_result_projection = "active_track_files.file_entry,"
        album_artist_result_expression = "selected_albums.album_artist"
    elif candidate_summary:
        selected_album_projection = """
            library.local_albums.id,
            library.local_albums.library_id,
            library.local_albums.artist_id,
            library.local_albums.album_key,
            library.local_albums.title,
            library.local_albums.release_year,
            library.local_albums.cover_path,
            library.local_albums.metadata -> 'stray_duplicate_of' as stray_duplicate_of,
            library.local_albums.metadata -> 'incomplete_copy_of' as incomplete_copy_of,
            library.local_albums.metadata ->> 'album_artist' as album_artist,
            library.local_albums.metadata ->> 'artists' as album_artists,
            coalesce((library.local_albums.metadata ->> 'is_compilation')::boolean, false) as album_is_compilation,
            library.local_albums.metadata ->> 'cover_revision' as album_cover_revision,
            library.local_albums.metadata ->> 'local_cover_width' as album_local_cover_width,
            library.local_albums.metadata ->> 'local_cover_height' as album_local_cover_height,
            library.local_albums.metadata ->> 'remote_cover_url' as album_remote_cover_url,
            library.local_albums.metadata ->> 'remote_cover_thumbnail_url' as album_remote_cover_thumbnail_url,
            library.local_albums.metadata ->> 'remote_cover_source' as album_remote_cover_source,
            library.local_albums.metadata ->> 'remote_cover_source_label' as album_remote_cover_source_label,
            library.local_albums.metadata ->> 'remote_cover_album_url' as album_remote_cover_album_url,
            library.local_albums.metadata ->> 'remote_cover_width' as album_remote_cover_width,
            library.local_albums.metadata ->> 'remote_cover_height' as album_remote_cover_height,
            library.local_albums.metadata ->> 'release_date' as album_release_date,
            library.local_albums.metadata ->> 'edition' as album_edition,
            library.local_albums.metadata ->> 'album_rating' as album_rating,
            library.local_albums.metadata ->> 'root_provenance' as album_root_provenance
        """
        active_track_file_projection = """
            library.local_track_files.track_id,
            library.local_track_files.private_path,
            library.local_track_files.id as file_id,
            library.local_track_files.file_size_bytes as file_size,
            library.local_track_files.library_root_id as file_library_root_id,
            (select root_kind from library.library_roots where id = library.local_track_files.library_root_id) as file_library_root_category,
            library.local_track_files.scan_file_entry_is_object as file_entry_is_object,
            library.local_track_files.scan_file_album as file_album,
            library.local_track_files.scan_file_album_artist as file_album_artist,
            library.local_track_files.scan_file_artist as file_artist,
            library.local_track_files.scan_file_title as file_title,
            library.local_track_files.scan_file_year as file_year,
            library.local_track_files.scan_file_track_number as file_track_number,
            library.local_track_files.scan_file_text_mojibake_candidate as file_text_mojibake_candidate,
            (select text_corrections.text_corrections from library.local_track_file_text_corrections text_corrections
              where text_corrections.track_file_id = library.local_track_files.id) as file_text_corrections,
            -- Only a track without a length or of length 0 can have one, so no other file's stored entry is opened for it.
            case when selected_tracks.duration_seconds is null or selected_tracks.duration_seconds <= 0
              then library.local_track_files.metadata #> '{scan_cache,file_entry,audio_read_problem}'
            end as file_audio_read_problem,
            exception_override.override_payload ->> 'exception_type' as exception_type,
            exception_override.override_payload ->> 'custom_collection_name' as custom_collection_name,
            coalesce(
              exception_override.override_payload ? 'exception_type',
              false
            ) as exception_override_present
        """
        album_result_projection = """
          selected_albums.album_artist,
          selected_albums.stray_duplicate_of,
          selected_albums.incomplete_copy_of,
          selected_albums.album_artists,
          selected_albums.album_is_compilation,
          selected_albums.album_cover_revision,
          selected_albums.album_local_cover_width,
          selected_albums.album_local_cover_height,
          selected_albums.album_remote_cover_url,
          selected_albums.album_remote_cover_thumbnail_url,
          selected_albums.album_remote_cover_source,
          selected_albums.album_remote_cover_source_label,
          selected_albums.album_remote_cover_album_url,
          selected_albums.album_remote_cover_width,
          selected_albums.album_remote_cover_height,
          selected_albums.album_release_date,
          selected_albums.album_edition,
          selected_albums.album_rating,
          selected_albums.album_root_provenance,
          (select min(programs.source_status)
             from library.cue_programs programs
             join library.cue_track_segments segments on segments.program_id = programs.id
             join library.local_tracks tracks on tracks.id = segments.track_id
            where programs.is_active is true
              and tracks.album_id = selected_albums.id
              and tracks.library_id = selected_albums.library_id
              and (
                programs.source_status <> 'online'
                or programs.source_problems <> '[]'::jsonb
              )) as cue_source_status,
        """
        file_result_projection = """
          active_track_files.file_size,
          active_track_files.file_mixed_album_folder,
          active_track_files.file_identity_alias,
          active_track_files.local_album_membership_problem,
          active_track_files.file_entry_is_object,
          active_track_files.file_album,
          active_track_files.file_album_artist,
          active_track_files.file_artist,
          active_track_files.file_title,
          active_track_files.file_year,
          active_track_files.file_track_number,
          active_track_files.file_text_mojibake_candidate,
          active_track_files.file_text_corrections,
          active_track_files.file_audio_read_problem,
          active_track_files.exception_type,
          active_track_files.exception_override_present,
        """
        album_artist_result_expression = "selected_albums.album_artist"
    else:
        selected_album_projection = """
            library.local_albums.id,
            library.local_albums.library_id,
            library.local_albums.artist_id,
            library.local_albums.album_key,
            library.local_albums.title,
            library.local_albums.release_year,
            library.local_albums.cover_path,
            library.local_albums.metadata
        """
        active_track_file_projection = """
            library.local_track_files.track_id,
            library.local_track_files.private_path,
            library.local_track_files.file_volume_id || ':' || library.local_track_files.file_object_id as file_number,
            physical_file_context.file_size,
            physical_file_context.file_mixed_album_folder,
            physical_file_context.file_identity_alias,
            physical_file_context.local_album_membership_problem,
            library.local_track_files.library_root_id as file_library_root_id,
            library.local_track_files.metadata ->> 'library_root_category' as file_library_root_category,
            library.local_track_files.metadata,
            library.local_track_files.scan_file_text_mojibake_candidate as file_text_mojibake_candidate,
            exception_override.override_payload ->> 'exception_type' as exception_type,
            exception_override.override_payload ->> 'custom_collection_name' as custom_collection_name,
            coalesce(
              exception_override.override_payload ? 'exception_type',
              false
            ) as exception_override_present
        """
        album_result_projection = "selected_albums.metadata as album_metadata,"
        file_result_projection = """
          active_track_files.file_size,
          active_track_files.file_mixed_album_folder,
          active_track_files.file_identity_alias,
          active_track_files.local_album_membership_problem,
          active_track_files.file_number,
          active_track_files.metadata #> '{scan_cache,file_entry}' as file_entry,
          active_track_files.file_text_mojibake_candidate,
          active_track_files.exception_type,
          active_track_files.exception_override_present,
        """
        album_artist_result_expression = "selected_albums.metadata ->> 'album_artist'"
    if duplicate_sources_only:
        physical_file_ctes = ""
        selected_active_track_file_rows_sql = """
        selected_active_track_file_rows as materialized (
          select selected_track_file.*
          from selected_tracks
          cross join lateral (
            select files.track_id, files.private_path,
              files.library_root_id as file_library_root_id,
              files.metadata ->> 'library_root_category' as file_library_root_category,
              files.metadata #> '{scan_cache,file_entry}' as file_entry
            from library.local_track_files files
            join library.library_roots roots
              on roots.id = files.library_root_id
             and roots.library_id = selected_tracks.library_id
            where files.track_id = selected_tracks.id
              and roots.is_active is true
              and files.scan_cache_stale is false
              and library.local_path_key(files.private_path) <> ''
              and coalesce((files.metadata #>> '{scan_cache,stale}')::boolean, false) is false
            offset 0
          ) as selected_track_file
        ),
        """
    elif candidate_summary:
        # Join the folder context once; inside the per-track lateral loop the
        # planner rebuilt its hash for every selected file.
        selected_active_track_file_rows_sql = f"""
        selected_track_file_rows as materialized (
          select selected_track_file.*
          from selected_tracks
          cross join lateral (
            select
              {active_track_file_projection}
            from library.local_track_files
            left join lateral (
              select library.exception_overrides.override_payload
              from library.exception_overrides
              where library.exception_overrides.library_id = selected_tracks.library_id
                and (
                  library.exception_overrides.track_key = library.local_track_files.private_path
                  or library.exception_overrides.track_id = selected_tracks.id
                )
              order by
                case
                  when library.exception_overrides.track_key = library.local_track_files.private_path then 0
                  when library.exception_overrides.track_id = selected_tracks.id then 1
                  else 2
                end,
                library.exception_overrides.id
              limit 1
            ) exception_override on true
            where library.local_track_files.track_id = selected_tracks.id
              and library.local_track_files.scan_cache_stale is false
            offset 0
          ) selected_track_file
        ),
        selected_active_track_file_rows as materialized (
          select selected_track_file_rows.*, physical_file_context.file_mixed_album_folder,
            physical_file_context.file_identity_alias,
            physical_file_context.local_album_membership_problem
          from selected_track_file_rows
          join physical_file_context
            on physical_file_context.file_id = selected_track_file_rows.file_id
        ),
        """
    else:
        selected_active_track_file_rows_sql = f"""
        selected_active_track_file_rows as materialized (
          select
            {active_track_file_projection}
          from library.local_track_files
          join physical_file_context
            on physical_file_context.file_id = library.local_track_files.id
          join selected_tracks
            on selected_tracks.id = library.local_track_files.track_id
          left join lateral (
            select library.exception_overrides.override_payload
            from library.exception_overrides
            where library.exception_overrides.library_id = selected_tracks.library_id
              and (
                library.exception_overrides.track_key = library.local_track_files.private_path
                or library.exception_overrides.track_id = selected_tracks.id
              )
            order by
              case
                when library.exception_overrides.track_key = library.local_track_files.private_path then 0
                when library.exception_overrides.track_id = selected_tracks.id then 1
                else 2
              end,
              library.exception_overrides.id
            limit 1
          ) exception_override on true
          where coalesce(
            (library.local_track_files.metadata #>> '{{scan_cache,stale}}')::boolean,
            false
          ) is false
        ),
        """
    complete_container_ctes = ""
    initial_selection_name = "selected_albums"
    if duplicate_candidates or candidate_summary:
        initial_selection_name = "candidate_album_selection"
        seed_container = _physical_album_container_sql("seed_files.private_path")
        companion_container = _physical_album_container_sql("companion_files.private_path")
        if duplicate_sources_only:
            # Keep base-column statistics for the downstream track joins.
            selected_album_rows_sql = f"""
          select {selected_album_projection}
          from library.local_albums
          where library.local_albums.id in (
            select id from candidate_album_selection
            union
            select album_id from companion_album_ids
          )
            """
        else:
            selected_album_rows_sql = f"""
          select * from candidate_album_selection
          union all
          select {selected_album_projection}
          from library.local_albums
          join companion_album_ids on companion_album_ids.album_id = library.local_albums.id
          where not exists (select 1 from candidate_album_selection where candidate_album_selection.id = library.local_albums.id)
            """
        # Keep each path range parameterized. Flattening this lateral subquery
        # makes the planner calculate/sort containers for every library file.
        complete_container_ctes = f"""
        candidate_containers as materialized (
          select distinct {seed_container} as folder
          from candidate_album_selection
          join library.local_tracks seed_tracks on seed_tracks.album_id = candidate_album_selection.id
            and seed_tracks.library_id = candidate_album_selection.library_id
          join library.local_track_files seed_files on seed_files.track_id = seed_tracks.id
          where seed_files.scan_cache_stale is false
        ),
        candidate_prefixes as (
          select folder, folder || '/' as prefix, folder || '0' as upper_bound from candidate_containers
          union
          select folder, replace(folder, '/', chr(92)) || chr(92), replace(folder, '/', chr(92)) || ']'
          from candidate_containers
        ),
        companion_album_ids as materialized (
          select distinct companion_tracks.album_id
          from candidate_prefixes
            join lateral (
              select private_path, track_id
              from library.local_track_files
              where private_path >= candidate_prefixes.prefix
                and private_path < candidate_prefixes.upper_bound
                and scan_cache_stale is false
              offset 0
            ) companion_files on true
          join library.local_tracks companion_tracks on companion_tracks.id = companion_files.track_id
          join bootstrap_context on bootstrap_context.library_id = companion_tracks.library_id
          where {companion_container} = candidate_prefixes.folder
        ),
        selected_albums as (
          {selected_album_rows_sql}
        ),
        """
    duplicate_count_projection = "" if duplicate_sources_only else """
            , count(*) over (
              partition by selected_active_track_file_rows.track_id
            )::integer as duplicate_file_count
    """
    diagnostic_rollups = "" if duplicate_sources_only else """
        , ignored_repair_rollup as (
          select
            library.ignored_repairs.library_id,
            array_agg(library.ignored_repairs.repair_key order by library.ignored_repairs.repair_key) as ignored_repair_keys
          from library.ignored_repairs
          join bootstrap_context
            on bootstrap_context.library_id = library.ignored_repairs.library_id
          group by library.ignored_repairs.library_id
        ),
        separate_release_rollup as (
          select
            library.separate_releases.library_id,
            array_agg(library.separate_releases.release_key order by library.separate_releases.release_key) as separate_release_keys
          from library.separate_releases
          join bootstrap_context
            on bootstrap_context.library_id = library.separate_releases.library_id
          group by library.separate_releases.library_id
        )
    """
    duplicate_candidate_projection = (
        "selected_albums.id in (select album_id from duplicate_album_ids)"
        if candidate_summary
        else "false"
    )
    diagnostic_result_projection = "" if duplicate_sources_only else f"""
          , (selected_albums.id::text || ':search_spotify') in (select task_key from spotify_quota_albums) as spotify_cover_quota_exceeded
          , coalesce(ignored_repair_rollup.ignored_repair_keys, array[]::text[]) as ignored_repair_keys,
          coalesce(separate_release_rollup.separate_release_keys, array[]::text[]) as separate_release_keys,
          {duplicate_candidate_projection} as duplicate_candidate,
          coalesce(active_track_files.duplicate_file_count, 1) as duplicate_file_count
    """
    diagnostic_joins = "" if duplicate_sources_only else """
        left join ignored_repair_rollup
          on ignored_repair_rollup.library_id = selected_albums.library_id
        left join separate_release_rollup
          on separate_release_rollup.library_id = selected_albums.library_id
    """
    # The detail's known artist pages, read with its rows instead of in a statement of their own.
    musicbrainz_artist_cte = (
        f"album_musicbrainz_artist as materialized ("
        f"{_album_musicbrainz_artist_sql('album.id = any(%(album_ids)s::bigint[])')}),"
    ) if musicbrainz_artist else ""
    # Whether the album holds part of an edition other albums hold the rest of (the decision's primary key): only
    # then does the detail read the edition's members. A value, not an exists(): that may be answered by hashing the
    # whole table.
    album_detail_projection = (
        ", to_jsonb(album_musicbrainz_artist) as album_musicbrainz_artist"
        ", coalesce((select part_decision.state = 'release'"
        f" and '{musicbrainz_problem_labels.EDITION_PART_SIGNAL}' = any(part_decision.signals)"
        " from library.local_album_musicbrainz_releases part_decision"
        " where part_decision.library_id = selected_albums.library_id"
        " and part_decision.album_key = selected_albums.album_key), false) as album_edition_part"
        if musicbrainz_artist else ""
    )
    if cover_not_found:
        # The state row's primary key (migration 0700); a value for the same reason.
        album_detail_projection += (
            ", coalesce((select cover_state.state in ('not_found', 'released_without_cover')"
            " from library.album_cover_states cover_state"
            " where cover_state.album_id = selected_albums.id), false) as album_cover_not_found")
    musicbrainz_artist_join = (
        "left join album_musicbrainz_artist on album_musicbrainz_artist.album_id = selected_albums.id"
    ) if musicbrainz_artist else ""
    exception_source_track_union = "" if duplicate_sources_only else """
          union
          select
            exception_source_tracks.id,
            exception_source_tracks.library_id,
            exception_source_tracks.source_album_id as album_id,
            exception_source_tracks.track_key,
            exception_source_tracks.title,
            exception_source_tracks.disc_number,
            exception_source_tracks.track_number,
            exception_source_tracks.duration_seconds
          from exception_source_tracks
          join selected_albums
            on selected_albums.id = exception_source_tracks.source_album_id
           and selected_albums.library_id = exception_source_tracks.library_id
    """
    return f"""
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ),
        {album_flag_ctes}
        {physical_file_ctes if inventory_physical_context else ''}
        {candidate_ctes}
        {initial_selection_name} as (
          select
            {selected_album_projection}
          from library.local_albums
          join bootstrap_context
            on bootstrap_context.library_id = library.local_albums.library_id
          {selected_album_join}
          {selected_album_filter}
        ),
        {complete_container_ctes}
        {physical_file_ctes if not inventory_physical_context else ''}
        {duplicate_album_ids_cte if selected_album_ids else ''}
        {musicbrainz_artist_cte}
        selected_tracks as (
          select
            library.local_tracks.id,
            library.local_tracks.library_id,
            library.local_tracks.album_id,
            library.local_tracks.track_key,
            library.local_tracks.title,
            library.local_tracks.disc_number,
            library.local_tracks.track_number,
            library.local_tracks.duration_seconds
          from library.local_tracks
          join selected_albums
            on selected_albums.id = library.local_tracks.album_id
           and selected_albums.library_id = library.local_tracks.library_id
          -- The CTE row estimate is far too high; an id array keeps the album index.
          where library.local_tracks.album_id = any(array(select id from selected_albums))
          {exception_source_track_union}
        ),
        {selected_active_track_file_rows_sql}
        active_track_files as (
          select
            selected_active_track_file_rows.*
            {duplicate_count_projection}
          from selected_active_track_file_rows
        )
        {diagnostic_rollups}
        select
          selected_albums.id as album_id,
          selected_albums.album_key,
          selected_albums.title as album_title,
          selected_albums.release_year as album_release_year,
          selected_albums.cover_path as album_cover_path,
          {album_result_projection}
          coalesce(
            nullif({album_artist_result_expression}, ''),
            library.local_artists.name
          ) as artist_name,
          selected_tracks.id as track_id,
          selected_tracks.track_key,
          selected_tracks.title as track_title,
          selected_tracks.disc_number,
          selected_tracks.track_number,
          selected_tracks.duration_seconds,
          active_track_files.private_path as file_private_path,
          active_track_files.file_library_root_id,
          active_track_files.file_library_root_category,
          {file_result_projection.rstrip().rstrip(',')}
          {diagnostic_result_projection}
          {album_detail_projection}
        from selected_albums
        left join library.local_artists
          on library.local_artists.id = selected_albums.artist_id
        left join selected_tracks
          on selected_tracks.album_id = selected_albums.id
        left join active_track_files
          on active_track_files.track_id = selected_tracks.id
        {musicbrainz_artist_join}
        {diagnostic_joins};
    """


def _problem_exclusion_candidates_sql(*, path_columns: bool = False) -> str:
    return _problematic_files_sql(targeted_problem_owners=True, path_columns=path_columns)


def _execute_problematic_sql(
    connection: Any,
    database_url: str,
    build_sql: Callable[[bool], str],
    params: Mapping[str, object],
) -> Any:
    """Read the stored path projection (migration 0112) when the schema has it."""
    with _UTILITY_PROJECTION_CACHE_LOCK:
        path_columns = database_url not in _PROBLEMATIC_PATH_COLUMN_FALLBACK_DATABASES
    try:
        return connection.execute(build_sql(path_columns), params)
    except Exception as exc:
        if (
            not path_columns
            or getattr(exc, "sqlstate", None) != "42703"
            or not any(column in str(exc) for column in (
                "scan_path_key_present", "scan_physical_parent", "scan_source_directory",
                "scan_physical_album_container", "scan_file_album_identity",
            ))
        ):
            raise
        connection.rollback()
        with _UTILITY_PROJECTION_CACHE_LOCK:
            _PROBLEMATIC_PATH_COLUMN_FALLBACK_DATABASES.add(database_url)
        return connection.execute(build_sql(False), params)


def _load_cover_change_albums(connection: Any, track_paths: set[str]) -> list[Mapping[str, object]]:
    rows = connection.execute("""
        /* cover_change_albums */
        select distinct albums.id as album_id, albums.album_key,
          albums.cover_path as album_cover_path,
          albums.metadata ->> 'cover_revision' as album_cover_revision
        from app.bootstrap_owners owners
        join library.libraries libraries on libraries.owner_account_id = owners.account_id
          and libraries.name = 'Local Library' and libraries.library_kind = 'local'
        join library.local_albums albums on albums.library_id = libraries.id
        join library.local_tracks tracks on tracks.album_id = albums.id
          and tracks.library_id = albums.library_id
        join library.local_track_files files on files.track_id = tracks.id
        where owners.owner_key = 'local-bootstrap-owner'
          and files.private_path = any(%(track_paths)s::text[])
          and files.scan_cache_stale is false
    """, {"track_paths": sorted(track_paths)}).fetchall()
    return [_row_mapping(row) for row in rows]


def _utility_rules_params(pending: Any = None, failed: Iterable[Mapping[str, object]] = ()) -> dict[str, object]:
    """_utility_rules_sql's parameters: the pending ignored-repair intents, folded, and the failed ones' rules
    (none by default)."""
    from music_app.services.rule_state_postgres import PendingIgnoredRepairs

    pending = pending if pending is not None else PendingIgnoredRepairs()
    added = sorted(pending.added.items())
    failed = list(failed)
    return {
        "keeps_stored": pending.keeps_stored,
        "removed_keys": sorted(pending.removed),
        "added_keys": [key for key, _album_key in added],
        "added_album_keys": [album_key for _key, album_key in added],
        "failed_keys": [str(item["row_key"]) for item in failed],
        "failed_album_keys": [str(item.get("album_key") or "") for item in failed],
    }


def _with_album_artist_rule_aliases(connection: Any, rows: list[object]) -> list[object]:
    """An album-artist Ignore rule is explained by its artist's canonical name: the aliases of only those artists,
    read by key, never the whole relation view (audit 2026-12-09 H17)."""
    artist_rules = {
        index: str(_problematic_file_entry_from_row(row).get("album_artist") or "").strip()
        for index, row in enumerate(rows)
        if isinstance(row, Mapping) and str(row.get("ignored_repair_key") or "").endswith("::album_artist")
    }
    if not artist_rules:
        return rows
    alias_maps = load_keyed_alias_maps(connection)
    include_alias_names(alias_maps, set(artist_rules.values()) - {""})
    alias_to_canonical = alias_maps["alias_to_canonical"]
    return [
        {**row, "alias_to_canonical": {
            name: alias_to_canonical[name] for name in (artist_rules[index],) if name in alias_to_canonical
        }} if index in artist_rules else row
        for index, row in enumerate(rows)
    ]


def _utility_rules_sql() -> str:
    return """
        with bootstrap_context as (
          select library.libraries.id as library_id
          from app.bootstrap_owners
          join library.libraries
            on library.libraries.owner_account_id = app.bootstrap_owners.account_id
           and library.libraries.name = 'Local Library'
           and library.libraries.library_kind = 'local'
          where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
          limit 1
        ),
        -- The stored ignored repairs with the pending intents laid over them (_utility_rules_params).
        ignored_source as (
          select ignored.library_id, ignored.repair_key, ignored.metadata, 'rule'::text as source_kind,
            ignored.id as rule_id
          from library.ignored_repairs ignored
          where %(keeps_stored)s
            and ignored.repair_key <> all(%(removed_keys)s::text[])
            and ignored.repair_key <> all(%(added_keys)s::text[])
          union all
          select
            bootstrap_context.library_id,
            added.repair_key,
            case when added.album_key = '' then '{}'::jsonb
                 else jsonb_build_object('album_key', added.album_key) end,
            'rule'::text,
            null::bigint
          from bootstrap_context
          cross join unnest(%(added_keys)s::text[], %(added_album_keys)s::text[]) as added(repair_key, album_key)
          union all
          -- Changes the library could not apply: named through the same joins as the rules, never listed as rules.
          select
            bootstrap_context.library_id,
            failed.repair_key,
            case when failed.album_key = '' then '{}'::jsonb
                 else jsonb_build_object('album_key', failed.album_key) end,
            'failed'::text,
            null::bigint
          from bootstrap_context
          cross join unnest(%(failed_keys)s::text[], %(failed_album_keys)s::text[]) as failed(repair_key, album_key)
        ),
        version_rows as (
          select
            'version'::text as row_kind,
            null::text as source_kind,
            null::text as rule_label,
            library.ignored_versions.version_key as ignored_version_key,
            null::text as ignored_repair_key,
            library.local_albums.id as album_id,
            library.local_albums.album_key,
            library.local_albums.title as album_title,
            library.local_albums.release_year as album_release_year,
            library.local_albums.cover_path as album_cover_path,
            library.local_albums.metadata as album_metadata,
            coalesce(
              nullif(library.local_albums.metadata ->> 'album_artist', ''),
              library.local_artists.name
            ) as artist_name,
            null::text as file_private_path,
            null::jsonb as file_entry,
            null::jsonb as alias_to_canonical,
            null::bigint as rule_id
          from library.ignored_versions
          join bootstrap_context
            on bootstrap_context.library_id = library.ignored_versions.library_id
          left join library.local_albums
            on library.local_albums.library_id = library.ignored_versions.library_id
           and library.local_albums.album_key = library.ignored_versions.version_key
          left join library.local_artists
            on library.local_artists.id = library.local_albums.artist_id
        ),
        repair_rows as (
          select
            'problem_ignore'::text as row_kind,
            ignored_repairs.source_kind,
            ignored_repairs.metadata ->> 'label' as rule_label,
            null::text as ignored_version_key,
            ignored_repairs.repair_key as ignored_repair_key,
            library.local_albums.id as album_id,
            library.local_albums.album_key,
            library.local_albums.title as album_title,
            library.local_albums.release_year as album_release_year,
            library.local_albums.cover_path as album_cover_path,
            library.local_albums.metadata as album_metadata,
            coalesce(
              nullif(library.local_albums.metadata ->> 'album_artist', ''),
              library.local_artists.name
            ) as artist_name,
            library.local_track_files.private_path as file_private_path,
            library.local_track_files.metadata #> '{scan_cache,file_entry}' as file_entry,
            -- An album-artist rule's aliases are read by key after this query (_load_utility_rules_rows).
            null::jsonb as alias_to_canonical,
            ignored_repairs.rule_id
          from ignored_source ignored_repairs
          join bootstrap_context
            on bootstrap_context.library_id = ignored_repairs.library_id
          left join library.local_track_files
            on ignored_repairs.repair_key !~ '::problem-album::[^:]+$'
           and library.local_track_files.private_path = case
                 when ignored_repairs.repair_key ~ '::problem-file::[^:]+$'
                   then regexp_replace(
                     ignored_repairs.repair_key,
                     '::problem-file::[^:]+$',
                     ''
                   )
                 else regexp_replace(
                   ignored_repairs.repair_key,
                   '::[^:]+$',
                   ''
                 )
               end
           and coalesce((library.local_track_files.metadata #>> '{scan_cache,stale}')::boolean, false) is false
          left join library.local_tracks
            on library.local_tracks.id = library.local_track_files.track_id
           and library.local_tracks.library_id = ignored_repairs.library_id
          left join library.local_albums
            on library.local_albums.library_id = ignored_repairs.library_id
           and (
                (
                  ignored_repairs.repair_key ~ '::problem-album::[^:]+$'
                  and library.local_albums.album_key = nullif(
                    ignored_repairs.metadata ->> 'album_key',
                    ''
                  )
                )
                or (
                  ignored_repairs.repair_key !~ '::problem-album::[^:]+$'
                  and library.local_albums.id = library.local_tracks.album_id
                )
           )
          left join library.local_artists
            on library.local_artists.id = library.local_albums.artist_id
        )
        select * from version_rows
        union all
        select * from repair_rows
        order by row_kind, ignored_version_key nulls last, ignored_repair_key nulls last;
    """
