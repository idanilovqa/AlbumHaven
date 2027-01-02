"""A moved file keeps its track: its indexed row takes the new path instead of staying behind as missing.

A publication (full scan, scan batch, watcher, in-app move) may read a new path of a file the library knows. Before
anything is written, that file's row and its track take the new path, so the track keeps its id and everything on
it, and the rows the user's data stores by path (_CARRY_SQL) and the album's chosen pictures take it too. The
publication then moves the track to the album its tags give, and retires an album the move emptied
(empty_local_album_retirement carries its ratings). No missing row is left behind.

The proof, always with the file gone from its old path (its folder readable, and the file deleted from it or
another song of the library in its place, as in a renumbered album):

* the watcher or the app reported the move, or
* exactly one row holds the new file's stored identity (volume and file ID, migration 0358) and its length. Where
  a file ID can be given to another file later, or no length is known, the size must be the same too.

The album's chosen pictures follow only where the picture in the new folder is proven to be the chosen one, by its
content (move_chosen_covers): another picture may have the same name there.

A record the same file got under the new path first gives way when nothing of the user's is on it. When both
records carry user data, neither is touched, and one log line says how many. A record another file left at the new
path is first set aside under a path of its own, with its data: it then moves on to its own new path, waits there
as missing for its file to be found, or goes if nothing of the user's is on it. So chains and exchanged names need
no order.

Anything short of that proof leaves the new file new and the old row to the missing marks, as before: a file
without an identity (a volume without file IDs, a copy to another volume), an identity two new paths or two
present rows share (hard links, files indexed twice), an old path still present, or one whose folder or drive
cannot be read (unreachable is never deleted).
"""

from __future__ import annotations

import functools
import json
import logging
import os
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from contextlib import suppress
from pathlib import PurePath
from typing import Any, NamedTuple, TypeVar

from music_app.services.chosen_cover_files import PictureRead, absent_cover_path, picture_file, read_picture
from music_app.services.file_lock_keys import local_path_key
from music_app.services.library_reachability import MISSING_DELETED, missing_reasons
from music_app.services.storage_devices import file_identity, volume_reuses_file_ids

_LOGGER = logging.getLogger("music_app")
_Result = TypeVar("_Result")
_FILES_PER_READ = 1_000

# The rows each new path may have moved from: the row at the path a move reported, else the rows holding the file's
# identity under another path. With each, the record the new path already has. Every lookup is by key.
_MOVE_SOURCES_SQL = """
    with incoming as materialized (
      select * from jsonb_to_recordset(%(incoming)s::jsonb) as incoming(
        private_path text, reported_path text, file_volume_id bigint, file_object_id numeric, size bigint, seconds integer, same_size boolean)
    ), found as (
      select incoming.private_path as new_path, files.id, files.track_id, files.private_path as old_path,
        files.scan_cache_stale, files.library_root_id, files.metadata ->> 'library_root_id' as entry_root_id,
        files.file_volume_id as volume_id, files.file_object_id as object_id
      from incoming
      cross join lateral (
        select held.* from library.local_track_files held where held.private_path = incoming.reported_path offset 0
      ) as files
      union all
      select incoming.private_path, files.id, files.track_id, files.private_path,
        files.scan_cache_stale, files.library_root_id, files.metadata ->> 'library_root_id',
        files.file_volume_id, files.file_object_id
      from incoming
      cross join lateral (
        select held.* from library.local_track_files held
        where held.file_volume_id = incoming.file_volume_id and held.file_object_id = incoming.file_object_id
          and held.private_path <> incoming.private_path offset 0
      ) as files
      cross join lateral (
        select held.duration_seconds from library.local_tracks held where held.id = files.track_id offset 0
      ) as tracks
      where (select true from library.local_track_files source where source.private_path = incoming.reported_path limit 1) is null
        and tracks.duration_seconds is not distinct from incoming.seconds
        and (files.file_size_bytes = incoming.size or not (incoming.same_size or incoming.seconds is null))
    )
    select found.new_path, found.old_path, found.track_id, found.scan_cache_stale as missing,
      found.volume_id, found.object_id,
      (select tracks.duration_seconds from library.local_tracks tracks where tracks.id = found.track_id) as seconds,
      coalesce(nullif(roots.metadata ->> 'root_id', ''), found.entry_root_id) as root_id, roots.root_path,
      own.track_id as own_track_id, own.file_volume_id as own_volume_id, own.file_object_id as own_object_id
    from found
    left join library.library_roots roots on roots.id = found.library_root_id
    left join lateral (
      select files.track_id, files.file_volume_id, files.file_object_id from library.local_track_files files
      where files.private_path = found.new_path limit 1
    ) as own on true
"""

