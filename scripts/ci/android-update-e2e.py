#!/usr/bin/env python3
"""In-app update end to end on an emulator: the owner's 2026-11-09 phone reports.

One press of Update downloads, verifies and installs the newer APK (Android's own confirmation is
the only other tap); once Android has replaced the package, the new version reopens itself on the
page Update was pressed on when "Appear on top" is allowed, without showing the old version's
picture of that page; without it, and with notifications allowed, it posts "Album Haven updated".
Both still happen when Android loses its replacement broadcast, as it does when it starts the app's
screen from the removed package mid-replacement.

A local server, reached by the device through `adb reverse`, is the debug build's origin
(-PalbumHavenDevOrigin=http://127.0.0.1:18765): it serves the page, which drives the bridge as the
web's Update button does, the update manifest and the newer APK. Usage:

  android-update-e2e.py --serial emulator-5554 --old app-v1.apk --new app-v2.apk
"""

import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
import xml.etree.ElementTree as ElementTree
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

PACKAGE = "org.albumhaven.app"
ACTIVITY = f"{PACKAGE}/org.albumhaven.shell.ShellActivity"
# Hears Android's replacement broadcast (MY_PACKAGE_REPLACED); a disabled component stays disabled in the update.
UPDATED_RECEIVER = f"{PACKAGE}/org.albumhaven.shell.updates.UpdatedReceiver"
INSTALL_RECEIVER = f"{PACKAGE}/org.albumhaven.shell.updates.UpdateInstallReceiver"
DEV_PORT = 18765
ORIGIN = f"http://127.0.0.1:{DEV_PORT}"
# Album Details open at phone width: the web app keeps it in the address (mobile_page, mobile_album).
UPDATE_PAGE = "/library?artist=Update%20Target&mobile_page=album&mobile_album=update-target"
APK_NAME = "album-haven-update.apk"
# The short-lived link the signed APK exchange hands out (ArtifactHttp.DOWNLOAD_PATH).
DOWNLOAD_PATH = "/artifacts/android/download/album-haven-update." + "d" * 43
INSTALLER_PACKAGES = ("com.google.android.packageinstaller", "com.android.packageinstaller")
# The reopened page is held back this long, so what covers it before it draws can be seen.
REOPEN_HOLD_SECONDS = 5
# The APK is sent in pieces this size, so the bytes a closed connection got are counted.
DOWNLOAD_CHUNK = 64 * 1024
# The emulator's adb connection can drop around a reinstall. A command it cut off is repeated once the
# device is back, at most this many times in all; every command here is safe to repeat.
TRANSPORT_LOST = re.compile(r"device offline|error: closed|device '[^']*' not found|no devices/emulators found")
ADB_ATTEMPTS = 3
READY_SECONDS = 180
# A fresh emulator reports sys.boot_completed before it has a validated network, and its attestation keys
# come from remote key provisioning over that network; without them every device key fails (run
# 51083253457: OUT_OF_KEYS_PENDING_INTERNET_CONNECTIVITY, so the first case's check ended device_unsupported).
ONLINE_SECONDS = 300

PAGE = """<!doctype html><title>Update Target</title><body style="background:#2a6">Update Target
<script>
if (location.pathname === '/') location.replace('UPDATE_PAGE');
// A report that does not arrive says why in logcat (chromium's console lines).
const report = (event, value) => fetch('/report?' + new URLSearchParams({ event, value }))
  .catch((error) => console.error('report ' + event + ' failed: ' + error));
const send = (name) => AlbumHavenBridge.postMessage(JSON.stringify({
  protocol: 1, id: crypto.randomUUID(), type: 'command', name, payload: name === 'bridge.handshake'
    ? { protocolMin: 1, protocolMax: 1 } : {},
}));
let pressed = false;
const follow = (state) => {
  // '/' is leaving for the update page: an Update pressed there would start the download while
  // leaving the page cut off its reports, so only the update page follows the state.
  if (location.pathname === '/') return;
  report('state', state.state + (state.reason ? ':' + state.reason : ''));
  if (state.state === 'idle' || state.state === 'upToDate') send('updates.check');
  // The web's Update button, pressed once.
  if (state.state === 'available' && !pressed) {
    pressed = true;
    report('pressed', 'updates.download');
    send('updates.download');
  }
};
AlbumHavenBridge.onmessage = (event) => {
  const message = JSON.parse(event.data);
  if (message.name === 'bridge.handshake') {
    report('handshake', location.pathname + location.search);
    if (message.payload.updates) follow(message.payload.updates);
  } else if (message.name === 'updates.state') {
    follow(message.payload);
  }
};
send('bridge.handshake');
</script>""".replace("UPDATE_PAGE", UPDATE_PAGE)


