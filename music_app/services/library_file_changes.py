"""One call publishes a file change of the app's own in the step's transaction: a move or rename, a split of an
image into its songs, a conversion, a CUE sheet step.

The step hands over what it read from the files it wrote (``FileChange``): the files it moved (their rows take
the new paths, keeping their ids and everything measured on them), or the new files, each with the scan entry the
step read from it after writing, the existing track each new file now plays, and the paths whose file rows go.
In the caller's transaction, which holds the inventory publication lock and reads, probes or hashes no file:

0. a moved file's row and track take its new path (moved_track_files.repoint_track_files);
1. each track of a new file takes its new file's path as its key; the 0468 trigger carries everything stored by the old key
   (ratings, loves, plays, Rules entries);
2. the new file rows are written onto those tracks, carrying their scan entries, so a later scan or watcher pass
   finds nothing to change;
3. a track's CUE segment goes (it now plays a file of its own);
4. its loops on the old file are rebased by the song's start in that file and clipped at its end, and follow the
   new file; a loop wholly outside its song is kept with its times and no file, and logged;
5. the gone file rows are deleted, and each old path keeps naming a track for a while: a moved or converted
   file's old path its own track, and a split image's path the song that starts it (a page loaded before that
   asks for the image plays that song; its other songs are found by their tracks);
6. the album is published in the same transaction (details, search, gallery, indexes), and separation decided,
   by the save path Edit Tags uses;
7. Log History: the step's entry when it hands one over, and one for each loop clipped or kept outside its song.

Nothing here is library-wide: every statement is keyed by the change's tracks, paths and album.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


class FileChangeConflict(RuntimeError):
    """A new path is already another track's key or file: the step must not take it over."""


@dataclass(frozen=True)
class FileChange:
    """``files``: each new file's scan entry (the step's own read after writing; its "path" is the file's path).
    ``tracks``: (track id, new path, the song's start in the old file in seconds; 0 for a whole file).
    ``gone``: the paths whose file rows go (the image, the original).
    ``moves``: moved or renamed files, each {old_path, new_path, relative_path, root_id, track_id}.
    ``album_id``: the album a split or conversion keeps; moved files' albums are found by their paths.
    ``message``: the step's Log History entry, when the step does not write its own."""

    action: str
    album_id: int | None = None
    moves: tuple[Mapping[str, object], ...] = ()
    files: tuple[Mapping[str, object], ...] = ()
    tracks: tuple[tuple[int, str, float], ...] = ()
    gone: tuple[str, ...] = ()
    message: str = ""


# A new path some other track already has as its key or plays: refused, never taken over. Each path is looked up
# by key, as a value (is not null): the planner answers an exists() over an unnest by reading every row.
_CONFLICTS_SQL = """
    select change.path
    from unnest(%(track_ids)s::bigint[], %(paths)s::text[]) as change(track_id, path)
    where (select true from library.local_tracks other
           where other.library_id = %(library_id)s and other.track_key = change.path and other.id <> change.track_id
           limit 1) is not null
       or (select true from library.local_track_files files
           where files.private_path = change.path and files.track_id <> change.track_id limit 1) is not null
"""
# The tracks by their ids (an index scan on the array), then each joined to its path.
_REKEY_SQL = """
    update library.local_tracks tracks set track_key = change.path
    from unnest(%(track_ids)s::bigint[], %(paths)s::text[]) as change(track_id, path)
    where tracks.id = any(%(track_ids)s::bigint[]) and tracks.id = change.track_id
      and tracks.library_id = %(library_id)s and tracks.track_key is distinct from change.path
"""
# The tracks a gone file's row played: its path names the track of this change it held, else (an image whose
# row held another track) the change's song that starts the file.
_GONE_TRACKS_SQL = """
    select files.private_path, files.track_id from library.local_track_files files
    where files.private_path = any(%(gone)s::text[])
"""
_DROP_SEGMENTS_SQL = "delete from library.cue_track_segments where track_id = any(%(track_ids)s::bigint[])"
# Loops of these tracks on a gone file: rebased by the song's start there, clipped at its end, on the new file.
# A loop wholly outside its song (it ends before the song starts, or starts after it ends) is kept with its
# times and no file, noted in its metadata and logged; it is never deleted.
_REBASE_LOOPS_SQL = """
    with change(track_id, path, offset_seconds) as (
      select * from unnest(%(track_ids)s::bigint[], %(paths)s::text[], %(offsets)s::numeric[])
    ), rebased as (
      select loops.id, change.path, change.offset_seconds,
             greatest(loops.start_seconds - change.offset_seconds, 0) as start_seconds,
             case when tracks.duration_seconds is null then loops.end_seconds - change.offset_seconds
                  else least(loops.end_seconds - change.offset_seconds, tracks.duration_seconds) end as end_seconds,
             tracks.duration_seconds is not null
               and loops.end_seconds - change.offset_seconds > tracks.duration_seconds as clipped,
             tracks.title
      from app.saved_loops loops
      join change on change.track_id = loops.track_id
      join library.local_tracks tracks on tracks.id = change.track_id and tracks.id = any(%(track_ids)s::bigint[])
      where loops.track_id = any(%(track_ids)s::bigint[]) and loops.source_private_path = any(%(gone)s::text[])
    ), decided as (
      select rebased.*, rebased.end_seconds > rebased.start_seconds as inside from rebased
    )
    update app.saved_loops loops
    set source_private_path = case when decided.inside then decided.path end,
        start_seconds = case when decided.inside then decided.start_seconds else loops.start_seconds end,
        end_seconds = case when decided.inside then decided.end_seconds else loops.end_seconds end,
        metadata = case when decided.inside then loops.metadata
                        else loops.metadata || jsonb_build_object('outside_song', jsonb_build_object(
                          'song_start_seconds', decided.offset_seconds, 'noted_at', now())) end,
        updated_at = now()
    from decided where loops.id = decided.id
    returning decided.inside and decided.clipped as clipped, not decided.inside as outside, decided.title
"""
_DELETE_GONE_SQL = "delete from library.local_track_files where private_path = any(%(gone)s::text[])"


