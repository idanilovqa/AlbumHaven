"""A moved file keeps its track: its indexed row takes the new path instead of staying behind as missing.

A publication (full scan, scan batch, watcher, in-app move) may read a new path of a file the library knows. Before
anything is written, that file's row and its track take the new path, so the track keeps its id and everything on
it, and the rows the user's data stores by path (_CARRY_SQL) and the album's chosen pictures take it too. The
publication then moves the track to the album its tags give, and retires an album the move emptied
(empty_local_album_retirement carries its ratings). No missing row is left behind.

The proof, always with the old path gone (its folder readable, the file deleted from it):

* the watcher or the app reported the move, or
* exactly one row holds the new file's stored identity (volume and file ID, migration 0358) and its length. Where
  a file ID can be given to another file later (not on Windows), the size must be the same too.

A record the new path got first gives way when nothing of the user's is on it. When both records carry user data,
neither is touched, and one log line says how many.

Anything short of that proof leaves the new file new and the old row to the missing marks, as before: a file
without an identity (a volume without file IDs, a copy to another volume), an identity two new paths or two
present rows share (hard links, files indexed twice), an old path still present, or one whose folder or drive
cannot be read (unreachable is never deleted).
"""

from __future__ import annotations

import json
import logging
import os
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path, PurePath
from typing import Any, NamedTuple

from music_app.services.file_lock_keys import local_path_key
from music_app.services.library_reachability import MISSING_DELETED, missing_reasons

_LOGGER = logging.getLogger("music_app")

# The rows each new path may have moved from: the row at the path a move reported, else the rows holding the file's
# identity under another path. With each, the record the new path already has. Every lookup is by key.
_MOVE_SOURCES_SQL = """
    with incoming as materialized (
      select * from jsonb_to_recordset(%(incoming)s::jsonb) as incoming(
        private_path text, reported_path text, file_volume_id bigint, file_object_id numeric, size bigint, seconds integer)
    ), found as (
      select incoming.private_path as new_path, files.id, files.track_id, files.private_path as old_path,
        files.scan_cache_stale, files.library_root_id, files.metadata ->> 'library_root_id' as entry_root_id
      from incoming
      cross join lateral (
        select held.* from library.local_track_files held where held.private_path = incoming.reported_path offset 0
      ) as files
      union all
      select incoming.private_path, files.id, files.track_id, files.private_path,
        files.scan_cache_stale, files.library_root_id, files.metadata ->> 'library_root_id'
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
        and (not %(same_size)s or files.file_size_bytes is not distinct from incoming.size)
    )
    select found.new_path, found.old_path, found.track_id, found.scan_cache_stale as missing,
      coalesce(nullif(roots.metadata ->> 'root_id', ''), found.entry_root_id) as root_id, roots.root_path,
      (select own.track_id from library.local_track_files own where own.private_path = found.new_path limit 1) as own_track_id
    from found
    left join library.library_roots roots on roots.id = found.library_root_id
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
# One row per account, or per library, and path.
_UNIQUE_BY = {
    "app.track_preferences": "account_id",
    "integration.lastfm_loved_tracks": "account_id",
    "library.exception_overrides": "library_id",
}


# These statements name their paths as an array beside the join, and look a second row up through a limit: either
# keeps the planner on the path's index, however large the table is and however fresh its statistics.
_AT_OLD_PATH = "kept.track_key = any(%(old_paths)s::text[]) and kept.track_key = moved.old_path"


def _same_library(table: str, row: str) -> str:
    if table == "library.exception_overrides":  # never null there, and its index starts with it
        return f"{row}.library_id = moved.library_id"
    return f"coalesce({row}.library_id, moved.library_id) = moved.library_id"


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
        where aside.track_key = any(%(new_paths)s::text[]) and aside.track_key = moved.new_path
          and {_same_library(table, "aside")}
          and (select true from {table} own where own.track_key = moved.old_path and own.{owner} = aside.{owner}
               and {_same_library(table, "own")} limit 1)""",
        f"""with {_MOVED}
        update {table} kept set track_key = moved.new_path, track_id = coalesce(kept.track_id, moved.track_id)
        from moved
        where {_AT_OLD_PATH} and {_same_library(table, "kept")}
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
      from moved where {_AT_OLD_PATH} and {_same_library("integration", "kept")}""",
    f"""with {_MOVED}
      update integration.pending_scrobbles kept
      set track_key = moved.new_path, track_id = coalesce(kept.track_id, moved.track_id),
          payload = {_payload_with_new_path("kept.payload")}
      from moved where {_AT_OLD_PATH} and {_same_library("integration", "kept")}""",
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
_REMOVE_VACATED_SQL = """
    select coalesce(sum(removed.removed_track_count), 0) as removed
    from unnest(%(track_ids)s::bigint[]) as vacated(track_id)
    cross join lateral library.remove_deleted_loose_track(vacated.track_id) as removed
"""

