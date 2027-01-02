"""Trial only, never merged: a second process that names who keeps the interpreter's lock while the app is silent.

The app's side writes one byte every 100 ms into the second process's input. When none has come for 300 ms, that process
reads the app's Python stacks from outside with py-spy, every 150 ms until the silence ends: the same place each time is one
long call, changing places are many. It keeps module and function names with their line, times and exit codes: no paths,
arguments or values. The app's side notes each garbage-collector pass from 2 ms on: when, how long, which generation.
The second process also measures the machine every 50 ms, in numbers only: a silence it shares is the machine's, not the app's.
GitHub's own runners only."""
from __future__ import annotations

import ctypes
import gc
import json
import os
import re
import subprocess
import sys
import threading
import time
from collections import Counter, deque
from pathlib import Path

FOLDER = Path(__file__).resolve().parents[3] / "test-results/regression-gates/status-parts/current"
# For short holds: a stall of more than a second turned out to be many of them, none as long as 300 ms.
BEAT_SECONDS, SILENT_SECONDS, LOOK_SECONDS, AGAIN_SECONDS = 0.02, 0.06, 0.02, 0.01
# Read on for this long after a silence began, beats or not: reading takes 20 to 60 ms and comes too late for a short one.
READ_ON_SECONDS = 0.4
# A silence that lasts longer is read this often, to its end.
LONG_AGAIN_SECONDS = 0.15
_collections: list[dict] = []
_collection_began = [0.0, 0.0]


def start(folder: Path = FOLDER) -> None:
    """In the app: side.txt says which side of the pair this run is, reader.txt where py-spy lies."""
    if os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
        raise RuntimeError("the stall reader runs on GitHub's own runners only")
    side = (folder / "side.txt").read_text(encoding="utf-8").strip()
    if side not in ("without", "with", "provoked"):
        raise RuntimeError("the trial's sides are not what it was written for")
    if side == "without":
        return
    reader = subprocess.Popen(
        [sys.executable, "-I", __file__, str(os.getpid()), str(folder)], bufsize=0, stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        env={name: os.environ[name] for name in ("SYSTEMROOT", "TEMP", "TMP") if name in os.environ})
    gc.callbacks.append(_notes_collection)
    threading.Thread(target=_beats, args=(reader, folder / f"collections-{os.getpid()}.jsonl"), daemon=True, name="stall-reader-beats").start()
    if side == "provoked":
        threading.Thread(target=_provokes, args=(folder / "provoke.txt",), daemon=True).start()


def times_the_relation_builds(folder: Path) -> None:
    """In the app: when each part of the relation build ran, how long, and how much of that its own thread computed; and,
    once a start is long over, how many rows of the two builds are the same. Counts and times only."""
    from music_app.services import artist_family_postgres, relation_projection_builder, relation_projection_postgres
    from music_app.services import scoped_relation_projection, state

    written: dict[bool, list] = {}

    def write(entry: dict) -> None:
        with (folder / f"builds-{os.getpid()}.jsonl").open("a", encoding="utf-8") as out:
            out.write(json.dumps(entry) + "\n")

    def in_order(value: object) -> object:
        """`value` with every list and set inside it sorted, however deep: the two builds need not list names alike."""
        if isinstance(value, dict):
            return {name: in_order(one) for name, one in value.items()}
        if isinstance(value, (list, set, tuple)):
            return sorted((in_order(one) for one in value), key=lambda one: json.dumps(one, sort_keys=True))
        return value

    def compares() -> None:
        epoch, began = time.time(), time.perf_counter()
        both = []
        for entries in (written.pop(False), written.pop(True)):
            both.append({(entry["section"], entry["entry_key"]): entry for entry in entries})
        current, legacy = both
        sections = {}
        for key in current.keys() | legacy.keys():
            found = sections.setdefault(key[0], {"same": 0, "otherOrder": 0, "different": 0, "onlyCurrent": 0, "onlyLegacy": 0})
            if key not in current or key not in legacy:
                kind = "onlyLegacy" if key not in current else "onlyCurrent"
            elif json.dumps(current[key], sort_keys=True, default=sorted) == json.dumps(legacy[key], sort_keys=True, default=sorted):
                kind = "same"
            else:
                kind = "otherOrder" if in_order(current[key]) == in_order(legacy[key]) else "different"
            found[kind] += 1
        write({"rows": sections, "epoch": round(epoch * 1000), "ms": round((time.perf_counter() - began) * 1000)})

    def timed(module, name: str) -> None:
        function = getattr(module, name)

        def measured(*args, **options):
            epoch, began, computed = time.time(), time.perf_counter(), time.thread_time()
            try:
                return function(*args, **options)
            finally:
                legacy = bool(options.get("legacy") or options.get("compatibility") or "legacy" in str(options.get("alias_policy", "")))
                entry = {"part": name, "legacy": legacy, "thread": threading.current_thread().name, "epoch": round(epoch * 1000),
                         "ms": round((time.perf_counter() - began) * 1000), "computedMs": round((time.thread_time() - computed) * 1000)}
                if name == "_write_entries_diff":
                    entry["rows"], written[legacy] = len(args[2]), args[2]
                    if legacy and False in written:
                        threading.Timer(8, compares).start()  # after the start's own work, so that it adds no hold to it
                write(entry)

        setattr(module, name, measured)

    for module, names in (
        (relation_projection_builder, ("_relation_views_from_rows", "_album_facts", "_build_alias_views", "_build_family_views")),
        (scoped_relation_projection, ("replace_scoped_relation_projection", "_view_entries", "_write_facts_diff", "_write_entries_diff")),
        (relation_projection_postgres, ("replace_artist_search_projection_in_transaction", "replace_artist_family_projection_in_transaction")),
        (state, ("ensure_relation_projection_ready",)),
        (artist_family_postgres, ("replace_artist_family_projection_in_transaction",)),
    ):
        for name in names:
            timed(module, name)


