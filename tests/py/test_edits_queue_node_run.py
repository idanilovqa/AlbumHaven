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
CSS = ROOT / "music_app/static/css"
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
    run([*command, *(["--grep", grep] if grep else [])], name, r"^\s*\d+\) |^\s*\d+ (passed|failed|flaky|skipped)|Error: |Expected|Received")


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


def without(start, end):
    def edit(text):
        at = text.index(start)
        return text[:at] + text[text.index(end, at) + len(end):]
    return edit


def ownership():
    done = subprocess.run(["node", "scripts/ci/validate-component-css-ownership.cjs"], cwd=ROOT, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=600)
    return [line.strip() for line in (done.stdout + done.stderr).splitlines() if line.strip()]


def test_print_the_results(capsys):
    named = sorted(path for path in (ROOT / "tests/js").rglob("*.test.js") if CHANGED.search(path.read_text(encoding="utf-8")))
    named += [ROOT / "tests/js/validate-functional-shards.test.js"]
    old = {RUNTIME / source.name[:-4]: (lambda _text, source=source: source.read_text(encoding="utf-8")) for source in BEFORE.glob("*.js.txt")}
    with capsys.disabled():
        print()
        node(named, "new code, all files that name a changed file")
        changed(old, lambda: node([ROOT / "tests/js/runtime/musicbrainz-corrections.test.js"], "code before the change"))
        component("new code, every component test of the queue")
        changed(old, lambda: component("code before the change", "its numbers are being read"))
        changed({CSS / "runtime/compact-data-table.css": without('[data-track-input="pointer"] .compact-data-table-row:focus-visible', "outline: none; }")},
                lambda: component("no rule for the pointer's rows", "a row selected with"))
        changed({CSS / "button-component.css": without(".ui-button--primary:hover:not(:disabled)", "}")},
                lambda: component("no hover of its own for a solid button", "a solid button keeps"))
        changed({CSS / "runtime/compact-data-table.css": lambda text: text.replace(
            "content: attr(data-cdt-busy-label);\n  position: absolute;", "content: attr(data-cdt-busy-label);\n  position: static;")},
                lambda: component("the word laid out in its row", "passing over the rows"))
        for script in ("scripts/ci/validate-functional-shards.cjs", "scripts/check-e2e-production-parity.cjs", "scripts/ci/validate-performance-matrix.cjs"):
            run(["node", script], script, r".", 15)
        # Of the style sheets only this rule is new, so without it the check sees the earlier ones.
        now = ownership()
        earlier = []
        changed({CSS / "runtime/compact-data-table.css": without("/* A row picked with the pointer", "outline: none; }")},
                lambda: earlier.extend(ownership()))
        for name, lines in (("now", now), ("earlier", earlier)):
            print(f"[edits-queue-run] component css ownership, {name}: {len(lines)} lines")
        # A line's number may move with the new rule: the rest of the line says what it is about.
        bare = lambda lines: {re.sub(r":\d+ ", " ", line) for line in lines}
        print(f"[edits-queue-run]   only now: {sorted(bare(now) - bare(earlier))}")
        print(f"[edits-queue-run]   only earlier: {sorted(bare(earlier) - bare(now))}")
        kept = ROOT / "test-results/component-css-ownership.txt"
        kept.parent.mkdir(exist_ok=True)
        kept.write_text("\n".join(["now", *now, "", "earlier", *earlier]), encoding="utf-8")
