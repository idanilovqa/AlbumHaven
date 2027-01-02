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

from collections.abc import Iterable, Mapping, Sequence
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
    ``message``: the step's Log History entry, when the step does not write its own.
    ``step_id``: the step whose handoff (``hand_off``) this applies: its 'new' rows go, and its gone paths are
    handed off as 'original' until ``release_originals``."""

    action: str
    album_id: int | None = None
    moves: tuple[Mapping[str, object], ...] = ()
    files: tuple[Mapping[str, object], ...] = ()
    tracks: tuple[tuple[int, str, float], ...] = ()
    gone: tuple[str, ...] = ()
    message: str = ""
    step_id: int | None = None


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
    select files.private_path, files.track_id, files.id from library.local_track_files files
    where files.private_path = any(%(gone)s::text[])
"""
# The album's other files as scans stored them: the label a scan gives a file depends on its album's files.
_ALBUM_ENTRIES_SQL = """
    select files.private_path, files.metadata #> '{scan_cache,file_entry}' as entry
    from library.local_tracks tracks
    join library.local_track_files files on files.track_id = tracks.id
    where tracks.album_id = %(album_id)s and not (files.private_path = any(%(gone)s::text[]))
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
# A gone file's row. Its track takes one of the change's new files (a conversion), or it has none: the row is
# deleted. Its track takes none (a split's original belongs to the whole-file track, which none of the songs is):
# the row stays, marked stale as a scan marks a file that went, so readers of live files leave that track out
# instead of counting a track with no file at all.
_RETIRE_GONE_SQL = """
    with gone as (
      select files.id, files.track_id from library.local_track_files files
      where files.private_path = any(%(gone)s::text[])
    ), kept as (
      update library.local_track_files files
      set metadata = jsonb_set(
            coalesce(files.metadata, '{}'::jsonb), '{scan_cache}',
            coalesce(files.metadata -> 'scan_cache', '{}'::jsonb) || jsonb_build_object(
              'stale', true,
              'stale_marked_at', coalesce(files.metadata #>> '{scan_cache,stale_marked_at}', now()::text),
              'missing_reason', 'deleted', 'missing_checked_at', now()::text),
            true)
      from gone
      where files.id = gone.id
        and not (gone.track_id is null or gone.track_id = any(%(track_ids)s::bigint[]))
    )
    delete from library.local_track_files files using gone
    where files.id = gone.id and (gone.track_id is null or gone.track_id = any(%(track_ids)s::bigint[]))
"""

# The songs being played in the library: one row per account's live claim (app.playback_claims, a 30 s lease).
_PLAYING_SQL = """
    select track ->> 'playbackRef' as playback_ref from app.playback_claims
    where library_id = %(library_id)s and expires_at > now()
"""
# Which of the originals those files and CUE media sources are, by path key.
_PLAYING_ORIGINALS_SQL = """
    select files.private_path as path from library.local_track_files files
    where files.id = any(%(file_ids)s::bigint[])
      and library.local_path_key(files.private_path) = any(%(keys)s::text[])
    union
    select sources.private_path from library.cue_media_sources sources
    where sources.id = any(%(source_ids)s::bigint[]) and sources.library_id = %(library_id)s
      and library.local_path_key(sources.private_path) = any(%(keys)s::text[])
"""

# The handoff (0468, library.track_file_handoffs), keyed by library and path, and by step.
_HAND_OFF_SQL = """
    insert into library.track_file_handoffs (library_id, path_key, path, kind, step_id, album_id, track_id,
                                             offset_seconds, original_path)
    select %(library_id)s, library.local_path_key(handed.path), handed.path, 'new', %(step_id)s, %(album_id)s,
           handed.track_id, handed.offset_seconds, handed.original_path
    from unnest(%(track_ids)s::bigint[], %(paths)s::text[], %(offsets)s::numeric[], %(originals)s::text[])
      as handed(track_id, path, offset_seconds, original_path)
    on conflict (library_id, path_key) do update
      set path = excluded.path, album_id = excluded.album_id, track_id = excluded.track_id,
          offset_seconds = excluded.offset_seconds, original_path = excluded.original_path, proven = false,
          created_at = now()
      where track_file_handoffs.kind = 'new' and track_file_handoffs.step_id = excluded.step_id
"""
_PROVE_SQL = """
    update library.track_file_handoffs set proven = true
    where library_id = %(library_id)s and step_id = %(step_id)s and kind = 'new'
"""
_ORIGINALS_SQL = """
    insert into library.track_file_handoffs (library_id, path_key, path, kind, step_id, album_id)
    select %(library_id)s, library.local_path_key(gone.path), gone.path, 'original', %(step_id)s, %(album_id)s
    from unnest(%(gone)s::text[]) as gone(path)
    on conflict (library_id, path_key) do update
      set kind = 'original', step_id = excluded.step_id, album_id = excluded.album_id, track_id = null,
          offset_seconds = 0, original_path = null, proven = false, created_at = now()
"""
# The step's 'new' rows: taken over by its apply, or released when it failed or its recovery took its written
# files away, so scans read its paths again.
_RELEASE_STEP_SQL = """
    delete from library.track_file_handoffs
    where library_id = %(library_id)s and step_id = %(step_id)s and kind = 'new'
"""
_RELEASE_SQL = """
    delete from library.track_file_handoffs
    where library_id = %(library_id)s and step_id = %(step_id)s and kind = 'original'
"""
_IGNORES_SQL = """
    select 1 from library.track_file_handoffs
    where library_id = %(library_id)s and step_id = %(step_id)s and kind = 'original' limit 1
"""
_STEP_SQL = """
    select path, album_id, track_id, offset_seconds, original_path, proven from library.track_file_handoffs
    where library_id = %(library_id)s and step_id = %(step_id)s and kind = 'new' order by path
"""
# Every handed-off path of the active library: rows only while a step runs or waits for its recovery.
_HANDED_OFF_SQL = """
    select handoffs.library_id, handoffs.path_key, handoffs.path, handoffs.kind, handoffs.step_id, handoffs.proven,
           library.local_path_key(handoffs.original_path) as original_key, handoffs.original_path
    from library.track_file_handoffs handoffs
    where handoffs.library_id = (
      select libraries.id from app.bootstrap_owners owners
      join library.libraries libraries on libraries.owner_account_id = owners.account_id
      where owners.owner_key = 'local-bootstrap-owner' and libraries.name = 'Local Library'
        and libraries.library_kind = 'local'
      limit 1)
"""


def begin_file_change_sql() -> str:
    """One statement: the inventory publication lock, then the relation projection lock, then the library's
    inventory revision one higher, returned. Each step reads the row of the one before, so their order is
    certain. A scan that listed the disk before the change and saves after it is superseded: its retry merges
    the rows published since it started and drops scanned files gone from the library and the disk."""
    from music_app.services.scan_cache_persistence import NEXT_INVENTORY_REVISION_METADATA_SQL

    return """
        with inventory_lock as (
          select pg_advisory_xact_lock(hashtext('album-haven:local-inventory-publication')) as locked
        ), relation_lock as (
          select pg_advisory_xact_lock(hashtextextended('album-haven:local-relation-projection', 0)) as locked
          from inventory_lock
        ), moved as (
          update library.libraries set metadata = """ + NEXT_INVENTORY_REVISION_METADATA_SQL + """, updated_at = now()
          from relation_lock
          where library.libraries.id = %(library_id)s
          returning (library.libraries.metadata ->> 'inventory_mutation_revision')::bigint as revision
        )
        select revision from moved
    """


def begin_file_change(connection: Any, library_id: int) -> int:
    """Begin a file change in the caller's transaction (begin_file_change_sql); returns the new revision. A caller
    that runs it passes ``begun=True`` to apply_file_change."""
    return int(_value(connection.execute(begin_file_change_sql(), {"library_id": int(library_id)}).fetchone(),
                      "revision", 0))


def apply_file_change(connection: Any, library_id: int, change: FileChange, *, config=None,
                      begun: bool = False) -> dict[str, object]:
    """Publish ``change`` in the caller's transaction (see the module); returns what it did. The caller commits.
    ``begun``: begin_file_change ran in this transaction; without it, this runs it first."""
    from music_app.services.log_history_postgres import append_many
    from music_app.services.moved_track_files import repoint_track_files
    from music_app.services.musicbrainz_file_steps import record_moved_paths
    from music_app.services.scan_cache_persistence import (
        _execute_set_based_batches, _upsert_local_track_file_sql, file_row_for_entry)
    from music_app.services.scoped_relation_projection import publish_affected_relation_projection_or_defer

    library_id = int(library_id)
    if not begun:
        begin_file_change(connection, library_id)
    moved = repoint_track_files(connection, change.moves) if change.moves else 0
    track_ids = [int(track_id) for track_id, _path, _offset in change.tracks]
    paths = [str(path) for _track_id, path, _offset in change.tracks]
    keyed = {"library_id": library_id, "track_ids": track_ids, "paths": paths}
    rows = [file_row_for_entry(str(entry["path"]), entry) for entry in _labelled(connection, change)]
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
    if change.step_id is not None:
        handed = {"library_id": library_id, "step_id": int(change.step_id)}
        connection.execute(_RELEASE_STEP_SQL, handed)
        if gone:
            connection.execute(_ORIGINALS_SQL, {**handed, "album_id": change.album_id, "gone": gone})
    replaced: dict[str, int] = {}
    if gone:
        gone_named, replaced = _old_paths_named(connection, gone, change.tracks)
        named.update(gone_named)
        rebased = connection.execute(_REBASE_LOOPS_SQL, {
            **keyed, "offsets": [float(offset) for _track_id, _path, offset in change.tracks], "gone": gone,
        }).fetchall()
        clipped = [_value(row, "title", 2) for row in rebased if _value(row, "clipped", 0)]
        outside = [_value(row, "title", 2) for row in rebased if _value(row, "outside", 1)]
        connection.execute(_RETIRE_GONE_SQL, {"gone": gone, "track_ids": track_ids})
    record_moved_paths(connection, library_id, named, replaced)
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


def hand_off(connection: Any, library_id: int, step_id: int, album_id: int | None,
             tracks: Sequence[tuple[int, str, float, str]]) -> None:
    """Record, in the transaction that records the step and before any file is written, the files it will
    write: (track id, new path, the song's start in the original, the original's path). Until the step applies
    them, a scan or watcher pass leaves these paths alone. A path another step has handed off raises
    FileChangeConflict, before any file is written; the caller rolls back."""
    handed = connection.execute(_HAND_OFF_SQL, {
        "library_id": int(library_id), "step_id": int(step_id), "album_id": album_id,
        "track_ids": [int(track[0]) for track in tracks], "paths": [str(track[1]) for track in tracks],
        "offsets": [float(track[2]) for track in tracks], "originals": [str(track[3]) for track in tracks]})
    if handed.rowcount != len(tracks):
        raise FileChangeConflict(f"{len(tracks) - handed.rowcount} file(s) belong to another running step.")


def release_step(connection: Any, library_id: int, step_id: int) -> None:
    """The step failed before its apply, or its recovery took its written files away: scans read its paths
    again."""
    connection.execute(_RELEASE_STEP_SQL, {"library_id": int(library_id), "step_id": int(step_id)})


def prove_handoff(connection: Any, library_id: int, step_id: int) -> None:
    """Every file of the step is written and measured: from now on a scan that finds all of them may apply the
    step (``apply_handed_off``) as its recovery would."""
    connection.execute(_PROVE_SQL, {"library_id": int(library_id), "step_id": int(step_id)})


def release_originals(connection: Any, library_id: int, step_id: int) -> None:
    """The step's originals are out of their folder, or left there for good: scans may read their paths again."""
    connection.execute(_RELEASE_SQL, {"library_id": int(library_id), "step_id": int(step_id)})


def ignore_original(connection: Any, library_id: int, step_id: int, path: str) -> None:
    """A file the step takes out of the library with no new file for it: scans leave its path alone from now on, until
    ``release_originals``."""
    connection.execute(_ORIGINALS_SQL, {"library_id": int(library_id), "step_id": int(step_id), "album_id": None,
                                        "gone": [str(path)]})


def ignores_original(connection: Any, library_id: int, step_id: int) -> bool:
    """Whether scans leave an original of the step alone now."""
    return connection.execute(_IGNORES_SQL, {"library_id": int(library_id), "step_id": int(step_id)}).fetchone() \
        is not None


def originals_playing(connection: Any, library_id: int, originals: Iterable[str], *, config=None) -> set[str]:
    """The originals a client is playing now (a live playback claim whose reference names the file, or the CUE
    image of its segment). A stream opens its file by path on every range request and seek, so a step applies
    and gives up its originals only once none is playing; until then it waits, as a scan that finds its files
    does. Two keyed reads; none without originals or a playback key."""
    from music_app.services.file_lock_keys import local_path_key
    from music_app.services.playback_references import PlaybackContractError, PlaybackReferenceService

    keys = sorted({local_path_key(path) for path in originals})
    if not keys:
        return set()
    try:
        references = PlaybackReferenceService(dict(config or {}))
    except PlaybackContractError:
        return set()  # No playback key: no reference was ever issued.
    media = [references.referenced_media(library_id, _value(row, "playback_ref", 0))
             for row in connection.execute(_PLAYING_SQL, {"library_id": int(library_id)}).fetchall()]
    file_ids = sorted({media_id for kind, media_id in filter(None, media) if kind == "file"})
    source_ids = sorted({media_id for kind, media_id in filter(None, media) if kind == "segment"})
    if not file_ids and not source_ids:
        return set()
    return {str(_value(row, "path", 0)) for row in connection.execute(_PLAYING_ORIGINALS_SQL, {
        "library_id": int(library_id), "file_ids": file_ids, "source_ids": source_ids, "keys": keys}).fetchall()}


def apply_handed_off(connection: Any, library_id: int, step_id: int, entries: Mapping[str, Mapping[str, object]],
                     *, action: str = "Recovered", config=None, checked: bool = False) -> dict[str, object] | None:
    """Apply a proven step from its handoff rows and the scan entries of its files (``entries`` by path), all
    at once; None, applying nothing, while the step is not proven, one of its files is missing or an original
    is playing (originals_playing; ``checked``: the caller's handed_off checked it under this lock). The step's
    recovery and a scan that reads its files first both call this under the publication lock: whichever comes
    first applies it, and the other finds no rows."""
    rows = connection.execute(_STEP_SQL, {"library_id": int(library_id), "step_id": int(step_id)}).fetchall()
    rows = [dict(row) if isinstance(row, Mapping) else dict(zip(
        ("path", "album_id", "track_id", "offset_seconds", "original_path", "proven"), row)) for row in rows]
    if not rows or not all(row["proven"] for row in rows) or any(str(row["path"]) not in entries for row in rows):
        return None
    if not checked and originals_playing(connection, library_id, {str(row["original_path"]) for row in rows},
                                         config=config):
        return None
    return apply_file_change(connection, library_id, FileChange(
        action=action, album_id=rows[0]["album_id"], step_id=int(step_id),
        files=tuple(entries[str(row["path"])] for row in rows),
        tracks=tuple((int(row["track_id"]), str(row["path"]), float(row["offset_seconds"])) for row in rows),
        gone=tuple(sorted({str(row["original_path"]) for row in rows}))), config=config)


@dataclass(frozen=True)
class HandedOff:
    """What a scan or watcher pass does with handed-off paths: ``skip`` them, and apply each ``ready`` step
    (its library, id and its files' entries) under the publication lock, keeping those files in."""

    skip: frozenset[str] = frozenset()
    ready: tuple[tuple[int, int, dict[str, Mapping[str, object]]], ...] = ()

    def same(self, other: "HandedOff") -> bool:
        """The same paths skipped and the same steps ready: a pass built from one may publish under the other."""
        return self.skip == other.skip and [step[:2] for step in self.ready] == [step[:2] for step in other.ready]


def handed_off(connection: Any, entries: Mapping[str, Mapping[str, object]], *, config=None) -> HandedOff:
    """Sort a scan's or watcher pass's file entries against the active library's handoff rows (one keyed read;
    rows exist only while a step runs or waits for its recovery). A proven step whose files are all here and
    none of whose originals is playing (originals_playing) is ready, and its originals are skipped; every other
    handed-off path, written or replaced, is skipped, and the originals of a step not ready stay in: no new
    track, nothing marked missing."""
    return _sorted_handoffs(connection, [dict(row) if isinstance(row, Mapping) else dict(zip(
        ("library_id", "path_key", "path", "kind", "step_id", "proven", "original_key", "original_path"), row))
        for row in connection.execute(_HANDED_OFF_SQL).fetchall()], entries, config=config)


def handed_off_with_gallery_context(connection: Any, entries: Mapping[str, Mapping[str, object]], *,
                                    config=None) -> tuple[HandedOff, Mapping[str, object] | None]:
    """``handed_off`` and the gallery projection context (``gallery_projection_context``) from one statement. The
    caller holds the publication locks before it starts, so it sees every handoff committed before them."""
    from music_app.services.gallery_projection_postgres import GALLERY_PROJECTION_CONTEXT_SQL

    row = connection.execute(f"""
        with context as materialized ({GALLERY_PROJECTION_CONTEXT_SQL}),
             handoffs as materialized ({_HANDED_OFF_SQL})
        select (select to_jsonb(context) from context limit 1) as context,
               coalesce((select jsonb_agg(to_jsonb(handoffs)) from handoffs), '[]'::jsonb) as handoffs
    """).fetchone()
    context, handed = ((row["context"], row["handoffs"]) if isinstance(row, Mapping)
                       else tuple(row) if row is not None else (None, ()))
    return _sorted_handoffs(connection, [dict(item) for item in handed], entries, config=config), context


def _sorted_handoffs(connection: Any, handed: list[dict], entries: Mapping[str, Mapping[str, object]], *,
                     config=None) -> HandedOff:
    if not handed:
        return HandedOff()
    from music_app.services.file_lock_keys import local_path_key

    by_key = {local_path_key(path): path for path in entries}
    skip: set[str] = set()
    ready = []
    steps = sorted({(int(row["library_id"]), int(row["step_id"])) for row in handed if row["kind"] == "new"})
    for library_id, step_id in steps:
        mine = [row for row in handed
                if (int(row["library_id"]), int(row["step_id"])) == (library_id, step_id) and row["kind"] == "new"]
        found = [by_key.get(str(row["path_key"])) for row in mine]
        if None not in found and all(row["proven"] for row in mine) and not originals_playing(
                connection, library_id, {str(row["original_path"]) for row in mine}, config=config):
            ready.append((library_id, step_id, {str(row["path"]): entries[path] for row, path in zip(mine, found)}))
            # Its originals are still on disk until the Recycle Bin: the apply removes their rows, and this pass
            # must not write them back.
            skip.update(by_key[str(row["original_key"])] for row in mine if str(row["original_key"]) in by_key)
        else:
            skip.update(path for path in found if path is not None)
    skip.update(by_key[str(row["path_key"])] for row in handed
                if row["kind"] == "original" and str(row["path_key"]) in by_key)
    return HandedOff(frozenset(skip), tuple(ready))


def apply_ready(connection: Any, handed: HandedOff, expected_revision: int | None, *, config=None) -> int | None:
    """Apply the ready steps (see ``handed_off``) in the caller's transaction, under its publication lock; returns
    the inventory revision the caller expects from then on. Each apply moves the revision; the pass that applied
    it read every file of the step, so it is not superseded by its own apply, only by a change before it."""
    if not handed.ready:
        return expected_revision
    from music_app.services.scan_cache_persistence import _load_inventory_mutation_revision

    current = _load_inventory_mutation_revision(connection)
    for library_id, step_id, files in handed.ready:
        # handed_off decided it under this lock, playback included: applied as decided, or the pass stops.
        if apply_handed_off(connection, library_id, step_id, files, action="Recovered by a scan",
                            config=config, checked=True) is None:
            raise FileChangeConflict(f"File step {step_id} changed while a scan applied it.")
    return _load_inventory_mutation_revision(connection) if current == expected_revision else expected_revision


def _labelled(connection: Any, change: FileChange) -> list[Mapping[str, object]]:
    """The change's file entries with the membership label a scan gives them (rejected_local_album_paths over
    the album's files), so the next scan of the same files finds nothing to change. One keyed read."""
    if not change.files:
        return []
    from music_app.services.album_local_membership import folder_album_identities, rejected_local_album_paths
    from music_app.services.cache import deserialize_file_entry

    new = {str(entry["path"]): dict(entry) for entry in change.files}
    album = {} if change.album_id is None else {
        str(_value(row, "private_path", 0)): {**deserialize_file_entry(entry), "path": str(_value(row, "private_path", 0))}
        for row in connection.execute(_ALBUM_ENTRIES_SQL, {"album_id": int(change.album_id),
                                                            "gone": list(change.gone)}).fetchall()
        if isinstance(entry := _value(row, "entry", 1), Mapping)}
    entries = {**album, **new}
    held = folder_album_identities(entries.values())
    rejected = rejected_local_album_paths({**entry, **held.get(path, {})} for path, entry in entries.items())
    return [{**entry, "local_album_membership_problem": rejected.get(path)} for path, entry in new.items()]


def _old_paths_named(connection: Any, gone: list[str], tracks) -> tuple[dict[str, int], dict[str, int]]:
    """Which track each gone path names from now on (see _GONE_TRACKS_SQL): in a conversion, one file for one
    track, the track it held; in a split, the song that starts the old file, so a page loaded before plays it.
    With it, each gone path's file row id, which playback references name."""
    ids = {int(track_id) for track_id, _path, _offset in tracks}
    first = min(tracks, key=lambda track: float(track[2]))[0] if tracks else None
    named, file_ids = {}, {}
    for row in connection.execute(_GONE_TRACKS_SQL, {"gone": gone}).fetchall():
        path, track_id = str(_value(row, "private_path", 0)), _value(row, "track_id", 1)
        file_ids[path] = int(_value(row, "id", 2))
        if len(tracks) == len(gone) and track_id is not None and int(track_id) in ids:
            named[path] = int(track_id)
        elif first is not None:
            named[path] = int(first)
    return named, file_ids


def _value(row: object, key: str, index: int) -> object:
    return row[key] if isinstance(row, Mapping) else row[index]
