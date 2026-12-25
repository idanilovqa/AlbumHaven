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

# The watcher's recovery after a full rescan (worker mode): queued by the scan, run by the worker that watches.
WATCH_RECOVER_JOB_KIND = "library.watch.recover"
WATCH_COMMIT_ANNOUNCEMENT = "watch_commit"
WATCH_COVER_PATHS_ANNOUNCEMENT = "watch_cover_paths"
WATCH_FOLDER_CHECK_ANNOUNCEMENT = "watch_folder_check"
FOLDER_CHECK_FIELDS = ("folder_check_in_progress", "folder_check_phase", "folder_check_processed",
                       "folder_check_total")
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


class _FolderCheckProgress(dict):
    """The worker watcher's `library_state`: the folder check's one update per batch is announced to web, whose
    Library status reads it as when web ran the check."""

    def __init__(self, announce):
        super().__init__()
        self._announce = announce

    def update(self, fields=(), **more) -> None:
        super().update(fields, **more)
        changed = {name: self[name] for name in FOLDER_CHECK_FIELDS if name in self}
        if changed:
            try:
                self._announce(WATCH_FOLDER_CHECK_ANNOUNCEMENT, fields=changed)
            except Exception:
                _LOGGER.warning("The folder check's progress could not be announced to web.", exc_info=True)


