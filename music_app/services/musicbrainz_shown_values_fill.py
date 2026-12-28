"""The one-time refresh of the values the app shows for a library's waiting changes, once their rule changed.

The shown values are stored beside the tags (musicbrainz_corrections_postgres._SYNC_SQL) as an album is refreshed. This
walks the albums whose stored values the changed rule may change: those with a waiting change of the album's own fields,
and those with a waiting change that names its track. Its run row (0456) is its progress, its place and its completion
marker; it compares no album again and changes no correction, decision or tag.
"""
from __future__ import annotations

from typing import Callable

FILL_REASON = "shown-values"
# Each batch holds the corrections lock, for which Approve and Undo wait: a small one.
FILL_ALBUMS = 50
_WAITING_SQL = """correction.mode = 'review' and (correction.field in ('album', 'album_artist', 'edition', 'year')
             or correction.local_track_id is not null and correction.field in ('title', 'artist', 'track_number'))"""
# How many albums there are, once per library, before the lock is taken: the one read of all its changes.
_COUNT_FILLS_SQL = f"""
    with unopened as materialized (
      select libraries.id from library.libraries
      where not exists (select 1 from library.musicbrainz_correction_refresh_runs earlier
                        where earlier.library_id = libraries.id and earlier.reason = '{FILL_REASON}'))
    select unopened.id as library_id, waiting.albums
    from unopened
    cross join lateral (
      select count(distinct correction.album_key) as albums
      from library.local_album_musicbrainz_correction_rows correction
      where correction.library_id = unopened.id and {_WAITING_SQL}) waiting;
"""
# A library with nothing to refresh (every new one) is complete at once.
_OPEN_FILL_SQL = f"""
    insert into library.musicbrainz_correction_refresh_runs (library_id, reason, total_albums, completed_at)
    select %(library_id)s, '{FILL_REASON}', %(albums)s, case when %(albums)s = 0 then now() end
    where not exists (select 1 from library.musicbrainz_correction_refresh_runs earlier
                      where earlier.library_id = %(library_id)s and earlier.reason = '{FILL_REASON}');
"""
_OPEN_RUN_SQL = f"""
    select run.id, run.library_id, coalesce(run.cursor_album_key, '') as cursor
    from library.musicbrainz_correction_refresh_runs run
    where run.reason = '{FILL_REASON}' and run.completed_at is null order by run.id limit 1;
"""
_NEXT_ALBUMS_SQL = f"""
    select distinct correction.album_key
    from library.local_album_musicbrainz_correction_rows correction
    where correction.library_id = %(library_id)s and correction.album_key > %(cursor)s and {_WAITING_SQL}
    order by correction.album_key limit {FILL_ALBUMS};
"""
_MOVE_FILL_SQL = """
    update library.musicbrainz_correction_refresh_runs run
    set cursor_album_key = %(cursor)s, checked_albums = least(run.total_albums, run.checked_albums + %(albums)s)
    where run.id = %(run_id)s;
"""
_COMPLETE_FILL_SQL = """
    update library.musicbrainz_correction_refresh_runs run
    set checked_albums = run.total_albums, completed_at = now()
    where run.id = %(run_id)s;
"""


def unopened_fills(connection: object) -> list[dict]:
    """The libraries whose refresh has not started, each with its albums. Needs no lock."""
    return [dict(row) for row in connection.execute(_COUNT_FILLS_SQL).fetchall()]


def fill_shown_values(connection: object, *, unopened: list[dict],
                      store: Callable[[list[str]], tuple[str, ...]]) -> tuple[bool, tuple[str, ...]]:
    """One batch, in the caller's transaction and under the corrections lock: whether to call again, and the albums
    whose shown values changed. ``store`` stores the shown values of the given albums."""
    for library in unopened:
        connection.execute(_OPEN_FILL_SQL, library)
    runs = connection.execute(_OPEN_RUN_SQL).fetchall()
    if not runs:
        return False, ()
    run = dict(runs[0])
    keys = [str(dict(row)["album_key"]) for row in connection.execute(
        _NEXT_ALBUMS_SQL, {"library_id": run["library_id"], "cursor": run["cursor"]}).fetchall()]
    if not keys:
        connection.execute(_COMPLETE_FILL_SQL, {"run_id": run["id"]})
        return True, ()  # Another library's run may be open; the next call finds out.
    changed = store(keys)
    connection.execute(_MOVE_FILL_SQL, {"run_id": run["id"], "cursor": keys[-1], "albums": len(keys)})
    return True, changed
