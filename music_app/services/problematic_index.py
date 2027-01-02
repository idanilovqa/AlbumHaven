"""The persisted Problematic Files index (migration 0188) and duplicate results (0268).

Problematic Files used to find its albums with a whole-library candidate pass
(22-55 s on a 160k-file library after every restart). The index keeps the
listed items with their sort keys and search text, so pages and search are
keyset reads. Album changes are marked by the database journal; the albums a
mark names (and their duplicate peers) are re-evaluated with the same loaders
and builder the list always used, so an indexed item equals a rebuilt one.
The same evaluation stores each album's duplicate result, which gallery and
search cards read instead of computing it (FTC-TAGS-015). Those results have
their own version, backfill and progress, so adding them never rebuilds the
Problematic Files items.

Until an index of the current builder version is ready, callers keep their
previous path and a background backfill fills it.
"""
from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from threading import Lock
from typing import Any, NoReturn

from music_app.services import missing_relationships, musicbrainz_problem_labels
from music_app.services.album_local_membership import physical_album_folder_sql
from music_app.services.artist_family_links import AlbumArtistFamily, family_related_albums_sql, load_library_artist_family
from music_app.services.library_inventory_postgres import read_without_sequential_scans
from music_app.services.runtime_shutdown import create_daemon_executor
from music_app.services.postgres_connections import tcp_keepalives

_LOGGER = logging.getLogger(__name__)

# Bump when an item's content for the same library data changes; a different
# version backfills the index again. 2: the strict multi-album folder rule and proven copies
# (2026-11-24) changed which entries and reasons are listed. 3: album problems list their tracks.
# 4: a loose card no longer names a placeholder artist or album ("Unknown Artist"), and a loose group records
# each track's own reasons for its Loose Tracks "!" (own plus the folder's shared ones).
# 5: copies one folder holds (owner, 2026-12-01: FLAC and MP3 of one track, several MP3s, a CUE image) list
# the album with "Duplicate files".
# 6: an album whose tracks name one other artist lists "Album artist does not match track artist", and one release
# under two album artists, one's album artist the other's track artist, can be a copy (owner, 2026-12-06).
# 7: one release under two album artists the Artist Family relates can be a copy (owner, 2026-12-07).
# 8: the backfill also evaluates an album whose only problem is "Album artist does not match track artist"; its
# candidate query had no arm for it, so such an album was listed only once a change marked it (owner, 2026-12-07).
# 9: a file found under two paths (indexed twice, or another path the scan withheld; design 2026-12-08) lists
# "Same file found under another path".
# 10: a CUE sheet whose audio file has no album in the library is listed as its own entry, "CUE sheet without
# album" (owner, 2026-12-11; journal migration 0376); this backfill lists the sheets stored before it. A loose
# card also names its folder in the path's own letter case, not the folded group key (owner, 2026-12-11).
# 11: a CUE sheet entry stores the sheet's path, whose folder the list shows and opens for path readers only (owner,
# 2026-12-11: "you need to put path to the cue sheet, so user can open it").
# 12: an album's item holds the library owner's MusicBrainz labels, and an album flagged with no other problem is an item of
# its own (migration 0393); a page no longer lays them over its items.
# 13: an incomplete copy of a fuller album (incomplete_copy_of) has no Incomplete track order.
# 14: duplicate copies whose files carry different album ratings list "Different ratings", and one album whose
# tracks sit in folders that are not one album folder lists "Album in multiple folders".
# 15: every item, the MusicBrainz labels of 12 included, is written under the filter reason counts (0368), so an index
# filled at 11 or 14 names each item's reasons in the filter once it is filled again.
# 16: "MBID: No matching edition" is "MBID: Edition missing on MusicBrainz", listed once for either reason or both.
# 17: no "File rating mismatch": the app rating wins over a file's rating tag.
# 18: sibling disc folders are discs, not copies (duplicate results 7): their albums lose "Duplicate files".
# Also 18: an empty or damaged file lists "Broken Files", one label for both.
# 19: an item of an album without a certain match says how it stands with a web page its owner gives ("musicbrainz_link"),
# and there is no "Discogs: Remote info update needed": what Discogs lacks has labels of its own.
# 20: an album no source has a lineup for, each having been asked, lists "MBID: Lineup unknown" (0626).
# 21: 18 and 19 together, for an index that was built with only one of them. 22: 20 and 21 together.
# 23: no "Cover may be wrong": a cover the check is only not sure about lists nothing; "Cover looks wrong" stays.
# 24: an album that lists "Cover looks wrong" names the suggested cover ("cover_suggestion").
BUILDER_VERSION = "24"
# Bump when a stored duplicate result changes for the same library data; a different
# version backfills only library.album_duplicate_results. 2: copies one folder holds (owner, 2026-12-01).
# 3: cross-artist copies of one release (owner, 2026-12-06). 4: copies under related album artists, linked in the
# stored Artist Family. 5: copies at their disc and track number, and incomplete copies linked
# to their fuller album (copy_folder_links); its backfill first classifies every folder and link.
# 6: a copy linked to its album (a stray or incomplete copy) keeps its own duplicate mark; results stored by
# version 5 could lack it. 7: a file in a disc folder ("CD3 - Instrumental Tracks") is at that folder's disc, so a
# disc of other versions of the first disc's songs is no copy of it.
DUPLICATE_RESULTS_VERSION = "7"
# What fills the duplicate results, and the migration that creates them: named by the
# startup refusal.
PREPARE_COMMAND = "python scripts/prepare_duplicate_results.py"
DUPLICATE_RESULTS_MIGRATION = "0268_create_album_duplicate_results.sql"
DUPLICATE_IDENTITY_MIGRATIONS = (
    "0093_add_duplicate_identity_lookup_index.sql and 0118_fold_accents_in_duplicate_identity.sql"
)
# A refused start's exit code; uvicorn's own 3 covers every other failed start.
REFUSED_TO_START_EXIT_CODE = 78
# How long a starting app waits for its database, so a reboot in the wrong order recovers.
DATABASE_WAIT_SECONDS = 120
_DATABASE_RETRY_SECONDS = 5
_CONNECT_TIMEOUT_SECONDS = 15  # as the shared pool's
# More marked albums than this are evaluated in the background, not by a read.
INLINE_ALBUM_LIMIT = 50
# Albums evaluated per transaction by the backfill.
BACKFILL_BATCH = 500
# How a clear takes marks: in key order, never waiting for one a writer holds. A writer marks its albums,
# then 0, so a clear that waited could close the cycle (40P01). A skipped mark stays for a later pass.
_TAKE_FREE_MARKS = "order by album_id for update skip locked"
# How often one pass evaluates again because tag saves committed during it.
OUTRUN_RETRIES = 20
_LOCK_NAMESPACE = 188  # pg advisory lock (namespace, library id)
_STEP_LOCK_NAMESPACE = 268  # held for the deploy step's whole run; the startup gate only looks
# On unless set to 0; the Python test suite turns it off so a background backfill
# never races another test's database reset (index tests turn it back on).
ENABLED_KEY = "ALBUM_HAVEN_PROBLEMATIC_INDEX_ENABLED"
# Worker mode: the pass is this job, and tells web these (``web_announcements``).
MAINTENANCE_JOB_KIND = "problematic.maintenance"
READY_ANNOUNCEMENT = "problematic_index_ready"
PARKED_ANNOUNCEMENT = "problematic_index_parked"
FAILED_ANNOUNCEMENT = "problematic_index_failed"
_INDEX_PHASE = "Problematic Files index"

_EXECUTOR = create_daemon_executor(max_workers=1, thread_name_prefix="albumhaven-problematic-index")
_QUEUED: set[str] = set()
_QUEUED_LOCK = Lock()
# After a failed pass, per database: no new pass before this monotonic time.
_RETRY_NOT_BEFORE: dict[str, float] = {}
RETRY_AFTER_FAILURE_SECONDS = 300
# Per database: the builder version and error of a whole-library backfill that failed. No pass of this process
# runs it again for that version: the explicit retry is the owner's prepare step (PREPARE_COMMAND) or a restart.
# /status shows it. Never a timed rerun of the whole library.
_PARKED_BACKFILLS: dict[str, tuple[str, str]] = {}
# Databases whose first-page detail this process has already built once.
_WARMED: set[str] = set()
# Databases this process has seen with a ready index, and those with a pass running.
_READY: set[str] = set()
_RUNNING: set[str] = set()
_UNAVAILABLE_DATABASES: set[str] = set()
# Albums checked by a running backfill of this process, per database.
_PROGRESS: dict[str, dict[str, int]] = {}
# Databases whose duplicate results this process has seen ready.
_DUPLICATES_READY: set[str] = set()
# Databases whose filter reason counts (0368) this process has seen complete.
_REASON_COUNTS_READY: set[str] = set()
# Library scans running now, by database (the scan worker registers each, see ``library_scan``).
_SCANNING: dict[str, int] = {}

# A CUE sheet whose audio file has no album in the library is listed on its own, never in the library (owner,
# 2026-12-11: "Show them in PF list only (not in the library). With proper type."). Its item names the sheet's
# file and stores its path (``display_path``; the route sends path readers only its folder), and is kept current
# through its source's mark (migration 0376).
CUE_SHEET_WITHOUT_ALBUM = "CUE sheet without album"
CUE_SHEET_ENTITY_KIND = "cue_sheet"
CUE_SHEET_KEY_PREFIX = "cue-sheet::"  # library.problematic_cue_source_key

_LIBRARY_SQL = """
    select libraries.id
    from app.bootstrap_owners owners
    join library.libraries libraries
      on libraries.owner_account_id = owners.account_id
     and libraries.name = 'Local Library'
     and libraries.library_kind = 'local'
    where owners.owner_key = 'local-bootstrap-owner'
    limit 1
"""

# The albums whose items can change with the marked ones: themselves and every
# album sharing a duplicate identity with them now (0093 index) or when they
# were last indexed. Also each scoped album's current identities.
# Lateral subqueries with OFFSET 0 keep every read a lookup per track, identity or album. As
# plain joins the planner hash-joined every active file once an album was a large share of it.
_SCOPE_TEMPLATE = """
    with own as materialized (
      -- The marked albums' files, read once: their identities and their track artists (cross-artist arm).
      select distinct library.duplicate_identity_text(files.scan_file_artist) as track_artist_identity,
             library.duplicate_identity_text(files.scan_file_album_artist) as album_artist_identity,
             library.duplicate_identity_text(files.scan_file_album) as album_identity,
             library.duplicate_identity_year(files.scan_file_year) as album_year
      from library.local_tracks tracks
      cross join lateral (
        select files.scan_file_artist, files.scan_file_album_artist, files.scan_file_album, files.scan_file_year
        from library.local_track_files files
        where files.track_id = tracks.id
          and files.scan_cache_stale is false
          and files.scan_file_entry_is_object is true
        offset 0
      ) files
      where tracks.library_id = %(library_id)s
        and tracks.album_id = any(%(album_ids)s::bigint[])
    ), identities as materialized (
      select album_artist_identity as artist_identity, album_identity, album_year from own
      union
      select split_part(old, chr(31), 1), split_part(old, chr(31), 2),
             nullif(split_part(old, chr(31), 3), '')::integer
      {old_identities}
    ), scoped as (
      select unnest(%(album_ids)s::bigint[]) as id
      union
      select tracks.album_id
      from identities
      cross join lateral (
        select files.track_id
        from library.local_track_files files
        where library.duplicate_identity_text(files.scan_file_album_artist) = identities.artist_identity
          and library.duplicate_identity_text(files.scan_file_album) = identities.album_identity
          and library.duplicate_identity_year(files.scan_file_year) = identities.album_year
          and files.scan_cache_stale is false
          and files.scan_file_entry_is_object is true
        offset 0
      ) files
      cross join lateral (
        select tracks.album_id
        from library.local_tracks tracks
        where tracks.id = files.track_id
          and tracks.library_id = %(library_id)s and tracks.album_id is not null
        offset 0
      ) tracks
      where identities.artist_identity <> '' and identities.album_identity <> ''
      union
      -- A cross-artist copy (the keyed duplicate read's cross_artist_files): the same release whose
      -- album artist is a scoped album's track artist, or whose track artist is its album artist.
      select tracks.album_id
      from own
      cross join lateral (
        select files.track_id
        from library.local_track_files files
        where library.duplicate_identity_text(files.scan_file_album_artist) = own.track_artist_identity
          and library.duplicate_identity_text(files.scan_file_album) = own.album_identity
          and library.duplicate_identity_year(files.scan_file_year) = own.album_year
          and files.scan_cache_stale is false
          and files.scan_file_entry_is_object is true
          and own.track_artist_identity <> own.album_artist_identity
        union all
        select files.track_id
        from library.local_track_files files
        where library.duplicate_identity_text(files.scan_file_artist) = own.album_artist_identity
          and library.duplicate_identity_text(files.scan_file_album) = own.album_identity
          and library.duplicate_identity_year(files.scan_file_year) = own.album_year
          and files.scan_cache_stale is false
          and files.scan_file_entry_is_object is true
          and library.duplicate_identity_text(files.scan_file_album_artist) <> own.album_artist_identity
      ) files
      cross join lateral (
        select tracks.album_id
        from library.local_tracks tracks
        where tracks.id = files.track_id
          and tracks.library_id = %(library_id)s and tracks.album_id is not null
        offset 0
      ) tracks
      where own.track_artist_identity <> '' and own.album_artist_identity <> '' and own.album_identity <> ''
      union
      -- The same release under a related album artist (the keyed duplicate read's family arm).
      select related_albums.id
      from unnest(%(album_ids)s::bigint[]) as wanted(album_id)
      cross join lateral (
        select albums.library_id, albums.artist_id, albums.title, albums.release_year
        from library.local_albums albums
        where albums.id = wanted.album_id and albums.library_id = %(library_id)s
        offset 0
      ) requested""" + family_related_albums_sql("requested") + """
    )
    select scoped.id as album_id, albums.album_key,
      coalesce(array(
        select distinct concat_ws(chr(31),
          library.duplicate_identity_text(files.scan_file_album_artist),
          library.duplicate_identity_text(files.scan_file_album),
          coalesce(library.duplicate_identity_year(files.scan_file_year)::text, ''))
        from library.local_tracks tracks
        cross join lateral (
          select files.scan_file_album_artist, files.scan_file_album, files.scan_file_year
          from library.local_track_files files
          where files.track_id = tracks.id
            and files.scan_cache_stale is false
            and files.scan_file_entry_is_object is true
          offset 0
        ) files
        where tracks.album_id = scoped.id
      ), '{}'::text[]) as identities{labels}
    from scoped
    left join lateral (
      select albums.album_key
      from library.local_albums albums
      where albums.id = scoped.id and albums.library_id = %(library_id)s
      offset 0
    ) albums on true
"""
# The scope of the albums ``%(album_ids)s`` names, with the duplicate identities they had before (a copy they no
# longer match is rewritten too): given as ``%(old_identities)s``, or, for an index batch, read from their stored
# items in the same statement. Only the batch reads the library owner's MusicBrainz labels (0393) with it: a save
# has no use for them and would wait for them.
_SCOPE_SQL = _SCOPE_TEMPLATE.replace("{labels}", "").replace(
    "{old_identities}", "from unnest(%(old_identities)s::text[]) old")
