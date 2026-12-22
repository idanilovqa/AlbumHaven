"""The launcher's side of the background worker: start it beside web, restart it, stop it with web.

A launcher (production `browse.py`, the sandbox launchers) that runs web in `worker` mode calls
`start_worker_supervisor(...)` before serving and `stop()` after. The supervisor:

* starts `python -m music_app.worker` with the launcher's environment, in its own console process group;
* on Windows puts it in a Job Object with KILL_ON_JOB_CLOSE, so the worker never outlives the launcher
  (a crash or a Task Scheduler stop of the launcher ends both, and one deploy swaps one commit for both);
* restarts it when it exits, after 1, 5, 30, then 60 s (the delay resets after 10 minutes of running);
* stops it with CTRL_BREAK (SIGTERM elsewhere) and kills it if it has not exited within 35 s.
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

RESTART_DELAYS = (1.0, 5.0, 30.0, 60.0)
HEALTHY_RUN_SECONDS = 600.0
STOP_GRACE_SECONDS = 35.0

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
    ):
        self._command = list(command) if command is not None else [
            python, "-m", "music_app.worker", *(["--roles", roles] if roles else []), *extra_arguments,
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
            self._command, cwd=str(self._source), env=self._environment, stdin=subprocess.DEVNULL,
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
            started = time.monotonic()
            self._logger.info("Background worker started pid=%s command=%s", self._process.pid, " ".join(self._command[1:]))
            while self._process.poll() is None:
                if self._stop.wait(1.0):
                    return
            code = self._process.returncode
            failures = 0 if time.monotonic() - started >= HEALTHY_RUN_SECONDS else failures + 1
            delay = RESTART_DELAYS[min(max(failures, 1), len(RESTART_DELAYS)) - 1]
            self._logger.warning("Background worker pid=%s exited code=%s; restarting in %.0f s.",
                                 self._process.pid, code, delay)
            if self._stop.wait(delay):
                return

    def stop(self, *, timeout_seconds: float = STOP_GRACE_SECONDS) -> int | None:
        """Asks the worker to stop at its next batch boundary; kills it after the grace."""
        with self._lock:
            self._stop.set()
            process = self._process
        if process is None or process.poll() is not None:
            self._thread.join(5)
            self._close_logs()
            return None if process is None else process.returncode
        try:
            if sys.platform == "win32":
                import signal

                process.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                process.terminate()
            return process.wait(timeout_seconds)
        except subprocess.TimeoutExpired:
            self._logger.error("Background worker pid=%s did not stop within %.0f s; killing it.", process.pid, timeout_seconds)
            process.kill()
            return process.wait(30)
        finally:
            self._thread.join(5)
            self._close_logs()


def start_worker_supervisor(config: Mapping[str, object], *, source: Path, **options) -> WorkerSupervisor | None:
    """Starts the worker beside web when web runs in `worker` mode; None in `inprocess` mode."""
    from music_app.worker import background_mode, worker_roles

    if background_mode(config) != "worker":
        return None
    return WorkerSupervisor(source=source, roles=",".join(worker_roles(config)), **options).start()
