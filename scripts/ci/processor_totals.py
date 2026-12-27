"""Processor totals of every process, read only when asked: the machine part of tests/e2e/helpers/slowAttemptRecord.js.

Windows only: one system call lists every process with the processor cycles it has used, the idle time as process 0.
Between two questions this program sleeps. It answers each line on stdin with one line, and ends with its stdin:

    read                             -> {"id": n}
    between <n> <m> <port> <runner>  -> {"wallMs", "processors", "machineMs", "idleMs", "byRole": {...}, "others": [...]}

The roles are the server (who listens on <port>), its worker processes, the database, the browser by process, the test
runner (<runner>) and this program. "others" names the largest programs beside them, on a GitHub runner only: anywhere
else they are somebody's own programs, and a record may end up in a public report. A process that ended in between is missing, and so is time the system spent on
interrupts, so the parts add up to a little less than the machine's time.
"""
from __future__ import annotations

import ctypes
import json
import os
import struct
import sys
import time
from collections import OrderedDict

KEPT_READINGS = 1000
KEPT_OTHERS = 3
_PROCESS_INFORMATION = 5
_LENGTH_MISMATCH = 0xC0000004
_AF_INET = 2
_TCP_TABLE_OWNER_PID_LISTENER = 3
_BUFFER_TOO_SMALL = 122

# pid -> (cycles, name, parent pid)
Reading = dict[int, tuple[int, str, int]]


class ProcessCycles:
    def __init__(self) -> None:
        self._query = ctypes.WinDLL("ntdll").NtQuerySystemInformation
        self._query.restype = ctypes.c_ulong
        self._buffer = ctypes.create_string_buffer(1 << 20)

    def read(self) -> Reading:
        needed = ctypes.c_ulong()
        while (status := self._query(
            _PROCESS_INFORMATION, self._buffer, ctypes.c_ulong(len(self._buffer)), ctypes.byref(needed),
        )) == _LENGTH_MISMATCH:
            self._buffer = ctypes.create_string_buffer(needed.value + (1 << 18))
        if status:
            raise OSError(f"NtQuerySystemInformation failed: {status:#x}")
        found: Reading = {}
        at = 0
        while True:
            # SYSTEM_PROCESS_INFORMATION, 64 bit: the cycles, four times skipped, then the name, the pid and the parent.
            cycles, length, name, pid, parent = struct.unpack_from("<Q24xH6xQ8xQQ", self._buffer, at + 24)
            found[pid] = (cycles, ctypes.wstring_at(name, length // 2) if name else "", parent)
            step = struct.unpack_from("<I", self._buffer, at)[0]
            if not step:
                return found
            at += step


def cycles_per_ms() -> float:
    import winreg

    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
        return winreg.QueryValueEx(key, "~MHz")[0] * 1000.0


def listener(port: int) -> int | None:
    """The process that listens on this machine's IPv4 port."""
    table = ctypes.WinDLL("iphlpapi").GetExtendedTcpTable
    size = ctypes.c_ulong(1 << 16)
    while True:
        buffer = ctypes.create_string_buffer(size.value)
        status = table(buffer, ctypes.byref(size), False, _AF_INET, _TCP_TABLE_OWNER_PID_LISTENER, 0)
        if status != _BUFFER_TOO_SMALL:
            break
    if status:
        return None
    for row in range(struct.unpack_from("<I", buffer)[0]):
        local_port, pid = struct.unpack_from("<8xI8xI", buffer, 4 + row * 24)
        if int.from_bytes(struct.pack("<H", local_port & 0xFFFF), "big") == port:
            return pid
    return None


def role(pid: int, reading: Reading, *, server: int | None, runner: int, own: int) -> str | None:
    """Whose work this process does; None for one that is no part of the test."""
    if pid in (own, runner):
        return "reader" if pid == own else "runner"
    if pid == server:
        return "server"
    name = reading[pid][1].lower()
    if name.startswith("postgres"):
        return "database"
    if name.startswith(("chrome", "headless_shell")):
        return "browser"
    seen = {pid}
    parent = reading[pid][2]
    while parent in reading and parent not in seen:
        if parent == server:
            return "worker"
        seen.add(parent)
        parent = reading[parent][2]
    return None


def between(before: Reading, after: Reading, *, server: int | None, runner: int, own: int, per_ms: float,
            named: bool) -> dict:
    """Processor ms by role, the browser by process too, and the largest others by name when they may be `named`."""
    by_role: dict[str, float] = {}
    browser: dict[int, float] = {}
    others: dict[str, float] = {}
    for pid, (cycles, name, _parent) in after.items():
        earlier = before.get(pid)
        # A process that is new, or that took over an ended one's number, counts from its start.
        used = (cycles - (earlier[0] if earlier and earlier[1] == name else 0)) / per_ms
        if pid == 0 or used <= 0:
            continue
        whose = role(pid, after, server=server, runner=runner, own=own)
        if whose is None:
            others[name] = others.get(name, 0.0) + used
            continue
        by_role[whose] = by_role.get(whose, 0.0) + used
        if whose == "browser":
            browser[pid] = used
    by_role["others"] = sum(others.values())
    largest = sorted(others.items(), key=lambda item: -item[1])[:KEPT_OTHERS]
    return {
        "idleMs": round(max(0, after[0][0] - before[0][0]) / per_ms, 1) if 0 in after and 0 in before else None,
        "byRole": {name: round(used, 1) for name, used in by_role.items()},
        "browserByPid": {str(pid): round(used, 1) for pid, used in browser.items()},
        "others": [[name, round(used, 1)] for name, used in largest] if named else [],
    }


def main() -> None:
    totals, per_ms, processors = ProcessCycles(), cycles_per_ms(), os.cpu_count() or 1
    named = os.environ.get("GITHUB_ACTIONS") == "true"
    readings: OrderedDict[int, tuple[float, Reading]] = OrderedDict()
    count = 0
    for line in sys.stdin:
        command, *words = line.split()
        if command == "read":
            count += 1
            readings[count] = (time.perf_counter(), totals.read())
            if len(readings) > KEPT_READINGS:
                readings.popitem(last=False)
            answer = {"id": count}
        else:
            first, last, port, runner = map(int, words)
            if first in readings and last in readings:
                (began, before), (ended, after) = readings[first], readings[last]
                wall = (ended - began) * 1000
                answer = {
                    "wallMs": round(wall, 1), "processors": processors, "machineMs": round(wall * processors, 1),
                    **between(before, after, server=listener(port), runner=runner, own=os.getpid(), per_ms=per_ms, named=named),
                }
            else:
                answer = {}
        print(json.dumps(answer, separators=(",", ":")), flush=True)


if __name__ == "__main__":
    main()