_STORED_SCOPE_SQL = _SCOPE_TEMPLATE.replace("{labels}", """,
      """ + musicbrainz_problem_labels.album_labels_column(library_id="%(library_id)s", album_id="scoped.id") + """
        as musicbrainz_labels""").replace("{old_identities}", """from library.problematic_index_items items
      cross join lateral unnest(items.duplicate_identities) old
      where items.library_id = %(library_id)s and items.album_id = any(%(album_ids)s::bigint[]) and old <> ''""")

_DUPLICATE_RESULT_SQL = """
    insert into library.album_duplicate_results (library_id, album_id, album_key, result, linked_album_ids)
    values (%(library_id)s, %(album_id)s, %(album_key)s, %(result)s::jsonb, %(linked_album_ids)s::bigint[])
    on conflict (library_id, album_id) do update set album_key = excluded.album_key,
      result = excluded.result, linked_album_ids = excluded.linked_album_ids
"""

# The albums whose stored duplicate result can change with the marked ones without sharing
# their file identities: a stray copy's tracks take its owner's identity, and setting or
# clearing that link marks only the stray album. So follow the stored references both
# ways, and the marked albums' current owners.
_LINKED_ALBUMS_SQL = """
    select unnest(%(album_ids)s::bigint[]) as album_id
    union
    select results.album_id
    from library.album_duplicate_results results
    where results.library_id = %(library_id)s and results.linked_album_ids && %(album_ids)s::bigint[]
    union
    select unnest(results.linked_album_ids)
    from library.album_duplicate_results results
    where results.library_id = %(library_id)s and results.album_id = any(%(album_ids)s::bigint[])
    union
    select (albums.metadata #>> '{stray_duplicate_of,album_id}')::bigint
    from library.local_albums albums
    where albums.library_id = %(library_id)s and albums.id = any(%(album_ids)s::bigint[])
      and albums.metadata #>> '{stray_duplicate_of,album_id}' is not null
"""

_UPSERT_SQL = """
    insert into library.problematic_index_items
      (library_id, item_key, album_id, root_id, sort_name, sort_artist, sort_year, sort_key,
       search_text, duplicate_identities, item)
    values (%(library_id)s, %(item_key)s, %(album_id)s, %(root_id)s, %(sort_name)s, %(sort_artist)s,
            %(sort_year)s, %(sort_key)s, %(search_text)s, %(duplicate_identities)s, %(item)s::jsonb)
    on conflict (library_id, item_key) do update set
      album_id = excluded.album_id, root_id = excluded.root_id, sort_name = excluded.sort_name,
      sort_artist = excluded.sort_artist, sort_year = excluded.sort_year,
      sort_key = excluded.sort_key, search_text = excluded.search_text,
      duplicate_identities = excluded.duplicate_identities, item = excluded.item
"""


class PreparationError(RuntimeError):
    """Why the deploy step could not make the index ready; safe to show the operator."""


class NotReadyToServeError(PreparationError):
    """Why the app refuses to start serving."""


def _browse():
    from music_app.services import library_browse_postgres as browse
    return browse


def _value(row: object, key: str) -> Any:
    return _browse()._row_mapping(row).get(key)


def _is_undefined_table(error: BaseException) -> bool:
    return getattr(error, "sqlstate", None) == "42P01"


def search_text(item: Mapping[str, object]) -> str:
    """The text a Problematic Files search matches, lowered (same as the list filter)."""
    return _browse()._problematic_summary_search_text(item)


def _duplicate_result_rows(repository: Any, connection: Any, library_id: int,
                           albums: Mapping[str, int], artist_family: AlbumArtistFamily | None = None,
                           ) -> list[dict[str, object]]:
    """The stored duplicate results of ``albums`` (album key -> album id) that change a card. A whole-library
    pass passes the ``artist_family`` it read once."""
    encode = _browse().encode_duplicate_result
    return [
        {"library_id": library_id, "album_id": albums[key], "album_key": key, "result": encode(result),
         "linked_album_ids": result["_linked_album_ids"]}
        for key, result in repository.compute_duplicate_results_for_album_keys(
            connection, albums, artist_family=artist_family,
        ).items()
    ]


# Whether a folder holds several albums is said of each album in it, so a change of one can change the others' items:
# the albums whose stored item says otherwise than the rows just read.
_NEIGHBOURS_TO_TELL_SQL = """
    select seen.album_id
    from unnest(%(album_ids)s::bigint[], %(mixed)s::boolean[]) seen(album_id, mixed)
    where seen.mixed <> coalesce((
      select bool_or(items.item -> 'problem_reasons' ? %(reason)s) from library.problematic_index_items items
      where items.library_id = %(library_id)s and items.album_id = seen.album_id), false)
    order by 1
"""

# One album of each folder whose loose songs changed, to be evaluated with them: its neighbours follow
# (_neighbours_to_tell). A song without an album tag makes the folder a collection, so there only an album still
# listed as one of several is asked for; every album of such a folder is, so a few are looked at.
_ALBUM_OF_LOOSE_FOLDERS_SQL = f"""
    select distinct chosen.album_id
    from unnest(%(root_ids)s::bigint[], %(folders)s::text[]) marked(root_id, folder)
    cross join lateral (
      select array_agg(distinct songs.album_id) filter (where songs.album_id is not null) as album_ids,
        bool_or(files.untagged) as collection
      from (
        select files.track_id, coalesce(btrim(files.scan_file_album), '') = '' as untagged
        from library.local_track_files files
        where files.library_root_id = marked.root_id
          and {physical_album_folder_sql("files.private_path")} = marked.folder
          and files.scan_cache_stale is false
        offset 0
      ) files
      cross join lateral (
        select tracks.album_id from library.local_tracks tracks where tracks.id = files.track_id offset 0
      ) songs
    ) held
    cross join lateral (
      select wanted.album_id from unnest(held.album_ids[1:10]) wanted(album_id)
      where not held.collection or exists (
        select 1 from library.problematic_index_items items
        where items.library_id = %(library_id)s and items.album_id = wanted.album_id
          and items.item -> 'problem_reasons' ? %(reason)s)
      limit 1
    ) chosen
"""


def _neighbours_to_tell(connection: Any, library_id: int, rows: list[object], scoped_ids: list[int]) -> list[int]:
    """The albums beside the evaluated ones in their folders whose stored item no longer says what ``rows``, which
    hold the files of those too, say of the folder. No statement where no other album is in a folder."""
    browse = _browse()
    scoped = set(scoped_ids)
    mixed: dict[int, bool] = {}
    for row in rows:
        if (album_id := _value(row, "album_id")) is None or int(album_id) in scoped:
            continue
        file = browse._row_mapping(row)
        mixed[int(album_id)] = mixed.get(int(album_id), False) or (
            file.get("file_mixed_album_folder") is True
            and file.get("local_album_membership_problem") != browse._OUTSIDE_COPY_REASON)
    return _album_ids_by_key(connection, _NEIGHBOURS_TO_TELL_SQL, {
        "library_id": library_id, "album_ids": list(mixed), "mixed": list(mixed.values()),
        "reason": browse._MIXED_REASON}) if mixed else []


def _album_ids_by_key(connection: Any, sql: str, params: Mapping[str, object]) -> list[int]:
    """Read through the indexes also right after a bulk change, when the tables have no statistics yet."""
    return [int(_value(row, "album_id")) for row in read_without_sequential_scans(
        connection, lambda: connection.execute(sql, params).fetchall())]


def _index_rows(repository: Any, connection: Any, library_id: int, album_ids: list[int],
                include_loose: bool, *, duplicates: bool = True,
                loose_folders: list[tuple[int, str]] | None = None, tell_neighbours: bool = False,
                ) -> tuple[list[dict[str, object]], list[dict[str, object]], list[int]]:
    """Fresh items and duplicate results of ``album_ids`` (plus duplicate peers), never of another album that
    shares a folder with them (its labels and copies are not read here, so its row stays as it is), and the
    loose-track items of ``loose_folders`` (root id, folder), or of every loose group with
    ``include_loose``. Loose groups are read under every root: a read applies root activity.
    With ``tell_neighbours`` an album whose folder now holds several albums, or no longer does, is evaluated too.

    Returns the item rows, the duplicate result rows (none without ``duplicates``) and
    every album id whose old rows they replace. A pair a save formed or broke is in scope
    through either identity or through the stored references, so both albums' results are
    rewritten together.

    Every read takes ``connection``: without it a reader would lease the pool or open a connection per batch.
    """
    if connection is None:
        raise TypeError("An index batch reads on its caller's connection; none was given.")
    browse = _browse()
    if duplicates and album_ids:
        album_ids = sorted({int(_value(row, "album_id")) for row in connection.execute(
            _LINKED_ALBUMS_SQL, {"library_id": library_id, "album_ids": album_ids},
        ).fetchall()})
    scope = connection.execute(
        _STORED_SCOPE_SQL,
        {"library_id": library_id, "album_ids": album_ids, **musicbrainz_problem_labels.LABEL_PARAMETERS},
    ).fetchall() if album_ids else []
    scoped_ids = sorted({int(_value(row, "album_id")) for row in scope})
    identities_by_album = {int(_value(row, "album_id")): list(_value(row, "identities") or []) for row in scope}
    album_keys = [str(key) for row in scope if (key := _value(row, "album_key"))]
    # A marked album's cached "no duplicate" may predate the change that marked it (an Artist Family link leaves
    # the inventory fingerprint as it was), so the items below re-check these albums.
    browse.forget_duplicate_absence(repository, album_keys)
    existing_ids = [album_id for row in scope if _value(row, "album_key") and (album_id := int(_value(row, "album_id")))]
    duplicate_rows = _duplicate_result_rows(repository, connection, library_id, {
        str(_value(row, "album_key")): int(_value(row, "album_id")) for row in scope if _value(row, "album_key")
    }) if duplicates else []
    rows = [
        # An album emptied by a move or rename keeps its row without tracks; the list
        # never shows it (only missing albums are listed without files, from their own rows).
        row for row in (
            repository._load_problematic_file_rows(connection=connection, album_ids=existing_ids)
            if existing_ids else []
        )
        if _value(row, "track_id") is not None
    ]
    if tell_neighbours and (neighbours := _neighbours_to_tell(connection, library_id, rows, scoped_ids)):
        return _index_rows(repository, connection, library_id, sorted({*album_ids, *neighbours}), include_loose,
                           duplicates=duplicates, loose_folders=loose_folders)
    if include_loose:
        loose_folders = [(int(_value(row, "root_id")), str(_value(row, "folder"))) for row in connection.execute(
            "select root_id, folder from library.problematic_loose_groups where library_id = %s", (library_id,),
        ).fetchall()]
    loose_rows = repository._load_problematic_loose_file_rows(
        connection=connection, limit=None, membership_folders=set(loose_folders), all_roots=True,
    ) if loose_folders else []
    rows = [*rows, *loose_rows]
    root_by_loose_key = {
        str(_value(row, "album_key")): _value(row, "file_library_root_id") for row in loose_rows
    }
    missing_rows = (
        repository._load_missing_album_rows(connection=connection, album_keys=album_keys)
        if album_keys else []
    )
    if not rows and not missing_rows and not existing_ids:
        return [], duplicate_rows, scoped_ids
    payload = repository._build_problematic_files_payload_from_rows(
        connection=connection,
        rows=rows,
        missing_rows=missing_rows,
        include_initial_detail=False,
        cache_albums=True,
        album_ids=scoped_ids,
    )
    album_id_by_key: dict[str, int] = {}
    album_id_by_path: dict[str, int] = {}
    for row in [*rows, *missing_rows]:
        if (album_id := _value(row, "album_id")) is None or int(album_id) not in identities_by_album:
            continue
        if key := _value(row, "album_key"):
            album_id_by_key[str(key)] = int(album_id)
        if path := _value(row, "file_private_path"):
            album_id_by_path[str(path)] = int(album_id)
    albums = payload.get(browse._PROBLEMATIC_PAGE_ALBUMS_KEY) or {}
    entries: list[tuple[int | None, dict[str, object]]] = []
    for item in payload.get("items") or []:
        key = str(item.get("key") or "")
        album = albums.get(key) or {}
        album_id = None
        if not browse._is_problematic_loose_tracks_key(key):
            album_id = next((
                album_id_by_key.get(candidate) or album_id_by_path.get(candidate)
                for candidate in (str(album.get("_persisted_album_key") or ""), key, *map(str, item.get("track_paths") or []))
                if album_id_by_key.get(candidate) or album_id_by_path.get(candidate)
            ), None)
            if album_id is None:
                # Without its album an item could never be replaced again.
                raise RuntimeError(f"Problematic Files index found no album for {key!r}.")
        elif album:
            # A loose group's "!" on Loose Tracks names that track's own problems, as Album Details does.
            item = {**item, "track_problem_reasons": {
                str(row["path"]): list(row.get("reasons") or [])
                for row in browse._problematic_track_problem_rows(album, include_repair_metadata=False)
                if row.get("path") and row.get("reasons")
            }}
        entries.append((album_id, item))
    # The library owner's MusicBrainz labels, read for the evaluated albums in one statement (0393).
    labels = musicbrainz_problem_labels.labels_by_album(browse._row_mapping(row) for row in scope if _value(row, "album_key"))
    index_rows = []
    for album_id, item in musicbrainz_problem_labels.labelled_items(entries, labels):
        key = str(item.get("key") or "")
        sort_name, sort_artist, sort_year, sort_key = browse._problematic_summary_sort_key(item)
        index_rows.append({
            "library_id": library_id,
            "item_key": key,
            "album_id": album_id,
            "root_id": root_by_loose_key.get(key) if album_id is None else None,
            "sort_name": sort_name,
            "sort_artist": sort_artist,
            "sort_year": sort_year,
            "sort_key": sort_key,
            "search_text": search_text(item),
            "duplicate_identities": identities_by_album.get(album_id, []) if album_id is not None else [],
            "item": json.dumps(item, default=str),
        })
    return index_rows, duplicate_rows, scoped_ids