class Origin(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, manifest: dict, apk: bytes):
        super().__init__(("127.0.0.1", 0), Handler)
        self.manifest = json.dumps(manifest).encode()
        self.apk = apk
        self.etag = f'"{hashlib.sha256(apk).hexdigest()[:32]}"'
        self.lock = threading.Lock()
        self.reports: list[tuple[float, str, str]] = []
        self.pages: list[tuple[float, str]] = []
        self.hold_after = None  # Pages asked for after this time are held back.
        self.held = threading.Event()
        # Every request for the APK: when, method, Range, status, bytes sent and whether the device closed
        # the connection before the answer ended, so a failed download explains itself.
        self.downloads: list[dict] = []

    def download_record(self) -> list[str]:
        with self.lock:
            return [
                f"{time.strftime('%H:%M:%S', time.gmtime(d['at']))}.{int(d['at'] % 1 * 1000):03d}Z {d['method']} "
                f"range={d['range'] or '-'} status={d['status']} sent={d['sent']}/{d['length']}"
                + (f" ended early ({d['error']})" if d["error"] else "")
                for d in self.downloads
            ]

    def served_coverage(self) -> str:
        """Which bytes of the APK the device was sent, across every request, against the manifest's size."""
        with self.lock:
            spans = sorted((d["offset"], d["offset"] + d["sent"]) for d in self.downloads if d["method"] == "GET" and d["sent"])
        covered, end = 0, 0
        for start, stop in spans:
            if stop > end:
                covered += stop - max(start, end)
                end = stop
        size = len(self.apk)
        return f"bytes sent cover {covered} of the manifest's {size}" + ("" if covered == size else f" ({size - covered} never sent)")

    def reported(self, event: str, after: float = 0) -> list[str]:
        with self.lock:
            return [value for at, name, value in self.reports if name == event and at > after]

    def pages_after(self, after: float) -> list[str]:
        with self.lock:
            return [path for at, path in self.pages if at > after]


