"""Evidence only, never merged: component cases started from the focused gate, whose own selection takes none."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LIST = "music_app/static/js/runtime/problematic-files-virtual-list.js"
BEFORE = "d83b458bfe0b4611c0469f27ddcc9a54230bc7bf"
USERS = ["musicbrainzCorrections.spec.js", "problematicDetailStaysThroughRefresh.spec.js", "problematicFilesVirtualFocus.spec.js", "problematicFilteredAnswerDraws.spec.js", "problematicListSelectionLeaves.spec.js"]

pytestmark = pytest.mark.skipif(os.environ.get("GITHUB_ACTIONS") != "true", reason="Runs on a hosted runner only.")


def _run(*command, timeout=120):
    return subprocess.run(command, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout)


def _cases(capsys, label, spec, grep="", timeout=600):
    """The cases' exit code and printed output, on the scripts as they now stand."""
    written = _run("node", "scripts/component-manifest.cjs", "--write")
    assert written.returncode == 0, written.stderr[-800:]
    done = subprocess.run(
        ["node", "node_modules/@playwright/test/cli.js", "test", "--config=playwright.component.config.js", *spec,
         "--workers=1", "--retries=0", "--trace=retain-on-failure", *(["--grep", grep] if grep else [])],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
        env={**os.environ, "PLAYWRIGHT_COMPONENT_RUN_ID": "".join(c if c.isalnum() else "-" for c in label)})
    text = f"\n===== {label}: {'GREEN' if done.returncode == 0 else 'RED'}\n{done.stdout[-7000:]}{done.stderr[-1500:]}"
    with capsys.disabled():
        print(text.encode("ascii", "replace").decode(), flush=True)
    return done


@pytest.fixture()
def scripts():
    """The script a test changes, put back after it."""
    kept = {name: (ROOT / name).read_bytes() for name in (LIST,)}
    yield
    for name, content in kept.items():
        (ROOT / name).write_bytes(content)


def _before():
    """The list's script before the cure."""
    url = f"{os.environ['GITHUB_SERVER_URL']}/{os.environ['GITHUB_REPOSITORY']}.git"
    assert _run("git", "fetch", "--no-tags", "--depth=1", url, BEFORE).returncode == 0
    shown = subprocess.run(["git", "show", f"{BEFORE}:{LIST}"], cwd=ROOT, capture_output=True, timeout=60)
    assert shown.returncode == 0
    return shown.stdout


def test_the_held_bars_cases_fail_on_the_scripts_before_the_cure(capsys, scripts):
    (ROOT / LIST).write_bytes(_before())
    done = _cases(capsys, "held bar, before the cure", ["scrollBarHeld.spec.js"])
    assert done.returncode != 0 and "2 failed" in done.stdout


def test_the_held_bars_and_the_editors_cases_pass(capsys):
    assert _cases(capsys, "held bar and editor", ["scrollBarHeld.spec.js", "tagEditorAlbumChanged.spec.js"]).returncode == 0


def test_what_a_step_of_the_held_bar_costs(capsys, monkeypatch):
    before = ROOT / "test-results" / "list-before.js"
    before.parent.mkdir(exist_ok=True)
    before.write_bytes(_before())
    monkeypatch.setenv("HELD_BAR_BEFORE", str(before))
    done = _cases(capsys, "times of a step", ["scrollBarHeldTimes.spec.js"])
    assert done.stdout.count("[held-bar-times]") == 2 and done.returncode == 0


def test_the_lists_other_cases_pass(capsys):
    assert _cases(capsys, "the list's users", USERS, timeout=1500).returncode == 0
