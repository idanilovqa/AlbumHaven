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
LIST_SPECS = ["problematicFilesVirtualFocus.spec.js", "problematicListSelectionLeaves.spec.js", "scrollBarHeld.spec.js"]
CHANGED = re.compile(r"musicbrainz-corrections|utility-renderers-and-actions|utility-loaders-and-cover-lookup|problematic-files-virtual-list|ProblematicFilesVirtualList|edits-queue-filter|performance-times|performance-limit-rules|test-data-matrix"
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


def component(name, grep=None, specs=(SPEC,)):
    command = [shutil.which("npx") or "npx", "playwright", "test", "--config=playwright.component.config.js", *specs, "--reporter=line"]
    run([*command, *(["--grep", grep] if grep else [])], name, r"^\s*\d+\) |^\s*\d+ (passed|failed|flaky|skipped)|Error: |Expected|Received|Drawn in")


def without_the_cure(action, patch="without-the-cure.patch"):
    kept = {path: path.read_bytes() for path in (RUNTIME / name for name in ("musicbrainz-corrections.js", "problematic-files-virtual-list.js", "utility-loaders-and-cover-lookup.js"))}
    try:
        run(["git", "apply", "--ignore-whitespace", str(BEFORE / patch)], f"take out: {patch}", r".")
        action()
    finally:
        for path, content in kept.items():
            path.write_bytes(content)


def test_print_the_results(capsys):
    named = sorted(path for path in (ROOT / "tests/js").rglob("*.test.js") if CHANGED.search(path.read_text(encoding="utf-8")))
    named += [ROOT / "tests/js/validate-functional-shards.test.js", ROOT / "tests/js/e2e-timed-waits.test.js"]
    with capsys.disabled():
        print()
        node(list(dict.fromkeys(named)), "new code, all files that name a changed file")
        component("new code, every component test of the queue")
        component("new code, the other tests of the shared list", specs=LIST_SPECS)
        without_the_cure(lambda: component("without the cure", "twelve open kinds|a queue that got shorter"))
        without_the_cure(lambda: component("without the cure, Problematic Files", "closed while scrolled", LIST_SPECS[:1]))
        without_the_cure(lambda: component("first form", "twelve open kinds|a queue that got shorter"), "first-form.patch")
        without_the_cure(lambda: component("first form, Problematic Files", "closed while scrolled", LIST_SPECS[:1]), "first-form.patch")
        without_the_cure(lambda: component("second form, Problematic Files", "closed while scrolled", LIST_SPECS[:1]), "second-form.patch")
        for script in ("scripts/ci/validate-functional-shards.cjs", "scripts/check-e2e-production-parity.cjs", "scripts/ci/validate-performance-matrix.cjs"):
            run(["node", script], script, r".", 15)
