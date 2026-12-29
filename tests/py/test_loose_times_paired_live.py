"""Evidence only, never merged: a loose track's decision and save, timed before a change and on this commit on one
machine, in alternating rounds, with a before-against-before pair beside them to show the noise."""

from __future__ import annotations

import os
import re
import shutil
import statistics
import subprocess
import sys
from pathlib import Path

import pytest

BEFORE = "c80e5b3f6bb808b44d4711aebd2b489f4703a349"
ROUNDS = 12
WARM = "tests/py/test_loose_times_warm_live.py"
NAMES = ("undo, kept connection", "decision, kept connection", "save, changed match, kept connection", "save, same match again, kept connection",
         "first decision on a connection", "first save on a connection",
         "1,002 decisions in one statement, kept connection", "decision of an album", "decision of an artist",
         "both sections' counts")
_TIMES = (re.compile(r"\[loose-undo-warm\] median ([\d.]+) ms"),
          re.compile(r"\[loose-decision-warm\] median ([\d.]+) ms"),
          re.compile(r"\[loose-save-warm\] a changed match: median ([\d.]+) ms"),
          re.compile(r"\[loose-save-warm\] .*the same match again: median ([\d.]+) ms"),
          re.compile(r"\[loose-decision-warm\] .*the first ([\d.]+) ms"),
          re.compile(r"\[loose-save-warm\] a changed match: median [\d.]+ ms, the first ([\d.]+) ms"),
          re.compile(r"\[loose-approve-many\] \d+ changes in one statement: ([\d.]+) ms"),
          re.compile(r"\[loose-album-warm\] median ([\d.]+) ms"), re.compile(r"\[loose-artist-warm\] median ([\d.]+) ms"),
          re.compile(r"\[queue-kinds\] median ([\d.]+) ms"))
HERE = Path(__file__).resolve().parents[2]


def _git(*arguments, cwd=HERE):
    subprocess.run(["git", *arguments], cwd=cwd, check=True, capture_output=True, text=True, timeout=300)


def _timed(checkout, form=""):
    """The medians (ms) one run of the timing tests prints in ``checkout``."""
    done = subprocess.run([sys.executable, "-m", "pytest", WARM, "-q", "-s", "-p", "no:cacheprovider"], cwd=checkout,
                          capture_output=True, text=True, timeout=600, env={**os.environ, "PYTHONPATH": str(checkout), "LOOSE_FORM": form})
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-1500:]
    assert " skipped" not in done.stdout.splitlines()[-1], done.stdout[-500:]
    return [float(pattern.search(done.stdout).group(1)) for pattern in _TIMES]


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
    # This commit beside itself without a part: what the part costs.
    without = {"now, no locks in a save": "saves", "now, no locks in many": "many",
               "now, no look for a folder": "folders"}
    order = [*sides, *without]
    rounds = []
    for number in range(ROUNDS):
        taken = {}
        # Each round starts with another side, so that no side always runs first or last.
        for side in order[number % len(order):] + order[:number % len(order)]:
            taken[side] = _timed(sides.get(side, HERE), without.get(side, ""))
        rounds.append(taken)
    lines = []
    for at, name in enumerate(NAMES):
        changed = [taken["now"][at] - taken["before"][at] for taken in rounds]
        noise = [taken["before again"][at] - taken["before"][at] for taken in rounds]
        # Passes where the change is no larger than two runs of the same commit differ by.
        verdict = "passes" if statistics.median(changed) <= statistics.median(map(abs, noise)) else "FAILS"
        lines.append(
            f"[loose-paired] {name} {verdict}: now less before, median {statistics.median(changed):+.3f} ms "
            f"(rounds {' '.join(f'{value:+.3f}' for value in changed)}); before again less before, median "
            f"{statistics.median(noise):+.3f} ms, median of its sizes {statistics.median(map(abs, noise)):.3f} ms "
            f"(rounds {' '.join(f'{value:+.3f}' for value in noise)}); medians before "
            f"{statistics.median(taken['before'][at] for taken in rounds):.2f}, now "
            f"{statistics.median(taken['now'][at] for taken in rounds):.2f} ms")
        for side in without:
            cost = [taken["now"][at] - taken[side][at] for taken in rounds]
            lines.append(f"[loose-paired]   beside {side[5:]}: now has {statistics.median(cost):+.3f} ms more")
    with capsys.disabled():
        print("\n" + "\n".join(lines) + f"\n[loose-paired] {ROUNDS} rounds, before = {BEFORE[:9]}", flush=True)
