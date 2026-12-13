"""Albums of one folder shown as the discs of one album (MusicBrainz Delivery 2, album grouping).

Two reads and one write, each on the caller's connection and transaction, for the given albums only:

- ``folder_sibling_albums``: the other albums with a file in the same physical folder as each given album
  (the folder key of ``physical_album_folder_sql``, read through its active-file index from 0088). The
  MusicBrainz matcher tries these siblings as discs of one release.
- ``disc_split_displays``: the stored display rows of the given albums (migration 0279).
- ``write_disc_split_displays``: makes the given albums' display rows equal to the shown rows Edits Queue
  supplies, and returns the album keys whose row changed, so a repeat call changes nothing.

Nothing here reads the whole library: every statement is keyed by the given album ids or keys.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping

from psycopg.rows import dict_row

from music_app.services.album_local_membership import physical_album_folder_sql

_FOLDER = physical_album_folder_sql("files.private_path")
_SIBLING_FOLDER = physical_album_folder_sql("sibling_files.private_path")

# Both steps are materialized so the planner can't drive the read from the library's tracks: the files of the
# given albums' folders are found by (root, folder) on the 0088 index, and only their tracks are joined.
_SIBLINGS_SQL = f"""
with given_folders as materialized (
  select distinct tracks.album_id, files.library_root_id, {_FOLDER} as folder
  from library.local_tracks tracks
  join library.local_track_files files on files.track_id = tracks.id and files.scan_cache_stale is false
  where tracks.library_id = %(library_id)s and tracks.album_id = any(%(album_ids)s)
),
folder_files as materialized (
  select distinct given_folders.album_id as given_album_id, sibling_files.track_id
  from given_folders
  join library.local_track_files sibling_files
    on sibling_files.library_root_id = given_folders.library_root_id
    and sibling_files.scan_cache_stale is false
    and {_SIBLING_FOLDER} = given_folders.folder
)
select distinct given.id as album_id, given.album_key, siblings.album_key as folder_album_key
from folder_files
join library.local_tracks sibling_tracks
  on sibling_tracks.id = folder_files.track_id and sibling_tracks.library_id = %(library_id)s
join library.local_albums given on given.id = folder_files.given_album_id
join library.local_albums siblings on siblings.id = sibling_tracks.album_id
where sibling_tracks.album_id <> folder_files.given_album_id
order by given.album_key, siblings.album_key
"""

_DISPLAYS_SQL = """
select album_key, target_album_key, item_id, disc_number, disc_total, display_title, display_album_artist
from library.album_disc_split_displays
where library_id = %(library_id)s and album_key = any(%(album_keys)s)
order by album_key
"""

_KEYS_SQL = """
select id, album_key from library.local_albums
where library_id = %(library_id)s and id = any(%(album_ids)s)
"""

_DROP_SQL = """
delete from library.album_disc_split_displays
where library_id = %(library_id)s and album_key = any(%(album_keys)s) and album_key <> all(%(kept_keys)s)
returning album_key
"""

_UPSERT_SQL = """
insert into library.album_disc_split_displays as displays (
  library_id, album_key, target_album_key, item_id, disc_number, disc_total, display_title, display_album_artist
)
select %(library_id)s, shown.*
from unnest(%(album_keys)s::text[], %(target_keys)s::text[], %(item_ids)s::bigint[], %(disc_numbers)s::integer[],
            %(disc_totals)s::integer[], %(titles)s::text[], %(artists)s::text[]) as shown
on conflict (library_id, album_key) do update set
  target_album_key = excluded.target_album_key, item_id = excluded.item_id,
  disc_number = excluded.disc_number, disc_total = excluded.disc_total,
  display_title = excluded.display_title, display_album_artist = excluded.display_album_artist,
  updated_at = now()
where (displays.target_album_key, displays.item_id, displays.disc_number, displays.disc_total,
       displays.display_title, displays.display_album_artist)
  is distinct from (excluded.target_album_key, excluded.item_id, excluded.disc_number, excluded.disc_total,
                    excluded.display_title, excluded.display_album_artist)
returning album_key
"""


def folder_sibling_albums(connection, library_id: int, album_ids: Iterable[int]) -> list[dict[str, object]]:
    """Rows (album_id, album_key, folder_album_key): each given album with every other album that has an
    active file in one of its physical folders."""
    ids = sorted({int(album_id) for album_id in album_ids})
    if not ids:
        return []
    with connection.cursor(row_factory=dict_row) as cursor:
        return list(cursor.execute(_SIBLINGS_SQL, {"library_id": int(library_id), "album_ids": ids}).fetchall())


def disc_split_displays(connection, library_id: int, album_keys: Iterable[str]) -> list[dict[str, object]]:
    """The stored display rows of the given album keys."""
    keys = sorted({str(key) for key in album_keys})
    if not keys:
        return []
    with connection.cursor(row_factory=dict_row) as cursor:
        return list(cursor.execute(_DISPLAYS_SQL, {"library_id": int(library_id), "album_keys": keys}).fetchall())


def write_disc_split_displays(connection, library_id: int, album_ids: Iterable[int],
                              shown: Iterable[Mapping[str, object]]) -> tuple[str, ...]:
    """Make the display rows of ``album_ids`` equal ``shown``, Edits Queue's shown disc-split rows
    (album_id, item_id, target_album_id, disc_number, disc_total, album_title, album_artist).

    A given album without a shown row loses its display row; a shown row of an album outside
    ``album_ids`` is ignored. Returns the album keys whose row was written or dropped."""
    ids = {int(album_id) for album_id in album_ids}
    if not ids:
        return ()
    rows = [row for row in shown if int(row["album_id"]) in ids]
    lookup = sorted(ids | {int(row["target_album_id"]) for row in rows})
    with connection.cursor(row_factory=dict_row) as cursor:
        keys = {int(row["id"]): str(row["album_key"]) for row in cursor.execute(
            _KEYS_SQL, {"library_id": int(library_id), "album_ids": lookup}).fetchall()}
        given_keys = sorted(keys[album_id] for album_id in ids if album_id in keys)
        # A row whose album or target left the library is not shown: its display goes.
        kept = [row for row in rows if int(row["album_id"]) in keys and int(row["target_album_id"]) in keys]
        changed = {str(row["album_key"]) for row in cursor.execute(_DROP_SQL, {
            "library_id": int(library_id), "album_keys": given_keys,
            "kept_keys": [keys[int(row["album_id"])] for row in kept]}).fetchall()}
        if kept:
            changed.update(str(row["album_key"]) for row in cursor.execute(_UPSERT_SQL, {
                "library_id": int(library_id),
                "album_keys": [keys[int(row["album_id"])] for row in kept],
                "target_keys": [keys[int(row["target_album_id"])] for row in kept],
                "item_ids": [int(row["item_id"]) for row in kept],
                "disc_numbers": [int(row["disc_number"]) for row in kept],
                "disc_totals": [int(row["disc_total"]) for row in kept],
                "titles": [str(row["album_title"]) for row in kept],
                "artists": [None if row.get("album_artist") is None else str(row["album_artist"]) for row in kept],
            }).fetchall())
    return tuple(sorted(changed))
