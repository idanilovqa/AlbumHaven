"""The library watcher in the worker process (background-worker design, slice 5).

In worker mode the worker's "watch" lane hosts the same `LibraryWatchHost` web hosts in process: the filesystem
watcher, its targeted reconciliation, the supervisor's catch-up and the folder check. Web keeps a host without the
filesystem watcher or supervisor for the reconciles a user waits on (Album Details Re-scan, root changes,
media-write reconciles); both take the same media-write reservations, so they never write one album at once.

* One watcher per library: the service holds a session advisory lock on the library's database for as long as it
  watches. A second worker with the watch role waits for the lock and takes over when the first one stops or dies.
* What a publication changes in web's memory (the live revision, payload caches, the cover refresh, MusicBrainz
  scheduling) is announced to web (`WATCH_COMMIT_ANNOUNCEMENT`), as the scan job announces its fields.
* A scan runs in the worker's scan lane, so "is a scan running" is the scan job's row, not web's library state.
"""

from __future__ import annotations

import logging
import threading
from types import SimpleNamespace
from typing import Any, Mapping

_LOGGER = logging.getLogger("music_app")

WATCH_COMMIT_ANNOUNCEMENT = "watch_commit"
WATCH_COVER_PATHS_ANNOUNCEMENT = "watch_cover_paths"
# The session advisory lock (one bigint key) that makes a worker the library's only watcher.
WATCHER_LOCK_KEY = 0x416C62756D576174  # "AlbumWat"
LOCK_RETRY_SECONDS = 15.0


def commit_announcement_fields(result: Any) -> dict[str, object]:
    return {
        "revision": int(getattr(result, "revision", 0) or 0),
        "affected_album_keys": [str(key) for key in getattr(result, "affected_album_keys", ()) or ()],
        "active_track_paths": [str(path) for path in getattr(result, "active_track_paths", ()) or ()],
        "new_track_paths": [str(path) for path in getattr(result, "new_track_paths", ()) or ()],
        "paths_complete": bool(getattr(result, "paths_complete", False)),
        "health": str(getattr(result, "health", "healthy") or "healthy"),
    }


def web_watch_announcements(after_commit, invalidate_cover_paths) -> dict[str, Any]:
    """Web's handlers (worker mode): a worker publication runs web's own after-commit, and the paths of a watcher
    request reach web's cover inventory, as when web hosted the watcher."""
    from music_app.services.targeted_library_reconciliation import TargetedReconciliationResult

    def watch_commit(message: Mapping[str, object]) -> None:
        after_commit(TargetedReconciliationResult(
            revision=int(message.get("revision") or 0),
            affected_album_keys=tuple(map(str, message.get("affected_album_keys") or ())),
            health=str(message.get("health") or "healthy"),
            active_track_paths=tuple(map(str, message.get("active_track_paths") or ())),
            new_track_paths=tuple(map(str, message.get("new_track_paths") or ())),
            paths_complete=bool(message.get("paths_complete")),
        ))

    def watch_cover_paths(message: Mapping[str, object]) -> None:
        invalidate_cover_paths(list(message.get("paths") or ()), **dict(message.get("context") or {}))

    return {WATCH_COMMIT_ANNOUNCEMENT: watch_commit, WATCH_COVER_PATHS_ANNOUNCEMENT: watch_cover_paths}


