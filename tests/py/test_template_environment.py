"""One Jinja environment factory: the app and everything that renders its templates share it."""

import ast
import re
import subprocess
import sys
from pathlib import Path

import pytest

from music_app.template_environment import create_template_environment

ROOT = Path(__file__).resolve().parents[2]
FACTORY = ROOT / "music_app" / "template_environment.py"


def _sources():
    yield from sorted((ROOT / "music_app").rglob("*.py"))
    yield from sorted((ROOT / "tests").rglob("*.py"))


_BUILDER = re.compile(r"Environment\s*\(|(?:FileSystem|Package)Loader\s*\(|Jinja2Templates\s*\(")


def _own_environments(source):
    """Lines that build a template loader over files, or an environment, instead of calling the factory."""
    found = []
    if not _BUILDER.search(source):  # parsing every file of the app and its tests takes a minute
        return found
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        name = getattr(node.func, "id", getattr(node.func, "attr", ""))
        if name in {"Environment", "SandboxedEnvironment", "FileSystemLoader", "PackageLoader"}:
            found.append(node.lineno)
        elif name == "Jinja2Templates" and [keyword.arg for keyword in node.keywords] != ["env"]:
            found.append(node.lineno)
    return found


@pytest.mark.parametrize("source, lines", [
    ("Environment(loader=x)", [1]),
    ("import jinja2\njinja2.FileSystemLoader('templates')", [2]),
    ("Jinja2Templates(directory='templates')", [1]),
    ("Jinja2Templates('templates')", [1]),
    ("Jinja2Templates(env=create_template_environment())", []),
])
def test_the_check_finds_a_second_environment(source, lines):
    assert _own_environments(source) == lines


def test_only_the_factory_builds_a_template_environment():
    found = {
        str(path.relative_to(ROOT)): lines
        for path in _sources()
        if path != FACTORY and (lines := _own_environments(path.read_text(encoding="utf-8")))
    }
    assert found == {}


def test_pages_autoescape_and_inline_scripts_load_from_the_static_folder():
    environment = create_template_environment()
    script = "app-copy-offline-line.js"
    assert environment.from_string("{{ value }}").render(value="<b>") == "&lt;b&gt;"
    source, filename, _ = environment.loader.get_source(environment, f"inline-js/{script}")
    assert Path(filename) == ROOT / "music_app" / "static" / "js" / "inline" / script
    assert source


def test_each_environment_is_its_own():
    first, second = create_template_environment(), create_template_environment()
    first.globals["only_here"] = 1
    assert "only_here" not in second.globals
    assert first.loader is not second.loader


def test_the_factory_loads_without_the_application():
    # The component SDK's fixture server loads this one file, with no app object, database or session.
    script = (
        "import runpy, sys\n"
        f"module = runpy.run_path({str(FACTORY)!r})\n"
        "assert module['create_template_environment']().get_template('partials/button.html')\n"
        "assert not [name for name in sys.modules if name.split('.')[0] in ('music_app', 'fastapi', 'psycopg')]\n"
    )
    subprocess.run([sys.executable, "-I", "-c", script], check=True, timeout=60)
