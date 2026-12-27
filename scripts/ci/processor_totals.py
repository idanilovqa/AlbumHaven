"""The processor time every program of this machine has used so far, printed once as JSON: {"<pid> <name>": ms}.

Windows only, by one system call that lists every process with its cycles; the idle time stands under "0". Read before
and after a performance attempt by scripts/ci/attempt-processor-use.cjs, never while a clock runs. A process that ends
in between is missing from the second reading, so its time shows only in the machine's total.
"""
from __future__ import annotations

import ctypes
import json
import struct
import winreg

_PROCESS_INFORMATION = 5
_LENGTH_MISMATCH = 0xC0000004


def processes() -> list[tuple[int, str, int]]:
    """(pid, program, cycles) of every process, the idle one as process 0 without a name."""
    query = ctypes.WinDLL("ntdll").NtQuerySystemInformation
    query.restype = ctypes.c_ulong
    buffer, needed = ctypes.create_string_buffer(1 << 20), ctypes.c_ulong()
    while (status := query(_PROCESS_INFORMATION, buffer, ctypes.c_ulong(len(buffer)), ctypes.byref(needed))) == _LENGTH_MISMATCH:
        buffer = ctypes.create_string_buffer(needed.value + (1 << 18))
    if status:
        raise OSError(f"NtQuerySystemInformation failed: {status:#x}")
    found, at = [], 0
    while True:
        # SYSTEM_PROCESS_INFORMATION, 64 bit: the cycles, four times skipped, then the name and the pid.
        cycles, length, name, pid = struct.unpack_from("<Q24xH6xQ8xQ", buffer, at + 24)
        found.append((pid, ctypes.wstring_at(name, length // 2) if name else "", cycles))
        step = struct.unpack_from("<I", buffer, at)[0]
        if not step:
            return found
        at += step


def cycles_per_ms() -> float:
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
        return winreg.QueryValueEx(key, "~MHz")[0] * 1000.0


if __name__ == "__main__":
    per_ms = cycles_per_ms()
    print(json.dumps({f"{pid} {name}".strip(): round(cycles / per_ms) for pid, name, cycles in processes()}))