def _notes_collection(phase: str, info: dict) -> None:
    if phase == "start":
        _collection_began[:] = time.time(), time.perf_counter()
    elif (took := (time.perf_counter() - _collection_began[1]) * 1000) >= 2:
        _collections.append({"epoch": round(_collection_began[0] * 1000), "ms": round(took, 1), "generation": info["generation"]})


def _beats(reader: subprocess.Popen, collections: Path) -> None:
    waits: list[list] = []  # [when, ms] of each wake-up 10 ms or more late: about how long the lock was not to be had at once
    wrote = time.perf_counter()
    try:
        while True:
            reader.stdin.write(b".")
            if waits and time.perf_counter() - wrote > 1:
                with collections.with_name(collections.name.replace("collections", "waits")).open("a", encoding="utf-8") as out:
                    out.write(json.dumps({"waits": waits}) + "\n")
                waits, wrote = [], time.perf_counter()
            if _collections:
                done, _collections[:] = _collections[:], []
                with collections.open("a", encoding="utf-8") as out:
                    out.writelines(json.dumps(entry) + "\n" for entry in done)
            slept = time.perf_counter()
            time.sleep(BEAT_SECONDS)
            if (over := (time.perf_counter() - slept - BEAT_SECONDS) * 1000) >= 10:
                waits.append([round(time.time() * 1000), round(over)])
    except OSError:
        return  # the reader is gone


def _provokes(wanted: Path) -> None:
    while not wanted.exists():
        time.sleep(0.1)
    wanted.unlink()  # the app starts once more after the case
    keeps_the_lock_for_a_second()
    time.sleep(2)
    waits_in_openssl_with_the_lock()


def keeps_the_lock_for_a_second() -> None:
    ctypes.PyDLL("kernel32").Sleep(1000)  # PyDLL, unlike WinDLL, calls without giving the interpreter's lock away


def waits_in_openssl_with_the_lock() -> None:
    """Waits a second for one of OpenSSL's own locks; a Windows timer, which needs no Python, then frees it."""
    import _ssl

    library = str(Path(_ssl.__file__).with_name("libcrypto-3.dll"))
    gives_away, keeps = ctypes.CDLL(library), ctypes.PyDLL(library)
    gives_away.CRYPTO_THREAD_lock_new.restype = ctypes.c_void_p
    lock = ctypes.c_void_p(gives_away.CRYPTO_THREAD_lock_new())
    if not lock or gives_away.CRYPTO_THREAD_write_lock(lock) != 1:
        raise RuntimeError("no OpenSSL lock")
    timer = ctypes.c_void_p()
    if not ctypes.WinDLL("kernel32").CreateTimerQueueTimer(
            ctypes.byref(timer), None, ctypes.cast(gives_away.CRYPTO_THREAD_unlock, ctypes.c_void_p), lock, 1000, 0, 8):
        raise RuntimeError("no timer")  # without one the next line would wait for ever
    keeps.CRYPTO_THREAD_write_lock(lock)
    gives_away.CRYPTO_THREAD_unlock(lock)


def _names(frames: list[dict]) -> list[str]:
    return [re.split(r"[\\/]", frame["filename"])[-1].removesuffix(".py") + f".{frame['name']}:{frame['line']}" for frame in frames]


def _read_stacks(program: str, pid: str) -> dict:
    started = time.perf_counter()
    try:
        answer = subprocess.run([program, "dump", "--json", "--nonblocking", "--pid", pid],
                                capture_output=True, encoding="utf-8", errors="replace", timeout=10)
        code, threads = answer.returncode, json.loads(answer.stdout) if answer.returncode == 0 else []
    except (subprocess.TimeoutExpired, ValueError) as error:
        code, threads = type(error).__name__, []
    others = Counter(("runs " if thread["active"] else "waits ") + " < ".join(_names(thread["frames"])[:4])
                     for thread in threads if not thread["owns_gil"])
    return {"readMs": round((time.perf_counter() - started) * 1000), "exit": code,
            "holders": [_names(thread["frames"])[:10] for thread in threads if thread["owns_gil"]],
            "others": [f"{count}x {name}" for name, count in others.most_common(30)]}


