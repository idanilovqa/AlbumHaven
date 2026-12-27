"""Approve all, its unapprove and Undo all of the Edits Queue, decided in the background.

A request records one run (0930) and answers. A worker then decides a batch of albums per transaction and keeps the
album key it reached in that same transaction, so a stop or a restart goes on where the last batch ended. The albums
come from the queue's stored groups by key; progress counts those groups' changes, as the queue's headings do. After
the last album the sections' loose tracks follow, by track. Only changes stored when the run was asked for are decided:
one compared later was not on the page.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime

from music_app.services.musicbrainz_corrections import ROW_ACTIONS
from music_app.services.musicbrainz_corrections_postgres import (
    _APPROVED_PLAN_KEYS, _CHOSEN_COLUMNS_SQL, _CLEAR_DECISION_SQL, _CLEARED_SQL, _DECIDED_AT_SQL,
    _KEEP_BONUS_DISCS_APART_SQL, _LOCK_SQL, _QUEUE_STATE_SQL, _RECORD_DECISION_SQL, MusicBrainzCorrectionsPostgresRepository,
    _active_library_cte, _aware_utc, _leaves_at_sql, _row_mapping, _transaction)
from music_app.services.musicbrainz_file_conversion import CONVERT_KIND
from music_app.services.musicbrainz_loose_track_edits_postgres import DECIDE_NEXT_TRACKS_SQL, LISTED_CHANGES_SQL
from music_app.services.musicbrainz_one_file import CUE_KIND, SPLIT_KIND

# One batch: at most this many albums, ending once they hold this many changes, so a decision or a comparison that
# waits for the corrections lock waits for one short transaction.
RUN_ALBUMS = 50
RUN_CHANGES = 500
# A loose track has at most four changes (0939).
RUN_LOOSE_TRACKS = RUN_CHANGES // 4
# An album in one file is approved alone, from its own dialog: Approve all passes it by.
_ALONE = [CUE_KIND, SPLIT_KIND, CONVERT_KIND]

_START_RUN_SQL = _active_library_cte() + """
    , newest as (
      select coalesce((select id from library.local_album_musicbrainz_correction_rows order by id desc limit 1), 0) as id
    ), counted as (
      select coalesce(sum(counts.row_count), 0) + (""" + LISTED_CHANGES_SQL + """) as changes
      from library.musicbrainz_correction_group_counts counts
      where counts.library_id = (select library_id from active_library) and counts.section = any(%(sections)s::text[])
        and not counts.grouping = any(%(passed_by)s::text[]) and counts.leaves_at > %(now)s
    )
    insert into library.musicbrainz_correction_decision_runs (
      library_id, action, sections, account_id, last_row_id, total_changes, started_at)
    select active_library.library_id, %(action)s, %(sections)s::text[], %(account_id)s, newest.id, counted.changes, %(now)s
    from active_library cross join newest cross join counted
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
_NEXT_ALBUMS_SQL = """
    select groups.album_key, sum(groups.row_count)::integer as changes
    from library.local_album_musicbrainz_correction_groups groups
    where groups.library_id = %(library_id)s and groups.album_key > %(cursor)s
      and groups.section = any(%(sections)s::text[]) and not groups.grouping = any(%(passed_by)s::text[])
      and groups.leaves_at > %(now)s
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
        and not correction.kind = any(%(passed_by)s::text[])
"""
_KEEP_PLACE_SQL = """
    update library.musicbrainz_correction_decision_runs
    set cursor_album_key = %(cursor)s, loose_track_id = %(loose_track_id)s,
        checked_changes = case when %(done)s then total_changes
                               else least(total_changes, checked_changes + %(changes)s) end,
        completed_at = case when %(done)s then %(now)s end
    where id = %(id)s;
"""
_FAIL_RUN_SQL = _active_library_cte() + """
    update library.musicbrainz_correction_decision_runs run set completed_at = %(now)s, failed = true
    where run.library_id = (select library_id from active_library) and run.completed_at is null;
"""