# The files now at some old paths that the library knows as another path's: a song that moved there itself.
_KNOWN_ELSEWHERE_SQL = """
    select asked.path from jsonb_to_recordset(%(asked)s::jsonb) as asked(path text, volume_id bigint, object_id numeric)
    where (select true from library.local_track_files files where files.file_volume_id = asked.volume_id
             and files.file_object_id = asked.object_id and files.private_path <> asked.path limit 1)
"""
# The present files that hold the identity of these files under another path.
_HEIRS_SQL = """
    select gone.private_path as old_path, heir.private_path as new_path, heir.track_id, gone.track_id as old_track_id,
      heir.file_size_bytes = gone.file_size_bytes as same_size,
      (select tracks.duration_seconds from library.local_tracks tracks where tracks.id = gone.track_id) as old_seconds,
      (select tracks.duration_seconds from library.local_tracks tracks where tracks.id = heir.track_id) as new_seconds
    from library.local_track_files gone
    cross join lateral (
      select held.private_path, held.track_id, held.file_size_bytes from library.local_track_files held
      where held.file_volume_id = gone.file_volume_id and held.file_object_id = gone.file_object_id
        and held.private_path <> gone.private_path and held.scan_cache_stale is false offset 0
    ) as heir
    where gone.private_path = any(%(paths)s::text[])
"""

# A file row moves only with its path-keyed track, and only to a path no row or track holds yet. The relative path
# and root are given by a caller that knows them; a publication writes both in its own upsert. Each path is checked by
# key, as a value (is null): the planner answers a not exists() by reading every path of the library.
_REPOINT_SQL = """
    with moved as (
      select old_path, new_path, relative_path, root_id
      from jsonb_to_recordset(%(moves)s::jsonb)
        as m(old_path text, new_path text, relative_path text, root_id text)
      where (select true from library.local_track_files existing where existing.private_path = m.new_path limit 1) is null
    ),
    -- Per library, as the track key's index leads with it; offset 0 keeps the lookup per moved file.
    keyed as (
      select track.id, moved.new_path
      from moved
      cross join library.libraries libraries
      cross join lateral (
        select tracks.id from library.local_tracks tracks
        where tracks.library_id = libraries.id and tracks.track_key = moved.old_path offset 0
      ) as track
      where (
        select true from library.local_tracks existing
        where existing.library_id = libraries.id and existing.track_key = moved.new_path limit 1) is null
    ),
    tracks as (
      update library.local_tracks
         set track_key = keyed.new_path
        from keyed
       where library.local_tracks.id = any(array(select id from keyed))
         and library.local_tracks.id = keyed.id
      returning library.local_tracks.id, library.local_tracks.library_id, library.local_tracks.album_id
    )
    update library.local_track_files files
       set private_path = moved.new_path,
           relative_path = coalesce(moved.relative_path, files.relative_path),
           library_root_id = coalesce((
             select roots.id from library.library_roots roots
             where roots.metadata ->> 'root_id' = moved.root_id limit 1
           ), files.library_root_id),
           -- The stored entry names its file too: a publication reading this album's files as context reads it.
           metadata = case when jsonb_typeof(files.metadata #> '{scan_cache,file_entry}') = 'object'
             then jsonb_set(files.metadata, '{scan_cache,file_entry,path}', to_jsonb(moved.new_path))
             else files.metadata end,
           last_seen_at = now()
      from moved, tracks
     where files.private_path = moved.old_path
       and files.track_id = tracks.id
    returning tracks.id as track_id, tracks.library_id, tracks.album_id, moved.old_path, moved.new_path
"""


_MOVED = """moved as materialized (
      select * from jsonb_to_recordset(%(moved)s::jsonb)
        as moved(track_id bigint, library_id bigint, old_path text, new_path text)
    )"""

# The user's rows stored by a song's path, and the column that holds it. tests/py/test_moved_song_tables_postgres.py
# fails for a column naming a song's path that is neither here nor explained there.
SONG_PATH_COLUMNS = {
    "app.track_preferences": "track_key",
    "integration.lastfm_loved_tracks": "track_key",
    "integration.listen_history": "track_key",
    "integration.pending_scrobbles": "track_key",
    "library.exception_overrides": "track_key",
    "library.ignored_repairs": "repair_key",
    "library.local_mbid_assertions": "target_key",
    "app.saved_loops": "source_private_path",
}
# The user's rows that name the song's record alone, and so move with it, and the column that holds it: a record with
# one is not empty.
USER_ROWS_BY_TRACK = {"app.saved_loop_orders": "track_id", "library.cue_corrections": "track_id"}
# One row per account, or per library, and path.
_UNIQUE_BY = {
    "app.track_preferences": "account_id",
    "integration.lastfm_loved_tracks": "account_id",
    "library.exception_overrides": "library_id",
}


# These statements name their paths as an array beside the join, and look a second row up through a limit: either
# keeps the planner on the path's index, however large the table is and however fresh its statistics.


def _same_library(row: str) -> str:
    return f"coalesce({row}.library_id, moved.library_id) = moved.library_id"


def _at_path(table: str, row: str, path: str) -> str:
    """The rows stored under each moved song's old_path or new_path. The exceptions' index starts with the library,
    so theirs are looked up one by one: joined, a table without statistics was read whole."""
    if table != "library.exception_overrides":
        return f"{row}.track_key = any(%({path}s)s::text[]) and {row}.track_key = moved.{path}"
    return f"""{row}.id = any(array(
            select held.id from moved there cross join lateral (
              select found.id from {table} found
              where found.library_id = there.library_id and found.track_key = there.{path} offset 0) held))
          and {row}.track_key = moved.{path}"""


def _payload_with_new_path(payload: str) -> str:
    """A stored item names its song by path too; only a value that is exactly the old path changes."""
    return f"""case when jsonb_typeof({payload}) = 'object' then (
          select coalesce(jsonb_object_agg(field.key, case
            when field.key in ('path', 'track_ref', 'track_key') and field.value = to_jsonb(moved.old_path)
            then to_jsonb(moved.new_path) else field.value end), '{{}}'::jsonb)
          from jsonb_each({payload}) field) else {payload} end"""


