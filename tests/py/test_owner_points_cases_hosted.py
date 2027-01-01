"""Evidence only, never merged: component and Node cases started from the focused gate, whose own selection takes none."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
COMPONENT = ("tagEditConfirmMusicBrainz.spec.js", "tagEditorMusicBrainzHints.spec.js", "tagEditorNewAlbumWarning.spec.js",
             "problematicGoneEntry.spec.js")
NODE = ("runtime/musicbrainz-tag-warnings.test.js", "runtime/musicbrainz-problematic-files.test.js",
        "runtime/musicbrainz-corrections.test.js", "runtime/utility-problematic-load-diagnostics.test.js",
        "runtime/album-details-components.test.js", "runtime/alert-components.test.js",
        "runtime/bootstrap-utility-event-handlers.test.js", "runtime/utility-list-builders.test.js",
        "validate-functional-shards.test.js", "ci-plan-functional.test.js", "ci-fixture-data-contracts.test.js",
        "check-e2e-production-parity.test.js")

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


def test_the_component_cases(capsys):
    written = subprocess.run(["node", "scripts/component-manifest.cjs", "--write"], cwd=ROOT, capture_output=True,
                             text=True, timeout=120)
    assert written.returncode == 0, written.stderr[-800:]
    assert _shown(capsys, "components", "node", "node_modules/@playwright/test/cli.js", "test",
                  "--config=playwright.component.config.js", *COMPONENT, "--retries=0", "--workers=2", "--reporter=line",
                  env={"PLAYWRIGHT_COMPONENT_RUN_ID": "points"}) == 0


def test_the_node_cases(capsys):
    assert _shown(capsys, "node", "node", "--test", "--test-reporter=tap", *(f"tests/js/{name}" for name in NODE),
                  kept=("not ok", "error:", "# pass", "# fail")) == 0