def _write(connection: Any, library_id: int, index_rows: list[dict[str, object]],
           duplicate_rows: list[dict[str, object]], replaced_album_ids: list[int], *,
           replace_loose: bool, item_keys: list[str] = ()) -> None:
    """``item_keys`` names the loose groups and CUE sheets re-evaluated: their items are replaced by key, and
    one no longer listed loses its item. ``replace_loose`` replaces every loose group's item."""
    # Every evaluation moves the index's revision (``revision``): an open list reads again only then.
    connection.execute(
        "update library.problematic_index_state set updated_at = now() where library_id = %s", (library_id,),
    )
    connection.execute(
        """delete from library.problematic_index_items
           where library_id = %(library_id)s
             and (album_id = any(%(album_ids)s::bigint[])
                  or (%(loose)s and album_id is null and starts_with(item_key, %(loose_prefix)s))
                  or item_key = any(%(item_keys)s::text[]))""",
        {"library_id": library_id, "album_ids": replaced_album_ids, "loose": replace_loose,
         "loose_prefix": _browse()._PROBLEMATIC_LOOSE_TRACKS_KEY_PREFIX, "item_keys": list(item_keys)},
    )
    if index_rows:
        connection.cursor().executemany(_UPSERT_SQL, index_rows)
    # Last, and in album order, as a tag save writes them: the two cannot deadlock, and a
    # save waits at most for this pass's commit. Where a save committed first, this
    # repeatable-read pass fails here (40001) and evaluates again.
    connection.execute(
        """select album_id from library.album_duplicate_results
           where library_id = %(library_id)s and album_id = any(%(album_ids)s::bigint[])
           order by album_id for update""",
        {"library_id": library_id, "album_ids": replaced_album_ids},
    ).fetchall()
    connection.execute(
        """delete from library.album_duplicate_results
           where library_id = %(library_id)s and album_id = any(%(album_ids)s::bigint[])""",
        {"library_id": library_id, "album_ids": replaced_album_ids},
    )
    if duplicate_rows:
        connection.cursor().executemany(
            _DUPLICATE_RESULT_SQL, sorted(duplicate_rows, key=lambda row: int(row["album_id"])),
        )


def _library_id(connection: Any) -> int | None:
    row = connection.execute(_LIBRARY_SQL).fetchone()
    return int(_value(row, "id")) if row is not None else None


def _state(connection: Any, library_id: int) -> str | None:
    row = connection.execute(
        "select builder_version, status from library.problematic_index_state where library_id = %s",
        (library_id,),
    ).fetchone()
    return _current_status(row)


def _current_status(row: Any) -> str | None:
    if row is None or _value(row, "builder_version") != BUILDER_VERSION:
        return None
    return str(_value(row, "status"))


def _library_and_state(connection: Any) -> tuple[int | None, str | None]:
    """The library and its index's state in one read, for the check every page makes."""
    row = connection.execute(f"""
        select found.id, state.builder_version, state.status from ({_LIBRARY_SQL}) found
        left join library.problematic_index_state state on state.library_id = found.id""").fetchone()
    return (None, None) if row is None else (int(_value(row, "id")), _current_status(row))


def _worker_connection(repository: Any) -> Any:
    """The maintenance worker's own connection: it keeps a session lock for a whole pass,
    which a pool lease must not (AGENTS.md)."""
    import psycopg
    from psycopg.rows import dict_row

    return psycopg.connect(
        repository._database_url, row_factory=dict_row, autocommit=True, **tcp_keepalives(repository._database_url),
    )


@contextmanager
def _evaluation_lock(repository: Any, *, deploy_step: bool = False) -> Iterator[tuple[Any, int | None, bool]]:
    """(connection, library id, whether this pass holds the evaluation lock), on the worker's own
    connection; the lock is released on every path."""
    with _worker_connection(repository) as connection:
        library_id = _library_id(connection)
        locked = library_id is not None and bool(_value(connection.execute(
            "select pg_try_advisory_lock(%s, %s::integer) as locked", (_LOCK_NAMESPACE, library_id),
        ).fetchone(), "locked"))
        if locked and deploy_step:
            # Maintenance holds the lock above too; this one says a deploy step runs, so an app
            # restarted meanwhile waits outside. Closing the connection releases it.
            connection.execute("select pg_advisory_lock(%s, %s::integer)", (_STEP_LOCK_NAMESPACE, library_id))
        try:
            yield connection, library_id, locked
        finally:
            if locked:
                connection.execute("select pg_advisory_unlock(%s, %s::integer)", (_LOCK_NAMESPACE, library_id))


def _locked_for_transaction(connection: Any, library_id: int) -> bool:
    row = connection.execute(
        "select pg_try_advisory_xact_lock(%s, %s::integer) as locked", (_LOCK_NAMESPACE, library_id),
    ).fetchone()
    return bool(_value(row, "locked"))


def _enabled(config: Mapping[str, object]) -> bool:
    enabled = str(config.get(ENABLED_KEY, os.environ.get(ENABLED_KEY, "1")))
    return enabled.strip().casefold() not in {"0", "false", "no"}


def duplicate_results_kept_current(config: Mapping[str, object]) -> bool:
    """Whether a pass of this app brings changed albums' stored duplicate results up to date: a reader may wait for it."""
    database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
    with _QUEUED_LOCK:
        parked = _PARKED_BACKFILLS.get(database_url)
    return _enabled(config) and not config.get("SHARED_LIBRARY_BROWSE_ONLY") \
        and database_url not in _UNAVAILABLE_DATABASES and (parked is None or parked[0] != BUILDER_VERSION)


def _available(repository: Any) -> bool:
    return (
        _enabled(repository._config)
        and repository._use_shared_connection_pool
        and repository._database_url not in _UNAVAILABLE_DATABASES
    )


def refresh(repository: Any, *, inline_limit: int = INLINE_ALBUM_LIMIT) -> bool:
    """Bring the index up to date when that is cheap; whether it may be read now.

    A missing or outdated index queues the backfill, and many marked albums
    queue a background pass; either way the caller keeps its previous path
    only while no ready index exists. A request never waits for a running pass.
    """
    if not _available(repository):
        return False
    ready = False
    try:
        # The checks run on a pooled connection (a new one costs ~250 ms); only evaluating
        # marked albums needs a connection of its own.
        with repository._browse_connection_context() as connection:
            library_id, status = _library_and_state(connection)
            ready = status == "ready"
            marks = connection.execute(
                """select album_id, marked_xid::text as marked_xid from library.problematic_index_dirty_albums
                   where library_id = %s limit %s""",
                (library_id, inline_limit + 1),
            ).fetchall() if ready else []
            groups = connection.execute(
                _MARKED_GROUPS_SQL, {"library_id": library_id, "after": "", "limit": inline_limit + 1},
            ).fetchall() if ready else []
        if library_id is None:
            return False
        if not ready:
            queue_maintenance(repository)
            return False
        _READY.add(repository._database_url)
        if not marks and not groups:
            return True
        if len(marks) + len(groups) > inline_limit:
            queue_maintenance(repository)
            return True
        # Each drain on a lease of its own. A lease is not autocommit, and a drain's last statement runs after
        # its transaction block, so a second drain on the same lease ran inside that implicit transaction and
        # its SET TRANSACTION ISOLATION LEVEL failed (ActiveSqlTransaction): the list stayed "indexing" after
        # any change that marks albums and loose groups together. Leaving a lease commits it.
        if marks:
            with repository._connect_to_database() as connection:
                _drain(repository, connection, library_id, marks, try_lock=True)
        if groups:
            with repository._connect_to_database() as connection:
                _drain_groups(repository, connection, library_id, groups, try_lock=True)
        return True
    except Exception as error:
        if _is_undefined_table(error):
            _UNAVAILABLE_DATABASES.add(repository._database_url)
            return False
        if getattr(error, "sqlstate", None) == "40001":  # serialization_failure
            return True  # another evaluator wrote these albums while this one took the lock
        if ready:
            # The inline evaluation failed, not the index: it stays readable and the pass takes the marks.
            _LOGGER.warning("Problematic Files inline evaluation failed; the background pass evaluates the marks.",
                            exc_info=True)
            queue_maintenance(repository)
            return True
        _LOGGER.warning("Problematic Files index refresh failed.", exc_info=True)
        return False


def _drain(repository: Any, connection: Any, library_id: int, marks: list[object], *,
           try_lock: bool = False) -> int:
    """Evaluate ``marks`` and clear exactly those marks (a later mark survives); how many it cleared.

    With ``try_lock`` (a request on a pool lease) only if no other evaluator holds them:
    that lock ends with the transaction and is never waited for.
    """
    album_ids = sorted({int(_value(row, "album_id")) for row in marks} - {0})
    include_loose = any(int(_value(row, "album_id")) == 0 for row in marks)
    with connection.transaction():
        connection.execute("set transaction isolation level repeatable read")
        if try_lock and not _locked_for_transaction(connection, library_id):
            return 0
        connection.execute("set local work_mem = '16MB'")
        connection.execute("set local jit = off")
        index_rows, duplicate_rows, replaced = _index_rows(
            repository, connection, library_id, album_ids, include_loose, tell_neighbours=True)
        _write(connection, library_id, index_rows, duplicate_rows, sorted({*replaced, *album_ids}),
               replace_loose=include_loose)
    return connection.execute(
        f"""with free as (
             select dirty.album_id from library.problematic_index_dirty_albums dirty
             join unnest(%(album_ids)s::bigint[], %(xids)s::text[]) claimed(album_id, marked_xid)
               on dirty.album_id = claimed.album_id and dirty.marked_xid = claimed.marked_xid::xid8
             where dirty.library_id = %(library_id)s
             {_TAKE_FREE_MARKS})
           delete from library.problematic_index_dirty_albums dirty using free
           where dirty.library_id = %(library_id)s and dirty.album_id = free.album_id""",
        {
            "library_id": library_id,
            "album_ids": [int(_value(row, "album_id")) for row in marks],
            "xids": [str(_value(row, "marked_xid")) for row in marks],
        },
    ).rowcount


# The marked items that are not albums, in key order: loose groups (0294; a folder) and CUE sources (0376; a
# source identity), each a lookup by key. 0635 marks a membership MusicBrainz lacks among the CUE sources, with a
# source kind of its own.
_MARKED_GROUPS_SQL = """
    select item_key, root_id, folder, source_kind, source_identity, marked_xid from (
      (select item_key, root_id, folder, null::text as source_kind, null::text as source_identity,
              marked_xid::text as marked_xid
       from library.problematic_loose_groups
       where library_id = %(library_id)s and marked_xid is not null and item_key > %(after)s
       order by item_key limit %(limit)s)
      union all
      (select item_key, root_id, null, source_kind, source_identity, marked_xid::text
       from library.problematic_dirty_cue_sources
       where library_id = %(library_id)s and item_key > %(after)s
       order by item_key limit %(limit)s)
    ) marked order by item_key limit %(limit)s
"""


# Whether each CUE source is listed now: its active program, else its latest revision, decides (one lookup per
# source through 0181's revision index). A source is listed while no revision of it is active, and the latest
# one has the problem and its sheet was not found missing.
_LISTED_CUE_SOURCES_SQL = """
    select sources.item_key, sources.root_id, sources.source_kind, sources.source_identity, latest.source_bytes,
           roots.root_path
    from unnest(%(keys)s::text[], %(roots)s::bigint[], %(kinds)s::text[], %(identities)s::text[])
      as sources(item_key, root_id, source_kind, source_identity)
    join library.library_roots roots on roots.id = sources.root_id
    cross join lateral (
      select program.is_active, program.problems, program.source_status, program.source_bytes
      from library.cue_programs program
      where program.library_id = %(library_id)s and program.library_root_id = sources.root_id
        and program.source_kind = sources.source_kind and program.source_identity = sources.source_identity
      order by program.is_active desc, program.updated_at desc, program.id desc
      limit 1
    ) latest
    where latest.is_active is false and latest.source_status <> 'offline' and latest.problems ? %(problem)s
"""

# The backfill's sources: every one with a revision that has the problem (a whole-library pass reads them once).
_PROBLEM_CUE_SOURCES_SQL = """
    select distinct library.problematic_cue_source_key(library_root_id, source_kind, source_identity) as item_key,
           library_root_id as root_id, source_kind, source_identity
    from library.cue_programs
    where library_id = %(library_id)s and problems ? %(problem)s
"""


def _cue_sheet_item(key: str, source_kind: str, source_identity: str, source_bytes: bytes | None,
                    problem: str, root_path: str) -> dict[str, object]:
    """A CUE sheet's Problematic Files entry: its file name, with the sheet's own performer, title and track
    count when it names them, and its path (the audio file's for an embedded sheet). The route sends path readers
    only its folder, never the path itself (``display_path``, cover_reference_boundary.GATED_FIELDS)."""
    from pathlib import Path, PurePosixPath

    from music_app.services.cue_program import decode_cue_text, parse_cue_program

    relative = source_identity.partition("#embedded-cue")[0]
    name = PurePosixPath(relative).name or "CUE sheet"
    program = parse_cue_program(decode_cue_text(bytes(source_bytes or b"")), source_name=name)
    return {
        "key": key,
        "entity_kind": CUE_SHEET_ENTITY_KIND,
        "name": name,
        "album_artist": program.performer or "",
        "cue_title": program.album_title or "",
        "cue_source_kind": source_kind,
        "track_count": sum(1 for track in program.tracks if track.mode == "AUDIO"),
        "display_path": str(Path(root_path) / relative),
        "track_paths": [],
        "problem_reasons": [CUE_SHEET_WITHOUT_ALBUM],
        "problem_message": problem,
        # A summary like every other; the client shows the entry itself, since there is no album detail to load.
        "detail_loaded": False,
    }


