"""The worker process's library state, and the cover runs on it (design slice 4, worker mode).

In process, one `library_state` carries a scan, the cover lookup that scan starts, the watcher's lookup for new
albums and Utilities > Fetch covers, and they hand over to one another through it (a pending batch runs when the
scan ends; a manual batch replaces the scan's lookup). In worker mode the worker keeps that one state, so the
same code runs unchanged; web holds no copy and reaches it through three small jobs on the covers lane:

* `covers.refresh`: Utilities > Fetch covers (a batch asked for during a scan runs when that scan ends).
* `covers.watcher`: the lookup for tracks a committed watcher or Re-scan reconcile added.
* `covers.cancel`: Cancel.

Each job only starts or stops the run, which goes on in this process's cover executor as it does in web. A loop
announces the cover fields web's pages read (`COVER_STATE_ANNOUNCEMENT`) whenever they change.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from typing import Any

COVERS_RUN_IN_WORKER_KEY = "_covers_run_in_worker"
REFRESH_JOB_KIND = "covers.refresh"
WATCHER_JOB_KIND = "covers.watcher"
CANCEL_JOB_KIND = "covers.cancel"
COVER_STATE_ANNOUNCEMENT = "covers_state"
SYNC_SECONDS = 1.0
RECONNECT_SECONDS = 5.0
# One job carries at most this many track paths, so no job row grows with a large folder.
WATCHER_PATHS_PER_JOB = 200

# The cover fields web's pages read, all small.
COVER_STATE_FIELDS = (
    "covers_in_progress", "covers_outcome", "covers_processed", "covers_completed", "covers_total",
    "covers_downloaded", "covers_current_folder", "covers_last_error", "covers_spotify_quota_exceeded",
    "covers_run_mode", "post_scan_cover_refresh_pending", "pending_cover_refresh_after_scan",
)
# Monotonic clocks differ per process: each arrives as the seconds since it was set.
_MONOTONIC_FIELDS = ("covers_started_monotonic", "covers_execution_started_monotonic", "covers_finished_monotonic")
# A counter of this process: web advances its own when it moves.
_COVER_CHANGE_FIELD = "covers_change_revision"
# The library's stored revision, the same number in both processes: web takes the higher one.
_INVENTORY_REVISION_FIELD = "inventory_mutation_revision"

_LOGGER = logging.getLogger("music_app.worker_library")
_LOCK = threading.Lock()
_STATE: dict[str, object] | None = None
_ANNOUNCER: "_CoverStateAnnouncer | None" = None


# -- web side ----------------------------------------------------------------------------------------


class WorkerCoverControl:
    """Web's handle on the worker's cover runs (worker mode); each call is one queued row."""

    def __init__(self, config: Mapping[str, object]):
        self.config = config

    def cover_worker_running(self) -> bool:
        """Whether a live worker runs the covers lane (one bounded read of `ops.worker_instances`)."""
        from music_app.worker import connection_factory
        from music_app.worker.instances import STALE_AFTER_SECONDS, WorkerInstances

        return any(
            row.get("mode") == "worker" and row.get("stopping_at") is None
            and float(row.get("heartbeat_age_seconds") or 0) < STALE_AFTER_SECONDS
            and "covers" in (row.get("roles") or ())
            for row in WorkerInstances(connection_factory(self.config)).live(fresh_only=True)
        )

    def refresh(self, *, force_search: bool) -> int:
        from music_app.worker import enqueue

        # A waiting request absorbs a second one; a forced search is not weakened by a plain one.
        return enqueue(self.config, REFRESH_JOB_KIND, dedupe_key="force" if force_search else "plain",
                       payload={"force_search": bool(force_search)}, max_attempts=1)

    def watcher(self, track_paths: Iterable[str], affected_album_keys: Iterable[str]) -> None:
        from music_app.worker import enqueue

        paths = sorted({str(path) for path in track_paths if str(path)})
        keys = sorted({str(key) for key in affected_album_keys if str(key)})
        for start in range(0, len(paths), WATCHER_PATHS_PER_JOB):
            enqueue(self.config, WATCHER_JOB_KIND,
                    payload={"track_paths": paths[start:start + WATCHER_PATHS_PER_JOB], "affected_album_keys": keys})

    def cancel(self) -> None:
        from music_app.worker import enqueue, job_store

        job_store(self.config).cancel_kind(REFRESH_JOB_KIND)  # a batch still waiting never starts
        enqueue(self.config, CANCEL_JOB_KIND, dedupe_key="all", priority=0, max_attempts=1)


def start_manual_cover_refresh_in_worker(
    library_state: dict[str, object], control: WorkerCoverControl, cache_lock: Any, *, force_search: bool,
) -> dict[str, object]:
    """Web's Utilities > Fetch covers in worker mode: the answer `start_manual_cover_refresh` gives in process,
    from the cover fields the worker announced, and one queued row."""
    from music_app.services.cover_refresh_runtime import _reset_cover_refresh_progress

    if not control.cover_worker_running():
        raise RuntimeError("No background worker runs cover work here.")
    with cache_lock:
        if library_state.get("covers_in_progress"):
            return {"started": False, "already_running": True, "queued_after_indexing": False}
        queued_after_scan = bool(library_state.get("scan_in_progress"))
        if queued_after_scan:
            library_state["pending_cover_refresh_after_scan"] = True
        else:
            # Shown as preparing at once; the worker's announcements take over the fields.
            _reset_cover_refresh_progress(library_state, in_progress=True)
            library_state["covers_run_mode"] = "manual-bulk"
    try:
        control.refresh(force_search=force_search)
    except Exception:
        with cache_lock:
            if queued_after_scan:
                library_state["pending_cover_refresh_after_scan"] = False
            else:
                _reset_cover_refresh_progress(library_state, in_progress=False)
                library_state["covers_outcome"] = "failed"
        raise
    return {"started": True, "already_running": False, "queued_after_indexing": queued_after_scan,
            "queued_count": 0, "current_folder": ""}


def web_announcements(library_state: dict[str, object], cache_lock: Any) -> dict[str, Callable[[Mapping[str, object]], None]]:
    """What web does when the worker's cover fields change (worker mode)."""
    seen: dict[str, object] = {}

    def covers_state(message: Mapping[str, object]) -> None:
        from music_app.services.cover_refresh_runtime import record_cover_change
        from music_app.services.cover_state import drop_in_memory_cover_payloads
        from music_app.services.state import _mark_targeted_albums

        fields = message.get("fields")
        if not isinstance(fields, Mapping):
            return
        now = time.monotonic()
        with cache_lock:
            for name in COVER_STATE_FIELDS:
                if name in fields:
                    library_state[name] = fields[name]
            for name in _MONOTONIC_FIELDS:
                ago = fields.get(name)
                library_state[name] = None if ago is None else now - float(ago)
            change = fields.get(_COVER_CHANGE_FIELD)
            # The first message only says where the worker's counter stands.
            covers_changed = _COVER_CHANGE_FIELD in seen and seen[_COVER_CHANGE_FIELD] != change
            seen[_COVER_CHANGE_FIELD] = change
            if covers_changed:
                record_cover_change(library_state)  # open pages reload their covers
        if covers_changed:
            drop_in_memory_cover_payloads(library_state)
        revision = int(fields.get(_INVENTORY_REVISION_FIELD) or 0)
        if revision > int(library_state.get(_INVENTORY_REVISION_FIELD) or 0):
            _mark_targeted_albums(library_state, revision=revision, affected_album_keys=())

    return {COVER_STATE_ANNOUNCEMENT: covers_state}


