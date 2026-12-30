"""The library scan as a worker job (design slice 4, worker mode).

Web keeps the user's scan controls and the scan fields its pages read; the worker runs the scan.

* Web: `WorkerScanControl` sits in web's `library_state` under `SCAN_RUNS_IN_WORKER_KEY` (worker mode only).
  `start_background_refresh_for_state` marks the scan as starting and queues a `library.scan` job (one upsert);
  Cancel cancels the job (one update); a root change saved during a scan queues the forced scan after it.
  `web_announcements` copies the worker's scan fields into web's state as they change.
* Worker: `run_scan_job` runs the same `_refresh_library_worker` on a `library_state` of the worker's own,
  (`worker_library`), loaded from Postgres for each scan (web never holds the scan's state). A 1 s loop announces the fields web shows (`SCAN_STATE_ANNOUNCEMENT`) and stops the
  scan when web cancels the job or the worker stops. Callbacks that belong to web owners (MusicBrainz enrichment,
  watcher health, the relation catch-up) are announced to web, which runs them.

A cover saved in web while the worker scans needs no cancel: the scan's publication checks the cover mutation
revision in Postgres and adopts covers chosen while it ran (`ScanCachePublicationSuperseded`).
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Mapping
from typing import Any

SCAN_JOB_KIND = "library.scan"
SCAN_RUNS_IN_WORKER_KEY = "_scan_runs_in_worker"
SCAN_STATE_ANNOUNCEMENT = "scan_state"
SCAN_MUSICBRAINZ_ANNOUNCEMENT = "scan_musicbrainz"
SCAN_RELATION_CATCH_UP_ANNOUNCEMENT = "scan_relation_catch_up"
SYNC_SECONDS = 1.0
RECONNECT_SECONDS = 5.0

# The scan fields web's pages read, all small (the samples list holds at most 18 tuples). The scan generation
# stays per process: web's and the worker's count different things.
SCAN_STATE_FIELDS = (
    "scan_in_progress", "scan_phase", "scan_mode", "scan_outcome", "scan_started_at", "scan_current_path",
    "scan_processed", "scan_total", "scan_bytes_processed", "scan_total_bytes", "scan_album_folders_processed",
    "scan_album_folders_total", "scan_elapsed_seconds", "scan_estimated_remaining_seconds",
    "scan_files_per_second", "scan_progress_samples", "last_scan", "last_error", "published_root_identity",
    "pending_cover_refresh_after_scan",
)
_STAGE_ELAPSED_FIELD = "scan_stage_elapsed"
# What the user asked of one scan (a Full Rescan reads every file again; a scan the user started retries cover
# searches). Web sets them for the scan it starts, so they travel in that scan's job.
SCAN_OPTION_FIELDS = ("rescan_ignore_existing_cache", "user_requested_cover_retry")

_LOGGER = logging.getLogger("music_app.library_scan_job")


def scan_starting_fields(scan_mode: str) -> dict[str, object]:
    return {
        "scan_in_progress": True,
        "scan_phase": "discovering",
        "scan_mode": str(scan_mode or "background"),
        "scan_outcome": "running",
        "last_error": None,
    }


ROOT_CHANGE_SCAN_MODE = "library_settings_update"
_ROOT_CHANGE_KEY = "roots"


def _dedupe_key(force: bool, scan_mode: str) -> str:
    # A forced scan never merges into a waiting incremental one (the merge keeps the newer payload); the scan of
    # saved roots waits on its own, so Cancel leaves it queued, as in process.
    if scan_mode == ROOT_CHANGE_SCAN_MODE:
        return _ROOT_CHANGE_KEY
    return "full" if force else "incremental"


class WorkerScanControl:
    """Web's handle on the worker's scan (worker mode)."""

    def __init__(self, config: Mapping[str, object], logger: Any = None):
        self.config = config
        self.logger = logger or _LOGGER
        self.queued_job: int | None = 0  # the scan web queued last; None while it is being queued

    def latest_scan(self) -> dict[str, object] | None:
        """The running, else a waiting, else the newest finished scan job (one read by kind)."""
        from music_app.worker import job_store

        return job_store(self.config).latest_keyed_job(SCAN_JOB_KIND, "")

    def scan_worker_running(self) -> bool:
        """Whether a live worker runs the scan lane (one bounded read of `ops.worker_instances`)."""
        from music_app.worker import connection_factory
        from music_app.worker.instances import STALE_AFTER_SECONDS, WorkerInstances

        return any(
            row.get("mode") == "worker" and row.get("stopping_at") is None
            and float(row.get("heartbeat_age_seconds") or 0) < STALE_AFTER_SECONDS
            and "scan" in (row.get("roles") or ())
            for row in WorkerInstances(connection_factory(self.config)).live(fresh_only=True)
        )

    def enqueue(self, *, force: bool, scan_mode: str, **options: bool) -> int:
        from music_app.worker import enqueue

        return enqueue(self.config, SCAN_JOB_KIND, dedupe_key=_dedupe_key(force, scan_mode),
                       payload={"force": bool(force), "scan_mode": str(scan_mode or "background"),
                                **{name: True for name in SCAN_OPTION_FIELDS if options.get(name)}})

    def cancel(self) -> int:
        """Stops the running scan and drops waiting ones; a waiting scan of saved roots still runs."""
        from music_app.worker import job_store

        return job_store(self.config).cancel_kind(SCAN_JOB_KIND, keep_waiting=(_ROOT_CHANGE_KEY,))


def scan_status_check(library_state: dict[str, object], cache_lock: threading.Lock, logger: Any = None) -> Callable[[], None]:
    """Web's check that a scan it shows as running still has its job (worker mode; the web runner's heartbeat).

    A scan's end reaches web as an announcement, and none comes when the worker dies, the job fails before its scan
    begins, or web's listener was reconnecting. The job's row then says how the scan ended. A job with no living
    scan worker at two checks in a row counts as ended too; once a worker takes it up again, its announcements show
    it running again. Nothing is read while no scan shows as running."""
    logger = logger or _LOGGER
    missed = {"checks": 0}

    def check() -> None:
        control = library_state.get(SCAN_RUNS_IN_WORKER_KEY)
        if control is None:
            return
        with cache_lock:
            queued = control.queued_job
            if not library_state.get("scan_in_progress") or queued is None:
                missed["checks"] = 0
                return
        job = control.latest_scan() or {}
        state = str(job.get("state") or "")
        if state in ("queued", "running", "retry_wait"):
            missed["checks"] = 0 if control.scan_worker_running() else missed["checks"] + 1
            if missed["checks"] < 2:
                return
            outcome, error = "failed", "The background worker stopped before the scan finished."
        elif state in ("succeeded", "cancelled"):
            outcome, error = {"succeeded": "completed"}.get(state, state), None
        else:
            outcome, error = "failed", "The scan stopped before it finished."
        with cache_lock:
            if control.queued_job != queued or not library_state.get("scan_in_progress"):
                return  # it ended, or another scan started, while the row was read
            library_state.update({
                "scan_in_progress": False, "scan_phase": "idle", "scan_mode": "idle", "scan_outcome": outcome,
                "scan_current_path": "", "last_error": error,
            })
        missed["checks"] = 0
        logger.warning("The library scan ended without telling the server: job=%s state=%s error=%s",
                       job.get("id"), state or "none", job.get("last_error"))

    return check


def web_announcements(library_state: dict[str, object], config: Mapping[str, object],
                      cache_lock: threading.Lock, logger: Any = None) -> dict[str, Callable[[Mapping[str, object]], None]]:
    """What web does when the worker's scan tells it something (worker mode), keyed by announcement."""
    from music_app.services.library_browse_postgres import invalidate_postgres_utility_projection_cache
    from music_app.services.library_indexing import _SCAN_STAGE_TIMINGS_KEY

    logger = logger or _LOGGER

    def scan_state(message: Mapping[str, object]) -> None:
        fields = message.get("fields")
        if not isinstance(fields, Mapping):
            return
        now = time.monotonic()
        with cache_lock:
            published = "last_scan" in fields and fields["last_scan"] != library_state.get("last_scan")
            for name in SCAN_STATE_FIELDS:
                if name in fields:
                    library_state[name] = fields[name]
            stages = fields.get(_STAGE_ELAPSED_FIELD)
            if isinstance(stages, Mapping):
                # Monotonic clocks differ per process: each stage arrives as its elapsed seconds.
                library_state[_SCAN_STAGE_TIMINGS_KEY] = {
                    str(stage): {"started_monotonic": now - float(elapsed or 0), "elapsed_seconds": float(elapsed or 0),
                                 **({"finished_monotonic": now} if finished else {})}
                    for stage, (elapsed, finished) in (
                        (stage, value) for stage, value in stages.items()
                        if isinstance(value, (list, tuple)) and len(value) == 2
                    )
                }
        if published:
            # The scan dropped the Rules it built in the worker; web's own name files by their earlier paths.
            invalidate_postgres_utility_projection_cache(
                database_url=config.get("ALBUM_HAVEN_APP_DATABASE_URL"), kinds=("rules",))

    def musicbrainz(message: Mapping[str, object]) -> None:
        scheduler = config.get("_MUSICBRAINZ_ENRICHMENT_SCHEDULER")
        if scheduler is not None:
            scheduler.schedule(str(message.get("reason") or "periodic_scan"))

    def relation_catch_up(_message: Mapping[str, object]) -> None:
        from music_app.services.state import request_relation_catch_up_for_state

        request_relation_catch_up_for_state(library_state, dict(config), logger)

    return {
        SCAN_STATE_ANNOUNCEMENT: scan_state,
        SCAN_MUSICBRAINZ_ANNOUNCEMENT: musicbrainz,
        SCAN_RELATION_CATCH_UP_ANNOUNCEMENT: relation_catch_up,
    }


