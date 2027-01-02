"""Approve all, its unapprove and Undo all of the Edits Queue, decided in the background.

A request records one run (0930) and answers. A worker then decides a batch of albums per transaction and keeps the
album key it reached in that same transaction, so a stop or a restart goes on where the last batch ended. The albums
come from the queue's stored groups by key; progress counts those groups' changes, as the queue's headings do. After
the last album the sections' loose tracks follow, by track. A selection's run (rests) decides, of each kind it names,
what the queue lists after the last page the client had read, by the same walk. Only changes stored when the run was
asked for are decided: one compared later was not on the page. A filtered queue's run (0961: states and kinds) decides
the changes of those stored states and kinds alone, each album once.
"""
from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from datetime import datetime

from music_app.services.edits_queue_states import (
    DECIDED_FROM, LEFT_SECTION_SQL, READY_SQL, SECTION_OF, STORED_STATES, UNDONE_WAITED, WRITTEN, QueueFilter,
    in_queue_sql, left_section)
from music_app.services.loose_track_states import keys_of, listed_keys
from music_app.services.musicbrainz_correction_kinds import ALBUM_FOLDER_KIND, BONUS_DISC_KIND, RELEASE_FOLDER_KIND
from music_app.services.musicbrainz_corrections import ROW_ACTIONS
from music_app.services.musicbrainz_corrections_postgres import (
    _APPROVED_PLAN_KEYS, _CHOSEN_COLUMNS_SQL, _CLEAR_DECISION_SQL, _CLEARED_SQL,
    _DECIDED_AT_SQL, _KEEP_BONUS_DISCS_APART_SQL, _LOCK_SQL, _MAY_BE_DECIDED_SQL, _QUEUE_STATE_SQL,
    _RECORD_DECISION_SQL, MusicBrainzCorrectionsPostgresRepository, _active_library_cte, _aware_utc, _leaves_at_sql,
    _listed_sql, _row_mapping, _transaction, hold_albums)
from music_app.services.log_history_postgres import append_many
from music_app.services.musicbrainz_file_conversion import CONVERT_KIND
from music_app.services.musicbrainz_history import run_entry
from music_app.services.musicbrainz_loose_track_edits import KIND as LOOSE_KIND
from music_app.services.musicbrainz_loose_track_edits_postgres import (
    decide_next_tracks,
)
from music_app.services.musicbrainz_one_file import CUE_KIND, SPLIT_KIND

# One batch: at most this many albums, ending once they hold this many changes, so a decision or a comparison that
# waits for the corrections lock waits for one short transaction.
RUN_ALBUMS = 50
RUN_CHANGES = 500
# A loose track has at most four changes (0939).
RUN_LOOSE_TRACKS = RUN_CHANGES // 4
# An album in one file is approved alone, from its own dialog: Approve all passes it by.
_ALONE = [CUE_KIND, SPLIT_KIND, CONVERT_KIND]
# What moves files when written: passed by where the run's request may not move files (0965).
_MOVES_FILES = [ALBUM_FOLDER_KIND, RELEASE_FOLDER_KIND, BONUS_DISC_KIND]

# The totals a run counts by: the sections', and for a filtered queue the states' (0961).
_COUNTS_SQL = "(" + " union all ".join(
    f"select library_id, section, grouping, leaves_at, row_count from library.{table}"
    for table in ("musicbrainz_correction_group_counts", "musicbrainz_correction_state_counts")) + ")"


def _loose_changes_sql(sections: str) -> str:
    """How many loose tracks' changes stand in the stored states ``sections`` names: from the states' totals, where
    each change that comes, goes or moves keeps them (0961), never from their table."""
    return f"""(select coalesce(sum(counts.row_count), 0) from library.musicbrainz_correction_state_counts counts
          where counts.library_id = (select library_id from active_library) and counts.grouping = %(loose_kind)s
            and counts.section {sections} and {in_queue_sql("counts")})"""


