"""Edits Queue "Write to files" and the hourly "Auto submit bulks": the MusicBrainz corrections writer.

A run writes the rows applied automatically and the rows approved (or just the picked ones) into the music
files, one album at a time, through the same Edit Tags pipeline a user's edit runs (reservation, intent, save
task, History under the run's actor, undo). It waits while a scan runs. An album whose write fails keeps its rows
as they were (approved stays approved) and is tried again, once, at the next run. Once an album's save completes its stored corrections are compared again,
so its written rows leave the queue.

An album held as one file gets its CUE sheet without a click, written as Write to files writes it, once its songs
can be placed: handed over when its file is measured or the album is decided again (one_file_sheet_requests), and at
start a catch-up walks the CUE sheet rows for any measured while nobody listened.

Nothing is written unless the operator turned on ALBUM_HAVEN_MB_FILE_WRITES_ENABLED: the routes refuse, the
hourly run logs why and does nothing. Only the library's writer process (not a browse-only one) writes.
"""
from __future__ import annotations

import asyncio
import logging
import ntpath
import os
import threading
from collections.abc import Mapping
from functools import partial
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request

from music_app.services.musicbrainz_corrections import next_auto_submit_at
from music_app.services.musicbrainz_file_conversion import CONVERT_KIND
from music_app.services.musicbrainz_one_file import CUE_KIND, CUE_REPLACE_FIELD, SPLIT_KIND
from music_app.services.musicbrainz_corrections_write import (
    BONUS_DISC_FIELD, TAG_FIELDS, TRACK_ORDER_KIND, AlbumNotWritable, album_folder_moves, album_updates, broken_files,
    file_renames, folder_moves, row_identity, rows_left, with_joined_rows, written_identity,
    written_into)
from music_app.services.app_logging import log_caught_off_event_loop
from music_app.services.disc_folder_moves import disc_folder_plans, folder_file_moves, remove_emptied
from music_app.services.musicbrainz_file_steps import FileStepFailed, replaced_file
from music_app.services.musicbrainz_history import change_text, conversion_text, file_names, move_text, record, scope
from music_app.services.musicbrainz_loose_track_edits import (
    held_tags, history_entries, part_picked, tag_updates, to_write)
from music_app.services.musicbrainz_loose_track_edits_postgres import LooseTrackEdits
from music_app.services.musicbrainz_write_tries import (
    LOOSE_IDENTITY, PAUSES, WriteTries, album_item, named, track_item)
from music_app.services.musicbrainz_history_undo import (
    HistoryUndo, album_lock, read_fields, record_tag_write, record_write_rows, ref, tag_write_fields)
from music_app.services.musicbrainz_write_runs import (
    WITHOUT_UNDO, MusicBrainzWriteRuns, WriteRun, loose_track_of)

_LOGGER = logging.getLogger(__name__)
_POLL_SECONDS = 60.0
_ERRORS_IN_A_ROW = 3
_SCAN_WAIT_SECONDS = 5.0
_SAVE_POLL_SECONDS = 0.25
_SAVE_TIMEOUT_SECONDS = 600.0
_PAGE = 50
_SHEET_PAGE = 20
# A catch-up page that failed is tried again from the kept place an hour later, once each hour.
_SHEET_RETRY = timedelta(hours=1)
# Unfinished file steps (an original still to take out, a crash's leftovers) are tried again by the writer's task:
# every five minutes, doubling up to an hour while one stays open; only steps untouched for two minutes, so none
# another request is making right now.
_STEP_RETRY, _STEP_RETRY_MAX, _STEP_IDLE_SECONDS = timedelta(minutes=5), timedelta(hours=1), 120
NOT_SAVED = "Its tags or file names were not saved."
NOT_PUT_BACK = "An album could not be put back."
# How often the write runs with no Log History entry left are looked for (0976).
_RUNS_DROPPED_EVERY = timedelta(hours=1)
WRITES_OFF = "Writing to files is turned off on this server."


def file_writes_enabled(config: Mapping[str, object]) -> bool:
    return config.get("ALBUM_HAVEN_MB_FILE_WRITES_ENABLED") is True and config.get("SHARED_LIBRARY_BROWSE_ONLY") is not True


def _finished_row(row: Mapping[str, object]) -> dict[str, object]:
    """A split's or a conversion's row as its finished change keeps it, under this write's own id."""
    return {**{key: row[key] for key in ("field", "kind", "disc_number", "track_number", "current_value",
                                         "proposed_value")}, "run_id": str(uuid4())}


def _file_steps(config):
    from music_app.services.musicbrainz_file_steps import FileStepsPostgres

    return FileStepsPostgres(config)


def _append_combine_tags_history(config, library_id: int, actor_account_id: int, album) -> None:
    """Log History's entry for one saved album of an edition's Combine: its files' tags, old → new."""
    from music_app.services.album_folder_combine import combine_tags_history_entry
    from music_app.services.log_history import HistoryScope, append_log_history

    try:
        append_log_history(config, combine_tags_history_entry(album), scope=HistoryScope(
            library_id=int(library_id), account_id=int(actor_account_id), origin_kind="background"))
    except Exception:
        _LOGGER.warning("An edition Combine's tag save was not recorded in Log History.")


def _write_cue_tracks(config, *, library_id: int, album_key: str, account_id: int,
                      fields_by_track: dict[int, dict[str, object]], recorded: list[int] | None = None) -> str | None:
    """Corrections on tracks a CUE sheet plays, saved and written as the CUE editor's Edit Tags save does; the
    readable reason they were not, or None. Each sheet written is added to ``recorded`` (its Undo)."""
    from music_app.services.cue_corrections import CueCorrectionError, CueCorrectionService

    try:
        written = CueCorrectionService(config).apply_track_fields(library_id=library_id, album_key=album_key,
                                                                  account_id=account_id,
                                                                  fields_by_track=fields_by_track)
    except CueCorrectionError as error:
        return str(error)
    if recorded is not None:
        recorded.extend(int(sheet) for sheet in written or ())
    return None


def _loose_edits(config):
    return LooseTrackEdits(config)


def _write_tries(config):
    return WriteTries(config)


def _write_runs(config):
    return MusicBrainzWriteRuns(config)


def _repository(config):
    from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository

    return MusicBrainzCorrectionsPostgresRepository(config)