# -- worker side -------------------------------------------------------------------------------------


def _connection(config: Mapping[str, object]):
    from music_app.services.postgres_connections import leased_connection
    from music_app.worker import DATABASE_WORKLOAD, database_url

    return leased_connection(database_url(config), workload=DATABASE_WORKLOAD)


def _announce(config: Mapping[str, object], kind: str, **fields: object) -> None:
    from music_app.worker import announce_to_web

    with _connection(config) as connection:
        announce_to_web(connection, kind, **fields)


def _snapshot(library_state: dict[str, object]) -> dict[str, object]:
    from music_app.services.library_indexing import _SCAN_STAGE_TIMINGS_KEY, resolve_scan_stage_elapsed_seconds

    snapshot = {name: library_state.get(name) for name in SCAN_STATE_FIELDS}
    samples = snapshot.get("scan_progress_samples")
    snapshot["scan_progress_samples"] = [list(sample) for sample in samples] if isinstance(samples, list) else []
    timings = library_state.get(_SCAN_STAGE_TIMINGS_KEY)
    elapsed = resolve_scan_stage_elapsed_seconds(library_state)
    snapshot[_STAGE_ELAPSED_FIELD] = {
        stage: [seconds, isinstance(timings, dict) and "finished_monotonic" in (timings.get(stage) or {})]
        for stage, seconds in elapsed.items()
    }
    return snapshot