# -- worker side -------------------------------------------------------------------------------------


def worker_library_state() -> dict[str, object]:
    """This worker process's one library state: scans load the library into it, cover runs work on it."""
    global _STATE
    with _LOCK:
        if _STATE is None:
            from music_app.services.state import empty_library_state

            _STATE = empty_library_state()
        return _STATE


def _snapshot(library_state: Mapping[str, object]) -> dict[str, object]:
    return {name: library_state.get(name) for name in
            (*COVER_STATE_FIELDS, *_MONOTONIC_FIELDS, _COVER_CHANGE_FIELD, _INVENTORY_REVISION_FIELD)}


class _CoverStateAnnouncer:
    """Announces the worker's cover fields to web when they change: a comparison in memory each second, and one
    statement only for a change."""

    def __init__(self, config: Mapping[str, object], logger: Any):
        self.config = config
        self.logger = logger
        self._stop = threading.Event()
        self._force = threading.Event()
        self._thread = threading.Thread(target=self._run, name="albumhaven-cover-state-sync", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def announce_now(self) -> None:
        """After a command from web: web showed its own guess, so the fields are sent even if unchanged."""
        self._force.set()

    def stop(self) -> None:
        self._stop.set()
        self._force.set()
        self._thread.join(5.0)

    def announce_if_changed(self, connection: Any, announced: dict[str, object] | None, *,
                            force: bool = False) -> dict[str, object]:
        from music_app.services.state import _CACHE_LOCK
        from music_app.worker import announce_to_web

        with _CACHE_LOCK:
            snapshot = _snapshot(worker_library_state())
        if snapshot == announced and not force:
            return snapshot
        now = time.monotonic()
        fields = {**snapshot, **{
            name: None if snapshot[name] is None else max(0.0, now - float(snapshot[name])) for name in _MONOTONIC_FIELDS
        }}
        announce_to_web(connection, COVER_STATE_ANNOUNCEMENT, fields=fields)
        connection.commit()
        return snapshot

    def _announce_until_stopped(self) -> None:
        from music_app.services.postgres_connections import leased_connection
        from music_app.worker import DATABASE_WORKLOAD, database_url

        announced: dict[str, object] | None = None
        # One connection for the announcer's life, as the scan's own progress loop holds one.
        with leased_connection(database_url(self.config), workload=DATABASE_WORKLOAD) as connection:
            while not self._stop.is_set():
                forced = self._force.wait(SYNC_SECONDS)
                self._force.clear()
                if self._stop.is_set():
                    return
                announced = self.announce_if_changed(connection, announced, force=forced)

    def _run(self) -> None:
        # A lost connection must not end the announcements: a new one is taken after a pause.
        while not self._stop.is_set():
            try:
                return self._announce_until_stopped()
            except Exception:
                self.logger.warning("The cover run's progress could not be announced to web; retrying.", exc_info=True)
                self._stop.wait(RECONNECT_SECONDS)


def announce_cover_state(config: Mapping[str, object], logger: Any = None) -> _CoverStateAnnouncer:
    """Starts this process's cover announcer once; a scan job and each cover job call it."""
    global _ANNOUNCER
    with _LOCK:
        if _ANNOUNCER is None:
            _ANNOUNCER = _CoverStateAnnouncer(config, logger or _LOGGER)
            _ANNOUNCER.start()
        return _ANNOUNCER


def stop_worker_library() -> None:
    """The worker is stopping: its scan and cover runs stop at their next check, as web's do at shutdown."""
    global _ANNOUNCER
    with _LOCK:
        state, announcer, _ANNOUNCER = _STATE, _ANNOUNCER, None
    if state is not None:
        from music_app.services.runtime_shutdown import _request_runtime_shutdown_for_state

        _request_runtime_shutdown_for_state(state)
    if announcer is not None:
        announcer.stop()


def worker_cover_config(config: Mapping[str, object]) -> dict[str, object]:
    """The config a scan or cover run gets in the worker: the local cover inventory's marks are written from
    here too, as web's inventory writes them in process."""
    cover_config = dict(config)
    if str(cover_config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip():
        cover_config["_LOCAL_COVER_INVENTORY"] = WorkerCoverInventory(cover_config)
    return cover_config


class WorkerCoverInventory:
    """The part of web's local cover inventory a scan and a cover run use, in the worker: the Postgres marks
    that say a folder's artwork listing or an album's folder changed. Web's inventory reads a marked folder
    again when its album is next opened (it keeps no stored backlog, so the same holds after a web restart)."""

    def __init__(self, config: Mapping[str, object], *, repository: Any = None, logger: Any = None):
        from music_app.services.local_cover_inventory import LocalCoverInventoryRepository

        self.repository = repository or LocalCoverInventoryRepository(config)
        self._logger = logger or _LOGGER

    def invalidate_paths(self, paths, *, context_changed: bool = False, subtree_paths=()) -> None:
        self.repository.invalidate_paths(list(paths), context_changed=context_changed, subtree_paths=list(subtree_paths))

    def invalidate_or_retry(self, paths, *, context_changed: bool = False, subtree_paths=()) -> bool:
        """False when the marks could not be written: the scan then leaves its roots' check times, so its next
        run looks at the same changes again."""
        try:
            self.invalidate_paths(paths, context_changed=context_changed, subtree_paths=subtree_paths)
        except Exception:
            self._logger.exception("Could not mark changed local cover listings; the next scan checks them again.")
            return False
        return True

    def rescan(self, readable_roots, *, configured) -> None:
        """An owner-started Full Rescan: every listing below the roots it read is marked."""
        from music_app.services.local_cover_inventory import root_key

        roots = tuple(sorted({root_key(root) for root in readable_roots}))
        if not roots:
            return
        try:
            self.repository.invalidate_all(roots, tuple(sorted({root_key(root) for root in configured})))
        except Exception:
            self._logger.exception("Could not mark the Full Rescan's local cover listings.")


def run_refresh_job(context: Any) -> None:
    """Utilities > Fetch covers, asked of web: the start web's route makes in process, on the worker's state."""
    from music_app.services import state as state_service
    from music_app.services.cover_refresh_runtime import start_manual_cover_refresh_request

    from music_app.services.library_album_index import merge_file_cache_entries

    config = worker_cover_config(context.config)
    library_state = worker_library_state()
    announcer = announce_cover_state(config, context.logger)

    def candidate_entries() -> dict[str, dict[str, object]]:
        # The batch checks each album against this state before it writes. Covers and tags web saved since the
        # worker's last scan are not in it, so the albums the batch plans (the rows it reads anyway) are
        # brought up to date here; without this it took every such album for one changed under it.
        entries = state_service.unsuccessful_cover_candidate_entries(config)
        with state_service._CACHE_LOCK:
            merge_file_cache_entries(library_state, {path: dict(entry) for path, entry in entries.items()})
        return entries

    try:
        start_manual_cover_refresh_request(
            cache_lock=state_service._CACHE_LOCK,
            config=config,
            logger=context.logger,
            get_state=lambda: library_state,
            get_file_cache_snapshot=candidate_entries,
            submit_cover_job=state_service._COVER_EXECUTOR.submit,
            refresh_unsuccessful_cover_artwork=(
                lambda *, force_search, prepared: state_service.refresh_unsuccessful_cover_artwork_for_state(
                    library_state, config, context.logger, force_search=force_search, prepared=prepared)
            ),
            force_search=bool((context.payload or {}).get("force_search")),
            defer_preparation=True,
        )
    finally:
        announcer.announce_now()


def run_watcher_job(context: Any) -> None:
    """The lookup for tracks a committed reconcile added, as web queues it in process."""
    from music_app.services.state import queue_watcher_cover_refresh_for_track_paths_for_state

    payload = context.payload or {}
    config = worker_cover_config(context.config)
    announce_cover_state(config, context.logger)
    queue_watcher_cover_refresh_for_track_paths_for_state(
        worker_library_state(), config, context.logger, {str(path) for path in payload.get("track_paths") or ()},
        affected_album_keys=tuple(str(key) for key in payload.get("affected_album_keys") or ()),
    )


def run_cancel_job(context: Any) -> None:
    from music_app.services.cover_refresh_runtime import cancel_cover_refresh
    from music_app.services.state import _CACHE_LOCK

    announcer = announce_cover_state(context.config, context.logger)
    try:
        cancel_cover_refresh(worker_library_state, cache_lock=_CACHE_LOCK)
    finally:
        announcer.announce_now()
