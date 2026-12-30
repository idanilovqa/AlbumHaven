"""An album's songs from one copy of it: the one reading for everything that compares an album with a release or a page.

An album may be in the library twice (two folders, two formats). Compared with every copy it holds twice the songs, so
only one copy's list counts, and what is found for a song goes to that song's file in every copy (``copies``).

The app has already told the copies apart: ``library.album_duplicate_results`` (0268) lists each copy with its files. The
Problematic Files index keeps it current: ``problematic_index.queue_maintenance`` runs the pass that evaluates the albums
changed since (``library.problematic_index_dirty_albums``) and replaces their rows, and a tag save writes its own albums' rows
(``saved_duplicate_results``). An album still marked there, or a library whose results are not filled for this version,
waits for that pass (``waits``, with no tracks). The wait ends: a day after the caller first found the album waiting, or
at once when the pass has parked (``problematic_index.parked_backfill``), the copies are told apart from the album's own
files. This module reads stored rows of the albums asked for, and never works duplicates out across the library.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta
from typing import Any

from music_app.services.album_copies_wait import CopiesOutOfDate
from music_app.services.album_one_copy import one_copy
from music_app.services.musicbrainz_release_identity_postgres import COMPARED_TRACK_SQL

LONGEST_WAIT = timedelta(days=1)


def copies_sql(asked: str = "asked") -> str:
    """Each album of ``asked`` (a relation named asked, or a subquery aliased so, of id, library_id, album_key and
    title): whether its stored result is out of date, and its files. ``%(version)s`` is DUPLICATE_RESULTS_VERSION."""
    return f"""
    select asked.id, asked.album_key, asked.title,
           exists (select 1 from library.problematic_index_dirty_albums marks
                   where marks.library_id = asked.library_id and marks.album_id = asked.id)
           or not exists (select 1 from library.album_duplicate_results_state state
                          where state.library_id = asked.library_id and state.version = %(version)s and state.status = 'ready')
             as out_of_date,
           held.tracks
    from {asked}
    left join library.album_duplicate_results results on results.library_id = asked.library_id and results.album_id = asked.id
    -- Which copy each listed file is of, by its path.
    cross join lateral (
      select jsonb_object_agg(track.value ->> 'path', source.ordinality order by source.ordinality desc) as copies
      from jsonb_array_elements(coalesce(results.result -> 'duplicate_sources', '[]'::jsonb)) with ordinality as source(value, ordinality)
      cross join lateral jsonb_array_elements(coalesce(source.value -> 'tracks', '[]'::jsonb)) as track(value)
      where track.value ->> 'path' is not null
    ) listed
    cross join lateral (
      select coalesce(json_agg(json_build_object(
               'id', tracks.id, 'title', tracks.title, 'corrected_title', tracks.corrected_title,
               'corrected_track_number', tracks.corrected_track_number, 'duration_seconds', tracks.duration_seconds,
               'disc_number', nullif(tracks.disc_number, 0), 'track_number', tracks.track_number, 'artist', artists.name,
               'folder', file.folder, 'image', coalesce(file.image, false), 'format', file.format, 'copy', file.copy)
               order by tracks.id), '[]'::json) as tracks
      from library.local_tracks tracks
      left join library.local_artists artists on artists.library_id = tracks.library_id and artists.id = tracks.artist_id
      -- Its folder under the library root, never a full path; a whole-disc image is a CUE sheet's source or an ".iso" rip.
      left join lateral (
        select coalesce(nullif(regexp_replace(substr(replace(files.private_path, chr(92), '/'),
                                                     char_length(rtrim(replace(roots.root_path, chr(92), '/'), '/')) + 2),
                                              '/?[^/]*$', ''), ''), '.') as folder,
               lower(substring(files.private_path from '[.]([[:alnum:]]+)$')) as format,
               (listed.copies ->> files.private_path)::integer as copy,
               files.private_path ~* '[.]iso([.][[:alnum:]]+)?$' or exists (
                 select 1 from library.cue_media_sources sources
                 where sources.library_id = tracks.library_id and sources.private_path = files.private_path) as image
        from library.local_track_files files
        join library.library_roots roots on roots.id = files.library_root_id
        where files.track_id = tracks.id and files.scan_cache_stale is false
        order by copy nulls last, files.id
        limit 1
      ) file on true
      where tracks.library_id = asked.library_id and tracks.album_id = asked.id and {COMPARED_TRACK_SQL}
    ) held
"""
def _albums_sql(chosen: str) -> str:
    return f"""
    with asked as materialized (
      select albums.id, albums.library_id, albums.album_key, albums.title from library.local_albums albums
      where albums.library_id = %(library_id)s and {chosen}
    )
