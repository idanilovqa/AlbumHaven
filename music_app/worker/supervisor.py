"""The launcher's side of the background worker: start it beside web, restart it, stop it with web.

A launcher (production `browse.py`, the sandbox launchers) that runs web in `worker` mode calls
`start_worker_supervisor(...)` before serving and `stop()` after. The supervisor:

* starts `python -m music_app.worker` with the launcher's environment, in its own console process group;
* on Windows puts it in a Job Object with KILL_ON_JOB_CLOSE, so the worker never outlives the launcher
  (a crash or a Task Scheduler stop of the launcher ends both, and one deploy swaps one commit for both);
* restarts it when it exits, after 1, 5, 30, then 60 s (the delay resets after 10 minutes of running);
* stops it by closing its stdin pipe, which needs no console (production runs the launcher under pythonw.exe,
  where CTRL_BREAK cannot be sent), plus SIGTERM outside Windows, and kills it if it has not exited within 15 s;
  the worker's own stop takes at most 12 s (lanes hand back their leases);
* with its watchdog (owner Q34, 2026-12-21), restarts the worker only when the worker's library watcher reports it
  cannot recover (what /health answers 503 `library_watcher` for) at three checks in a row one minute apart, after
  checking the pid is still the worker it started (command line and OS start time). It then waits 5, 15 and 60
  minutes between restarts and makes at most 3 in 6 hours; past that it logs an alert once and leaves /health to
  report the watcher, so the external health watchdog restarts the whole service as before.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
import time
from collections.abc import Mapping, Sequence
from pathlib import Path

from music_app.services.foreground_requests import share_with_worker

RESTART_DELAYS = (1.0, 5.0, 30.0, 60.0)
HEALTHY_RUN_SECONDS = 600.0
STOP_GRACE_SECONDS = 15.0
WATCHDOG_CHECK_SECONDS = 60.0
WATCHDOG_FAILED_CHECKS = 3
WATCHDOG_BACKOFF_SECONDS = (300.0, 900.0, 3600.0)
WATCHDOG_WINDOW_SECONDS = 6 * 3600.0
WATCHDOG_MAX_RESTARTS = 3
WORKER_COMMAND_MARKER = "-m music_app.worker"

# The running launcher's watchdog; /health asks it whether it still owns the watcher's recovery.
_active_watchdog: "WorkerWatchdog | None" = None

_LOGGER = logging.getLogger("music_app.worker.supervisor")


class _KillOnCloseJob:
    """A Windows Job Object that kills its processes when the last handle (this launcher's) closes."""

    def __init__(self):
        import ctypes
        from ctypes import wintypes

        class _BasicLimits(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD),
            ]

        class _IoCounters(ctypes.Structure):
            _fields_ = [(name, ctypes.c_uint64) for name in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
            )]

        class _ExtendedLimits(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _BasicLimits), ("IoInfo", _IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.OpenProcess.restype = wintypes.HANDLE
        self._kernel32 = kernel32
        self._handle = kernel32.CreateJobObjectW(None, None)
        if not self._handle:
            raise OSError(ctypes.get_last_error(), "CreateJobObjectW failed")
        limits = _ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = 0x00002000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel32.SetInformationJobObject(self._handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            raise OSError(ctypes.get_last_error(), "SetInformationJobObject failed")

    def assign(self, pid: int) -> None:
        process = self._kernel32.OpenProcess(0x0001 | 0x0100, False, pid)  # PROCESS_TERMINATE | SET_QUOTA
        if not process:
            raise OSError("OpenProcess failed")
        try:
            if not self._kernel32.AssignProcessToJobObject(self._handle, process):
                raise OSError("AssignProcessToJobObject failed")
        finally:
            self._kernel32.CloseHandle(process)


class WorkerWatchdog:
    """Decides when the worker is restarted because its library watcher cannot recover. `needs_restart(pid)` says
    whether that worker's watcher asks for a restart (None when unknown: no fresh row yet, or no database), and
    `restart()` restarts it, False when it refused (the pid was no longer the worker)."""

    def __init__(self, *, needs_restart, restart, logger: logging.Logger, clock=time.monotonic):
        self._needs_restart = needs_restart
        self._restart = restart
        self._logger = logger
        self._clock = clock
        self._failed_checks = 0
        self._restarts: list[float] = []
        self._next_restart_at = 0.0
        self._alerted = False

    @property
    def owns_recovery(self) -> bool:
        """False once it gave up; /health then reports the watcher."""
        return not self._alerted

    def check(self, pid: int) -> None:
        try:
            failing = self._needs_restart(pid)
        except Exception:
            self._logger.warning("Background worker watchdog could not read the worker's watcher.", exc_info=True)
            return
        if failing is None:
            return
        if not failing:
            self._failed_checks = 0
            self._alerted = False
            return
        self._failed_checks += 1
        if self._failed_checks < WATCHDOG_FAILED_CHECKS:
            return
        now = self._clock()
        self._restarts = [at for at in self._restarts if now - at < WATCHDOG_WINDOW_SECONDS]
        if len(self._restarts) >= WATCHDOG_MAX_RESTARTS:
            if not self._alerted:
                self._alerted = True
                self._logger.error(
                    "The background worker's library watcher still cannot recover after %s restarts in %.0f hours; "
                    "/health reports it now.", len(self._restarts), WATCHDOG_WINDOW_SECONDS / 3600,
                )
            return
        if now < self._next_restart_at:
            return
        self._logger.warning("Background worker pid=%s: its library watcher cannot recover; restarting the worker.", pid)
        if not self._restart():
            return
        self._restarts.append(now)
        self._failed_checks = 0
        self._alerted = False
        self._next_restart_at = now + WATCHDOG_BACKOFF_SECONDS[
            min(len(self._restarts), len(WATCHDOG_BACKOFF_SECONDS)) - 1
        ]


class WorkerSupervisor:
    def __init__(
        self,
        *,
        source: Path,
        python: str = sys.executable,
        roles: str | None = None,
        environment: Mapping[str, str] | None = None,
        stdout_path: Path | None = None,
        stderr_path: Path | None = None,
        extra_arguments: Sequence[str] = (),
        command: Sequence[str] | None = None,
        logger: logging.Logger | None = None,
        needs_restart=None,
        identity_marker: str = WORKER_COMMAND_MARKER,
    ):
        # Every start of the worker follows the same byte of this server's memory (foreground_requests).
        requests = share_with_worker()
        self._command = list(command) if command is not None else [
            python, "-m", "music_app.worker", "--stop-when-stdin-closes", *(["--roles", roles] if roles else []),
            *(["--follow-requests", requests] if requests else []), *extra_arguments,
        ]
        self._source = Path(source)
        self._environment = dict(os.environ if environment is None else environment)
        self._stdout_path = stdout_path
        self._stderr_path = stderr_path
        self._logger = logger or _LOGGER
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._process: subprocess.Popen | None = None
        self._job = _KillOnCloseJob() if sys.platform == "win32" else None
        self._thread = threading.Thread(target=self._supervise, name="albumhaven-worker-supervisor", daemon=True)
        self.starts = 0
        self._identity_marker = identity_marker
        self._process_started_at = None
        self.watchdog = None if needs_restart is None else WorkerWatchdog(
            needs_restart=needs_restart, restart=self._restart_worker, logger=self._logger,
        )

    @property
    def pid(self) -> int | None:
        process = self._process
        return process.pid if process is not None and process.poll() is None else None

    def start(self) -> "WorkerSupervisor":
        # The log files stay open for the supervisor's life; every restart appends to them.
        self._stdout = open(self._stdout_path, "ab") if self._stdout_path else subprocess.DEVNULL
        self._stderr = open(self._stderr_path, "ab") if self._stderr_path else subprocess.DEVNULL
        self._thread.start()
        return self

    def _close_logs(self) -> None:
        for handle in (getattr(self, "_stdout", None), getattr(self, "_stderr", None)):
            if handle not in (None, subprocess.DEVNULL):
                handle.close()

    def _spawn(self) -> subprocess.Popen:
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
        process = subprocess.Popen(
            self._command, cwd=str(self._source), env=self._environment, stdin=subprocess.PIPE,
            stdout=self._stdout, stderr=self._stderr, creationflags=flags,
        )
        if self._job is not None:
            try:
                self._job.assign(process.pid)
            except OSError:
                self._logger.exception("Background worker pid=%s could not join the launcher's job.", process.pid)
        return process

    def _supervise(self) -> None:
        failures = 0
        while not self._stop.is_set():
            with self._lock:
                if self._stop.is_set():
                    return
                self._process = self._spawn()
                self.starts += 1
                self._process_started_at = _started_at(self._process.pid)
            started = time.monotonic()
            self._logger.info("Background worker started pid=%s command=%s", self._process.pid, " ".join(self._command[1:]))
            next_check = started + WATCHDOG_CHECK_SECONDS
            while self._process.poll() is None:
                if self._stop.wait(1.0 if self.watchdog is None else min(1.0, WATCHDOG_CHECK_SECONDS)):
                    return
                if self.watchdog is not None and time.monotonic() >= next_check:
                    next_check = time.monotonic() + WATCHDOG_CHECK_SECONDS
                    self.watchdog.check(self._process.pid)
            code = self._process.returncode
            if self._process.stdin is not None:
                self._process.stdin.close()  # the exited worker's stop channel; each start has its own
            failures = 0 if time.monotonic() - started >= HEALTHY_RUN_SECONDS else failures + 1
            delay = RESTART_DELAYS[min(max(failures, 1), len(RESTART_DELAYS)) - 1]
            self._logger.warning("Background worker pid=%s exited code=%s; restarting in %.0f s.",
                                 self._process.pid, code, delay)
            if self._stop.wait(delay):
                return

    def _restart_worker(self) -> bool:
        """Stops the running worker (its stdin closed, then a kill after the grace) for the loop to start a new one;
        False, without touching it, when its pid no longer shows the command line and start time it started with,
        or once a stop has begun (a deploy or service stop owns the worker from then on)."""
        from music_app.worker.process_identity import process_identity, same_process

        process = self._process
        if self._stop.is_set() or process is None or process.poll() is not None:
            return False
        identity = process_identity(process.pid)
        if (
            identity is None
            or self._identity_marker not in " ".join(identity.command_line.split())
            or not same_process(process.pid, self._process_started_at)
            or self._process_started_at is None
        ):
            self._logger.error("Background worker pid=%s is not its worker any more; not restarting it.", process.pid)
            return False
        self._signal_stop(process)
        return True

    def _ask_to_stop(self, process: subprocess.Popen) -> None:
        """Closes the worker's stdin, its stop channel. Never CTRL_BREAK: it needs a console both processes share,
        which a launcher under pythonw.exe does not have, and there `os.kill` falls back to TerminateProcess,
        killing the worker at once. Elsewhere SIGTERM is sent as well."""
        if process.stdin is not None:
            try:
                process.stdin.close()
            except OSError:
                self._logger.warning("Background worker pid=%s: its stdin could not be closed.", process.pid)
        if sys.platform != "win32":
            process.terminate()

    def _signal_stop(self, process: subprocess.Popen, timeout_seconds: float = STOP_GRACE_SECONDS) -> int | None:
        try:
            self._ask_to_stop(process)
            return process.wait(timeout_seconds)
        except subprocess.TimeoutExpired:
            self._logger.error("Background worker pid=%s did not stop within %.0f s; killing it.", process.pid, timeout_seconds)
            process.kill()
            return process.wait(30)

    def stop(self, *, timeout_seconds: float = STOP_GRACE_SECONDS) -> int | None:
        """Asks the worker to stop at its next batch boundary; kills it after the grace."""
        global _active_watchdog
        if _active_watchdog is not None and _active_watchdog is self.watchdog:
            _active_watchdog = None
        with self._lock:
            self._stop.set()
            process = self._process
        if process is None or process.poll() is not None:
            self._thread.join(5)
            self._close_logs()
            return None if process is None else process.returncode
        try:
            return self._signal_stop(process, timeout_seconds)
        finally:
            self._thread.join(5)
            self._close_logs()


def start_worker_supervisor(config: Mapping[str, object], *, source: Path, **options) -> WorkerSupervisor | None:
    """Starts the worker beside web when web runs in `worker` mode; None in `inprocess` mode."""
    from music_app.worker import background_mode, worker_roles

    global _active_watchdog
    from music_app.worker.status import worker_watch_requires_restart

    if background_mode(config) != "worker":
        return None
    options.setdefault("needs_restart", lambda pid: worker_watch_requires_restart(config, pid))
    supervisor = WorkerSupervisor(source=source, roles=",".join(worker_roles(config)), **options).start()
    _active_watchdog = supervisor.watchdog
    return supervisor


def _started_at(pid: int):
    from music_app.worker.process_identity import process_identity

    identity = process_identity(pid)
    return identity.started_at if identity is not None else None
