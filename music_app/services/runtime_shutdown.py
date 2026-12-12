from __future__ import annotations

import threading
import weakref
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures.thread import _worker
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
    from music_app.services.state import _CACHE_LOCK, cancel_background_refresh_for_state

    for cancel in (
        lambda: cancel_background_refresh_for_state(library_state),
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