_START_RUN_SQL = _active_library_cte() + f"""
    , ready as (
      -- Until every album has its states (0961's fill), a run counts all its sections hold.
      select {READY_SQL} as ready from active_library
    ), newest as (
      select coalesce((select id from library.local_album_musicbrainz_correction_rows order by id desc limit 1), 0) as id
    ), counted as (
      select coalesce(sum(counts.row_count), 0)
             + case when %(kinds)s::text[] is null or %(loose_kind)s = any(%(kinds)s::text[])
                    then {_loose_changes_sql("= any(%(loose_sections)s::text[])")} else 0 end as changes
      from {_COUNTS_SQL} counts
      where counts.library_id = (select library_id from active_library) and counts.section = any(
          (select case when ready.ready then %(counted)s::text[] else %(stored)s::text[] end from ready)::text[])
        and not counts.grouping = any(%(passed_by)s::text[]) and {in_queue_sql("counts")}
        -- The loose tracks' changes are counted beside this sum, in the states of the run's sections.
        and counts.grouping <> %(loose_kind)s
        and (%(kinds)s::text[] is null or counts.grouping = any(%(kinds)s::text[]))
    ), rested as (
      -- Of a selection's rests what is still to decide: each kind's count now, less what the page knows before its place.
      select sum(greatest(0, least(rest.changes, listed.changes - rest.before))) as changes
      from jsonb_to_recordset(%(rests)s::jsonb)
        as rest(section text, kind text, stored jsonb, counted jsonb, loose jsonb, before bigint, changes bigint)
      cross join lateral (
        select case when rest.kind = %(loose_kind)s
                    then {_loose_changes_sql("in (select jsonb_array_elements_text(rest.loose))")} else (
          select coalesce(sum(counts.row_count), 0) from {_COUNTS_SQL} counts
          where counts.library_id = (select library_id from active_library)
            and counts.section in (
              select jsonb_array_elements_text(case when ready.ready then rest.counted else rest.stored end) from ready)
            and counts.grouping = rest.kind and {in_queue_sql("counts")}) end as changes
      ) listed
      where not rest.kind = any(%(passed_by)s::text[])
    )
    insert into library.musicbrainz_correction_decision_runs (
      library_id, action, sections, account_id, last_row_id, total_changes, started_at, rests,
      states, states_left, kinds, passes_file_moves)
    select active_library.library_id, %(action)s, %(sections)s::text[], %(account_id)s, least(newest.id, %(seen_row_id)s::bigint),
           case when %(rests)s::jsonb is null then counted.changes else coalesce(rested.changes, 0) end, %(now)s,
           %(rests)s::jsonb, %(states)s::text[], %(states_left)s::text[], %(kinds)s::text[], %(passes_file_moves)s
    from active_library cross join newest cross join counted cross join rested
    where counted.changes > 0
    on conflict (library_id) where completed_at is null do nothing
    returning action, checked_changes, total_changes, completed_at, failed;
"""
_OPEN_RUN_SQL = _active_library_cte() + """
    select run.* from library.musicbrainz_correction_decision_runs run
    where run.library_id = (select library_id from active_library) and run.completed_at is null
"""
_LATEST_RUN_SQL = _active_library_cte() + """
    select run.action, run.checked_changes, run.total_changes, run.completed_at, run.failed
    from library.musicbrainz_correction_decision_runs run
    where run.library_id = (select library_id from active_library)
    order by run.id desc limit 1;
"""
# Whether a stored group (``groups``) is one the run decides: any, or with rests one that follows its kind's place.
_IN_RESTS_SQL = """(%(rests)s::jsonb is null or exists (
        select 1 from jsonb_to_recordset(%(rests)s::jsonb)
          as rest(section text, kind text, stored jsonb, after_title text, after_key text)
        -- A run recorded before 0961 names no stored groups: its section's own.
        where groups.section in (select jsonb_array_elements_text(coalesce(rest.stored, jsonb_build_array(rest.section))))
          and rest.kind = groups.grouping
          and (groups.sort_title, groups.album_key) > (rest.after_title, rest.after_key)))"""
