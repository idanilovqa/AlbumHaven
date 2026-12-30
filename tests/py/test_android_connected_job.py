from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
_SPEC = importlib.util.spec_from_file_location("android_connected_job", REPO_ROOT / "scripts" / "ci" / "android_connected_job.py")
guard = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = guard
_SPEC.loader.exec_module(guard)

KOTLIN = """package org.example

import org.junit.Test

/** A class whose tests run in one job, one of them in another too. */
@ShellJob
@RunWith(AndroidJUnit4::class)
class PageTest {
    @Test
    fun loads() {}

    @Test
    @BatteryJob
    fun asks() {}

    private fun helper() {}

    private inner class Watch {
        fun notATest() {}
    }
}

class Other {
    @Test fun inline() {}
}
"""

CASES = """<?xml version='1.0' encoding='UTF-8' ?>
<testsuites><testsuite name="org.example.PageTest">
{cases}
</testsuite></testsuites>
"""


def results_dir(tmp_path: Path, flavor: str | None, cases: str) -> Path:
    directory = tmp_path / "connected" / "debug" / ("flavors/" + flavor if flavor else "")
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "TEST-device.xml").write_text(CASES.format(cases=cases), encoding="utf-8")
    return tmp_path


def test_discovers_each_test_with_its_own_and_its_class_annotations():
    tests = dict(guard.discover_file(KOTLIN))
    assert set(tests) == {"org.example.PageTest#loads", "org.example.PageTest#asks", "org.example.Other#inline"}
    assert {"ShellJob", "RunWith", "Test"} <= tests["org.example.PageTest#loads"]
    assert "BatteryJob" not in tests["org.example.PageTest#loads"]
    assert {"ShellJob", "BatteryJob"} <= tests["org.example.PageTest#asks"]
    assert "ShellJob" not in tests["org.example.Other#inline"]


def test_a_leg_passes_only_when_every_selected_test_ran_in_every_flavor(tmp_path, monkeypatch):
    monkeypatch.setattr(guard, "selected", lambda config, run: {"org.example.PageTest#loads", "org.example.PageTest#asks"})
    run = {"module": "app", "annotation": "ShellJob", "flavors": ["stable", "sandbox"]}
    both = '<testcase classname="org.example.PageTest" name="loads"/><testcase classname="org.example.PageTest" name="asks"><failure/></testcase>'
    results_dir(tmp_path, "stable", both)
    # The comma-list defect: the second flavor's run reported only its first test.
    results_dir(tmp_path, "sandbox", '<testcase classname="org.example.PageTest" name="loads"/>')
    errors = guard.verify_run({}, run, [tmp_path])
    assert errors == ["app ShellJob, sandbox: no result for org.example.PageTest#asks"]
    results_dir(tmp_path, "sandbox", both)
    # A failed test ran: its failure fails the Gradle step, not the guard.
    assert guard.verify_run({}, run, [tmp_path]) == []


def test_a_skipped_or_unselected_test_fails_the_leg(tmp_path, monkeypatch):
    monkeypatch.setattr(guard, "selected", lambda config, run: {"org.example.PageTest#loads"})
    results_dir(tmp_path, None, '<testcase classname="org.example.PageTest" name="loads"><skipped/></testcase>'
                '<testcase classname="org.example.PageTest" name="asks"/>')
    errors = guard.verify_run({}, {"module": "engine", "flavors": [None]}, [tmp_path])
    assert errors == [
        "engine every test, no flavor: skipped org.example.PageTest#loads",
        "engine every test, no flavor: ran without being selected: org.example.PageTest#asks",
    ]


def test_one_class_of_a_leg_is_proved_alone(tmp_path):
    name = "org.albumhaven.shell.PhoneWebHandoverTest"
    pair = [method for method, _ in guard.discover(guard.load_config(), "app") if method.startswith(f"{name}#")]
    assert len(pair) == 2

    def verify(methods, only="PhoneWebHandoverTest"):
        results_dir(tmp_path, "stable", "".join(
            f'<testcase classname="{name}" name="{method.partition("#")[2]}"/>' for method in methods))
        return guard.main(["verify", "--job", "api36-real-server", "--results", f"app={tmp_path}", "--class", only])

    assert verify(pair) == 0
    assert verify(pair[:1]) == 1
    # A class the leg does not hold proves nothing.
    assert verify(pair, "ReturnWhilePlayingTest") == 1
    # Without the class the whole leg is still asked for.
    assert guard.main(["verify", "--job", "api36-real-server", "--results", f"app={tmp_path}"]) == 1


def test_every_android_test_belongs_to_a_leg_and_every_leg_selects_tests():
    assert guard.coverage(guard.load_config()) == []


def test_a_run_in_one_flavor_only_states_why():
    config = guard.load_config()
    real_server = next(job for job in config["jobs"] if job["id"] == "api36-real-server")["runs"][0]
    assert real_server["flavors"] == ["stable"] and real_server["flavorException"]
    del real_server["flavorException"]
    assert guard.coverage(config) == [
        "api36-real-server: app RealServerJob runs only ['stable'] with no flavorException"]


