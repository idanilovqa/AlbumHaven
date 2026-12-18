"""The stored parts of separated albums (migration 0422), refreshed for given albums only.

``refresh_album_separation_parts`` reads the given albums' active tracks (title, disc, number, physical folder)
in one keyed statement, decides each album's parts with the folder rule (album_separation), and makes the
album's rows in library.album_separation_parts equal the decision: rows only for an album that separates into
two or more parts. One read however many albums are given (the relation pass sends it inside its facts read),
and a write only when any of them separates or had parts.
Nothing reads the whole library, and nothing reads stored ratings, covers, Rules or earlier rows to decide. MusicBrainz separation joins once the matcher
records a release per folder.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping

from psycopg.rows import dict_row

from music_app.services.album_local_membership import physical_album_folder_sql
from music_app.services.album_separation import folder_separation_parts

_FOLDER = physical_album_folder_sql("files.private_path")



def separation_tracks_sql(album_ids: str) -> str:
    """Every album of the SQL array `album_ids` once, with its active tracks (none for an album without one) and
    whether it has stored parts; `%(library_id)s` names the library."""
    return f"""
select albums.album_key, tracks.title, tracks.disc_number, tracks.track_number,
  files.library_root_id::text || '/' || {_FOLDER} as folder,
  exists(select 1 from library.album_separation_parts stored
         where stored.library_id = albums.library_id and stored.album_key = albums.album_key) as stored
from library.local_albums albums
-- Each album's own tracks by album_id: without statistics a join may read the library's tracks.
left join lateral (
  select tracks.id, tracks.title, tracks.disc_number, tracks.track_number from library.local_tracks tracks
  where tracks.album_id = albums.id and tracks.library_id = albums.library_id offset 0
) tracks on true
left join library.local_track_files files on files.track_id = tracks.id and files.scan_cache_stale is false
where albums.library_id = %(library_id)s and albums.id = any({album_ids})
order by albums.album_key, folder, tracks.disc_number nulls first, tracks.track_number nulls first, tracks.id
"""


_TRACKS_SQL = separation_tracks_sql("%(album_ids)s")

# One statement makes the given albums' rows equal the decision: the rows it no longer holds go, the decided
# ones are written; returns the album keys whose rows changed.
_WRITE_SQL = """
with decided(album_key, folder, part_index, part_count) as (
  select * from unnest(%(album_keys)s::text[], %(folders)s::text[], %(indexes)s::int[], %(counts)s::int[])
), dropped as (
  delete from library.album_separation_parts parts
  where parts.library_id = %(library_id)s and parts.album_key = any(%(stored_keys)s::text[])
    and (parts.album_key, parts.folder, parts.part_index, parts.part_count) not in (select * from decided)
  returning parts.album_key
), written as (
  insert into library.album_separation_parts (library_id, album_key, folder, part_index, part_count, decided_by)
  select %(library_id)s, album_key, folder, part_index, part_count, 'folder_rule' from decided
  on conflict (library_id, album_key, folder) do update
    set part_index = excluded.part_index, part_count = excluded.part_count, decided_by = excluded.decided_by,
        updated_at = now()
    where (album_separation_parts.part_index, album_separation_parts.part_count, album_separation_parts.decided_by)
      is distinct from (excluded.part_index, excluded.part_count, excluded.decided_by)
  returning album_key
)
select album_key from dropped union select album_key from written
"""


def refresh_album_separation_parts(connection, library_id: int, album_ids: Iterable[int]) -> tuple[str, ...]:
    """Decide and store the parts of the given albums; returns the album keys whose rows changed, so a
    repeat call changes nothing."""
    ids = sorted({int(album_id) for album_id in album_ids})
    if not ids:
        return ()
    with connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(_TRACKS_SQL, {"library_id": int(library_id), "album_ids": ids}).fetchall()
    return store_album_separation_parts(connection, library_id, rows)


def store_album_separation_parts(connection, library_id: int, rows: Iterable[Mapping[str, object]]) -> tuple[str, ...]:
    """Make the stored parts of the albums in `rows` (separation_tracks_sql, in its order) equal the folder
    rule's decision; returns the album keys whose rows changed. Nothing is written, and no statement sent,
    when none of them separates or had parts."""
    tracks_by_album: dict[str, list[Mapping[str, object]]] = defaultdict(list)
    stored_keys: list[str] = []
    # In the read's order, which an aggregate the relation pass reads it through need not keep.
    order = lambda row: (str(row["album_key"]), row["folder"] is not None, str(row["folder"] or ""),
                         row["disc_number"] is not None, row["disc_number"] or 0,
                         row["track_number"] is not None, row["track_number"] or 0)
    for row in sorted(rows, key=order):
        album_key = str(row["album_key"])
        if row["stored"] and album_key not in stored_keys:
            stored_keys.append(album_key)
        if row["folder"] is not None:
            tracks_by_album[album_key].append(row)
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
    if not stored_keys and not decided["album_keys"]:
        return ()
    with connection.cursor(row_factory=dict_row) as cursor:
        changed = {str(row["album_key"]) for row in cursor.execute(
            _WRITE_SQL, {"library_id": int(library_id), "stored_keys": stored_keys, **decided}).fetchall()}
    return tuple(sorted(changed))
