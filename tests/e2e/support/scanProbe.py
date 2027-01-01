"""Diagnosis on a trial branch, never part of the app: times the steps of a library scan, how long the publication lock is
held, and the process's memory. The lines hold numbers, step names and the lock's caller names only."""
from __future__ import annotations

import functools
import json
import os
import re
import sys
import threading
import time
from pathlib import Path
from time import perf_counter

FOLDER_ENV = "ALBUM_HAVEN_SCAN_PROBE"
_LOCK_TEXT = "hashtext('album-haven:local-inventory-publication')"
_write_lock = threading.Lock()
_output = None


def _write(**line) -> None:
    with _write_lock:
        _output.write(json.dumps({"at": round(time.time(), 3), **line}, separators=(",", ":")) + "\n")
        _output.flush()


def _timed(owner, name: str, step: str, detail=lambda *_arguments, **_options: {}) -> None:
    original = getattr(owner, name)

    @functools.wraps(original)
    def run(*arguments, **options):
        started = perf_counter()
        try:
            return original(*arguments, **options)
        finally:
            _write(step=step, seconds=round(perf_counter() - started, 3), **detail(*arguments, **options))

    setattr(owner, name, run)


def _watch_the_lock() -> None:
    import psycopg

    held: dict[int, tuple[float, float, str]] = {}
    execute = psycopg.Cursor.execute

    def ended(connection) -> None:
        lock = held.pop(id(connection), None)
        if lock is not None:
            _write(lock=lock[2], wait_ms=round(lock[1], 1), held_ms=round((perf_counter() - lock[0]) * 1000, 1))

    def measured(self, query, *arguments, **options):
        text = query if isinstance(query, str) else ""
        if _LOCK_TEXT not in text or "_shared(" in text or "pg_try_" in text:  # a refused try holds nothing
            return execute(self, query, *arguments, **options)
        started = perf_counter()
        result = execute(self, query, *arguments, **options)
        caller = re.search(r"/\* ([a-z_ ]+) \*/", text)
        held.setdefault(id(self.connection), (
            perf_counter(), (perf_counter() - started) * 1000, caller[1] if caller else "unnamed"))
        return result

    psycopg.Cursor.execute = measured
    for name in ("commit", "rollback", "close"):
        original = getattr(psycopg.Connection, name)

        def end(self, *arguments, _original=original, **options):
            try:
                return _original(self, *arguments, **options)
            finally:
                ended(self)

        setattr(psycopg.Connection, name, functools.wraps(original)(end))

    leave = psycopg.Transaction.__exit__

    def left(self, *arguments):
        try:
            return leave(self, *arguments)
        finally:
            if self.connection.info.transaction_status == psycopg.pq.TransactionStatus.IDLE:
                ended(self.connection)

    psycopg.Transaction.__exit__ = left


def _take_the_batch_size() -> None:
    """The size of each scan's batches comes from a file the test writes before it starts the scan."""
    from music_app.services.progressive_scan_publication import ProgressiveScanPublisher

    size, original = Path(os.environ[FOLDER_ENV]) / "batch-albums", ProgressiveScanPublisher.__init__

    @functools.wraps(original)
    def start(self, *arguments, **options):
        albums = int(size.read_text())
        original(self, *arguments, **{**options, "max_albums": albums})
        _write(batch_albums=albums)

    ProgressiveScanPublisher.__init__ = start


def _watch_the_memory() -> None:
    import ctypes
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
            (name, ctypes.c_size_t) for name in (
                "peak_working_set", "working_set", "peak_paged", "paged", "peak_nonpaged", "nonpaged",
                "pagefile", "peak_pagefile", "private")]

    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.K32GetProcessMemoryInfo.argtypes = (wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD)
    counters = Counters()
    counters.cb = ctypes.sizeof(counters)
    while True:
        if kernel32.K32GetProcessMemoryInfo(kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
            _write(memory_mb=round(counters.working_set / 2**20, 1), private_mb=round(counters.private / 2**20, 1))
        time.sleep(0.5)


def _watch_the_steps() -> None:
    from music_app.services import gallery_projection_postgres, library_indexing, scan_state, state
    from music_app.services.progressive_scan_publication import ProgressiveScanPublisher
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    _timed(state, "refresh_library_state", "whole scan")
    _timed(library_indexing, "_discover_music_files_with_stats", "look at the folders")
    _timed(library_indexing, "discover_cue_sources", "look for CUE sheets")
    _timed(library_indexing, "clear_ambiguous_folder_covers", "folder cover rules")
    _timed(scan_state, "build_albums_from_file_cache", "group into albums")
    _timed(ProgressiveScanPublisher, "_flush", "publish a batch",
           lambda _self, pending: {"files": sum(len(entries) for entries in pending.values())})
    _timed(PostgresScanCacheAdapter, "finish_quick_scan", "end of the scan in the database")
    _timed(PostgresScanCacheAdapter, "save_snapshot", "full publication")
    _timed(gallery_projection_postgres, "drain_journaled_relations", "relations and gallery by album")
    _timed(gallery_projection_postgres, "refresh_gallery_after_quick_scan", "gallery catch-up")
    for module in (library_indexing, scan_state):
        original = module.finish_scan_stage

        def finish(library_state, stage, *arguments, _original=original, **options):
            result = _original(library_state, stage, *arguments, **options)
            timing = (library_state.get("scan_stage_timings") or {}).get(stage) or {}
            _write(stage=stage, seconds=round(float(timing.get("elapsed_seconds") or 0), 3))
            return result

        module.finish_scan_stage = finish


def install(process: str) -> None:
    global _output
    folder = os.environ.get(FOLDER_ENV)
    if not folder or sys.platform != "win32" or os.environ.get("GITHUB_ACTIONS") != "true" or _output is not None:
        return
    _output = open(Path(folder) / f"{process}-{os.getpid()}.jsonl", "a", encoding="utf-8")
    _watch_the_lock()
    _watch_the_steps()
    _take_the_batch_size()
    threading.Thread(target=_watch_the_memory, daemon=True, name="scan-probe-memory").start()