def _passed_by(action: str) -> list[str]:
    return [] if action == "undo" else _ALONE


class MusicBrainzCorrectionDecisionRuns(MusicBrainzCorrectionsPostgresRepository):
    """The queue's repository with its one background run."""

    def start(self, *, action: str, sections: Iterable[str], actor_account_id: int | None,
              observed_at: datetime) -> dict[str, object] | None:
        """Record a run of ``action`` over every change of ``sections``; None while one goes, or with none to decide."""
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                row = connection.execute(_START_RUN_SQL, {
                    "action": action, "sections": list(sections), "passed_by": _passed_by(action),
                    "account_id": actor_account_id, "now": _aware_utc(observed_at)}).fetchone()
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
                passed_by = _passed_by(run["action"])
                albums = [_row_mapping(album) for album in connection.execute(_NEXT_ALBUMS_SQL, {
                    "library_id": run["library_id"], "cursor": run["cursor_album_key"], "sections": run["sections"],
                    "passed_by": passed_by, "now": now, "limit": RUN_ALBUMS}).fetchall()]
                batch, changes = _bounded(albums)
                decided, changed = self._decide_albums(connection, batch, now, run=run, decision=decision, passed_by=passed_by,
                                                       from_states=[state for section in run["sections"]
                                                                    for state in states[section]]) if batch else (0, ())
                connection.execute(_KEEP_PLACE_SQL, {
                    "id": run["id"], "cursor": batch[-1] if batch else run["cursor_album_key"], "changes": changes,
                    # The last album decided, the loose tracks follow from the first.
                    "loose_track_id": 0 if len(batch) == len(albums) < RUN_ALBUMS else None,
                    "done": False, "now": now})
        self._changed(changed)
        return True, decided, None

    def _decide_loose_tracks(self, connection, run: Mapping[str, object], now: datetime, *, decision: str | None,
                             states: Mapping[str, tuple[str, ...]]) -> tuple[bool, int, int | None]:
        batch = _row_mapping(connection.execute(DECIDE_NEXT_TRACKS_SQL, {
            "library_id": run["library_id"], "after": run["loose_track_id"], "limit": RUN_LOOSE_TRACKS,
            "sections": run["sections"], "from_states": [state for section in run["sections"] for state in states[section]],
            "decision": decision, "account_id": run["account_id"], "started_at": run["started_at"], "now": now}).fetchone())
        done = int(batch["tracks"]) < RUN_LOOSE_TRACKS
        connection.execute(_KEEP_PLACE_SQL, {
            "id": run["id"], "cursor": run["cursor_album_key"], "changes": int(batch["changes"]),
            "loose_track_id": batch["last_track_id"] or run["loose_track_id"], "done": done, "now": now})
        decided = int(batch["decided"])
        return not done, decided, run["account_id"] if decision == "undone" and decided else None

    def _decide_albums(self, connection, album_keys: list[str], now: datetime, *, run: Mapping[str, object],
                       decision: str | None, passed_by: list[str], from_states: list[str]) -> tuple[int, tuple[str, ...]]:
        params = {"decision": decision, "from_states": from_states, "account_id": run["account_id"], "now": now,
                  "album_keys": album_keys, "last_row_id": run["last_row_id"], "passed_by": passed_by,
                  **dict.fromkeys(_APPROVED_PLAN_KEYS)}
        result = _row_mapping(connection.execute(
            _CHOSEN_ALBUMS_SQL + (_CLEAR_DECISION_SQL if decision is None else _RECORD_DECISION_SQL), params).fetchone())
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
                connection.execute(_FAIL_RUN_SQL, {"now": _aware_utc(observed_at)})


def _bounded(albums: list[Mapping[str, object]]) -> tuple[list[str], int]:
    """The first of ``albums`` up to RUN_CHANGES changes (always one), and how many changes they hold."""
    keys: list[str] = []
    changes = 0
    for album in albums:
        if keys and changes + int(album["changes"]) > RUN_CHANGES:
            break
        keys.append(str(album["album_key"]))
        changes += int(album["changes"])
    return keys, changes
