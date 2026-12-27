"""Trial branch only, never merged: runs tests/trial/chromeStackProfiler.mjs and shows its lines in the job log."""
import os
import subprocess
from pathlib import Path


def test_chrome_with_and_without_its_stack_profiler(capsys):
    root = Path(__file__).resolve().parents[2]
    with capsys.disabled():
        process = subprocess.Popen(["node", "tests/trial/chromeStackProfiler.mjs"], cwd=root, env=os.environ.copy(),
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8")
        lines = []
        for line in process.stdout:
            print(line, end="", flush=True)
            lines.append(line)
    assert process.wait() == 0
    assert any(line.startswith('[trial] {"on"') for line in lines)
