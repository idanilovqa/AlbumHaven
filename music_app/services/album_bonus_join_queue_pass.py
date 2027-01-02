"""The one-time queueing of stored bonus-only joins (migration 0484), and since version 2 the naming of the songs their
main albums had when they were decided (0951).

A join is applied by the separation pass, which a stored join queues itself for (0484's triggers). A join stored
before those triggers existed waits in no queue until the matcher decides its artist again. This pass queues them
once per library from the grouping passes' worker job (one_time_grouping_passes), after copy labels; never on a
request, at a start-up of a library that has run it, or in a watcher pass. It reads the library's stored joins by
id in keyed batches (``library.queue_stored_album_bonus_joins``: the next rows after the resume point, and the
albums of those joined and not applied queued in the same statement), and its row
(library.one_time_grouping_passes, 'bonus_joins') moves its resume point in each batch's commit. A stopped run
resumes after its last committed batch; a row of the current version with status 'ready' is the completion marker.
Once ready, it wakes the separation pass if it queued anything.

Version 2: each batch also names the main album's own songs of the joins applied before 0951, where they are still the
songs decided (album_bonus_join_apply.name_main_songs), in the batch's commit. The others stay without.

Version 3 repairs what the folder rule did while it did not know the songs of a join (it made them a part album of
their main album). An applied join with a song on another album than its main album is queued too (0963), and the
separation pass puts the songs on the main album again. A join that ended for it is restored first, in the batch's
commit, without being matched again: one the matcher decided, apart as "album changed", whose main album still
exists, whose songs are all on a part album of that main album and are still the songs decided. It is then queued
as the applied join it was. Any other join that is apart, the user's among them, is left as it is.

Version 4 queues the main album of an applied join whose songs another applied join of that album names too: the
separation pass ends the earlier one (album_bonus_join_apply, ``superseded``).

Version 5 queues once more the joins decided and not applied: two albums whose covers differ join now unless both
covers were chosen in the app (album_part_carry_over.BONUS_JOIN_CHOICES_DIFFER_SQL), and nothing else tells the
separation pass to look at those again.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping

# A new version runs the pass once more.
VERSION = 5
PASS = "bonus_joins"
BATCH_JOINS = 500

_TOTAL_SQL = "select count(*) as total from library.album_bonus_joins where library_id = %(library_id)s"
_BATCH_SQL = """
    select last_id, seen, queued
    from library.queue_stored_album_bonus_joins(%(library_id)s, %(after)s, %(limit)s)
"""
# The next batch's joins that ended as "album changed" with all their songs on a part album of their main album,
# which still exists: each with its songs as they are, for the comparison with the songs decided. One lookup per song.
_ENDED_BY_THE_SPLIT_SQL = """
    select joins.id, joins.bonus_signature, held.songs
    from (select next.id from library.album_bonus_joins next
          where next.library_id = %(library_id)s and next.id > %(after)s
          order by next.id limit %(limit)s) batch
    join library.album_bonus_joins joins on joins.id = batch.id
    join library.local_albums main on main.library_id = joins.library_id and main.album_key = joins.main_album_key
    cross join lateral (
      select count(*) as found, bool_and(starts_with(albums.album_key, joins.main_album_key || '::part::')) as on_a_part,
        jsonb_agg(jsonb_build_object('track_id', tracks.id, 'title', tracks.title, 'disc_number', tracks.disc_number,
                                     'track_number', tracks.track_number,
                                     'duration_seconds', tracks.duration_seconds)) as songs
      from unnest(joins.bonus_track_ids) wanted(id)
      join library.local_tracks tracks on tracks.id = wanted.id and tracks.library_id = joins.library_id
      join library.local_albums albums on albums.id = tracks.album_id) held
    where joins.state = 'apart' and joins.reason = 'album_changed' and joins.source = 'musicbrainz'
      and held.found = cardinality(joins.bonus_track_ids) and held.on_a_part
"""
_RESTORE_SQL = """
    update library.album_bonus_joins joins
    set state = 'joined', reason = null, applied_at = now(),
        (main_album_id, main_title) = (
          select main.id, main.title from library.local_albums main
          where main.library_id = joins.library_id and main.album_key = joins.main_album_key)
    where joins.id = any(%(ids)s::bigint[]) and joins.state = 'apart' and joins.reason = 'album_changed'