""" + copies_sql()


_ALBUMS_SQL = _albums_sql("albums.id = any(%(album_ids)s::bigint[])")
_ALBUM_SQL = _albums_sql("albums.album_key = %(album_key)s")


def read_one_copy(connection: Any, library_id: int, album_ids: Iterable[int], *, now: datetime,
                  waiting_since: Mapping[int, datetime], refresh_failed: bool) -> dict[int, dict[str, object]]:
    """Each album asked for, by id: ``{id, album_key, title, waits, tracks, copies, unpaired}``, in one statement.

    ``tracks``: one copy's songs, in order, each with its id, title, ``corrected_title``, ``duration_seconds``, ``disc_number``,
    ``track_number``, artist, folder, format and ``image``. ``copies``: a pair for each file of another copy, (that
    file, its song in ``tracks``), as ``fold_copies`` gives them. ``unpaired``: files of another copy that are no song
    of the one kept, and a file of the whole album beside its songs.

    ``waiting_since``: when the caller first found an album waiting, for those it did. It keeps that time, as nothing
    stored says how old a mark is. ``refresh_failed``: the pass that would end the wait has parked."""
    # Here, not above: that module's labels read album research, which reads this.
    from music_app.services.problematic_index import DUPLICATE_RESULTS_VERSION

    rows = connection.execute(_ALBUMS_SQL, {
        "library_id": library_id, "album_ids": sorted(set(album_ids)), "version": DUPLICATE_RESULTS_VERSION}).fetchall()
    albums = {}
    for row in rows:
        album_id, out_of_date = int(row["id"]), bool(row["out_of_date"])
        since = waiting_since.get(album_id)
        waits = out_of_date and not refresh_failed and (since is None or now - since < LONGEST_WAIT)
        album = {"id": album_id, "album_key": row["album_key"], "title": row["title"], "waits": waits}
        albums[album_id] = {**album, "tracks": [], "copies": [], "unpaired": []} if waits else \
            one_copy({**album, "tracks": row["tracks"]}, stored=not out_of_date)
    return albums


def read_one_copy_now(connection: Any, library_id: int, album_key: str) -> dict[str, object] | None:
    """The album of that key as ``read_one_copy`` gives it, for somebody who waits for the answer: a result that is out of
    date is not waited for, the files tell copies apart. None for an album the library does not hold."""
    from music_app.services.problematic_index import DUPLICATE_RESULTS_VERSION

    row = connection.execute(_ALBUM_SQL, {
        "library_id": library_id, "album_key": album_key, "version": DUPLICATE_RESULTS_VERSION}).fetchone()
    return one_copy({"id": int(row["id"]), "album_key": row["album_key"], "title": row["title"], "waits": False, "tracks": row["tracks"]},
                    stored=not row["out_of_date"]) if row else None


def mark_copies(connection: Any, job_id: int, albums: list[dict[str, object]], config: Mapping[str, object], *,
                wait: bool = True) -> None:
    """The albums a matching job loaded, in place: each track (named by its ``id``) with its ``folder``, ``format`` and the
    ``copy`` the stored result puts it in, None where that says nothing or is out of date.

    While a stored result is being brought up to date the job waits (``CopiesOutOfDate``), at most a day from when it was
    queued; a look-up the user asked for (``priority``) never does, nor one with ``wait`` False. The wait asks for the
    pass it waits for: no save, watcher pass or open app has to."""
    from music_app.services import problematic_index
    from music_app.services.problematic_index import DUPLICATE_RESULTS_VERSION, duplicate_results_kept_current

    if not albums:
        return
    job = connection.execute(
        "select library_id, priority, created_at > now() - %(longest)s::interval as recent"
        " from ops.metadata_enrichment_jobs where id = %(job_id)s", {"job_id": job_id, "longest": LONGEST_WAIT}).fetchone()
    rows = {int(row["id"]): row for row in connection.execute(_ALBUMS_SQL, {
        "library_id": job["library_id"], "album_ids": sorted({int(album["id"]) for album in albums}),
        "version": DUPLICATE_RESULTS_VERSION}).fetchall()}
    if wait and job["recent"] and not job["priority"] and any(row["out_of_date"] for row in rows.values()) \
            and duplicate_results_kept_current(config):
        from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

        problematic_index.queue_maintenance(PostgresLibraryBrowseRepository(dict(config)))
        raise CopiesOutOfDate
    apply_copies(albums, rows)


def apply_copies(albums: list[dict[str, object]], rows: Mapping[int, Mapping[str, object]]) -> None:
    """``mark_copies`` from rows already read (``copies_sql``'s, by album id), for a caller that reads them
    in a statement of its own and never waits."""
    for album in albums:
        row = rows.get(int(album["id"])) or {}
        files = {track["id"]: track for track in row.get("tracks") or []}
        for track in album.get("tracks") or []:
            stored = files.get(track.get("id")) or {}
            track.update(folder=stored.get("folder") or track.get("folder"), format=stored.get("format"),
                         copy=None if row.get("out_of_date") else stored.get("copy"))


def keep_one_copy(connection: Any, job_id: int, albums: list[dict[str, object]], config: Mapping[str, object]) -> None:
    """``mark_copies``, then each album as ``one_copy`` gives it, in place: for a search that compares track lists only."""
    mark_copies(connection, job_id, albums, config)
    for album in albums:
        album.update(one_copy(album, stored=True))