def apply_file_change(connection: Any, library_id: int, change: FileChange, *, config=None) -> dict[str, object]:
    """Publish ``change`` in the caller's transaction (see the module); returns what it did. The caller holds the
    inventory publication lock and commits."""
    from music_app.services.log_history_postgres import append_many
    from music_app.services.moved_track_files import repoint_track_files
    from music_app.services.musicbrainz_file_steps import record_moved_paths
    from music_app.services.scan_cache_persistence import (
        _execute_set_based_batches, _upsert_local_track_file_sql, file_row_for_entry)
    from music_app.services.scoped_relation_projection import publish_affected_relation_projection_or_defer

    from music_app.services.relation_projection_postgres import relation_projection_advisory_lock_sql

    library_id = int(library_id)
    # The publication below needs both locks; the caller holds the inventory lock, taken first as everywhere.
    connection.execute(relation_projection_advisory_lock_sql())
    moved = repoint_track_files(connection, change.moves) if change.moves else 0
    track_ids = [int(track_id) for track_id, _path, _offset in change.tracks]
    paths = [str(path) for _track_id, path, _offset in change.tracks]
    keyed = {"library_id": library_id, "track_ids": track_ids, "paths": paths}
    rows = [file_row_for_entry(str(entry["path"]), entry) for entry in change.files]
    if track_ids:
        conflicts = connection.execute(_CONFLICTS_SQL, keyed).fetchall()
        if conflicts:
            raise FileChangeConflict(f"{len(conflicts)} new file(s) already belong to another track.")
        connection.execute(_REKEY_SQL, keyed)
        _execute_set_based_batches(connection, _upsert_local_track_file_sql(), rows)
        connection.execute(_DROP_SEGMENTS_SQL, keyed)
    gone = sorted({str(path) for path in change.gone} - set(paths))
    clipped, outside = [], []
    named = {str(move["old_path"]): int(move["track_id"]) for move in change.moves if move.get("track_id") is not None}
    if gone:
        named.update(_old_paths_named(connection, gone, change.tracks))
        rebased = connection.execute(_REBASE_LOOPS_SQL, {
            **keyed, "offsets": [float(offset) for _track_id, _path, offset in change.tracks], "gone": gone,
        }).fetchall()
        clipped = [_value(row, "title", 2) for row in rebased if _value(row, "clipped", 0)]
        outside = [_value(row, "title", 2) for row in rebased if _value(row, "outside", 1)]
        connection.execute(_DELETE_GONE_SQL, {"gone": gone})
    record_moved_paths(connection, library_id, named)
    moved_paths = {str(move[key]) for move in change.moves for key in ("old_path", "new_path")}
    publication = publish_affected_relation_projection_or_defer(
        connection, album_ids=set() if change.album_id is None else {int(change.album_id)},
        track_paths=set(paths) | set(gone) | moved_paths, reason="file_change", config=config)
    entries = [{"action": change.action, "event_type": "file_change", "source": "library", "level": "info",
                "message": change.message}] if change.message else []
    entries += [{"action": "Loop clipped", "event_type": "loop_clipped", "source": "library", "level": "info",
                 "message": f"A loop of {title} ended after the song and was clipped at its end."}
                for title in clipped]
    entries += [{"action": "Loop kept", "event_type": "loop_outside_song", "source": "library", "level": "warning",
                 "message": f"A loop of {title} lies outside the song in its own file; it is kept, without a file."}
                for title in outside]
    if entries:
        append_many(connection, library_id, entries)
    return {"moved": moved, "tracks": len(track_ids), "files": len(rows), "gone": len(gone),
            "loops_clipped": len(clipped), "loops_outside": len(outside),
            "publication": publication}


def _old_paths_named(connection: Any, gone: list[str], tracks) -> dict[str, int]:
    """Which track each gone path names from now on (see _GONE_TRACKS_SQL): in a conversion, one file for one
    track, the track it held; in a split, the song that starts the old file, so a page loaded before plays it."""
    ids = {int(track_id) for track_id, _path, _offset in tracks}
    first = min(tracks, key=lambda track: float(track[2]))[0] if tracks else None
    named = {}
    for row in connection.execute(_GONE_TRACKS_SQL, {"gone": gone}).fetchall():
        path, track_id = str(_value(row, "private_path", 0)), _value(row, "track_id", 1)
        if len(tracks) == len(gone) and track_id is not None and int(track_id) in ids:
            named[path] = int(track_id)
        elif first is not None:
            named[path] = int(first)
    return named


def _value(row: object, key: str, index: int) -> object:
    return row[key] if isinstance(row, Mapping) else row[index]
