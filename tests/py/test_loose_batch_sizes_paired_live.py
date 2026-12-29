"""Evidence only, never merged: a loose batch of Approve all before a change (125 tracks) and on this commit (125 to 250),
per 1,000 tracks and per batch, on one machine in alternating rounds, beside a before-against-before pair.

The rule, fixed beforehand: the smallest size qualifies whose time per 1,000 tracks is no higher than before by more than
two runs of the same commit differ by, and whose batch takes no longer than the batch of 50 albums."""

from __future__ import annotations

import os
import re
import shutil
import statistics
import subprocess
import sys
from pathlib import Path

import pytest

BEFORE = "a1cfbb9bdd825d9a7e9f432c781a766a9b239fb6"
ROUNDS = 10
SIZES = (125, 150, 175, 250)
WARM, BY_SIZE = "tests/py/test_loose_times_warm_live.py", "tests/py/test_loose_batch_sizes_live.py"
PARTS = ("batch", "per-1000", "planning", "wait")
_SIZE = re.compile(r"\[size\] (\d+) " + " ".join(rf"{part} (-?[\d.]+)" for part in PARTS))
_ALBUMS = re.compile(r"\[time\] album, a batch of Approve all: ([\d.]+) ms")
HERE = Path(__file__).resolve().parents[2]


def _git(*arguments, cwd):
    subprocess.run(["git", *arguments], cwd=cwd, check=True, capture_output=True, text=True, timeout=300)


def _timed(checkout, sizes, *more):
    done = subprocess.run([sys.executable, "-m", "pytest", BY_SIZE, *more, "-q", "-s", "-p", "no:cacheprovider"],
                          cwd=checkout, capture_output=True, text=True, timeout=600,
                          env={**os.environ, "PYTHONPATH": str(checkout), "LOOSE_SIZES": " ".join(map(str, sizes))})
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-1500:]
    assert " skipped" not in done.stdout.splitlines()[-1], done.stdout[-500:]
    taken = {int(size): dict(zip(PARTS, map(float, values))) for size, *values in _SIZE.findall(done.stdout)}
    assert set(taken) == set(sizes), sorted(taken)
    return taken, [float(value) for value in _ALBUMS.findall(done.stdout)]


def test_live_a_loose_batchs_time_per_track_before_and_now_by_its_size(tmp_path, capsys):
    server, repository = os.environ.get("GITHUB_SERVER_URL"), os.environ.get("GITHUB_REPOSITORY")
    if not server or not repository:
        pytest.skip("needs GITHUB_SERVER_URL and GITHUB_REPOSITORY to fetch the commit it compares with")
    before = tmp_path / "before"
    before.mkdir()
    _git("init", "-q", cwd=before)
    _git("fetch", "-q", "--depth", "1", f"{server}/{repository}.git", BEFORE, cwd=before)
    _git("checkout", "-q", "--detach", "FETCH_HEAD", cwd=before)
    for name in (WARM, BY_SIZE):
        shutil.copyfile(HERE / name, before / name)
    order, rounds, albums, lines = ["before", "now", "before again"], [], [], []
    for number in range(ROUNDS):
        taken, ran = {}, order[number % 3:] + order[:number % 3]
        # Each round starts with another side, and the sizes with another size.
        sizes = SIZES[number % len(SIZES):] + SIZES[:number % len(SIZES)]
        for side in ran:
            if side == "now":
                taken[side], (album,) = _timed(HERE, sizes, f"{WARM}::test_live_album_decisions")
                albums.append(album)
            else:
                taken[side] = _timed(before, SIZES[:1])[0]
        rounds.append(taken)
        lines.append(f"round {number + 1}, {' then '.join(ran)}, sizes {' '.join(map(str, sizes))}: " + "; ".join(
            f"{side} {size}: " + ", ".join(f"{part} {value:.2f}" for part, value in values.items())
            for side in ran for size, values in taken[side].items()) + f"; 50 albums {albums[-1]:.2f} ms")
    noise = statistics.median(abs(taken["before again"][125]["per-1000"] - taken["before"][125]["per-1000"]) for taken in rounds)
    album = statistics.median(albums)
    for side, size in (("before", 125), ("before again", 125), *(("now", size) for size in SIZES)):
        times = {part: [taken[side][size][part] for taken in rounds] for part in PARTS}
        line = f"{side} {size}: " + ", ".join(f"{part} {statistics.median(values):.3f}" for part, values in times.items())
        line += f" ms (medians); longest wait {max(times['wait']):.3f} ms"
        if side == "now":
            changed = [value - taken["before"][125]["per-1000"] for value, taken in zip(times["per-1000"], rounds)]
            held = statistics.median(changed) <= noise, statistics.median(times["batch"]) <= album
            line += (f"; per 1,000 tracks now less before {statistics.median(changed):+.3f} ms (rounds "
                     f"{' '.join(f'{value:+.2f}' for value in changed)}), noise {noise:.3f}: "
                     f"{'within' if held[0] else 'ABOVE'}; batch against 50 albums' {album:.3f} ms: "
                     f"{'within' if held[1] else 'ABOVE'}; {'QUALIFIES' if all(held) else 'does not qualify'}")
        lines.append(line)
    with capsys.disabled():
        print("".join(f"\n[loose-size] {line}" for line in lines), flush=True)
