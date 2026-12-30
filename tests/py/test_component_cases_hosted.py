"""Evidence only, never merged: component and Node cases started from the focused gate, whose own selection takes none."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
ARTIFACTS = ROOT / "test-results" / "playwright-artifacts"

pytestmark = pytest.mark.skipif(os.environ.get("GITHUB_ACTIONS") != "true", reason="Runs on a hosted runner only.")


def _shown(capsys, label, *command, env=None, timeout=1500, kept=None):
    done = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout, env={**os.environ, **(env or {})})
    lines = done.stdout.splitlines()
    # A failure with the lines that follow it: what was expected, and where.
    shown = {near for at, line in enumerate(lines) if kept and line.strip().startswith(kept)
             for near in range(at, at + (40 if line.strip().startswith("not ok") else 1))}
    output = done.stdout[-14000:] if kept is None else "\n".join(
        line[:300] for at, line in enumerate(lines) if at in shown)
    text = f"\n===== {label}: {'GREEN' if done.returncode == 0 else 'RED'}\n{output}{done.stderr[-1500:]}"
    with capsys.disabled():
        print(text.encode("ascii", "replace").decode(), flush=True)
    return done.returncode


def _component(capsys, label, *grep):
    written = subprocess.run(["node", "scripts/component-manifest.cjs", "--write"], cwd=ROOT, capture_output=True,
                             text=True, timeout=120)
    assert written.returncode == 0, written.stderr[-800:]
    return _shown(capsys, label, "node", "node_modules/@playwright/test/cli.js", "test",
                  "--config=playwright.component.config.js", "musicbrainzCorrections.spec.js", "--retries=0", *grep,
                  env={"PLAYWRIGHT_COMPONENT_RUN_ID": label})


def test_the_pictures_of_every_state(capsys):
    code = _component(capsys, "pictures", "--workers=1", "--grep", "EQ-WRITTEN")
    kept = ARTIFACTS / "pictures"
    kept.mkdir(parents=True, exist_ok=True)
    for picture in [*ARTIFACTS.rglob("written-rows-*.png")]:
        if picture.parent != kept:
            shutil.copy(picture, kept / picture.name)
    assert code == 0


def test_the_edits_queues_component_cases(capsys):
    assert _component(capsys, "queue", "--workers=2", "--reporter=line") == 0


def test_the_node_cases(capsys):
    assert _shown(capsys, "node", "node", "--test", "--test-reporter=tap",
                  "tests/js/runtime/musicbrainz-corrections.test.js", "tests/js/validate-functional-shards.test.js",
                  "tests/js/ci-plan-functional.test.js", "tests/js/ci-fixture-data-contracts.test.js", kept=("not ok", "error:", "# pass", "# fail")) == 0
