"""What /status and /health say about background work: the mode, the live workers and the live jobs.

Both read two small tables by partial index (bounded by the number of processes and live jobs). /health
reads at most once every 10 s per process, so the watchdog's polling costs no database round trip.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Mapping

from music_app.worker import background_mode, connection_factory, database_url
from music_app.worker.instances import STALE_AFTER_SECONDS, WorkerInstances
from music_app.worker.jobs import JobStore

# A worker gets this long after web starts before its absence makes /health fail.
STARTUP_GRACE_SECONDS = 120.0
_HEALTH_CACHE_SECONDS = 10.0
_health_lock = threading.Lock()
_health_cache: dict[str, tuple[float, str | None]] = {}
_process_started = time.monotonic()


def _iso(value) -> str | None:
    return value.isoformat() if hasattr(value, "isoformat") else None


def background_status(config: Mapping[str, object]) -> dict[str, object]:
    mode = background_mode(config)
    payload: dict[str, object] = {"mode": mode, "workers": [], "jobs": []}
    if not database_url(config):
        return payload
    connect = connection_factory(config)
    instances = WorkerInstances(connect).live()
    payload["workers"] = [
        {
            "mode": row["mode"],
            "roles": list(row.get("roles") or ()),
            "code_version": row["code_version"],
            "pid": row["pid"],
            "lanes": row.get("lanes") or {},
            "ready": row.get("ready_at") is not None,
            "stopping": row.get("stopping_at") is not None,
            "stale": float(row.get("heartbeat_age_seconds") or 0) > STALE_AFTER_SECONDS,
            # Found stopped without its graceful stop (a reboot, a kill), kept until the row is pruned a day later.
            "unclean_stop_at": _iso(row.get("unclean_stop_at")),
            "started_at": _iso(row.get("started_at")),
        }
        for row in instances
    ]
    payload["jobs"] = [
        {
            "id": row["id"],
            "kind": row["kind"],
            "state": row["state"],
            "attempts": row["attempts"],
            "progress": row.get("progress") or {},
            "last_error": row.get("last_error"),
            "started_at": _iso(row.get("started_at")),
        }
        for row in JobStore(connect).live_jobs(limit=50)
    ]
    return payload


def job_progress(background: Mapping[str, object] | None, kind: str, done_key: str, total_key: str):
    """(done, total) of the running job of `kind` in a `background_status` payload, or None."""
    for job in (background or {}).get("jobs") or ():
        progress = job.get("progress") or {}
        if job.get("kind") == kind and job.get("state") == "running" and total_key in progress:
            return int(progress.get(done_key) or 0), int(progress.get(total_key) or 0)
    return None


def worker_problem(config: Mapping[str, object]) -> str | None:
    """Why background work is not running in `worker` mode ('background_worker'), or None."""
    if background_mode(config) != "worker" or not database_url(config):
        return None
    if time.monotonic() - _process_started < STARTUP_GRACE_SECONDS:
        return None
    url = database_url(config)
    with _health_lock:
        cached = _health_cache.get(url)
        if cached is not None and time.monotonic() - cached[0] < _HEALTH_CACHE_SECONDS:
            return cached[1]
    try:
        live = [
            row for row in WorkerInstances(connection_factory(config)).live(fresh_only=True)
            if row["mode"] == "worker" and row.get("stopping_at") is None
            and float(row.get("heartbeat_age_seconds") or 0) <= STALE_AFTER_SECONDS
        ]
        problem = None if live else "background_worker"
        if (
            problem is None and any(watch.get("requires_restart") for watch in _library_watches(live))
            and not _worker_watchdog_owns_recovery()
        ):
            problem = "library_watcher"  # as when web hosted it: the external watchdog restarts the service
    except Exception:
        # The database being away is reported by everything else; it is not the worker's fault.
        problem = None
    with _health_lock:
        _health_cache[url] = (time.monotonic(), problem)
    return problem


def _worker_watchdog_owns_recovery() -> bool:
    """While the launcher's worker watchdog may still restart the worker (owner Q34), a stuck watcher is its to
    recover: /health reports it only once the watchdog gave up."""
    from music_app.worker import supervisor

    watchdog = supervisor._active_watchdog
    return watchdog is not None and watchdog.owns_recovery


def worker_watch_requires_restart(config: Mapping[str, object], pid: int) -> bool | None:
    """Whether the worker with this pid on this host says its library watcher needs a restart; None without a
    fresh row for it. One bounded read of the live instances (at most 32 rows)."""
    import socket

    host = socket.gethostname()[:255] or "localhost"
    for row in WorkerInstances(connection_factory(config)).live(fresh_only=True):
        if row.get("mode") == "worker" and int(row.get("pid") or 0) == int(pid) and row.get("host", host) == host:
            watches = _library_watches([row])
            return bool(watches and watches[0].get("requires_restart"))
    return None


def _library_watches(rows) -> list[Mapping[str, object]]:
    return [
        watch for row in rows
        if isinstance(watch := ((row.get("lanes") or {}).get("_services") or {}).get("library-watch"), Mapping)
    ]


def worker_library_watch_status(config: Mapping[str, object]) -> str:
    """The worker's watcher status for admin (worker mode): the watching worker's supervisor status,
    "waiting_for_lock" when workers run but none watches yet, "not_supervised" without one."""
    try:
        watches = _library_watches(
            row for row in WorkerInstances(connection_factory(config)).live(fresh_only=True)
            if row.get("stopping_at") is None
        )
    except Exception:
        return "unknown"
    for watch in watches:
        if watch.get("watching"):
            return str(watch.get("watcher_status") or "running")
    return "waiting_for_lock" if watches else "not_supervised"
