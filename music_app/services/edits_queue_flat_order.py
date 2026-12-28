"""The stored order of the Edits Queue's Flat view (0950): what a group keeps of it, and its one-time fill.

Flat lists every change by its album's artist and title as written, then by the album's key, in code point order. The
groups keep the names their album has when they are stored; a renamed album's follow with its next refresh.
"""
from __future__ import annotations

FLAT_NAME_LENGTH = 256
# An album's names for the order: ``title`` and ``artist`` name the values. No artist sorts first.
FLAT_NAMES_SQL = (f"left(coalesce({{title}}, ''), {FLAT_NAME_LENGTH}) as flat_title,"
                  f" left(coalesce({{artist}}, ''), {FLAT_NAME_LENGTH}) as flat_artist")

# The fill of the groups stored before 0950. Its run row (0456) is its progress, its place and its completion marker.
# It walks the library's albums with groups by the groups' own key. Each batch holds the corrections lock, for which
# Approve and Undo wait: a small one.
FILL_REASON = "flat-order"
FILL_ALBUMS = 100
# How many albums have a group without its names, once per library, before the lock is taken.
_COUNT_FILLS_SQL = f"""
    with unopened as materialized (
      select libraries.id from library.libraries
      where not exists (select 1 from library.musicbrainz_correction_refresh_runs earlier
                        where earlier.library_id = libraries.id and earlier.reason = '{FILL_REASON}'))
    select unopened.id as library_id, waiting.albums
    from unopened
    cross join lateral (
      select count(distinct groups.album_key) as albums
      from library.local_album_musicbrainz_correction_groups groups
      where groups.library_id = unopened.id and groups.flat_artist is null) waiting;
"""
# A library with nothing to fill (every new one) is complete at once.
_OPEN_FILL_SQL = f"""
    insert into library.musicbrainz_correction_refresh_runs (library_id, reason, total_albums, completed_at)
    select %(library_id)s, '{FILL_REASON}', %(albums)s, case when %(albums)s = 0 then now() end
    where not exists (select 1 from library.musicbrainz_correction_refresh_runs earlier
                      where earlier.library_id = %(library_id)s and earlier.reason = '{FILL_REASON}');
"""
# With every library's fill complete, a refresh asks this and the count above, both by key, and stops.
_OPEN_RUN_SQL = f"""
    select run.id from library.musicbrainz_correction_refresh_runs run
    where run.reason = '{FILL_REASON}' and run.completed_at is null order by run.id limit 1;
"""
# One batch: the next albums' groups without names take them, and the run moves on; past the last album it completes.
_FILL_SQL = f"""
    with run as materialized (
      select run.id, run.library_id, run.total_albums, run.checked_albums, coalesce(run.cursor_album_key, '') as cursor
      from library.musicbrainz_correction_refresh_runs run
      where run.reason = '{FILL_REASON}' and run.completed_at is null
      order by run.id limit 1
    ), batch as materialized (
      select distinct groups.library_id, groups.album_key
      from library.local_album_musicbrainz_correction_groups groups
      where groups.library_id = (select library_id from run) and groups.album_key > (select cursor from run)
      order by groups.library_id, groups.album_key limit {FILL_ALBUMS}
    ), named as materialized (
      select batch.library_id, batch.album_key, {FLAT_NAMES_SQL.format(title="local.title", artist="local.artist")}
      from batch
      cross join lateral (
        select albums.title, (select name from library.local_artists where id = albums.artist_id) as artist
        from library.local_albums albums
        where albums.library_id = batch.library_id and albums.album_key = batch.album_key offset 0
      ) local
    ), filled as (
      update library.local_album_musicbrainz_correction_groups groups
      set flat_artist = named.flat_artist, flat_title = named.flat_title
      from named
      where groups.library_id = named.library_id and groups.album_key = named.album_key and groups.flat_artist is null
      returning groups.album_key
    )
    update library.musicbrainz_correction_refresh_runs moved
    set cursor_album_key = coalesce((select max(album_key) from batch), moved.cursor_album_key),
        checked_albums = case when exists (select 1 from batch) then least(moved.total_albums,
          moved.checked_albums + (select count(distinct album_key) from filled)::integer) else moved.total_albums end,
        completed_at = case when not exists (select 1 from batch) then now() end
    from run where moved.id = run.id;
"""
# Whether the active library's order is complete, so that Flat may read by it.
FLAT_READY_SQL = f"""exists (select 1 from library.musicbrainz_correction_refresh_runs filled
                    where filled.library_id = active_library.library_id and filled.reason = '{FILL_REASON}'
                      and filled.completed_at is not null)"""


def unopened_fills(connection: object) -> list[dict]:
    """The libraries whose fill has not started, each with its albums to fill. Needs no lock."""
    return [dict(row) for row in connection.execute(_COUNT_FILLS_SQL).fetchall()]


def fill_flat_order(connection: object, *, unopened: list[dict]) -> bool:
    """One batch of the fill, in the caller's transaction and under the corrections lock; whether to call again."""
    for library in unopened:
        connection.execute(_OPEN_FILL_SQL, library)
    if not connection.execute(_OPEN_RUN_SQL).fetchall():
        return False
    connection.execute(_FILL_SQL)
    return True
