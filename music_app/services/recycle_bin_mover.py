"""This server's own Recycle Bin pass, where it runs in the desktop session a person is using: then it needs no helper.

It is the helper's loop (recycle_bin_pass) with the same checks (recycle_bin.take), asking the database instead of the
two routes, on one thread of its own. A server in the background (started with the system) makes no pass: its files
wait for the helper.
"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Mapping

from music_app.services import old_files_waiting, recycle_bin, recycle_bin_pass, replaced_files_postgres
from music_app.services.musicbrainz_enrichment_postgres import _active_library_cte

_LOGGER = logging.getLogger(__name__)
_LIBRARY_SQL = _active_library_cte() + " select library_id from active_library"
_HELD_SECONDS = 25.0
_STOP_SECONDS = 5.0


def _lease(config):
    from music_app.services.postgres_connections import leased_connection

    return leased_connection(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or ""))


class RecycleBinMover:
    def __init__(self, config: Mapping[str, object], may_write: Callable[[Mapping[str, object]], bool], *,
                 windows=None, lease=_lease) -> None:
        self._config, self._may_write, self._lease = config, may_write, lease
        self._windows = windows
        self._stop, self._wake = threading.Event(), threading.Event()
        self._thread: threading.Thread | None = None
        # Nothing is open, as far as the last whole pass saw: no more reads until a file is announced.
        self._idle = False

    def start(self) -> None:
        if replaced_files_postgres.cannot_be_handed(self._config) is not None or not self._may_write(self._config):
            return
        self._windows = self._windows or recycle_bin.WindowsBin()
        if not self._windows.signed_in():
            return
        self._thread = threading.Thread(target=self._run, name="albumhaven-recycle-bin", daemon=True)
        old_files_waiting.use_own_pass(self)
        self._thread.start()

    def stop(self) -> None:
        """A move in progress is finished by Windows; its file is found in the bin at the next start."""
        thread, self._thread = self._thread, None
        if thread is None:
            return
        old_files_waiting.use_own_pass(None)
        self._stop.set()
        self._wake.set()
        thread.join(timeout=_STOP_SECONDS)

    def wake(self) -> None:
        self._wake.set()

    def moves_files(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and self._windows.signed_in()

    def _run(self) -> None:
        recycle_bin_pass.keep_running(
            lambda: self, lambda file: recycle_bin.take(file, self._windows), self._stop,
            say=lambda why: _LOGGER.warning("Old files could not be moved to the Recycle Bin: %s.", why))

    # What the pass asks (recycle_bin_pass).
    def files(self, after: int, *, again: bool, wait: bool) -> dict[str, object]:
        if not wait:
            return self._look(after, again)
        deadline = None if self._idle else time.monotonic() + _HELD_SECONDS
        while True:
            woken = self._wake.wait(None if deadline is None else max(0.0, deadline - time.monotonic()))
            if self._stop.is_set():
                return {"files": [], "next_after": None}
            page = self._look(after, again)
            if page["files"] or page["next_after"] is not None or not woken:
                return page
            if deadline is None and not self._idle:  # One is open but cannot be taken now (it is being played).
                deadline = time.monotonic() + _HELD_SECONDS

    def _look(self, after: int, again: bool) -> dict[str, object]:
        if after == 0:
            self._wake.clear()  # Before the look: a file announced from now on wakes the next one.
        if not self._windows.signed_in():
            raise recycle_bin.NotHere("not the desktop session a person is using")
        with self._lease(self._config) as connection:
            library = connection.execute(_LIBRARY_SQL).fetchone()
            page = {"files": [], "next_after": None, "open": False} if library is None else \
                replaced_files_postgres.page(connection, self._config, int(dict(library)["library_id"]),
                                             may_write=self._may_write(self._config), after=after, again=again)
        if page["open"]:
            self._idle = False
        elif again and after == 0:
            self._idle = True
        return page

    def report(self, file: Mapping[str, object], state: str, reason: str | None) -> bool:
        with self._lease(self._config) as connection:
            library = connection.execute(_LIBRARY_SQL).fetchone()
            try:
                replaced_files_postgres.report(connection, int(dict(library)["library_id"]), int(file["step_id"]),
                                               str(file["path"]), state, reason)
            except replaced_files_postgres.ReportRefused:
                return False
        return True
