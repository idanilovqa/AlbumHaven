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
"""
from __future__ import annotations

from collections.abc import Callable, Mapping

# A new version runs the pass once more.
VERSION = 2
PASS = "bonus_joins"
BATCH_JOINS = 500

_TOTAL_SQL = "select count(*) as total from library.album_bonus_joins where library_id = %(library_id)s"
_BATCH_SQL = """
    select last_id, seen, queued
    from library.queue_stored_album_bonus_joins(%(library_id)s, %(after)s, %(limit)s)
"""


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
        batch = connection.execute(_BATCH_SQL, {"library_id": library_id, "after": int(state["resume_after"]),
                                                "limit": int(batch_joins)}).fetchone()
        if not int(batch["seen"]):
            passes.mark_ready(connection, library_id, PASS)
            connection.commit()
            if result["queued"]:
                album_separation_drain.queue_drain(config)
            report(f"Done: {result['queued']} stored bonus joins are queued; the pass is marked ready.")
            return {**result, "ready": True}
        name_main_songs(connection, library_id, int(state["resume_after"]), int(batch["last_id"]))
        progress = passes.advance(connection, library_id, PASS, resume_after=int(batch["last_id"]),
                                  done=int(batch["seen"]), changed=int(batch["queued"]))
        connection.commit()
        report(f"Checked {int(progress['done'])} of {int(progress['total'])} stored bonus joins "
               f"({int(batch['queued'])} queued in this batch)")
