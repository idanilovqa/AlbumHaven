"""Background work out of the server process (owner-approved design, 2026-12-09).

`ALBUM_HAVEN_BACKGROUND_MODE` chooses where background lanes run:

* `inprocess` (default, and the rollback switch): the web process hosts the runner in its own threads, as
  before, consuming the same job table.
* `worker`: the web process starts no lane; `python -m music_app.worker --roles <list>` (started and
  restarted by the launcher) runs them. Web only enqueues jobs and reads results from Postgres.

`ALBUM_HAVEN_WORKER_ROLES` names the lanes a worker runs (default: all). A sandbox on a database copy runs
`projections,integrations,maintenance` only, so it never scans, watches or writes covers. `lastfm` is the sync of Last.fm's
public catalogue; a list of lanes without it leaves the catalogue as it is.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Mapping

from music_app.worker.jobs import JobStore
from music_app.worker.runner import BackgroundRunner, HostedService, JobKind, Registry

ROLES = ("scan", "watch", "projections", "covers", "integrations", "maintenance", "lastfm")
MODES = ("inprocess", "worker")
DATABASE_WORKLOAD = "background"

# Every job kind and hosted service, registered by `music_app.worker.kinds` at import.
REGISTRY = Registry()


def _setting(config: Mapping[str, object] | None, name: str) -> str:
    value = os.environ.get(name)
    if value is None and config is not None:
        value = config.get(name)
    return str(value or "").strip()


def background_mode(config: Mapping[str, object] | None = None) -> str:
    mode = _setting(config, "ALBUM_HAVEN_BACKGROUND_MODE").lower() or "inprocess"
    if mode not in MODES:
        raise ValueError(f"ALBUM_HAVEN_BACKGROUND_MODE must be one of {', '.join(MODES)}, not {mode!r}.")
    return mode


def parse_roles(value: str | None) -> tuple[str, ...]:
    text = str(value or "").strip()
    if not text or text.lower() == "all":
        return ROLES
    roles = tuple(dict.fromkeys(role.strip().lower() for role in text.split(",") if role.strip()))
    unknown = sorted(set(roles) - set(ROLES))
    if unknown:
        raise ValueError(f"Unknown background worker roles: {', '.join(unknown)} (known: {', '.join(ROLES)}).")
    return roles


def worker_roles(config: Mapping[str, object] | None = None) -> tuple[str, ...]:
    return parse_roles(_setting(config, "ALBUM_HAVEN_WORKER_ROLES"))


def web_runs_background(config: Mapping[str, object] | None = None) -> bool:
    """True while the web process itself hosts background lanes (`inprocess` mode)."""
    return background_mode(config) == "inprocess"


def database_url(config: Mapping[str, object]) -> str:
    return str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()


def connection_factory(config: Mapping[str, object]):
    from music_app.services.postgres_connections import leased_connection

    url = database_url(config)
    if not url:
        raise RuntimeError("The background job platform needs ALBUM_HAVEN_APP_DATABASE_URL.")
    return lambda: leased_connection(url, workload=DATABASE_WORKLOAD)


def job_store(config: Mapping[str, object]) -> JobStore:
    return JobStore(connection_factory(config))


def enqueue(config: Mapping[str, object], kind: str, **options) -> int:
    """Queues background work; the only call a request path makes (one upsert, constant work)."""
    if kind not in REGISTRY.kinds:
        load_registry()
    if kind not in REGISTRY.kinds:
        raise ValueError(f"Unknown background job kind: {kind}")
    return job_store(config).enqueue(kind, **options)


_REGISTRY_LOCK = threading.Lock()
_registry_loaded = False


def load_registry() -> Registry:
    global _registry_loaded
    with _REGISTRY_LOCK:
        if not _registry_loaded:
            from music_app.worker.kinds import register

            register(REGISTRY)
            _registry_loaded = True
    return REGISTRY


def announce_to_web(connection, kind: str, **fields: object) -> None:
    """From a worker's job, in its transaction: tell web about a committed change (delivered at commit; one
    statement). Web applies it through the announcement handler registered for `kind` (`build_runner`). One too
    large for a notification is sent as parts (announcement_parts), which web's runner puts together."""
    import json

    from music_app.worker.announcement_parts import payloads
    from music_app.worker.listener import WEB_CHANNEL

    parts = payloads(json.dumps({"kind": kind, **fields}))
    if len(parts) == 1:
        connection.execute("select pg_notify(%s, %s)", (WEB_CHANNEL, parts[0]))
    else:
        connection.execute("select pg_notify(%s, part) from unnest(%s::text[]) as part", (WEB_CHANNEL, parts))


def build_runner(
    config: Mapping[str, object], *, mode: str, roles, logger=None, announcements=None, registry: Registry | None = None,
    status_check=None,
) -> BackgroundRunner:
    from music_app.worker.instances import WorkerInstances
    from music_app.worker.listener import JobNotificationListener

    connect = connection_factory(config)
    url = database_url(config)
    return BackgroundRunner(
        config,
        registry=registry or load_registry(),
        roles=roles,
        mode=mode,
        store=JobStore(connect),
        instances=WorkerInstances(connect),
        listen=lambda runner: JobNotificationListener(runner, url).start(),
        announcements=announcements,
        status_check=status_check,
        logger=logger,
    )


__all__ = [
    "BackgroundRunner", "HostedService", "JobKind", "JobStore", "MODES", "REGISTRY", "ROLES", "Registry",
    "announce_to_web", "background_mode", "build_runner", "enqueue", "job_store", "load_registry", "parse_roles",
    "web_runs_background", "worker_roles",
]
