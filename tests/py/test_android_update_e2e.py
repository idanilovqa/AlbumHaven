"""The in-app update leg leaves the emulator without the app: the instrumentation step after it installs
a lower version code, which Android refuses over the offered one (CI run 51282626774: 16 stable tests
never ran)."""
from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "ci" / "android-update-e2e.py"


def _load():
    spec = importlib.util.spec_from_file_location("android_update_e2e", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


e2e = _load()


class FakeDevice(e2e.Device):
    """A booted emulator whose answers to `uninstall` are scripted, one per call."""

    def __init__(self, uninstall_answers, installed=True, removes=True):
        super().__init__("adb", "emulator-5554")
        self.uninstall_answers = list(uninstall_answers)
        self.installed = installed
        self.removes = removes
        self.calls = []

    def attempt(self, args, seconds=180):
        self.calls.append(args)
        if args == ["wait-for-device"]:
            return subprocess.CompletedProcess(args, 0, "", "")
        if args == ["shell", "getprop sys.boot_completed"]:
            return subprocess.CompletedProcess(args, 0, "1\n", "")
        if args == ["shell", "pm path android"]:
            return subprocess.CompletedProcess(args, 0, "package:/system/framework/framework-res.apk\n", "")
        if args == ["shell", f"pm path {e2e.PACKAGE}"]:
            path = f"package:/data/app/{e2e.PACKAGE}/base.apk\n" if self.installed else ""
            return subprocess.CompletedProcess(args, 0 if self.installed else 1, path, "")
        if args == ["uninstall", e2e.PACKAGE]:
            code, out, err = self.uninstall_answers.pop(0)
            if code == 0 and self.removes:
                self.installed = False
            return subprocess.CompletedProcess(args, code, out, err)
        if args[:1] == ["reverse"]:
            return subprocess.CompletedProcess(args, 0, "", "")
        raise AssertionError(f"unexpected adb {args}")


def test_the_leg_ends_with_the_app_removed():
    device = FakeDevice([(0, "Success\n", "")])
    device.leave_without_the_app()
    assert not device.installed


def test_a_device_already_without_the_app_needs_no_uninstall():
    device = FakeDevice([], installed=False)
    device.leave_without_the_app()
    assert ["uninstall", e2e.PACKAGE] not in device.calls


def test_an_uninstall_cut_off_by_a_lost_transport_is_repeated():
    device = FakeDevice([(1, "", "error: closed\n"), (0, "Success\n", "")])
    device.leave_without_the_app()
    assert not device.installed


def test_a_refused_uninstall_fails_the_leg_with_adbs_answer():
    device = FakeDevice([(1, "Failure [DELETE_FAILED_INTERNAL_ERROR]\n", "")])
    with pytest.raises(RuntimeError, match=r"DELETE_FAILED_INTERNAL_ERROR"):
        device.leave_without_the_app()


def test_an_app_still_installed_after_a_successful_uninstall_fails_the_leg():
    device = FakeDevice([(0, "Success\n", "")], removes=False)
    with pytest.raises(RuntimeError, match=r"still installed"):
        device.leave_without_the_app()


def test_clean_up_prints_what_the_uninstall_answered(capsys):
    device = FakeDevice([(1, "Failure [DELETE_FAILED_INTERNAL_ERROR]\n", "")])
    device.clean_up()
    printed = capsys.readouterr().out
    assert f"adb uninstall {e2e.PACKAGE}: exit 1" in printed and "DELETE_FAILED_INTERNAL_ERROR" in printed
