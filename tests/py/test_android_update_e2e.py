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


# ---- The download's own evidence: a failed update case explains itself from its log ----


def _serve(apk: bytes):
    import threading

    origin = e2e.Origin({"apkSize": len(apk)}, apk)
    threading.Thread(target=origin.serve_forever, daemon=True).start()
    return origin, origin.server_address[1]


def _get(port, headers=None):
    import http.client

    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    connection.request("GET", e2e.DOWNLOAD_PATH, headers=headers or {})
    response = connection.getresponse()
    body = response.read()
    connection.close()
    return response.status, response.getheader("Content-Range"), body


def _get_and_hang_up(port, read):
    """Asks for the APK, reads [read] bytes and closes the connection, as DownloadManager does when it pauses."""
    import socket

    with socket.create_connection(("127.0.0.1", port), timeout=30) as connection:
        connection.sendall(f"GET {e2e.DOWNLOAD_PATH} HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".encode())
        connection.recv(read)
        connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\x01\x00\x00\x00\x00\x00\x00\x00")


def _settled(origin, count):
    import time

    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        with origin.lock:
            records = list(origin.downloads)
        if len(records) >= count and all(r["sent"] == r["length"] or r["error"] for r in records):
            return
        time.sleep(0.05)
    raise AssertionError(f"downloads never settled: {origin.download_record()}")


def test_a_whole_download_and_a_resumed_range_are_recorded_with_their_bytes():
    apk = bytes(range(256)) * 4096  # 1 MiB
    origin, port = _serve(apk)
    try:
        assert _get(port)[2] == apk
        status, content_range, body = _get(port, {"Range": f"bytes={len(apk) - 1000}-"})
        assert (status, content_range, body) == (206, f"bytes {len(apk) - 1000}-{len(apk) - 1}/{len(apk)}", apk[-1000:])
        _settled(origin, 2)
        record = origin.download_record()
        assert record[0].endswith(f"GET range=- status=200 sent={len(apk)}/{len(apk)}")
        assert record[1].endswith(f"GET range=bytes={len(apk) - 1000}- status=206 sent=1000/1000")
        assert origin.served_coverage() == f"bytes sent cover {len(apk)} of the manifest's {len(apk)}"
    finally:
        origin.shutdown()


def test_a_connection_the_device_closes_early_is_marked_and_its_gap_counted():
    apk = b"x" * (32 * 1024 * 1024)  # far more than the socket buffers hold
    origin, port = _serve(apk)
    try:
        _get_and_hang_up(port, 10)
        _settled(origin, 1)
        (line,) = origin.download_record()
        assert "ended early (" in line
        with origin.lock:
            sent = origin.downloads[0]["sent"]
        assert 0 <= sent < len(apk)
        assert origin.served_coverage() == f"bytes sent cover {sent} of the manifest's {len(apk)} ({len(apk) - sent} never sent)"
    finally:
        origin.shutdown()


def test_a_head_request_is_recorded_and_sends_no_bytes():
    import http.client

    origin, port = _serve(b"apk")
    try:
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        connection.request("HEAD", e2e.DOWNLOAD_PATH)
        assert connection.getresponse().getheader("Accept-Ranges") == "bytes"
        connection.close()
        assert origin.download_record()[0].endswith("HEAD range=- status=200 sent=0/0")
        assert origin.served_coverage() == "bytes sent cover 0 of the manifest's 3 (3 never sent)"
    finally:
        origin.shutdown()


def test_a_failed_case_prints_its_downloads_and_a_size_mismatch_prints_the_bytes_sent():
    source = SCRIPT.read_text(encoding="utf-8")
    failure = source[source.index("except Exception as failure:  # Every case runs"):source.index("        finally:\n            try:\n                print(\"  processes:")]
    assert 'print("  downloads:' in failure
    assert 'failed:size_mismatch' in failure and "served_coverage()" in failure
    assert "DownloadManager|DownloadProvider" in source


# ---- An update the app gave up on fails its case at once, with the app's own reason ----


def _pressing(monkeypatch, states, button=None):
    """An update pressed once, whose app reported [states]; no device answers and no time passes."""
    origin = e2e.Origin({}, b"apk")
    origin.server_close()
    origin.reports = [(1.0, "pressed", "updates.download"), *((2.0, "state", state) for state in states)]
    device = FakeDevice([])
    monkeypatch.setattr(device, "shell", lambda command, check=True: "")
    monkeypatch.setattr(e2e, "installer_button", lambda _device: button)
    clock = [1000.0]
    monkeypatch.setattr(e2e.time, "time", lambda: clock[0])
    monkeypatch.setattr(e2e.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    return device, origin, clock


@pytest.mark.parametrize("failed", ["failed", "failed:hash_mismatch"])
@pytest.mark.parametrize("decline_overlay", [False, True])
def test_a_failed_update_ends_the_wait_at_once_with_the_apps_own_state(monkeypatch, failed, decline_overlay):
    device, origin, clock = _pressing(monkeypatch, ["available", "downloading", "verifying", failed])
    with pytest.raises(AssertionError, match=rf"the update failed before .*: {failed}; states: .*'verifying'"):
        e2e.press_update_once(device, origin, decline_overlay)
    assert clock[0] == 1000.0


def test_an_installer_that_never_shows_still_gets_its_180_seconds(monkeypatch):
    device, origin, clock = _pressing(monkeypatch, ["available", "downloading"])
    with pytest.raises(AssertionError, match="Timed out waiting for Android's install confirmation"):
        e2e.press_update_once(device, origin, False)
    assert clock[0] == 1180.0


def test_a_failure_reported_as_the_installer_shows_fails_the_case(monkeypatch):
    states = ["available", "downloading", "verifying", "installing"]
    device, origin, _clock = _pressing(monkeypatch, states, button="[0,0][1,1]")
    assert e2e.press_update_once(device, origin, False) == "[0,0][1,1]"

    def shown_as_it_fails(_device):
        origin.reports.append((3.0, "state", "failed:insufficient_storage"))
        return "[0,0][1,1]"

    monkeypatch.setattr(e2e, "installer_button", shown_as_it_fails)
    with pytest.raises(AssertionError, match="the update failed.*failed:insufficient_storage"):
        e2e.press_update_once(device, origin, False)


def test_the_failure_extract_keeps_the_download_lines_config_updater_would_crowd_out(monkeypatch):
    wanted = "12-24 14:16:14.296 V/DownloadManager( 1814): Deleting /files/updates/update-1.apk via provider delete"
    noise = "12-24 14:16:34.225 D/ConfigUpdater( 3499): Got DownloadManager service"
    device = FakeDevice([])
    monkeypatch.setattr(device, "run", lambda *args, check=True: "\n".join([wanted, *[noise] * 300]) if "logcat" in args else "")
    monkeypatch.setattr(device, "shell", lambda command, check=True: "")
    details = e2e.failure_details(device)
    assert wanted in details and "ConfigUpdater" not in details
