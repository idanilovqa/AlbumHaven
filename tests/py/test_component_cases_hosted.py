"""Evidence only, never merged: one component case started from the focused gate, whose own selection takes none. It
fails on the queue's script from before the cure and passes on the present one."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
QUEUE = "music_app/static/js/runtime/musicbrainz-corrections.js"
BEFORE = "a0650bf27b607a3cd7c86ca394a6a54d9ecf1855"
CASE = "the last kind listed under a bar held at the end of the queue leaves the queue at its end"
# What the case says of the page when the cure is missing; any other failure proves nothing.
SAYS = ("the queue stays at its end", "no kind is cut off", "toBeInViewport")

pytestmark = pytest.mark.skipif(os.environ.get("GITHUB_ACTIONS") != "true", reason="Runs on a hosted runner only.")


def _run(*command, **options):
    return subprocess.run(command, cwd=ROOT, capture_output=True, timeout=300, **options)


def _case(capsys, label):
    """The case's exit code and printed output, on the scripts as they now stand."""
    text = {"text": True, "encoding": "utf-8", "errors": "replace"}
    written = _run("node", "scripts/component-manifest.cjs", "--write", **text)
    assert written.returncode == 0, written.stderr[-800:]
    done = _run("node", "node_modules/@playwright/test/cli.js", "test", "--config=playwright.component.config.js",
                "musicbrainzCorrections.spec.js", "--workers=1", "--retries=0", "--grep", CASE, **text,
                env={**os.environ, "PLAYWRIGHT_COMPONENT_RUN_ID": label})
    shown = f"\n===== {label}: {'GREEN' if done.returncode == 0 else 'RED'}\n{done.stdout[-5000:]}{done.stderr[-1000:]}"
    with capsys.disabled():
        print(shown.encode("ascii", "replace").decode(), flush=True)
    return done


def test_the_held_bars_case_fails_without_the_cure_and_passes_with_it(capsys):
    url = f"{os.environ['GITHUB_SERVER_URL']}/{os.environ['GITHUB_REPOSITORY']}.git"
    assert _run("git", "fetch", "--no-tags", "--depth=1", url, BEFORE).returncode == 0
    before = _run("git", "show", f"{BEFORE}:{QUEUE}")
    assert before.returncode == 0
    present = (ROOT / QUEUE).read_bytes()
    try:
        (ROOT / QUEUE).write_bytes(before.stdout)
        without = _case(capsys, "without-the-cure")
    finally:
        (ROOT / QUEUE).write_bytes(present)
    cured = _case(capsys, "with-the-cure")
    assert cured.returncode == 0 and "1 passed" in cured.stdout
    assert without.returncode != 0 and "1 failed" in without.stdout and any(says in without.stdout for says in SAYS)