def web_watch_announcements(after_commit, invalidate_cover_paths, library_state=None) -> dict[str, Any]:
    """Web's handlers (worker mode): a worker publication runs web's own after-commit, the paths of a watcher
    request reach web's cover inventory, and the folder check's progress reaches web's library state, as when
    web hosted the watcher."""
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

    def watch_folder_check(message: Mapping[str, object]) -> None:
        fields = message.get("fields") or {}
        if library_state is not None and isinstance(fields, Mapping):
            library_state.update({name: fields[name] for name in FOLDER_CHECK_FIELDS if name in fields})

    return {WATCH_COMMIT_ANNOUNCEMENT: watch_commit, WATCH_COVER_PATHS_ANNOUNCEMENT: watch_cover_paths,
            WATCH_FOLDER_CHECK_ANNOUNCEMENT: watch_folder_check}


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
        self._host_lock = threading.Lock()  # the host is not stopped in the middle of a recovery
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
        so that another worker may watch). Each round also reads the configured roots (one settings row): a
        root saved in Settings, which web reconciles itself, reaches this watcher within a round."""
        global _WATCHING
        self.host = self._build_host()
        try:
            self.host.start(supervise=True)
            self.watching.set()
            _WATCHING = self
            self.logger.info("Library watcher started in the worker.")
            roots = self._configured_roots()
            while not self._stop.wait(self.retry_seconds):
                lock_connection.execute("select 1")  # raises when the connection, and so the lock, is gone
                current = self._configured_roots()
                if current != roots:
                    self.host.replace_roots(current)
                    roots = current
        finally:
            self._stop_host()

    def _configured_roots(self) -> list[dict[str, object]]:
        from music_app.services.library_roots import get_library_roots

        return [dict(root) for root in get_library_roots(self.config)]

    def health(self) -> dict[str, object]:
        """This worker's watcher state, shown on its `ops.worker_instances` row (`BackgroundRunner.lane_states`)."""
        host = self.host
        supervisor = getattr(host, "supervisor", None) if self.watching.is_set() else None
        return {
            "watching": self.watching.is_set(),
            "watcher_status": supervisor.status if supervisor is not None else None,
            "requires_restart": bool(supervisor is not None and supervisor.requires_server_restart),
        }

    def _stop_host(self) -> None:
        global _WATCHING
        if _WATCHING is self:
            _WATCHING = None
        self.watching.clear()
        with self._host_lock:
            host, self.host = self.host, None
        if host is None:
            return
        for stop in (host.stop_supervisor, host.stop_folder_check, host.stop_watcher):
            try:
                stop()
            except Exception:
                self.logger.warning("Stopping the library watcher failed.", exc_info=True)

    def recover_after_scan(self, *, scan_mode: object, scan_started_at: object, observed_root_ids) -> bool:
        """Re-arms the watcher after a full rescan, then clears the problems that scan resolved; False when this
        watcher has stopped. A re-arm that fails, or leaves the watcher not running, raises and clears nothing.
        Only problems detected before the scan started are cleared, so a late recovery leaves newer ones."""
        with self._host_lock:
            host = self.host
            if host is None:
                return False
            roots = tuple(self._configured_roots())
            service = host.runtime.library_watch_service
            host.targeted_reconciler.replace_roots(roots)
            service.replace_roots(roots)
            if not service.is_alive:
                raise RuntimeError("The library watcher is not running after its recovery.")
            host.runtime.library_watch_health_service.clear_after_scan(
                scan_mode=scan_mode, scan_started_at=scan_started_at, observed_root_ids=set(observed_root_ids or ()),
            )
            return True

    # -- the host -----------------------------------------------------------------------------------------
    def _build_host(self):
        from music_app.services.library_watch_health import LibraryWatchHealthService, PostgresLibraryWatchHealthStore
        from music_app.services.library_watch_host import LibraryWatchHost

        runtime = SimpleNamespace(
            config=self.config,
            logger=self.logger,
            library_state=_FolderCheckProgress(self._announce),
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


# This process's watcher while it holds the watcher lock and watches.
_WATCHING: WorkerLibraryWatch | None = None


def watching_here() -> bool:
    return _WATCHING is not None


def watcher_configured(config: Mapping[str, object]) -> bool:
    """Whether a worker with the watch lane hosts a watcher for this configuration: not without a database,
    and not in a browse-only install. It says what is meant to run, not whether a worker runs it right now."""
    return bool(str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()) and not config.get(
        "SHARED_LIBRARY_BROWSE_ONLY")


def recover_after_scan(config: Mapping[str, object], *, scan_mode: object, scan_started_at: object,
                       observed_root_ids) -> None:
    """The scan's end in worker mode. Where a watcher is configured: one row for the worker that watches (one
    statement; two scans ending close together leave one waiting row, with the later scan's fields), and the
    problems stay until that worker has re-armed. Where none is configured there is nothing to re-arm and no
    worker would ever claim the row: the problems the scan resolved are cleared here, as in process."""
    if not watcher_configured(config):
        from music_app.services.library_watch_health import LibraryWatchHealthService, PostgresLibraryWatchHealthStore

        LibraryWatchHealthService(PostgresLibraryWatchHealthStore(config)).clear_after_scan(
            scan_mode=scan_mode, scan_started_at=scan_started_at, observed_root_ids=set(observed_root_ids or ()))
        return
    from music_app.worker import enqueue

    enqueue(config, WATCH_RECOVER_JOB_KIND, dedupe_key="recover", payload={
        "scan_mode": str(scan_mode or ""), "scan_started_at": float(scan_started_at or 0),
        "observed_root_ids": sorted(map(str, observed_root_ids or ())),
    })


def run_recover_job(context: Any) -> None:
    """The recovery job: this process's watcher re-arms itself (`WorkerLibraryWatch.recover_after_scan`), so the
    page turns healthy only after the watcher runs again. A failed recovery fails the job, which is retried,
    and the stored problems stay. A process that does not watch (any more), or is stopping, hands the job back
    without spending an attempt."""
    from music_app.worker.runner import JobStopped

    watch = _WATCHING
    payload = context.job.payload
    if watch is None or context.stop_requested() or not watch.recover_after_scan(
            scan_mode=payload.get("scan_mode"), scan_started_at=payload.get("scan_started_at"),
            observed_root_ids=payload.get("observed_root_ids")):
        raise JobStopped()


def build_worker_library_watch(runner) -> WorkerLibraryWatch | None:
    """The hosted service's factory: none where no watcher is meant to run."""
    config = runner.config
    return WorkerLibraryWatch(config, logger=runner.logger) if watcher_configured(config) else None
