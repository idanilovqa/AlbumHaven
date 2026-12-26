"""Who has the processors during a performance attempt: every 100 ms, the processor time of each process.

A diagnosis beside scripts/ci/late-wakes.cjs (its part "cpu"); nothing is judged by it. Windows only: one system call
lists every process with its processor cycles, the guarded ones included. It starts once the app has started, whose
watcher file names the app's process. At most every 250 ms it also lists the database's sessions: the state, the first
words of the running or last statement without any quoted text, and the client process.

    python processor_time.py <folder>     writes <folder>/cpu-1.jsonl until it is stopped or its parent is gone
"""
from __future__ import annotations

import ctypes
import json
import os
import struct
import sys
import threading
import time
from pathlib import Path

INTERVAL_SECONDS = 0.1
STATEMENTS_SECONDS = 0.25
_PROCESS_INFORMATION = 5
_LENGTH_MISMATCH = 0xC0000004
_AF_INET = 2
_TCP_TABLE_OWNER_PID_ALL = 5

STATEMENTS_SQL = r"""
    select pid, leader_pid, client_port, backend_type, state, left(md5(left(query, 1000)), 12) as statement,
           left(regexp_replace(regexp_replace(query, '''[^'']*(''|$)', '?', 'g'), '\s+', ' ', 'g'), 80) as words
    from pg_stat_activity
    where pid <> pg_backend_pid()
"""


class ProcessTimes:
    """{pid: (cycles, processor ms, name, parent pid)} of every process; pid 0 is the idle time."""

    def __init__(self) -> None:
        self._query = ctypes.WinDLL("ntdll").NtQuerySystemInformation
        self._query.restype = ctypes.c_ulong
        self._buffer = ctypes.create_string_buffer(1 << 20)

    def read(self) -> dict[int, tuple[int, float, str, int]]:
        needed = ctypes.c_ulong()
        while (status := self._query(
            _PROCESS_INFORMATION, self._buffer, ctypes.c_ulong(len(self._buffer)), ctypes.byref(needed),
        )) == _LENGTH_MISMATCH:
            self._buffer = ctypes.create_string_buffer(needed.value + (1 << 18))
        if status:
            raise OSError(f"NtQuerySystemInformation failed: {status:#x}")
        found, at = {}, 0
        while True:
            # SYSTEM_PROCESS_INFORMATION, 64 bit: cycles, start, user and kernel time, then the name, the pid, the parent.
            cycles, _created, user, kernel, length, _maximum, name, _priority, pid, parent = struct.unpack_from(
                "<QqqqHH4xQi4xQQ", self._buffer, at + 24)
            found[pid] = (cycles, (user + kernel) / 1e4, ctypes.wstring_at(name, length // 2) if name else "", parent)
            step = struct.unpack_from("<I", self._buffer, at)[0]
            if not step:
                return found
            at += step


def port_owners() -> dict[int, int]:
    """{local port: pid} of this machine's IPv4 connections."""
    table = ctypes.WinDLL("iphlpapi").GetExtendedTcpTable
    size = ctypes.c_ulong(1 << 16)
    while True:
        buffer = ctypes.create_string_buffer(size.value)
        status = table(buffer, ctypes.byref(size), False, _AF_INET, _TCP_TABLE_OWNER_PID_ALL, 0)
        if status == 0:
            break
        if status != 122:  # too small a buffer: size now says how much is needed
            return {}
    rows = struct.unpack_from("<I", buffer)[0]
    owners = {}
    for row in range(rows):
        _state, _address, port, _remote, _remote_port, pid = struct.unpack_from("<6I", buffer, 4 + row * 24)
        owners[int.from_bytes(struct.pack("<H", port & 0xFFFF), "big")] = pid
    return owners


def _watch_statements(write) -> None:
    """Its own connection; one that fails is noted by its error's class and ends this part alone."""
    try:
        import psycopg

        clients: dict[int, int] = {}
        with psycopg.connect(os.environ["DATABASE_APP_URL"], autocommit=True, connect_timeout=5) as connection:
            while True:
                began = time.perf_counter()
                at = round(time.time() * 1000)
                rows = connection.execute(STATEMENTS_SQL).fetchall()
                ports = {row[2] for row in rows if row[2] and row[2] > 0}
                if ports - clients.keys():
                    clients = port_owners()
                write({"at": at, "statements": [
                    [pid, leader, clients.get(port), kind, state, statement, words]
                    for pid, leader, port, kind, state, statement, words in rows
                ]})
                time.sleep(max(0.05, STATEMENTS_SECONDS - (time.perf_counter() - began)))
    except Exception as error:  # noqa: BLE001 -- a diagnosis never ends the attempt
        write({"statementsEnded": type(error).__name__})


def _app_started(folder: Path, times: ProcessTimes, parent: int) -> int:
    while parent in times.read():
        for file in folder.glob("app-*.jsonl"):
            return int(file.stem.removeprefix("app-"))
        time.sleep(STATEMENTS_SECONDS)
    raise SystemExit(0)


def watch(folder: Path) -> None:
    lock = threading.Lock()
    times, parent = ProcessTimes(), os.getppid()
    with (folder / "cpu-1.jsonl").open("w", encoding="utf-8", buffering=1) as kept:
        def write(line: dict) -> None:
            with lock:
                kept.write(json.dumps(line, separators=(",", ":")) + "\n")

        app = _app_started(folder, times, parent)
        write({"startedAt": round(time.time() * 1000), "app": app, "sampler": os.getpid(), "processors": os.cpu_count()})
        threading.Thread(target=_watch_statements, args=(write,), daemon=True, name="statements").start()
        before: dict[int, tuple[int, float, str, int]] = {}
        named: set[tuple[int, str]] = set()
        due = time.perf_counter()
        while not before or parent in before:
            at, now = round(time.time() * 1000), times.read()
            fresh = {pid: [name, parent] for pid, (_c, _ms, name, parent) in now.items() if (pid, name) not in named}
            if fresh:
                named.update((pid, name) for pid, (name, _parent) in fresh.items())
                write({"at": at, "processes": fresh})
            if before:
                # Thousands of cycles and processor ms since the last sample. A process that is new counts from its
                # start; one that began and ended between two samples is missing here, and so in the sum.
                used = {}
                for pid, (cycles, ms, name, _parent) in now.items():
                    earlier = before.get(pid)
                    if earlier is None or earlier[2] != name:
                        earlier = (0, 0.0)
                    if cycles > earlier[0]:
                        used[pid] = [(cycles - earlier[0]) // 1000, round(ms - earlier[1], 1)]
                write({"at": at, "used": used})
            before = now
            due = max(due + INTERVAL_SECONDS, time.perf_counter())
            time.sleep(max(0.0, due - time.perf_counter()))


if __name__ == "__main__":
    watch(Path(sys.argv[1]))
