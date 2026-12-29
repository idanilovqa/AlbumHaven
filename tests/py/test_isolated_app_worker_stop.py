"""The isolated test app's exit when it had to kill its background worker.

The chain: the app's shutdown action raises SIGTERM, whose handler raises SystemExit(0); the worker that did
not exit by itself is killed; the app must then exit with WORKER_KILLED_EXIT_CODE, and the runner
(scripts/run-playwright.cjs, tested in tests/js/run-playwright.test.js) fails a clean stop with that code.
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

# The app's own stop, as `main` runs it: handlers installed, the shutdown action's signal, the `finally`.
STOP = """
import signal, sys
from tests.e2e.support.isolatedLibraryApp import end_stop, install_shutdown_handlers

install_shutdown_handlers()
original_failure = None
try:
    {body}
except BaseException as exc:
    original_failure = exc
    raise
finally:
    end_stop(original_failure, {cleanup}, worker_killed={killed})
"""
SHUTDOWN_ACTION = "signal.raise_signal(signal.SIGTERM)"


def _exit_code(*, body=SHUTDOWN_ACTION, cleanup="None", killed):
    script = STOP.format(body=body, cleanup=cleanup, killed=killed)
    return subprocess.run([sys.executable, "-c", script], cwd=ROOT, capture_output=True, timeout=120).returncode


def test_a_requested_shutdown_that_killed_the_worker_exits_with_the_worker_killed_code():
    from tests.e2e.support.isolatedLibraryApp import WORKER_KILLED_EXIT_CODE

    assert _exit_code(killed=True) == WORKER_KILLED_EXIT_CODE == 87


def test_a_requested_shutdown_whose_worker_exited_by_itself_exits_0():
    assert _exit_code(killed=False) == 0


@pytest.mark.parametrize("killed", [True, False])
def test_a_failure_of_the_app_keeps_its_own_exit_whatever_the_worker_did(killed):
    assert _exit_code(body="raise RuntimeError('the app failed')", killed=killed) == 1
    assert _exit_code(body="sys.exit(3)", killed=killed) == 3


def test_an_app_that_ended_without_a_shutdown_request_reports_a_failed_cleanup_before_the_worker():
    assert _exit_code(body="pass", cleanup="RuntimeError('cleanup failed')", killed=True) == 1
    assert _exit_code(body="pass", killed=True) == 87


def test_the_runner_reads_the_same_exit_code():
    runner = (ROOT / "scripts" / "run-playwright.cjs").read_text(encoding="utf-8")
    [code] = re.findall(r"const ISOLATED_APP_WORKER_KILLED_EXIT_CODE = (\d+);", runner)
    from tests.e2e.support.isolatedLibraryApp import WORKER_KILLED_EXIT_CODE

    assert int(code) == WORKER_KILLED_EXIT_CODE
    assert "child.exitCode === ISOLATED_APP_WORKER_KILLED_EXIT_CODE" in runner