class _Disk(ctypes.Structure):  # Windows' DISK_PERFORMANCE
    _fields_ = [(name, ctypes.c_longlong) for name in ("read", "written", "readTime", "writeTime", "idle")] + [
        (name, ctypes.c_ulong) for name in ("reads", "writes", "queue", "splits")] + [
        ("at", ctypes.c_longlong), ("number", ctypes.c_ulong), ("manager", ctypes.c_wchar * 8)]


class _Machine:
    """Every 50 ms one row: [when, how late this process woke ms, processors busy %, processor time counted % of the time
    passed (under 100: the host kept it), each disk's queue, each disk's busy %]."""

    def __init__(self, write_late) -> None:
        self.rows, self._write_late = deque(maxlen=400), write_late
        self._kernel = ctypes.WinDLL("kernel32")
        self._kernel.CreateFileW.restype = ctypes.c_void_p
        opened = [self._kernel.CreateFileW(f"\\\\.\\PhysicalDrive{number}", 0, 3, None, 3, 0, None) for number in range(4)]
        self._disks = [ctypes.c_void_p(handle) for handle in opened if handle != ctypes.c_void_p(-1).value]
        threading.Thread(target=self._measure, daemon=True).start()

    def _read(self) -> tuple[float, list[int], list[_Disk]]:
        times, disks, size = [ctypes.c_ulonglong() for _ in range(3)], [], ctypes.c_ulong()
        self._kernel.GetSystemTimes(*(ctypes.byref(value) for value in times))
        for handle in self._disks:
            disk = _Disk()
            if self._kernel.DeviceIoControl(handle, 0x70020, None, 0, ctypes.byref(disk), ctypes.sizeof(disk), ctypes.byref(size), None):
                disks.append(disk)
        return time.perf_counter(), [value.value for value in times], disks

    def _measure(self) -> None:
        before = self._read()
        while True:
            time.sleep(LOOK_SECONDS)
            now = self._read()
            passed = now[0] - before[0]
            idle, kernel, user = (new - old for new, old in zip(now[1], before[1]))  # the kernel's time holds the idle time
            row = [now[0], round((passed - LOOK_SECONDS) * 1000), round(100 - 100 * idle / max(1, kernel + user)),
                   round((kernel + user) / (passed * 1e5 * os.cpu_count())), [disk.queue for disk in now[2]],
                   [round(100 - 100 * (new.idle - old.idle) / max(1, new.at - old.at)) for new, old in zip(now[2], before[2])]]
            self.rows.append(row)
            if row[1] >= 200:
                self._write_late({"epoch": round(time.time() * 1000), "lateMs": row[1], "machine": row[2:]})
            before = now

    def since(self, start: float) -> list[list]:
        return [[round((row[0] - start) * 1000), *row[1:]] for row in list(self.rows) if row[0] > start]


def _main(pid: str, folder: Path) -> None:
    program, born = (folder / "reader.txt").read_text(encoding="utf-8").strip(), time.perf_counter()
    heard, late, stalls = [born], 0.0, 0

    def write(entry: dict, name: str = "stalls") -> None:
        with (folder / f"{name}-{pid}.jsonl").open("a", encoding="utf-8") as out:
            out.write(json.dumps(entry) + "\n")

    write({"reader": os.getpid()}, "machine")
    machine = _Machine(lambda entry: write(entry, "machine"))

    def listen() -> None:
        while os.read(0, 4096):
            heard[0] = time.perf_counter()
        try:
            write({"readerProcessorMs": round(time.process_time() * 1000), "aliveMs": round((time.perf_counter() - born) * 1000),
                   "stalls": stalls})
        finally:
            os._exit(0)  # the app is gone

    threading.Thread(target=listen, daemon=True).start()
    while True:
        slept = time.perf_counter()
        time.sleep(LOOK_SECONDS)
        now, last = time.perf_counter(), heard[0]
        late = now - slept - LOOK_SECONDS  # this process's own lateness: a busy machine, not the app
        if now - last < SILENT_SECONDS:
            continue
        stalls += 1
        entry = {"stall": stalls, "epoch": round(time.time() * 1000), "silentMs": round((now - last) * 1000),
                 "readerLateMs": round(late * 1000)}
        readings: list[dict] = []
        until = None
        while (heard[0] == last or time.perf_counter() - last < READ_ON_SECONDS) and len(readings) < 400:
            began = time.perf_counter()
            if until is None and heard[0] != last:
                until = heard[0]
            reading = {"atMs": round((began - last) * 1000), **_read_stacks(program, pid)}
            if readings:  # the first one keeps the waiting threads too: in a silence without computing they say most
                reading["others"] = [name for name in reading["others"] if " runs " in name][:6]
            readings.append({**reading, "stillSilent": heard[0] == last})
            again = AGAIN_SECONDS if began - last < READ_ON_SECONDS else LONG_AGAIN_SECONDS
            while heard[0] == last and time.perf_counter() - began < again:
                time.sleep(0.01)
        while heard[0] == last:
            time.sleep(0.01)
        until = until or heard[0]
        time.sleep(LOOK_SECONDS)  # the machine's row that covers the silence's end
        write({**entry, "wholeMs": round((until - last) * 1000), "readings": readings, "machine": machine.since(last)})


if __name__ == "__main__":
    _main(sys.argv[1], Path(sys.argv[2]))
