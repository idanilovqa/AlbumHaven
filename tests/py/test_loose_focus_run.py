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


def test_print_the_results(capsys):
    named = sorted(path for path in (ROOT / "tests/js").rglob("*.test.js")
                   if re.search(r"modal-and-overlay-helpers|browser-dialog-helpers|test-data-matrix", path.read_text(encoding="utf-8")))
    kept = HELPERS.read_bytes()
    with capsys.disabled():
        print()
        run(["node", "--test", "--test-reporter=tap", *map(str, named)], f"with the fix, {len(named)} Node files",
            r"^\s*not ok |^# (tests|pass|fail) |^\s+error: ")
        component("looseTracks", "with the fix, every Loose Tracks component file")
        before = without_the_fix(kept.decode("utf-8").replace("\r\n", "\n"))
        print(f"[loose-focus-run] the file before the fix is the earlier one: {hashlib.sha256(before.encode()).hexdigest() == BEFORE}")
        try:
            HELPERS.write_bytes(before.encode())
            component("looseTracksRedrawFocus.spec.js", "without the fix")
        finally:
            HELPERS.write_bytes(kept)
