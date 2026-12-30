"""Run-only, never merged: prints how the Node tests and the static checks end on the new and on the earlier code.

It asserts nothing about them, so the functional cases of the same job still run; the printed lines are the result.
"""
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BEFORE = Path(__file__).parent / "window_focus_before"
RUNTIME = ROOT / "music_app/static/js/runtime"
CHANGED = re.compile(
    r"primary-modals|browser-dialog-helpers|shell-navigation-drawer|track-modal-lightbox-helpers"
    r"|utility-renderers-and-actions|bootstrap-gallery-event-handlers|dialog-component\.css"
)
OWN = [ROOT / f"tests/js/runtime/{name}.test.js"
       for name in ("browser-dialog-helpers", "shell-navigation-drawer", "track-modal-lightbox-helpers")]


def run(command, name):
    try:
        done = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1200)
        return done.returncode, done.stdout + done.stderr
    except subprocess.TimeoutExpired:
        return "timeout", name


def node(files, name):
    code, text = run(["node", "--test", "--test-reporter=tap", *map(str, files)], name)
    kept = [line for line in text.splitlines() if re.match(r"\s*not ok |# (tests|pass|fail) |\s+error: ", line)]
    print(f"[window-focus-node] {name}: {len(files)} files, exit {code}")
    for line in kept[:80]:
        print(f"[window-focus-node]   {line[:300]}")


def swapped(replacements, action):
    kept = {path: path.read_bytes() for path in replacements}
    try:
        for path, source in replacements.items():
            path.write_bytes(source.read_bytes())
        action()
    finally:
        for path, content in kept.items():
            path.write_bytes(content)


def test_print_the_node_and_static_results(capsys):
    neighbours = sorted(path for path in (ROOT / "tests/js").rglob("*.test.js")
                        if CHANGED.search(path.read_text(encoding="utf-8")))
    neighbours += [ROOT / "tests/js/validate-functional-shards.test.js", ROOT / "tests/js/ci-plan-functional.test.js"]
    base = {RUNTIME / source.name[:-4]: source for source in (BEFORE / "base").iterdir()}
    second = {RUNTIME / source.name[:-4]: source for source in (BEFORE / "second").iterdir()}
    first = {RUNTIME / source.name[:-4]: source for source in (BEFORE / "first").iterdir()}
    spec = {ROOT / "tests/e2e/specs/galleryBehindOverlays.spec.js": BEFORE / "spec.txt"}
    with capsys.disabled():
        print()
        node(neighbours, "new code, all files that name a changed file")
        swapped(base, lambda: node(OWN, "code before the cure"))
        swapped(first, lambda: node(OWN[:1], "first form of the cure"))
        swapped(second, lambda: node(OWN[:2], "second form of the cure, as in the run before"))

        def static():
            for script in ("scripts/ci/validate-functional-shards.cjs", "scripts/check-e2e-production-parity.cjs"):
                code, text = run(["node", script], script)
                print(f"[window-focus-static] {script}: exit {code}")
                for line in text.splitlines()[-15:]:
                    print(f"[window-focus-static]   {line[:300]}")

        swapped(spec, static)
