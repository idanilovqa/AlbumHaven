"""Evidence only, never merged: Node cases started from the focused gate, whose own selection takes none."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.skipif(os.environ.get("GITHUB_ACTIONS") != "true", reason="Runs on a hosted runner only.")


def _green(capsys, *command, timeout=600):
    done = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout)
    text = f"\n===== {' '.join(command[:3])}: {done.returncode}\n{done.stdout[-9000:]}{done.stderr[-1500:]}"
    with capsys.disabled():
        print(text.encode("ascii", "replace").decode(), flush=True)
    return done.returncode == 0


def test_the_page_bundle_is_built_from_the_joined_scripts(capsys):
    assert _green(capsys, "node", "scripts/build-runtime-bundle.cjs")
    assert _green(capsys, "node", "scripts/component-manifest.cjs", "--write")


def test_the_node_cases(capsys):
    assert _green(capsys, "node", "--test", "--test-reporter=spec", "tests/js/runtime/musicbrainz-unlinked-album.test.js",
                  "tests/js/validate-functional-shards.test.js", "tests/js/ci-plan-functional.test.js")