def _carry_unique(table: str, owner: str) -> tuple[str, str]:
    """The song's own row takes the new path. A row left on that path by a song that is no longer there keeps its
    values under a key no file can have; a row of the account's other library stays as it is, and ours stays too."""
    return (
        f"""with {_MOVED}
        update {table} aside set track_key = 'superseded:' || aside.id || ':' || aside.track_key
        from moved
        where {_at_path(table, "aside", "new_path")} and {_same_library("aside")}
          and (select true from {table} own where own.track_key = moved.old_path and own.{owner} = aside.{owner}
               and {_same_library("own")} limit 1)""",
        f"""with {_MOVED}
        update {table} kept set track_key = moved.new_path, track_id = coalesce(kept.track_id, moved.track_id)
        from moved
        where {_at_path(table, "kept", "old_path")} and {_same_library("kept")}
          and (select true from {table} other where other.track_key = moved.new_path
               and other.{owner} = kept.{owner} limit 1) is null""",
    )


_CARRY_SQL = (
    *(statement for table, owner in _UNIQUE_BY.items() for statement in _carry_unique(table, owner)),
    f"""with {_MOVED}
      update integration.listen_history kept
      set track_key = moved.new_path, track_id = coalesce(kept.track_id, moved.track_id),
          metadata = case when kept.metadata ? 'source_payload' then jsonb_set(kept.metadata, '{{source_payload}}',
            {_payload_with_new_path("kept.metadata -> 'source_payload'")}) else kept.metadata end
      from moved where {_at_path("integration", "kept", "old_path")} and {_same_library("kept")}""",
    f"""with {_MOVED}
      update integration.pending_scrobbles kept
      set track_key = moved.new_path, track_id = coalesce(kept.track_id, moved.track_id),
          payload = {_payload_with_new_path("kept.payload")}
      from moved where {_at_path("integration", "kept", "old_path")} and {_same_library("kept")}""",
    f"""with {_MOVED}
      update library.local_mbid_assertions kept set target_key = moved.new_path from moved
      where kept.track_id = any(%(track_ids)s::bigint[]) and kept.track_id = moved.track_id
        and kept.target_kind = 'track' and kept.target_key = moved.old_path""",
    f"""with {_MOVED}
      update app.saved_loops kept set source_private_path = moved.new_path from moved
      where kept.track_id = any(%(track_ids)s::bigint[]) and kept.track_id = moved.track_id
        and kept.source_private_path = moved.old_path""",
    # A rule's key starts with the file's path. One pass over the few rules the user made, however many files moved.
    f"""with {_MOVED}
      update library.ignored_repairs kept
      set repair_key = moved.new_path || substr(kept.repair_key, length(moved.old_path) + 1) from moved
      where kept.library_id = moved.library_id and split_part(kept.repair_key, '::', 1) = moved.old_path
        and (select true from library.ignored_repairs newer where newer.library_id = kept.library_id
             and newer.repair_key = moved.new_path || substr(kept.repair_key, length(moved.old_path) + 1) limit 1) is null""",
    # An unfinished tag save is settled on its songs, wherever they lie by then (tag_edit_recovery). One pass over the
    # few unfinished ones. A save at work holds its record's lock: that record stays as the save knows it.
    f"""with {_MOVED}, named as materialized (
        select records.id from library.tag_edit_intents records
        where records.status in ('prepared', 'files_verified', 'recovery_failed')
          and exists (select 1 from jsonb_array_elements(records.changes) as change
                      where change ->> 'path' = any(%(old_paths)s::text[]))
      ), free as materialized (
        select id from named where pg_try_advisory_xact_lock(hashtextextended('album-haven:tag-edit:' || id::text, 0))
      )
      update library.tag_edit_intents kept set updated_at = now(), changes = (
        select jsonb_agg(coalesce((
          select jsonb_set(recorded.change, '{{path}}', to_jsonb(moved.new_path)) from moved
          where moved.old_path = recorded.change ->> 'path' limit 1), recorded.change) order by recorded.position)
        from jsonb_array_elements(kept.changes) with ordinality as recorded(change, position))
      from free
      where kept.id = free.id and kept.status in ('prepared', 'files_verified', 'recovery_failed')""",
)

# Which of these songs carry anything of the user's, by path or by track.
_WITH_USER_DATA_SQL = """
    with songs as materialized (
      select tracks.id as track_id, tracks.library_id, tracks.track_key as path
      from library.local_tracks tracks where tracks.id = any(%(track_ids)s::bigint[])
    )
    select track_id from songs where """ + "\n      or ".join([
    *(f"(select true from {table} kept where kept.{column} = songs.path"
      f"{' and kept.library_id = songs.library_id' if table == 'library.exception_overrides' else ''} limit 1)"
      for table, column in SONG_PATH_COLUMNS.items() if column == "track_key"),
    *(f"(select true from {table} kept where kept.track_id = songs.track_id limit 1)"
      for table in SONG_PATH_COLUMNS if table != "library.ignored_repairs"),
    *(f"(select true from {table} kept where kept.{column} = songs.track_id limit 1)"
      for table, column in USER_ROWS_BY_TRACK.items()),
    """(select true from library.local_track_files files
          join library.local_track_file_text_correction_writes writes on writes.track_file_id = files.id
          where files.track_id = songs.track_id limit 1)""",
    # The user's rules once, not once per song.
    """(songs.library_id, songs.path) in (
          select kept.library_id, split_part(kept.repair_key, '::', 1) from library.ignored_repairs kept)""",
])

