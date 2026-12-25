"""The Python half of the manual Mutation Testing workflow (scripts/ci/mutation_python.py, P9-TESTARCH-005)."""
from __future__ import annotations

import ast
import importlib.util
import json
import re
import shlex
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
OWNER = {
    "id": "sample", "name": "Sample",
    "python": {"source": "music_app/services/sample.py", "tests": ["tests/py/test_sample.py"]},
}


def _load(name: str = "mutation_python"):
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / "scripts" / "ci" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_run_tries_every_mutant_that_fits_and_else_the_same_sample_each_time():
    mutation = _load()
    keys = [((line, 0), "operator", 0, f"job-{line}") for line in range(200)]
    assert mutation.sampled(keys, 500) == set(keys)
    sample = mutation.sampled(keys, 60)
    assert len(sample) == 60 and sample < set(keys)
    assert mutation.sampled(list(reversed(keys)), 60) == sample


def test_the_test_command_survives_the_posix_split_of_a_windows_interpreter_path():
    mutation = _load()
    text = mutation.config_text(OWNER["python"], python="C:\\Program Files\\Python\\python.exe")
    command = next(line for line in text.splitlines() if line.startswith("test-command = "))
    assert shlex.split(command.removeprefix("test-command = ")[1:-1].replace('\\"', '"')) == [
        "C:/Program Files/Python/python.exe", "-m", "pytest", "-x", "-q", "-p", "no:cacheprovider", "tests/py/test_sample.py",
    ]
    assert 'module-path = "music_app/services/sample.py"' in text


def test_the_summary_scores_only_judged_mutants_and_lists_the_survivors():
    mutation = _load()
    outcomes = ["killed"] * 3 + ["survived"] + ["incompetent"] + ["not-sampled"] * 5 + ["not-run"] * 2
    mutants = [{"outcome": outcome, "line": 10 + index, "operator": "core/NumberReplacer", "diff": "-1\n+2"} for index, outcome in enumerate(outcomes)]
    summary = mutation.summarize(OWNER, mutants)
    assert (summary["mutants"], summary["killed"], summary["survived"], summary["not-sampled"], summary["not-run"]) == (12, 3, 1, 5, 2)
    assert summary["score"] == 75.0
    assert summary["survivors"] == [{"line": 13, "operator": "core/NumberReplacer", "diff": "-1\n+2"}]
    markdown = mutation.to_markdown(summary)
    assert "| 12 | 3 | 1 | 1 | 5 | 2 | 75.0% |" in markdown
    assert "| 13 | core/NumberReplacer |" in markdown
    assert "n/a" in mutation.to_markdown(mutation.summarize(OWNER, []))


def test_an_owner_names_the_database_tests_its_command_leaves_out_and_its_report_says_so():
    mutation = _load()
    selection = {
        **OWNER["python"], "withoutFixtures": ["live_inventory"], "withoutTests": ["tests/py/test_sample.py::test_live"],
    }
    assert mutation.left_out_arguments(OWNER["python"]) == []
    assert mutation.left_out_arguments(selection) == [
        "-p", "mutation_pytest_plugin", "--without-fixture", "live_inventory", "--without-test", "tests/py/test_sample.py::test_live",
    ]
    assert " -p mutation_pytest_plugin --without-fixture live_inventory " in mutation.config_text(selection)
    markdown = mutation.to_markdown(mutation.summarize({**OWNER, "python": selection}, []))
    assert "Left out, because this run has no database: `live_inventory`, `tests/py/test_sample.py::test_live`." in markdown
    assert "Left out" not in mutation.to_markdown(mutation.summarize(OWNER, []))


def _collection(without_fixture=(), without_test=()):
    deselected = []
    config = SimpleNamespace(
        getoption=lambda name: list({"--without-fixture": without_fixture, "--without-test": without_test}[name]),
        hook=SimpleNamespace(pytest_deselected=lambda items: deselected.extend(item.nodeid for item in items)),
    )
    items = [
        SimpleNamespace(nodeid="tests/py/test_sample.py::test_pure", fixturenames=["tmp_path"]),
        SimpleNamespace(nodeid="tests/py/test_sample.py::test_live[one]", fixturenames=["monkeypatch", "live_inventory"]),
        SimpleNamespace(nodeid="tests/py/test_sample.py::test_live[two]", fixturenames=["monkeypatch", "live_inventory"]),
        SimpleNamespace(nodeid="tests/py/test_sample.py::test_seeded", fixturenames=[]),
    ]
    return config, items, deselected


