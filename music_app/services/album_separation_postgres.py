"""The stored parts of separated albums (migration 0422), refreshed for given albums only.

``refresh_album_separation_parts`` reads the given albums' active tracks (title, disc, number, physical folder)
in one keyed statement, decides each album's parts with the folder rule (album_separation), and makes the
album's rows in library.album_separation_parts equal the decision: rows only for an album that separates into
two or more parts. Three statements however many albums are given; nothing reads the whole library, and nothing
reads stored ratings, covers, Rules or earlier rows to decide. MusicBrainz separation joins once the matcher
records a release per folder.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable

from psycopg.rows import dict_row

from music_app.services.album_local_membership import physical_album_folder_sql
from music_app.services.album_separation import folder_separation_parts

_FOLDER = physical_album_folder_sql("files.private_path")

_TRACKS_SQL = f"""
select albums.album_key, tracks.title, tracks.disc_number, tracks.track_number,
  files.library_root_id::text || '/' || {_FOLDER} as folder
from library.local_tracks tracks
join library.local_albums albums on albums.id = tracks.album_id
join library.local_track_files files on files.track_id = tracks.id and files.scan_cache_stale is false
where tracks.library_id = %(library_id)s and tracks.album_id = any(%(album_ids)s)
order by albums.album_key, folder, tracks.disc_number nulls first, tracks.track_number nulls first, tracks.id
"""

# The given albums' rows that the decision no longer holds go; returns their album keys.
_DROP_SQL = """
delete from library.album_separation_parts parts
where parts.library_id = %(library_id)s
  and parts.album_key in (select albums.album_key from library.local_albums albums
                          where albums.library_id = %(library_id)s and albums.id = any(%(album_ids)s))
  and (parts.album_key, parts.folder, parts.part_index, parts.part_count) not in (
    select * from unnest(%(album_keys)s::text[], %(folders)s::text[], %(indexes)s::int[], %(counts)s::int[]))
returning parts.album_key
"""

_UPSERT_SQL = """
insert into library.album_separation_parts (library_id, album_key, folder, part_index, part_count, decided_by)
select %(library_id)s, decided.album_key, decided.folder, decided.part_index, decided.part_count, 'folder_rule'
from unnest(%(album_keys)s::text[], %(folders)s::text[], %(indexes)s::int[], %(counts)s::int[])
  as decided(album_key, folder, part_index, part_count)
on conflict (library_id, album_key, folder) do update
  set part_index = excluded.part_index, part_count = excluded.part_count, decided_by = excluded.decided_by,
      updated_at = now()
  where (album_separation_parts.part_index, album_separation_parts.part_count, album_separation_parts.decided_by)
    is distinct from (excluded.part_index, excluded.part_count, excluded.decided_by)
returning album_key
"""


def refresh_album_separation_parts(connection, library_id: int, album_ids: Iterable[int]) -> tuple[str, ...]:
    """Decide and store the parts of the given albums; returns the album keys whose rows changed, so a
    repeat call changes nothing."""
    ids = sorted({int(album_id) for album_id in album_ids})
    if not ids:
        return ()
    params = {"library_id": int(library_id), "album_ids": ids}
    with connection.cursor(row_factory=dict_row) as cursor:
        tracks_by_album: dict[str, list[dict[str, object]]] = defaultdict(list)
        for row in cursor.execute(_TRACKS_SQL, params).fetchall():
            tracks_by_album[str(row["album_key"])].append(row)
        decided: dict[str, list[object]] = {"album_keys": [], "folders": [], "indexes": [], "counts": []}
        for album_key, tracks in tracks_by_album.items():
            parts = folder_separation_parts(tracks)
            if len(parts) < 2:
                continue
            for index, folders in enumerate(parts):
                for folder in folders:
                    decided["album_keys"].append(album_key)
                    decided["folders"].append(folder)
                    decided["indexes"].append(index)
                    decided["counts"].append(len(parts))
        changed = {str(row["album_key"]) for row in cursor.execute(_DROP_SQL, {**params, **decided}).fetchall()}
        if decided["album_keys"]:
            changed.update(str(row["album_key"]) for row in cursor.execute(
                _UPSERT_SQL, {"library_id": int(library_id), **decided}).fetchall())
    return tuple(sorted(changed))