# A record that gives way leaves its path and album first, marked as the deleted file it is no longer; the library's
# own removal of deleted loose tracks (0120) then takes it.
_VACATE_SQL = """
    with files as (
      update library.local_track_files files
      set private_path = 'superseded:' || files.id || ':' || files.private_path,
          metadata = jsonb_set(coalesce(files.metadata, '{}'::jsonb), '{scan_cache}',
            coalesce(files.metadata -> 'scan_cache', '{}'::jsonb)
              || jsonb_build_object('stale', true, 'stale_marked_at', now()::text, 'missing_reason', 'deleted'))
      where files.track_id = any(%(track_ids)s::bigint[])
    )
    update library.local_tracks tracks
    set track_key = 'superseded:' || tracks.id || ':' || tracks.track_key, album_id = null
    where tracks.id = any(%(track_ids)s::bigint[])
"""
# A record set aside whose own file no move of this publication explains: missing, until its file is read somewhere.
_LEFT_ASIDE_SQL = """
    update library.local_track_files files
    set metadata = jsonb_set(coalesce(files.metadata, '{}'::jsonb), '{scan_cache}',
      coalesce(files.metadata -> 'scan_cache', '{}'::jsonb)
        || jsonb_build_object('stale', true, 'stale_marked_at', now()::text, 'missing_reason', 'deleted'))
    where files.private_path = any(%(paths)s::text[])
"""
_REMOVE_VACATED_SQL = """
    select coalesce(sum(removed.removed_track_count), 0) as removed
    from unnest(%(track_ids)s::bigint[]) as vacated(track_id)
    cross join lateral library.remove_deleted_loose_track(vacated.track_id) as removed
"""

_IS_CHOSEN_SQL = "(metadata ->> 'cover_selection_origin' = 'user' or jsonb_typeof(metadata -> 'selected_covers') = 'array')"
_CHOSEN_COVERS_SQL = f"""
    select id, album_key, cover_path, metadata from library.local_albums
    where id = any(%(album_ids)s::bigint[]) and {_IS_CHOSEN_SQL}
"""
# The incoming files the library holds under another path, in an album with a chosen picture.
_CHOSEN_MOVES_SQL = f"""
    select incoming.new_path, files.private_path as old_path, albums.id as album_id
    from jsonb_to_recordset(%(incoming)s::jsonb)
      as incoming(new_path text, file_volume_id bigint, file_object_id numeric)
    cross join lateral (
      select held.track_id, held.private_path from library.local_track_files held
      where held.file_volume_id = incoming.file_volume_id and held.file_object_id = incoming.file_object_id
        and held.private_path <> incoming.new_path offset 0
    ) as files
    cross join lateral (
      select held.album_id from library.local_tracks held where held.id = files.track_id offset 0
    ) as tracks
    cross join lateral (
      select id from library.local_albums where id = tracks.album_id and {_IS_CHOSEN_SQL} offset 0
    ) as albums
"""
# What the listing of a picture's folder, or of a folder above it, recorded as its content.
_LISTED_PICTURES_SQL = """
    select picture ->> 'path' as path, picture ->> 'sha256' as sha256
    from library.local_albums albums
    join library.local_cover_inventories listed on listed.library_id = albums.library_id
      and listed.root_path = any(%(folders)s::text[])
    cross join lateral jsonb_array_elements(listed.candidates) as picture
    where albums.id = %(album_id)s and picture ->> 'path' = any(%(paths)s::text[])
"""
_MOVE_COVERS_SQL = """
    update library.local_albums albums
    set cover_path = coalesce(moved.cover_path, albums.cover_path), metadata = moved.metadata
    from jsonb_to_recordset(%(albums)s::jsonb) as moved(id bigint, cover_path text, metadata jsonb)
    where albums.id = moved.id
"""
_EXCEPTIONS_SQL = """
    select overrides.track_key, overrides.override_payload
    from library.exception_overrides overrides
    where overrides.track_key = any(%(paths)s::text[]) and overrides.library_id = any(%(library_ids)s::bigint[])
"""


class PicturesSoFar(dict[str, PictureRead]):
    """What a publication read before its lock, when it may still ask for more (PicturesToRead)."""


class PicturesToRead(Exception):
    """A publication met pictures whose content decides, and holds the lock under which none is read. ``known``: those
    it has read."""

    def __init__(self, paths: Iterable[str], known: Mapping[str, PictureRead] | None) -> None:
        super().__init__("Chosen pictures must be read before this publication.")
        self.paths, self.known = tuple(paths), known or {}


def reads_moved_pictures(publish: Callable[..., _Result]) -> Callable[..., _Result]:
    """Run a publication again, once, with the pictures it asked for: they are read between the two runs, when the
    first has rolled back and let its lock go. One that meets no moved choice runs once and reads nothing."""

    @functools.wraps(publish)
    def run(*args: Any, **kwargs: Any) -> _Result:
        try:
            return publish(*args, **kwargs, moved_pictures=None)
        except PicturesToRead as asked:
            paths, known = asked.paths, asked.known
        return publish(*args, **kwargs, moved_pictures=_read_pictures(paths, known))

    return run


