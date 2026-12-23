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
   new file;
5. the gone file rows are deleted, and each old path keeps naming its track for a while (a page loaded before
   plays the new file);
6. the album is published in the same transaction (details, search, gallery, indexes), and separation decided,
   by the save path Edit Tags uses;
7. Log History: the step's entry when it hands one over, and one for each loop clipped.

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


# A new path some other track already has as its key or plays: refused, never taken over.
_CONFLICTS_SQL = """
    select change.path
    from unnest(%(track_ids)s::bigint[], %(paths)s::text[]) as change(track_id, path)
    where exists (select 1 from library.local_tracks other
                  where other.library_id = %(library_id)s and other.track_key = change.path
                    and other.id <> change.track_id)
       or exists (select 1 from library.local_track_files files
                  where files.private_path = change.path and files.track_id <> change.track_id)
"""
_REKEY_SQL = """
    update library.local_tracks tracks set track_key = change.path
    from unnest(%(track_ids)s::bigint[], %(paths)s::text[]) as change(track_id, path)
    where tracks.id = change.track_id and tracks.library_id = %(library_id)s
      and tracks.track_key is distinct from change.path
"""
_DROP_SEGMENTS_SQL = "delete from library.cue_track_segments where track_id = any(%(track_ids)s::bigint[])"
# Loops of these tracks on a gone file: rebased by the song's start there, clipped at its end, on the new file.
_REBASE_LOOPS_SQL = """
    with change(track_id, path, offset_seconds) as (
      select * from unnest(%(track_ids)s::bigint[], %(paths)s::text[], %(offsets)s::numeric[])
    ), rebased as (
      select loops.id, change.path,
             greatest(loops.start_seconds - change.offset_seconds, 0) as start_seconds,
             case when tracks.duration_seconds is null then loops.end_seconds - change.offset_seconds
                  else least(loops.end_seconds - change.offset_seconds, tracks.duration_seconds) end as end_seconds,
             tracks.duration_seconds is not null
               and loops.end_seconds - change.offset_seconds > tracks.duration_seconds as clipped,
             tracks.title
      from app.saved_loops loops
      join change on change.track_id = loops.track_id
      join library.local_tracks tracks on tracks.id = change.track_id
      where loops.track_id = any(%(track_ids)s::bigint[]) and loops.source_private_path = any(%(gone)s::text[])
    )
    update app.saved_loops loops
    set source_private_path = rebased.path, start_seconds = rebased.start_seconds,
        end_seconds = rebased.end_seconds, updated_at = now()
    from rebased where loops.id = rebased.id and rebased.end_seconds > rebased.start_seconds
    returning rebased.clipped, rebased.title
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
    clipped = []
    if gone:
        rebased = connection.execute(_REBASE_LOOPS_SQL, {
            **keyed, "offsets": [float(offset) for _track_id, _path, offset in change.tracks], "gone": gone,
        }).fetchall()
        clipped = [_value(row, "title", 1) for row in rebased if _value(row, "clipped", 0)]
        connection.execute(_DELETE_GONE_SQL, {"gone": gone})
    record_moved_paths(connection, library_id, {
        str(move["old_path"]): int(move["track_id"]) for move in change.moves if move.get("track_id") is not None})
    moved_paths = {str(move[key]) for move in change.moves for key in ("old_path", "new_path")}
    publication = publish_affected_relation_projection_or_defer(
        connection, album_ids=set() if change.album_id is None else {int(change.album_id)},
        track_paths=set(paths) | set(gone) | moved_paths, reason="file_change", config=config)
    entries = [{"action": change.action, "event_type": "file_change", "source": "library", "level": "info",
                "message": change.message}] if change.message else []
    entries += [{"action": "Loop clipped", "event_type": "loop_clipped", "source": "library", "level": "info",
                 "message": f"A loop of {title} ended after the song and was clipped at its end."}
                for title in clipped]
    if entries:
        append_many(connection, library_id, entries)
    return {"moved": moved, "tracks": len(track_ids), "files": len(rows), "gone": len(gone),
            "loops_clipped": len(clipped),
            "publication": publication}


def _value(row: object, key: str, index: int) -> object:
    return row[key] if isinstance(row, Mapping) else row[index]