_NEXT_ALBUMS_SQL = f"""
    select groups.album_key, sum(groups.row_count)::integer as changes
    from library.local_album_musicbrainz_correction_groups groups
    where groups.library_id = %(library_id)s and groups.album_key > %(cursor)s
      and groups.section = any(%(stored)s::text[]) and not groups.grouping = any(%(passed_by)s::text[])
      and (%(kinds)s::text[] is null or groups.grouping = any(%(kinds)s::text[]))
      and {in_queue_sql("groups")} and {_IN_RESTS_SQL}
    group by groups.album_key
    order by groups.album_key
    limit %(limit)s;
"""
_CHOSEN_ALBUMS_SQL = _active_library_cte() + f"""
    , chosen as ({_CHOSEN_COLUMNS_SQL}
      from library.local_album_musicbrainz_correction_rows correction
      cross join lateral (select {_QUEUE_STATE_SQL} as state offset 0) queue
      where correction.library_id = (select library_id from active_library)
        and correction.album_key = any(%(album_keys)s::text[]) and correction.id <= %(last_row_id)s
        and queue.state = any(%(from_states)s::text[]) and not {_CLEARED_SQL}
        and {_leaves_at_sql("queue.state", _DECIDED_AT_SQL)} > %(now)s
        and not correction.kind = any(%(passed_by)s::text[]) and {_MAY_BE_DECIDED_SQL}
"""
# The same of the kinds a selection's rests name, or of a filtered queue: the rows the queue lists under one of the
# album's groups the run decides, and for a selection what is decided together with them, as for picked rows
# (_CHOSEN_ROWS_SQL).
_CHOSEN_LISTED_SQL = _listed_sql(states=True) + f"""
    , named as (
      select listed.* from listed
      where listed.old_files is null and (%(states)s::text[] is not null or listed.stored_state <> '{UNDONE_WAITED}')
        and (not listed.cleared and listed.leaves_at > %(now)s
                                            or listed.stored_state = any(%(states_left)s::text[])) and exists (
        select 1 from library.local_album_musicbrainz_correction_groups groups
        where groups.library_id = listed.library_id and groups.album_key = listed.album_key
          and groups.section in (case when %(states)s::text[] is null then listed.section else listed.stored_state end,
                                 case when %(states)s::text[] is not null
                                      then {LEFT_SECTION_SQL.format(state="listed.stored_state")} end)
          and groups.section = any(%(stored)s::text[]) and groups.grouping = listed.grouping
          and (%(kinds)s::text[] is null or groups.grouping = any(%(kinds)s::text[])) and {_IN_RESTS_SQL})
    ), chosen as ({_CHOSEN_COLUMNS_SQL}
      from listed correction
      where correction.state = any(%(from_states)s::text[])
        and (not correction.cleared or correction.stored_state = any(%(states_left)s::text[]))
        and correction.id <= %(last_row_id)s and not correction.kind = any(%(passed_by)s::text[])
        and {_MAY_BE_DECIDED_SQL}
        -- One decided after the page's read, in another tab, stays as it was decided.
        and (correction.decided_at is null or correction.decided_at <= %(seen_at)s::timestamptz)
        and (correction.id in (select id from named)
             -- A filtered queue's run decides nothing the filter hides: the queue lists a title and the edition changing
             -- with it as one change, so a filter shows both or neither.
             or %(states)s::text[] is null and correction.field in ('album', 'edition') and correction.album_key in (
               select album_key from named where field in ('album', 'edition')))
"""
# A change decided by hand meanwhile is not the run's: its last batch ends the progress at the total all the same.
_KEEP_PLACE_SQL = """
    update library.musicbrainz_correction_decision_runs
    set cursor_album_key = %(cursor)s, loose_track_id = %(loose_track_id)s,
        checked_changes = case when %(done)s then total_changes
                               else least(total_changes, checked_changes + %(changes)s) end,
        completed_at = case when %(done)s then %(now)s end,
        decided_changes = decided_changes + %(changes)s
    where id = %(id)s
    returning decided_changes;
"""
_FAIL_RUN_SQL = _active_library_cte() + """
    update library.musicbrainz_correction_decision_runs run set completed_at = %(now)s, failed = true
    where run.library_id = (select library_id from active_library) and run.completed_at is null
    returning run.library_id, run.action, run.decided_changes;
"""


def _passed_by(action: str, passes_file_moves: bool = False) -> list[str]:
    """The kinds a run of ``action`` never decides: an album in one file (approved alone), and for an approval started
    where moving files is not allowed the changes that move files."""
    if action == "undo":
        return []
    return [*_ALONE, *_MOVES_FILES] if action == "approve" and passes_file_moves else _ALONE


