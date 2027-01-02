"""The stored order of the Edits Queue's Flat view (0950): what a group keeps of it, and its one-time fill.

Flat lists every change by its album's artist and title as written, then by the album's key, in code point order. The
groups keep the names their album has when they are stored; a renamed album's follow with its next refresh. A loose
track's changes keep its artist and album, as its tags name them.
"""
from __future__ import annotations

from music_app.services.edits_queue_states import fill_done_sql, fill_ready_sql

FLAT_NAME_LENGTH = 256
# An album's names for the order: ``title`` and ``artist`` name the values. No artist sorts first.
FLAT_NAMES_SQL = (f"left(coalesce({{title}}, ''), {FLAT_NAME_LENGTH}) as flat_title,"
                  f" left(coalesce({{artist}}, ''), {FLAT_NAME_LENGTH}) as flat_artist")

# The fill of the groups stored before 0950. Its run row (0456) is its progress, its place and its completion marker.
# The loose tracks' changes come first; then it walks the library's albums with groups by the groups' own key. Each batch holds the corrections lock, for which
# Approve and Undo wait: a small one.
FILL_REASON = "flat-order"
FILL_ALBUMS = 100
FILL_LOOSE_TRACKS = 200
# How many albums have a group, and how many loose tracks a change, without its names, once per library, before the lock is taken.
_COUNT_FILLS_SQL = f"""
    with unopened as materialized (
      select libraries.id from library.libraries
      where not exists (select 1 from library.musicbrainz_correction_refresh_runs earlier
                        where earlier.library_id = libraries.id and earlier.reason = '{FILL_REASON}'))
    select unopened.id as library_id, waiting.albums + loose.tracks as albums
    from unopened
    cross join lateral (
      select count(distinct groups.album_key) as albums
      from library.local_album_musicbrainz_correction_groups groups
      where groups.library_id = unopened.id and groups.flat_artist is null) waiting
    cross join lateral (
      select count(distinct changes.track_id) as tracks from library.local_track_musicbrainz_corrections changes
      where changes.library_id = unopened.id and changes.flat_artist is null) loose;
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
# One batch of the loose tracks; a track stored again meanwhile has its names and keeps them.
_FILL_LOOSE_SQL = f"""
    with run as materialized (
      select run.id, run.library_id from library.musicbrainz_correction_refresh_runs run
      where run.reason = '{FILL_REASON}' and run.completed_at is null
      order by run.id limit 1
    ), batch as materialized (
      select distinct changes.library_id, changes.track_id from library.local_track_musicbrainz_corrections changes
      where changes.library_id = (select library_id from run) and changes.flat_artist is null
      order by changes.library_id, changes.track_id limit {FILL_LOOSE_TRACKS}
    ), held as materialized (  -- in the order every writer of several changes takes them (loose_track_states)
      select 1 from batch join library.local_track_musicbrainz_corrections changes
        on changes.library_id = batch.library_id and changes.track_id = batch.track_id
      order by changes.track_id, changes.field for no key update of changes
    ), filled as (
      update library.local_track_musicbrainz_corrections changes
      set flat_artist = named.flat_artist, flat_title = named.flat_title
      from (select batch.library_id, batch.track_id,
                   {FLAT_NAMES_SQL.format(title="matches.compared_album", artist="matches.compared_artist")}
            from batch join library.local_track_musicbrainz_matches matches
              on matches.library_id = batch.library_id and matches.track_id = batch.track_id) named
      where changes.library_id = named.library_id and changes.track_id = named.track_id and changes.flat_artist is null
        and (select count(*) from held) >= 0
      returning changes.track_id
    )
    update library.musicbrainz_correction_refresh_runs moved
    set checked_albums = least(moved.total_albums,
          moved.checked_albums + (select count(distinct track_id) from filled)::integer)
    from run where moved.id = run.id and exists (select 1 from batch)
    returning moved.id;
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
_FILL_DONE_SQL = fill_done_sql("flat_ready", FILL_REASON)
# Whether the active library's order is complete, so that Flat may read by it.
FLAT_READY_SQL = fill_ready_sql("flat_ready")


def unopened_fills(connection: object) -> list[dict]:
    """The libraries whose fill has not started, each with its albums to fill. Needs no lock."""
    return [dict(row) for row in connection.execute(_COUNT_FILLS_SQL).fetchall()]


def fill_flat_order(connection: object, *, unopened: list[dict]) -> bool:
    """One batch of the fill, in the caller's transaction and under the corrections lock; whether to call again."""
    for library in unopened:
        connection.execute(_OPEN_FILL_SQL, library)
    if unopened:
        connection.execute(_FILL_DONE_SQL)
    if not connection.execute(_OPEN_RUN_SQL).fetchall():
        return False
    if not connection.execute(_FILL_LOOSE_SQL).fetchall():
        connection.execute(_FILL_SQL)
        connection.execute(_FILL_DONE_SQL)
    return True