"""
# The next batch's main albums with a song in two applied joins, queued as 0945's functions queue an album.
_QUEUE_DOUBLED_SQL = """
    with batch as (
      select next.id, next.library_id, next.main_album_key, next.bonus_track_ids, next.applied_at
      from library.album_bonus_joins next
      where next.library_id = %(library_id)s and next.id > %(after)s order by next.id limit %(limit)s
    )
    insert into library.album_separation_due (library_id, album_id)
    select distinct main.library_id, main.id
    from batch
    join library.album_bonus_joins other
      on other.library_id = batch.library_id and other.main_album_key = batch.main_album_key and other.id <> batch.id
     and other.applied_at is not null and other.bonus_track_ids && batch.bonus_track_ids
    join library.local_albums main on main.library_id = batch.library_id and main.album_key = batch.main_album_key
    where batch.applied_at is not null
    on conflict (library_id, album_id, marked_xid) do update set waiting = false
    returning album_id
"""


def restore_joins_the_split_ended(connection, library_id: int, after: int, limit: int) -> int:
    """Make the next batch's joins that the split ended applied joins again; returns how many."""
    from music_app.services.album_bonus_joins import songs_signature

    ids = [int(row["id"]) for row in connection.execute(
        _ENDED_BY_THE_SPLIT_SQL, {"library_id": library_id, "after": after, "limit": limit}).fetchall()
        if songs_signature(row["songs"]) == row["bonus_signature"]]
    if ids:
        connection.execute(_RESTORE_SQL, {"ids": ids})
    return len(ids)


def apply(connection, config: Mapping[str, object], *, report: Callable[[str], None],
          batch_joins: int = BATCH_JOINS, stopped: Callable[[], bool] = lambda: False) -> dict[str, object]:
    """Run or resume the pass. ``connection`` is a connection of its own: each batch commits on it; a ``stopped``
    run ends after its last committed batch."""
    from music_app.services import album_separation_drain
    from music_app.services import one_time_grouping_passes as passes
    from music_app.services.album_bonus_join_apply import name_main_songs

    while True:
        library = connection.execute(passes._LIBRARY_SQL).fetchone()
        if library is None:
            raise RuntimeError("The library is not set up yet. Start the app once, then run the pass.")
        library_id = int(library["library_id"])
        state = passes.state(connection, library_id, PASS, VERSION, lambda: int(connection.execute(
            _TOTAL_SQL, {"library_id": library_id}).fetchone()["total"]))
        result = {"done": int(state["done"]), "total": int(state["total"]), "queued": int(state["changed"])}
        if state["status"] == "ready":
            connection.commit()
            return {**result, "ready": True}
        if stopped():
            connection.rollback()
            return {**result, "ready": False}
        restore_joins_the_split_ended(connection, library_id, int(state["resume_after"]), int(batch_joins))
        batch = connection.execute(_BATCH_SQL, {"library_id": library_id, "after": int(state["resume_after"]),
                                                "limit": int(batch_joins)}).fetchone()
        if not int(batch["seen"]):
            passes.mark_ready(connection, library_id, PASS)
            connection.commit()
            if result["queued"]:
                album_separation_drain.queue_drain(config)
            report(f"Done: {result['queued']} stored bonus joins are queued; the pass is marked ready.")
            return {**result, "ready": True}
        doubled = connection.execute(_QUEUE_DOUBLED_SQL, {
            "library_id": library_id, "after": int(state["resume_after"]), "limit": int(batch_joins)}).fetchall()
        queued = int(batch["queued"]) + len(doubled)
        name_main_songs(connection, library_id, int(state["resume_after"]), int(batch["last_id"]))
        progress = passes.advance(connection, library_id, PASS, resume_after=int(batch["last_id"]),
                                  done=int(batch["seen"]), changed=queued)
        connection.commit()
        report(f"Checked {int(progress['done'])} of {int(progress['total'])} stored bonus joins "
               f"({queued} queued in this batch)")