class Handler(BaseHTTPRequestHandler):
    server: Origin

    def log_message(self, *args):
        pass

    def respond(self, status: int, body: bytes, content_type: str):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parts = urlsplit(self.path)
        server = self.server
        if parts.path == "/report":
            query = parse_qs(parts.query)
            with server.lock:
                server.reports.append((time.time(), query["event"][0], query["value"][0]))
            return self.respond(204, b"", "text/plain")
        if parts.path == "/artifacts/android/stable/manifest.json":
            return self.respond(200, server.manifest, "application/json")
        if parts.path == DOWNLOAD_PATH:
            return self.download()
        if parts.path in ("/", "/library"):
            now = time.time()
            with server.lock:
                server.pages.append((now, self.path))
            if server.hold_after is not None and now > server.hold_after:
                server.held.set()
                time.sleep(REOPEN_HOLD_SECONDS)
            return self.respond(200, PAGE.encode(), "text/html")
        return self.respond(404, b"{}", "application/json")

    def download(self):
        """Serves the APK as the real server's FileResponse does: with an ETag, resuming from a `bytes=N-` range.

        Android's DownloadManager stops and resumes a running download when its job is rescheduled
        (common just after boot). It fails the download without an ETag ("CANNOT_RESUME") or on a 200
        to its range ("Expected partial, but received OK").
        """
        apk = self.server.apk
        start = re.fullmatch(r"bytes=(\d+)-", self.headers.get("Range") or "")
        offset = int(start.group(1)) if start else 0
        record = {"at": time.time(), "method": "GET", "range": self.headers.get("Range"), "status": 206 if start else 200,
                  "offset": offset, "length": len(apk) - offset, "sent": 0, "error": None}
        with self.server.lock:
            self.server.downloads.append(record)
        self.send_response(record["status"])
        self.send_header("Content-Type", "application/vnd.android.package-archive")
        if start:
            self.send_header("Content-Range", f"bytes {offset}-{len(apk) - 1}/{len(apk)}")
        self.send_header("Content-Length", str(len(apk) - offset))
        self.send_header("ETag", self.server.etag)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            for at in range(offset, len(apk), DOWNLOAD_CHUNK):
                piece = apk[at:at + DOWNLOAD_CHUNK]
                self.wfile.write(piece)
                record["sent"] += len(piece)
        except OSError as closed:  # The device closed the connection: DownloadManager pausing or giving up.
            record["error"] = type(closed).__name__

    def do_HEAD(self):
        if urlsplit(self.path).path != DOWNLOAD_PATH:
            return self.respond(404, b"", "text/plain")
        with self.server.lock:
            self.server.downloads.append({"at": time.time(), "method": "HEAD", "range": self.headers.get("Range"), "status": 200,
                                          "offset": 0, "length": 0, "sent": 0, "error": None})
        self.send_response(200)
        self.send_header("Content-Length", str(len(self.server.apk)))
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()

    def do_POST(self):
        """The signed-artifact steps (music_app/services/android_artifact_access.py) with every key and signature accepted."""
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        path = urlsplit(self.path).path
        if path == "/artifacts/android/challenge":
            body = {"challenge": base64.urlsafe_b64encode(os.urandom(32)).decode().rstrip("=")}
        elif path == "/artifacts/android/attest":
            body = {"deviceKey": str(uuid.uuid4())}
        elif path == f"/artifacts/android/stable/{APK_NAME}":
            body = {"path": DOWNLOAD_PATH}
        else:
            body = {"protocol": 1, "claimToken": "update-e2e"}
        self.respond(200, json.dumps(body).encode(), "application/json")

    do_PUT = do_POST
    do_DELETE = do_POST


