"""The stored state of a loose track's change (0961): its short key, the states' names for it, and the writes of many
changes that tell the states' totals once for the whole statement.

A key has a letter for each thing the state is read from: (c)ertain or (r)eview; the decision, (a)pproved or (u)ndone;
(w)ritten; (f)ailed, its last write; (l)eft the queue, as the refresh marks it. A dash stands for none.
"""
from __future__ import annotations

import sys
from collections.abc import Callable, Iterable, Mapping
from contextlib import ExitStack
from functools import partial
from itertools import product
from typing import Any

from psycopg import Error, Rollback, Transaction
from psycopg.rows import dict_row

from music_app.services import edits_queue_states as states

CHANGES = "library.local_track_musicbrainz_corrections"


def _state_of(key: str) -> str | None:
    """The section the states' totals count the key under, as library.loose_track_state tells it; None: nowhere."""
    certain, decision, written, failed, left = key[0] == "c", key[1], key[2] == "w", key[3] == "f", key[4] == "l"
    if decision == "u" or written:
        if left:
            return None
        # Undone while it waited for approval, it stays under the waiting changes.
        return states.WRITTEN if decision != "u" else states.UNDONE if certain or written else states.UNDONE_WAITED
    if decision == "a":
        state = ((states.FAILED_CHOSEN if failed else states.CHOSEN) if certain
                 else states.FAILED_APPROVED if failed else states.APPROVED)
    elif certain:
        state = states.FAILED_APPLIED if failed else states.APPLIED
    else:
        return None if left else states.PENDING
    return states.left_section(state) if left else state


STATE_OF_KEY = {key: _state_of(key) for key in map("".join, product("cr", "-au", "-w", "-f", "-l"))}


def keys_of(stored: Iterable[str]) -> list[str]:
    """The keys of the ``stored`` states."""
    wanted = set(stored)
    return [key for key, state in STATE_OF_KEY.items() if state in wanted]


def listed_keys(section: str | None = None) -> list[str]:
    """The keys of the changes a queue without a filter lists, of its ``section`` or of both."""
    return keys_of(state for state, of in states.SECTION_OF.items() if section in (None, of))


# While a transaction's setting says "statement", the statement counts its changes itself and the table's trigger lets
# them pass. Both ask the same setting, so each change is counted once, whoever sets it or forgets to.
_COUNTS = "album_haven.loose_counts"
_COUNTED = f"""counted as (
      insert into library.musicbrainz_correction_state_counts
        (library_id, section, grouping, leaves_at, album_count, row_count)
      select library_id, section, 'loose_track', leaves_at, sum(moved), sum(moved)
      from (select library_id, library.loose_track_state(state_key) as section, leaves_at, moved
            from (select library_id, key_before as state_key, leaves_before as leaves_at, -count(*) as moved
                  from written group by 1, 2, 3
                  union all
                  select library_id, state_key, leaves_at, count(*) from written group by 1, 2, 3) keys) changed
      where section <> 'state_gone' and current_setting('{_COUNTS}', true) = 'statement'
      group by library_id, section, leaves_at having sum(moved) <> 0
    )"""


def many_changes_sql(ctes: str, *, sets: str, source: str, where: str,
                     result: str = "select count(*) as written from written") -> str:
    """The update, for write_many, that ``sets`` the ``changes`` which meet ``where`` with ``source`` (names of ``ctes``,
    a WITH list). Its one row: ``result``, of the changes ``written``.

    The rows are locked first, by track and field: the order in which every writer of several changes takes them. So no
    two wait for each other, and the key a change leaves is the one it has when it is written."""
    return f"""{ctes}, held as materialized (
      select changes.library_id, changes.track_id, changes.field, changes.state_key, changes.leaves_at
      from {source}, {CHANGES} changes where {where}
      order by changes.track_id, changes.field
      for no key update of changes
    ), written as (
      update {CHANGES} changes set {sets}
      from held
      where changes.library_id = held.library_id and changes.track_id = held.track_id and changes.field = held.field
      returning changes.library_id, changes.track_id, changes.state_key, changes.leaves_at,
                held.state_key as key_before, held.leaves_at as leaves_before
    ), {_COUNTED}
    {result}
"""