def pictures_of_moves(
    connection: Any, incoming: Iterable[Mapping[str, object]], known: Mapping[str, PictureRead] = {},
) -> dict[str, PictureRead]:
    """What a full scan reads before it takes the lock: the pictures that decide for the moves it knows of. Keyed
    reads of the files it will write; it publishes a whole library, so it never runs twice for a picture. ``known``:
    those it has read already."""
    files = [
        {"new_path": str(row["private_path"]), "file_volume_id": row["file_volume_id"],
         "file_object_id": str(row["file_object_id"])}
        for row in incoming if row.get("file_volume_id") is not None and row.get("file_object_id") is not None
    ]
    return pictures_of(connection, [
        _mapping(row) for start in range(0, len(files), _FILES_PER_READ) for row in connection.execute(
            _CHOSEN_MOVES_SQL, {"incoming": json.dumps(files[start:start + _FILES_PER_READ])}).fetchall()], known)


def pictures_of(
    connection: Any, moved: list[Mapping[str, Any]], known: Mapping[str, PictureRead] = {},
) -> dict[str, PictureRead]:
    """The pictures that decide for these moves, read; the caller holds no lock."""
    try:
        move_chosen_covers(connection, moved, None)
    except PicturesToRead as asked:
        return _read_pictures(asked.paths, known)
    return {}


def _read_pictures(paths: Iterable[str], known: Mapping[str, PictureRead]) -> dict[str, PictureRead]:
    found = dict(known)
    for path in paths:
        with suppress(OSError):  # unreadable, or changed meanwhile
            if path not in found:
                found[path] = read_picture(path, os.stat(path))
    return found


class MovedCovers(NamedTuple):
    """``undecided``: the moves of albums with a picture that decides and was not read. ``places``: the new place of
    each cover that moved, by its album's key and its old place. Stored entries of the album's songs may still name the
    old one: a publication that builds the album from them takes the new one, or the cover would go back."""

    undecided: tuple[Mapping[str, Any], ...] = ()
    places: Mapping[tuple[str, str], str] = {}


class AdoptedMoves(NamedTuple):
    """The new paths whose files kept their tracks, and the exception the user set on each that has one, or none
    where another song's record was: a publication read its entries before it knew the old path."""

    paths: frozenset[str] = frozenset()
    exceptions: Mapping[str, str] = {}
    covers: MovedCovers = MovedCovers()


def reported_sources(paths: Iterable[str], moves: Iterable[Mapping[str, object]]) -> dict[str, str]:
    """The old path of each new path the reported moves explain; the most specific move wins."""
    found: dict[str, str] = {}
    ordered = sorted(moves, key=lambda move: len(str(move.get("destination_path") or "")), reverse=True)
    if not ordered:
        return found
    for path in paths:
        for move in ordered:
            source, destination = str(move.get("source_path") or ""), str(move.get("destination_path") or "")
            if not source or not destination:
                continue
            if path == destination:
                found[path] = source
                break
            if move.get("is_directory") and PurePath(path).is_relative_to(destination):
                found[path] = str(PurePath(source) / PurePath(path).relative_to(destination))
                break
    return found


def repoint_track_files(
    connection: Any, moves: Iterable[Mapping[str, object]], *, moved_pictures: Mapping[str, PictureRead] | None = {},
) -> int:
    """Give each moved file's track and file rows, and the user's rows stored by its path, its new path; returns how
    many files moved. The caller holds the inventory publication lock.

    Each move names old_path and new_path, and optionally relative_path and root_id (the destination's).
    ``moved_pictures`` as in move_chosen_covers.
    """
    moved = _repoint(connection, moves)
    move_chosen_covers(connection, moved, moved_pictures)
    return len(moved)


def _repoint(connection: Any, moves: Iterable[Mapping[str, object]]) -> list[Mapping[str, Any]]:
    rows = [
        {key: (None if move.get(key) is None else str(move[key]))
         for key in ("old_path", "new_path", "relative_path", "root_id")}
        for move in moves
    ]
    if not rows:
        return []
    moved = [_mapping(row) for row in connection.execute(_REPOINT_SQL, {"moves": json.dumps(rows)}).fetchall()]
    if moved:
        from music_app.services.rule_state_postgres import apply_pending_intents

        # A rule or exception saved while a publication ran still waits under the old path: it is stored first.
        apply_pending_intents(connection)
        for statement in _CARRY_SQL:
            connection.execute(statement, _carry_params(moved))
    return moved


def _carry_params(moved: list[Mapping[str, Any]]) -> dict[str, object]:
    return {
        "moved": json.dumps([
            {key: row[key] for key in ("track_id", "library_id", "old_path", "new_path")} for row in moved]),
        "old_paths": [row["old_path"] for row in moved], "new_paths": [row["new_path"] for row in moved],
        "track_ids": [row["track_id"] for row in moved],
    }