_CHOSEN_COVERS_SQL = """
    select id, cover_path, metadata from library.local_albums
    where id = any(%(album_ids)s::bigint[])
      and (metadata ->> 'cover_selection_origin' = 'user' or jsonb_typeof(metadata -> 'selected_covers') = 'array')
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


class AdoptedMoves(NamedTuple):
    """The new paths whose files kept their tracks, and the exception the user set on each that has one: a
    publication read its entries before it knew the old path, so they do not show it."""

    paths: frozenset[str] = frozenset()
    exceptions: Mapping[str, str] = {}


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


def repoint_track_files(connection: Any, moves: Iterable[Mapping[str, object]]) -> int:
    """Give each moved file's track and file rows, and the user's rows stored by its path, its new path; returns how
    many files moved. The caller holds the inventory publication lock.

    Each move names old_path and new_path, and optionally relative_path and root_id (the destination's).
    """
    return len(_repoint(connection, moves))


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
        _move_chosen_covers(connection, moved)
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
    stat: Callable[[str], object] = os.stat,
    file_ids_are_reused: bool = os.name != "nt",
) -> AdoptedMoves:
    """Repoint the rows of files these new paths moved from.

    ``incoming`` holds the entries of the files a publication read (path, size, duration_seconds, file_volume_id,
    file_object_id); ``reported`` names the old path of those a move event explains. One indexed query when a file
    has an identity or a reported move, and one stat per row found.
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
        }
    for paths in paths_by_identity.values():
        # Two new paths of one file are links, never a move (file alias prevention decides between them).
        if len({local_path_key(path) for path in paths}) > 1:
            for path in paths - reported.keys():
                del asked[path]
    if not asked:
        return AdoptedMoves()
    found = [_mapping(row) for row in connection.execute(_MOVE_SOURCES_SQL, {
        "incoming": json.dumps([asked[path] for path in sorted(asked)]), "same_size": file_ids_are_reused,
    }).fetchall()]
    # A present row comes before one already missing, which an earlier move may have left behind.
    present = {row["new_path"] for row in found if not row["missing"]}
    found = [row for row in found if not row["missing"] or row["new_path"] not in present]
    by_new, by_old = Counter(row["new_path"] for row in found), Counter(row["old_path"] for row in found)
    candidates = [
        row for row in found
        if by_new[row["new_path"]] == 1 and by_old[row["old_path"]] == 1 and row["track_id"] != row["own_track_id"]
        and (_respelled(row) or _gone(str(row["old_path"]), stat))
    ]
    if not candidates:
        return AdoptedMoves()
    reasons = missing_reasons(
        (str(row["old_path"]), str(row.get("root_id") or ""), str(row.get("root_path") or "")) for row in candidates
    )
    proven = _without_occupied_paths(connection, [
        row for row, reason in zip(candidates, reasons) if reason == MISSING_DELETED or _respelled(row)
    ])
    moved = _repoint(connection, [{"old_path": row["old_path"], "new_path": row["new_path"]} for row in proven])
    if not moved:
        return AdoptedMoves()
    from music_app.services.rule_state_postgres import exception_type_from_payload

    paths = frozenset(str(row["new_path"]) for row in moved)
    stored = connection.execute(_EXCEPTIONS_SQL, {
        "paths": sorted(paths), "library_ids": sorted({int(row["library_id"]) for row in moved}),
    }).fetchall()
    return AdoptedMoves(paths, {
        str(row["track_key"]): exception_type_from_payload(row) for row in map(_mapping, stored)
    })


