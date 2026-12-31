"""`python -m music_app.worker --roles scan,watch,...`: the background worker process.

The launcher starts it beside the web process, restarts it with back-off when it exits, and stops it by closing
its stdin (`--stop-when-stdin-closes`): production runs the launcher under pythonw.exe, which has no console, so
CTRL_BREAK cannot reach the worker there. CTRL_BREAK, Ctrl+C and SIGTERM still stop it. It runs at below-normal
CPU priority so presses keep the machine first.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import threading
from collections.abc import Callable


def _lower_priority(logger: logging.Logger) -> None:
    try:
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes

            below_normal = 0x00004000
            # Declared types: undeclared, the process pseudo-handle is passed as a 32-bit int and refused.
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.GetCurrentProcess.restype = wintypes.HANDLE
            kernel32.SetPriorityClass.argtypes = (wintypes.HANDLE, wintypes.DWORD)
            kernel32.SetPriorityClass.restype = wintypes.BOOL
            if not kernel32.SetPriorityClass(kernel32.GetCurrentProcess(), below_normal):
                logger.warning(
                    "Background worker could not lower its priority (Windows error %s).", ctypes.get_last_error(),
                )
        else:
            import os

            os.nice(5)
    except Exception:
        logger.warning("Background worker could not lower its priority.", exc_info=True)


def _take_stdin() -> int:
    """Moves the launcher's pipe off the standard input: returns a private, non-inheritable copy of it and points
    fd 0 and the Windows standard input handle at NUL. On Windows a child that inherits a synchronous pipe as its
    stdin calls GetFileType on it while its C runtime starts, which blocks while another thread has a read
    pending on that pipe; every child the worker starts without its own stdin (ffmpeg, a library's Popen) would
    hang until the worker stops. Children now inherit NUL."""
    private = os.dup(0)  # non-inheritable (PEP 446)
    null = os.open(os.devnull, os.O_RDONLY)
    try:
        os.dup2(null, 0)
    finally:
        os.close(null)
    if sys.platform == "win32":
        import msvcrt

        _set_standard_input_handle(msvcrt.get_osfhandle(0))
    return private


def _set_standard_input_handle(handle: int, kernel32=None) -> bool:
    """Points the Windows standard input handle at `handle`. A failure is logged and the start goes on."""
    import ctypes
    from ctypes import wintypes

    if kernel32 is None:
        # Declared types, so a handle of any size arrives whole.
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.SetStdHandle.argtypes = (wintypes.DWORD, wintypes.HANDLE)
        kernel32.SetStdHandle.restype = wintypes.BOOL
    std_input_handle = wintypes.DWORD(-10)
    if kernel32.SetStdHandle(std_input_handle, handle):
        return True
    logging.getLogger("music_app.worker").error(
        "Background worker could not move its standard input (Windows error %s): children it starts may inherit "
        "the launcher's pipe, and stopping the worker may then need the launcher's kill.", ctypes.get_last_error(),
    )
    return False


def _stop_when_stdin_closes(request_stop: Callable[[str], None]) -> threading.Thread:
    """Asks the worker to stop once its stdin pipe closes: the launcher closes it to stop the worker, and it
    closes by itself when the launcher dies. Needs no console, so it works under pythonw.exe. Call it before
    the worker starts any thread or child: it takes the pipe off the standard input first (`_take_stdin`)."""
    pipe = _take_stdin()

    def watch() -> None:
        try:
            while os.read(pipe, 4096):
                pass
        except OSError:
            pass
        finally:
            os.close(pipe)
        request_stop("stdin closed")

    thread = threading.Thread(target=watch, name="albumhaven-worker-stop-pipe", daemon=True)
    thread.start()
    return thread


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m music_app.worker", description=__doc__)
    parser.add_argument("--roles", default=None, help="Comma-separated lanes (default: ALBUM_HAVEN_WORKER_ROLES or all).")
    parser.add_argument("--normal-priority", action="store_true", help="Keep normal CPU priority.")
    parser.add_argument("--stop-when-stdin-closes", action="store_true",
                        help="Stop when stdin closes (the launcher's stop; needs no console).")
    parser.add_argument("--follow-requests", default=None, metavar="NAME",
                        help="The server's shared memory that says whether it is answering a request.")
    args = parser.parse_args(argv)

    logger = logging.getLogger("music_app.worker")
    stop = threading.Event()

    def request_stop(cause: str) -> None:
        logger.info("Background worker stop requested (%s).", cause)
        stop.set()

    if args.stop_when_stdin_closes:
        _stop_when_stdin_closes(request_stop)  # first: before anything starts a thread or a child

    if args.follow_requests:
        from music_app.services.foreground_requests import follow_server

        follow_server(args.follow_requests)

    from music_app import _create_asgi_runtime_state
    from music_app.worker import build_runner, parse_roles, worker_roles

    runtime = _create_asgi_runtime_state()
    from tests.e2e.support import scanProbe

    scanProbe.install("worker")
    roles = parse_roles(args.roles) if args.roles is not None else worker_roles(runtime.config)
    if not args.normal_priority:
        _lower_priority(logger)

    from music_app.services.problematic_index import NotReadyToServeError, refuse_to_serve_until_ready

    try:
        refuse_to_serve_until_ready(runtime.config)
    except NotReadyToServeError as refusal:
        logger.error("Background worker refuses to start: %s", refusal)
        return 3

    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda signum, _frame: request_stop(f"signal {signum}"))
    if stop.is_set():
        return 0  # stopped while it was getting ready: no runner to start

    runner = build_runner(runtime.config, mode="worker", roles=roles, logger=logger)
    runner.start()
    if "covers" in roles:
        from music_app.services.worker_library import announce_cover_state

        # Says at once that no cover run works here: web may still show the run of a worker that died.
        announce_cover_state(runtime.config, logger)
    try:
        while not stop.wait(1.0):
            pass
    finally:
        from music_app.services.worker_library import stop_worker_library

        try:
            runner.stop()  # a running scan hands its job back here, so it runs again at the next start
        except TimeoutError:
            logger.exception("Background worker did not stop cleanly; leases expire and are recovered.")
            return 1
        finally:
            stop_worker_library()  # cover runs, which no job holds, stop at their next check
    return 0


if __name__ == "__main__":
    sys.exit(main())