def test_the_plugin_leaves_out_every_test_of_a_fixture_and_a_test_named_by_node_id():
    plugin = _load("mutation_pytest_plugin")
    config, items, deselected = _collection(["live_inventory"], ["tests/py/test_sample.py::test_seeded"])
    plugin.pytest_collection_modifyitems(config, items)
    assert [item.nodeid for item in items] == ["tests/py/test_sample.py::test_pure"]
    assert sorted(deselected) == [
        "tests/py/test_sample.py::test_live[one]", "tests/py/test_sample.py::test_live[two]", "tests/py/test_sample.py::test_seeded",
    ]


@pytest.mark.parametrize("options", [
    {"without_fixture": ["renamed_inventory"]},
    {"without_test": ["tests/py/test_sample.py::test_renamed"]},
    # A node id is whole: a prefix of a longer name leaves nothing out.
    {"without_test": ["tests/py/test_sample.py::test_see"]},
])
def test_the_plugin_refuses_a_name_that_matches_no_collected_test(options):
    plugin = _load("mutation_pytest_plugin")
    config, items, deselected = _collection(**options)
    with pytest.raises(pytest.UsageError, match="no collected test"):
        plugin.pytest_collection_modifyitems(config, items)
    assert len(items) == 4 and deselected == []


# What marks a test as needing a real database: the driver, the isolated-database support module, or another
# test module written against Postgres. An application module with Postgres in its name does not: tests hand
# those fakes and never-connected settings.
DATABASE_NAME = re.compile(r"^psycopg$|isolatedPostgres|^tests\..*postgres", re.IGNORECASE)


def _database_tests(path: Path) -> dict[str, set[str]]:
    """Each test function of the file that reaches a database, with the fixtures it needs (static reading)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    functions = {node.name: node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
    imported_from: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            imported_from.update({alias.asname or alias.name: f"{node.module}.{alias.name}" for alias in node.names})
        elif isinstance(node, ast.Import):
            imported_from.update({alias.asname or alias.name: alias.name for alias in node.names})

    def reach(name: str, seen: set[str]) -> tuple[bool, set[str]]:
        """Whether the function, its fixtures or the helpers it names reach a database, and its fixture closure."""
        if name in seen:
            return False, set()
        seen.add(name)
        if name not in functions:
            return bool(DATABASE_NAME.search(imported_from.get(name, ""))), set()
        node = functions[name]
        fixtures = {argument.arg for argument in [*node.args.args, *node.args.kwonlyargs]}
        names = {child.id for child in ast.walk(node) if isinstance(child, ast.Name)}
        local = [f"{child.module}.{alias.name}" for child in ast.walk(node) if isinstance(child, ast.ImportFrom) for alias in child.names]
        local += [alias.name for child in ast.walk(node) if isinstance(child, ast.Import) for alias in child.names]
        database = any(DATABASE_NAME.search(module) for module in local)
        for other in sorted(fixtures | names):
            found, more = reach(other, seen)
            database = database or found
            if other in fixtures:
                fixtures |= more
        return database, fixtures

    result = {}
    for name in functions:
        if name.startswith("test_"):
            database, fixtures = reach(name, set())
            if database:
                result[name] = fixtures
    return result


def test_every_python_owner_selects_only_tests_that_need_no_database():
    owners = json.loads((REPO_ROOT / "tests" / "ci" / "measurement-owners.json").read_text(encoding="utf-8"))["owners"]
    for owner in owners:
        selection = owner["python"]
        without_fixtures, without_tests = set(selection.get("withoutFixtures", [])), set(selection.get("withoutTests", []))
        used_fixtures, known_tests = set(), set()
        for file in selection["tests"]:
            tree = ast.parse((REPO_ROOT / file).read_text(encoding="utf-8"))
            known_tests |= {f"{file}::{node.name}" for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
            for test, fixtures in _database_tests(REPO_ROOT / file).items():
                used_fixtures |= fixtures
                assert fixtures & without_fixtures or f"{file}::{test}" in without_tests, (
                    f"{file}::{test} needs a database, and the Mutation Testing workflow has none: leave it out of "
                    f"owner {owner['id']!r} in tests/ci/measurement-owners.json (withoutFixtures or withoutTests)."
                )
        # What an owner leaves out exists, so a rename is seen here and not first in a manual run.
        assert without_fixtures <= used_fixtures, (owner["id"], without_fixtures - used_fixtures)
        assert without_tests <= known_tests, (owner["id"], without_tests - known_tests)