def _cue_sheet_rows(connection: Any, library_id: int, sources: list[object] | None = None) -> list[dict[str, object]]:
    """The index rows of the ``sources`` (item key, root id, source kind and identity) listed now; without
    ``sources``, of every source with a revision that has the problem (the backfill)."""
    from music_app.services.scan_cache_persistence import CUE_AUDIO_WITHOUT_ALBUM

    if sources is None:
        sources = connection.execute(
            _PROBLEM_CUE_SOURCES_SQL, {"library_id": library_id, "problem": CUE_AUDIO_WITHOUT_ALBUM},
        ).fetchall()
    if not sources:
        return []
    listed = connection.execute(_LISTED_CUE_SOURCES_SQL, {
        "library_id": library_id, "problem": CUE_AUDIO_WITHOUT_ALBUM,
        "keys": [str(_value(row, "item_key")) for row in sources],
        "roots": [int(_value(row, "root_id")) for row in sources],
        "kinds": [str(_value(row, "source_kind")) for row in sources],
        "identities": [str(_value(row, "source_identity")) for row in sources],
    }).fetchall()
    return [_entry_row(library_id, _cue_sheet_item(
        str(_value(row, "item_key")), str(_value(row, "source_kind")), str(_value(row, "source_identity")),
        _value(row, "source_bytes"), CUE_AUDIO_WITHOUT_ALBUM, str(_value(row, "root_path")),
    ), root_id=int(_value(row, "root_id"))) for row in listed]


def _entry_row(library_id: int, item: dict[str, object], *, root_id: int | None) -> dict[str, object]:
    """The index row of an entry that is no album."""
    sort_name, sort_artist, sort_year, sort_key = _browse()._problematic_summary_sort_key(item)
    return {
        "library_id": library_id, "item_key": item["key"], "album_id": None, "root_id": root_id,
        "sort_name": sort_name, "sort_artist": sort_artist, "sort_year": sort_year, "sort_key": sort_key,
        "search_text": search_text(item), "duplicate_identities": [], "item": json.dumps(item),
    }


def _relationship_rows(connection: Any, library_id: int, marks: list[object] | None = None) -> list[dict[str, object]]:
    """The index rows of the memberships MusicBrainz lacks: of the marked ones (0635), or of all (the backfill)."""
    identities = None if marks is None else [str(_value(row, "source_identity")) for row in marks]
    return [_entry_row(library_id, item, root_id=None)
            for item in missing_relationships.relationship_items(connection, library_id, identities)]


def _drain_groups(repository: Any, connection: Any, library_id: int, groups: list[object], *,
                  try_lock: bool = False) -> int:
    """Evaluate the marked loose groups and CUE sources ``groups`` and clear exactly their marks, never waiting
    for one a writer holds; how many it cleared. A group whose last loose file went loses its item and keeps its
    row; a CUE source no longer listed loses its item. Loose songs also decide whether a folder holds several albums:
    an album of each folder is evaluated with them."""
    loose = [row for row in groups if _value(row, "source_identity") is None]
    cue = [row for row in groups if _value(row, "source_identity") is not None]
    folders = [(int(_value(row, "root_id")), str(_value(row, "folder"))) for row in loose]
    keys = [str(_value(row, "item_key")) for row in groups]
    with connection.transaction():
        connection.execute("set transaction isolation level repeatable read")
        if try_lock and not _locked_for_transaction(connection, library_id):
            return 0
        connection.execute("set local work_mem = '16MB'")
        connection.execute("set local jit = off")
        album_ids = _album_ids_by_key(connection, _ALBUM_OF_LOOSE_FOLDERS_SQL, {
            "library_id": library_id, "root_ids": [root_id for root_id, _folder in folders],
            "folders": [folder for _root_id, folder in folders], "reason": _browse()._MIXED_REASON,
        }) if loose else []
        index_rows, duplicate_rows, replaced = _index_rows(
            repository, connection, library_id, album_ids, False, duplicates=bool(album_ids), loose_folders=folders,
            tell_neighbours=True,
        ) if loose else ([], [], [])
        pairs = [row for row in cue if _value(row, "source_kind") == missing_relationships.SOURCE_KIND]
        sheets = [row for row in cue if _value(row, "source_kind") != missing_relationships.SOURCE_KIND]
        index_rows = [*index_rows, *_cue_sheet_rows(connection, library_id, sheets),
                      *_relationship_rows(connection, library_id, pairs)]
        _write(connection, library_id, index_rows, duplicate_rows, replaced, replace_loose=False, item_keys=keys)
    cleared = connection.execute(
        """with free as (
             select marked.item_key from library.problematic_loose_groups marked
             join unnest(%(keys)s::text[], %(xids)s::text[]) claimed(item_key, marked_xid)
               on marked.item_key = claimed.item_key and marked.marked_xid = claimed.marked_xid::xid8
             where marked.library_id = %(library_id)s
             order by marked.item_key for update skip locked)
           update library.problematic_loose_groups marked set marked_xid = null from free
           where marked.library_id = %(library_id)s and marked.item_key = free.item_key""",
        {"library_id": library_id, "keys": [str(_value(row, "item_key")) for row in loose],
         "xids": [str(_value(row, "marked_xid")) for row in loose]},
    ).rowcount if loose else 0
    return cleared + (connection.execute(
        """with free as (
             select marked.item_key from library.problematic_dirty_cue_sources marked
             join unnest(%(keys)s::text[], %(xids)s::text[]) claimed(item_key, marked_xid)
               on marked.item_key = claimed.item_key and marked.marked_xid = claimed.marked_xid::xid8
             where marked.library_id = %(library_id)s
             order by marked.item_key for update skip locked)
           delete from library.problematic_dirty_cue_sources marked using free
           where marked.library_id = %(library_id)s and marked.item_key = free.item_key""",
        {"library_id": library_id, "keys": [str(_value(row, "item_key")) for row in cue],
         "xids": [str(_value(row, "marked_xid")) for row in cue]},
    ).rowcount if cue else 0)


def _backfill(repository: Any, connection: Any, library_id: int,
              report: Callable[[str, int, int], None] | None = None) -> None:
    """Fill the index from the whole library, then clear the marks it covered."""
    connection.execute(
        """insert into library.problematic_index_state (library_id, builder_version, status)
           values (%s, %s, 'building')
           on conflict (library_id) do update set builder_version = excluded.builder_version,
             status = 'building', updated_at = now()""",
        (library_id, BUILDER_VERSION),
    )
    with connection.transaction():
        connection.execute("set transaction isolation level repeatable read")
        connection.execute("set local work_mem = '16MB'")
        connection.execute("set local jit = off")
        snapshot = str(_value(connection.execute("select pg_current_snapshot()::text as snapshot").fetchone(), "snapshot"))
        candidate_ids = sorted(repository._problematic_candidate_album_ids(connection))
        missing_ids = sorted({
            int(album_id) for row in repository._load_missing_album_rows(connection=connection)
            if (album_id := _value(row, "album_id")) is not None
        })
        # Albums listed by a MusicBrainz label alone (0393).
        labelled_ids = [int(_value(row, "album_id")) for row in connection.execute(
            musicbrainz_problem_labels.LABELLED_ALBUM_IDS_SQL, {"library_id": library_id}).fetchall()]
        album_ids = sorted({*candidate_ids, *missing_ids, *labelled_ids})
        _PROGRESS[repository._database_url] = {"done": 0, "total": len(album_ids)}
        index_rows: list[dict[str, object]] = []
        for start in range(0, max(len(album_ids), 1), BACKFILL_BATCH):
            # This pass rebuilds items only; the duplicate results have their own version.
            rows, _duplicate_rows, _replaced = _index_rows(
                repository, connection, library_id, album_ids[start:start + BACKFILL_BATCH],
                include_loose=start == 0, duplicates=False,
            )
            index_rows.extend(rows)
            done = min(start + BACKFILL_BATCH, len(album_ids))
            _PROGRESS[repository._database_url] = {"done": done, "total": len(album_ids)}
            if report:
                report(_INDEX_PHASE, done, len(album_ids))
        index_rows.extend(_cue_sheet_rows(connection, library_id))
        index_rows.extend(_relationship_rows(connection, library_id))
        connection.execute("delete from library.problematic_index_items where library_id = %s", (library_id,))
        connection.cursor().executemany(_UPSERT_SQL, list({row["item_key"]: row for row in index_rows}.values()))
        connection.execute(
            """update library.problematic_index_state set status = 'ready', updated_at = now()
               where library_id = %s and builder_version = %s""",
            (library_id, BUILDER_VERSION),
        )
    # A mark also says a stored duplicate result may be out of date. Ready results stay
    # readable through this pass and keep their marks for the evaluation that follows it;
    # otherwise their own backfill follows and covers what this pass saw.
    connection.execute(
        """with free as (
             select item_key from library.problematic_loose_groups
             where library_id = %(library_id)s and marked_xid is not null
               and pg_visible_in_snapshot(marked_xid, %(snapshot)s::pg_snapshot)
             order by item_key for update skip locked)
           update library.problematic_loose_groups marked set marked_xid = null from free
           where marked.library_id = %(library_id)s and marked.item_key = free.item_key""",
        {"library_id": library_id, "snapshot": snapshot},
    )
    connection.execute(
        """with free as (
             select item_key from library.problematic_dirty_cue_sources
             where library_id = %(library_id)s and pg_visible_in_snapshot(marked_xid, %(snapshot)s::pg_snapshot)
             order by item_key for update skip locked)
           delete from library.problematic_dirty_cue_sources marked using free
           where marked.library_id = %(library_id)s and marked.item_key = free.item_key""",
        {"library_id": library_id, "snapshot": snapshot},
    )
    if _duplicate_results_state(connection, library_id) != "ready":
        connection.execute(
            f"""with free as (
                 select album_id from library.problematic_index_dirty_albums
                 where library_id = %(library_id)s and pg_visible_in_snapshot(marked_xid, %(snapshot)s::pg_snapshot)
                 {_TAKE_FREE_MARKS})
               delete from library.problematic_index_dirty_albums dirty using free
               where dirty.library_id = %(library_id)s and dirty.album_id = free.album_id""",
            {"library_id": library_id, "snapshot": snapshot},
        )


def _duplicate_results_state(connection: Any, library_id: int) -> str | None:
    row = connection.execute(
        "select version, status from library.album_duplicate_results_state where library_id = %s",
        (library_id,),
    ).fetchone()
    if row is None or _value(row, "version") != DUPLICATE_RESULTS_VERSION:
        return None
    return str(_value(row, "status"))


def _backfill_duplicate_results(repository: Any, connection: Any, library_id: int,
                                report: Callable[[str, int, int], None] | None = None) -> None:
    """Store every album's duplicate result (one-time pass, with its own progress).

    The journal marks stay: the Problematic Files items still need them, and draining
    them afterwards rewrites the results of albums changed during this pass.
    """
    started = time.monotonic()
    connection.execute(
        """insert into library.album_duplicate_results_state (library_id, version, status)
           values (%s, %s, 'building')
           on conflict (library_id) do update set version = excluded.version,
             status = 'building', updated_at = now()""",
        (library_id, DUPLICATE_RESULTS_VERSION),
    )
    # The copy links the results read, once per version (the state row is the marker), each batch committed
    # with its progress; a save meanwhile relinks its own albums through the relation pass.
    from music_app.services.copy_folder_links import refresh_all_copy_folders_and_links

    refresh_all_copy_folders_and_links(connection, library_id, report)
    connection.commit()
    with connection.transaction():
        connection.execute("set transaction isolation level repeatable read")
        connection.execute("set local work_mem = '16MB'")
        connection.execute("set local jit = off")
        album_rows = connection.execute(
            "select id, album_key, artist_id from library.local_albums where library_id = %s", (library_id,),
        ).fetchall()
        albums = {str(_value(row, "album_key")): int(_value(row, "id")) for row in album_rows}
        # The Artist Family once per pass (owner, 2026-12-07: related album artists' copies), never per batch.
        artist_family = load_library_artist_family(connection, library_id, {
            int(_value(row, "id")): int(artist_id) for row in album_rows if (artist_id := _value(row, "artist_id"))
        })
        album_keys = sorted(albums)
        rows: list[dict[str, object]] = []
        for start in range(0, len(album_keys), BACKFILL_BATCH):
            batch = album_keys[start:start + BACKFILL_BATCH]
            rows.extend(_duplicate_result_rows(
                repository, connection, library_id, {key: albums[key] for key in batch}, artist_family,
            ))
            if report:
                report("Duplicate results", start + len(batch), len(album_keys))
        # An album whose stored result this version changes is marked, by key, for its Problematic Files item:
        # the item reads its duplicates when it is evaluated, never from this table afterwards.
        previous = {int(_value(row, "album_id")): _value(row, "result") for row in connection.execute(
            "select album_id, result from library.album_duplicate_results where library_id = %s", (library_id,),
        ).fetchall()}
        current = {int(row["album_id"]): json.loads(str(row["result"])) for row in rows}
        changed = sorted(album_id for album_id in previous.keys() | current.keys()
                         if previous.get(album_id) != current.get(album_id))
        connection.execute("delete from library.album_duplicate_results where library_id = %s", (library_id,))
        if rows:
            connection.cursor().executemany(_DUPLICATE_RESULT_SQL, rows)
        if changed:
            connection.cursor().executemany("select library.mark_problematic_album_dirty(%s, %s)",
                                            [(library_id, album_id) for album_id in changed])
        connection.execute(
            """update library.album_duplicate_results_state set status = 'ready', updated_at = now()
               where library_id = %s and version = %s""",
            (library_id, DUPLICATE_RESULTS_VERSION),
        )
    _LOGGER.info("Duplicate results backfill completed %s", json.dumps({
        "albums": len(album_keys), "stored_results": len(rows), "changed_results": len(changed),
        "elapsed_ms": round((time.monotonic() - started) * 1000, 1),
    }))


