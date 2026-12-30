"""Evidence only, never merged: tests no gate runs, or that never ran without their fix, each without it and with it."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
QUEUE = "music_app/static/js/runtime/musicbrainz-corrections.js"
BASE, APPROVAL_STANDS = "a38124d3c466420ecc95bdc3697a36e7474ca7f3", "34efe7b45556d144e32b8c9a7a857ad39f21f020"
LIVE = "tests/py/test_musicbrainz_loose_tracks_live.py::test_live_an_approval_stands_while_the_tag_is_the_one_it_was_given_for"

pytestmark = pytest.mark.skipif(os.environ.get("GITHUB_ACTIONS") != "true", reason="Runs on a hosted runner only.")


def _run(*command, **options):
    return subprocess.run(command, cwd=ROOT, capture_output=True, timeout=300, **options)


def _fetch(commit):
    """The runner's checkout holds the tested commit alone: this one and the one before it."""
    url = f"{os.environ['GITHUB_SERVER_URL']}/{os.environ['GITHUB_REPOSITORY']}.git"
    fetched = _run("git", "fetch", "--no-tags", "--depth=2", url, commit)
    assert fetched.returncode == 0, fetched.stderr[-500:]


def _shown(capsys, label, done):
    """The run's code and output, with the lines that name a test or say why it failed."""
    text = (done.stdout + done.stderr).decode("utf-8", "replace")
    kept = [line for line in text.splitlines() if line.startswith(("not ok", "# pass", "# fail", "E  ", "FAILED"))
            or " passed" in line or " failed" in line]
    with capsys.disabled():
        print(f"\n===== {label}: {'GREEN' if done.returncode == 0 else 'RED'}\n" + "\n".join(
            line[:300] for line in kept[:40]).encode("ascii", "replace").decode(), flush=True)
    return done.returncode, text


def test_the_edits_queues_node_tests(capsys):
    def node(label):
        return _shown(capsys, label, _run("node", "--test", "--test-reporter=tap",
                                          "tests/js/runtime/musicbrainz-corrections.test.js"))

    _fetch(BASE)
    base = _run("git", "show", f"{BASE}:{QUEUE}")
    assert base.returncode == 0
    present = (ROOT / QUEUE).read_bytes()
    try:
        (ROOT / QUEUE).write_bytes(base.stdout)
        without, text = node("the queue's script as before")
    finally:
        (ROOT / QUEUE).write_bytes(present)
    failed = [line for line in text.splitlines() if line.startswith("not ok")]
    with_it, _text = node("the queue's script now")
    assert with_it == 0
    assert without != 0 and any("was not written says why beside its change" in line for line in failed)


def test_an_approval_of_a_loose_tracks_change_stands(capsys):
    def live(label):
        return _shown(capsys, label, _run(sys.executable, "-m", "pytest", LIVE, "-q", "-p", "no:cacheprovider"))

    _fetch(APPROVAL_STANDS)
    fix = _run("git", "diff", f"{APPROVAL_STANDS}^", APPROVAL_STANDS, "--", "music_app")
    assert fix.returncode == 0 and fix.stdout
    assert _run("git", "apply", "-R", input=fix.stdout).returncode == 0
    try:
        without, text = live("a look-up as before")
    finally:
        assert _run("git", "apply", input=fix.stdout).returncode == 0
    with_it, passed = live("a look-up now")
    assert with_it == 0 and "1 passed" in passed
    assert without != 0 and "AssertionError" in text
