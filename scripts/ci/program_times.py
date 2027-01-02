"""Which programs used the processors while a performance case ran, for the lines of tests/e2e/helpers/programTimes.js.

GitHub's own Windows runners only, where the programs are nobody's own: one system call lists every process with the
processor cycles it has used, the idle time as process 0. It is read five times a second and only the differences are
kept. Nothing is written while the case runs, except in answer to a line on stdin; with its stdin it ends.

    case                    -> the whole time since the start
    around <start> <ms>     -> the readings around the stretch that began at <start> (ms since 1970) and lasted <ms>

An answer holds the three largest programs by processor ms, what the rest used, the idle time, and this program's own
share. Two signs say whether the host held the machine back, neither is a proof: `accountedPercent` is how much of the
time the processors had is found in programs or idle time, and `fixedWork` times one small piece of work that is always
the same, in the cycles of its own thread. Waiting for a processor inside this machine does not lengthen it; a host that
takes the processor away can, and so, less, can a busy neighbour on the same core.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import statistics
import struct
import sys
import threading
import time
from collections import Counter, deque
from dataclasses import dataclass, field

EVERY_SECONDS = 0.2
# Ten minutes; a longer case keeps its last ones.
KEPT_READINGS = 3000
LARGEST = 3
# So many times its usual length is more than a busy neighbour on the same core makes of the fixed work.
HELD_UP_TIMES = 3
_PROCESS_INFORMATION = 5
_LENGTH_MISMATCH = 0xC0000004

# pid -> (cycles, program)
Reading = dict[int, tuple[int, str]]


@dataclass
class Interval:
    """What happened between two readings."""

    began: float
    ended: float
    idle_ms: float
    own_ms: float
    fixed_work_ms: float
    programs: Counter[str] = field(default_factory=Counter)


class Machine:
    """The processes' cycles and the fixed work, as Windows counts them."""

    def __init__(self) -> None:
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
            self.cycles_per_ms = winreg.QueryValueEx(key, "~MHz")[0] * 1000.0
        self._query = ctypes.WinDLL("ntdll").NtQuerySystemInformation
        self._query.restype = ctypes.c_ulong
        self._buffer = ctypes.create_string_buffer(1 << 20)
        self._thread_cycles = ctypes.WinDLL("kernel32").QueryThreadCycleTime
        self._thread_cycles.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulonglong)]
        self._work = bytes(1 << 19)

    def processes(self) -> Reading:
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
            # SYSTEM_PROCESS_INFORMATION, 64 bit: the cycles, four times skipped, then the program's file name and the pid.
            cycles, length, name, pid = struct.unpack_from("<Q24xH6xQ8xQ", self._buffer, at + 24)
            found[pid] = (cycles, ctypes.wstring_at(name, length // 2) if name else "")
            step = struct.unpack_from("<I", self._buffer, at)[0]
            if not step:
                return found
            at += step

    def _own_thread_ms(self) -> float:
        cycles = ctypes.c_ulonglong()
        if not self._thread_cycles(ctypes.c_void_p(-2), ctypes.byref(cycles)):  # -2: the thread that asks
            raise ctypes.WinError()
        return cycles.value / self.cycles_per_ms

    def fixed_work_ms(self) -> float:
        began = self._own_thread_ms()
        hashlib.sha256(self._work).digest()
        return self._own_thread_ms() - began


def interval(
    before: Reading, after: Reading, *, began: float, ended: float, fixed_work_ms: float, own: int, cycles_per_ms: float,
) -> Interval:
    def used_ms(pid: int) -> float:
        cycles, program = after.get(pid, (0, ""))
        earlier, earlier_program = before.get(pid, (0, program))
        # A process that is new, or that took over an ended one's number, counts from its start.
        since = earlier if earlier_program == program and earlier <= cycles else 0
        return (cycles - since) / cycles_per_ms

    programs: Counter[str] = Counter()
    for pid, (_cycles, program) in after.items():
        if pid not in (0, own) and (used := used_ms(pid)):
            programs[program] += used
    return Interval(began, ended, used_ms(0), used_ms(own), fixed_work_ms, programs)


def answer(intervals: list[Interval], *, processors: int, usual_fixed_work_ms: float) -> dict:
    if not intervals:
        return {"programsUnavailable": "no reading"}
    programs: Counter[str] = Counter()
    for each in intervals:
        programs.update(each.programs)
    largest = programs.most_common(LARGEST)
    idle, own = sum(each.idle_ms for each in intervals), sum(each.own_ms for each in intervals)
    over = sum(each.ended - each.began for each in intervals)
    fixed = [each.fixed_work_ms for each in intervals]
    return {
        "programsOverMs": round(over),
        "largestPrograms": [[program, round(used)] for program, used in largest],
        "otherProgramsMs": round(sum(programs.values()) - sum(used for _program, used in largest)),
        "idleMs": round(idle),
        "readerMs": round(own, 1),
        "accountedPercent": round(100 * (sum(programs.values()) + own + idle) / (over * processors)),
        "fixedWork": {
            "usualMs": round(usual_fixed_work_ms, 2),
            "slowestMs": round(max(fixed), 2),
            "heldUp": sum(1 for each in fixed if each >= HELD_UP_TIMES * usual_fixed_work_ms),
            "of": len(fixed),
        },
    }


def asked_for(line: str, intervals: list[Interval], *, processors: int) -> dict:
    usual = statistics.median(each.fixed_work_ms for each in intervals) if intervals else 0.0
    command, *numbers = line.split()
    if command == "around":
        started, lasted = map(float, numbers)
        intervals = [each for each in intervals if each.began < started + lasted and each.ended > started]
    return answer(intervals, processors=processors, usual_fixed_work_ms=usual)


def on_githubs_own_runner() -> bool:
    # A self-hosted runner has GITHUB_ACTIONS too, and can be somebody's own computer.
    return os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"


def main() -> None:
    if not on_githubs_own_runner():
        raise SystemExit("Programs are named on GitHub's own runners only: anywhere else they are somebody's own.")
    machine, own, processors = Machine(), os.getpid(), os.cpu_count() or 1
    kept: deque[Interval] = deque(maxlen=KEPT_READINGS)
    lock = threading.Lock()
    last = (time.time() * 1000, machine.processes())

    def read() -> None:
        nonlocal last
        with lock:
            fixed_work_ms = machine.fixed_work_ms()
            at, seen = time.time() * 1000, machine.processes()
            if at > last[0]:
                kept.append(interval(
                    last[1], seen, began=last[0], ended=at, fixed_work_ms=fixed_work_ms, own=own,
                    cycles_per_ms=machine.cycles_per_ms,
                ))
                last = (at, seen)

    def keep_reading() -> None:
        while True:
            time.sleep(EVERY_SECONDS)
            read()

    threading.Thread(target=keep_reading, daemon=True).start()
    print("{}", flush=True)
    for line in sys.stdin:
        read()  # a stretch that ended just now is whole
        with lock:
            intervals = list(kept)
        print(json.dumps(asked_for(line, intervals, processors=processors), separators=(",", ":")), flush=True)


if __name__ == "__main__":
    main()
