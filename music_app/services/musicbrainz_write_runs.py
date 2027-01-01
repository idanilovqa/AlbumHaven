"""One Undo for a whole "Write to files" (0976).

The corrections writer gives each run a number and links every write of it (an album's tags, its file names, a CUE
sheet, a loose track) to it, inside the statement that already records that write's rows. A run of more than one write
gets a Log History entry of its own once it ended, whose ``undo_ref`` is "run:<number>". Its Undo is recorded by one
conditional update, so a second press changes nothing, and made by the writer's own task: one write at a time, newest
first, its place kept with each, so that a stop or a restart goes on where it was. How long the entry stays, and with
it its Undo, is Log History's own rule: a run and its writes are deleted once their entry is gone.
"""
from __future__ import annotations

import json
import logging
import re
import secrets
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime
from typing import Any

from music_app.services import musicbrainz_history as history
from music_app.services.log_history_postgres import APPEND_CTE, RETENTION, append_params
from music_app.services.musicbrainz_enrichment_postgres import _active_library_cte

_LOGGER = logging.getLogger(__name__)
_REF = re.compile(r"^run:([0-9]{1,19})$")
_LOOSE = re.compile(r"^loose:([0-9]{1,19})$")
# Writes nothing takes back: the run's entry says they stay.
WITHOUT_UNDO = frozenset({"file_remove", "file_split", "files_convert"})
# The notes of what stayed that an entry lists; the rest are counted.
_NOTES = 20
# One step of the clean-up: so many old runs, and so many of their writes.
_DROPPED_RUNS, _DROPPED_WRITES = 20, 1000


def run_of(undo_ref: object) -> int | None:
    """The run an entry's ``undo_ref`` names, None for a single write's."""
    match = _REF.match(undo_ref) if isinstance(undo_ref, str) else None
    return int(match.group(1)) if match else None


def loose_ref(track_id: object) -> str:
    return f"loose:{int(track_id)}"


def loose_track_of(undo_ref: object) -> int | None:
    match = _LOOSE.match(undo_ref) if isinstance(undo_ref, str) else None
    return int(match.group(1)) if match else None


class WriteRun:
    """One run while the writer makes it: its number, and the place of each write in it."""

    def __init__(self, *, account_id: int | None, origin: str, started_at: datetime) -> None:
        self.id = secrets.randbits(62) + 1
        self.account_id, self.origin, self.started_at = account_id, origin, started_at
        self.writes = 0

    def write(self, undo_ref: str | None, *, changes: int = 0, album_key: str | None = None,
              written_at: datetime | None = None) -> dict[str, object]:
        """The next write of the run, as LINK_CTES stores it."""
        self.writes += 1
        return {"position": self.writes, "undo_ref": undo_ref, "changes": int(changes), "album_key": album_key,
                "written_at": written_at.isoformat() if written_at is not None else None}

    def params(self, library_id: int, writes: Iterable[Mapping[str, object]]) -> dict[str, object]:
        return {"run_id": self.id, "run_library_id": int(library_id), "run_account_id": self.account_id,
                "run_origin": self.origin, "run_started_at": self.started_at, "run_writes": json.dumps(list(writes))}


# Put before the statement that records what a write wrote: both are stored, or neither. The run's row comes with its
# first write.
LINK_CTES = """write_run as (
      insert into library.musicbrainz_write_runs (id, library_id, account_id, origin, started_at)
      values (%(run_id)s, %(run_library_id)s, %(run_account_id)s, %(run_origin)s, %(run_started_at)s)
      on conflict (id) do nothing
    ), run_writes as (
      insert into library.musicbrainz_write_run_writes (run_id, position, undo_ref, album_key, written_at, changes)
      select %(run_id)s, linked.position, linked.undo_ref, linked.album_key, linked.written_at, linked.changes
      from jsonb_to_recordset(%(run_writes)s::jsonb) as linked(
        position integer, undo_ref text, album_key text, written_at timestamptz, changes integer)
    )"""
_LINK_SQL = f"with {LINK_CTES} select 1"