class MusicBrainzCorrectionDecisionRuns(MusicBrainzCorrectionsPostgresRepository):
    """The queue's repository with its one background run."""

    def start(self, *, action: str, sections: Iterable[str], actor_account_id: int | None,
              observed_at: datetime, rests: list[Mapping[str, object]] | None = None,
              queue_filter: QueueFilter | None = None, seen: tuple[int, datetime] | None = None,
              may_move_files: bool = True) -> dict[str, object] | None:
        """Record a run of ``action`` over every change of ``sections``, or of ``rests`` (each section, kind, after_title,
        after_key, after_track, how many before it the action still decides, and how many changes follow) as the page had
        ``seen`` them (the newest change's id, and when); None while one goes, or with none to decide. With
        ``queue_filter``, only its changes. The run's total is what it can decide, by the states' totals, and its
        progress what it has decided."""
        now = _aware_utc(observed_at)
        seen_row_id, seen_at = (seen[0], min(now, _aware_utc(seen[1]))) if seen else (None, now)
        sections = list(sections)
        states = None if queue_filter is None else list(queue_filter.states)
        kinds = None if queue_filter is None or queue_filter.kinds is None else list(queue_filter.kinds)
        left = [] if queue_filter is None else list(queue_filter.left)
        stored_rests = None if rests is None else [
            {**rest, "stored": _stored([str(rest["section"])], states, left),
             "counted": _to_decide(action, [str(rest["section"])], states, left),
             "loose": _to_decide(action, [str(rest["section"])], states, left, loose=True), "seen_at": seen_at.isoformat()}
            for rest in rests]
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                row = connection.execute(_START_RUN_SQL, {
                    "action": action, "sections": sections, "passed_by": _passed_by(action, not may_move_files),
                    "passes_file_moves": action == "approve" and not may_move_files,
                    "states": states, "kinds": kinds, "stored": _stored(sections, states, left),
                    "counted": _to_decide(action, sections, states, left),
                    "states_left": left, "loose_sections": _to_decide(action, sections, states, left, loose=True),
                    "account_id": actor_account_id, "now": now, "loose_kind": LOOSE_KIND,
                    "seen_row_id": seen_row_id, "rests": _rests_json(stored_rests)}).fetchone()
        return _row_mapping(row) if row is not None else None

    def decide_next(self, *, observed_at: datetime) -> tuple[bool, int, int | None]:
        """Decide the open run's next batch and keep its place, in one transaction; whether a batch is left, how many
        changes this one decided, and the account that undid loose tracks with it, if it did."""
        now = _aware_utc(observed_at)
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                connection.execute(_LOCK_SQL)
                row = connection.execute(_OPEN_RUN_SQL + " for update of run;").fetchone()
                if row is None:
                    return False, 0, None
                run = _row_mapping(row)
                decision, states = ROW_ACTIONS[run["action"]]
                if run["loose_track_id"] is not None:
                    return self._decide_loose_tracks(connection, run, now, decision=decision, states=states)
                passed_by = _passed_by(run["action"], bool(run.get("passes_file_moves")))
                albums = [_row_mapping(album) for album in connection.execute(_NEXT_ALBUMS_SQL, {
                    "library_id": run["library_id"], "cursor": run["cursor_album_key"], "kinds": run["kinds"],
                    "states_left": run["states_left"],
                    "stored": _stored(run["sections"], run["states"], run["states_left"]),
                    "passed_by": passed_by, "now": now, "limit": RUN_ALBUMS,
                    "rests": _rests_json(run["rests"])}).fetchall()]
                batch = _bounded(albums)
                decided, changed = self._decide_albums(connection, batch, now, run=run, decision=decision, passed_by=passed_by,
                                                       from_states=[state for section in run["sections"]
                                                                    for state in states[section]]) if batch else (0, ())
                self._keep_place(connection, run, {
                    "id": run["id"], "cursor": batch[-1] if batch else run["cursor_album_key"], "changes": decided,
                    # The last album decided, the loose tracks follow from the first.
                    "loose_track_id": 0 if len(batch) == len(albums) < RUN_ALBUMS else None,
                    "done": False, "now": now})
        self._decided(changed)
        return True, decided, None

    def _decide_loose_tracks(self, connection, run: Mapping[str, object], now: datetime, *, decision: str | None,
                             states: Mapping[str, tuple[str, ...]]) -> tuple[bool, int, int | None]:
        batch = decide_next_tracks(connection, {
            "library_id": run["library_id"], "after": run["loose_track_id"], "limit": RUN_LOOSE_TRACKS,
            "sections": run["sections"], "loose_left": keys_of(run["states_left"]),
            "loose_keys": listed_keys() if run["states"] is None else keys_of(
                _stored(run["sections"], run["states"], run["states_left"])),
            "kinds": run["kinds"], "from_states": [state for section in run["sections"] for state in states[section]],
            "rests": _rests_json(run["rests"]), "decision": decision, "account_id": run["account_id"],
            "started_at": _seen_at(run), "now": now})
        done, decided = int(batch["tracks"]) < RUN_LOOSE_TRACKS, int(batch["decided"])
        self._keep_place(connection, run, {
            "id": run["id"], "cursor": run["cursor_album_key"], "changes": decided,
            "loose_track_id": batch["last_track_id"] or run["loose_track_id"], "done": done, "now": now})
        return not done, decided, run["account_id"] if decision == "undone" and decided else None

    @staticmethod
    def _keep_place(connection, run: Mapping[str, object], place: Mapping[str, object]) -> None:
        """Keep the run's place and add what the batch decided; its last batch tells an Undo in Log History."""
        kept = _row_mapping(connection.execute(_KEEP_PLACE_SQL, place).fetchone())
        if place["done"]:
            _tell(connection, {**run, "decided_changes": kept["decided_changes"]})

    def _decide_albums(self, connection, album_keys: list[str], now: datetime, *, run: Mapping[str, object],
                       decision: str | None, passed_by: list[str], from_states: list[str]) -> tuple[int, tuple[str, ...]]:
        renamed = hold_albums(connection, album_keys, library_id=run["library_id"])
        album_keys = [renamed.get(key, key) for key in album_keys]
        params = {"decision": decision, "from_states": from_states, "account_id": run["account_id"], "now": now,
                  "album_keys": album_keys, "last_row_id": run["last_row_id"], "passed_by": passed_by,
                  "states": run["states"], "states_left": run["states_left"], "kinds": run["kinds"],
                  "stored": _stored(run["sections"], run["states"], run["states_left"]),
                  "rests": _rests_json(run["rests"]), "seen_at": _seen_at(run), **dict.fromkeys(_APPROVED_PLAN_KEYS)}
        # A filter always names its states, so a run without states has no kinds either.
        whole = run["rests"] is None and run["states"] is None
        chosen = _CHOSEN_ALBUMS_SQL if whole else _CHOSEN_LISTED_SQL
        result = _row_mapping(connection.execute(
            chosen + (_CLEAR_DECISION_SQL if decision is None else _RECORD_DECISION_SQL), params).fetchone())
        decided_keys = sorted(str(key) for key in result["album_keys"])
        if not decided_keys:
            return 0, ()
        if decision == "undone":
            connection.execute(_KEEP_BONUS_DISCS_APART_SQL, {"album_keys": decided_keys, "now": now})
        return int(result["decided"]), self._store_derived(connection, decided_keys)

    def latest(self) -> dict[str, object] | None:
        """The library's newest run, going or ended."""
        with self._connect(self._database_url) as connection:
            row = connection.execute(_LATEST_RUN_SQL).fetchone()
        return _row_mapping(row) if row is not None else None

    def fail(self, *, observed_at: datetime) -> None:
        """End the open run where it stands: what it decided stays, the rest waits as before."""
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                row = connection.execute(_FAIL_RUN_SQL, {"now": _aware_utc(observed_at)}).fetchone()
                if row is not None:
                    _tell(connection, _row_mapping(row))