def test_the_legs_run_by_annotation_never_by_a_class_list():
    config = guard.load_config()
    for job in config["jobs"]:
        for run in job["runs"]:
            if run.get("runBy"):
                continue
            command = " ".join(guard.gradle(config, run))
            assert ".class=" not in command
            if run.get("annotation"):
                assert f".annotation=org.albumhaven.shell.{run['annotation']}" in command
    shell = next(job for job in config["jobs"] if job["id"] == "api36-shell-update")["runs"][0]
    assert guard.gradle(config, shell)[3:6] == ["--continue", "connectedStableDebugAndroidTest", "connectedSandboxDebugAndroidTest"]


class _Logcat:
    """A stand-in for the `adb logcat` process: its lines, then end of stream once terminated."""

    def __init__(self, lines):
        import io
        self.stdout = io.BytesIO(b"".join(lines))
        self.terminated = False

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        return 0


COLLECTOR_LINES = [
    b"    41.100000  900  910 I example: Background concurrent copying GC freed 21MB AllocSpace bytes, paused 2.155ms total 222.523ms\n",
    b"    41.200000  900  900 D example: drew a frame\n",
    b"    41.300000  900  911 I example: WaitForGcToComplete blocked Alloc on Background for 32.412ms\n",
    b"    41.400000  203  203 I lowmemorykiller: Kill 'org.example' (900), uid 10100, oom_score_adj 900\n",
    b"    41.500000  900  900 E AndroidRuntime: java.lang.OutOfMemoryError: Failed to allocate\n",
]


def _capture(tmp_path, *, probe_status=0, lines=COLLECTOR_LINES, limit=None):
    started = []

    def popen(command, **options):
        started.append(command)
        return _Logcat(lines)

    capture = guard.LogcatCapture(tmp_path, popen=popen, call=lambda command, **options: probe_status,
                                  **({"limit": limit} if limit is not None else {}))
    capture.start()
    capture.stop()
    return capture, started


def test_a_leg_keeps_its_logcat_and_the_collector_lines_beside_it(tmp_path):
    capture, started = _capture(tmp_path)
    assert started == [["adb", "logcat", "-v", "threadtime", "-v", "monotonic", "-v", "usec"]]
    assert capture.process.terminated
    full = (tmp_path / "device-logcat.txt").read_bytes().splitlines(keepends=True)
    assert full[0] == b"# adb logcat -v threadtime -v monotonic -v usec (stamps: seconds since boot)\n"
    assert full[1:] == COLLECTOR_LINES
    kept = (tmp_path / "device-logcat-collector.txt").read_bytes().splitlines(keepends=True)
    assert kept[0] == full[0]
    assert kept[1:] == [COLLECTOR_LINES[0], COLLECTOR_LINES[2], COLLECTOR_LINES[3], COLLECTOR_LINES[4]]


def test_an_image_whose_logcat_refuses_the_monotonic_stamp_is_captured_with_wall_time_and_says_so(tmp_path):
    capture, started = _capture(tmp_path, probe_status=1)
    assert started == [["adb", "logcat", "-v", "threadtime"]]
    assert (tmp_path / "device-logcat.txt").read_bytes().startswith(b"# adb logcat -v threadtime (stamps: device wall time)\n")


def test_the_logcat_file_stops_at_its_byte_limit_and_says_what_it_left_out(tmp_path):
    lines = [b"%4d line of forty bytes in all, padded\n" % index for index in range(100)]
    assert {len(line) for line in lines} == {40}
    _capture(tmp_path, lines=lines, limit=400)
    full = (tmp_path / "device-logcat.txt").read_bytes().splitlines(keepends=True)
    assert full[1:11] == lines[:10]
    assert full[11:] == [b"# stopped at the 400 byte limit; 90 later lines (3600 bytes) are not in this file\n"]


def test_a_leg_without_adb_runs_its_tests_and_a_failing_run_still_stops_the_capture(tmp_path, monkeypatch):
    config = {"jobs": [{"id": "leg", "runs": [{"module": "app", "flavors": ["stable"]}]}],
              "modules": {"app": {"task": "connected{Flavor}DebugAndroidTest", "results": "missing"}}, "annotationPackage": "p"}
    monkeypatch.setattr(guard, "verify_run", lambda config, run, directories: [])
    ran = []
    monkeypatch.setattr(guard.subprocess, "call", lambda command, **options: ran.append(command) or 0)

    def no_adb(command, **options):
        raise FileNotFoundError("adb")

    monkeypatch.setattr(guard.subprocess, "Popen", no_adb)
    assert guard.run_job(config, "leg", tmp_path) == 0
    assert [command[0] for command in ran] == ["adb", "./gradlew"]

    stopped = []
    monkeypatch.setattr(guard.LogcatCapture, "start", lambda self: None)
    monkeypatch.setattr(guard.LogcatCapture, "stop", lambda self: stopped.append(True))

    def broken(command, **options):
        raise RuntimeError("gradle could not start")

    monkeypatch.setattr(guard.subprocess, "call", broken)
    try:
        guard.run_job(config, "leg", tmp_path)
    except RuntimeError:
        pass
    assert stopped == [True]