_OPEN_SQL = _active_library_cte() + """
    select runs.id, runs.library_id, runs.account_id, runs.finished_at is null as writing
    from library.musicbrainz_write_runs runs
    where runs.library_id = (select library_id from active_library)
      and (runs.finished_at is null or (runs.undo_started_at is not null and runs.undo_finished_at is null))
    order by runs.id
"""
# A run of one write needs no entry of its own: that write has one. Asked for between two runs only.
_DROP_SINGLE_SQL = _active_library_cte() + """
    delete from library.musicbrainz_write_runs runs
    where runs.library_id = (select library_id from active_library) and runs.finished_at is null
      and not exists (select 1 from library.musicbrainz_write_run_writes writes
                      where writes.run_id = runs.id and writes.position > 1)
"""
# Runs whose entry Log History has dropped: their writes first, then the runs with none left. An Undo that goes on
# keeps its run.
_OLD_CTE = _active_library_cte() + """
    , old as (
      select runs.id from library.musicbrainz_write_runs runs
      where runs.library_id = (select library_id from active_library) and runs.finished_at < %(cutoff)s
        and (runs.undo_started_at is null or runs.undo_finished_at is not null)
      order by runs.finished_at limit %(runs)s
    )
"""
_DROP_WRITES_SQL = _OLD_CTE + """
    , gone as (
      select writes.run_id, writes.position from old
      join library.musicbrainz_write_run_writes writes on writes.run_id = old.id limit %(writes)s
    )
    delete from library.musicbrainz_write_run_writes writes using gone
    where writes.run_id = gone.run_id and writes.position = gone.position
"""
_DROP_RUNS_SQL = _OLD_CTE + """
    delete from library.musicbrainz_write_runs runs using old
    where runs.id = old.id and not exists (
      select 1 from library.musicbrainz_write_run_writes writes where writes.run_id = runs.id)
"""
_WRITTEN_SQL = """
    select runs.library_id, runs.account_id, count(*) as writes, coalesce(sum(writes.changes), 0) as written,
           coalesce(sum(writes.changes) filter (where writes.undo_ref is not null), 0) as changes,
           count(distinct writes.album_key) as albums,
           count(*) filter (where writes.undo_ref like 'loose:%%') as loose,
           count(*) filter (where writes.undo_ref is null) as without_undo
    from library.musicbrainz_write_runs runs
    join library.musicbrainz_write_run_writes writes on writes.run_id = runs.id
    where runs.id = %(run_id)s and runs.finished_at is null
    group by runs.id
"""
_END_SQL = """
    update library.musicbrainz_write_runs set finished_at = %(now)s, changes = %(changes)s
    where id = %(run_id)s and finished_at is null
"""
_SHOWN_SQL = _active_library_cte() + """
    select runs.changes, runs.undo_started_at is not null as asked, runs.undo_finished_at is not null as undone,
           runs.undo_checked, runs.undo_note, exists (
             select 1 from library.musicbrainz_write_run_writes moved
             where moved.run_id = runs.id and moved.undo_ref like 'steps:%%') as moves,
           -- Each of its writes undone one by one already.
           not exists (
             select 1 from library.musicbrainz_write_run_writes writes
             where writes.run_id = runs.id and writes.undo_ref is not null and case
               when writes.undo_ref like 'loose:%%' then exists (
                 select 1 from library.local_track_musicbrainz_corrections changes
                 where changes.library_id = runs.library_id
                   and changes.track_id = split_part(writes.undo_ref, ':', 2)::bigint
                   and changes.written_at = writes.written_at and changes.decision is distinct from 'undone')
               else not exists (
                 select 1 from library.musicbrainz_undone_writes undone
                 where undone.library_id = runs.library_id and undone.undo_ref = writes.undo_ref) end
           ) as nothing_left
    from library.musicbrainz_write_runs runs
    where runs.id = %(run_id)s and runs.library_id = (select library_id from active_library)
      and runs.finished_at is not null
"""
_ASK_SQL = _active_library_cte() + """
    update library.musicbrainz_write_runs runs set undo_started_at = %(now)s, undo_account_id = %(account_id)s
    where runs.id = %(run_id)s and runs.library_id = (select library_id from active_library)
      and runs.finished_at is not null and runs.undo_started_at is null
"""
# The next write of the oldest Undo that is asked for; without one left (position null) that Undo is to be ended.
_NEXT_SQL = _active_library_cte() + """
    , undoing as (
      select runs.id, runs.library_id, runs.undo_account_id from library.musicbrainz_write_runs runs
      where runs.library_id = (select library_id from active_library)
        and runs.undo_started_at is not null and runs.undo_finished_at is null
      order by runs.undo_started_at, runs.id limit 1
    )
    select undoing.id as run_id, undoing.library_id, undoing.undo_account_id as account_id, writes.position,
           writes.undo_ref, writes.written_at, writes.changes
    from undoing left join lateral (
      select * from library.musicbrainz_write_run_writes writes
      where writes.run_id = undoing.id and writes.undo_state is null
      order by writes.position desc limit 1) writes on true
"""
_SETTLE_SQL = """
    with settled as (
      update library.musicbrainz_write_run_writes set undo_state = %(state)s, undo_note = %(note)s
      where run_id = %(run_id)s and position = %(position)s and undo_state is null
      returning case when undo_ref is null then 0 else changes end as changes
    )
    update library.musicbrainz_write_runs runs
    set undo_checked = runs.undo_checked + settled.changes, undo_back = runs.undo_back + %(back)s
    from settled where runs.id = %(run_id)s
"""
_NOTES_SQL = """
    select runs.library_id, runs.undo_account_id, runs.undo_back, stayed.notes, stayed.total
    from library.musicbrainz_write_runs runs
    cross join lateral (
      select (array_agg(writes.undo_note order by writes.position))[1:%(limit)s] as notes, count(*) as total
      from library.musicbrainz_write_run_writes writes
      where writes.run_id = runs.id and writes.undo_note is not null) stayed
    where runs.id = %(run_id)s and runs.undo_finished_at is null
"""
_END_UNDO_SQL = """
    update library.musicbrainz_write_runs set undo_finished_at = %(now)s, undo_checked = changes, undo_note = %(note)s
    where id = %(run_id)s and undo_finished_at is null
"""
# The changes of a loose track one write wrote, while they are written: undone meanwhile and still owed their old
# value too (a folder of songs that is one release is undone as a whole).
_LOOSE_SQL = """
    select changes.field, changes.current_value, changes.proposed_value, changes.decision = 'undone' as undone,
           (select files.private_path from library.local_track_files files
            where files.track_id = changes.track_id and files.scan_cache_stale is false
            order by files.id limit 1) as path
    from library.local_track_musicbrainz_corrections changes
    where changes.library_id = %(library_id)s and changes.track_id = %(track_id)s and changes.written_at = %(written_at)s
      and (changes.decision is distinct from 'undone' or changes.pending_write = 'put_back')
"""


