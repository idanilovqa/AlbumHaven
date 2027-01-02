"""Trial only, never merged: a second process that names who keeps the interpreter's lock while the app is silent.

The app's side writes one byte every 100 ms into the second process's input. When none has come for 300 ms, that process
reads the app's Python stacks from outside with py-spy, every 150 ms until the silence ends: the same place each time is one
long call, changing places are many. It keeps module and function names with their line, times and exit codes: no paths,
arguments or values. The app's side notes each garbage-collector pass from 2 ms on: when, how long, which generation.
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
from collections import Counter
from pathlib import Path

FOLDER = Path(__file__).resolve().parents[3] / "test-results/regression-gates/status-parts/current"
BEAT_SECONDS, SILENT_SECONDS, LOOK_SECONDS, AGAIN_SECONDS = 0.1, 0.3, 0.05, 0.15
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


def _notes_collection(phase: str, info: dict) -> None:
    if phase == "start":
        _collection_began[:] = time.time(), time.perf_counter()
    elif (took := (time.perf_counter() - _collection_began[1]) * 1000) >= 2:
        _collections.append({"epoch": round(_collection_began[0] * 1000), "ms": round(took, 1), "generation": info["generation"]})


def _beats(reader: subprocess.Popen, collections: Path) -> None:
    try:
        while True:
            reader.stdin.write(b".")
            if _collections:
                done, _collections[:] = _collections[:], []
                with collections.open("a", encoding="utf-8") as out:
                    out.writelines(json.dumps(entry) + "\n" for entry in done)
            time.sleep(BEAT_SECONDS)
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


def _main(pid: str, folder: Path) -> None:
    program, born = (folder / "reader.txt").read_text(encoding="utf-8").strip(), time.perf_counter()
    heard, late, stalls = [born], 0.0, 0

    def write(entry: dict) -> None:
        with (folder / f"stalls-{pid}.jsonl").open("a", encoding="utf-8") as out:
            out.write(json.dumps(entry) + "\n")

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
        while heard[0] == last and len(readings) < 40:
            began = time.perf_counter()
            reading = {"atMs": round((began - last) * 1000), **_read_stacks(program, pid)}
            if readings:
                del reading["others"]
            readings.append({**reading, "stillSilent": heard[0] == last})
            while heard[0] == last and time.perf_counter() - began < AGAIN_SECONDS:
                time.sleep(0.01)
        while heard[0] == last:
            time.sleep(0.01)
        write({**entry, "wholeMs": round((heard[0] - last) * 1000), "readings": readings})


if __name__ == "__main__":
    _main(sys.argv[1], Path(sys.argv[2]))
