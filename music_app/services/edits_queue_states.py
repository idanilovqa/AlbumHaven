"""The Edits Queue by state (0961): the stored states of its changes, what the filter's choices mean in them, and the
one-time fill of the albums stored before.

Every change is in exactly one stored state, so any choice of several is a sum of them and no change is counted twice.
"""
from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import NamedTuple

PENDING, APPROVED, APPROVED_SHOWN = "state_pending", "state_approved", "state_approved_shown"
APPLIED, CHOSEN, APPLIED_SHOWN = "state_applied", "state_chosen", "state_applied_shown"
# HELD: its write was taken back ("Undo write"), and it waits for approval again.
WRITTEN, UNDONE, HELD = "state_written", "state_undone", "state_held"
# Undone while it waited for approval: it stays listed as undone where it was, under the waiting changes.
UNDONE_WAITED = "state_undone_waited"
FAILED_APPROVED, FAILED_APPLIED, FAILED_CHOSEN = "state_failed_approved", "state_failed_applied", "state_failed_chosen"
# The queue's section that lists each stored state.
SECTION_OF = {PENDING: "review", APPROVED: "review", APPROVED_SHOWN: "review", HELD: "review", FAILED_APPROVED: "review",
              APPLIED: "applied", CHOSEN: "applied", APPLIED_SHOWN: "applied", WRITTEN: "applied", UNDONE: "applied",
              UNDONE_WAITED: "review",
              FAILED_APPLIED: "applied", FAILED_CHOSEN: "applied"}
STORED_STATES = tuple(SECTION_OF)
# The stored states of the changes a decision takes, by the state the queue shows them in (its actions name those).
DECIDED_FROM = {"pending": (PENDING, HELD), "approved": (APPROVED, APPROVED_SHOWN, FAILED_APPROVED),
                "applied": (APPLIED, CHOSEN, APPLIED_SHOWN, FAILED_APPLIED, FAILED_CHOSEN)}
# What Write to files writes: these, and those applied by themselves where the library writes automatic changes.
_ASKED_FOR = (APPROVED, CHOSEN, FAILED_APPROVED, FAILED_CHOSEN)
_AUTOMATIC = (APPLIED, FAILED_APPLIED)
WRITTEN_BY_A_RUN = (*_ASKED_FOR, *_AUTOMATIC)
# One of these that left the queue is still written, so its group stays, under a section of its own: a read of the
# listed changes of a state never meets the ones that left.
LEFT_PREFIX = "state_left_"
LEFT_SECTION_SQL = f"'{LEFT_PREFIX}' || substr({{state}}, {len('state_') + 1})"


# A finished row (applied, written or undone) leaves the Edits Queue this long after it finished, at the next full
# hour, as Clear applied does; the hour bounds how many leaving times a kind's totals hold. Hours, not days: a day's
# length follows the session's time zone.
QUEUE_KEEPS_FINISHED_HOURS = 7 * 24


def leaving_hour_sql(finished_at: str) -> str:
    """When a row that finished at ``finished_at`` leaves the Edits Queue."""
    return f"""date_trunc('hour', {finished_at} + interval '{QUEUE_KEEPS_FINISHED_HOURS + 1} hours'
        - interval '1 microsecond', 'UTC')"""


def left_section(state: str) -> str:
    return LEFT_PREFIX + state[len("state_"):]


LEFT_SECTIONS = tuple(left_section(state) for state in WRITTEN_BY_A_RUN)
TO_WRITE = "to_write"
# The filter's choices in the order it lists them. "To be written" holds exactly what the button counts, so a change
# that could not be written, or one applied and still to be written, is found under both of its choices.
CHOICES = {"pending": (PENDING, HELD), TO_WRITE: _ASKED_FOR, "applied": (APPLIED, CHOSEN, APPLIED_SHOWN, APPROVED_SHOWN),
           "written": (WRITTEN,), "undone": (UNDONE, UNDONE_WAITED), "failed": (FAILED_APPROVED, FAILED_APPLIED, FAILED_CHOSEN)}

# The stored state of a listed row: ``state`` as the queue shows it, ``shown_only`` and ``chosen`` (approved),
# ``held`` and ``failed``, whether its last write left the file as it was.
STATE_SQL = f"""case state
        when 'pending' then case when held then '{HELD}' else '{PENDING}' end when 'undone' then case when mode = 'review' then '{UNDONE_WAITED}' else '{UNDONE}' end
        when 'written' then '{WRITTEN}'
        when 'finished' then '{WRITTEN}'
        when 'approved' then case when shown_only then '{APPROVED_SHOWN}' when failed then '{FAILED_APPROVED}'
                                  else '{APPROVED}' end
        else case when shown_only then '{APPLIED_SHOWN}'
                  when chosen then case when failed then '{FAILED_CHOSEN}' else '{CHOSEN}' end
                  when failed then '{FAILED_APPLIED}' else '{APPLIED}' end end"""
