"""Diagnosis on a trial branch, never part of the app: times the steps of a library scan, how long the publication lock is
held, how many names each read of the published aliases asks for, and the process's memory. The lines hold numbers, step
names, the lock's caller names and the names of indexes only."""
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
_held: dict[int, tuple[float, float, str]] = {}  # by connection: held since, waited ms, who asked
_asked: dict[int, dict[str, list[float]]] = {}  # by connection with the lock: the statements' number and ms
LONG_HOLD_MS = 300


def asked_by() -> str:
    """The app's function that sent a statement, past the ones that only pass statements on."""
    frame = sys._getframe(2)
    while frame is not None:
        name, file = frame.f_code.co_name, frame.f_code.co_filename.replace("\\", "/")
        if "/music_app/" in file and "/postgres_connections.py" not in file and not name.startswith(("_execute_", "<")):
            return f"{file.rsplit('/', 1)[1][:-3]}.{name}:{frame.f_lineno}"
        frame = frame.f_back
    return "test"


def target(query) -> str:
    """What a statement does, by the names of its tables or functions alone."""
    text = query if isinstance(query, str) else str(query)
    for pattern in (r"\b(insert into|update|delete from|merge into)\s+(library\.\w+)", r"\b(from|select)\s+(library\.\w+)"):
        found = re.search(pattern, text, re.I)
        if found:
            return f"{found[1].lower()} {found[2]}"
    return "other"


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

    execute = psycopg.Cursor.execute

    def ended(connection) -> None:
        lock = _held.pop(id(connection), None)
        if lock is not None:
            held = (perf_counter() - lock[0]) * 1000
            asked = _asked.pop(id(connection), {})
            _write(lock=lock[2], wait_ms=round(lock[1], 1), held_ms=round(held, 1))
            if held > LONG_HOLD_MS:
                longest = sorted(asked.items(), key=lambda item: -item[1][1])[:12]
                _write(long_hold=lock[2], held=round(held, 1), in_statements=round(sum(ms for _, ms in asked.values()), 1),
                       statements=[[name, number, round(ms, 1)] for name, (number, ms) in longest])

    def measured(self, query, *arguments, **options):
        text = query if isinstance(query, str) else ""
        if _LOCK_TEXT not in text or "pg_try_" in text:  # a refused try holds nothing
            if id(self.connection) not in _held:
                return execute(self, query, *arguments, **options)
            started = perf_counter()
            try:
                return execute(self, query, *arguments, **options)
            finally:
                entry = _asked.setdefault(id(self.connection), {}).setdefault(f"{asked_by()} | {target(query)}", [0, 0.0])
                entry[0] += 1
                entry[1] += (perf_counter() - started) * 1000
        started = perf_counter()
        result = execute(self, query, *arguments, **options)
        caller = re.search(r"/\* ([a-z_ ]+) \*/", text)
        _held.setdefault(id(self.connection), (
            perf_counter(), (perf_counter() - started) * 1000, (caller[1] if caller else "unnamed") + (", shared" if "_shared(" in text else "")))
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


def _watch_the_aliases() -> None:
    from music_app.services import scoped_relation_projection, version_link_albums_postgres

    original = scoped_relation_projection.published_aliases

    class Recorded:
        def __init__(self, connection):
            self.connection, self.asked = connection, None

        def execute(self, query, parameters, **options):
            self.asked = query, parameters
            return self.connection.execute(query, parameters, **options)

    def measured(connection, library_id, names):
        recorded = Recorded(connection)
        raw = getattr(connection, "_connection", connection)
        started = perf_counter()
        found = original(recorded, library_id, names)
        ms = round((perf_counter() - started) * 1000, 2)
        lock = _held.get(id(raw))
        plan = {}
        # The app never lets the server keep this read's plan (prepare=False), so planning it again shows the one it had.
        # A lock held here is held longer by explain_ms, to be taken off its hold.
        if ms > 50 and recorded.asked:
            asked = perf_counter()
            rows = connection.execute("explain " + recorded.asked[0], recorded.asked[1], prepare=False).fetchall()
            text = " ".join(str(next(iter(row.values()))) for row in rows)
            plan = {"plan": re.findall(r"(?:Index (?:Only )?Scan using|Bitmap Index Scan on|Seq Scan on) \w+", text),
                    "explain_ms": round((perf_counter() - asked) * 1000, 2)}
        _write(aliases=len(names), found=len(found), ms=ms, caller=sys._getframe(1).f_code.co_name,
               lock=None if lock is None else lock[2], **plan)
        return found

    scoped_relation_projection.published_aliases = measured
    version_link_albums_postgres.published_aliases = measured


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
    folder = os.environ.get(FOLDER_ENV) or Path(__file__).resolve().parents[3] / "test-results/regression-gates/alias-probe"
    if sys.platform != "win32" or os.environ.get("GITHUB_ACTIONS") != "true" or _output is not None:
        return
    Path(folder).mkdir(parents=True, exist_ok=True)
    _output = open(Path(folder) / f"{process}-{os.getpid()}.jsonl", "a", encoding="utf-8")
    _watch_the_lock()
    _watch_the_aliases()
    _watch_the_steps()
    threading.Thread(target=_watch_the_memory, daemon=True, name="scan-probe-memory").start()