class Device:
    def __init__(self, adb: str, serial: str):
        self.serial = serial
        self.adb = [adb, "-s", serial]
        self.reverse_ports: tuple[int, int] | None = None

    def attempt(self, args: list[str], seconds: float = 180) -> subprocess.CompletedProcess:
        return subprocess.run(self.adb + args, capture_output=True, text=True, timeout=seconds)

    def run(self, *args: str, check: bool = True) -> str:
        for tries in range(1, ADB_ATTEMPTS + 1):
            result = self.attempt(list(args))
            lost = result.returncode != 0 and TRANSPORT_LOST.search(result.stdout + result.stderr)
            if not lost or tries == ADB_ATTEMPTS:
                break
            print(f"adb {' '.join(args)}: {result.stderr.strip()}; reconnecting (attempt {tries} of {ADB_ATTEMPTS})", flush=True)
            self.recover()
        if check and result.returncode != 0:
            raise RuntimeError(f"adb {' '.join(args)} failed: {result.stdout}{result.stderr}")
        return result.stdout

    def recover(self):
        """Waits until the device is back on adb, booted, with its package manager answering, and the
        reverse port, which a dropped connection loses, is restored."""
        deadline = time.time() + READY_SECONDS
        while True:
            left = deadline - time.time()
            if left <= 0:
                raise RuntimeError(
                    f"{self.serial} was not back on adb with sys.boot_completed=1 and the package manager "
                    f"answering and the reverse port restored within {READY_SECONDS} s"
                )
            try:
                self.attempt(["wait-for-device"], left)
                booted = self.attempt(["shell", "getprop sys.boot_completed"], 30).stdout.strip() == "1"
                if booted and "package:" in self.attempt(["shell", "pm path android"], 30).stdout:
                    if not self.reverse_ports:
                        return
                    device_port, host_port = self.reverse_ports
                    restored = self.attempt(["reverse", f"tcp:{device_port}", f"tcp:{host_port}"], 30)
                    if restored.returncode == 0:
                        return
                    # The connection can drop again; any other refusal will not change by waiting.
                    if not TRANSPORT_LOST.search(restored.stdout + restored.stderr):
                        raise RuntimeError(f"adb reverse tcp:{device_port} was refused: {restored.stdout}{restored.stderr}")
            except subprocess.TimeoutExpired:
                pass
            time.sleep(1)

    def reverse(self, device_port: int, host_port: int):
        self.reverse_ports = (device_port, host_port)
        self.run("reverse", f"tcp:{device_port}", f"tcp:{host_port}")

    def clean_up(self):
        """Best effort, never waiting for a lost device: the next case recovers it or fails on its own.
        What adb answered is printed, so a cleanup that left the app shows (leave_without_the_app)."""
        self.reverse_ports = None
        for args in (["reverse", "--remove", f"tcp:{DEV_PORT}"], ["uninstall", PACKAGE]):
            try:
                result = self.attempt(args, 60)
                answer = f"exit {result.returncode}: {(result.stdout + result.stderr).strip()}"
            except subprocess.TimeoutExpired:
                answer = "no answer within 60 s"
            print(f"  clean up: adb {' '.join(args)}: {answer}", flush=True)

    def leave_without_the_app(self):
        """When the leg ends the app is gone: the instrumentation step after it installs a lower version
        code, which Android refuses over the offered one (run 51282626774: no stable test ran). Its only
        install session is committed once install_confirmed sees the new version, and uninstalling an
        installer abandons its sessions, so nothing lands after this check."""
        self.recover()
        if "package:" in self.shell(f"pm path {PACKAGE}", check=False):
            self.run("uninstall", PACKAGE)
        left = self.shell(f"pm path {PACKAGE}", check=False).strip()
        if "package:" in left:
            raise RuntimeError(f"{PACKAGE} is still installed after its uninstall: {left}")

    def shell(self, command: str, check: bool = True) -> str:
        return self.run("shell", command, check=check)

    def nodes(self) -> list[ElementTree.Element]:
        for _ in range(3):
            if "dumped" in self.shell("uiautomator dump /sdcard/e2e-ui.xml", check=False):
                return list(ElementTree.fromstring(self.shell("cat /sdcard/e2e-ui.xml")).iter("node"))
            time.sleep(1)
        return []

    def tap(self, bounds: str):
        left, top, right, bottom = map(int, re.findall(r"\d+", bounds))
        self.shell(f"input tap {(left + right) // 2} {(top + bottom) // 2}")

    def version_code(self) -> int | None:
        found = re.search(r"versionCode=(\d+)", self.shell(f"dumpsys package {PACKAGE}", check=False))
        return int(found.group(1)) if found else None

    def resumed(self) -> bool:
        activities = self.shell("dumpsys activity activities")
        short = ACTIVITY.replace("org.albumhaven.shell.", ".")
        return any(ACTIVITY in line or short in line for line in activities.splitlines() if "ResumedActivity" in line)

    def install_fresh(self, apk: Path, overlay: bool):
        # A confirmation an earlier case left open would cover this one's.
        for installer in INSTALLER_PACKAGES:
            self.shell(f"am force-stop {installer}", check=False)
        self.shell("input keyevent KEYCODE_HOME")
        self.run("uninstall", PACKAGE, check=False)
        self.run("install", "-r", "-g", str(apk))
        self.recover()
        self.shell(f"appops set {PACKAGE} REQUEST_INSTALL_PACKAGES allow")
        self.shell(f"appops set {PACKAGE} SYSTEM_ALERT_WINDOW {'allow' if overlay else 'deny'}")
        # Unrestricted, so the battery offer never covers the update: it showed on a fresh emulator
        # once BatteryPromptTest no longer ran before these cases on the same one (Q52's legs).
        self.shell(f"dumpsys deviceidle whitelist +{PACKAGE}")


