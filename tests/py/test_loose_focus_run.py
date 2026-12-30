"""Run-only, never merged: prints how the Loose Tracks component and Node tests end with and without the focus fix.

It asserts nothing about them; the printed lines are the result.
"""
import hashlib
import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HELPERS = ROOT / "music_app/static/js/runtime/modal-and-overlay-helpers.js"
# The file as it was before the fix, with plain line ends.
BEFORE = "19fc7d475a4037f38db49e0a6607cd5962e2aa9112b34965f623412f57ab5cc5"


def run(command, name, kept):
    try:
        done = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1500)
        code, text = done.returncode, done.stdout + done.stderr
    except subprocess.TimeoutExpired:
        code, text = "timeout", ""
    print(f"[loose-focus-run] {name}: exit {code}")
    for line in [line for line in text.splitlines() if re.search(kept, line)][:80]:
        print(f"[loose-focus-run]   {line[:300]}")


def component(spec, name):
    run([shutil.which("npx") or "npx", "playwright", "test", "--config=playwright.component.config.js", spec, "--reporter=line"],
        name, r"^\s*\d+\) |^\s*\d+ (passed|failed|flaky|skipped)|Error: |Expected|Received|^\s*[-+] ")


def without_the_fix(text):
    text = re.sub(r"  const active = typeof document[^\n]*\n  const drawsOverFocus = [^\n]*\n", "", text, count=1)
    return re.sub(r"  // The control that had the focus was drawn anew:[^\n]*\n  if \(drawsOverFocus[^\n]*\n[^\n]*focusWindow\(els\.overlay\);\n", "", text, count=1)


CYCLES = ROOT / "tests/components/looseTracksNavigationCycles.spec.js"
SHELL = ROOT / "tests/components/helpers/looseTracksShell.js"
DIALOG_CSS = ROOT / "music_app/static/css/dialog-component.css"


def cut(text, pattern):
    changed, count = re.subn(pattern, "", text, count=1)
    assert count == 1, pattern
    return changed


def restyled(name, edits):
    """The phone case's own count, whatever its limit: the case fails on purpose and prints what it received."""
    kept = {path: path.read_bytes() for path in {CYCLES, *edits}}
    try:
        for path, change in {CYCLES: lambda text: text.replace("RESTYLED_AT_MOST = 2150", "RESTYLED_AT_MOST = 0"), **edits}.items():
            changed = change(kept[path].decode("utf-8").replace("\r\n", "\n"))
            assert changed.encode() != kept[path].replace(b"\r\n", b"\n"), path.name
            path.write_bytes(changed.encode())
        run([shutil.which("npx") or "npx", "playwright", "test", "--config=playwright.component.config.js",
             "looseTracksNavigationCycles.spec.js", "--grep", "restyles whole gallery cards once", "--reporter=line",
             "--repeat-each=2", "--retries=0"], f"restyled, {name}", r"Received: |beside|^\s*\d+ (passed|failed)")
    finally:
        for path, content in kept.items():
            path.write_bytes(content)


def test_print_the_results(capsys):
    kept = HELPERS.read_bytes()
    rule = {DIALOG_CSS: lambda text: cut(text, r":root :is\(\[data-window-focus\][^\n]*\n")}
    marks = {SHELL: lambda text: cut(text, r' data-window-focus tabindex="-1"')}
    script = {SHELL: lambda text: cut(text, r" 'browser-dialog-helpers\.js',")}
    redraw = {HELPERS: without_the_fix}
    both = {SHELL: lambda text: script[SHELL](marks[SHELL](text))}
    with capsys.disabled():
        print()
        component("looseTracksRedrawFocus.spec.js", "with the fix")
        try:
            HELPERS.write_bytes(without_the_fix(kept.decode("utf-8").replace("\r\n", "\n")).encode())
            component("looseTracksRedrawFocus.spec.js", "without the fix")
        finally:
            HELPERS.write_bytes(kept)
        for name, edits in (("as it is", {}), ("without the outline rule", rule), ("without the marks in the shell", marks),
                            ("without the dialog script in the shell", script), ("without the redraw fix", redraw),
                            ("without all four", {**rule, **both, **redraw}), ("as it is, again", {})):
            restyled(name, edits)
