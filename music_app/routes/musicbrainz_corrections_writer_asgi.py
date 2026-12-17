"""Edits Queue "Write to files" and the hourly "Auto submit bulks": the MusicBrainz corrections writer.

A run writes the rows applied automatically and the rows approved (or just the picked ones) into the music
files, one album at a time, through the same Edit Tags pipeline a user's edit runs (reservation, intent, save
task, History under the run's actor, undo). It waits while a scan runs. An album whose save fails is skipped
by later runs until its rows change. Once an album's save completes its stored corrections are compared again,
so its written rows leave the queue.

Nothing is written unless the operator turned on ALBUM_HAVEN_MB_FILE_WRITES_ENABLED: the routes refuse, the
hourly run logs why and does nothing. Only the library's writer process (not a browse-only one) writes.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from datetime import datetime, timezone

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request

from music_app.routes.library_data_corrections_asgi import library_writes_tags
from music_app.services.musicbrainz_corrections import next_auto_submit_at
from music_app.services.musicbrainz_corrections_write import AlbumNotWritable, album_updates, row_identity

_LOGGER = logging.getLogger(__name__)
_POLL_SECONDS = 60.0
_SCAN_WAIT_SECONDS = 5.0
_SAVE_POLL_SECONDS = 0.25
_SAVE_TIMEOUT_SECONDS = 600.0
_PAGE = 50
WRITES_OFF = "Writing to files is turned off on this server."


def file_writes_enabled(config: Mapping[str, object]) -> bool:
    return config.get("ALBUM_HAVEN_MB_FILE_WRITES_ENABLED") is True and config.get("SHARED_LIBRARY_BROWSE_ONLY") is not True


def _repository(config):
    from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository

    return MusicBrainzCorrectionsPostgresRepository(config)


class MusicBrainzCorrectionsWriter:
    def __init__(self, app, *, poll_seconds: float = _POLL_SECONDS, now=lambda: datetime.now(timezone.utc)) -> None:
        self._app = app
        self._poll_seconds = poll_seconds
        self._now = now
        self._failed: dict[str, tuple] = {}
        self._run: dict[str, object] | None = None
        self._requested: tuple | None = None  # (run, actor, picked rows) waiting for the writer's own task.
        self._wake = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._next_auto_run: datetime | None = None

    @property
    def _config(self):
        return self._app.state.config

    def start(self) -> None:
        self._task = asyncio.create_task(self._run_writer(), name="albumhaven-musicbrainz-corrections-writer")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    def progress(self) -> dict[str, object] | None:
        """The latest run as its button and notification card show it, until dismissed."""
        run = self._run
        if run is None or run.get("dismissed"):
            return None
        return {key: run[key] for key in ("id", "rows", "written", "albums", "failed", "running", "started_at",
                                          "finished_at", "origin")}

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
                     "failed": 0, "running": True, "started_at": started.isoformat(), "finished_at": None,
                     "origin": origin, "dismissed": False}
        self._requested = (self._run, actor_account_id, rows)
        self._wake.set()
        return self.progress()

    async def write_requested(self) -> None:
        """Write the run asked for, if any (the writer's own task)."""
        requested, self._requested = self._requested, None
        if requested is not None:
            await self._write(*requested)

    async def _write(self, run, actor_account_id: int, picked: list[Mapping[str, object]] | None) -> None:
        try:
            async for album_key, album_picked in self._albums(picked):
                while self._scan_in_progress():
                    await asyncio.sleep(_SCAN_WAIT_SECONDS)  # Resume after the scan publishes.
                if not file_writes_enabled(self._config):
                    _LOGGER.warning("MusicBrainz corrections stopped writing: %s", WRITES_OFF)
                    break
                written = await self._write_album(album_key, album_picked, actor_account_id)
                if written is None:
                    run["failed"] += 1
                else:
                    run["written"] += written
                    run["albums"] += 1
        except asyncio.CancelledError:
            raise
        except Exception:
            _LOGGER.exception("MusicBrainz corrections could not be written.")
        finally:
            run["running"] = False
            run["finished_at"] = self._now().isoformat()

    async def _albums(self, picked):
        """Each album to write once, with its picked rows (None: all of them)."""
        if picked is not None:
            by_album: dict[str, list[Mapping[str, object]]] = {}
            for row in picked:
                by_album.setdefault(str(row["album_key"]), []).append(row)
            for album_key, rows in by_album.items():
                yield album_key, rows
            return
        repository, after = _repository(self._config), None
        while True:
            page = await run_in_threadpool(repository.write_albums, after=after, limit=_PAGE,
                                           automatic=await self._writes_automatic())
            for album in page:
                yield str(album["album_key"]), None
            if len(page) < _PAGE:
                return
            after = (page[-1]["sort_title"], page[-1]["album_key"])

    async def _write_album(self, album_key: str, picked, actor_account_id: int) -> int | None:
        """Write one album's rows; how many were written, or None when it failed or waits for its rows to change."""
        from music_app.routes.api_wave_a_asgi_routes import run_edit_tags_payload
        from music_app.services.log_history import HistoryScope

        repository = _repository(self._config)
        # Picked rows are the user's own choice; otherwise the setting, read again now, says what is written.
        album = await run_in_threadpool(repository.album_write, album_key=album_key,
                                        automatic=picked is not None or await self._writes_automatic())
        attempt = tuple(sorted(row_identity(row) for row in album["rows"]))
        if not album["rows"]:
            return 0  # Written or undone since the run listed it.
        if self._failed.get(album_key) == attempt:
            return None
        try:
            updates, count = album_updates(album, picked)
        except AlbumNotWritable as error:
            _LOGGER.warning("MusicBrainz corrections for one album were not written: %s", error)
            self._failed[album_key] = attempt
            return None
        if not updates:
            return 0
        payload = {"confirmed": True, "updates": updates,
                   "album": {"key": album_key, "tracks": [{"path": path} for path in updates]}}
        request = Request({"type": "http", "app": self._app, "method": "POST", "path": "/utilities/edit-tags",
                           "headers": [], "query_string": b""})
        result = await run_edit_tags_payload(request, payload, history_scope=HistoryScope(
            library_id=int(album["library_id"]), account_id=actor_account_id, origin_kind="background"))
        response = result[0] if isinstance(result, tuple) else result
        if not (isinstance(response, Mapping) and response.get("ok")) or not await self._save_completed(response):
            _LOGGER.warning("MusicBrainz corrections for one album were not written: %s",
                            response.get("error") if isinstance(response, Mapping) else "no answer")
            self._failed[album_key] = attempt
            return None
        self._failed.pop(album_key, None)
        # Its tags now hold the written values: compared again, the written rows leave the queue.
        await run_in_threadpool(repository.refresh, album_ids=[int(album["album_id"])])
        return count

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

    async def _writes_automatic(self) -> bool:
        """The library's Data Corrections setting: "Write in tags" writes the automatic changes too; Display only
        writes the approved ones alone."""
        return await run_in_threadpool(library_writes_tags, self._config)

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
                if self._requested is None:
                    await self.auto_submit_if_due()
                await self.write_requested()
            except asyncio.CancelledError:
                raise
            except Exception:
                _LOGGER.exception("MusicBrainz corrections could not be written.")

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
        _kinds, total = await run_in_threadpool(repository.kinds, section="applied",  # Rows to write.
                                                automatic=await self._writes_automatic())
        if not total:
            return None
        return self.start_run(actor_account_id=int(settings["changed_by_account_id"]), total_rows=total,
                              origin="auto_submit")


def corrections_writer(app) -> MusicBrainzCorrectionsWriter | None:
    return getattr(app.state, "musicbrainz_corrections_writer", None)