def online_with_attestation_keys(device: Device) -> float:
    """Waits, polling the device's own state, until its default network is validated and, where Android
    provisions attestation keys remotely, a provisioned key is there. Returns the seconds it waited."""
    started = time.time()

    def validated() -> bool:
        state = device.shell("dumpsys connectivity", check=False)
        default = re.search(r"^Active default network: (\d+)", state, re.M)
        return bool(default) and any(
            f"NetworkAgentInfo{{network{{{default.group(1)}}}" in line and "IS_VALIDATED" in line
            for line in state.splitlines()
        )

    wait("a validated default network on the device", validated, ONLINE_SECONDS)
    if device.shell("service check remote_provisioning", check=False).strip().endswith(": found"):
        # Prints the chain of a provisioned key, assigning one to the shell; fails while none is provisioned.
        wait(
            "a remotely provisioned attestation key",
            lambda: "BEGIN CERTIFICATE" in device.shell("cmd remote_provisioning certify default", check=False),
            max(1.0, ONLINE_SECONDS - (time.time() - started)),
        )
    return time.time() - started


def wait(what: str, condition, seconds: float = 90):
    deadline = time.time() + seconds
    while time.time() < deadline:
        value = condition()
        if value:
            return value
        time.sleep(0.5)
    raise AssertionError(f"Timed out waiting for {what}")


def expect(condition: bool, message: str):
    if not condition:
        raise AssertionError(message)


def installer_button(device: Device):
    """The bounds of the button on Android's confirmation for this update that installs it."""
    for node in device.nodes():
        if node.get("package") in INSTALLER_PACKAGES and node.get("text", "").strip().upper() in ("UPDATE", "INSTALL"):
            return node.get("bounds")
    return None


def expect_no_failure(origin: Origin, before: str):
    """The app never leaves a failed state by itself, so a wait that sees one ends there, with the app's own reason."""
    states = origin.reported("state")
    failed = next((state for state in states if state.startswith("failed")), None)
    expect(failed is None, f"the update failed before {before}: {failed}; states: {states}")


def press_update_once(device: Device, origin: Origin, decline_overlay: bool):
    def unless_failed(what: str, condition, seconds: float = 90):
        def checked():
            expect_no_failure(origin, what)
            return condition()

        return wait(what, checked, seconds)

    device.shell(f"am start -W -n {ACTIVITY}")
    if decline_overlay:
        # The first Update asks once for "Appear on top"; the user comes back without allowing it.
        unless_failed("the Appear on top setting", lambda: "com.android.settings" in device.shell("dumpsys window | grep mCurrentFocus"))
        device.shell("input keyevent KEYCODE_BACK")
    button = unless_failed("Android's install confirmation", lambda: installer_button(device), 180)
    expect(origin.reported("pressed") == ["updates.download"], f"Update pressed {origin.reported('pressed')}")
    states = origin.reported("state")
    for state in ("available", "downloading", "verifying", "installing"):
        expect(state in states, f"no {state} state in {states}")
    expect_no_failure(origin, "its confirmation was used")
    return button


def install_confirmed(device: Device, origin: Origin, button: str, new_version: int) -> float:
    origin.hold_after = time.time()
    device.tap(button)
    wait("the package replaced", lambda: device.version_code() == new_version, 180)
    device.recover()
    return origin.hold_after


def open_from_the_launcher(device: Device) -> float:
    """The user opens the app as its icon does; returns when."""
    opened_at = time.time()
    device.shell(f"am start -W -a android.intent.action.MAIN -c android.intent.category.LAUNCHER -n {ACTIVITY}")
    return opened_at


def relaunch_clearing_the_task(device: Device) -> float:
    """As One UI starts the app again right after an update: its launcher entry, clearing the task."""
    relaunched_at = time.time()
    device.shell(f"am start -W -a android.intent.action.MAIN -c android.intent.category.LAUNCHER -f 0x10008000 -n {ACTIVITY}")
    return relaunched_at


def shows_the_update_page(device: Device, origin: Origin, after: float, what: str):
    """The app asked for the update page, and only it (never Home), the page itself answered, and its
    own text is on the app's screen."""
    wait(f"{what}: the update page's handshake", lambda: UPDATE_PAGE in origin.reported("handshake", after=after), 60)
    pages = origin.pages_after(after)
    expect(pages and all(page == UPDATE_PAGE for page in pages), f"{what}: opened {pages}, not only {UPDATE_PAGE}")
    handshakes = origin.reported("handshake", after=after)
    expect(all(page == UPDATE_PAGE for page in handshakes), f"{what}: pages answered from {handshakes}, not only {UPDATE_PAGE}")
    wait(
        f"{what}: the update page's own text on the app's screen",
        lambda: any(node.get("package") == PACKAGE and node.get("text") == "Update Target" for node in device.nodes()),
        30,
    )