class _MusicBrainzAnnouncer:
    """Stands in for web's enrichment scheduler in the worker: the scheduling happens in web."""

    def __init__(self, config: Mapping[str, object]):
        self.config = config

    def schedule(self, reason: str) -> None:
        _announce(self.config, SCAN_MUSICBRAINZ_ANNOUNCEMENT, reason=str(reason))


def _worker_config(config: Mapping[str, object]) -> dict[str, object]:
    worker_config = dict(config)
    worker_config["_MUSICBRAINZ_ENRICHMENT_SCHEDULER"] = _MusicBrainzAnnouncer(worker_config)

    def recover_watch_health(*, scan_mode: str, scan_started_at: float, observed_root_ids) -> int:
        # The watcher runs in a worker (this one or another): the recovery is its job, not web's.
        from music_app.services.library_watch_worker import recover_after_scan

        recover_after_scan(worker_config, scan_mode=scan_mode, scan_started_at=scan_started_at,
                           observed_root_ids=observed_root_ids)
        return 0

    worker_config["_LIBRARY_WATCH_MANUAL_RECOVERY_CALLBACK"] = recover_watch_health
    from music_app.services.worker_library import worker_cover_config

    return worker_cover_config(worker_config)


# What outlives a scan in the worker's state: the cover runs (the lookup the last scan started may still be
# searching) and this process's scan count, which those runs compare.
_KEPT_ACROSS_SCANS = ("covers_", "cover_", "_watcher_cover_", "_scan_cover_", "pending_cover_", "post_scan_cover_",
                      "background_cover_", "_cover_")