def adopt_moved_files(
    connection: Any,
    incoming: Iterable[Mapping[str, object]],
    *,
    reported: Mapping[str, str] | None = None,
    stat: Callable[[str], os.stat_result] = os.stat,
    identity: Callable[[str, os.stat_result], tuple[int, int] | None] = file_identity,
    moved_pictures: Mapping[str, PictureRead] | None = {},
) -> AdoptedMoves:
    """Repoint the rows of files these new paths moved from.

    ``incoming`` holds the entries of the files a publication read (path, size, duration_seconds, file_volume_id,
    file_object_id); ``reported`` names the old path of those a move event explains. One indexed query when a file
    has an identity or a reported move, one stat per row found, and a second query when another file is at an old path.
    ``moved_pictures`` as in move_chosen_covers.
    """
    reported = reported or {}
    asked: dict[str, dict[str, object]] = {}
    paths_by_identity: dict[tuple[int, str], set[str]] = {}
    for entry in incoming:
        path, volume_id, object_id = str(entry.get("path") or ""), entry.get("file_volume_id"), entry.get("file_object_id")
        identified = volume_id is not None and object_id is not None
        if not path or not (identified or path in reported):
            continue
        if identified:
            paths_by_identity.setdefault((int(volume_id), str(int(object_id))), set()).add(path)
        asked[path] = {
            "private_path": path, "reported_path": reported.get(path),
            "file_volume_id": int(volume_id) if identified else None,
            "file_object_id": str(int(object_id)) if identified else None,
            "size": _whole(entry.get("size")), "seconds": _whole(entry.get("duration_seconds")),
            "same_size": identified and volume_reuses_file_ids(path),
        }
    for paths in paths_by_identity.values():
        # Two new paths of one file are links, never a move (file alias prevention decides between them).
        if len({local_path_key(path) for path in paths}) > 1:
            for path in paths - reported.keys():
                del asked[path]
    if not asked:
        return AdoptedMoves()
    found = [_mapping(row) for row in connection.execute(_MOVE_SOURCES_SQL, {
        "incoming": json.dumps([asked[path] for path in sorted(asked)]),
    }).fetchall()]
    # A present row comes before one already missing, which an earlier move may have left behind.
    present = {row["new_path"] for row in found if not row["missing"]}
    found = [row for row in found if not row["missing"] or row["new_path"] not in present]
    by_new, by_old = Counter(row["new_path"] for row in found), Counter(row["old_path"] for row in found)
    candidates = [
        row for row in found
        if by_new[row["new_path"]] == 1 and by_old[row["old_path"]] == 1 and row["track_id"] != row["own_track_id"]
    ]
    now_there = {str(row["old_path"]): _file_at(str(row["old_path"]), stat, identity) for row in candidates}
    replaced = _replaced_by_a_song(connection, candidates, now_there, asked)
    gone = [row for row in candidates if now_there[row["old_path"]] is _NOTHING and not _respelled(row)]
    reasons = missing_reasons(
        (str(row["old_path"]), str(row.get("root_id") or ""), str(row.get("root_path") or "")) for row in gone
    )
    deleted = {row["old_path"] for row, reason in zip(gone, reasons) if reason == MISSING_DELETED}
    proven = [
        row for row in candidates
        if _respelled(row) or row["old_path"] in deleted or row["old_path"] in replaced
    ]
    if not proven:
        return AdoptedMoves()
    proven, aside = _with_free_paths(connection, proven, asked)
    moved = _repoint(connection, [
        {"old_path": aside.get(row["old_path"], row["old_path"]), "new_path": row["new_path"]} for row in proven
    ])
    # The pictures' folders are the files' own, not the paths some records were set aside under.
    old_paths = {row["new_path"]: row["old_path"] for row in proven}
    covers = move_chosen_covers(
        connection, [{**row, "old_path": old_paths[row["new_path"]]} for row in moved], moved_pictures)
    left = aside.keys() - old_paths.values()
    if left:
        connection.execute(_LEFT_ASIDE_SQL, {"paths": sorted(aside[path] for path in left)})
    if not moved:
        return AdoptedMoves()
    from music_app.services.rule_state_postgres import exception_type_from_payload

    paths = frozenset(str(row["new_path"]) for row in moved)
    stored = connection.execute(_EXCEPTIONS_SQL, {
        "paths": sorted(paths), "library_ids": sorted({int(row["library_id"]) for row in moved}),
    }).fetchall()
    return AdoptedMoves(paths, {
        **{path: "" for path in paths & aside.keys()},
        **{str(row["track_key"]): exception_type_from_payload(row) for row in map(_mapping, stored)},
    }, covers)


def files_now_elsewhere(connection: Any, paths: Iterable[str]) -> dict[str, str]:
    """For files a publication finds deleted, the present path that already holds the same file under an empty record:
    the pairs a publication of the new path left apart (it could not read the old folder then, or did not look)."""
    asked = sorted(set(paths))
    rows = [_mapping(row) for row in connection.execute(_HEIRS_SQL, {"paths": asked}).fetchall()] if asked else []
    by_old, by_new = Counter(row["old_path"] for row in rows), Counter(row["new_path"] for row in rows)
    rows = [
        row for row in rows
        if by_old[row["old_path"]] == 1 and by_new[row["new_path"]] == 1 and row["old_seconds"] == row["new_seconds"]
        and (row["same_size"] or not (row["old_seconds"] is None or volume_reuses_file_ids(str(row["new_path"]))))
    ]
    with_data = _with_user_data(connection, (
        int(row[column]) for row in rows for column in ("track_id", "old_track_id")))
    _log_both_with_data(sum(1 for row in rows if {int(row["track_id"]), int(row["old_track_id"])} <= with_data))
    return {str(row["new_path"]): str(row["old_path"]) for row in rows if int(row["track_id"]) not in with_data}


