"""Evidence only, never merged: the Edits Queue's decisions and a loose track's save, timed before a change and on this
commit on one machine, in alternating rounds, with a before-against-before pair beside them to show the noise."""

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
WARM = "tests/py/test_loose_times_warm_live.py"
# What a click waits for; the others are told only.
WAITED_FOR = ("loose, one title approved", "loose, one artist approved", "loose, one title undone",
              "folder, one song undone", "folder, one song redone", "loose, a page of 100 changes",
              "loose, a batch of Approve all", "album, one approved", "album, one undone", "album, a page of 50",
              "album, a batch of Approve all")
NAMES = (*WAITED_FOR, "loose, the first on a connection", "background, a changed match saved",
         "background, the same match saved again")
_TIME = re.compile(r"\[time\] (.+): ([\d.]+) ms")
HERE = Path(__file__).resolve().parents[2]


def _git(*arguments, cwd=HERE):
    subprocess.run(["git", *arguments], cwd=cwd, check=True, capture_output=True, text=True, timeout=300)


def _timed(checkout):
    """The medians (ms) one run of the timing tests prints in ``checkout``."""
    done = subprocess.run([sys.executable, "-m", "pytest", WARM, "-q", "-s", "-p", "no:cacheprovider"], cwd=checkout,
                          capture_output=True, text=True, timeout=600, env={**os.environ, "PYTHONPATH": str(checkout)})
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-1500:]
    assert " skipped" not in done.stdout.splitlines()[-1], done.stdout[-500:]
    times = {name: float(value) for name, value in _TIME.findall(done.stdout)}
    assert set(times) == set(NAMES), sorted(times)
    return [times[name] for name in NAMES]


def test_live_a_loose_tracks_times_before_and_now_in_alternating_rounds(tmp_path, capsys):
    server, repository = os.environ.get("GITHUB_SERVER_URL"), os.environ.get("GITHUB_REPOSITORY")
    if not server or not repository:
        pytest.skip("needs GITHUB_SERVER_URL and GITHUB_REPOSITORY to fetch the commit it compares with")
    before = tmp_path / "before"
    before.mkdir()
    _git("init", "-q", cwd=before)
    _git("fetch", "-q", "--depth", "1", f"{server}/{repository}.git", BEFORE, cwd=before)
    _git("checkout", "-q", "--detach", "FETCH_HEAD", cwd=before)
    # The kept-connection timing is this commit's own file: the commit compared with runs the same one.
    shutil.copyfile(HERE / WARM, before / WARM)
    sides = {"before": before, "now": HERE, "before again": before}
    order = [*sides]
    rounds, orders = [], []
    for number in range(ROUNDS):
        taken = {}
        orders.append(order[number % len(order):] + order[:number % len(order)])
        # Each round starts with another side, so that no side always runs first or last.
        for side in orders[-1]:
            taken[side] = _timed(sides[side])
        rounds.append(taken)
    lines = []
    for at, name in enumerate(NAMES):
        changed = [taken["now"][at] - taken["before"][at] for taken in rounds]
        noise = [taken["before again"][at] - taken["before"][at] for taken in rounds]
        # Passes where the change is no larger than two runs of the same commit differ by.
        held = statistics.median(changed) <= statistics.median(map(abs, noise))
        verdict = "told only" if name not in WAITED_FOR else "passes" if held else "FAILS"
        lines.append(
            f"[loose-paired] {name} {verdict}: now less before, median {statistics.median(changed):+.3f} ms "
            f"(rounds {' '.join(f'{value:+.3f}' for value in changed)}); before again less before, median "
            f"{statistics.median(noise):+.3f} ms, median of its sizes {statistics.median(map(abs, noise)):.3f} ms "
            f"(rounds {' '.join(f'{value:+.3f}' for value in noise)}); medians before "
            f"{statistics.median(taken['before'][at] for taken in rounds):.2f}, now "
            f"{statistics.median(taken['now'][at] for taken in rounds):.2f} ms")
    # The batches round by round, each side in the order it ran: a slow machine shows in all, a cost in "now" alone.
    for name in ("loose, a batch of Approve all", "album, a batch of Approve all"):
        at = NAMES.index(name)
        for number, (taken, ran) in enumerate(zip(rounds, orders), 1):
            lines.append(f"[loose-paired] {name}, round {number}: " + ", ".join(f"{side} {taken[side][at]:.2f}" for side in ran)
                         + f" ms; now less before {taken['now'][at] - taken['before'][at]:+.2f}, before again less before "
                         f"{taken['before again'][at] - taken['before'][at]:+.2f}")
    with capsys.disabled():
        print("\n" + "\n".join(lines) + f"\n[loose-paired] {ROUNDS} rounds, before = {BEFORE[:9]}", flush=True)