def _tell(connection, run: Mapping[str, object]) -> None:
    """One Log History entry for an ended Undo run, whole or stopped, with the count of what it undid."""
    if run["action"] == "undo" and int(run["decided_changes"]):
        append_many(connection, int(run["library_id"]), [run_entry(int(run["decided_changes"]))])


def _stored(sections: Iterable[str], states: Iterable[str] | None, left: Iterable[str] = ()) -> list[str]:
    """The stored groups a run over ``sections`` walks: the sections' own, or of a filtered queue its ``states``', and
    of those it also decides after they left the queue (``left``) their groups of that."""
    sections = list(sections)
    if states is None:
        return sections
    states, left = [state for state in states if SECTION_OF[state] in sections], set(left)
    return [*states, *(left_section(state) for state in states if state in left)]


def _to_decide(action: str, sections: Iterable[str], states: Iterable[str] | None, left: Iterable[str], *,
               loose: bool = False) -> list[str]:
    """The states' totals that count what ``action`` decides over ``sections``, of a filtered queue only its ``states``':
    what is approved or undone already is in none of them. A ``loose`` track's written change is undone as an applied one."""
    decided = ROW_ACTIONS[action][1]
    able = {stored for section in sections for state in decided[section]
            for stored in (*DECIDED_FROM[state], *((WRITTEN,) if loose and state == "applied" else ()))}
    able &= set(STORED_STATES if states is None else states)
    return _stored(sections, [state for state in STORED_STATES if state in able], left)


def _seen_at(run: Mapping[str, object]) -> object:
    """When what the run decides was seen: a selection's page read, else the run's start."""
    return run["rests"][0]["seen_at"] if run["rests"] else run["started_at"]


def _rests_json(rests: list[Mapping[str, object]] | None) -> str | None:
    return None if rests is None else json.dumps(rests, ensure_ascii=False)


def _bounded(albums: list[Mapping[str, object]]) -> list[str]:
    """The first of ``albums`` up to RUN_CHANGES changes (always one)."""
    keys: list[str] = []
    changes = 0
    for album in albums:
        if keys and changes + int(album["changes"]) > RUN_CHANGES:
            break
        keys.append(str(album["album_key"]))
        changes += int(album["changes"])
    return keys
