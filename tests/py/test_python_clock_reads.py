"""Which contract tests a heavy gate may take over: one whose source reads a clock never is (scripts/ci/python_clock_reads.py)."""

import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "ci" / "python_clock_reads.py"
HEAD = "import time\nfrom time import monotonic\nfrom datetime import datetime, timedelta, timezone\n"


def _answers(tmp_path, files, tests):
    for name, source in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
    ran = subprocess.run([sys.executable, "-I", str(SCRIPT), str(tmp_path)], input=json.dumps(tests), capture_output=True, text=True, check=True)
    return json.loads(ran.stdout)


def _one(tmp_path, body, files=None):
    test = "tests/py/test_a.py::test_a"
    source = {"tests/py/conftest.py": "", "tests/py/test_a.py": HEAD + body, **(files or {})}
    return _answers(tmp_path, source, [test])[test]


def test_a_test_that_checks_an_elapsed_time_is_named(tmp_path):
    for number, body in enumerate((
        "def test_a():\n    started = time.perf_counter()\n    work()\n    assert time.perf_counter() - started < 1\n",
        "def test_a():\n    a = time.perf_counter()\n    work()\n    b = time.perf_counter()\n    assert b - a < 1\n",
        "def test_a():\n    started = monotonic()\n    work()\n    check(monotonic() - started)\n",
        "def test_a():\n    started = time.time()\n    work()\n    assert time.time() - started < 1\n",
        "def test_a():\n    started = datetime.now(timezone.utc)\n    work()\n    taken = datetime.now(timezone.utc) - started\n    assert taken < timedelta(seconds=1)\n",
        "def test_a():\n    started = work()\n    assert datetime.now() < started\n",
        "def _now():\n    return time.time()\n\ndef test_a():\n    assert _now() - 5 < work()\n",
        "def test_a():\n    leases = Tracker(clock=time.monotonic)\n",
    )):
        assert "reads a clock" in (_one(tmp_path / str(number), body) or ""), body


def test_a_clock_is_found_through_helpers_fixtures_and_imported_modules(tmp_path):
    timed = "    started = time.perf_counter()\n    assert time.perf_counter() - started < 1\n"
    for number, (body, files) in enumerate((
        (f"def _wait(\n    value,\n) -> None:\n    text = '''\nnot code\n'''\n{timed}\ndef test_a():\n    _wait(1)\n", {}),
        ("class Probe:\n    def stop(self):\n        assert time.monotonic() < 1\n\ndef test_a():\n    Probe()\n", {}),
        ("def test_a(timed):\n    pass\n", {"tests/py/conftest.py": f"import time\n\ndef timed():\n{timed}"}),
        ("@pytest.mark.usefixtures('timed')\ndef test_a():\n    pass\n", {"tests/py/conftest.py": f"import time\n\ndef timed():\n{timed}"}),
        ("from tests.py.helper import wait as pause\n\ndef test_a():\n    pause()\n", {"tests/py/helper.py": f"import time\n\ndef wait():\n{timed}"}),
        ("from tests.py import helper\n\ndef test_a():\n    helper.wait()\n", {"tests/py/helper.py": f"import time\n\ndef wait():\n{timed}"}),
    )):
        assert "reads a clock" in (_one(tmp_path / str(number), body, files) or ""), body


def test_a_moment_written_as_data_and_an_operation_counter_check_no_time(tmp_path):
    for number, body in enumerate((
        "def test_a():\n    assert work() == 1\n",
        "def test_a():\n    row = {'last_scan': time.time(), 'seen': datetime.now(timezone.utc) - timedelta(days=1)}\n    assert work(row) == 1\n",
        "def test_a():\n    started = time.perf_counter()\n    work()\n    counts.count('lock_wait_ms', (time.perf_counter() - started) * 1000)\n",
    )):
        assert _one(tmp_path / str(number), body) is None, body


def test_a_test_whose_source_cannot_be_read_has_a_reason(tmp_path):
    answers = _answers(tmp_path, {"tests/py/conftest.py": "", "tests/py/test_a.py": "def broken(:\n", "tests/py/test_b.py": HEAD},
                       ["tests/py/test_a.py::test_a", "tests/py/test_b.py::test_b", "tests/py/test_c.py::test_c"])
    assert all("cannot be read" in reason for reason in answers.values()) and len(answers) == 3
