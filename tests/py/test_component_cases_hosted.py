"""Evidence only, never merged: component cases started from the focused gate, whose own selection takes none."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FULL_BEFORE = "b55b3c804c3b1cffdbff6c88027a66bd21eb86ff"
SPEC = ["musicbrainzLookups.spec.js"]
NEW_CASES = "from its first frame|gives wide content its room"

pytestmark = pytest.mark.skipif(os.environ.get("GITHUB_ACTIONS") != "true", reason="Runs on a hosted runner only.")


def _run(*command, timeout=120):
    return subprocess.run(command, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout)


def _show(capsys, label, done, kept=7000):
    with capsys.disabled():
        text = f"\n===== {label}: exit {done.returncode}\n{done.stdout[-kept:]}{done.stderr[-1500:]}"
        print(text.encode("ascii", "replace").decode("ascii"), flush=True)


def _cases(capsys, label, grep=""):
    written = _run("node", "scripts/component-manifest.cjs", "--write")
    assert written.returncode == 0
    done = _run("node", "node_modules/@playwright/test/cli.js", "test", "--config=playwright.component.config.js", *SPEC,
                "--workers=1", "--retries=0", *(["--grep", grep] if grep else []), timeout=900)
    _show(capsys, label, done)
    return done


def test_the_component_cases_pass(capsys):
    assert _cases(capsys, "component cases").returncode == 0


def test_the_new_cases_fail_on_the_older_scripts_and_styles(capsys):
    url = f"{os.environ['GITHUB_SERVER_URL']}/{os.environ['GITHUB_REPOSITORY']}.git"
    assert _run("git", "fetch", "--no-tags", "--depth=1", url, FULL_BEFORE).returncode == 0
    changed = _run("git", "diff", "--name-only", FULL_BEFORE, "HEAD", "--", "music_app/static").stdout.split()
    assert changed
    kept = {name: (ROOT / name).read_bytes() for name in changed}
    try:
        for name in changed:
            shown = subprocess.run(["git", "show", f"{FULL_BEFORE}:{name}"], cwd=ROOT, capture_output=True, timeout=60)
            assert shown.returncode == 0
            (ROOT / name).write_bytes(shown.stdout)
        done = _cases(capsys, "new cases on the older page", NEW_CASES)
    finally:
        for name, content in kept.items():
            (ROOT / name).write_bytes(content)
    assert done.returncode != 0 and " failed" in done.stdout


def test_the_interaction_registry_is_valid(capsys):
    done = _run("node", "scripts/ci/validate-bounded-interactions.cjs", timeout=900)
    _show(capsys, "interaction registry", done, 3000)
    assert done.returncode == 0
