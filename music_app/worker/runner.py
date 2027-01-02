"""The background runner: named lanes that claim jobs from `ops.background_jobs` and host long-running
services, one runner per process (the worker process, or a thread of the web process in `inprocess` mode).

A lane claims one job at a time (one keyed statement per claim), extends the job's lease every 15 s while
the handler runs, and waits for a NOTIFY on `album_haven_jobs` or a 5 s poll between jobs. Stopping is
cooperative: a handler checks `JobContext.checkpoint()` between batches; a stopped job goes back to the
queue without spending an attempt, and a job whose worker died returns when its lease expires.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field

from music_app.worker.announcement_parts import PART_KIND, PartAssembler
from music_app.worker.instances import WorkerInstances
from music_app.worker.jobs import LEASE_SECONDS, Job, JobStore, LeaseLost

POLL_SECONDS = 5.0
HEARTBEAT_SECONDS = 15.0
MAINTENANCE_SECONDS = 60.0
# A stop hands back what it cannot finish: lanes stop at their next checkpoint and release their leases; a lane
# still busy past this keeps its lease until it expires (LEASE_SECONDS) and the job runs again. 12 s keeps the
# worker's stop inside the launcher's 15 s grace and the service watchdog's 20 s.
STOP_TIMEOUT_SECONDS = 12.0
SERVICE_START_TIMEOUT_SECONDS = 30.0
_DEFAULT_RETRY_DELAYS = (1.0, 5.0, 30.0, 60.0, 300.0)

_LOGGER = logging.getLogger("music_app.worker")


class JobStopped(Exception):
    """Raised by `JobContext.checkpoint()` when the runner stops or the lease was lost."""


@dataclass(frozen=True)
class JobKind:
    """One kind of job: the lane that runs it and its handler (`handler(context) -> None`)."""

    kind: str
    lane: str
    handler: Callable[["JobContext"], None]
    max_attempts: int = 5
    retry_delays: tuple[float, ...] = _DEFAULT_RETRY_DELAYS
    # Asked before each claim: a kind only one process can serve (it holds what the job acts on) is claimed
    # only while this returns True. None: any worker with the lane.
    claimable: Callable[[], bool] | None = None

    def retry_delay(self, attempts: int) -> float:
        delays = self.retry_delays or _DEFAULT_RETRY_DELAYS
        return float(delays[min(max(attempts, 1), len(delays)) - 1])


@dataclass(frozen=True)
class HostedService:
    """A long-running owner (a watcher, a backfill loop) the worker process starts and stops: `factory(runner)`
    returns an object with `start()` and `stop()`, or None when the owner is turned off. With `on_loop`, the
    factory and `start()` run on the runner's asyncio loop and `stop()` is a coroutine (asyncio owners).

    Only the worker process hosts services: in `inprocess` mode the web lifespan keeps starting these owners
    itself, as before."""

    name: str
    lane: str
    factory: Callable[["BackgroundRunner"], object]
    on_loop: bool = False


@dataclass
class Registry:
    kinds: dict[str, JobKind] = field(default_factory=dict)
    services: dict[str, HostedService] = field(default_factory=dict)

    def add_kind(self, kind: JobKind) -> JobKind:
        if kind.kind in self.kinds:
            raise ValueError(f"Job kind {kind.kind} is already registered.")
        self.kinds[kind.kind] = kind
        return kind

    def add_service(self, service: HostedService) -> HostedService:
        if service.name in self.services:
            raise ValueError(f"Hosted service {service.name} is already registered.")
        self.services[service.name] = service
        return service


class JobContext:
    """What a handler sees: its job, progress reporting and the cooperative stop."""

    def __init__(self, job: Job, *, config: Mapping[str, object], logger: logging.Logger, stop: threading.Event,
                 send: Callable[[], None] | None = None):
        self.job = job
        self.payload = job.payload
        self.config = config
        self.logger = logger
        self._stop = stop
        self._progress: dict[str, object] | None = None
        self._lock = threading.Lock()
        self.lease_lost = False
        self._send = send
        self._shown_at = 0.0

    def progress(self, **fields: object) -> None:
        """Records a small summary (processed, total, phase); the next heartbeat writes it."""
        with self._lock:
            self._progress = dict(fields)

    def show(self, **fields: object) -> None:
        """Records a summary for a page that follows the job: written at once, but at most every second."""
        self.progress(**fields)
        if self._send and time.monotonic() - self._shown_at >= 1:
            self._shown_at = time.monotonic()
            self._send()

    def take_progress(self) -> dict[str, object] | None:
        with self._lock:
            progress, self._progress = self._progress, None
        return progress

    def stop_requested(self) -> bool:
        return self._stop.is_set() or self.lease_lost

    def checkpoint(self) -> None:
        if self.stop_requested():
            raise JobStopped()

    def wait(self, seconds: float) -> bool:
        """Sleeps up to `seconds`; True when the stop came first."""
        return self._stop.wait(seconds) or self.lease_lost


class Lane:
    def __init__(self, runner: "BackgroundRunner", name: str, kinds: Iterable[JobKind]):
        self.runner = runner
        self.name = name
        self.kinds = {kind.kind: kind for kind in kinds}
        self.wake = threading.Event()
        self.state = "idle"
        self.current_job: Job | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if not self.kinds or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name=f"albumhaven-lane-{self.name}", daemon=True)
        self._thread.start()

    def join(self, timeout: float) -> bool:
        if self._thread is None:
            return True
        self._thread.join(timeout)
        return not self._thread.is_alive()

    def _run(self) -> None:
        runner = self.runner
        while not runner.stopping.is_set():
            job = None
            if runner.may_claim():
                try:
                    job = runner.store.claim(
                        [name for name, kind in self.kinds.items() if kind.claimable is None or kind.claimable()],
                        runner.instance_id, lease_seconds=LEASE_SECONDS,
                    )
                except Exception:
                    runner.logger.warning("Background lane %s could not claim a job.", self.name, exc_info=True)
            if job is None:
                self.state = "idle" if runner.may_claim() else "paused"
                self.wake.wait(runner.poll_seconds)
                self.wake.clear()
                continue
            self._run_job(job)
        self.state = "stopped"

    def _run_job(self, job: Job) -> None:
        runner = self.runner
        kind = self.kinds[job.kind]
        context = JobContext(job, config=runner.config, logger=runner.logger, stop=runner.stopping,
                             send=lambda: self._beat(job, context))
        self.state, self.current_job = "running", job
        finished = threading.Event()
        beat = threading.Thread(
            target=self._heartbeat, args=(job, context, finished), name=f"albumhaven-lane-{self.name}-lease", daemon=True,
        )
        beat.start()
        started = time.monotonic()
        try:
            kind.handler(context)
        except JobStopped:
            finished.set()
            beat.join()
            if not context.lease_lost:
                runner.store.release(job)
            runner.logger.info("Background job stopped kind=%s id=%s; it resumes later.", job.kind, job.id)
        except Exception as exc:
            finished.set()
            beat.join()
            if not context.lease_lost:
                outcome = runner.store.fail(job, f"{type(exc).__name__}: {exc}", retry_delay_seconds=kind.retry_delay(job.attempts))
                runner.logger.warning("Background job failed kind=%s id=%s attempt=%s outcome=%s",
                                      job.kind, job.id, job.attempts, outcome, exc_info=True)
        else:
            finished.set()
            beat.join()
            if not context.lease_lost:
                runner.store.succeed(job, progress=context.take_progress())
            runner.logger.info("Background job finished kind=%s id=%s elapsed_ms=%.0f",
                               job.kind, job.id, (time.monotonic() - started) * 1000)
        finally:
            finished.set()
            self.state, self.current_job = "idle", None

    def _heartbeat(self, job: Job, context: JobContext, finished: threading.Event) -> None:
        while not finished.wait(self.runner.heartbeat_seconds) and not context.lease_lost:
            self._beat(job, context)

    def _beat(self, job: Job, context: JobContext) -> None:
        try:
            self.runner.store.heartbeat(job, progress=context.take_progress(), lease_seconds=LEASE_SECONDS)
        except LeaseLost:
            context.lease_lost = True
            self.runner.logger.warning("Background job lease lost kind=%s id=%s", job.kind, job.id)
        except Exception:
            self.runner.logger.warning("Background job heartbeat failed kind=%s id=%s", job.kind, job.id, exc_info=True)


def code_version(config: Mapping[str, object]) -> str:
    """The running code's identity: an operator-set revision (a deploy's commit) or the app version."""
    revision = str(os.environ.get("ALBUM_HAVEN_CODE_REVISION") or config.get("ALBUM_HAVEN_CODE_REVISION") or "").strip()
    return (revision or str(config.get("APP_VERSION") or "unknown"))[:128]


class BackgroundRunner:
    """Hosts the lanes of the given roles in this process."""

    def __init__(
        self,
        config: Mapping[str, object],
        *,
        registry: Registry,
        roles: Iterable[str],
        mode: str,
        store: JobStore,
        instances: WorkerInstances,
        listen: Callable[["BackgroundRunner"], object] | None = None,
        announcements: Mapping[str, Callable[[dict], None]] | None = None,
        status_check: Callable[[], None] | None = None,
        logger: logging.Logger | None = None,
        poll_seconds: float = POLL_SECONDS,
        heartbeat_seconds: float = HEARTBEAT_SECONDS,
        maintenance_seconds: float = MAINTENANCE_SECONDS,
    ):
        self.config = config
        self.registry = registry
        self.roles = tuple(dict.fromkeys(str(role) for role in roles))
        self.mode = mode
        self.store = store
        self.instances = instances
        self.logger = logger or _LOGGER
        self.poll_seconds = poll_seconds
        self.heartbeat_seconds = heartbeat_seconds
        self.maintenance_seconds = maintenance_seconds
        self.instance_id = f"{mode}-{socket.gethostname()[:60]}-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        self.code_version = code_version(config)
        self.stopping = threading.Event()
        self.version_skew: str | None = None
        self.lanes = {
            role: Lane(self, role, [kind for kind in registry.kinds.values() if kind.lane == role]) for role in self.roles
        }
        self.services: list[tuple[HostedService, object]] = []
        # What this process does when the worker announces a committed change (`announce_to_web`): kind -> handler.
        self.announcements = dict(announcements or {})
        self._announcement_parts = PartAssembler()
        self._status_check = status_check  # at each heartbeat: what an announcement that never came would have said
        self._listen = listen
        self._listener = None
        self._maintenance: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_thread: threading.Thread | None = None

    # -- wake-ups --------------------------------------------------------------------------------------
    def wake_kind(self, kind: str) -> None:
        job_kind = self.registry.kinds.get(kind)
        lane = self.lanes.get(job_kind.lane) if job_kind is not None else None
        if lane is not None:
            lane.wake.set()

    def wake_all(self) -> None:
        for lane in self.lanes.values():
            lane.wake.set()

    def claims_jobs(self) -> bool:
        return any(lane.kinds for lane in self.lanes.values())

    def announced(self, payload: str) -> None:
        """One announcement from the worker: `{"kind": ..., ...}`; an unknown kind or a bad payload is ignored."""
        try:
            message = json.loads(payload)
            if message.get("kind") == PART_KIND:  # a large announcement: applied once its last part is here
                whole = self._announcement_parts.take(message)
                if whole is None:
                    return
                message = json.loads(whole)
            elif self._announcement_parts.drop():
                self.logger.warning("A background announcement arrived incomplete and was not applied.")
            handler = self.announcements.get(str(message.get("kind") or ""))
            if handler is not None:
                handler(message)
        except Exception:
            self.logger.warning("A background announcement could not be applied.", exc_info=True)

    # -- version skew ----------------------------------------------------------------------------------
    def may_claim(self) -> bool:
        return self.version_skew is None and not self.stopping.is_set()

    def _check_version_skew(self) -> None:
        if self.mode != "worker":
            return
        try:
            versions = self.instances.live_web_versions()
        except Exception:
            self.logger.warning("Background runner could not read the web version.", exc_info=True)
            return
        other = sorted(version for version in versions if version != self.code_version)
        skew = other[0] if other else None
        if skew != self.version_skew:
            if skew:
                self.logger.error("Background worker %s refuses jobs: web runs %s.", self.code_version, skew)
            else:
                self.logger.info("Background worker version matches web again (%s).", self.code_version)
        self.version_skew = skew

    # -- life cycle ------------------------------------------------------------------------------------
    def start(self) -> None:
        self.instances.register(self.instance_id, mode=self.mode, roles=self.roles, code_version=self.code_version)
        self._check_version_skew()
        if self._listen is not None and (self.claims_jobs() or self.announcements):
            self._listener = self._listen(self)
        for lane in self.lanes.values():
            lane.start()
        if self.mode == "worker":
            for service in self.registry.services.values():
                if service.lane in self.lanes:
                    self._start_service(service)
        self._maintenance = threading.Thread(target=self._maintain, name="albumhaven-worker-maintenance", daemon=True)
        self._maintenance.start()
        self.instances.mark_ready(self.instance_id, self.lane_states())
        self.logger.info("Background runner started mode=%s roles=%s version=%s instance=%s",
                         self.mode, ",".join(self.roles), self.code_version, self.instance_id)

    def _start_service(self, service: HostedService) -> None:
        def build_and_start():
            hosted = service.factory(self)
            if hosted is not None:
                hosted.start()
            return hosted

        try:
            if service.on_loop:
                async def on_loop():
                    return build_and_start()

                hosted = asyncio.run_coroutine_threadsafe(on_loop(), self._event_loop()).result(SERVICE_START_TIMEOUT_SECONDS)
            else:
                hosted = build_and_start()
        except Exception:
            self.logger.exception("Background service %s could not start.", service.name)
            return
        if hosted is not None:
            self.services.append((service, hosted))

    def _event_loop(self) -> asyncio.AbstractEventLoop:
        """The loop asyncio services run on: one thread, started with the first such service."""
        if self._loop is None:
            self._loop = asyncio.new_event_loop()
            self._loop_thread = threading.Thread(target=self._run_loop, name="albumhaven-worker-asyncio", daemon=True)
            self._loop_thread.start()
        return self._loop

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def _stop_service(self, service: HostedService, hosted, remaining: float) -> None:
        if not service.on_loop:
            hosted.stop()
            return

        async def on_loop():
            await hosted.stop()

        asyncio.run_coroutine_threadsafe(on_loop(), self._loop).result(remaining)

    def lane_states(self) -> dict[str, object]:
        states: dict[str, object] = {}
        for name, lane in self.lanes.items():
            job = lane.current_job
            states[name] = {"state": lane.state, **({"job": job.id, "kind": job.kind} if job else {})}
        if self.version_skew:
            states["_version_skew"] = self.version_skew
        # A hosted service with `health()` (the library watcher) shows its state on this row: web's /health and
        # admin read it from there.
        services = {service.name: hosted.health() for service, hosted in self.services if hasattr(hosted, "health")}
        if services:
            states["_services"] = services
        return states

    def _maintain(self) -> None:
        next_maintenance = 0.0
        while not self.stopping.wait(self.heartbeat_seconds if next_maintenance else 0):
            try:
                self.instances.heartbeat(self.instance_id, self.lane_states())
            except Exception:
                self.logger.warning("Background runner heartbeat failed.", exc_info=True)
            self._check_version_skew()
            if self._status_check is not None:
                try:
                    self._status_check()
                except Exception:
                    self.logger.warning("The shown background state could not be checked.", exc_info=True)
            if self._announcement_parts.drop_stale():
                self.logger.warning("A background announcement arrived incomplete and was not applied.")
            if time.monotonic() < next_maintenance:
                continue
            next_maintenance = time.monotonic() + self.maintenance_seconds
            try:
                # A process that died without its graceful stop: its leases expire now instead of in 60 s.
                self.instances.mark_unclean_stops(self.instance_id)
                if self.store.recover_expired_leases():
                    self.wake_all()
                self.store.prune_finished()
                self.instances.prune_stale()
            except Exception:
                self.logger.warning("Background runner maintenance failed.", exc_info=True)

    def stop(self, *, timeout_seconds: float = STOP_TIMEOUT_SECONDS) -> None:
        """Stops lanes at their next checkpoint and services, within the timeout; leases a lane could not
        release expire and are recovered on the next start."""
        deadline = time.monotonic() + timeout_seconds
        self.stopping.set()
        try:
            self.instances.mark_stopping(self.instance_id)
        except Exception:
            self.logger.warning("Background runner could not record its stop.", exc_info=True)
        self.wake_all()
        problems: list[str] = []
        for service, hosted in reversed(self.services):
            try:
                self._stop_service(service, hosted, max(0.0, deadline - time.monotonic()))
            except Exception as exc:
                problems.append(f"{service.name}: {type(exc).__name__}: {exc}")
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._loop_thread.join(max(0.0, deadline - time.monotonic()))
            if self._loop_thread.is_alive():
                problems.append("asyncio services still running")
            else:
                self._loop.close()
        for name, lane in self.lanes.items():
            if not lane.join(max(0.0, deadline - time.monotonic())):
                problems.append(f"lane {name} still running")
        listener = self._listener
        if listener is not None and hasattr(listener, "stop"):
            listener.stop(max(0.0, deadline - time.monotonic()))
        if self._maintenance is not None:
            self._maintenance.join(max(0.0, deadline - time.monotonic()))
        try:
            self.instances.deregister(self.instance_id)
        except Exception:
            self.logger.warning("Background runner could not remove its instance row.", exc_info=True)
        if problems:
            raise TimeoutError("Background runner stop: " + "; ".join(problems))
