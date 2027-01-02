"""A moved file keeps its track: its indexed row takes the new path instead of staying behind as missing.

A publication (full scan, scan batch, watcher, in-app move) that reads a new file whose stored identity (volume
and file ID, migration 0358) exactly one indexed row under another path holds, while that path is gone (its
folder readable, the file deleted from it), found the same file moved. Before anything is written, that row and its
track take the new path, so the track keeps its id and everything on it (plays, loops, MusicBrainz links). The
publication then moves the track to the album its tags give, and retires an album the move emptied
(empty_local_album_retirement carries its ratings). No missing row is left behind.

Anything short of that proof leaves the new file new and the old row to the missing marks, as before: a file
without an identity (a volume without file IDs, a copy to another volume), an identity two new paths or two
indexed rows share (hard links, files indexed twice), an old path still present, or one whose folder or drive
cannot be read (unreachable is never deleted).
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from music_app.services.file_lock_keys import local_path_key
from music_app.services.library_reachability import MISSING_DELETED, missing_reasons

# Indexed rows holding one of the incoming identities under another path, for new paths that have no row.
_MOVE_SOURCES_SQL = """
    select incoming.private_path as new_path, files.private_path as old_path,
      coalesce(nullif(roots.metadata ->> 'root_id', ''), files.metadata ->> 'library_root_id') as root_id,
      roots.root_path,
      count(*) over (partition by incoming.private_path) as holders
    from jsonb_to_recordset(%(incoming)s::jsonb)
      as incoming(private_path text, file_volume_id bigint, file_object_id numeric)
    join library.local_track_files files
      on files.file_volume_id = incoming.file_volume_id
     and files.file_object_id = incoming.file_object_id
     and library.local_path_key(files.private_path) <> library.local_path_key(incoming.private_path)
    left join library.library_roots roots on roots.id = files.library_root_id
    where (select true from library.local_track_files own where own.private_path = incoming.private_path limit 1) is null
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
      select track.id, moved.old_path, moved.new_path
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
    -- A saved answer about a song's artist that the comparison has not applied yet (musicbrainz_tag_edit_choice)
    -- names its file by path: it follows the file, or the choice would be lost.
    answered as (
      update library.tag_edit_intents intent
         set changes = (
           select jsonb_agg(change || jsonb_build_object('path', coalesce(
             (select keyed.new_path from keyed where keyed.old_path = change ->> 'path' limit 1), change ->> 'path'))
             order by position)
           from jsonb_array_elements(intent.changes) with ordinality as held(change, position))
       where intent.changes @> '[{"song_artist_answer": "waiting"}]' and intent.status = 'completed'
         and exists (select 1 from jsonb_array_elements(intent.changes) as held(change)
                     join keyed on keyed.old_path = change ->> 'path')
      returning intent.id
    ),
    tracks as (
      update library.local_tracks
         set track_key = keyed.new_path
        from keyed
       where library.local_tracks.id = any(array(select id from keyed))
         and library.local_tracks.id = keyed.id
         -- The answers first, as the comparison takes them: an answer, then its songs.
         and (select count(*) from answered) >= 0
      returning library.local_tracks.id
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
      from moved
     where files.private_path = moved.old_path
       and files.track_id in (select id from tracks)
"""


def repoint_track_files(connection: Any, moves: Iterable[Mapping[str, object]]) -> int:
    """Give each moved file's track and file rows its new path; returns how many files moved.

    Each move names old_path and new_path, and optionally relative_path and root_id (the destination's).
    """
    rows = [
        {key: (None if move.get(key) is None else str(move[key]))
         for key in ("old_path", "new_path", "relative_path", "root_id")}
        for move in moves
    ]
    if not rows:
        return 0
    return connection.execute(_REPOINT_SQL, {"moves": json.dumps(rows)}).rowcount


def adopt_moved_files(
    connection: Any,
    incoming: Iterable[tuple[str, object, object]],
    *,
    stat: Callable[[str], object] = os.stat,
) -> int:
    """Repoint the rows of files these new paths moved from; returns how many files moved.

    ``incoming`` holds (path, volume id, object id) of the files a publication read; only those with an identity
    count. One indexed query when any has one, and one stat per row found holding an identity under another path.
    """
    paths_by_identity: dict[tuple[int, str], set[str]] = {}
    for path, volume_id, object_id in incoming:
        if volume_id is not None and object_id is not None and str(path):
            paths_by_identity.setdefault((int(volume_id), str(int(object_id))), set()).add(str(path))
    # Two new paths of one file are links, never a move (file alias prevention decides between them).
    single = {
        identity: next(iter(paths)) for identity, paths in paths_by_identity.items()
        if len({local_path_key(path) for path in paths}) == 1
    }
    if not single:
        return 0
    sources = connection.execute(_MOVE_SOURCES_SQL, {"incoming": json.dumps([
        {"private_path": path, "file_volume_id": volume_id, "file_object_id": object_id}
        for (volume_id, object_id), path in sorted(single.items(), key=lambda item: item[1])
    ])}).fetchall()
    candidates = [
        row for row in map(_mapping, sources)
        # One holder only: a file indexed twice already is ambiguous.
        if int(row["holders"]) == 1 and _gone(str(row["old_path"]), stat)
    ]
    if not candidates:
        return 0
    reasons = missing_reasons(
        (str(row["old_path"]), str(row.get("root_id") or ""), str(row.get("root_path") or "")) for row in candidates
    )
    return repoint_track_files(connection, [
        {"old_path": row["old_path"], "new_path": row["new_path"]}
        for row, reason in zip(candidates, reasons) if reason == MISSING_DELETED
    ])


def _gone(path: str, stat: Callable[[str], object]) -> bool:
    try:
        stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        pass  # unreadable is not gone
    return False


def _mapping(row: object) -> Mapping[str, object]:
    return row if isinstance(row, Mapping) else {str(key): row[key] for key in row.keys()}