class MusicBrainzCorrectionsWriter:
    def __init__(self, app, *, poll_seconds: float = _POLL_SECONDS, now=lambda: datetime.now(timezone.utc)) -> None:
        self._app = app
        self._poll_seconds = poll_seconds
        self._now = now
        self._run: dict[str, object] | None = None
        self._partly = False  # The album being written left some of its files as they were.
        self._requested: tuple | None = None  # (run, actor, picked rows) waiting for the writer's own task.
        self._wake = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._next_auto_run: datetime | None = None
        # An edition Combine's tag saves (one job at a time), run by this task like a run's saves.
        self._tag_job: dict[str, object] | None = None
        self._tag_requested: tuple | None = None
        # One-file albums whose CUE sheet may be written now, handed over by the background lanes (in order, once
        # each), and whether the start's catch-up still has rows to walk.
        self._sheets: dict[str, None] = {}
        self._sheets_lock = threading.Lock()
        # An Undo of a loose track's written title: the account its put-back is made as.
        self._loose_put_backs: int | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._catching_up = True
        self._catch_up_retry_at: datetime | None = None
        self._steps_retry_at: datetime | None = None  # Due at the first pass.
        self._steps_retry_wait = _STEP_RETRY
        # What each album's sheet was last tried for (its row and file): a refresh after a failed try hands the
        # album over again, and it is not tried again until one of them changes.
        self._sheet_tried: dict[tuple[str, int], tuple] = {}
        # The album being written, for the log, and how its write is told as failed.
        self._album_id: object = None
        self._fail = None
        # Of the write under way: the items that failed before, whose repeats Log History is not told of each time; the
        # items written, each with the changes tried (None: all), to be taken off the tries at the next look for due ones; and
        # whether the item being written stays on them.
        self._tried_before: frozenset[str] = frozenset()
        self._done: dict[str, list[dict[str, object]] | None] = {}
        self._due_again = False
        # The run whose writes are being linked for its one Undo (0976); whether the runs a stop left open were looked
        # for; and whether an Undo of a run is asked for.
        self._write_run: WriteRun | None = None
        self._runs_resumed = False
        self._undoing_runs = False
        self._runs_dropped_at: datetime | None = None

    @property
    def _config(self):
        return self._app.state.config

    def start(self) -> None:
        from music_app.services.one_file_sheet_requests import listen

        self._loop = asyncio.get_running_loop()
        listen(self.request_sheets)
        self._task = asyncio.create_task(self._run_writer(), name="albumhaven-musicbrainz-corrections-writer")

    async def stop(self) -> None:
        from music_app.services.one_file_sheet_requests import listen

        listen(None)
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    def progress(self) -> dict[str, object] | None:
        """The latest run as its button and notification card show it, until dismissed."""
        run = self._run
        if run is None or run.get("dismissed"):
            return None
        return {key: run[key] for key in ("id", "rows", "written", "albums", "failed", "broke_off", "running",
                                          "started_at", "finished_at", "origin")}

    def dismiss(self, run_id: str) -> bool:
        run = self._run
        if run is None or run["id"] != run_id or run["running"]:
            return False
        run["dismissed"] = True
        return True

    def start_run(self, *, actor_account_id: int, rows: list[Mapping[str, object]] | None = None,
                  total_rows: int, origin: str = "request") -> dict[str, object] | None:
        """Ask the writer's own task to write every row (``rows`` None) or the picked ones as
        ``actor_account_id``; None while a run is going. The caller checked the switch, the actor and the count.
        Nothing is written here: a request only hands the run over."""
        if self._run is not None and self._run["running"]:
            return None
        started = self._now()
        self._run = {"id": started.strftime("%Y%m%dT%H%M%S%f"), "rows": int(total_rows), "written": 0, "albums": 0,
                     "failed": 0, "broke_off": False, "running": True, "started_at": started.isoformat(), "finished_at": None,
                     "origin": origin, "dismissed": False}
        self._requested = (self._run, actor_account_id, rows)
        self._wake.set()
        return self.progress()

    def start_tag_job(self, *, actor_account_id: int, library_id: int,
                      albums: list[Mapping[str, object]]) -> dict[str, object] | None:
        """Ask the writer's own task to save each album's tags ({title, paths, updates}) as ``actor_account_id``,
        one Edit Tags save after another: an edition Combine's step after its moves. None while a job runs."""
        if self.tag_job_running():
            return None
        self._tag_job = {"id": uuid4().hex, "running": True, "albums": len(albums), "saved": 0, "error": None}
        self._tag_requested = (self._tag_job, int(actor_account_id), int(library_id), list(albums))
        self._wake.set()
        return dict(self._tag_job)

    def request_loose_put_backs(self, *, actor_account_id: int) -> None:
        """Ask the writer's own task to put back the written titles of undone loose tracks: nothing is written
        here."""
        self._loose_put_backs = int(actor_account_id)
        self._wake.set()

    def request_run_undo(self) -> None:
        """Ask the writer's own task to go on with the Undos of write runs that are stored as asked for."""
        self._undoing_runs = True
        self._wake.set()

    def undo_waits(self) -> str | None:
        """Why the Undo of a write run stands still for now, as its entry says it; None while it goes on."""
        if not file_writes_enabled(self._config):
            return f"{WRITES_OFF} The Undo goes on by itself once it is on again."
        if self._run is not None and self._run["running"]:
            return "Files are being written. The Undo goes on by itself after that."
        if self._scan_in_progress():
            return "The library is being scanned. The Undo goes on by itself after that."
        return None

    def request_sheets(self, album_keys: list[str]) -> None:
        """Hand one-file albums to the writer's task (from any thread): each is written once, in order."""
        with self._sheets_lock:
            self._sheets.update(dict.fromkeys(str(key) for key in album_keys))
        loop = self._loop
        if loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(self._wake.set)

    def retry_sheets(self, album_keys: list[str]) -> None:
        """Albums whose CUE sheet was redone: each is tried again, also where nothing changed since its last try."""
        for tried in [key for key in tuple(self._sheet_tried) if key[0] in album_keys]:
            self._sheet_tried.pop(tried, None)
        self.request_sheets(album_keys)

    def tag_job_running(self) -> bool:
        return self._tag_job is not None and bool(self._tag_job["running"])

    def tag_job(self, job_id: str) -> dict[str, object] | None:
        """The tag job as its Combine follows it, or None when it is not the latest one."""
        job = self._tag_job
        return dict(job) if job is not None and job["id"] == job_id else None

    async def write_requested(self) -> None:
        """Write the run asked for, if any, then the tag job asked for, if any (the writer's own task)."""
        requested, self._requested = self._requested, None
        if requested is not None:
            await self._write(*requested)
        if self._undoing_runs:
            await self._undo_runs()
        tag_requested, self._tag_requested = self._tag_requested, None
        if tag_requested is not None:
            await self._write_tag_job(*tag_requested)
        actor, self._loose_put_backs = self._loose_put_backs, None
        if actor is not None and file_writes_enabled(self._config):
            await self._write_loose_tracks(None, actor, None, put_backs_only=True)
        await self._write_sheets()
        await self._retry_file_steps_if_due()

    async def _resume_runs(self) -> None:
        """Once after a start: end the runs a stop left open, and go on with an Undo it broke off."""
        if self._runs_resumed:
            return
        try:
            self._undoing_runs |= await run_in_threadpool(_write_runs(self._config).resume, now=self._now())
            self._runs_resumed = True
        except Exception as error:  # Looked for again with the next pass.
            _LOGGER.warning("The runs a stop left open could not be read: %s.", type(error).__name__)

    async def _drop_old_runs_if_due(self) -> None:
        """Every hour, between two runs, one small step of the runs' clean-up; the next pass goes on while more are left."""
        now = self._now()
        if self._runs_dropped_at is not None and now < self._runs_dropped_at + _RUNS_DROPPED_EVERY:
            return
        self._runs_dropped_at = now
        try:
            if await run_in_threadpool(_write_runs(self._config).drop_old, now=now):
                self._runs_dropped_at = None
        except Exception as error:  # Tried again in an hour.
            _LOGGER.warning("The old runs of MusicBrainz corrections could not be deleted: %s.", type(error).__name__)

    async def _undo_runs(self) -> None:
        """Take back the write runs whose Undo is asked for: each write by its own Undo, newest first, its outcome
        stored before the next. What changed since stays, and the run's Undo ends with an entry that tells it. Work
        asked for meanwhile goes first: the Undo makes way after each write, and goes on after it."""
        runs, errors = _write_runs(self._config), 0
        while file_writes_enabled(self._config):
            while self._scan_in_progress():
                await asyncio.sleep(_SCAN_WAIT_SECONDS)
            write = await run_in_threadpool(runs.next_write)
            if write is None:
                self._undoing_runs = False
                return
            if write["position"] is None:
                await run_in_threadpool(runs.end_undo, int(write["run_id"]), now=self._now())
                continue
            try:
                outcome = await self._undo_write(runs, write)
                errors = 0
            except asyncio.CancelledError:
                raise
            except Exception as error:
                outcome, errors = {"state": "stayed", "note": NOT_PUT_BACK.rstrip(".")}, errors + 1
                await self._not_written(errors, error)
            await run_in_threadpool(runs.settle, write, **outcome)
            if self._wake.is_set():
                return

    async def _undo_write(self, runs, write: Mapping[str, object]) -> dict[str, object]:
        """Take back one write of a run: what became of it, as the run keeps it."""
        if write["undo_ref"] is None:
            return {"state": "stayed"}  # The run's own entry says so.
        if (track_id := loose_track_of(write["undo_ref"])) is not None:
            return await self._undo_loose_write(runs, write, track_id)
        result = await HistoryUndo(self._config, write_tags=self.put_back_tags).undo(
            str(write["undo_ref"]), actor_account_id=write["account_id"], unasked=True)
        if result.get("passed"):
            return {"state": "passed"}
        album = str(result.get("album") or "")
        if "refused" in result:
            return {"state": "stayed", "note": f"{album}: {result['refused']}".removeprefix(": ").rstrip(".")}
        # "Harbor Lights, 01.flac: the title was changed to 'Lantern' afterwards"
        note = f"{album}, {'; '.join(result['stays'])}".removeprefix(", ") if result["stays"] else None
        return {"state": "stayed" if note and not result["back"] else "back", "back": result["back"], "note": note}

    async def _undo_loose_write(self, runs, write: Mapping[str, object], track_id: int) -> dict[str, object]:
        """A loose track's write: the changes its file still holds are undone and put back at once."""
        library_id = int(write["library_id"])
        changes = await run_in_threadpool(runs.loose_changes, library_id=library_id, track_id=track_id,
                                          written_at=write["written_at"])
        if not changes:
            return {"state": "passed"}
        path = changes[0]["path"]
        if not path or not await run_in_threadpool(os.path.lexists, path):
            return {"state": "stayed", "note": "A loose track is no longer in the library"}
        name = ntpath.basename(str(path))
        held = (await run_in_threadpool(read_fields, {str(path): {row["field"]: None for row in changes}})).get(str(path))
        if held is None:
            return {"state": "stayed", "note": f"{name} could not be read"}
        ours = [row for row in changes if held.get(row["field"], "").strip() == str(row["proposed_value"]).strip()]
        note = "; ".join(f"{name}: the {row['field']} was changed afterwards" for row in changes
                         if row not in ours) or None
        if not ours:
            return {"state": "stayed", "note": note}
        edits = _loose_edits(self._config)
        picked = [{"track_id": track_id, **{key: str(row[key]) for key in ("field", "current_value", "proposed_value")}}
                  for row in ours]
        await run_in_threadpool(edits.decide, decision="undone", from_states=("applied",), picked=picked,
                                actor_account_id=write["account_id"], now=self._now(), written=True)
        # A song of a folder that is one release: its folder's other songs are undone with it, and owed theirs.
        self._loose_put_backs = write["account_id"]
        due = await run_in_threadpool(edits.due, limit=1, picked=picked, put_backs_only=True)
        if not due or not await self._write_loose_track(edits, due[0], write["account_id"]):
            return {"state": "stayed", "note": "; ".join(filter(None, (f"{name} could not be put back", note)))}
        return {"state": "back", "back": len(ours), "note": note}

    async def _end_run(self, run: WriteRun) -> None:
        """The entry of a run of more than one write; one that cannot be recorded ends at the next start."""
        if run.writes < 2:
            return
        try:
            await run_in_threadpool(_write_runs(self._config).end, run.id, now=self._now())
        except Exception as error:
            await log_caught_off_event_loop(
                _LOGGER.exception, "A run of MusicBrainz corrections was not recorded in Log History.", error=error)

    async def _retry_file_steps_if_due(self) -> None:
        """Try the unfinished file steps again when their wait is over (never while writing to files is off): the
        open steps are few and read by their index, each handled by its own keys."""
        now = self._now()
        if not file_writes_enabled(self._config) or (self._steps_retry_at is not None and now < self._steps_retry_at):
            return
        handled = await self._recover_file_steps(idle_seconds=_STEP_IDLE_SECONDS)
        self._steps_retry_wait = min(self._steps_retry_wait * 2, _STEP_RETRY_MAX) if handled else _STEP_RETRY
        self._steps_retry_at = now + self._steps_retry_wait

    async def _write_sheets(self) -> None:
        """The CUE sheets handed over, then one page of the catch-up; while it has more, the task comes back for it
        after anything else asked for meanwhile."""
        if not file_writes_enabled(self._config):
            with self._sheets_lock:
                handed = len(self._sheets)
                self._sheets.clear()  # The catch-up of the next start with writing on finds them.
            if handed:
                _LOGGER.info("The corrections writer skips %d albums handed over for a CUE sheet: writing to files "
                             "is off.", handed)
            return
        while True:
            with self._sheets_lock:
                if not self._sheets:
                    break
                album_key = next(iter(self._sheets))
                del self._sheets[album_key]
            await self._write_sheet(album_key)
        if not self._catching_up and self._catch_up_retry_at is not None and self._now() >= self._catch_up_retry_at:
            self._catching_up, self._catch_up_retry_at = True, None
        if self._catching_up:
            self._catching_up = await self._catch_up_page()
            if self._catching_up:
                self._wake.set()

    async def _catch_up_page(self) -> bool:
        """Write the CUE sheets of the next page of albums with a sheet row, after where the pass stopped (kept in
        Postgres, 0473); False once it reached the end, or after an error until the hour's retry."""
        repository = _repository(self._config)
        try:
            after = await run_in_threadpool(repository.sheet_catch_up) or ""
            page = await run_in_threadpool(repository.one_file_sheet_albums, after=after, limit=_SHEET_PAGE)
            for album_key in page:
                await self._write_sheet(album_key)
            done = len(page) < _SHEET_PAGE
            if after or not done:  # A pass that starts and ends with this page keeps no place, and none is kept.
                await run_in_threadpool(repository.save_sheet_catch_up, after=None if done else page[-1],
                                        observed_at=self._now())
            return not done
        except asyncio.CancelledError:
            raise
        except Exception as error:
            # No traceback is formatted on the event loop (BI-08).
            _LOGGER.warning("The CUE sheets of albums in one file could not be caught up: %s.", type(error).__name__)
            self._catch_up_retry_at = self._now() + _SHEET_RETRY
            return False

    async def _write_sheet(self, album_key: str) -> None:
        """Write the album's CUE sheet as Write to files writes it, with no actor: only while its sheet row waits or
        is applied (never one the user undid) and its songs can be placed. One album's failure goes to its row and
        Log History, and never stops the writer."""
        try:
            while self._scan_in_progress():
                await asyncio.sleep(_SCAN_WAIT_SECONDS)
            rows = await run_in_threadpool(self._sheet_rows, album_key)
            if rows:
                await self._write_album(album_key, rows, None)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            _LOGGER.warning("A CUE sheet of an album in one file was not written: %s.", type(error).__name__)

    def _sheet_rows(self, album_key: str) -> list[Mapping[str, object]]:
        """The album's CUE sheet rows to write now, one per file (an album held as several files has one each): none
        for a file whose songs cannot be placed yet (not measured, or the release's lengths do not fit the file),
        which leaves it waiting without a failure, or that was tried as it is now."""
        from pathlib import Path

        from music_app.services.musicbrainz_one_file_steps import OneFileSteps
        from music_app.services.one_file_levels_postgres import file_identity

        repository = _repository(self._config)
        album = repository.album_write(album_key=album_key, picked=True)
        rows = []
        skipped: list[str] = []
        for row in album["rows"]:
            if row.get("kind") != CUE_KIND:
                continue
            part = int(row.get("track_number") or 0)
            plan = repository.one_file_plan(library_id=int(album["library_id"]), album_key=album_key, part=part)
            if plan is None:
                skipped.append("no plan for its file")
                continue
            if not OneFileSteps(self._config).song_starts(plan, list(plan["tracks"])).starts:
                skipped.append("its songs cannot be placed yet")
                continue
            try:
                identity = tuple(file_identity(Path(str(plan["path"]))).values())
            except OSError:
                skipped.append("its file could not be read")
                continue
            tried = (row_identity(row), identity)
            if self._sheet_tried.get((album_key, part)) == tried:
                skipped.append("tried as it is now")
                continue
            self._sheet_tried[(album_key, part)] = tried
            rows.append(row)
        if not rows:
            # By the album's id: its key holds its names.
            _LOGGER.info("The corrections writer skips the CUE sheet of album %s: %s.", album.get("album_id"),
                         "; ".join(sorted(set(skipped))) or "no CUE sheet row to write")
        return rows

    async def _write_tag_job(self, job, actor_account_id: int, library_id: int, albums) -> None:
        """Each album's save under the key its files hold just before it runs (an earlier save can change it);
        the first that fails ends the job with a reason naming the album, and Combine again writes the rest."""
        from music_app.services import album_folder_combine

        title = None
        try:
            for album in albums:
                title = str(album.get("title") or "")
                while self._scan_in_progress():
                    await asyncio.sleep(_SCAN_WAIT_SECONDS)
                key = await run_in_threadpool(album_folder_combine.current_album_key, self._config, library_id,
                                              list(album["paths"]))
                if not key or not await self._write_tags({"library_id": library_id}, key, dict(album["updates"]), [],
                                                         actor_account_id):
                    break
                job["saved"] += 1
                title = None
                await run_in_threadpool(_append_combine_tags_history, self._config, library_id, actor_account_id,
                                        album)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            await log_caught_off_event_loop(
                _LOGGER.exception, "An edition's Combine could not write its tags.", error=error)
        finally:
            if job["saved"] < job["albums"]:
                job["error"] = (f'The tags of "{title}" were not written. ' if title else
                                "Not all the tags were written. ") + "Combine again to write the tags that are left."
            job["running"] = False

    async def _write(self, run, actor_account_id: int, picked: list[Mapping[str, object]] | None) -> None:
        linked = self._write_run = WriteRun(account_id=actor_account_id, origin=run["origin"], started_at=self._now())
        stopped = False
        try:
            if file_writes_enabled(self._config):  # With writing off nothing is finished, moved or taken out.
                await self._recover_file_steps()
                self._steps_retry_at = self._now() + self._steps_retry_wait
            loose = first = None
            if picked is not None:
                picked, loose = part_picked(picked)
            if file_writes_enabled(self._config):
                await self._take_off_done()  # Of a write that ended since the last look: none is started again first.
                # Kept before the first file, so that what this write does not come to is not forgotten.
                tries = _write_tries(self._config)
                if picked is None:
                    first, self._tried_before = await run_in_threadpool(
                        tries.start_all, account_id=actor_account_id, anew=run["origin"] != "auto_submit",
                        now=self._now(), limit=_PAGE)
                else:
                    await run_in_threadpool(tries.start, account_id=actor_account_id, albums=picked, loose=loose,
                                            now=self._now())
            errors = 0
            async for album_key, album_picked in self._albums(picked, first):
                while self._scan_in_progress():
                    await asyncio.sleep(_SCAN_WAIT_SECONDS)  # Resume after the scan publishes.
                if not file_writes_enabled(self._config):
                    _LOGGER.warning("MusicBrainz corrections stopped writing: %s", WRITES_OFF)
                    run["broke_off"] = True
                    break
                try:
                    written = await self._write_album(album_key, album_picked, actor_account_id)
                    errors = 0
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    written, errors = None, errors + 1
                    await self._not_written(errors, error)
                if written is None:
                    run["failed"] += 1
                else:
                    run["written"] += written
                    run["albums"] += 1
                    run["failed"] += int(self._partly)
            if file_writes_enabled(self._config) and (loose is None or loose):
                await self._write_loose_tracks(run, actor_account_id, loose)
        except asyncio.CancelledError:
            stopped = True
            raise
        except Exception as error:
            run["broke_off"] = True
            await log_caught_off_event_loop(_LOGGER.exception, "MusicBrainz corrections could not be written.", error=error)
        finally:
            self._tried_before, self._write_run = frozenset(), None
            if not stopped:  # Else the next start ends it.
                await self._end_run(linked)
            run["running"] = False
            run["finished_at"] = self._now().isoformat()

    async def _written(self, item: str, tried: list[dict[str, object]] | None) -> None:
        """Nothing of the ``tried`` changes (None: every one of the item) is left to try again: taken off with the
        next look for due items, or a page at a time."""
        self._done[item] = tried
        if len(self._done) >= _PAGE:
            await self._take_off_done()

    async def _take_off_done(self) -> None:
        if self._done:
            await run_in_threadpool(_write_tries(self._config).done, self._done)
            self._done = {}

    async def _retry_writes_if_due(self) -> None:
        """Try again what a started write left as it was, or never came to, as whoever started it: none is made while a
        scan runs, a write is asked for or its drive is away. A pass takes every item once, a page at a time."""
        tries, seen, readable, errors = _write_tries(self._config), set(), {}, 0
        try:
            while self._may_retry():
                due = await run_in_threadpool(tries.due, now=self._now(), limit=_PAGE, done=self._done)
                self._done = {}
                due = [item for item in due if item["item"] not in seen]
                if due and not seen:
                    await self._recover_file_steps()
                seen.update(item["item"] for item in due)
                if others := [item["item"] for item in due if not item["owned"]]:
                    await run_in_threadpool(tries.wait, others, until=None)
                if away := await run_in_threadpool(self._on_missing_drives, due, readable) if due else ():
                    await run_in_threadpool(tries.wait, sorted(away), until=self._now() + PAUSES[0])
                for item in due:
                    if not item["owned"] or item["item"] in away:
                        continue
                    if not self._may_retry():
                        return
                    self._tried_before = frozenset([item["item"]] if item["attempts"] else ())
                    self._due_again = False
                    try:
                        await self._write_again(item)
                        errors = 0
                    except asyncio.CancelledError:
                        raise
                    except Exception as error:
                        errors += 1
                        if not self._due_again:  # Nothing counted this try: the next pass does not begin with it.
                            await run_in_threadpool(tries.wait, [item["item"]], until=self._now() + PAUSES[0])
                        await self._not_written(errors, error)
                if not due:
                    return
        finally:
            self._tried_before = frozenset()

    def _may_retry(self) -> bool:
        return file_writes_enabled(self._config) and self._requested is None and not self._scan_in_progress()

    def _on_missing_drives(self, due, readable: dict[str, bool]) -> set[str]:
        """Those of the ``due`` items whose library folder cannot be read now; each folder is looked at once
        (``readable``)."""
        from music_app.services.library_reachability import folder_is_readable
        from music_app.services.library_roots import get_library_roots, root_definition_for_path

        roots, away = get_library_roots(self._config), set()
        for item in due:
            root = root_definition_for_path(roots, item["path"]) if item["path"] else None
            if root is None:
                continue
            path = str(root["path"])
            if path not in readable:
                readable[path] = folder_is_readable(path)
            if not readable[path]:
                away.add(item["item"])
        return away

    async def _write_again(self, item: Mapping[str, object]) -> None:
        """One item's changes that are still approved, and nothing else of it."""
        if item["track_id"] is not None:
            edits = _loose_edits(self._config)
            page = await run_in_threadpool(edits.due, after=0, limit=1, put_backs_only=False, picked=[
                {"track_id": item["track_id"], **row} for row in item["rows"]])
            due = {**page[0], "changes": [change for change in to_write(page[0])
                                          if named([change], LOOSE_IDENTITY)[0] in item["rows"]]} if page else None
            if due and due["changes"]:
                await self._write_loose_track(edits, due, item["account_id"])
            else:
                await self._written(item["item"], None)
            return
        album = await run_in_threadpool(_repository(self._config).album_write, album_key=item["album_key"],
                                        picked=item["rows"] is not None)
        # Of an item its write never came to: those approved by then, or applied by themselves.
        rows = [row for row in _tried_again(album["rows"])
                if (item["rows"] is None or named([row])[0] in item["rows"])
                and (item["attempts"] or row.get("decided_at") is None or row["decided_at"] <= item["started_at"])]
        if not rows or await self._write_album(item["album_key"], rows, item["account_id"]) == 0:
            await self._written(item["item"], None)

    async def _not_written(self, errors: int, error: Exception) -> None:
        """One album or song met an error: the run goes on with the next one, unless it is the ``errors``-th in a row
        (the database is away)."""
        if errors >= _ERRORS_IN_A_ROW:
            raise error
        await log_caught_off_event_loop(
            _LOGGER.exception, "MusicBrainz corrections of one album or song could not be written.", error=error)

    async def _write_loose_tracks(self, run, actor_account_id: int, picked: list[Mapping[str, object]] | None, *,
                                  put_backs_only: bool = False) -> None:
        """Save the tags each loose track's file is owed (musicbrainz_loose_track_edits): the ``picked`` changes alone
        when given, else every due track's, a page at a time by track. One Edit Tags save a file, as its own
        album of one; its Log History entries follow, then the stored rows say they are written. A file that cannot
        be saved stays owed, for the next run."""
        edits, after, errors = _loose_edits(self._config), 0, 0
        while True:
            page = await run_in_threadpool(edits.due, after=after, limit=_PAGE, picked=picked,
                                           put_backs_only=put_backs_only)
            for due in page:
                after = int(due["track_id"])
                while self._scan_in_progress():
                    await asyncio.sleep(_SCAN_WAIT_SECONDS)
                if not file_writes_enabled(self._config):
                    if run is not None:
                        run["broke_off"] = True
                    return
                try:
                    saved = await self._write_loose_track(edits, due, actor_account_id)
                    errors = 0
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    saved, errors = False, errors + 1
                    await self._not_written(errors, error)
                if run is not None:
                    run["written" if saved else "failed"] += len(due["changes"]) if saved else 1
            if len(page) < _PAGE:
                return

    async def _write_loose_track(self, edits, due, actor_account_id: int) -> bool:
        from music_app.services.log_history import append_log_history

        item, tried = track_item(due["track_id"]), named(to_write(due), LOOSE_IDENTITY)
        quiet, refused = item in self._tried_before, []

        async def failed(reason: str) -> None:
            await run_in_threadpool(edits.failed, due, now=self._now(), reason=reason)
            if not tried:
                return  # An undone change's old value is owed as it was.
            self._due_again = True
            told = await run_in_threadpool(
                _write_tries(self._config).failed, library_id=int(due["library_id"]), track_id=int(due["track_id"]),
                account_id=actor_account_id, rows=tried, tried=tried, reason=reason, now=self._now())
            if told and (quiet or not due["path"]):  # Else the save itself told of it.
                await run_in_threadpool(
                    record, self._config, "musicbrainz_write_failed", library_id=int(due["library_id"]),
                    account_id=actor_account_id, reason=told, message=change_text(to_write(due)),
                    files=[due["path"]] if due["path"] else [], album={
                        "album_title": due.get("compared_album"), "artist_name": due.get("compared_artist")})

        try:
            if due["path"]:
                await run_in_threadpool(edits.keep_loose, due)
            saved = bool(due["path"]) and await self._write_tags(
                due, "", tag_updates(due), [], actor_account_id, approved_over={due["path"]: held_tags(due)},
                refused=refused, quiet=quiet)
        except asyncio.CancelledError:
            raise
        except Exception:
            await failed(NOT_SAVED)
            raise
        if saved:
            for entry in history_entries(due):
                await run_in_threadpool(append_log_history, self._config, entry, scope=scope(
                    library_id=int(due["library_id"]), account_id=actor_account_id))
            await run_in_threadpool(edits.written, due, now=self._now(), run=self._write_run)
            await self._written(item, tried)
        else:
            await failed(refused[0] if refused else NOT_SAVED)
        return saved

    async def _recover_file_steps(self, **options) -> int:
        """A crash may have left an album's renames half done: its tag save's outcome finishes or cancels them. A
        split's original still in its folder is taken out. How many steps were handled."""
        try:
            handled = await run_in_threadpool(_file_steps(self._config).recover, **options)
            for _step, reason in handled:
                if reason:
                    _LOGGER.warning("MusicBrainz corrections could not finish renaming files: %s", reason)
            if failed := [step for step, reason in handled if reason]:
                await run_in_threadpool(_repository(self._config).keep_step_failures, failed)
            return len(handled)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            await log_caught_off_event_loop(
                _LOGGER.exception, "MusicBrainz corrections could not check for unfinished renames.", error=error)
            return 0

    async def _albums(self, picked, first):
        """Each album to write once, with its picked rows (None: all of them); ``first``: the first page, when read."""
        if picked is not None:
            by_album: dict[str, list[Mapping[str, object]]] = {}
            for row in picked:
                by_album.setdefault(str(row["album_key"]), []).append(row)
            for album_key, rows in by_album.items():
                yield album_key, rows
            return
        repository, after, page = _repository(self._config), None, first
        while True:
            if page is None:
                page = await run_in_threadpool(repository.write_albums, after=after, limit=_PAGE)
            for album in page:
                yield str(album["album_key"]), None
            if len(page) < _PAGE:
                return
            after, page = (page[-1]["sort_title"], page[-1]["album_key"]), None

    async def _write_album(self, album_key: str, picked, actor_account_id: int) -> int | None:
        """Write one album's rows; how many were written, or None when it failed (tried again at the next run). An
        Undo from Log History of the same album waits for it, and it for an Undo."""
        async with album_lock(album_key):
            self._album_id, self._partly, self._fail, self._due_again = None, False, None, False
            try:
                written = await self._write_album_rows(album_key, picked, actor_account_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                if self._fail is not None:
                    await self._fail(NOT_SAVED)
                raise
            if actor_account_id is not None and self._album_id is not None and not self._due_again:
                await self._written(album_item(self._album_id), None if picked is None else named(picked))
            _LOGGER.info("The corrections writer finished album %s: %s.", self._album_id,
                         "not written" if written is None else f"{written} rows written")
            return written

    async def _write_album_rows(self, album_key: str, picked, actor_account_id: int) -> int | None:
        repository = _repository(self._config)
        # Picked rows are the user's own choice; otherwise the library's setting, read with the rows, says what is
        # written.
        album = await run_in_threadpool(repository.album_write, album_key=album_key, picked=picked is not None)
        if album["rows"] and album["rows"][0].get("marked"):
            # Changed since it was compared: compared again first, as its rows may name another song by now. A row that
            # is another change after it has lost its approval, and a pick of the old one finds none.
            await run_in_threadpool(repository.refresh, album_ids=[int(album["album_id"])])
            album = await run_in_threadpool(repository.album_write, album_key=album_key, picked=picked is not None)
        # The log names the album by its id: its key holds its names.
        self._album_id = album.get("album_id")
        if not album["rows"]:
            _LOGGER.info("The corrections writer skips album %s: no row left to write.", self._album_id)
            return 0  # Written or undone since the run listed it.
        _LOGGER.info("The corrections writer starts on album %s: %d rows (%s), %s.", self._album_id, len(album["rows"]),
                     ", ".join(sorted({str(row.get("kind")) for row in album["rows"]})),
                     "the rows picked" if picked is not None else "every row to write")
        known = [file for row in album["rows"] for file in row.pop("known_files", None) or ()]
        cue: dict[int, dict[str, object]] = {}
        picked = with_joined_rows(album, picked)
        wanted = None if picked is None else {row_identity(row) for row in picked}
        tried = [row for row in album["rows"] if wanted is None or row_identity(row) in wanted]

        async def settle(reason: str | None, rows=tried) -> None:
            """What the write made of the rows it tried: the Edits Queue counts and shows those it left as they were."""
            await run_in_threadpool(repository.record_write_outcome, library_id=int(album["library_id"]),
                                    album_key=album_key, rows=rows, reason=reason, observed_at=self._now())

        async def failed(reason: str, again=None) -> None:
            """The album not written: its rows stay as they were, and they and Log History hold why. ``again``: the ones
            to try again by themselves, where not every one that can be."""
            await settle(reason)
            await told(reason, _tried_again(tried) if again is None else again)

        async def told(reason: str, again) -> None:
            if again and actor_account_id is not None:  # No one started an album's CUE sheet that writes itself.
                self._due_again = True
                reason = await run_in_threadpool(
                    _write_tries(self._config).failed, library_id=int(album["library_id"]),
                    album_id=int(album["album_id"]), account_id=actor_account_id, rows=named(again),
                    tried=named(tried), reason=reason, now=self._now())
                if reason is None:
                    return
            await run_in_threadpool(record, self._config, "musicbrainz_write_failed", library_id=int(album["library_id"]),
                                    account_id=actor_account_id, album=album, reason=reason)

        self._fail = failed
        try:
            identity = written_identity(album, picked)
            if identity and await run_in_threadpool(repository.other_edition_holds, album_key=album_key, **identity):
                raise AlbumNotWritable("Another edition already has this title, edition and year; the two would become "
                                       "one album.")
            updates, count = album_updates(album, picked, cue=cue)
            renames = await run_in_threadpool(file_renames, album, picked, exists=os.path.lexists)
        except AlbumNotWritable as error:
            _LOGGER.warning("MusicBrainz corrections for one album were not written: %s", error)
            return await failed(str(error))

        async def log(event: str, *, rows=(), written=None, changes=None, also=(), linked=False, **entry) -> None:
            """The write's Log History entry, and the rows it wrote under its reference (for its Undo); those
            ``written`` into files of their own stay in the queue. The write run it belongs to is stored with them, with
            the run's writes that have no rows of their own (``also``; ``linked`` when they are told of here)."""
            await run_in_threadpool(record, self._config, event, library_id=int(album["library_id"]),
                                    account_id=actor_account_id, album=album, album_key=album_key, **entry)
            run, undo_ref = self._write_run, entry.get("undo_ref")
            stored = {}
            if run is not None and not linked and (undo_ref or event in WITHOUT_UNDO):
                write = run.write(undo_ref, changes=len(rows) if changes is None else changes, album_key=album_key)
                if not rows or not undo_ref:
                    await run_in_threadpool(_write_runs(self._config).link, run, int(album["library_id"]), write)
                else:
                    stored = {"linked": run.params(int(album["library_id"]), [
                        write, *(run.write(name, album_key=album_key) for name in also if name)])}
            if rows and undo_ref:
                await run_in_threadpool(record_write_rows, self._config, library_id=int(album["library_id"]),
                                        undo_ref=undo_ref, rows=rows, album_key=album_key, album=album,
                                        files=written, **stored)

        broken = broken_files(album, picked)
        stays: list[tuple[dict[str, object], str]] = []
        relocations = folder_moves(album, picked) + album_folder_moves(album, picked, stays=stays)
        # A joined album's disc folders, each moved whole under the album folder its row names.
        disc_plans = [plan for plan in disc_folder_plans(album, picked) if plan["target"]]
        # A found track that moves is named by its move ("07 - Title"), not renamed where it is.
        moving = {move["source"] for move in relocations}
        renames = [rename for rename in renames if rename[0] not in moving]
        bonus_items = [row for row in album["rows"] if row["field"] == BONUS_DISC_FIELD
                       and (wanted is None or row_identity(row) in wanted)]
        one_file = [row for row in album["rows"] if row.get("kind") in (CUE_KIND, SPLIT_KIND)
                    and (wanted is None or row_identity(row) in wanted)]
        converting = [row for row in album["rows"] if row.get("kind") == CONVERT_KIND
                      and (wanted is None or row_identity(row) in wanted)]
        # Each file this write touches is the one the library read, or nothing of the album is written: at the same path
        # another song may stand by now. The library reads the file again, and the rows are compared with that.
        touched = {*updates, *(source for source, _target in renames), *(move["source"] for move in relocations),
                   *(str(track["path"]) for plan in disc_plans for track in plan["tracks"])}
        if one_file or converting:
            touched |= {str(track["path"]) for track in album["tracks"] if track.get("path")}
        if (other := await run_in_threadpool(replaced_file, known, sorted(touched))) is not None:
            return await failed(f"{ntpath.basename(other)} is no longer the file the library read, so nothing of this "
                                "album was written.")
        steps = _file_steps(self._config)
        # A folder that must not move is recorded with why; alone, its row stays to say so.
        for track, reason in stays:
            await run_in_threadpool(steps.keep_folder, library_id=int(album["library_id"]), album_key=album_key,
                                    track=track, reason=reason)
        if not updates and not cue and not broken and not bonus_items and not relocations and not one_file \
                and not converting and not disc_plans:
            return await failed(stays[0][1]) if stays else 0
        tag_rows = [row for row in album["rows"] if row["field"] in TAG_FIELDS and row.get("kind") != "broken_file"
                    and (wanted is None or row_identity(row) in wanted)]
        # The tag rows a save left out of a file, each with why: they stay to be written.
        left: list[tuple[Mapping[str, object], str]] = []
        if updates:
            # Each written field read before and after the write, for its Undo from Log History.
            renamed = dict(renames)
            track_ids = {renamed.get(str(track["path"]), str(track["path"])): int(track["track_id"])
                         for track in album["tracks"] if track.get("path") and track.get("track_id") is not None}
            before = await run_in_threadpool(read_fields, updates)
            renamed_steps: list[int] = []
            refused: list[str] = []
            unsaved: dict[str, str] = {}
            if await self._write_tags(album, album_key, updates, renames, actor_account_id, track_ids=track_ids,
                                      recorded=renamed_steps, all_or_nothing=any(
                                          row.get("kind") == TRACK_ORDER_KIND for row in tag_rows),
                                      approved_over={str(file["path"]): file["tags"] for file in known if file.get("tags")},
                                      refused=refused, unsaved=unsaved,
                                      quiet=album_item(album["album_id"]) in self._tried_before) is False:
                return await failed(refused[0] if refused else NOT_SAVED)
            if unsaved:
                tag_rows, left = rows_left(album, tag_rows, unsaved)
                updates = {path: fields for path, fields in updates.items() if path not in unsaved}
                renames = [rename for rename in renames if rename[0] not in unsaved]
            after = await run_in_threadpool(read_fields, {renamed.get(path, path): fields
                                                          for path, fields in updates.items()})
            tag_ref = await run_in_threadpool(
                record_tag_write, self._config, library_id=int(album["library_id"]), album_key=album_key,
                fields=tag_write_fields({renamed.get(path, path): values for path, values in before.items()}, after,
                                        track_ids))
            renames_ref = ref("steps", renamed_steps) if renames else None
            await log("musicbrainz_correction", files=updates, message=change_text(tag_rows), count=len(tag_rows),
                undo_ref=tag_ref, rows=tag_rows, also=[renames_ref],
                written=await run_in_threadpool(written_into, album, tag_rows, [row for row, _reason in left]))
            if renames:
                await log("file_rename", files=[target for _source, target in renames], count=len(renames),
                    message="; ".join(" → ".join(file_names(pair)) for pair in renames),
                    undo_ref=renames_ref, changes=0, linked=bool(tag_ref and tag_rows))
        # The tracks a CUE sheet plays: their corrections saved as the CUE editor saves them, and the sheet written.
        if cue:
            sheets: list[int] = []
            reason = await run_in_threadpool(_write_cue_tracks, self._config, library_id=int(album["library_id"]),
                                             album_key=album_key, account_id=actor_account_id, fields_by_track=cue,
                                             recorded=sheets)
            if reason:
                _LOGGER.warning("MusicBrainz corrections for one album were not written into its CUE sheet: %s", reason)
                return await failed(reason)
            await log("musicbrainz_correction", message=change_text(tag_rows), count=len(tag_rows),
                undo_ref=ref("cue_tags", sheets), rows=tag_rows)
        # Approved broken files leave the library once the album's tags are written; one that stays keeps its row
        # waiting, with its reason on its removal step.
        removed, refused = 0, [reason for _track, reason in stays]
        gone, moved, moved_steps = [], [], []
        for track in broken:
            reason = await run_in_threadpool(steps.remove_broken, library_id=int(album["library_id"]),
                                             album_key=album_key, track=track)
            if reason:
                _LOGGER.warning("MusicBrainz corrections could not remove a broken file: %s", reason)
                refused.append(reason)
            else:
                removed += 1
                gone.append(track["path"])
        if gone:
            await log("file_remove", files=gone, count=len(gone), changes=len(gone))
        # Approved found tracks move into the album folder the user named, and an album's files outside its folder
        # into it, after the album's tags are written.
        for move in relocations:
            reason = await run_in_threadpool(steps.relocate, library_id=int(album["library_id"]),
                                             album_key=album_key, move=move, recorded=moved_steps)
            if reason:
                _LOGGER.warning("MusicBrainz corrections could not move a found track: %s", reason)
                refused.append(reason)
            else:
                removed += 1
                moved.append((move["source"], move.get("target") or ntpath.join(
                    str(move.get("parent_path") or ""), str(move.get("folder_name") or ""), str(move.get("file_name") or ""))))
        if moved:
            await log("file_move", files=[target for _source, target in moved], count=len(moved), message=move_text(moved),
                undo_ref=ref("steps", moved_steps),
                rows=[row for row in album["rows"] if row["field"] == "folder"
                      and (wanted is None or row_identity(row) in wanted)])
        # Each disc folder of a joined album: everything in it as one recorded step (its Undo puts every file back), and
        # the folder it left removed once empty. One that must stay is recorded with why; its row stays to say so.
        own_files = [str(track["path"]) for track in album["tracks"] if track.get("path")]
        for plan in disc_plans:
            disc_steps: list[int] = []
            try:
                files = await run_in_threadpool(folder_file_moves, plan, own_files)
                await run_in_threadpool(partial(
                    steps.relocate_many, library_id=int(album["library_id"]), album_key=album_key, moves=files,
                    recorded=disc_steps))
            except FileStepFailed as error:
                _LOGGER.warning("MusicBrainz corrections could not move a disc's folder: %s", error)
                await run_in_threadpool(steps.keep_folder, library_id=int(album["library_id"]), album_key=album_key,
                                        track=plan["tracks"][0], reason=str(error))
                refused.append(str(error))
                continue
            await run_in_threadpool(remove_emptied, str(plan["source"]))
            removed += 1
            await log("file_move", files=[move["target"] for move in files], count=len(files),
                      message=f"{ntpath.basename(str(plan['source']).rstrip(chr(92) + '/'))} → "
                              f"{plan['row']['proposed_value']}",
                      undo_ref=ref("steps", disc_steps), rows=[plan["row"]])
        # An album in one file: split when approved (its CUE sheet then goes with the file), else its CUE sheet written.
        # Of several files, each file on its own (its rows' track number), one Log History entry each. A file to split
        # is cut at its published sheet's songs: each one lacking them gets its sheet first, as a step of its own, and
        # no file is cut until every one has them.
        from music_app.services.musicbrainz_one_file_steps import SheetWaits

        parts = sorted({int(row.get("track_number") or 0) for row in one_file})
        uncut: set[int] = set()
        no_sheet: list[Mapping[str, object]] = []
        waiting: set[int] = set()
        for part in parts:
            file_rows = [row for row in one_file if int(row.get("track_number") or 0) == part]
            if not any(row["kind"] == SPLIT_KIND for row in file_rows):
                continue
            written_sheets = []
            needed, reason = await run_in_threadpool(self._sheet_before_split, album, album_key, file_rows,
                                                     written_sheets)
            if isinstance(reason, SheetWaits):
                uncut.update(parts)  # Nothing is cut before every file has its sheet's songs.
                waiting.update(parts)
            elif reason:
                _LOGGER.warning("MusicBrainz corrections could not write the CUE sheet a split needs: %s", reason)
                refused.append(reason)
                uncut.update(parts)
            elif needed:
                row = file_rows[0]
                await log("cue_sheet_replace" if needed == "replace" else "cue_sheet_write", files=[row["current_value"]],
                    count=int(row["proposed_value"]), message=f"{row['current_value']} → {row['proposed_value']} tracks",
                    undo_ref=ref("cue_sheet", written_sheets), changes=0)
        for part in parts:
            file_rows = [row for row in one_file if int(row.get("track_number") or 0) == part]
            if part in waiting or (part in uncut and any(row["kind"] == SPLIT_KIND for row in file_rows)):
                continue
            written_sheets: list[int] = []
            # A split stays listed as finished, with what becomes of its old file.
            finished = next((_finished_row(row) for row in file_rows if row["kind"] == SPLIT_KIND), None)
            reason = await run_in_threadpool(self._write_one_file, album, album_key, file_rows, written_sheets, finished)
            if isinstance(reason, SheetWaits):
                waiting.add(part)  # Its levels are read again first: no failure, no entry, the row as it is.
            elif reason:
                _LOGGER.warning("MusicBrainz corrections could not write an album in one file: %s", reason)
                refused.append(reason)
                no_sheet += [row for row in file_rows if finished is None]
            else:
                removed += len(file_rows)
                # A file's approved split stands for its sheet row too: one entry, the split's.
                row = next((row for row in file_rows if row["kind"] == SPLIT_KIND), file_rows[0])
                event = ("file_split" if row["kind"] == SPLIT_KIND
                         else "cue_sheet_replace" if row["field"] == CUE_REPLACE_FIELD else "cue_sheet_write")
                # A split's original is gone: it has no Undo.
                await log(event, files=[row["current_value"]], count=int(row["proposed_value"]),
                    message=f"{row['current_value']} → {row['proposed_value']} "
                            f"{'files' if row['kind'] == SPLIT_KIND else 'tracks'}",
                    undo_ref=None if row["kind"] == SPLIT_KIND else ref("cue_sheet", written_sheets),
                    queue_row=finished, changes=len(file_rows))
        # An album's files in a rare lossless format: each converted to its own new file, all or none. The originals
        # are on their way to the Recycle Bin, so it has no Undo.
        if converting:
            made: dict[str, object] = {}
            finished = _finished_row(converting[0])
            reason = await run_in_threadpool(self._convert_files, album, album_key, made, finished)
            if reason:
                _LOGGER.warning("MusicBrainz corrections could not convert an album's files: %s", reason)
                refused.append(reason)
            else:
                removed += len(converting)
                await log("files_convert", files=made["files"], count=len(made["files"]),
                          message=conversion_text(made["folder"], len(made["files"]), made["format"]),
                          queue_row=finished, changes=len(converting))
        applied = 0
        for row in bonus_items:
            if await self._write_bonus_disc(album, album_key, row, actor_account_id):
                applied += 1
            else:
                refused.append("A bonus disc was not added to its album.")
        # Its tags now hold the written values and its removed tracks are gone: compared again, the written rows
        # leave the queue.
        await run_in_threadpool(repository.refresh, album_ids=[int(album["album_id"])])
        if refused:
            return await failed(" ".join(dict.fromkeys([*refused, *(reason for _row, reason in left)])),
                                [row for row, _reason in left] + no_sheet)
        for reason in dict.fromkeys(reason for _row, reason in left):
            self._partly = True
            await settle(reason, [row for row, why in left if why == reason])
        if left:
            await told(" ".join(dict.fromkeys(reason for _row, reason in left)), [row for row, _reason in left])
        saved = [row for row in tried if not any(row is unwritten for unwritten, _reason in left)]
        if any(row.get("failed") for row in saved):
            await settle(None, saved)
        return (count - len(left) if updates or cue else 0) + removed + applied

    def _sheet_before_split(self, album, album_key: str, rows, recorded: list[int]) -> tuple[str | None, str | None]:
        """The CUE sheet a file to split lacks (OneFileSteps.sheet_needed: "write", or "replace" for a broken sheet or
        another file's), written, indexed and published as its own step before any cut: (what it needed, the readable
        reason it was not written), (None, None) when the file has its sheet's songs."""
        from music_app.services.musicbrainz_one_file import CUE_STEP
        from music_app.services.musicbrainz_one_file_steps import OneFileSteps

        repository = _repository(self._config)
        plan = repository.one_file_plan(library_id=int(album["library_id"]), album_key=album_key,
                                        part=int(rows[0].get("track_number") or 0))
        if plan is None:
            return None, "The album's file is no longer in the library."
        steps = OneFileSteps(self._config)
        needed = steps.sheet_needed(plan)
        if needed is None:
            return None, None
        reason = steps.outdated(plan, CUE_STEP) or steps.write_cue(plan, replace=needed == "replace",
                                                                    recorded=recorded)
        self._outdated_approval(repository, album_key, rows, reason)
        return needed, reason

    def _outdated_approval(self, repository, album_key: str, rows, reason) -> None:
        """The file differs from the one the dialog showed, before the step or during it: its approval goes, and the
        row waits again."""
        from music_app.services.musicbrainz_one_file_steps import ApprovalOutdated

        if isinstance(reason, ApprovalOutdated):
            repository.decide(decision=None, from_states=("approved",), actor_account_id=None,
                              observed_at=datetime.now(timezone.utc),
                              rows=[{"album_key": album_key, **{key: row[key] for key in (
                                  "field", "disc_number", "track_number", "current_value", "proposed_value")}}
                                    for row in rows])

    def _convert_files(self, album, album_key: str, made: dict[str, object], finished) -> str | None:
        """Convert the album's rare lossless files; the readable reason they were not, or None with ``made`` holding
        the new files, their folder and their format for its Log History entry."""
        from music_app.services.musicbrainz_file_conversion import format_name, new_file_name
        from music_app.services.musicbrainz_one_file import file_name
        from music_app.services.musicbrainz_one_file_steps import OneFileSteps

        plan = _repository(self._config).conversion_plan(library_id=int(album["library_id"]), album_key=album_key)
        if plan is None:
            return "The album is no longer in the library."
        chosen = "mp3" if plan.get("format") == "mp3" else "flac"
        reason = OneFileSteps(self._config).convert_files({**plan, "queue_row": {**finished, "made": chosen}})
        if reason is None:
            sources = [str(file["path"]) for file in plan["files"] if format_name(file_name(str(file["path"])))]
            made.update(format=chosen, folder=ntpath.basename(ntpath.dirname(sources[0])),
                        files=[new_file_name(file_name(source), chosen) for source in sources])
        return reason

    def _write_one_file(self, album, album_key: str, rows, recorded: list[int] | None = None,
                        finished=None) -> str | None:
        from music_app.services.musicbrainz_one_file import CUE_STEP, SPLIT_STEP
        from music_app.services.musicbrainz_one_file_steps import OneFileSteps

        repository = _repository(self._config)
        plan = repository.one_file_plan(library_id=int(album["library_id"]), album_key=album_key,
                                        part=int(rows[0].get("track_number") or 0))
        if plan is None:
            return "The album's file is no longer in the library."
        steps = OneFileSteps(self._config)
        splitting = any(row["kind"] == SPLIT_KIND for row in rows)
        reason = (steps.outdated(plan, SPLIT_STEP if splitting else CUE_STEP)
                  or (steps.split({**plan, "queue_row": finished}) if splitting
                      else steps.write_cue(plan, replace=any(row["field"] == CUE_REPLACE_FIELD for row in rows),
                                           recorded=recorded)))
        self._outdated_approval(repository, album_key, rows, reason)
        return reason

    async def _write_bonus_disc(self, album, album_key: str, row, actor_account_id: int) -> bool:
        """Apply one approved bonus-disc item: the main album's disc tags, then the bonus album's tags with the moves
        into disc folders recorded on its save, then the emptied bonus folder removed. False when it was refused or
        failed; True when done or when the pair no longer holds (the album's refresh drops the row)."""
        from pathlib import Path

        from music_app.services.album_folder_combine import remove_if_empty
        from music_app.services.musicbrainz_bonus_disc_apply import bonus_disc_writes

        repository, bonus_key = _repository(self._config), str(row["current_value"])
        item = await run_in_threadpool(repository.bonus_disc_item, album_key=album_key, bonus_key=bonus_key,
                                       value=str(row["proposed_value"]))
        if item is None:
            return True
        try:
            writes = await run_in_threadpool(bonus_disc_writes, item, exists=os.path.lexists,
                                             folder_names=_file_names)
        except AlbumNotWritable as error:
            _LOGGER.warning("A MusicBrainz bonus disc was not added to its album: %s", error)
            return False
        held = {str(track["path"]): track["tags"] for side in ("main", "bonus") for track in item[side]["tracks"]
                if track.get("tags")}
        if not await self._write_tags(album, album_key, writes["main_updates"], [], actor_account_id,
                                      approved_over=held):
            return False
        moved_steps: list[int] = []
        if not await self._write_tags(album, bonus_key, writes["bonus_updates"], writes["moves"], actor_account_id,
                                      kind="move", recorded=moved_steps, approved_over=held):
            return False
        moves_ref = ref("steps", moved_steps)
        await run_in_threadpool(record, self._config, "file_move", library_id=int(album["library_id"]),
                                account_id=actor_account_id, album=album,
                                files=[target for _source, target in writes["moves"]], count=len(writes["moves"]),
                                message=move_text(writes["moves"]), undo_ref=moves_ref)
        run = self._write_run
        stored = {"linked": run.params(int(album["library_id"]), [
            run.write(moves_ref, changes=1, album_key=album_key)])} if run is not None and moves_ref else {}
        await run_in_threadpool(record_write_rows, self._config, library_id=int(album["library_id"]),
                                undo_ref=moves_ref, rows=[row], album_key=album_key, **stored)
        for folder in writes["bonus_folders"]:
            await run_in_threadpool(remove_if_empty, Path(folder), Path(folder).parent)
        await run_in_threadpool(repository.refresh, album_ids=[int(item["bonus_album_id"])])
        return True

    async def _write_tags(self, album, album_key: str, updates, renames, actor_account_id: int, *,
                          kind: str = "rename", track_ids: Mapping[str, int] | None = None,
                          recorded: list[int] | None = None, all_or_nothing: bool = False,
                          refused: list[str] | None = None,
                          approved_over: Mapping[str, Mapping[str, object]] | None = None,
                          unsaved: dict[str, str] | None = None, quiet: bool = False) -> bool:
        """Save the album's tag updates as one Edit Tags save (``all_or_nothing``: one file that fails leaves every
        file as it was; ``approved_over``: the tags each file held when its changes were approved, so none changed
        since is written over), then make its renames (or a bonus disc's moves, ``kind`` "move"); False when either failed.
        The renames' step is added to ``recorded``, each move with its file's track (``track_ids`` by new path) so an
        Undo finds the file again after a later move. That files left the album, or that another file lies where a song
        was, is told in ``refused``, in the save's own words. A save that left some files as they were has failed too,
        unless the caller takes them (``unsaved``: each one's path with why); their names stay as well. A file that could not be written has its own Log
        History entry, with why, but not in a repeat (``quiet``)."""
        from music_app.routes.api_wave_a_asgi_routes import run_edit_tags_payload
        from music_app.services.log_history import HistoryScope

        payload = {"confirmed": True, "updates": updates,
                   "album": {"key": album_key, "tracks": [{"path": path} for path in updates]}}
        # A written track order renames its files once the tags are saved; recorded first, tied to that save.
        steps, step = _file_steps(self._config), None
        if renames:
            from music_app.services.musicbrainz_file_steps import plan_moves

            moves = await run_in_threadpool(plan_moves, renames)
            for move in moves:
                if track_ids and track_ids.get(str(move["target"])) is not None:
                    move["track_id"] = int(track_ids[str(move["target"])])
            payload["client_request_id"] = str(uuid4())
            step = await run_in_threadpool(steps.record, library_id=int(album["library_id"]), album_key=album_key,
                                           kind=kind, moves=moves, request_id=payload["client_request_id"])
        request = Request({"type": "http", "app": self._app, "method": "POST", "path": "/utilities/edit-tags",
                           "headers": [], "query_string": b""})
        result = await run_edit_tags_payload(request, payload, history_scope=HistoryScope(
            library_id=int(album["library_id"]), account_id=actor_account_id, origin_kind="background",
            quiet_failures=quiet), all_or_nothing=all_or_nothing, approved_over=approved_over)
        response = result[0] if isinstance(result, tuple) else result
        saved = isinstance(response, Mapping) and response.get("ok")
        if not saved or not await self._save_completed(response):
            _LOGGER.warning("MusicBrainz corrections for one album were not written: %s",
                            response.get("error") if isinstance(response, Mapping) else "no answer")
            if step is not None and not saved:
                # Refused outright: nothing was written. A save still going is left to recovery.
                await run_in_threadpool(steps.finish, step, "cancelled")
            if refused is not None and isinstance(response, Mapping) \
                    and (response.get("error_code") == "tag_edit_files_moved"
                         or response.get("code") in ("file_replaced", "tags_changed")):
                refused.append(str(response["error"]))
            return False
        if partly := _unsaved_files(response, updates):
            _LOGGER.warning("MusicBrainz corrections for one album were not written into %d of its %d files.",
                            len(partly), len(updates))
            if step is not None:
                await run_in_threadpool(steps.finish, step, "cancelled")
                step, moves = None, [move for move in moves if str(move["source"]) not in partly]
            if unsaved is None:
                return False
            unsaved.update(partly)
            if renames and moves:
                step = await run_in_threadpool(steps.record, library_id=int(album["library_id"]), album_key=album_key,
                                               kind=kind, moves=moves, request_id=payload["client_request_id"])
        if step is not None:
            reason = await run_in_threadpool(steps.rename, step, moves)
            if reason:
                _LOGGER.warning("MusicBrainz corrections for one album were written, but not its file names: %s",
                                reason)
                return False
            if recorded is not None:
                recorded.append(step)
        return True

    async def put_back_tags(self, album, album_key: str, updates, actor_account_id: int | None, *,
                            all_or_nothing: bool = False) -> bool:
        """Undo from Log History: the old values saved as one Edit Tags save of the album's files."""
        return await self._write_tags(album, album_key, updates, [], actor_account_id, all_or_nothing=all_or_nothing)

    async def _save_completed(self, response: Mapping[str, object]) -> bool:
        from music_app.services.save_tasks import save_task_result

        task_id = str(response.get("save_task_id") or "").strip()
        if not task_id:
            return True  # Saved in the request itself.
        waited = 0.0
        while waited < _SAVE_TIMEOUT_SECONDS:
            status = (await run_in_threadpool(save_task_result, task_id)).get("status")
            if status in ("completed", "failed"):
                return status == "completed"
            await asyncio.sleep(_SAVE_POLL_SECONDS)
            waited += _SAVE_POLL_SECONDS
        return False

    def _scan_in_progress(self) -> bool:
        return bool(self._app.state.library_state.get("scan_in_progress"))

    async def _run_writer(self) -> None:
        """The writer's one task: a requested run at once, the hourly check every poll."""
        while True:
            try:
                await asyncio.wait_for(self._wake.wait(), self._poll_seconds)
            except asyncio.TimeoutError:
                pass
            self._wake.clear()
            try:
                await self._drop_old_runs_if_due()
                await self._resume_runs()
                if self._requested is None:
                    await self.auto_submit_if_due()
                started = self._requested is not None
                await self.write_requested()
                if not started:  # After a write, the next minute's pass.
                    await self._retry_writes_if_due()
            except asyncio.CancelledError:
                raise
            except Exception as error:
                await log_caught_off_event_loop(_LOGGER.exception, "MusicBrainz corrections could not be written.", error=error)

    async def auto_submit_if_due(self) -> dict[str, object] | None:
        """Every hour while Auto submit is on, write every row as whoever switched it on, while that account
        still owns the library."""
        repository = _repository(self._config)
        settings = await run_in_threadpool(repository.auto_submit)
        now = self._now()
        if not settings.get("auto_submit_bulks"):
            self._next_auto_run = None
            return None
        if self._next_auto_run is None:
            self._next_auto_run = next_auto_submit_at(settings, now)
            return None
        if now < self._next_auto_run:
            return None
        self._next_auto_run = next_auto_submit_at(settings, now)
        if not file_writes_enabled(self._config):
            _LOGGER.info("The hourly MusicBrainz corrections run did nothing: %s", WRITES_OFF)
            return None
        if not settings.get("changed_by_owner"):
            _LOGGER.info("The hourly MusicBrainz corrections run did nothing: whoever switched it on no longer "
                         "owns the library.")
            return None
        total = await run_in_threadpool(repository.rows_to_write)
        if not total:
            return None
        return self.start_run(actor_account_id=int(settings["changed_by_account_id"]), total_rows=total,
                              origin="auto_submit")


def _tried_again(rows) -> list[Mapping[str, object]]:
    """Of an album's ``rows``, those a failed write is tried again for by itself: tags, with the file names that follow
    them, and CUE sheets. No file is moved, split, converted or taken out without its write being started."""
    return [row for row in rows if (row["field"] in TAG_FIELDS and row.get("kind") != "broken_file")
            or row.get("kind") == CUE_KIND]


def _unsaved_files(response: Mapping[str, object], updates) -> dict[str, str]:
    """The files an Edit Tags save that went through left as they were, each path with why: ones it could not write,
    and ones that had left the album."""
    unsaved = {str(track["path"]): f"{track['file_name']}: {track['reason']}."
               for track in response.get("unsaved_tracks") or ()}
    gone = set(response.get("moved_files") or ())
    return {**unsaved, **{path: f"{ntpath.basename(path)} is no longer in this album."
                          for path in updates if ntpath.basename(path) in gone}}


def _file_names(folder: str) -> list[str]:
    """The files directly in one of an album's own folders (not its subfolders)."""
    try:
        with os.scandir(folder) as entries:
            return [entry.name for entry in entries if entry.is_file()]
    except OSError:
        return []


def corrections_writer(app) -> MusicBrainzCorrectionsWriter | None:
    return getattr(app.state, "musicbrainz_corrections_writer", None)
