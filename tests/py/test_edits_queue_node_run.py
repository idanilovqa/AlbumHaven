"""Run-only, never merged: prints how the Node, component and static checks end on the new and on the earlier code.

It asserts nothing about them, so the functional cases of the same job still run; the printed lines are the result.
"""
import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BEFORE = Path(__file__).parent / "edits_queue_before"
RUNTIME = ROOT / "music_app/static/js/runtime"
SPEC = "musicbrainzCorrections.spec.js"
CHANGED = re.compile(r"musicbrainz-corrections|edits-queue-filter|performance-times|performance-limit-rules|test-data-matrix"
                     r"|editsQueueLongAlbums|performanceFixtures|utilityEditsQueue")


def run(command, name, kept, limit=80):
    try:
        done = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1500)
        code, text = done.returncode, done.stdout + done.stderr
    except subprocess.TimeoutExpired:
        code, text = "timeout", ""
    print(f"[edits-queue-run] {name}: exit {code}")
    for line in [line for line in text.splitlines() if re.search(kept, line)][:limit]:
        print(f"[edits-queue-run]   {line[:400]}")


def node(files, name):
    run(["node", "--test", "--test-reporter=tap", *map(str, files)], f"{name}, {len(files)} files",
        r"^\s*not ok |^# (tests|pass|fail) |^\s+error: ")


def component(name, grep=None):
    command = [shutil.which("npx") or "npx", "playwright", "test", "--config=playwright.component.config.js", SPEC, "--reporter=line"]
    run([*command, *(["--grep", grep] if grep else [])], name, r"^\s*\d+\) |^\s*\d+ (passed|failed|flaky|skipped)|Error: |Expected|Received|Drawn in")


def changed(edits, action):
    kept = {path: path.read_bytes() for path in edits}
    try:
        for path, edit in edits.items():
            before = path.read_text(encoding="utf-8")
            after = edit(before)
            if after == before:
                print(f"[edits-queue-run] {path.name}: the edit changed nothing")
            path.write_text(after, encoding="utf-8", newline="\n")
        action()
    finally:
        for path, content in kept.items():
            path.write_bytes(content)


def test_print_the_results(capsys):
    named = sorted(path for path in (ROOT / "tests/js").rglob("*.test.js") if CHANGED.search(path.read_text(encoding="utf-8")))
    named += [ROOT / "tests/js/validate-functional-shards.test.js"]
    old = {RUNTIME / source.name[:-4]: (lambda _text, source=source: source.read_text(encoding="utf-8")) for source in BEFORE.glob("*.js.txt")}
    with capsys.disabled():
        print()
        node(named, "new code, all files that name a changed file")
        changed(old, lambda: node([ROOT / "tests/js/runtime/musicbrainz-corrections.test.js"], "code before the change"))
        component("new code, every component test of the queue")
        redo = {RUNTIME / "musicbrainz-corrections.js": lambda _text: (BEFORE / "redo/musicbrainz-corrections.js.txt").read_text(encoding="utf-8")}
        changed(redo, lambda: component("without the reopen cure", "twelve open kinds"))
        for script in ("scripts/ci/validate-functional-shards.cjs", "scripts/check-e2e-production-parity.cjs", "scripts/ci/validate-performance-matrix.cjs"):
            run(["node", script], script, r".", 15)
