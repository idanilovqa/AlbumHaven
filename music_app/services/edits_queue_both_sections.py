"""The albums of a kind that wait for approval and are applied at once (0986), so that its heading counts each once.

The queue's counts are kept for each section. Beside its groups an album with changes of a kind in both sections keeps
one more, in a section of its own, whose stored total the heading takes off. It leaves as soon as one of the two does.
"""
from __future__ import annotations

from collections.abc import Mapping

BOTH = "both"
# Of ``listed``, the queue's rows: when the album's kind stops standing in both sections, and that it does now.
LEAVES_AT_SQL = """least(max({row}.leaves_at) filter (where {row}.section = 'review'),
                   max({row}.leaves_at) filter (where {row}.section = 'applied'))"""
IN_BOTH_SQL = "min({row}.section) <> max({row}.section)"

# The one-time fill of the albums stored before 0986, from their stored groups alone: it compares nothing, stores no
# other group anew, and writes only for the albums in both sections. Its run row (0456) is its progress, its place and
# its completion marker. Each batch holds the corrections lock, for which Approve and Undo wait.
FILL_REASON = "queue-both-sections"
FILL_ALBUMS = 200
_COUNT_FILL_SQL = f"""
    select active_library.library_id, (
      select count(distinct groups.album_key) from library.local_album_musicbrainz_correction_groups groups
      where groups.library_id = active_library.library_id) as albums
    from active_library
    where not exists (select 1 from library.musicbrainz_correction_refresh_runs earlier
                      where earlier.library_id = active_library.library_id and earlier.reason = '{FILL_REASON}');
"""
# A library with nothing to fill (every new one) is complete at once.
_OPEN_FILL_SQL = f"""
    insert into library.musicbrainz_correction_refresh_runs (library_id, reason, total_albums, completed_at)
    select %(library_id)s, '{FILL_REASON}', %(albums)s, case when %(albums)s = 0 then now() end
    where not exists (select 1 from library.musicbrainz_correction_refresh_runs earlier
                      where earlier.library_id = %(library_id)s and earlier.reason = '{FILL_REASON}');
"""
# One batch: the next albums by the groups' own key, and the run moves on; past the last album it completes. An album
# stored meanwhile has its group already.
_FILL_SQL = f"""
    , run as materialized (
      select run.id, run.library_id, coalesce(run.cursor_album_key, '') as cursor
      from active_library
      join library.musicbrainz_correction_refresh_runs run on run.library_id = active_library.library_id
      where run.reason = '{FILL_REASON}' and run.completed_at is null
      order by run.id limit 1
    ), batch as materialized (
      select distinct groups.library_id, groups.album_key
      from library.local_album_musicbrainz_correction_groups groups
      where groups.library_id = (select library_id from run) and groups.album_key > (select cursor from run)
      order by groups.library_id, groups.album_key limit {FILL_ALBUMS}
    ), added as (
      insert into library.local_album_musicbrainz_correction_groups
        (library_id, album_key, section, grouping, sort_title, flat_artist, flat_title, row_count, leaves_at, album_count)
      select own.library_id, own.album_key, '{BOTH}', own.grouping, max(own.sort_title), max(own.flat_artist),
             max(own.flat_title), 1, {LEAVES_AT_SQL.format(row="own")}, 1
      from batch
      cross join lateral (
        select * from library.local_album_musicbrainz_correction_groups groups
        where groups.library_id = batch.library_id and groups.album_key = batch.album_key
          and groups.section in ('review', 'applied') and groups.leaves_at > %(now)s offset 0
      ) own
      group by own.library_id, own.album_key, own.grouping
      having {IN_BOTH_SQL.format(row="own")}
      on conflict do nothing
      returning library_id, section, grouping, leaves_at
    ), moved as (
      update library.musicbrainz_correction_refresh_runs moved
      set cursor_album_key = coalesce((select max(album_key) from batch), moved.cursor_album_key),
          checked_albums = case when exists (select 1 from batch)
            then least(moved.total_albums, moved.checked_albums + (select count(*) from batch)::integer)
            else moved.total_albums end,
          completed_at = case when not exists (select 1 from batch) then now() end
      from run where moved.id = run.id
    )
    select run.id, added.library_id, added.section, added.grouping, added.leaves_at::text as leaves_at
    from run left join added on true;
"""
# Whether every album of the active library has its group: until then a heading counts as it did.
READY_SQL = f"""exists (select 1 from library.musicbrainz_correction_refresh_runs filled
                    where filled.library_id = active_library.library_id and filled.reason = '{FILL_REASON}'
                      and filled.completed_at is not null)"""


def unopened_fill(connection: object, *, active_library: str) -> list[dict]:
    """The active library while its fill has not started, with its albums. Needs no lock."""
    return [dict(row) for row in connection.execute(active_library + _COUNT_FILL_SQL).fetchall()]


def fill_batch(connection: object, *, unopened: list[Mapping[str, object]], active_library: str,
               now: object) -> list[dict] | None:
    """One batch, in the caller's transaction and under the corrections lock: the groups it added, whose totals are to
    be folded; None when no fill is open."""
    for library in unopened:
        connection.execute(_OPEN_FILL_SQL, library)
    rows = [dict(row) for row in connection.execute(active_library + _FILL_SQL, {"now": now}).fetchall()]
    return [row for row in rows if row["section"] is not None] if rows else None