# Once per library: an album whose stored duplicate result has copies but whose item lacks "Duplicate files" (as a
# duplicate-results version before the backfill marked changed albums left it) is marked for evaluation. Keyed
# batches over the stored results by album id; the row is the cursor, progress and completion marker.
_DUPLICATE_ITEM_REPAIR_START_SQL = """
    insert into library.problematic_duplicate_item_repair (library_id, total, started_at)
    select %(library_id)s, count(*), now() from library.album_duplicate_results results
    where results.library_id = %(library_id)s and (results.result ->> 'has_duplicate_files')::boolean
    on conflict (library_id) do nothing
"""
_DUPLICATE_ITEM_REPAIR_BATCH_SQL = """
    with batch as (
      select results.album_id from library.album_duplicate_results results
      where results.library_id = %(library_id)s and results.album_id > %(after)s
        and (results.result ->> 'has_duplicate_files')::boolean
      order by results.album_id limit %(limit)s
    ), missing as (
      select batch.album_id from batch
      where not exists (
        select 1 from library.problematic_index_items items
        where items.library_id = %(library_id)s and items.album_id = batch.album_id
          and coalesce(items.item -> 'problem_reasons', '[]'::jsonb) ? 'Duplicate files')
    ), marked as (
      select library.mark_problematic_album_dirty(%(library_id)s, missing.album_id) from missing
    )
    update library.problematic_duplicate_item_repair repair
    set checked = repair.checked + (select count(*) from batch),
        marked = repair.marked + (select count(*) from marked),
        after_album_id = coalesce((select max(album_id) from batch), repair.after_album_id),
        completed_at = case when (select count(*) from batch) < %(limit)s then now() end
    where repair.library_id = %(library_id)s
    returning repair.checked, repair.total, repair.after_album_id, repair.completed_at is not null as completed
"""


def _repair_duplicate_items(connection: Any, library_id: int,
                            report: Callable[[str, int, int], None] | None = None) -> None:
    """The one-time repair above, each batch committed on its own (the maintenance connection autocommits), so an
    interrupted pass resumes at its cursor. A completed row skips it in one keyed read."""
    row = connection.execute(
        "select completed_at, after_album_id from library.problematic_duplicate_item_repair where library_id = %s",
        (library_id,),
    ).fetchone()
    if row is None:
        connection.execute(_DUPLICATE_ITEM_REPAIR_START_SQL, {"library_id": library_id})
    elif _value(row, "completed_at") is not None:
        return
    after = int(_value(row, "after_album_id") or 0) if row is not None else 0
    while True:
        progress = connection.execute(_DUPLICATE_ITEM_REPAIR_BATCH_SQL, {
            "library_id": library_id, "after": after, "limit": BACKFILL_BATCH,
        }).fetchone()
        if report:
            report("Duplicate items", int(_value(progress, "checked")), int(_value(progress, "total")))
        if _value(progress, "completed"):
            return
        after = int(_value(progress, "after_album_id"))


def _reason_counts_ready(connection: Any, library_id: int) -> bool:
    return connection.execute(
        "select 1 from library.problematic_index_reason_counts_state where library_id = %s", (library_id,),
    ).fetchone() is not None


# One batch of items, counted into 0368's per-root reason counts; the batch's last key and size.
_COUNT_REASONS_SQL = """
    with batch as materialized (
      select items.item_key, items.root_id, items.item from library.problematic_index_items items
      where items.library_id = %(library_id)s and items.item_key > %(after)s
      order by items.item_key limit %(limit)s
    ), counted as (
      insert into library.problematic_index_reason_counts (library_id, root_key, filter_reason, item_count)
      select %(library_id)s, coalesce(batch.root_id, 0), reasons.filter_reason, count(*)
      from batch
      cross join lateral library.problematic_item_filter_reasons(batch.item) reasons(filter_reason)
      group by 2, 3
      order by 2, 3
      on conflict (library_id, root_key, filter_reason)
        do update set item_count = library.problematic_index_reason_counts.item_count + excluded.item_count
    )
    select max(item_key) as last_key, count(*) as items from batch
"""


def _backfill_reason_counts(repository: Any, connection: Any, library_id: int,
                            report: Callable[[str, int, int], None] | None = None) -> None:
    """Count the filter reasons of the items indexed before 0368 (one-time pass, with progress). The caller holds
    the evaluation lock, which every item writer takes, so no item changes until the marker commits with the
    counts; from then on 0368's trigger keeps them current per item."""
    with connection.transaction():
        connection.execute("set transaction isolation level repeatable read")
        connection.execute("delete from library.problematic_index_reason_counts where library_id = %s", (library_id,))
        total = int(_value(connection.execute(
            "select count(*) as items from library.problematic_index_items where library_id = %s", (library_id,),
        ).fetchone(), "items"))
        after, done = "", 0
        _PROGRESS[repository._database_url] = {"done": 0, "total": total}
        while True:
            batch = connection.execute(
                _COUNT_REASONS_SQL, {"library_id": library_id, "after": after, "limit": BACKFILL_BATCH},
            ).fetchone()
            if not int(_value(batch, "items")):
                break
            after, done = str(_value(batch, "last_key")), done + int(_value(batch, "items"))
            _PROGRESS[repository._database_url] = {"done": done, "total": total}
            if report:
                report("Problematic Files filter reasons", done, total)
        connection.execute(
            """insert into library.problematic_index_reason_counts_state (library_id) values (%s)
               on conflict (library_id) do nothing""",
            (library_id,),
        )
    _LOGGER.info("Problematic Files filter reasons counted %s", json.dumps({"items": done}))


class _BackfillFailed(RuntimeError):
    """A whole-library backfill failed (not a transient conflict): it parks instead of backing off."""


def _raise_backfill_failure(error: Exception) -> NoReturn:
    """A conflict with a concurrent writer (serialization failure, deadlock) or a vanished table stays a
    transient failure; anything else fails the backfill itself, which parks. Its message names the failure
    only: a driver's message can quote the connection string or a library path, and /status shows it."""
    sqlstate = getattr(error, "sqlstate", None)
    if sqlstate in {"40001", "40P01"} or _is_undefined_table(error):
        raise error
    raise _BackfillFailed(type(error).__name__ + (f" (SQLSTATE {sqlstate})" if sqlstate else "")) from error


def _bring_up_to_date(repository: Any, connection: Any, library_id: int, *, rebuild_duplicates: bool = False,
                      report: Callable[[str, int, int], None] | None = None, walks: int = 1) -> tuple[int, int]:
    """Backfill what is not ready, then evaluate every marked album; (marks left, marks no writer holds).

    The caller holds the lock. A held mark stays for a later pass instead of being waited for. With writers
    live (background maintenance) one walk: a mark set meanwhile is the next pass's. The deploy step, with
    writers stopped, walks again while a free mark is left, up to ``walks``."""
    if rebuild_duplicates:
        # Before anything slow: an app restarted during a rebuild must not find "ready".
        connection.execute(
            """update library.album_duplicate_results_state set status = 'building', updated_at = now()
               where library_id = %s""",
            (library_id,),
        )
    if _state(connection, library_id) != "ready":
        try:
            _backfill(repository, connection, library_id, report)
        except Exception as error:
            _raise_backfill_failure(error)
        finally:
            _PROGRESS.pop(repository._database_url, None)
    _READY.add(repository._database_url)
    if _duplicate_results_state(connection, library_id) != "ready":
        try:
            _backfill_duplicate_results(repository, connection, library_id, report)
        except Exception as error:
            _raise_backfill_failure(error)
    _DUPLICATES_READY.add(repository._database_url)
    _repair_duplicate_items(connection, library_id, report)
    if not _reason_counts_ready(connection, library_id):
        try:
            _backfill_reason_counts(repository, connection, library_id, report)
        except Exception as error:
            _raise_backfill_failure(error)
        finally:
            _PROGRESS.pop(repository._database_url, None)
    _REASON_COUNTS_READY.add(repository._database_url)
    evaluated = outrun = 0
    started, cpu_started = time.perf_counter(), time.thread_time()
    # Walks by key, each mark tried once per walk. A drain's own writes set no mark; a writer's mark set
    # during a walk is free to take afterwards, so another walk evaluates it; a mark a writer still holds is
    # not, so it never makes the pass wait or spin.
    free = 0
    for _walk in range(max(1, walks)):
        after = -1  # from the lowest mark (0, the loose files, while it is still stored)
        while marks := connection.execute(
            """select album_id, marked_xid::text as marked_xid from library.problematic_index_dirty_albums
               where library_id = %s and album_id > %s order by album_id limit %s""",
            (library_id, after, BACKFILL_BATCH),
        ).fetchall():
            try:
                _drain(repository, connection, library_id, marks)
            except Exception as error:
                # serialization_failure: a save wrote these rows after this pass's snapshot.
                if getattr(error, "sqlstate", None) != "40001" or outrun >= OUTRUN_RETRIES:
                    raise
                outrun += 1
                continue
            after = int(_value(marks[-1], "album_id"))
            evaluated += len(marks)
            if report:
                report("Changed albums", evaluated, evaluated)
        after_key = ""
        while groups := connection.execute(
            _MARKED_GROUPS_SQL, {"library_id": library_id, "after": after_key, "limit": BACKFILL_BATCH},
        ).fetchall():
            try:
                _drain_groups(repository, connection, library_id, groups)
            except Exception as error:
                if getattr(error, "sqlstate", None) != "40001" or outrun >= OUTRUN_RETRIES:
                    raise
                outrun += 1
                continue
            after_key = str(_value(groups[-1], "item_key"))
            evaluated += len(groups)
            if report:
                report("Changed albums", evaluated, evaluated)
        free = _free_marks(connection, library_id)
        if not free:
            break
    left = int(_value(connection.execute(
        """select (select count(*) from library.problematic_index_dirty_albums where library_id = %(library_id)s)
             + (select count(*) from library.problematic_loose_groups
                where library_id = %(library_id)s and marked_xid is not null)
             + (select count(*) from library.problematic_dirty_cue_sources where library_id = %(library_id)s)
             as marks""",
        {"library_id": library_id},
    ).fetchone(), "marks"))
    if evaluated:
        # Its own CPU time bounds how long the pass can have kept other threads from the interpreter
        # (FTC-TAGS-026P: a save stood still for 670 ms, and nothing said whether a pass ran beside it).
        _LOGGER.info("Problematic Files changes evaluated %s", json.dumps({
            "changes": evaluated, "waiting": left, "elapsed_ms": round((time.perf_counter() - started) * 1000),
            "cpu_ms": round((time.thread_time() - cpu_started) * 1000),
        }))
    return left, free


def _free_marks(connection: Any, library_id: int) -> int:
    """Marks no writer holds now: the lock test ends with its statement, so it never waits or keeps a lock."""
    return int(_value(connection.execute(
        f"""select (select count(*) from (
                     select album_id from library.problematic_index_dirty_albums
                     where library_id = %(library_id)s {_TAKE_FREE_MARKS}) free_albums)
             + (select count(*) from (
                     select item_key from library.problematic_loose_groups
                     where library_id = %(library_id)s and marked_xid is not null
                     order by item_key for update skip locked) free_groups)
             + (select count(*) from (
                     select item_key from library.problematic_dirty_cue_sources
                     where library_id = %(library_id)s
                     order by item_key for update skip locked) free_cue_sources) as marks""",
        {"library_id": library_id},
    ).fetchone(), "marks"))


def prepare_for_serving(repository: Any, *, rebuild_duplicates: bool = False,
                        report: Callable[[str, int, int], None] | None = None) -> None:
    """The deploy step (scripts/prepare_duplicate_results.py): what maintenance does, in the
    foreground, raising instead of retrying later. A ready backfill is not redone."""
    with _evaluation_lock(repository, deploy_step=True) as (connection, library_id, locked):
        if library_id is None:
            raise PreparationError("No Local Library exists in this database.")
        if not locked:
            raise PreparationError("Another process is evaluating the index: stop every writer first.")
        try:
            held, _free = _bring_up_to_date(repository, connection, library_id, rebuild_duplicates=rebuild_duplicates,
                                            report=report, walks=OUTRUN_RETRIES + 1)
        except _BackfillFailed as failure:
            raise failure.__cause__  # the step reports the original failure; parking is maintenance's
    if held:
        raise PreparationError(
            f"{held} changed album(s) were held or marked again by a writer during this pass: stop every writer first.")


def serving_readiness(repository: Any) -> dict[str, object]:
    """Read-only, for the deploy check: both states and the albums still to evaluate."""
    with _worker_connection(repository) as connection:
        library_id = _library_id(connection)
        if library_id is None:
            raise PreparationError("No Local Library exists in this database.")
        marks = connection.execute(
            """select (select count(*) from library.problematic_index_dirty_albums where library_id = %(library_id)s)
                 as albums,
               (select count(*) from library.problematic_loose_groups
                where library_id = %(library_id)s and marked_xid is not null) as groups,
               (select count(*) from library.problematic_dirty_cue_sources
                where library_id = %(library_id)s) as cue_sheets""",
            {"library_id": library_id},
        ).fetchone()
        return {
            "problematic_index": _state(connection, library_id),
            "duplicate_results": _duplicate_results_state(connection, library_id),
            "changed_albums_waiting": int(_value(marks, "albums")),
            "changed_loose_groups_waiting": int(_value(marks, "groups")),
            "changed_cue_sheets_waiting": int(_value(marks, "cue_sheets")),
        }


def _serving_state(database_url: str, connect_timeout: int) -> tuple[bool, bool, bool, bool]:
    """Read-only: whether 0268 exists, its results are ready, the library has albums, and
    the deploy step is running.

    Plain selects, so it neither waits for the fill's locks nor takes one the fill needs.
    """
    import psycopg
    from psycopg.rows import dict_row

    with psycopg.connect(
        database_url, row_factory=dict_row, autocommit=True, connect_timeout=connect_timeout,
        **tcp_keepalives(database_url),
    ) as connection:
        connection.execute("set default_transaction_read_only = on")
        connection.execute("set lock_timeout = '5s'")
        tables = connection.execute(
            """select to_regclass('library.album_duplicate_results') is not null
                  and to_regclass('library.album_duplicate_results_state') is not null as present,
                  to_regprocedure('library.duplicate_identity_text(text)') is not null
                  and to_regprocedure('library.duplicate_identity_year(text)') is not null as identity_helpers""",
        ).fetchone()
        if not _value(tables, "identity_helpers"):
            # Duplicate candidates come only from the keyed identity read (no whole-library fallback).
            raise NotReadyToServeError(
                "Album Haven will not start: this database lacks the duplicate identity helpers of migrations "
                f"{DUPLICATE_IDENTITY_MIGRATIONS}. Apply them, then start Album Haven."
            )
        if not _value(tables, "present"):
            return False, False, False, False
        library_id = _library_id(connection)
        if library_id is None:
            return True, False, False, False
        ready = _duplicate_results_state(connection, library_id) == "ready"
        albums = connection.execute(
            "select exists(select 1 from library.local_albums where library_id = %s) as present", (library_id,),
        ).fetchone()
        step = connection.execute(
            """select exists(
                 select 1 from pg_locks
                 where locktype = 'advisory' and granted and objsubid = 2
                   and database = (select oid from pg_database where datname = current_database())
                   and classid = %s::oid and objid = %s::oid) as running""",
            (_STEP_LOCK_NAMESPACE, library_id),
        ).fetchone()
        return True, ready, bool(_value(albums, "present")), bool(_value(step, "running"))


