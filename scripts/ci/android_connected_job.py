"""Runs one leg of test_android_instrumentation and proves it ran every test it selects.

tests/ci/android-connected-jobs.json lists the legs. A run selects an app module's tests by a filter
annotation from CiJobs.kt, or every test of a module that has none. A comma-separated
`-Pandroid.testInstrumentationRunnerArguments.class=A,B` list ran only A (Q50), and nothing noticed,
so after each leg the tests found in the sources (discovered) must equal, in every flavor it runs,
the tests that reported a pass or a failure (executed). A selected test that is missing or skipped
fails the leg, and so does a test that ran without being selected.

    coverage                          every test carries an annotation some leg runs
    run --job ID --reports DIR        a leg's Gradle runs, its results kept under DIR, then verify
    verify --job ID --results M=DIR   a leg whose runs ran elsewhere (the real-server script);
                                      --class NAME: only that class of it was run
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import threading
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "tests" / "ci" / "android-connected-jobs.json"
SHELL_DIR = ROOT / "apps" / "android-shell"
DEV_ORIGIN = "http://127.0.0.1:18765"

PACKAGE = re.compile(r"^package\s+([\w.]+)")
TOP_LEVEL_CLASS = re.compile(r"^(?:(?:internal|open|abstract|public)\s+)*class\s+(\w+)")
FUNCTION = re.compile(r"^\s*(?:(?:public|internal|open)\s+)*fun\s+`?(\w+)`?\s*\(")
ANNOTATION = re.compile(r"@(\w+)")
ANNOTATION_WITH_ARGUMENTS = re.compile(r"@\w+(?:\([^)]*\))?")


def load_config(path: Path = CONFIG) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def job(config: dict, job_id: str) -> dict:
    for entry in config["jobs"]:
        if entry["id"] == job_id:
            return entry
    raise SystemExit(f"Unknown job {job_id!r}; tests/ci/android-connected-jobs.json lists {[j['id'] for j in config['jobs']]}")


def discover_file(text: str) -> list[tuple[str, set[str]]]:
    """Each @Test of a Kotlin file as ("package.Class#method", its annotations and its class's)."""
    package = ""
    current_class = None
    class_annotations: set[str] = set()
    pending: set[str] = set()
    tests = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(("//", "/*", "*")):
            continue
        if match := PACKAGE.match(stripped):
            package = match.group(1)
            continue
        if stripped.startswith("@"):
            pending |= set(ANNOTATION.findall(stripped))
            # Annotations alone on the line, their arguments included, wait for what they annotate.
            if not (line := ANNOTATION_WITH_ARGUMENTS.sub("", stripped).strip()):
                continue
        if match := TOP_LEVEL_CLASS.match(line):
            current_class, class_annotations = match.group(1), pending
        elif (match := FUNCTION.match(line)) and "Test" in pending and current_class:
            tests.append((f"{package}.{current_class}#{match.group(1)}", pending | class_annotations))
        pending = set()
    return tests


def discover(config: dict, module: str) -> list[tuple[str, set[str]]]:
    sources = ROOT / config["modules"][module]["sources"]
    tests = []
    for path in sorted(sources.rglob("*.kt")):
        tests.extend(discover_file(path.read_text(encoding="utf-8")))
    return tests


def selected(config: dict, run: dict) -> set[str]:
    tests = discover(config, run["module"])
    annotation = run.get("annotation")
    chosen = {name for name, annotations in tests if annotation is None or annotation in annotations}
    only = run.get("class")
    return {name for name in chosen if name.partition("#")[0].rpartition(".")[2] == only} if only else chosen


def results(directories: list[Path]) -> dict[str | None, dict[str, str]]:
    """Each flavor's testcases ("package.Class#method" to passed, failed or skipped) under the directories."""
    found: dict[str | None, dict[str, str]] = {}
    for directory in directories:
        for path in sorted(directory.rglob("TEST-*.xml")):
            parts = path.relative_to(directory).parts
            flavor = parts[parts.index("flavors") + 1] if "flavors" in parts[:-1] else None
            try:
                tree = ET.parse(path)
            except ET.ParseError:
                continue
            for case in tree.iter("testcase"):
                name = f"{case.get('classname')}#{case.get('name')}"
                status = "skipped" if case.find("skipped") is not None else (
                    "failed" if case.find("failure") is not None or case.find("error") is not None else "passed")
                # A test retried or run twice counts once, as ran if either ran.
                if found.setdefault(flavor, {}).get(name) not in ("passed", "failed"):
                    found[flavor][name] = status
    return found


def verify_run(config: dict, run: dict, directories: list[Path]) -> list[str]:
    expected = selected(config, run)
    found = results(directories)
    label = f"{run['module']} {run.get('annotation') or 'every test'}"
    errors = []
    if not expected:
        errors.append(f"{label}: selects no test")
    if run.get("flavorException"):
        print(f"{label}: runs only in {', '.join(map(str, run['flavors']))}. {run['flavorException']}")
    for flavor in run["flavors"]:
        cases = found.get(flavor, {})
        ran = {name for name, status in cases.items() if status != "skipped"}
        missing = sorted(expected - set(cases))
        skipped = sorted(name for name in expected & set(cases) if cases[name] == "skipped")
        extra = sorted(set(cases) - expected)
        failed = sorted(name for name in ran if cases[name] == "failed")
        where = f"{label}, {flavor or 'no flavor'}"
        print(f"{where}: {len(expected)} selected, {len(ran & expected)} ran ({len(failed)} failed), "
              f"{len(missing)} missing, {len(skipped)} skipped, {len(extra)} not selected")
        errors += [f"{where}: no result for {name}" for name in missing]
        errors += [f"{where}: skipped {name}" for name in skipped]
        errors += [f"{where}: ran without being selected: {name}" for name in extra]
    return errors


def report(errors: list[str]) -> int:
    for error in errors:
        print(f"::error::{error}")
    return 1 if errors else 0


def coverage(config: dict) -> list[str]:
    errors = []
    for module, runs in ((m, [r for j in config["jobs"] for r in j["runs"] if r["module"] == m]) for m in config["modules"]):
        if any(run.get("annotation") is None for run in runs):
            continue
        annotations = {run["annotation"] for run in runs}
        for name, found in discover(config, module):
            if not found & annotations:
                errors.append(f"{module}: {name} carries no job's annotation ({', '.join(sorted(annotations))}), so no leg runs it")
    for entry in config["jobs"]:
        for run in entry["runs"]:
            if not selected(config, run):
                errors.append(f"{entry['id']}: {run['module']} {run.get('annotation')} selects no test")
            # Every test runs in both flavors; a run in fewer states why (flavorException).
            if "{Flavor}" in config["modules"][run["module"]]["task"] and set(run["flavors"]) != {"stable", "sandbox"} \
                    and not run.get("flavorException"):
                errors.append(f"{entry['id']}: {run['module']} {run.get('annotation')} runs only {run['flavors']} with no flavorException")
    return errors


def gradle(config: dict, run: dict) -> list[str]:
    task = config["modules"][run["module"]]["task"]
    tasks = [task.format(Flavor=flavor[:1].upper() + flavor[1:]) for flavor in run["flavors"]] if "{Flavor}" in task else [task]
    # --continue: a failure in one flavor's task still runs the other's.
    command = ["./gradlew", "--no-daemon", "--console=plain", "--continue", *tasks, f"-PalbumHavenDevOrigin={DEV_ORIGIN}"]
    if run.get("annotation"):
        command.append(f"-Pandroid.testInstrumentationRunnerArguments.annotation={config['annotationPackage']}.{run['annotation']}")
    return command


# The lines a leg's logcat says about memory: a collector's pass or wait, an allocation that failed, the low
# memory killer. A stalled or killed test is read against these first.
COLLECTOR_LINE = re.compile(rb"\bGC\b|WaitForGc|OutOfMemoryError|lowmemorykiller|\blmkd\b")
MONOTONIC_STAMP = ["-v", "threadtime", "-v", "monotonic", "-v", "usec"]
WALL_STAMP = ["-v", "threadtime"]
# device-logcat.txt stops growing here and says so; the collector lines are a small part of it.
LOGCAT_LIMIT_BYTES = 64 * 1024 * 1024


class LogcatCapture:
    """A leg's device log, kept under its reports: device-logcat.txt and, beside it, its collector lines.

    It is evidence only: a host process reading `adb logcat`, nothing run in the app or between a test's steps, and
    nothing it meets (no adb, a refused stamp, a full file) changes the leg's result. Lines are stamped with seconds
    since boot when the image's logcat takes that stamp (one probe says), with device wall time otherwise, and the
    first line of each file says which. Neither file is printed into the job log.
    """

    def __init__(self, reports: Path, *, popen=None, call=None, limit: int = LOGCAT_LIMIT_BYTES):
        self.reports = reports
        self.popen = popen or subprocess.Popen
        self.call = call or subprocess.call
        self.limit = limit
        self.process = None
        self.reader = None

    def start(self) -> None:
        try:
            self.reports.mkdir(parents=True, exist_ok=True)
            probe = self.call(["adb", "logcat", "-d", "-t", "1", *MONOTONIC_STAMP],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
            stamp, clock = (MONOTONIC_STAMP, "seconds since boot") if probe == 0 else (WALL_STAMP, "device wall time")
            command = ["adb", "logcat", *stamp]
            self.process = self.popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            header = f"# {' '.join(command)} (stamps: {clock})\n".encode()
            self.reader = threading.Thread(target=self._read, args=(header,), daemon=True)
            self.reader.start()
        except (OSError, subprocess.SubprocessError) as error:
            print(f"device logcat is not captured: {type(error).__name__}", flush=True)

    def _read(self, header: bytes) -> None:
        written = left_out_lines = left_out_bytes = 0
        with open(self.reports / "device-logcat.txt", "wb") as full, \
                open(self.reports / "device-logcat-collector.txt", "wb") as collector:
            full.write(header)
            collector.write(header)
            for line in self.process.stdout:
                if written + len(line) > self.limit:
                    left_out_lines += 1
                    left_out_bytes += len(line)
                else:
                    full.write(line)
                    written += len(line)
                if COLLECTOR_LINE.search(line):
                    # A killed job keeps what was written: these are the lines read first.
                    collector.write(line)
                    collector.flush()
            if left_out_lines:
                full.write(f"# stopped at the {self.limit} byte limit; {left_out_lines} later lines "
                           f"({left_out_bytes} bytes) are not in this file\n".encode())

    def stop(self) -> None:
        if self.process is None:
            return
        try:
            self.process.terminate()
            self.process.wait(timeout=10)
        except (OSError, subprocess.SubprocessError):
            pass
        self.reader.join(timeout=10)


def run_job(config: dict, job_id: str, reports: Path) -> int:
    entry = job(config, job_id)
    status = 0
    kept = []
    logcat = LogcatCapture(reports)
    logcat.start()
    try:
        for run in entry["runs"]:
            if run.get("runBy"):
                raise SystemExit(f"{job_id}: {run['module']} {run['annotation']} runs by {run['runBy']}; use verify")
            command = gradle(config, run)
            print("$ " + " ".join(command), flush=True)
            status = subprocess.call(command, cwd=SHELL_DIR) or status
            source = ROOT / config["modules"][run["module"]]["results"]
            target = reports / run["module"]
            shutil.rmtree(target, ignore_errors=True)
            if source.exists():
                shutil.copytree(source, target)
            kept.append((run, [target]))
    finally:
        # A failed leg uploads its reports too; the capture is stopped and its files closed before that.
        logcat.stop()
    errors = [error for run, directories in kept for error in verify_run(config, run, directories)]
    return report(errors) or (1 if status else 0)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("coverage")
    run = commands.add_parser("run")
    run.add_argument("--job", required=True)
    run.add_argument("--reports", required=True, type=Path)
    verify = commands.add_parser("verify")
    verify.add_argument("--job", required=True)
    verify.add_argument("--results", required=True, action="append", help="module=DIR, repeatable")
    verify.add_argument("--class", dest="only", help="the one test class that was run")
    args = parser.parse_args(argv)
    config = load_config()
    if args.command == "coverage":
        return report(coverage(config))
    if args.command == "run":
        return run_job(config, args.job, args.reports)
    directories: dict[str, list[Path]] = {}
    for value in args.results:
        module, _, directory = value.partition("=")
        directories.setdefault(module, []).append(Path(directory))
    entry = job(config, args.job)
    runs = [{**run, "class": args.only} if args.only else run for run in entry["runs"]]
    errors = [error for run in runs for error in verify_run(config, run, directories.get(run["module"], []))]
    return report(errors)


if __name__ == "__main__":
    sys.exit(main())