class WorkerLibraryWatch:
    """The worker's hosted "library-watch" service: `start()` returns at once; a thread of its own takes the
    watcher lock (waiting while another worker holds it) and then runs the host until `stop()`."""

    def __init__(self, config: Mapping[str, object], *, logger: Any = None, lock_key: int = WATCHER_LOCK_KEY,
                 retry_seconds: float = LOCK_RETRY_SECONDS):
        self.config = dict(config)
        self.lock_key = int(lock_key)
        self.retry_seconds = float(retry_seconds)
        self.logger = logger or _LOGGER
        self.host = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="albumhaven-library-watch", daemon=True)
        self.watching = threading.Event()

    def _database_url(self) -> str:
        return str(self.config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()

    def start(self) -> "WorkerLibraryWatch":
        self._thread.start()
        return self

    def stop(self, timeout_seconds: float = 10.0) -> None:
        self._stop.set()
        self._thread.join(timeout_seconds)

    # -- the watcher lock ---------------------------------------------------------------------------------
    def _run(self) -> None:
        from music_app.services.postgres_connections import session_connection

        while not self._stop.is_set():
            try:
                with session_connection(self._database_url()) as connection:
                    connection.autocommit = True
                    while not self._stop.is_set():
                        held = connection.execute("select pg_try_advisory_lock(%s) as held",
                                                  (self.lock_key,)).fetchone()
                        if held and (held["held"] if isinstance(held, Mapping) else held[0]):
                            break
                        self._stop.wait(self.retry_seconds)
                    if self._stop.is_set():
                        return
                    self._watch(connection)
                    return
            except Exception:
                self.logger.warning("The library watcher lost its lock connection; retrying.", exc_info=True)
                self._stop_host()
                self._stop.wait(self.retry_seconds)

    def _watch(self, lock_connection) -> None:
        """Runs the host while the lock's connection lives (a lost connection releases the lock: the host stops
        so that another worker may watch)."""
        self.host = self._build_host()
        try:
            self.host.start(supervise=True)
            self.watching.set()
            self.logger.info("Library watcher started in the worker.")
            while not self._stop.wait(self.retry_seconds):
                lock_connection.execute("select 1")  # raises when the connection, and so the lock, is gone
        finally:
            self._stop_host()

    def _stop_host(self) -> None:
        self.watching.clear()
        host, self.host = self.host, None
        if host is None:
            return
        for stop in (host.stop_supervisor, host.stop_folder_check, host.stop_watcher):
            try:
                stop()
            except Exception:
                self.logger.warning("Stopping the library watcher failed.", exc_info=True)

    # -- the host -----------------------------------------------------------------------------------------
    def _build_host(self):
        from music_app.services.library_watch_health import LibraryWatchHealthService, PostgresLibraryWatchHealthStore
        from music_app.services.library_watch_host import LibraryWatchHost

        runtime = SimpleNamespace(
            config=self.config,
            logger=self.logger,
            library_state={},
            library_watch_health_service=LibraryWatchHealthService(PostgresLibraryWatchHealthStore(self.config)),
        )
        host = LibraryWatchHost(
            runtime,
            after_commit=self._announce_commit,
            invalidate_cover_paths=self._announce_cover_paths,
            scan_in_progress=self._scan_in_progress,
            warmup_complete=lambda: True,
            skip_published_writes=True,
        )
        host.build()
        return host

    def _announce(self, kind: str, **fields: object) -> None:
        from music_app.worker import announce_to_web, connection_factory

        with connection_factory(self.config)() as connection:
            announce_to_web(connection, kind, **fields)
            connection.commit()

    def _announce_commit(self, result) -> None:
        self._announce(WATCH_COMMIT_ANNOUNCEMENT, **commit_announcement_fields(result))

    def _announce_cover_paths(self, paths, **context) -> None:
        def plain(value):
            return [str(item) for item in value] if isinstance(value, (list, tuple, set, frozenset)) else value

        self._announce(WATCH_COVER_PATHS_ANNOUNCEMENT, paths=plain(paths),
                       context={str(name): plain(value) for name, value in context.items()})

    def _scan_in_progress(self) -> bool:
        """One indexed read (`background_jobs_live_kind_idx`): a scan job runs in some worker's scan lane."""
        from music_app.services.library_scan_job import SCAN_JOB_KIND
        from music_app.worker import connection_factory

        with connection_factory(self.config)() as connection:
            row = connection.execute(
                "select exists (select 1 from ops.background_jobs where kind = %s and state = 'running') as running",
                (SCAN_JOB_KIND,),
            ).fetchone()
        return bool(row and (row["running"] if isinstance(row, Mapping) else row[0]))


def build_worker_library_watch(runner) -> WorkerLibraryWatch | None:
    """The hosted service's factory: none without a database, or in a browse-only install."""
    config = runner.config
    if not str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip():
        return None
    if config.get("SHARED_LIBRARY_BROWSE_ONLY"):
        return None
    return WorkerLibraryWatch(config, logger=runner.logger)