def _without_occupied_paths(connection: Any, rows: list[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The moves whose new path is free, once each empty record there has given way."""
    occupied = {int(row["own_track_id"]): row for row in rows if row["own_track_id"] is not None}
    if not occupied:
        return rows
    both = [*occupied, *(int(row["track_id"]) for row in occupied.values())]
    with_data = {
        int(_mapping(row)["track_id"])
        for row in connection.execute(_WITH_USER_DATA_SQL, {"track_ids": both}).fetchall()
    }
    empty = sorted(occupied.keys() - with_data)
    if empty:
        connection.execute(_VACATE_SQL, {"track_ids": empty})
        removed = _mapping(connection.execute(_REMOVE_VACATED_SQL, {"track_ids": empty}).fetchone())["removed"]
        if int(removed) != len(empty):
            _LOGGER.warning("%s of %s replaced song record(s) stay as missing.", len(empty) - int(removed), len(empty))
    disputed = sum(1 for own, row in occupied.items() if own in with_data and int(row["track_id"]) in with_data)
    if disputed:
        _LOGGER.warning("%s moved song(s) not joined: the old and the new record both carry user data.", disputed)
    return [row for row in rows if row["own_track_id"] is None or int(row["own_track_id"]) in empty]


def _move_chosen_covers(connection: Any, moved: list[Mapping[str, Any]]) -> None:
    """The user's chosen pictures move with their folder, whatever their names; the choice stays the user's."""
    folders: dict[int, set[tuple[PurePath, PurePath]]] = {}
    for row in moved:
        pair = _renamed_folder(str(row["old_path"]), str(row["new_path"]))
        if pair and row["album_id"] is not None:
            folders.setdefault(int(row["album_id"]), set()).add(pair)
    if not folders:
        return
    changed = []
    for album in map(_mapping, connection.execute(_CHOSEN_COVERS_SQL, {"album_ids": sorted(folders)}).fetchall()):
        pairs = sorted(folders[int(album["id"])], key=lambda pair: len(str(pair[0])), reverse=True)
        metadata = dict(album["metadata"] or {})
        cover_path = _moved_picture(album["cover_path"], pairs)
        source = _moved_picture(metadata.get("selected_local_cover_source_path"), pairs)
        if source:
            metadata["selected_local_cover_source_path"] = source
        if isinstance(metadata.get("selected_covers"), list):
            metadata["selected_covers"] = [
                {**cover, "path": there}
                if isinstance(cover, dict) and cover.get("kind") == "local"
                and (there := _moved_picture(cover.get("path"), pairs)) else cover
                for cover in metadata["selected_covers"]
            ]
        if cover_path or metadata != album["metadata"]:
            changed.append({"id": album["id"], "cover_path": cover_path, "metadata": metadata})
    if changed:
        connection.execute(_MOVE_COVERS_SQL, {"albums": json.dumps(changed)})


def _renamed_folder(old_path: str, new_path: str) -> tuple[PurePath, PurePath] | None:
    """The highest folder a move renamed or moved, before and after."""
    old, new = PurePath(old_path).parent, PurePath(new_path).parent
    while old != new and old.name and old.name == new.name:
        old, new = old.parent, new.parent
    return (old, new) if old != new else None


def _moved_picture(value: object, folders: Iterable[tuple[PurePath, PurePath]]) -> str | None:
    """Where a picture went with its folder, when it is there and no longer at its old place."""
    text = str(value or "").strip()
    if not text or os.path.lexists(text):
        return None
    for old, new in folders:
        if PurePath(text).is_relative_to(old):
            moved = Path(new / PurePath(text).relative_to(old))
            if moved.is_file():
                return str(moved)
    return None


def _respelled(row: Mapping[str, Any]) -> bool:
    """One place in another spelling, as a rename of letter case alone leaves it."""
    return local_path_key(str(row["old_path"])) == local_path_key(str(row["new_path"]))


def _whole(value: object) -> int | None:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _gone(path: str, stat: Callable[[str], object]) -> bool:
    try:
        stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        pass  # unreadable is not gone
    return False


def _mapping(row: object) -> Mapping[str, Any]:
    return row if isinstance(row, Mapping) else {str(key): row[key] for key in row.keys()}
