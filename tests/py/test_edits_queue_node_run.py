"""Run-only, never merged: prints how the Node, component and static checks end on the new and on the earlier code.

It fails on nothing itself, so the measured case of the same job still runs; what did not end as expected is written down,
and that case fails on it at its end.
"""
import json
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

CHANGED_FILES = ("musicbrainz-corrections.js", "problematic-files-virtual-list.js", "utility-loaders-and-cover-lookup.js", "utility-renderers-and-actions.js")
UNEXPECTED = []
DRAWN = "twelve open kinds"
CHANGED_WHILE_CLOSED = "a queue that got shorter"
IN_LISTS = "the list closed while scrolled down"
STRIP = "a strip that scrolls sideways"


def plain(line):
    # The console of the hosted machine cannot write every sign a test runner prints.
    return line[:400].encode("ascii", "replace").decode("ascii")


def run(command, name, kept, limit=80, timeout=1500):
    try:
        done = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        code, text = done.returncode, re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", done.stdout + done.stderr)
    except subprocess.TimeoutExpired:
        code, text = "timeout", ""
    print(f"[edits-queue-run] {name}: exit {code}")
    for line in [line for line in text.splitlines() if re.search(kept, line)][:limit]:
        print(f"[edits-queue-run]   {plain(line)}")
    return code, text


def judge(name, right, found):
    """The run's last case fails on what is written here: a red nobody expects, or an expected red that is green."""
    print(f"[edits-queue-run] {name}: {'as expected' if right else 'NOT AS EXPECTED'}")
    if not right:
        UNEXPECTED.append(f"{name}: {found}")


def node(files, name, red=()):
    code, text = run(["node", "--test", "--test-reporter=tap", *map(str, files)], f"{name}, {len(files)} files",
        r"^\s*not ok |^# (tests|pass|fail) |^\s+error: ")
    failed = [line.strip() for line in text.splitlines() if re.match(r"\s*not ok ", line)]
    judge(name, "# pass " in text and len(failed) == len(red) and all(any(title in line for line in failed) for title in red), [code, *failed])


def component(name, grep=None, specs=(SPEC,), red=(), green=None):
    """`red`: (leading words of a title, how many cases fail); `green`: how many pass, where it is known."""
    command = [shutil.which("npx") or "npx", "playwright", "test", "--config=playwright.component.config.js", *specs, "--reporter=line"]
    code, text = run([*command, *(["--grep", grep] if grep else [])], name,
        r"^\s*\d+\) |^\s*\d+ (passed|failed|flaky|skipped)|Error: |Expected|Received|Drawn in|^\s+\S*\.spec\.js:\d+:\d+ ")
    counts = {word: int(count) for count, word in re.findall(r"^\s*(\d+) (passed|failed|flaky|skipped)", text, re.M)}
    last = text[text.rfind(" failed\n"):] if counts.get("failed") else ""
    titles = [line for line in last.splitlines() if ".spec.js:" in line]
    right = counts.get("failed", 0) == sum(count for _, count in red) and not counts.get("flaky") and not counts.get("skipped")
    right = right and all(sum(title in line for line in titles) == count for title, count in red)
    judge(name, right and (counts.get("passed", 0) == green if green is not None else counts.get("passed", 0) > 0), [code, counts, *titles])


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
        UNEXPECTED.clear()
        BEFORE.joinpath("unexpected.json").write_text(json.dumps(["the checks did not run to their end"]), encoding="utf-8")
        node(list(dict.fromkeys(named)), "new code, all files that name a changed file", ["a rare edition says what makes it rare"])
        component("new code, every component test of the queue")
        component("new code, the other tests of the shared list", specs=LIST_SPECS)
        both, lists = f"{DRAWN}|{CHANGED_WHILE_CLOSED}", f"{IN_LISTS}|{STRIP}"
        without_the_cure(lambda: component("without the cure", both, red=[(DRAWN, 2), (CHANGED_WHILE_CLOSED, 2)], green=0))
        without_the_cure(lambda: component("without the cure, Problematic Files", lists, LIST_SPECS[:1], [(IN_LISTS, 1), (STRIP, 1)], 0))
        without_the_cure(lambda: component("first form", both, red=[(CHANGED_WHILE_CLOSED, 2)], green=2), "first-form.patch")
        without_the_cure(lambda: component("first form, Problematic Files", lists, LIST_SPECS[:1], [(IN_LISTS, 1), (STRIP, 1)], 0), "first-form.patch")
        without_the_cure(lambda: component("second form, Problematic Files", lists, LIST_SPECS[:1], [(STRIP, 1)], 1), "second-form.patch")
        for script in ("scripts/ci/validate-functional-shards.cjs", "scripts/ci/validate-performance-matrix.cjs"):
            judge(script, run(["node", script], script, r".", 15)[0] == 0, "exit")
        _, text = run(["node", "scripts/check-e2e-production-parity.cjs"], "parity", r".", 15)
        known = ("tests/e2e/helpers/discJoinFixture.js", "tests/e2e/specs/discJoinTime.functional.spec.js", "tests/e2e/helpers/editsQueueRestyle.js")
        others = [line for line in text.splitlines() if line.startswith("- ") and not line[2:].startswith(known)]
        judge("parity", "Production parity check" in text and not others, others or text[-300:])
        BEFORE.joinpath("changed.txt").write_text("\n".join(f"music_app/static/js/runtime/{name}" for name in CHANGED_FILES) + "\n", encoding="utf-8")
        validator, _ = run(["node", "scripts/ci/validate-bounded-interactions.cjs"], "the interaction validator, whole inventory", r".", 30)
        judge("the interaction validator, whole inventory", validator == 0, validator)
        contracts, text = run(["node", "scripts/run-bounded-interactions.cjs", "--changed-paths", str(BEFORE / "changed.txt")],
            "the contracts of the changed scripts", r"not ok|FAILED|passed|failed|skipped|^# (pass|fail|skipped)|rror", 40, 2400)
        judge("the contracts of the changed scripts", contracts == 0, [contracts, text[-600:]])
        BEFORE.joinpath("unexpected.json").write_text(json.dumps(UNEXPECTED), encoding="utf-8")