def write_many(connection: Any, statement: str, params: Mapping[str, object], *,
               first: Callable[[], object] | None = None) -> dict[str, object]:
    """The one row of many_changes_sql's ``statement``, whose changes are told to the totals once. The setting ends with
    the statement; an error ends it with the transaction, or with the savepoint that ``first`` sets. All are sent
    together and answered in one trip."""
    handled = sys.exc_info()[1]
    try:
        with connection.pipeline():
            if first is not None:
                first()
            connection.execute(f"select set_config('{_COUNTS}', 'statement', true)")
            answer = connection.cursor(row_factory=dict_row).execute(statement, params)
            connection.execute(f"select set_config('{_COUNTS}', '', true)")
    except Error as raised:
        # What failed comes first. The end of the pipeline can raise over it that the rest was not run. An error the
        # caller was handling already stands before both and is not this write's.
        failed = raised
        while isinstance(failed.__context__, Error) and failed.__context__ is not handled:
            failed = failed.__context__
        raise failed from None
    return answer.fetchone()


def held_folders_sql(decided: str) -> str:
    """For with_folders_held, further members of a WITH list: they lock the untagged folders (0952) of the songs whose
    album or artist is ``decided`` (a FROM item with each change's field and its song's untagged_folder_id), as far as no
    one else has them. ``busy`` is the first of the others, if any."""
    return f""", wanted as materialized (
      select distinct decided.untagged_folder_id as id from {decided} decided
      where decided.field in ('album', 'artist') and decided.untagged_folder_id is not null
    ), taken as materialized (
      select folders.id from library.untagged_folder_matches folders where folders.id in (select id from wanted)
      for no key update skip locked
    ), busy as materialized (
      select id from wanted where id not in (select id from taken) order by id limit 1
    )"""


# Before a statement's own changes: the condition is read before any row, so the folders are locked first, and where one
# is busy no change is locked or written.
FOLDERS_HELD_SQL = "(select count(*) from busy) = 0"


def with_folders_held(connection: Any, statement: str, params: Mapping[str, object], *,
                      in_transaction: bool = False) -> Mapping[str, object]:
    """write_many's row of ``statement``, which takes the folders of a decision (held_folders_sql), all of them or none,
    before its changes (the change's trigger writes the folder), as the folder's own work and a file's removal take them.
    A scan marks its folders in the order it writes their files, in one transaction: so where one is taken (the row's
    ``busy``), those held are given back before the wait for it, and nobody can wait for this decision meanwhile. Then
    it is tried anew. Each try is a transaction, or a savepoint of the one that is open (``in_transaction``)."""
    while True:
        with ExitStack() as tried:
            if in_transaction:
                # In a pipeline connection.transaction() waits for the savepoint; its block itself, entered there, does not.
                savepoint = partial(tried.enter_context, Transaction(connection.cursor().connection))
            else:
                savepoint = None
                tried.enter_context(connection.transaction())
            row = write_many(connection, statement, params, first=savepoint)
            if row["busy"] is None:
                return row
            raise Rollback
        with connection.transaction(force_rollback=True):
            connection.execute("select 1 from library.untagged_folder_matches where id = %s for no key update",
                               (row["busy"],))


# Before a statement that writes several changes of one track: they are locked in the same order. The condition is read
# before any row, so the locks are taken even where that statement finds nothing to write.
HOLD_TRACK_SQL = f"""with held as materialized (
      select 1 from {CHANGES} where library_id = %(library_id)s and track_id = %(track_id)s order by field for update
    )"""
HELD_SQL = "(select count(*) from held) >= 0"
