from __future__ import annotations

import gc
import threading
import weakref
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures.thread import _worker
from queue import SimpleQueue
from threading import Lock


_EXECUTOR_REGISTRY_LOCK = Lock()
_REGISTERED_EXECUTORS: list[ThreadPoolExecutor] = []
_RUNTIME_SHUTDOWN_LOCK = Lock()
_RUNTIME_SHUTDOWN_REQUESTED = False


class DaemonThreadPoolExecutor(ThreadPoolExecutor):
    """ThreadPoolExecutor variant whose worker threads do not block process exit."""

    def _adjust_thread_count(self) -> None:
        if self._idle_semaphore.acquire(timeout=0):
            return

        def weakref_cb(_ref, queue=self._work_queue):
            queue.put(None)

        num_threads = len(self._threads)
        if num_threads >= self._max_workers:
            return

        thread_name = "%s_%d" % (self._thread_name_prefix or self, num_threads)
        worker_args: tuple[object, ...]
        if hasattr(self, "_create_worker_context"):
            worker_args = (
                weakref.ref(self, weakref_cb),
                self._create_worker_context(),
                self._work_queue,
            )
        else:
            worker_args = (
                weakref.ref(self, weakref_cb),
                self._work_queue,
                getattr(self, "_initializer", None),
                getattr(self, "_initargs", ()),
            )
        worker_thread = threading.Thread(
            name=thread_name,
            target=_worker,
            args=worker_args,
        )
        worker_thread.daemon = True
        worker_thread.start()
        self._threads.add(worker_thread)

    def reopen(self) -> None:
        """Takes tasks again after a shutdown whose workers have all ended (`reopen_runtime`)."""
        with self._shutdown_lock:
            if not self._shutdown:
                return
            if any(thread.is_alive() for thread in self._threads):
                raise RuntimeError(f"{self._thread_name_prefix} still has running workers.")
            self._work_queue = SimpleQueue()
            self._idle_semaphore = threading.Semaphore(0)
            self._threads = set()
            self._broken = False
            self._shutdown = False


def create_daemon_executor(*, max_workers: int, thread_name_prefix: str) -> DaemonThreadPoolExecutor:
    executor = DaemonThreadPoolExecutor(
        max_workers=max_workers,
        thread_name_prefix=thread_name_prefix,
    )
    with _EXECUTOR_REGISTRY_LOCK:
        _REGISTERED_EXECUTORS.append(executor)
    return executor


def drain_executor(executor: ThreadPoolExecutor, timeout: float) -> None:
    """Returns once every task queued on `executor` before the call has finished: one barrier
    task per worker can only all start after the earlier tasks end. A shut-down executor takes no
    new task, so its worker threads, which end once its queue is empty, are waited for instead."""
    if getattr(executor, "_shutdown", False):
        for thread in tuple(getattr(executor, "_threads", ())):
            thread.join(timeout)
            if thread.is_alive():
                raise TimeoutError(f"{thread.name} was still running after {timeout:g} s.")
        return
    workers = int(getattr(executor, "_max_workers", 1) or 1)
    barrier = threading.Barrier(workers + 1)
    futures = [executor.submit(barrier.wait, timeout) for _ in range(workers)]
    barrier.wait(timeout)
    for future in futures:
        future.result(timeout)


def drain_registered_executors(*, timeout: float, rounds: int = 2) -> int:
    """Drains every registered executor, `rounds` times, since a task may queue work on another
    executor. Returns how many executors were drained."""
    with _EXECUTOR_REGISTRY_LOCK:
        executors = list(_REGISTERED_EXECUTORS)
    for _round in range(rounds):
        for executor in executors:
            drain_executor(executor, timeout)
    return len(executors)


def shutdown_registered_executors(*, wait: bool = False, cancel_futures: bool = True) -> None:
    with _EXECUTOR_REGISTRY_LOCK:
        executors = list(_REGISTERED_EXECUTORS)

    for executor in executors:
        try:
            executor.shutdown(wait=wait, cancel_futures=cancel_futures)
        except TypeError:
            executor.shutdown(wait=wait)
        except Exception:
            continue


def _request_runtime_shutdown_for_state(library_state: dict[str, object]) -> None:
    from music_app.services.cover_refresh_runtime import cancel_cover_refresh
    from music_app.services.library_scan_job import SCAN_RUNS_IN_WORKER_KEY
    from music_app.services.state import _CACHE_LOCK, cancel_background_refresh_for_state

    for cancel in (
        # A scan in the worker outlives web's restart: the worker stops it only when it stops itself.
        (lambda: None) if library_state.get(SCAN_RUNS_IN_WORKER_KEY) is not None
        else (lambda: cancel_background_refresh_for_state(library_state)),
        lambda: cancel_cover_refresh(lambda: library_state, cache_lock=_CACHE_LOCK),
    ):
        try:
            cancel()
        except Exception:
            continue

    library_state["relations_in_progress"] = False
    library_state["relations_phase"] = "Idle"


def runtime_shutdown_requested() -> bool:
    """Whether shutdown began: a long background job stops at its next batch."""
    with _RUNTIME_SHUTDOWN_LOCK:
        return _RUNTIME_SHUTDOWN_REQUESTED


def request_runtime_shutdown(app=None) -> bool:
    global _RUNTIME_SHUTDOWN_REQUESTED

    with _RUNTIME_SHUTDOWN_LOCK:
        if _RUNTIME_SHUTDOWN_REQUESTED:
            return False
        _RUNTIME_SHUTDOWN_REQUESTED = True

    if app is not None:
        try:
            library_state = app.library_state
            _request_runtime_shutdown_for_state(library_state)
        except Exception:
            pass

    shutdown_registered_executors(wait=False, cancel_futures=True)
    return True


def reopen_runtime() -> int:
    """Undoes `request_runtime_shutdown` once the stopped app's workers have ended, so the process
    can serve a new app. A production process never calls it: it stops once, at exit.

    Reopens the shut-down executors something still holds (a module's own executor) and forgets
    those only the stopped app held, so the next app's start registers its own. Returns how many
    it reopened."""
    global _RUNTIME_SHUTDOWN_REQUESTED
    with _EXECUTOR_REGISTRY_LOCK:
        closed = [weakref.ref(executor) for executor in _REGISTERED_EXECUTORS if executor._shutdown]
        _REGISTERED_EXECUTORS[:] = [executor for executor in _REGISTERED_EXECUTORS if not executor._shutdown]
    gc.collect()
    held = [executor for executor in (reference() for reference in closed) if executor is not None]
    for executor in held:
        executor.reopen()
    with _EXECUTOR_REGISTRY_LOCK:
        _REGISTERED_EXECUTORS.extend(held)
    with _RUNTIME_SHUTDOWN_LOCK:
        _RUNTIME_SHUTDOWN_REQUESTED = False
    return len(held)