# 0961's index of these groups; a statement that is to use it repeats this.
STORED_SQL = "left(groups.section, 6) = 'state_'"


class QueueFilter(NamedTuple):
    """A filtered queue: the stored ``states`` it lists, the ``kinds`` (None: every one), and of the states those listed
    also after they left the queue (``left``), because Write to files still writes them."""

    states: tuple[str, ...]
    kinds: tuple[str, ...] | None
    left: tuple[str, ...]

    def of_section(self, section: str) -> list[str]:
        return [state for state in self.states if SECTION_OF[state] == section]

    def stored(self, section: str | None = None) -> list[str]:
        """The sections its groups are stored under, of the queue's ``section`` or of both: its states', and for those
        listed after they left the queue also theirs."""
        states = self.states if section is None else self.of_section(section)
        return [*states, *(left_section(state) for state in states if state in self.left)]

    @property
    def params(self) -> dict[str, object]:
        return {"states": list(self.states), "states_left": list(self.left), "stored": self.stored(),
                "state_kinds": None if self.kinds is None else list(self.kinds)}


def choices(*, automatic: bool) -> list[dict[str, object]]:
    """The filter's choices as its menu takes them: the stored states each holds (``states``), and those of them it
    also lists after they left the queue (``left``). ``automatic``: Write to files also writes the changes applied by
    themselves."""
    written = (*_ASKED_FOR, *(_AUTOMATIC if automatic else ()))
    return [{"key": key, "states": list(written if key == TO_WRITE else states), "left": list(written if key == TO_WRITE else ())}
            for key, states in CHOICES.items()]


def queue_filter(states: Collection[str], left: Collection[str], kinds: Collection[str]) -> QueueFilter:
    """The filter of the chosen stored ``states`` (none: every one the queue lists) and ``kinds`` (none: every one). ValueError for a
    state that is not one."""
    if not {*states, *left} <= set(STORED_STATES) or not set(left) <= set(states):
        raise ValueError("an unknown state")
    return QueueFilter(tuple(state for state in STORED_STATES if not states or state in states),
                       tuple(dict.fromkeys(kinds)) or None, tuple(dict.fromkeys(left)))


def in_queue_sql(row: str, section: str = "section") -> str:
    """Whether a stored group (or a total) is still listed, or left and still to be written: one stored as left, or one
    of a state listed after it left whose hour has passed and that the refresh has not moved yet."""
    return (f"({row}.leaves_at > %(now)s or left({row}.{section}, {len(LEFT_PREFIX)}) = '{LEFT_PREFIX}'"
            f" or {row}.{section} = any(%(states_left)s::text[]))")


# The fill of the albums stored before 0961: the active library's, whose groups the app stores. Its run row (0456) is
# its progress, its place and its completion marker. Each batch holds the corrections lock, for which Approve and Undo
# wait: a small one, of whole albums stored anew by their own rows.
FILL_REASON = "queue-states"
FILL_ALBUMS = 25
_COUNT_FILL_SQL = f"""
    select active_library.library_id, (
      select count(*) from (
        select groups.album_key from library.local_album_musicbrainz_correction_groups groups
        where groups.library_id = active_library.library_id
        union
        select correction.album_key from library.local_album_musicbrainz_correction_rows correction
        where correction.library_id = active_library.library_id) stored) as albums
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
_BATCH_SQL = f"""
    , run as materialized (
      select run.id, run.library_id, coalesce(run.cursor_album_key, '') as cursor
      from active_library
      join library.musicbrainz_correction_refresh_runs run on run.library_id = active_library.library_id
      where run.reason = '{FILL_REASON}' and run.completed_at is null
      order by run.id limit 1
    )
    select run.id, batch.album_key from run
    left join lateral (
      -- An album with groups, and one with rows alone: before 0961 a release found by sound and undone had no group.
      select stored.album_key from (
        (select distinct groups.album_key from library.local_album_musicbrainz_correction_groups groups
         where groups.library_id = run.library_id and groups.album_key > run.cursor
         order by groups.album_key limit {FILL_ALBUMS})
        union
        (select distinct correction.album_key from library.local_album_musicbrainz_correction_rows correction
         where correction.library_id = run.library_id and correction.album_key > run.cursor
         order by correction.album_key limit {FILL_ALBUMS})
      ) stored
      order by stored.album_key limit {FILL_ALBUMS}
    ) batch on true
    order by batch.album_key;