def _database_name(database_url: str) -> str:
    """The database for a log line: never its user or password."""
    import psycopg
    from psycopg.conninfo import conninfo_to_dict

    try:
        parts = conninfo_to_dict(database_url)
    except psycopg.Error:
        return "the configured database"
    host, port = parts.get("host", "localhost"), parts.get("port", 5432)
    return f"database {parts.get('dbname', '(default)')} on {host}:{port}"


def _wait_for_serving_state(database_url: str) -> tuple[bool, bool, bool, bool]:
    """The state, once the database answers; refuses after ``DATABASE_WAIT_SECONDS``."""
    import psycopg

    deadline = time.monotonic() + DATABASE_WAIT_SECONDS
    while True:
        timeout = min(_CONNECT_TIMEOUT_SECONDS, max(2, int(deadline - time.monotonic())))
        try:
            return _serving_state(database_url, timeout)
        except psycopg.OperationalError as error:
            # A driver's message can quote the connection string: name the failure only.
            failure = error.sqlstate or type(error).__name__
            left = deadline - time.monotonic()
            if left <= 0:
                raise NotReadyToServeError(
                    f"Album Haven will not start: {_database_name(database_url)} did not answer within "
                    f"{DATABASE_WAIT_SECONDS} s ({failure}). Start that database, then Album Haven."
                ) from None
            _LOGGER.warning(
                "Waiting for %s before starting (%s); refusing in %d s.",
                _database_name(database_url), failure, left,
            )
            time.sleep(min(_DATABASE_RETRY_SECONDS, left))
        except psycopg.Error as error:
            raise NotReadyToServeError(
                f"Album Haven will not start: {_database_name(database_url)} could not be checked "
                f"({error.sqlstate or type(error).__name__})."
            ) from None


def refuse_to_serve_until_ready(config: Mapping[str, object]) -> None:
    """The startup gate (owner, 2026-11-22), for every mode that serves gallery or search
    cards: a library with albums is served only from ready duplicate results that cards
    read, since its duplicated cards would otherwise show wrong counts. It only reads; the
    deploy step fills. An unreachable database is waited for, never assumed ready.

    An empty library has nothing to fill, so it serves and maintenance marks it ready.
    """
    database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
    if not database_url:
        return
    migrated, ready, has_albums, step_running = _wait_for_serving_state(database_url)
    if not migrated:
        raise NotReadyToServeError(
            f"Album Haven will not start: this database lacks migration {DUPLICATE_RESULTS_MIGRATION}. "
            f"Apply it, then run: {PREPARE_COMMAND}"
        )
    if step_running:
        raise NotReadyToServeError(
            f"Album Haven will not start: {PREPARE_COMMAND} is running. Start once it exits 0."
        )
    if not has_albums:
        return
    if not _enabled(config):
        raise NotReadyToServeError(
            f"Album Haven will not start: {ENABLED_KEY} switches off the duplicate results this "
            "library's cards need. Remove that setting."
        )
    if not ready:
        raise NotReadyToServeError(
            "Album Haven will not start: this library's duplicate results are not ready. "
            f"With every writer stopped, run: {PREPARE_COMMAND}"
        )


def _maintain(repository: Any, *, job: Any = None) -> None:
    """Backfill when no ready index exists, then evaluate every marked album.

    As a worker job (``job``, worker mode) the pass reports its backfill progress on the job row and tells web
    what web's own copy needs: that the index is ready (and the first item, for web's warm-up), that a backfill
    parked, or that the pass failed (web then queues nothing until the back-off ends). The worker keeps the park
    and the back-off too, so a restart of the worker is the retry."""
    database_url = repository._database_url
    if job is not None:
        parked = parked_backfill(repository)
        if parked is not None:
            _announce(repository, PARKED_ANNOUNCEMENT, **parked)  # a restarted web asks again; it is told again
            return
        with _QUEUED_LOCK:
            wait = _RETRY_NOT_BEFORE.get(database_url, 0) - time.monotonic()
        if wait > 0:
            _announce(repository, FAILED_ANNOUNCEMENT, retry_after_seconds=wait)
            return
    with _QUEUED_LOCK:
        # A request arriving from now on queues another pass for marks made meanwhile.
        _QUEUED.discard(database_url)
        _RUNNING.add(database_url)
    free = 0
    report = None if job is None else (
        lambda phase, done, total: job.progress(done=done, total=total) if phase == _INDEX_PHASE else None)
    try:
        with _evaluation_lock(repository) as (connection, library_id, locked):
            if not locked:
                return
            _held, free = _bring_up_to_date(repository, connection, library_id, report=report)
            first = connection.execute(
                """select item_key from library.problematic_index_items where library_id = %s
                   order by sort_name, sort_artist, sort_year, sort_key limit 1""",
                (library_id,),
            ).fetchone()
        first_key = None if first is None else str(_value(first, "item_key"))
        if job is not None:
            _announce(repository, READY_ANNOUNCEMENT, first_item_key=first_key)
        else:
            _warm(repository, first_key)
    except _BackfillFailed as failure:
        _LOGGER.error("Problematic Files index backfill failed; parked for builder version %s until an explicit "
                      "retry (no pass reruns it on its own).", BUILDER_VERSION, exc_info=True)
        with _QUEUED_LOCK:
            _PARKED_BACKFILLS[database_url] = (BUILDER_VERSION, str(failure))
        if job is not None:
            _announce(repository, PARKED_ANNOUNCEMENT, builder_version=BUILDER_VERSION, error=str(failure))
    except Exception:
        _LOGGER.warning("Problematic Files index maintenance failed; retrying in %d s.", RETRY_AFTER_FAILURE_SECONDS,
                        exc_info=True)
        with _QUEUED_LOCK:
            _RETRY_NOT_BEFORE[database_url] = time.monotonic() + RETRY_AFTER_FAILURE_SECONDS
        if job is not None:
            _announce(repository, FAILED_ANNOUNCEMENT, retry_after_seconds=RETRY_AFTER_FAILURE_SECONDS)
    finally:
        with _QUEUED_LOCK:
            _RUNNING.discard(repository._database_url)
    # A writer's mark set during this pass that no writer holds: the next pass evaluates it.
    if free:
        queue_maintenance(repository)


def _warm(repository: Any, first_key: str | None) -> None:
    """The first page opens on this album's detail: building it once per process warms the
    connection pool and alias maps a restarted server would otherwise pay on first open."""
    if first_key is not None and repository._database_url not in _WARMED:
        _WARMED.add(repository._database_url)
        repository.build_problematic_file_detail_payload(first_key)


def _announce(repository: Any, kind: str, **fields: object) -> None:
    from music_app.services.postgres_connections import leased_connection
    from music_app.worker import DATABASE_WORKLOAD, announce_to_web

    with leased_connection(repository._database_url, workload=DATABASE_WORKLOAD) as connection:
        announce_to_web(connection, kind, **fields)  # leaving the lease commits: web hears it then


def run_maintenance_job(context: Any) -> None:
    """The worker's pass (worker mode): `_maintain` on the worker's own repository."""
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    _maintain(PostgresLibraryBrowseRepository(dict(context.config)), job=context)


def web_announcements(config: Mapping[str, object]) -> dict[str, Callable[[Mapping[str, object]], None]]:
    """What web does when the worker's pass tells it something (worker mode), keyed by announcement."""
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    repository = PostgresLibraryBrowseRepository(dict(config))
    database_url = repository._database_url

    def ready(message: Mapping[str, object]) -> None:
        # The worker announces this only after its pass filled the index, the duplicate results and the reason counts.
        with _QUEUED_LOCK:
            _READY.add(database_url)
            _DUPLICATES_READY.add(database_url)
            _REASON_COUNTS_READY.add(database_url)
            _PARKED_BACKFILLS.pop(database_url, None)
        key = message.get("first_item_key")
        if key and database_url not in _WARMED:
            _EXECUTOR.submit(_warm, repository, str(key))  # never on the listener's thread

    def parked(message: Mapping[str, object]) -> None:
        with _QUEUED_LOCK:
            _PARKED_BACKFILLS[database_url] = (str(message.get("builder_version")), str(message.get("error")))

    def failed(message: Mapping[str, object]) -> None:
        with _QUEUED_LOCK:
            _RETRY_NOT_BEFORE[database_url] = time.monotonic() + float(message.get("retry_after_seconds") or 0)

    return {READY_ANNOUNCEMENT: ready, PARKED_ANNOUNCEMENT: parked, FAILED_ANNOUNCEMENT: failed}


@contextmanager
def library_scan(repository: Any) -> Iterator[None]:
    """A library scan's run. It marks albums as it publishes, faster than reads could evaluate
    them, so meanwhile card reads leave marks to the background pass; when it ends, however it
    ends, that pass evaluates them."""
    database_url = repository._database_url
    with _QUEUED_LOCK:
        _SCANNING[database_url] = _SCANNING.get(database_url, 0) + 1
    try:
        yield
    finally:
        with _QUEUED_LOCK:
            remaining = _SCANNING.pop(database_url, 1) - 1
            if remaining:
                _SCANNING[database_url] = remaining
        queue_maintenance(repository)


def library_scan_running(database_url: str) -> bool:
    with _QUEUED_LOCK:
        return database_url in _SCANNING


def scan_running_anywhere(repository: Any) -> bool:
    """``library_scan_running``, also for a scan the background worker runs (worker mode): its job row."""
    if library_scan_running(repository._database_url):
        return True
    if not _in_worker(repository):
        return False
    from music_app.services.library_scan_job import SCAN_JOB_KIND

    return (_live_job(repository, SCAN_JOB_KIND) or {}).get("state") == "running"


# Whether a change waits for the index: at most one row of each kind of mark. Loose groups keep their row once
# evaluated, so theirs follows 0294's partial index in order: a plain exists read every group while the planner's
# statistics still counted them as marked.
_WAITING_MARKS_OF = """exists (select 1 from library.problematic_index_dirty_albums where library_id = ({library}))
        or (select item_key from library.problematic_loose_groups
            where library_id = ({library}) and marked_xid is not null order by item_key limit 1) is not null
        or exists (select 1 from library.problematic_dirty_cue_sources where library_id = ({library}))"""
_WAITING_MARKS_SQL = f"select {_WAITING_MARKS_OF.format(library='%(library_id)s')} as marked"


def _queue_waiting_marks(repository: Any) -> None:
    """Hand marked albums and loose groups to the background pass without evaluating them."""
    try:
        with repository._browse_connection_context() as connection:
            library_id = _library_id(connection)
            marked = library_id is not None and bool(_value(
                connection.execute(_WAITING_MARKS_SQL, {"library_id": library_id}).fetchone(), "marked",
            ))
    except Exception:
        _LOGGER.warning("Problematic Files marks could not be checked.", exc_info=True)
        return
    if marked:
        queue_maintenance(repository)


def duplicate_results_readable(repository: Any, *, evaluate: bool = True) -> bool:
    """Whether cards may read stored duplicate results now, after evaluating the last save's
    marks unless a running pass holds them. While a library scan runs, the marks are left to
    the background pass instead (``library_scan``). Readiness comes first, and a read never waits.
    The results' own version decides it: they stay readable while the Problematic Files
    items rebuild. False until their backfill is done; /status shows that work as pending.

    Without ``evaluate`` (the root gallery page) nothing is evaluated or checked here: the caller
    reads whether marks wait and hands them to the background pass."""
    if not _available(repository):
        return False
    database_url = repository._database_url
    if database_url not in _DUPLICATES_READY:
        try:
            with repository._browse_connection_context() as connection:
                library_id = _library_id(connection)
                ready = library_id is not None and _duplicate_results_state(connection, library_id) == "ready"
        except Exception as error:
            if _is_undefined_table(error):
                return False
            raise
        if not ready:
            queue_maintenance(repository)
            return False
        _DUPLICATES_READY.add(database_url)
    if not evaluate:
        return True
    if scan_running_anywhere(repository):
        _queue_waiting_marks(repository)
    else:
        refresh(repository)
    return True


def indexing_progress(repository: Any) -> dict[str, int] | None:
    """While no ready index exists: the backfill's progress (zeros until it knows its albums).

    None when this repository does not use the index at all.
    """
    if not _available(repository):
        return None
    if _in_worker(repository):  # the worker's backfill reports on its job row
        progress = (_live_job(repository) or {}).get("progress") or {}
        return {"done": int(progress.get("done") or 0), "total": int(progress.get("total") or 0)}
    return dict(_PROGRESS.get(repository._database_url) or {"done": 0, "total": 0})


def keeps_index(repository: Any) -> bool:
    """Whether this repository reads and keeps the index (``indexing_progress`` without its read)."""
    return _available(repository)


def _in_worker(repository: Any) -> bool:
    from music_app.worker import web_runs_background

    return not web_runs_background(repository._config)


def _live_job(repository: Any, kind: str = MAINTENANCE_JOB_KIND) -> dict[str, object] | None:
    from music_app.worker import job_store

    return job_store(repository._config).live_job(kind)


