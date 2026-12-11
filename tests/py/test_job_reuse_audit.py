"""The P9-CI-046(b) read audit records repository files opened and folders listed."""

import os
import subprocess
import sys
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parents[2]

_PROBE = """
import os, sys
sys.path.insert(0, os.getcwd())
from tests.py import job_reuse_audit
job_reuse_audit.install()
open("pytest.ini").close()
os.listdir("tests/ci")
os.listdir(os.path.dirname(os.getcwd()))
job_reuse_audit.write()
"""


def test_the_audit_records_repository_opens_and_listings_only(tmp_path):
    target = tmp_path / "reads.txt"
    environment = {**os.environ, "JOB_REUSE_AUDIT": str(target)}
    subprocess.run([sys.executable, "-c", _PROBE], cwd=REPOSITORY, env=environment, check=True)
    reads = target.read_text(encoding="utf-8").splitlines()
    assert "pytest.ini" in reads
    assert "tests/ci/" in reads
    assert all(not read.startswith("..") and ":" not in read for read in reads)


def test_the_audit_stays_off_without_its_variable(tmp_path):
    environment = {key: value for key, value in os.environ.items() if key != "JOB_REUSE_AUDIT"}
    probe = "import os, sys\nsys.path.insert(0, os.getcwd())\nfrom tests.py import job_reuse_audit\nprint(job_reuse_audit.install())"
    result = subprocess.run([sys.executable, "-c", probe], cwd=REPOSITORY, env=environment, check=True, capture_output=True, text=True)
    assert result.stdout.strip() == "False"