def lose_the_replace_broadcast(device: Device):
    """What Android does when it starts the app's screen from the removed package as it replaces it:
    that process fails, and the replacement broadcast with it."""
    # The change ends the app's processes when Android sends its PACKAGE_CHANGED broadcast, which the
    # package manager posts after `pm disable` has returned; an app started in between is ended as it
    # starts (wm_finish_activity starting-proc-removed) and the case never sees it. So a process of the
    # app runs first, and the case goes on once the change has ended it. PackageInstaller's status
    # receiver, sent nothing about a session, does nothing; only root may reach it and change the state.
    device.shell(f"su 0 am broadcast -n {INSTALL_RECEIVER}")
    running = wait("a process of the app", lambda: device.shell(f"pidof {PACKAGE}", check=False).strip(), 30)
    disabled = device.shell(f"su 0 pm disable {UPDATED_RECEIVER}")
    expect("disabled" in disabled, f"the replacement broadcast's receiver was not disabled: {disabled!r}")
    wait("the component change to end the app", lambda: device.shell(f"pidof {PACKAGE}", check=False).strip() != running, 30)


def reopens_on_the_update_page(device: Device, origin: Origin, old: Path, new_version: int, broadcast_lost: bool = False):
    device.install_fresh(old, overlay=True)
    if broadcast_lost:
        lose_the_replace_broadcast(device)
    button = press_update_once(device, origin, decline_overlay=False)
    # Leaving for Android's confirmation pictured the page; the old version's picture must not show.
    about = device.shell(f"run-as {PACKAGE} cat cache/last-screen.properties", check=False)
    unescaped = re.sub(r"\\(.)", r"\1", about)  # Java properties escape ':' and '='.
    expect(f"url={ORIGIN}{UPDATE_PAGE}" in unescaped, f"no picture of the update page: {about!r}")
    installed_at = install_confirmed(device, origin, button, new_version)
    wait("the updated app's page request", origin.held.is_set, 60)
    # While the reopened page is held back, nothing shows the old version's picture of it.
    covering = [node.get("resource-id") for node in device.nodes()]
    expect(f"{PACKAGE}:id/last_screen" not in covering, "the old version's picture shows after the update")
    wait("the updated app on screen", device.resumed, 60)
    reopened = origin.pages_after(installed_at)
    expect(reopened[:1] == [UPDATE_PAGE], f"reopened on {reopened}, not {UPDATE_PAGE}")
    wait("the reopened page", lambda: UPDATE_PAGE in origin.reported("handshake", after=installed_at), 60)
    shows_the_update_page(device, origin, installed_at, "the reopened app")


def reopens_on_the_update_page_after_a_relaunch_that_clears_the_task(device: Device, origin: Origin, old: Path, new_version: int):
    reopens_on_the_update_page(device, origin, old, new_version)
    shows_the_update_page(device, origin, relaunch_clearing_the_task(device), "the relaunch that cleared the task")


def reopens_on_the_update_page_after_its_first_process_ended(device: Device, origin: Origin, old: Path, new_version: int):
    device.install_fresh(old, overlay=True)
    button = press_update_once(device, origin, decline_overlay=False)
    install_confirmed(device, origin, button, new_version)
    wait("the updated app's page request", origin.held.is_set, 60)
    # Android ends the new version's first process while its page is still loading.
    device.shell(f"am force-stop {PACKAGE}")
    shows_the_update_page(device, origin, open_from_the_launcher(device), "the next launch")


def notifies_without_appear_on_top(device: Device, origin: Origin, old: Path, new_version: int, broadcast_lost: bool = False):
    # Installed with -g, so notifications are allowed.
    device.install_fresh(old, overlay=False)
    if broadcast_lost:
        lose_the_replace_broadcast(device)
    button = press_update_once(device, origin, decline_overlay=True)
    installed_at = install_confirmed(device, origin, button, new_version)
    wait(
        "the Album Haven updated notification",
        lambda: "Album Haven updated" in device.shell("dumpsys notification --noredact", check=False),
        60,
    )
    time.sleep(5)
    expect(not origin.pages_after(installed_at), "the app opened itself without Appear on top")
    expect(not device.resumed(), "the app is on screen without Appear on top")
    # The notification opens the app as its icon does.
    shows_the_update_page(device, origin, open_from_the_launcher(device), "opening the updated app")