def _count(number: int, one: str, many: str) -> str:
    return f"{number} {one if number == 1 else many}"


def written_text(run: Mapping[str, object]) -> str:
    """The run's entry: how much it wrote, and what of it has no Undo."""
    places = [_count(int(run[key]), *words) for key, words in (
        ("albums", ("album", "albums")), ("loose", ("loose track", "loose tracks"))) if int(run[key])]
    text = f"{_count(int(run['written']), 'change', 'changes')} written to {' and '.join(places) or 'your files'}."
    if int(run["without_undo"]):
        text += " Files that were split, converted or removed have no Undo and stay as they are."
    return text


def undone_text(back: int, notes: list[str], total: int) -> str:
    """The end of the run's Undo: how many changes went back, which stayed and why, and where the undone ones are."""
    text = f"{_count(back, 'change', 'changes')} put back."
    if back:
        them = "it" if back == 1 else "them"
        text += f" The Edits Queue lists {them} under the state Undone, where Redo brings {them} back."
    if notes:
        more = f"; and {total - len(notes)} more" if total > len(notes) else ""
        text += f" Not put back: {'; '.join(notes)}{more}."
    return text


class MusicBrainzWriteRuns:
    """The stored side of the write runs: each statement names one run by its key, or the open ones by their index."""

    def __init__(self, config: Mapping[str, object], *, connect: Callable[[str], Any] | None = None) -> None:
        from music_app.services.postgres_connections import leased_connection

        self._config = config
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        self._lease = connect or leased_connection

    def _connect(self):
        if not self._database_url:
            raise RuntimeError("Postgres is unavailable")
        return self._lease(self._database_url)

    def _rows(self, sql: str, params: Mapping[str, object]) -> list[dict[str, object]]:
        with self._connect() as connection:
            return [dict(row) for row in connection.execute(sql, params).fetchall()]

    def link(self, run: WriteRun, library_id: int, write: Mapping[str, object]) -> None:
        """Link a write that records no rows of the queue; never raises."""
        try:
            with self._connect() as connection:
                connection.execute(_LINK_SQL, run.params(library_id, [write]))
        except Exception:
            _LOGGER.exception("A MusicBrainz write was not linked to its run.")

    def end(self, run_id: int, *, now: datetime) -> None:
        """End a run: one of more than one write gets its Log History entry, in the same transaction."""
        with self._connect() as connection:
            found = connection.execute(_WRITTEN_SQL, {"run_id": run_id}).fetchone()
            if found is None:
                return
            run = dict(found)
            params = {"run_id": run_id, "now": now, "changes": int(run["changes"])}
            if int(run["writes"]) < 2:
                connection.execute(_END_SQL, params)
                return
            entry = history.entry("musicbrainz_write_run", album={}, files=None, message=written_text(run),
                                  count=int(run["written"]),
                                  undo_ref=f"run:{run_id}" if int(run["without_undo"]) < int(run["writes"]) else None)
            connection.execute(f"with {APPEND_CTE} {_END_SQL}", {**params, **append_params(entry, scope=history.scope(
                library_id=int(run["library_id"]), account_id=run["account_id"]))})

    def resume(self, *, now: datetime) -> bool:
        """After a start: a run the app was stopped in ends with what it had written. Whether an Undo is to go on."""
        runs = self._rows(_OPEN_SQL, {})
        for run in runs:
            if run["writing"]:
                self.end(int(run["id"]), now=now)
        return any(not run["writing"] for run in runs)

    def drop_old(self, *, now: datetime) -> bool:
        """One step of the clean-up, between two runs: the runs of one write, and those whose entry Log History has
        dropped. Whether more of them are left."""
        step = {"cutoff": now - RETENTION, "runs": _DROPPED_RUNS, "writes": _DROPPED_WRITES}
        with self._connect() as connection:
            connection.execute(_DROP_SINGLE_SQL, {})
            writes = connection.execute(_DROP_WRITES_SQL, step).rowcount
            runs = connection.execute(_DROP_RUNS_SQL, step).rowcount
        return writes == _DROPPED_WRITES or runs == _DROPPED_RUNS

    def shown(self, run_id: int) -> dict[str, object] | None:
        """The run's Undo as its entry shows it, or None for no such run."""
        rows = self._rows(_SHOWN_SQL, {"run_id": run_id})
        if not rows:
            return None
        [run] = rows
        if run["undone"]:
            return {"state": "undone", "note": run["undo_note"]}
        if run["asked"]:
            return {"state": "undoing", "done": int(run["undo_checked"]), "total": int(run["changes"])}
        return {"state": "undone"} if run["nothing_left"] else {"state": "ready", "questions": [],
                                                                "moves": bool(run["moves"])}

    def ask_undo(self, run_id: int, *, account_id: int | None, now: datetime) -> None:
        """Ask for the run's Undo; of two presses only the first changes anything."""
        with self._connect() as connection:
            connection.execute(_ASK_SQL, {"run_id": run_id, "account_id": account_id, "now": now})

    def next_write(self) -> dict[str, object] | None:
        rows = self._rows(_NEXT_SQL, {})
        return rows[0] if rows else None

    def settle(self, write: Mapping[str, object], *, state: str, back: int = 0, note: str | None = None) -> None:
        with self._connect() as connection:
            connection.execute(_SETTLE_SQL, {"run_id": write["run_id"], "position": write["position"], "state": state,
                                             "back": int(back), "note": note})

    def end_undo(self, run_id: int, *, now: datetime) -> None:
        with self._connect() as connection:
            found = connection.execute(_NOTES_SQL, {"run_id": run_id, "limit": _NOTES}).fetchone()
            if found is None:
                return
            run = dict(found)
            notes = list(run["notes"] or [])
            text = undone_text(int(run["undo_back"]), notes, int(run["total"]))
            entry = history.entry("musicbrainz_write_run_undo", album={}, files=None, message=text,
                                  count=int(run["undo_back"]))
            connection.execute(f"with {APPEND_CTE} {_END_UNDO_SQL}", {
                "run_id": run_id, "now": now, "note": text, **append_params(entry, scope=history.scope(
                    library_id=int(run["library_id"]), account_id=run["undo_account_id"]))})

    def loose_changes(self, *, library_id: int, track_id: int, written_at: datetime) -> list[dict[str, object]]:
        return self._rows(_LOOSE_SQL, {"library_id": library_id, "track_id": track_id, "written_at": written_at})