def _hydrated_library_state(config: dict[str, object], logger: Any) -> dict[str, object]:
    """The worker's library state with the library loaded from Postgres for this scan. Each job loads it again,
    so saves and watcher changes web published since the last scan are in it (the scan reads it again only if
    something was published meanwhile); the load is swapped in under the lock, so a cover run sees the old or the
    new one."""
    from music_app.services.scan_state import LOADED_REVISIONS_KEY, stored_library_revisions
    from music_app.services.state import _CACHE_LOCK, empty_library_state, hydrate_library_state_for_config
    from music_app.services.worker_library import worker_library_state

    loaded = empty_library_state()
    loaded[LOADED_REVISIONS_KEY] = stored_library_revisions(config)  # before the load, so a later change shows
    hydrate_library_state_for_config(loaded, config, ensure_relations=False, validate_cache=False)
    logger.info("Worker scan loaded the library files=%s albums=%s",
                len(loaded.get("file_cache") or {}), len(loaded.get("albums") or []))
    library_state = worker_library_state()
    with _CACHE_LOCK:
        library_state.update({
            name: value for name, value in loaded.items()
            if name != "scan_generation" and not name.startswith(_KEPT_ACROSS_SCANS)
        })
    return library_state


def run_scan_job(context: Any) -> None:
    """The worker's scan (worker mode): `_refresh_library_worker` on a freshly loaded state, its fields announced."""
    from music_app.services.state import _CACHE_LOCK, _refresh_library_worker, cancel_background_refresh_for_state
    from music_app.worker import announce_to_web
    from music_app.worker.runner import JobStopped

    config = _worker_config(context.config)
    logger = context.logger
    payload = context.payload or {}
    force = bool(payload.get("force"))
    from music_app.services.scan_cache_persistence import ScanCacheReadStopped, stoppable_snapshot_read

    try:
        # The load reads the whole scan cache in pages and groups it into albums; a stopping worker waits for
        # the rest of neither.
        with stoppable_snapshot_read(context.stop_requested):
            library_state = _hydrated_library_state(config, logger)
    except ScanCacheReadStopped:
        raise JobStopped() from None  # nothing was started or written: the scan runs at the worker's next start
    # The scan's cover lookup outlives its job: its fields reach web through the cover announcer.
    from music_app.services.worker_library import announce_cover_state

    announce_cover_state(config, logger)
    with _CACHE_LOCK:
        library_state.update(scan_starting_fields(str(payload.get("scan_mode") or "background")))
        library_state.update({name: True for name in SCAN_OPTION_FIELDS if payload.get(name)})
        library_state["scan_started_at"] = time.time()
    finished = threading.Event()
    stopped = threading.Event()

    def sync() -> None:
        # One connection for the scan's life: each second reads the job's state and announces what changed.
        announced: dict[str, object] | None = None
        with _connection(config) as connection:
            while True:
                done = finished.wait(SYNC_SECONDS)
                if not done and not stopped.is_set():
                    row = connection.execute("select state from ops.background_jobs where id = %s",
                                             (int(context.job.id),)).fetchone()
                    if context.stop_requested() or row is None or row["state"] != "running":
                        stopped.set()  # web cancelled the job, or the worker is stopping
                        cancel_background_refresh_for_state(library_state)
                with _CACHE_LOCK:
                    snapshot = _snapshot(library_state)
                if snapshot != announced:
                    announce_to_web(connection, SCAN_STATE_ANNOUNCEMENT, fields=snapshot)
                    announced = snapshot
                connection.commit()
                context.progress(phase=snapshot.get("scan_phase"), processed=snapshot.get("scan_processed"),
                                 total=snapshot.get("scan_total"))
                if done:
                    return

    def sync_or_log() -> None:
        # A lost connection must not leave the scan without its cancel: a new one is taken after a pause.
        while True:
            try:
                return sync()
            except Exception:
                logger.warning("The scan's progress could not be announced to web; retrying.", exc_info=True)
                if finished.wait(RECONNECT_SECONDS):
                    return

    syncing = threading.Thread(target=sync_or_log, name="albumhaven-scan-sync", daemon=True)
    syncing.start()
    try:
        _refresh_library_worker(
            library_state, config, logger, force,
            request_relation_catch_up=lambda: _announce(config, SCAN_RELATION_CATCH_UP_ANNOUNCEMENT),
        )
    finally:
        finished.set()
        syncing.join()
    if stopped.is_set() and context.stop_requested() and not context.lease_lost:
        raise JobStopped()  # the worker is stopping: the scan runs again at its next start