def in_progress(repository: Any) -> bool:
    """For /status: index work is pending (no ready index seen yet, or a pass queued or running).

    False for a repository that does not keep the index (it is disabled, or a browse-only
    instance leaves the work to the writer).
    """
    if not _available(repository) or repository._config.get("SHARED_LIBRARY_BROWSE_ONLY"):
        return False
    database_url = repository._database_url
    if parked_backfill(repository) is not None:
        return False  # nothing runs until an explicit retry; /status reports the park separately
    with _QUEUED_LOCK:
        pending = (database_url not in _READY or database_url not in _DUPLICATES_READY
                   or database_url not in _REASON_COUNTS_READY)
        busy = database_url in _QUEUED or database_url in _RUNNING
    if _in_worker(repository):  # the worker's pass is its job; web learns readiness from its announcement
        busy = _live_job(repository) is not None
    if pending and not busy:
        # Nothing has checked this database yet (no startup pass, no Problematic Files read).
        queue_maintenance(repository)
    return pending or busy


def parked_backfill(repository: Any) -> dict[str, str] | None:
    """For /status: the current builder version's failed backfill, parked until an explicit retry."""
    with _QUEUED_LOCK:
        parked = _PARKED_BACKFILLS.get(repository._database_url)
    if parked is None or parked[0] != BUILDER_VERSION:
        return None
    return {"builder_version": parked[0], "error": parked[1]}


def queue_maintenance(repository: Any) -> None:
    """Backfill or evaluate marked albums in the background (startup, saves, watcher passes)."""
    if not _available(repository) or repository._config.get("SHARED_LIBRARY_BROWSE_ONLY"):
        return
    if parked_backfill(repository) is not None:
        return  # a failed whole-library backfill never reruns on its own
    in_worker = _in_worker(repository)
    with _QUEUED_LOCK:
        # A failed pass (a backfill costs minutes) waits before the next poll may start another.
        if repository._database_url in _QUEUED or time.monotonic() < _RETRY_NOT_BEFORE.get(repository._database_url, 0):
            return
        if not in_worker:
            _QUEUED.add(repository._database_url)
    if in_worker:
        # One upsert: a waiting pass takes this request too.
        from music_app.worker import enqueue

        try:
            enqueue(repository._config, MAINTENANCE_JOB_KIND, dedupe_key="local")
        except Exception:
            _LOGGER.warning("The Problematic Files pass could not be queued for the worker.", exc_info=True)
        return
    _EXECUTOR.submit(_maintain, repository)


def wait_for_background_work(timeout: float = 600) -> None:
    """Tests: wait until queued index work has finished."""
    for _ in range(3):
        _EXECUTOR.submit(lambda: None).result(timeout=timeout)



# Case 55 (6.5's correction c): a page reads each branch through 0294's (library_id, root_id, sort keys)
# index, at most a page each: album items (no root) and every active root's loose groups. Items under an
# inactive root are never read, however many sort before the first one shown.
_PAGE_FILTER = """
          and (%(after)s::text[] is null
               or (items.sort_name, items.sort_artist, items.sort_year, items.sort_key)
                  > ((%(after)s::text[])[1], (%(after)s::text[])[2],
                     (%(after)s::text[])[3], (%(after)s::text[])[4]))
          and (%(needle)s = '' or strpos(items.search_text, %(needle)s) > 0)
          and (cardinality(%(reasons)s::text[]) = 0 or exists (
            select 1 from jsonb_array_elements_text(coalesce(items.item -> 'problem_reasons', '[]'::jsonb)) reason
            -- The filter's name for a reason: 0368's function, which the reason counts use too.
            where library.problematic_filter_reason(reason) = any(%(reasons)s::text[])))""" \
    + musicbrainz_problem_labels.PAGE_OWNER_FILTER
# The index's revision: moved by every evaluation and backfill (``_write``, ``_backfill``); one keyed read.
_REVISION_OF = """
    select (extract(epoch from updated_at) * 1000000)::bigint::text as revision from library.problematic_index_state
    where library_id = ({library}) and status = 'ready'
"""
# For /status, in one statement: the revision, and whether a change waits for the index.
_REVISION_SQL = f"""
    with library_scope as materialized (select ({_LIBRARY_SQL}) as library_id)
    select revision, {_WAITING_MARKS_OF.format(library="select library_id from library_scope")} as marked
    from ({_REVISION_OF.format(library="select library_id from library_scope")}) as ready
"""
_READ_PAGE_SQL = f"""
    with library_scope as materialized (select ({_LIBRARY_SQL}) as library_id),
    page as (
      (select picked.item, picked.album_id, picked.sort_name, picked.sort_artist, picked.sort_year, picked.sort_key
       from library_scope
       -- Lateral, as the root branch: the library key is then fixed inside, so the index serves the order
       -- and the limit stops the read; a plain join sorted every album item (audit 2026-12-09, BI-20).
       cross join lateral (
         select items.item, items.album_id, items.sort_name, items.sort_artist, items.sort_year, items.sort_key
         from library.problematic_index_items items
         where items.library_id = library_scope.library_id and items.root_id is null{_PAGE_FILTER}
         order by items.root_id, items.sort_name, items.sort_artist, items.sort_year, items.sort_key
         limit %(limit)s
       ) picked)
      union all
      (select picked.item, picked.album_id, picked.sort_name, picked.sort_artist, picked.sort_year, picked.sort_key
       from library_scope
       join library.library_roots roots
         on roots.library_id = library_scope.library_id and roots.is_active is true
       cross join lateral (
         select items.item, items.album_id, items.sort_name, items.sort_artist, items.sort_year, items.sort_key
         from library.problematic_index_items items
         where items.library_id = library_scope.library_id and items.root_id = roots.id{_PAGE_FILTER}
         order by items.sort_name, items.sort_artist, items.sort_year, items.sort_key
         limit %(limit)s
       ) picked)
    )
    select item,
           -- A page album a change marked and no pass has evaluated yet (one keyed lookup per row). A read never
           -- waits for the evaluator that holds it: the stored item is the one from before that change, so the
           -- read rebuilds it inline when it can (FTC-UTIL-PROBLEMS-007) and says `pending` (FTC-UTIL-PROBLEMS-017).
           case when exists (
             select 1 from library.problematic_index_dirty_albums dirty
             where dirty.library_id = (select library_id from library_scope) and dirty.album_id = page.album_id
           ) then page.album_id end as marked_album_id,
           -- The first page also names every filter reason of the list, read by key from 0368's per-root counts
           -- (root key 0: album items), applying root activity as the page does. Null until their one-time
           -- backfill has written its completion marker: the page then names none (audit 2026-12-09, H13).
           case when %(with_reason_types)s and exists (
             select 1 from library.problematic_index_reason_counts_state counted
             where counted.library_id = (select library_id from library_scope)
           ) then array(
             select distinct counts.filter_reason
             from library.problematic_index_reason_counts counts
             left join library.library_roots roots on roots.id = counts.root_key
             where counts.library_id = (select library_id from library_scope)
               and counts.item_count > 0
               and (counts.root_key = 0 or roots.is_active is true)
           ) end as reason_types,
           -- The first marked albums, one past what a read evaluates inline (read once, one keyed lookup each):
           -- the id of one the index does not list yet (a new album), 0 for one it lists. The read builds the
           -- unlisted ones unless more are marked (FTC-UTIL-PROBLEMS-023).
           array(
             select case when not exists (
                      select 1 from library.problematic_index_items items
                      where items.library_id = dirty.library_id and items.album_id = dirty.album_id
                    ) then dirty.album_id else 0 end
             from (
               select dirty.library_id, dirty.album_id from library.problematic_index_dirty_albums dirty
               where dirty.library_id = (select library_id from library_scope) and dirty.album_id <> 0
               order by dirty.album_id
               limit {INLINE_ALBUM_LIMIT + 1}
             ) dirty
           ) as marked_unlisted_album_ids,
           -- And the index revision, in this statement's snapshot: an evaluation committing after it moves the
           -- revision /status then reports (FTC-UTIL-PROBLEMS-014).
           case when %(with_reason_types)s then ({_REVISION_OF.format(library="select library_id from library_scope")})
             end as index_revision,
           -- The library owner's first page counts the albums needing a MusicBrainz correction (0393).
           case when %(with_reason_types)s and %(musicbrainz_owner)s then {
             musicbrainz_problem_labels.CORRECTION_ALBUM_COUNT_SQL.format(library="select library_id from library_scope")}
             end as musicbrainz_correction_album_count
    -- An empty page still answers one row, which carries the unlisted marks.
    from (select) as answer
    left join page on true
    order by sort_name, sort_artist, sort_year, sort_key
    limit %(limit)s"""


def read_page(repository: Any, *, limit: int | None, after: tuple[str, str, str, str] | None,
              needle: str = "", reasons: tuple[str, ...] = (), musicbrainz_owner: bool = False,
              ) -> list[dict[str, object]] | None:
    """Up to ``limit + 1`` items (every item when None) after ``after`` matching ``needle`` and, when
    ``reasons`` are given, having one of those filter reasons. The MusicBrainz labels are the library
    owner's alone (``musicbrainz_owner``).

    None when no ready index exists yet. Items under an inactive root are not served (a read applies
    root activity, case 55).
    """
    read = _read(repository, limit=limit, after=after, needle=needle, reasons=reasons, with_reason_types=False,
                 musicbrainz_owner=musicbrainz_owner)
    return None if read is None else read[0]


def filter_reason_album_count(connection: Any, reason: str) -> int:
    """How many albums the list shows under one filter reason: one keyed read of 0368's counts (root key 0: album items).
    0 until their backfill has written its completion marker."""
    row = connection.execute(f"""
        select counts.item_count as albums from library.problematic_index_reason_counts counts
        join library.problematic_index_reason_counts_state counted on counted.library_id = counts.library_id
        where counts.library_id = ({_LIBRARY_SQL}) and counts.root_key = 0 and counts.filter_reason = %(reason)s
    """, {"reason": reason}).fetchone()
    return int(row["albums"]) if row else 0


def revision(repository: Any) -> str | None:
    """For /status: the index's revision, moved by every evaluation and backfill (one keyed read). An open list
    reads again when it differs from the one its first page was read at (FTC-UTIL-PROBLEMS-014). None when this
    repository keeps no ready index.

    Only an evaluation moves it, and a change can wait with no pass queued for it: a pass that finds another
    evaluator holding the lock ends without evaluating, and that evaluator may have read its marks before the
    change. So a poll that sees a change waiting hands it to the background pass, except during a library scan,
    whose end queues that pass."""
    if not _available(repository):
        return None
    try:
        with repository._browse_connection_context() as connection:
            row = connection.execute(_REVISION_SQL).fetchone()
    except Exception as error:
        if _is_undefined_table(error):
            return None
        raise
    if row is None:
        return None
    if _value(row, "marked") and not scan_running_anywhere(repository):
        queue_maintenance(repository)
    return str(_value(row, "revision"))


def read_first_page(repository: Any, *, limit: int, phase_ms: dict[str, float] | None = None,
                    musicbrainz_owner: bool = False, answer: dict[str, object] | None = None,
                    ) -> tuple[list[dict[str, object]], list[str], str | None] | None:
    """The first ``limit + 1`` items, every filter reason of the list (the filter menu offers only those,
    and no client holds the whole list) and the index revision it was read at; None until a ready index exists.
    ``phase_ms`` receives the time the index refresh (with any inline evaluation of marked albums) and the page
    read took; for the library owner, ``answer`` receives ``musicbrainz_correction_album_count``."""
    return _read(repository, limit=limit, after=None, needle="", reasons=(), with_reason_types=True,
                 phase_ms=phase_ms, musicbrainz_owner=musicbrainz_owner, answer=answer)


def _read(repository: Any, *, limit: int | None, after: tuple[str, str, str, str] | None, needle: str,
          reasons: tuple[str, ...], with_reason_types: bool,
          phase_ms: dict[str, float] | None = None, musicbrainz_owner: bool = False,
          answer: dict[str, object] | None = None,
          ) -> tuple[list[dict[str, object]], list[str], str | None] | None:
    started = time.perf_counter()
    ready = refresh(repository)
    if phase_ms is not None:
        phase_ms["index_refresh"] = round((time.perf_counter() - started) * 1000, 2)
    if not ready:
        return None
    started = time.perf_counter()
    try:
        return _read_ready(repository, limit=limit, after=after, needle=needle, reasons=reasons,
                           with_reason_types=with_reason_types, musicbrainz_owner=musicbrainz_owner,
                           answer=answer)
    finally:
        if phase_ms is not None:
            phase_ms["read"] = round((time.perf_counter() - started) * 1000, 2)


def _read_ready(repository: Any, *, limit: int | None, after: tuple[str, str, str, str] | None, needle: str,
                reasons: tuple[str, ...], with_reason_types: bool, musicbrainz_owner: bool = False,
                answer: dict[str, object] | None = None,
                ) -> tuple[list[dict[str, object]], list[str], str | None]:
    asked = musicbrainz_problem_labels.owner_reasons(reasons, musicbrainz_owner)
    if reasons and not asked:
        # Only the library owner can ask for a MusicBrainz label.
        return [], [], None
    with repository._browse_connection_context() as connection:
        rows = connection.execute(
            _READ_PAGE_SQL,
            {"after": list(after) if after is not None else None, "needle": needle,
             "reasons": musicbrainz_problem_labels.stored_names(asked),
             "with_reason_types": with_reason_types, "musicbrainz_owner": musicbrainz_owner,
             "limit": None if limit is None else limit + 1},
        ).fetchall()
        # A loose group's per-track reasons serve Loose Tracks alone; the list never sends them.
        items = []
        marked: dict[str, int] = {}
        for row in rows:
            if (item := _value(row, "item")) is None:
                continue
            items.append(musicbrainz_problem_labels.owner_view(musicbrainz_problem_labels.current_names({
                key: value for key, value in (json.loads(item) if isinstance(item, str) else dict(item)).items()
                if key != "track_problem_reasons"}), musicbrainz_owner))
            if (album_id := _value(row, "marked_album_id")) is not None:
                marked[str(items[-1].get("key") or "")] = int(album_id)
        # The client keeps a settled save's own answer in place of a pending item (FTC-UTIL-PROBLEMS-017).
        pending_keys = set(marked)
        counted = _value(rows[0], "reason_types") if rows else []
        if counted is None and with_reason_types:
            # The reason counts' one-time backfill has not completed: the page names no reasons (the client
            # offers its filter once the list is complete) and the background pass counts them.
            queue_maintenance(repository)
        reason_types = musicbrainz_problem_labels.owner_reasons(
            _browse()._problematic_filter_reason_types([{"problem_reasons": counted or []}]), musicbrainz_owner)
        if answer is not None and rows and (count := _value(rows[0], "musicbrainz_correction_album_count")) is not None:
            answer["musicbrainz_correction_album_count"] = int(count)
        read_at = _value(rows[0], "index_revision") if rows else None
        marks = list(_value(rows[0], "marked_unlisted_album_ids") or []) if rows else []
        # As many as a read evaluates inline (refresh); more (a library scan's) are the background pass's.
        if len(marked) > INLINE_ALBUM_LIMIT:
            marked = {}
        unlisted = [] if len(marks) > INLINE_ALBUM_LIMIT else [int(album_id) for album_id in marks if album_id]
        items = _with_pending_ignores(repository, connection, items, marked)
        if unlisted:
            items = _with_unlisted_marked_albums(
                repository, connection, items, unlisted, limit=limit, after=after, needle=needle, reasons=reasons,
                more_follow=limit is not None and len(items) > limit,
            )
        # A rebuilt item is still pending: its album keeps the mark until a pass evaluates it.
        return [{**item, "pending": True} if str(item.get("key") or "") in pending_keys else item
                for item in items], reason_types, None if read_at is None else str(read_at)


