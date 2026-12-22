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
