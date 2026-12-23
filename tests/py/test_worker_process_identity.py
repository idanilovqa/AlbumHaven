"""A process is known by its pid and its OS start time, so a reused pid is never taken for the process that died."""

from __future__ import annotations

import subprocess
import sys
from datetime import timedelta

from music_app.worker.process_identity import process_identity, same_process


def test_the_current_process_reports_its_start_time_and_command_line():
    import os

    identity = process_identity(os.getpid())

    assert identity is not None and identity.started_at is not None
    assert "pytest" in identity.command_line or "python" in identity.command_line.lower()
    assert same_process(os.getpid(), identity.started_at)


def test_a_reused_pid_with_another_start_time_is_another_process():
    import os

    identity = process_identity(os.getpid())

    assert not same_process(os.getpid(), identity.started_at - timedelta(minutes=5))
    assert not same_process(os.getpid(), identity.started_at + timedelta(minutes=5))


def test_a_running_child_reports_its_own_command_line():
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", "albumhaven-identity-probe"])
    try:
        identity = process_identity(child.pid)
        assert identity is not None and "albumhaven-identity-probe" in identity.command_line
        assert same_process(child.pid, identity.started_at)
    finally:
        child.kill()
        child.wait(30)
    assert not same_process(child.pid, identity.started_at)
