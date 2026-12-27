"""Measurement only, not for main: the process's memory over five loads and groupings of a full-size library."""
import gc
import os
import subprocess
import sys
import threading
import time
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from music_app.services import gc_policy, scan_state
from music_app.services.library import build_albums_from_file_cache


def _library(albums):
    return {
        path: {"path": path, "filename": f"{track}.flac", "title": f"Track {track} of {album}", "track_number": track,
               "disc_number": 1, "artist": f"Artist {album % 500}", "album_artist": f"Artist {album % 500}",
               "album": f"Album {album}", "year": 2000, "duration_seconds": 200.0, "cover_path": None,
               "library_root_id": "1"}
        for album in range(albums) for track in range(11)
        for path in [f"C:\\Music\\Artist {album % 500}\\Album {album}\\{track:02d}.flac"]
    }


class _Node:
    pass


@pytest.mark.parametrize("rule", ["today", "with the rule", "no freeze"])
def test_memory_over_eight_rescans_in_a_process_of_its_own(rule, capsys):
    done = subprocess.run([sys.executable, __file__, rule], capture_output=True, text=True, timeout=600,
                          env={**os.environ, "PYTHONPATH": os.getcwd()})
    with capsys.disabled():
        print("\n" + done.stdout + done.stderr[-2000:], flush=True)
    assert done.returncode == 0


def measure(rule):
    if rule == "no freeze":
        gc_policy.gc = SimpleNamespace(get_threshold=gc.get_threshold, set_threshold=gc.set_threshold, freeze=lambda: 0)
    block = nullcontext if rule == "today" else gc_policy.without_full_passes
    passes, started, stop = [], [0.0], threading.Event()

    def note(phase, info):
        if phase == "start":
            started[0] = time.perf_counter()
        elif info["generation"] == 2:
            passes.append(round((time.perf_counter() - started[0]) * 1000))

    def requests_garbage():
        while not stop.wait(0.02):
            for _ in range(50):
                one, other = _Node(), _Node()
                one.other, other.other = other, one

    gc.collect()
    gc.freeze()
    gc.callbacks.append(note)
    thread = threading.Thread(target=requests_garbage)
    thread.start()
    lines = [f"{rule}: start {scan_state._process_memory()}"]
    try:
        for scan in range(1, 9):
            passes.clear()
            began = time.perf_counter()
            with block():
                library = _library(14_500)
            with block():
                albums = build_albums_from_file_cache(library)
            took = time.perf_counter() - began
            during = list(passes)
            passes.clear()
            time.sleep(3)
            lines.append(f"{rule}: scan {scan} files={len(library)} albums={len(albums)} seconds={took:.1f} "
                         f"{scan_state._process_memory()} full_passes_ms={during} in_the_3_s_after_ms={passes}")
        del library, albums
    finally:
        stop.set()
        thread.join()
        gc.callbacks.remove(note)
        gc.unfreeze()
        lines.append(f"{rule}: garbage left over {gc.collect()} {scan_state._process_memory()}")
        print("\n".join(f"MEASURED {line}" for line in lines), flush=True)


if __name__ == "__main__":
    measure(sys.argv[1])