"""
_MOVE_ON_SQL = """
    update library.musicbrainz_correction_refresh_runs run
    set cursor_album_key = coalesce(%(cursor)s, run.cursor_album_key),
        checked_albums = case when %(cursor)s::text is null then run.total_albums
                              else least(run.total_albums, run.checked_albums + %(albums)s) end,
        completed_at = case when %(cursor)s::text is null then now() end
    where run.id = %(id)s;
"""
# A library's fills that are complete, one row a library (0995): the queue's reads ask it by the library's key, and
# never look through the runs, which grow with every refresh.
FILLS = "library.musicbrainz_edits_queue_fills"


def fill_done_sql(column: str, reason: str) -> str:
    """Marks ``column`` for each library whose run of ``reason`` is complete and not marked yet: run in the
    transaction that opened or moved on a run, so a fill and its answer are one change."""
    return f"""
    insert into {FILLS} (library_id, {column})
    select run.library_id, true from library.musicbrainz_correction_refresh_runs run
    where run.reason = '{reason}' and run.completed_at is not null
      and not exists (select 1 from {FILLS} done where done.library_id = run.library_id and done.{column})
    on conflict (library_id) do update set {column} = true;
"""


def fill_ready_sql(column: str) -> str:
    """Whether the active library's fill is complete: one row by its key."""
    return f"""coalesce((select done.{column} from {FILLS} done
                        where done.library_id = active_library.library_id), false)"""


_FILL_DONE_SQL = fill_done_sql("states_ready", FILL_REASON)
# Whether the active library's states are complete, so that the queue may be counted and read by them.
READY_SQL = fill_ready_sql("states_ready")


# A title and the edition changing with it, compared before they were one change of the queue: told and found as the
# comparison does (joined_kinds, shared_values), so that no filter shows one without the other.
_JOIN_TITLES_SQL = """
    update library.local_album_musicbrainz_correction_rows correction
    set joined_kind = title.kind, search_text = correction.search_text || E'\\n' || other.search_text
    from library.local_album_musicbrainz_correction_rows title
    join library.local_album_musicbrainz_correction_rows edition
      on edition.library_id = title.library_id and edition.album_key = title.album_key and edition.field = 'edition'
     and edition.mode = title.mode and edition.kind <> title.kind and edition.joined_kind is null
    cross join lateral (values (title.id, edition.search_text), (edition.id, title.search_text)) other(id, search_text)
    where title.album_key = any(%(album_keys)s::text[]) and title.field = 'album' and title.joined_kind is null
      and correction.library_id = title.library_id and correction.album_key = title.album_key and correction.id = other.id;
"""


def unopened_fill(connection: object, *, active_library: str) -> list[dict]:
    """The active library while its fill has not started, with its albums. Needs no lock. ``active_library`` is the
    statement's start that names it."""
    return [dict(row) for row in connection.execute(active_library + _COUNT_FILL_SQL).fetchall()]


def next_fill_batch(connection: object, *, unopened: list[Mapping[str, object]],
                    active_library: str) -> tuple[int, list[str]] | None:
    """The open run and its next albums, none past the last one; None when no fill is open."""
    for library in unopened:
        connection.execute(_OPEN_FILL_SQL, library)
    if unopened:
        connection.execute(_FILL_DONE_SQL)
    rows = [dict(row) for row in connection.execute(active_library + _BATCH_SQL).fetchall()]
    return (int(rows[0]["id"]), [str(row["album_key"]) for row in rows if row["album_key"] is not None]) if rows else None


def join_titles(connection: object, album_keys: list[str]) -> None:
    """The batch's albums' titles and editions that are one change, marked so before the albums are stored anew."""
    connection.execute(_JOIN_TITLES_SQL, {"album_keys": album_keys})


def move_fill_on(connection: object, run_id: int, album_keys: list[str]) -> None:
    """The run past ``album_keys``, or complete without any."""
    connection.execute(_MOVE_ON_SQL, {"id": run_id, "albums": len(album_keys),
                                      "cursor": album_keys[-1] if album_keys else None})
    if not album_keys:
        connection.execute(_FILL_DONE_SQL)
