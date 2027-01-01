"""Once per library: the loose tracks' waiting changes that differ in capitals alone are applied.

Compare rules 25 ask nobody about such a change. A track asked again stores it so (musicbrainz_loose_tracks.tag_changes);
these were stored before, and a track is asked again only after a month. What a person decided, or undid before, stays.

The run's row (0456) is its progress, its place and its completion marker, as the other one-time fills'
(edits_queue_flat_order): the background refresh walks the tracks with a change by their key, a batch per transaction.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime

from music_app.services.edits_queue_states import PENDING, leaving_hour_sql
from music_app.services.loose_track_states import CHANGES, many_changes_sql, write_many

REASON = "rules-25-loose"
BATCH_TRACKS = 200
_RUNS = "library.musicbrainz_correction_refresh_runs"
# Its size is the stored total of the waiting changes; a library with none (every new one) is complete at once.
_OPEN_SQL = f"""
    insert into {_RUNS} (library_id, reason, total_albums, completed_at)
    select libraries.id, '{REASON}', waiting.changes, case when waiting.changes = 0 then now() end
    from library.libraries
    cross join lateral (
      select greatest(coalesce(sum(counts.row_count), 0), 0)::bigint as changes
      from library.musicbrainz_correction_state_counts counts
      where counts.library_id = libraries.id and counts.section = '{PENDING}' and counts.grouping = 'loose_track') waiting
    where not exists (select 1 from {_RUNS} earlier
                      where earlier.library_id = libraries.id and earlier.reason = '{REASON}')
"""
_WAITS = "changes.state = 'review' and changes.decision is null and changes.written_at is null"
# The next tracks of the first open run, whose row is held: a refresh beside this one goes on after them.
_NEXT_TRACKS = f"""with run as materialized (
      select run.id, run.library_id, coalesce(run.cursor_album_key, '0')::bigint as after_track
      from {_RUNS} run where run.reason = '{REASON}' and run.completed_at is null
      order by run.id limit 1 for no key update
    ), batch as materialized (
      select run.library_id, following.track_id, following.waiting
      from run cross join lateral (
        select changes.track_id, count(*) filter (where {_WAITS}) as waiting
        from {CHANGES} changes
        where changes.library_id = run.library_id and changes.track_id > run.after_track
        group by changes.track_id order by changes.track_id limit %(limit)s
      ) following
    )"""
# Past the last track the run completes. No row: no run is open.
_MOVE_ON = f"""update {_RUNS} moved
    set cursor_album_key = coalesce((select max(track_id) from batch)::text, moved.cursor_album_key),
        checked_albums = case when exists (select 1 from batch) then least(moved.total_albums,
          moved.checked_albums + (select sum(waiting) from batch)::bigint) else moved.total_albums end,
        completed_at = case when not exists (select 1 from batch) then now() end
    from run where moved.id = run.id
    returning (select count(*) from written) as written"""
_APPLY_SQL = many_changes_sql(
    _NEXT_TRACKS, source="batch", result=_MOVE_ON,
    sets=f"""state = 'certain', leaves_at = {leaving_hour_sql("%(now)s::timestamptz")}""",
    where=f"""changes.library_id = batch.library_id and changes.track_id = batch.track_id and {_WAITS}
      and not changes.after_undo and changes.field in ('title', 'artist', 'album') and changes.current_value <> ''
      and lower(changes.current_value) = lower(changes.proposed_value)""")


def open_runs(connection: object) -> None:
    connection.execute(_OPEN_SQL)


def apply_batch(connection: object, *, now: datetime) -> Mapping[str, object] | None:
    """The next batch, in the caller's transaction: how many changes it applied (``written``); None once all is done."""
    return write_many(connection, _APPLY_SQL, {"now": now, "limit": BATCH_TRACKS})