def _with_unlisted_marked_albums(repository: Any, connection: Any, items: list[dict[str, object]],
                                 album_ids: list[int], *, limit: int | None, after: tuple[str, str, str, str] | None,
                                 needle: str, reasons: tuple[str, ...], more_follow: bool) -> list[dict[str, object]]:
    """The page with the problem items of ``album_ids`` (marked albums the index does not list yet) in their
    places, built from their own rows: the watcher's new album is listed while the background pass that holds
    its mark has not written it (FTC-UTIL-PROBLEMS-023). Only those that belong to this page: after ``after``,
    matching the search and filter, and not past the page's last item while more pages follow."""
    browse = _browse()
    sort_key = browse._problematic_summary_sort_key
    listed = {str(item.get("key") or "") for item in items}
    last = sort_key(items[-1]) if more_follow and items else None
    page = list(items)
    for item in _rebuilt_items(repository, connection, album_ids).values():
        key = sort_key(item)
        if (str(item.get("key") or "") in listed
                or (after is not None and key <= tuple(after))
                or (last is not None and key > last)
                or (needle and needle not in search_text(item))
                or (reasons and not set(reasons) & {
                    browse._problematic_filter_reason(reason) for reason in item.get("problem_reasons") or ()})):
            continue
        place = next((index for index, held in enumerate(page) if sort_key(held) > key), len(page))
        page.insert(place, {name: value for name, value in item.items() if name != "track_problem_reasons"})
    return page if limit is None else page[:limit + 1]


def _with_pending_ignores(repository: Any, connection: Any, items: list[dict[str, object]],
                          marked: Mapping[str, int] | None = None) -> list[dict[str, object]]:
    """The page with the pending ignored-repair intents laid over it (6.5: overlay at read time, scoped to the
    page): each album item an intent names is built again from its own rows with the intents laid over them
    (library_browse_postgres._lay_pending_ignored_repairs), and leaves the page once nothing in it is left
    to show. An Unignore can bring back only an item still on the page; the rest returns with the drain.

    ``marked`` (item key -> album id) names the page's albums a change marked that no pass has evaluated yet,
    because the background pass held them when this read's inline evaluation tried: they are built again from
    their own rows the same way, so a page read just after a save never shows what the save repaired
    (FTC-UTIL-PROBLEMS-007)."""
    from music_app.services.rule_state_postgres import ignored_repair_identity, pending_ignored_repairs

    album_ids = dict(marked or {})
    # Only the intents that name the page's albums or files (and any pending replacement of every rule).
    identities = {str(value) for item in items for value in [item.get("key"), *(item.get("track_paths") or [])] if value}
    pending = pending_ignored_repairs(connection, identities) if identities else None
    if pending:
        named = {album for album in pending.added.values() if album} | {
            ignored_repair_identity(key) for key in [*pending.added, *pending.removed]}
        affected = [
            key for item in items
            if (key := str(item.get("key") or "")) not in album_ids and (
                not pending.keeps_stored
                or key in named
                or named.intersection(map(str, item.get("track_paths") or [])))
        ]
        album_ids.update({
            str(_value(row, "item_key")): int(_value(row, "album_id"))
            for row in connection.execute(
                f"""select item_key, album_id from library.problematic_index_items
                    where library_id = ({_LIBRARY_SQL}) and item_key = any(%s::text[]) and album_id is not null""",
                (affected,),
            ).fetchall()
        } if affected else {})
    if not album_ids:
        return items
    rebuilt_by_key = _rebuilt_items(repository, connection, list(album_ids.values()))
    # A rebuilt item keeps its stored MusicBrainz labels, and an item listed by its labels alone stays as stored,
    # until the pass that holds the mark evaluates the album.
    return [
        musicbrainz_problem_labels.carry_labels(item, rebuilt_by_key[key])
        if key in album_ids and key in rebuilt_by_key else item
        for item in items
        if (key := str(item.get("key") or "")) not in album_ids or key in rebuilt_by_key
        or item.get("entity_kind") == musicbrainz_problem_labels.ALBUM_ENTITY_KIND
    ]


def _rebuilt_items(repository: Any, connection: Any, album_ids: list[int]) -> dict[str, dict[str, object]]:
    """The problem items of ``album_ids`` built from their own rows with the pending ignores laid over them,
    by item key."""
    rebuilt = repository._build_problematic_files_payload_from_rows(
        connection=connection,
        rows=_browse()._lay_pending_ignored_repairs(
            # The page's approved statement budget has no room for the planner reset; what follows on this
            # connection (the page's pending intents and payload) is read by key.
            repository._load_problematic_file_rows(
                connection=connection, album_ids=sorted(set(album_ids)), leave_seqscan_off=True,
            ),
            connection,
        ),
        missing_rows=[],
        include_initial_detail=False,
        album_ids=album_ids,
    )
    return {str(item.get("key") or ""): item for item in rebuilt.get("items") or []}


# The albums a separate-release item can be built from, each read by key: the album stored under the release key,
# the albums holding the tracks the index lists under the item (its primary key, then the unique path index), and
# the first marked albums no pass has evaluated yet, as many as a read evaluates inline (the page lists those too).
_SEPARATE_RELEASE_ALBUMS_SQL = f"""
    with library_scope as materialized (select ({_LIBRARY_SQL}) as library_id),
    marked as materialized (
      select dirty.album_id from library.problematic_index_dirty_albums dirty
      where dirty.library_id = (select library_id from library_scope) and dirty.album_id <> 0
      order by dirty.album_id
      limit {INLINE_ALBUM_LIMIT + 1}
    ),
    candidates as (
      select albums.id as album_id from library.local_albums albums
      where albums.library_id = (select library_id from library_scope) and albums.album_key = %(release_key)s
      union
      select tracks.album_id
      from library.problematic_index_items items
      cross join lateral jsonb_array_elements_text(coalesce(items.item -> 'track_paths', '[]'::jsonb)) listed(path)
      join library.local_track_files files on files.private_path = listed.path
      join library.local_tracks tracks on tracks.id = files.track_id and tracks.library_id = items.library_id
      where items.library_id = (select library_id from library_scope) and items.item_key = %(item_key)s
        and tracks.album_id is not null
      union
      select album_id from marked where (select count(*) from marked) <= {INLINE_ALBUM_LIMIT}
    )
    select albums.album_key, albums.title as album_title,
      coalesce(nullif(albums.metadata ->> 'album_artist', ''), artists.name, '') as album_artist,
      albums.metadata ->> 'edition' as album_edition
    from candidates
    join library.local_albums albums
      on albums.id = candidates.album_id and albums.library_id = (select library_id from library_scope)
    left join library.local_artists artists on artists.id = albums.artist_id and artists.library_id = albums.library_id
"""


def separate_release_album_identities(connection: Any, item_key: str, release_key: str) -> list[object]:
    """The stored key, title, album artist and edition of each album the separate-release item ``item_key``
    (``<release key>::year::<year>``) can be built from; the caller keeps those whose canonical identity names
    ``release_key``. A separated release's albums may be stored under another artist credit, so they are found
    through the item's tracks, never by reading every album of the library."""
    return connection.execute(
        _SEPARATE_RELEASE_ALBUMS_SQL, {"item_key": item_key, "release_key": release_key},
    ).fetchall()


def listed_as_missing(repository: Any, item_key: str, connection: Any,
                      answer: dict[str, object] | None = None) -> bool | None:
    """Whether the index lists ``item_key`` as a missing album; None when it cannot say.

    ``answer`` receives ``musicbrainz_unlabelled`` when the album's item is current and carries no MusicBrainz
    label: the index is ready and the album is not marked for its next pass.
    A label is stored by that pass, after the change that raised it, so a marked album may have one to come."""
    if not _available(repository):
        return None
    try:
        row = connection.execute(
            f"""select item -> 'problem_reasons' ?| %(missing_reasons)s::text[] as missing,
                  album_id is not null and not {musicbrainz_problem_labels.ITEM_LABELLED_SQL}
                  and exists (select 1 from library.problematic_index_state state
                              where state.library_id = items.library_id
                                and state.builder_version = %(builder_version)s and state.status = 'ready')
                  and not exists (select 1 from library.problematic_index_dirty_albums marks
                                  where marks.library_id = items.library_id
                                    and marks.album_id = items.album_id) as musicbrainz_unlabelled
                from library.problematic_index_items items
                where library_id = ({_LIBRARY_SQL}) and item_key = %(item_key)s""",
            {"item_key": item_key, "builder_version": BUILDER_VERSION,
             "missing_reasons": musicbrainz_problem_labels.stored_names(
                 [musicbrainz_problem_labels.FILES_MISSING_REASON]),
             **musicbrainz_problem_labels.ITEM_LABELLED_PARAMETERS},
        ).fetchone()
    except Exception as error:
        if _is_undefined_table(error):
            _UNAVAILABLE_DATABASES.add(repository._database_url)
            return None
        raise
    if row is None:
        return None
    if answer is not None and _value(row, "musicbrainz_unlabelled"):
        answer["musicbrainz_unlabelled"] = True
    return bool(_value(row, "missing"))


def listed_track_problems(repository: Any, paths: Iterable[str]) -> dict[str, dict[str, object]] | None:
    """For each given track path an item Problematic Files lists: that item's key and reasons, the first item in
    list order winning, with pending ignores laid over as the list shows them. Read per path (0310's index),
    never the whole list. None while no ready index can say."""
    wanted = {str(path) for path in paths if str(path or "").strip()}
    if not refresh(repository):
        return None
    if not wanted:
        return {}
    with repository._browse_connection_context() as connection:
        # One lookup per path through 0310's GIN index (0317 keeps it free of a pending list). As one `?|` array
        # the planner costed the index per key and read every item instead: 1.4 s for 926 loose tracks (11-29).
        # The lookups drive the read and sequential scans are off, so a table without fresh statistics after
        # a rebuild cannot turn them into a scan per path.
        rows = read_without_sequential_scans(connection, lambda: connection.execute(
            f"""with hits as materialized (
                  select distinct hit.library_id, hit.item_key
                  from unnest(%(paths)s::text[]) as wanted(path)
                  cross join lateral (
                    select item_key, library_id from library.problematic_index_items
                    where item -> 'track_paths' ? wanted.path) hit)
                select items.item
                from hits
                join library.problematic_index_items items
                  on items.library_id = hits.library_id and items.item_key = hits.item_key
                where hits.library_id = ({_LIBRARY_SQL})
                order by items.sort_name, items.sort_artist, items.sort_year, items.sort_key""",
            {"paths": sorted(wanted)},
        ).fetchall())
        items = _with_pending_ignores(repository, connection, [
            musicbrainz_problem_labels.current_names(json.loads(item) if isinstance(item, str) else dict(item))
            for row in rows if (item := _value(row, "item"))
        ])
    listed: dict[str, dict[str, object]] = {}
    for item in items:
        reasons = list(item.get("problem_reasons") or [])
        by_track = item.get("track_problem_reasons")
        # A loose group's track names its own problems plus the folder's shared ones (no track's own problem,
        # such as Missing cover art), never another track's (owner, 2026-12-01: "Own + shared folder").
        # An album item, or a group indexed before its tracks' reasons were, names the entry's reasons.
        tracks_own = {reason for track_reasons in (by_track or {}).values() for reason in track_reasons}
        for path in wanted.intersection(map(str, item.get("track_paths") or [])):
            own = set((by_track or {}).get(path) or ())
            shown = reasons if by_track is None else [
                reason for reason in reasons if reason in own or reason not in tracks_own]
            listed.setdefault(path, {"key": str(item.get("key") or ""), "problem_reasons": shown})
    return listed


def loose_group_detail(repository: Any, item_key: str) -> dict[str, object] | None:
    """The detail of an indexed loose-track group, from its files alone; None while the index cannot be read."""
    return indexed_loose_group_detail(repository, item_key) if refresh(repository) else None


def indexed_loose_group_detail(repository: Any, item_key: str) -> dict[str, object] | None:
    """``loose_group_detail`` for a caller that has just refreshed the index: None when it lists no such group."""
    browse = _browse()
    with repository._browse_connection_context() as connection:
        # The group's files are read by its (root, folder) key through 0294's index, as the drain that indexed it
        # read them; never by grouping every loose file of the library (audit 2026-12-09, H18).
        row = connection.execute(
            f"""select groups.root_id, groups.folder
                from library.problematic_index_items items
                join library.problematic_loose_groups groups
                  on groups.library_id = items.library_id and groups.item_key = items.item_key
                where items.library_id = ({_LIBRARY_SQL}) and items.item_key = %s""",
            (item_key,),
        ).fetchone()
        if row is None:
            return None
        rows = browse._lay_pending_ignored_repairs(repository._load_problematic_loose_file_rows(
            connection=connection, limit=None, album_key=item_key,
            membership_folders={(int(_value(row, "root_id")), str(_value(row, "folder")))},
        ), connection)
        payload = repository._build_problematic_files_payload_from_rows(
            connection=connection, rows=rows, missing_rows=[], include_initial_detail=False, cache_albums=True,
        )
    album = (payload.get(browse._PROBLEMATIC_PAGE_ALBUMS_KEY) or {}).get(item_key)
    return browse._problematic_album_detail_payload(album) if album else None