def failure_details(device: Device) -> str:
    """What Android did with the app since the case began: the replace broadcast, its receiver and notifications."""
    log = device.run("logcat", "-d", "-v", "time", check=False).splitlines()
    related = [
        line for line in log
        # The app's lines, and DownloadManager's own: its pauses, retries, requests and the status it ended with.
        # ConfigUpdater names DownloadManager in hundreds of lines after boot, which pushed those out of the
        # extract (CI run 51597668939).
        if re.search(r"albumhaven|PACKAGE_REPLACED|UpdatedReceiver|DownloadManager|DownloadProvider|DownloadThread|DownloadJob",
                     line, re.IGNORECASE) and "missing application info" not in line and "ConfigUpdater" not in line
    ]
    notifications = [
        line.strip() for line in device.shell("dumpsys notification --noredact", check=False).splitlines() if PACKAGE in line
    ]
    appops = device.shell(f"appops get {PACKAGE}", check=False).strip()
    # The follow-up jobs as JobScheduler holds them now (pending, backing off or gone), and whether the
    # device still reaches the case's server.
    jobs = [line.strip() for line in device.shell(f"dumpsys jobscheduler {PACKAGE}", check=False).splitlines() if "UpdateFollowUpJob" in line or "earliest" in line.lower()]
    reverse = device.run("reverse", "--list", check=False).strip()
    return "\n  ".join(
        ["logcat:", *related[-200:], f"notifications: {notifications[-20:]}", f"appops: {appops}", f"jobs: {jobs[-20:]}", f"reverse: {reverse!r}"]
    )


def keep_full_logs(device: Device, name: str):
    """Every log buffer and the activity and job state, kept in $UPDATE_E2E_REPORTS when it is set."""
    folder = os.environ.get("UPDATE_E2E_REPORTS")
    if not folder:
        return
    path = Path(folder) / f"{time.strftime('%H%M%S')}-{re.sub(r'[^a-z]+', '-', name.lower())[:60]}.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    parts = [
        ("logcat", device.run("logcat", "-d", "-b", "all", "-v", "time", check=False)),
        ("jobscheduler", device.shell(f"dumpsys jobscheduler {PACKAGE}", check=False)),
        ("activities", device.shell("dumpsys activity activities", check=False)),
        ("reverse", device.run("reverse", "--list", check=False)),
    ]
    path.write_text("".join(f"===== {title}\n{text}\n" for title, text in parts), encoding="utf-8")


def process_events(device: Device) -> list[str]:
    """How Android started, killed and lost the app's processes since the case began, and why."""
    events = device.run("logcat", "-d", "-b", "events", "-v", "time", check=False).splitlines()
    return [line for line in events if PACKAGE in line and re.search(r"am_(proc_start|proc_died|crash|kill|proc_bound)", line)]


def app_crashes(device: Device) -> list[str]:
    """Every line Android's crash log holds for the app since the case began, with the whole stack: am_crash
    names only its top frame (CI, run 51141532888: ConfigurationController.java:285, in Android's own code)."""
    by_process: dict[str, list[str]] = {}
    for line in device.run("logcat", "-d", "-b", "crash", "-v", "time", check=False).splitlines():
        writer = re.search(r"\(\s*(\d+)\):", line)
        if writer:
            by_process.setdefault(writer.group(1), []).append(line)
    return [line for lines in by_process.values() if any(PACKAGE in line for line in lines) for line in lines]