def _replaced_by_a_song(
    connection: Any, rows: list[Mapping[str, Any]], now_there: Mapping[str, object], asked: Mapping[str, Mapping[str, object]],
) -> set[str]:
    """The old paths another song took over: the file there is another path's in the library, or was read by this
    publication with another length. Any other file there may be the same song saved anew, with the old file kept
    under the new name as a backup; that is no move."""
    others = {}
    for row in rows:
        there = now_there[row["old_path"]]
        if isinstance(there, tuple) and row["volume_id"] is not None and there != (int(row["volume_id"]), int(row["object_id"])):
            others[str(row["old_path"])] = (there, row)
    if not others:
        return set()
    replaced = {
        str(_mapping(row)["path"]) for row in connection.execute(_KNOWN_ELSEWHERE_SQL, {"asked": json.dumps([
            {"path": path, "volume_id": there[0], "object_id": str(there[1])} for path, (there, _row) in others.items()
        ])}).fetchall()
    }
    for path, (there, row) in others.items():
        read = asked.get(path)
        if read and (read["file_volume_id"], int(read["file_object_id"] or 0)) == there \
                and None not in (read["seconds"], row["seconds"]) and read["seconds"] != row["seconds"]:
            replaced.add(path)
    if len(others) > len(replaced):
        _LOGGER.warning(
            "%s renamed file(s) not joined with their song: an unknown file is at the old path, and it may be that song.",
            len(others) - len(replaced))
    return replaced


def _with_user_data(connection: Any, track_ids: Iterable[int]) -> set[int]:
    ids = sorted(set(track_ids))
    return {
        int(_mapping(row)["track_id"])
        for row in connection.execute(_WITH_USER_DATA_SQL, {"track_ids": ids}).fetchall()
    } if ids else set()


def _with_free_paths(
    connection: Any, rows: list[Mapping[str, Any]], asked: Mapping[str, Mapping[str, object]],
) -> tuple[list[Mapping[str, Any]], dict[str, str]]:
    """The moves whose new path is free once the record there gave way or was set aside, and where each was set."""
    occupied = [row for row in rows if row["own_track_id"] is not None]
    if not occupied:
        return rows, {}
    movers = {int(row["track_id"]) for row in rows}
    with_data = _with_user_data(connection, (
        int(track_id) for row in occupied for track_id in (row["own_track_id"], row["track_id"])))
    empty, displaced, disputed = [], [], set()
    for row in occupied:
        own = int(row["own_track_id"])
        if own in movers:
            displaced.append(row)
        elif own not in with_data:
            empty.append(own)
        elif _another_files_record(row, asked[row["new_path"]]):
            displaced.append(row)
        else:
            disputed.add(row["new_path"])
    _log_both_with_data(sum(
        1 for row in occupied if row["new_path"] in disputed and int(row["track_id"]) in with_data))
    if empty:
        connection.execute(_VACATE_SQL, {"track_ids": sorted(empty)})
        removed = _mapping(connection.execute(_REMOVE_VACATED_SQL, {"track_ids": sorted(empty)}).fetchone())["removed"]
        if int(removed) != len(empty):
            _LOGGER.warning("%s of %s replaced song record(s) stay as missing.", len(empty) - int(removed), len(empty))
    # A name beside the file's own, so the record still reads as a file missing from its folder.
    aside = {str(row["new_path"]): f"{row['new_path']}.superseded-{row['own_track_id']}" for row in displaced}
    _repoint(connection, [{"old_path": path, "new_path": to} for path, to in aside.items()])
    return [row for row in rows if row["new_path"] not in disputed], aside


def _log_both_with_data(songs: int) -> None:
    if songs:
        _LOGGER.warning("%s moved song(s) not joined: the old and the new record both carry user data.", songs)


def _another_files_record(row: Mapping[str, Any], read: Mapping[str, object]) -> bool:
    """Whether the record at the new path is known to be of another file than both the one read there and the one
    that moved."""
    if None in (row["own_volume_id"], row["volume_id"], read["file_volume_id"]):
        return False
    own = (int(row["own_volume_id"]), int(row["own_object_id"]))
    return own not in {
        (int(row["volume_id"]), int(row["object_id"])), (read["file_volume_id"], int(str(read["file_object_id"])))}


def move_chosen_covers(
    connection: Any, moved: list[Mapping[str, Any]], pictures: Mapping[str, PictureRead] | None,
) -> MovedCovers:
    """The user's chosen pictures move with their folder, whatever their names; the choice stays the user's.

    A picture there is the chosen one when its content is what was recorded with the choice: the album's cover
    revision for its cover, the listing of its folder for another picture of an ordered selection. Without a record,
    or with other content, that part of the choice stays as it is. ``pictures`` holds what was read of them before
    the lock; here only the file is confirmed to be unchanged. None raises PicturesToRead for those that decide, and
    PicturesSoFar for those it does not hold.
    """
    folders: dict[int, set[tuple[PurePath, PurePath]]] = {}
    for row in moved:
        pair = _renamed_folder(str(row["old_path"]), str(row["new_path"]))
        if pair and row["album_id"] is not None:
            folders.setdefault(int(row["album_id"]), set()).add(pair)
    if not folders:
        return MovedCovers()
    changed, unread, undecided, new_places = [], set(), set(), {}
    for album in map(_mapping, connection.execute(_CHOSEN_COVERS_SQL, {"album_ids": sorted(folders)}).fetchall()):
        pairs = sorted(folders[int(album["id"])], key=lambda pair: len(str(pair[0])), reverse=True)
        metadata = dict(album["metadata"] or {})
        selected = metadata.get("selected_covers")
        local = [str(cover.get("path")) if isinstance(cover, dict) and cover.get("kind") == "local" else ""
                 for cover in selected] if isinstance(selected, list) else []
        source = str(metadata.get("selected_local_cover_source_path") or "")
        shown = str(album["cover_path"] or "")
        # A cover shown as absent, because its songs were missed first, comes back with its picture.
        cover_path = shown or ("" if metadata.get("remote_cover_url") else absent_cover_path(metadata) or (
            (local[:1] or [""])[0] if isinstance(selected, list) else source))
        places = {path: found for path in {cover_path, source, *local}
                  if (found := _places_after_the_move(path, pairs))}
        if not places:
            continue
        revision = metadata.get("cover_revision")
        recorded = {path: revision for path in (cover_path, source, *local[:1]) if path in places and revision}
        if places.keys() - {cover_path, source, *local[:1]}:
            recorded = {**_listed_pictures(connection, int(album["id"]), places), **recorded}
        there = {}
        for path, content in recorded.items():
            if pictures is None or isinstance(pictures, PicturesSoFar) and not pictures.keys() >= {*places[path]}:
                unread.update(places[path])
                continue
            if pictures.keys().isdisjoint(places[path]):
                undecided.add(int(album["id"]))
            if (place := next((place for place in places[path] if _holds(place, content, pictures)), None)):
                there[path] = place
        if source in there:
            metadata["selected_local_cover_source_path"] = there[source]
        if any(path in there for path in local):
            metadata["selected_covers"] = [
                {**cover, "path": there[path]} if path in there and there[path] not in local else cover
                for cover, path in zip(selected, local)
            ]
        if there:
            if not shown and cover_path in there and (absent := metadata.pop("absent_cover", None)):
                metadata.update({key: absent[key] for key in ("local_cover_width", "local_cover_height") if key in absent})
            if cover_path in there:
                new_places[str(album["album_key"]), cover_path] = there[cover_path]
            changed.append({"id": album["id"], "cover_path": there.get(cover_path), "metadata": metadata})
    if unread:
        raise PicturesToRead(sorted(unread), pictures)
    if changed:
        connection.execute(_MOVE_COVERS_SQL, {"albums": json.dumps(changed)})
    return MovedCovers(tuple(row for row in moved if row["album_id"] in undecided), new_places)


def _listed_pictures(connection: Any, album_id: int, paths: Iterable[str]) -> dict[str, str]:
    from music_app.services.local_cover_inventory import root_key

    paths = sorted(paths)
    folders = sorted({root_key(folder) for path in paths for folder in PurePath(path).parents})
    return {str(row["path"]): str(row["sha256"]) for row in map(_mapping, connection.execute(
        _LISTED_PICTURES_SQL, {"album_id": album_id, "paths": paths, "folders": folders}).fetchall()) if row["sha256"]}


def _holds(path: str, content: str, pictures: Mapping[str, PictureRead]) -> bool:
    """Whether the picture read there had this content, and is still that file."""
    read = pictures.get(path)
    try:
        return read is not None and read.sha256 == content and picture_file(os.stat(path)) == read.file
    except OSError:
        return False


def _renamed_folder(old_path: str, new_path: str) -> tuple[PurePath, PurePath] | None:
    """The highest folder a move renamed or moved, before and after."""
    old, new = PurePath(old_path).parent, PurePath(new_path).parent
    while old != new and old.name and old.name == new.name:
        old, new = old.parent, new.parent
    return (old, new) if old != new else None


def _places_after_the_move(path: str, folders: Iterable[tuple[PurePath, PurePath]]) -> list[str]:
    """Where a picture may have gone with its folder: the files of its name there. What lies at its old place says
    nothing: another album's picture may be there by now, or a copy that stayed behind."""
    if not path:
        return []
    places = [new / PurePath(path).relative_to(old) for old, new in folders if PurePath(path).is_relative_to(old)]
    return [str(place) for place in places if os.path.isfile(place)]


def _respelled(row: Mapping[str, Any]) -> bool:
    """One place in another spelling, as a rename of letter case alone leaves it."""
    return local_path_key(str(row["old_path"])) == local_path_key(str(row["new_path"]))


def _whole(value: object) -> int | None:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


_NOTHING = object()


def _file_at(
    path: str, stat: Callable[[str], os.stat_result], identity: Callable[[str, os.stat_result], tuple[int, int] | None],
) -> object:
    """_NOTHING when no file is at the path, else the identity of the file there; None when it cannot be told."""
    try:
        return identity(path, stat(path))
    except (FileNotFoundError, NotADirectoryError):
        return _NOTHING
    except OSError:
        return None  # unreadable is not gone


def _mapping(row: object) -> Mapping[str, Any]:
    return row if isinstance(row, Mapping) else {str(key): row[key] for key in row.keys()}