def signing_certificate(apk: Path) -> str:
    sdk = Path(os.environ.get("ANDROID_HOME") or os.environ["ANDROID_SDK_ROOT"])
    apksigner = sorted((sdk / "build-tools").glob("*/apksigner*"))[-1]
    printed = subprocess.run([str(apksigner), "verify", "--print-certs", str(apk)], capture_output=True, text=True, check=True).stdout
    return re.search(r"certificate SHA-256 digest: ([0-9a-f]{64})", printed).group(1)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--adb", default="adb")
    parser.add_argument("--serial", required=True)
    parser.add_argument("--old", type=Path, required=True, help="the debug APK installed first")
    parser.add_argument("--new", type=Path, required=True, help="the same build with a higher version code")
    parser.add_argument("--new-version-code", type=int, default=2)
    parser.add_argument("--new-version-name", default="0.10.1")
    args = parser.parse_args()

    apk = args.new.read_bytes()
    manifest = {
        "schemaVersion": 1, "channel": "stable", "applicationId": PACKAGE,
        "versionCode": args.new_version_code, "versionName": args.new_version_name,
        "sourceCommit": "0" * 40, "apkUrl": f"{ORIGIN}/artifacts/android/stable/{APK_NAME}",
        "apkSize": len(apk), "sha256": hashlib.sha256(apk).hexdigest(),
        "signingCertificateSha256": signing_certificate(args.new), "minAndroidApi": 29,
        "bridgeProtocolMin": 1, "bridgeProtocolMax": 1, "publishedAt": "2026-11-09T00:00:00Z",
        "releaseNotesUrl": "https://albumhaven.org/releases",
    }
    device = Device(args.adb, args.serial)
    cases = [
        ("one press installs; the update reopens on its page without the old picture", reopens_on_the_update_page),
        ("one press installs; without Appear on top a notification offers the update", notifies_without_appear_on_top),
        (
            "one press installs; a relaunch that clears the task right after the update opens the same page",
            reopens_on_the_update_page_after_a_relaunch_that_clears_the_task,
        ),
        (
            "one press installs; when the updated app ends before its page shows, the next launch opens that page",
            reopens_on_the_update_page_after_its_first_process_ended,
        ),
        (
            "one press installs; with Android's replacement broadcast lost, the update still reopens on its page",
            lambda *args: reopens_on_the_update_page(*args, broadcast_lost=True),
        ),
        (
            "one press installs; with Android's replacement broadcast lost, a notification still offers the update",
            lambda *args: notifies_without_appear_on_top(*args, broadcast_lost=True),
        ),
    ]
    device.recover()
    print(f"device online with attestation keys after {online_with_attestation_keys(device):.1f} s", flush=True)
    failures = 0
    for name, case in cases:
        origin = Origin(manifest, apk)
        threading.Thread(target=origin.serve_forever, daemon=True).start()
        try:
            device.recover()
            device.run("logcat", "-b", "all", "-c", check=False)
            device.reverse(DEV_PORT, origin.server_address[1])
            case(device, origin, args.old, args.new_version_code)
            print(f"PASS {name}", flush=True)
        except Exception as failure:  # Every case runs; each failure is reported.
            failures += 1
            try:
                screen = [(node.get("package"), node.get("text")) for node in device.nodes() if node.get("text")]
                details = failure_details(device)
                keep_full_logs(device, name)
            except Exception as unavailable:
                screen, details = [], f"device details unavailable: {unavailable}"
            print(
                f"FAIL {name}: {failure}\n  reports: {origin.reports}\n  pages: {origin.pages}\n  screen: {screen}\n  {details}",
                flush=True,
            )
            print("  downloads:\n    " + "\n    ".join(origin.download_record() or ["none"]), flush=True)
            # The app deletes a file that failed its check, so the server's side says what the device was sent.
            if any(value.startswith("failed:size_mismatch") for value in origin.reported("state")):
                print(f"  size_mismatch: {origin.served_coverage()}", flush=True)
        finally:
            try:
                print("  processes:\n    " + "\n    ".join(process_events(device)), flush=True)
                # Reported only: what a crash means for the case is the case's own to decide.
                if crashes := app_crashes(device):
                    print("  the app crashed:\n    " + "\n    ".join(crashes), flush=True)
            except Exception as unavailable:
                print(f"  process details unavailable: {unavailable}", flush=True)
            origin.shutdown()
            device.clean_up()
    try:
        device.leave_without_the_app()
    except Exception as failure:
        failures += 1
        print(f"FAIL the update leg leaves the device without the app: {failure}", flush=True)
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
