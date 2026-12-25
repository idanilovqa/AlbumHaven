"""The per-test line report of the weekly coverage run (scripts/ci/python_test_contexts.py, P9-AUD-PYTEST-001)."""
from __future__ import annotations

import importlib.util
import json
import sqlite3
from contextlib import closing
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "ci" / "python_test_contexts.py"
SOURCE = "music_app/services/sample.py"


def _load():
    spec = importlib.util.spec_from_file_location("python_test_contexts", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _numbits(lines: set[int]) -> bytes:
    mask = sum(1 << line for line in lines)
    return mask.to_bytes(mask.bit_length() // 8 + 1, "little")


def _data_file(path: Path, records: list[tuple[str, str, set[int]]]) -> Path:
    """A coverage.py data file as coverage writes it: one numbits row per context and file."""
    with closing(sqlite3.connect(path)) as database:
        database.executescript(
            "create table file (id integer primary key, path text);"
            "create table context (id integer primary key, context text);"
            "create table line_bits (file_id integer, context_id integer, numbits blob);"
        )
        ids: dict[tuple[str, str], int] = {}
        for context, file, lines in records:
            for table, value in (("context", context), ("file", file)):
                if (table, value) not in ids:
                    ids[table, value] = database.execute(f"insert into {table} values (null, ?)", (value,)).lastrowid
            database.execute("insert into line_bits values (?, ?, ?)", (ids["file", file], ids["context", context], _numbits(lines)))
        database.commit()
    return path


RECORDS = [
    ("", "music_app\\services\\sample.py", {1, 2}),
    ("tests/py/test_a.py::test_wide|setup", "music_app\\services\\sample.py", {3}),
    ("tests/py/test_a.py::test_wide|run", "music_app\\services\\sample.py", {4, 5, 9}),
    ("tests/py/test_a.py::test_wide|run", "music_app\\other.py", {7}),
    ("tests/py/test_a.py::test_narrow|run", "music_app\\services\\sample.py", {4, 5}),
    ("tests/py/test_a.py::test_case[one]|run", "music_app\\other.py", {7, 8}),
    ("tests/py/test_a.py::test_case[two]|run", "music_app\\other.py", {7, 8}),
]


def test_a_test_owns_the_lines_of_all_its_phases_and_lines_outside_any_test_belong_to_none(tmp_path):
    contexts = _load()
    tests = contexts.read_test_lines(_data_file(tmp_path / "data", RECORDS))
    assert sorted(tests) == [
        "tests/py/test_a.py::test_case[one]", "tests/py/test_a.py::test_case[two]",
        "tests/py/test_a.py::test_narrow", "tests/py/test_a.py::test_wide",
    ]
    assert tests["tests/py/test_a.py::test_wide"] == {SOURCE: sum(1 << line for line in (3, 4, 5, 9)), "music_app/other.py": 1 << 7}


def test_identical_line_sets_form_a_group_and_a_contained_set_names_its_smallest_superset(tmp_path):
    contexts = _load()
    flagged = contexts.overlap(contexts.read_test_lines(_data_file(tmp_path / "data", RECORDS)))
    assert flagged["identical"] == [["tests/py/test_a.py::test_case[one]", "tests/py/test_a.py::test_case[two]"]]
    assert contexts.same_function(flagged["identical"][0])
    # The parametrized cases run line 8 of other.py, which test_wide does not: neither contains the other.
    assert flagged["subsets"] == {"tests/py/test_a.py::test_narrow": {"within": "tests/py/test_a.py::test_wide", "supersets": 1}}


def test_the_report_names_the_tests_that_run_each_owner_line_and_keeps_no_raw_data(tmp_path):
    contexts = _load()
    owners = tmp_path / "owners.json"
    owners.write_text(json.dumps({"owners": [{"python": {"source": SOURCE}}]}), encoding="utf-8")
    summary = tmp_path / "summary.md"
    contexts.main([
        "--data", str(_data_file(tmp_path / "data", RECORDS)), "--owners", str(owners),
        "--output", str(tmp_path / "report"), "--summary", str(summary),
    ])
    assert sorted(path.name for path in (tmp_path / "report").iterdir()) == [
        "python-owner-line-tests.json", "python-test-contexts.json", "python-test-contexts.md",
    ]
    lines = json.loads((tmp_path / "report" / "python-owner-line-tests.json").read_text(encoding="utf-8"))
    entry = lines["files"][SOURCE]
    covering = {
        line: [lines["tests"][test] for test in lines["sets"][set_id]]
        for first, last, set_id in entry["ranges"] for line in range(first, last + 1)
    }
    assert covering == {
        3: ["tests/py/test_a.py::test_wide"],
        4: ["tests/py/test_a.py::test_narrow", "tests/py/test_a.py::test_wide"],
        5: ["tests/py/test_a.py::test_narrow", "tests/py/test_a.py::test_wide"],
        9: ["tests/py/test_a.py::test_wide"],
    }
    assert (entry["lines"], entry["linesRunByOneTest"], entry["tests"]) == (4, 2, 2)
    report = json.loads((tmp_path / "report" / "python-test-contexts.json").read_text(encoding="utf-8"))
    assert report["tests"]["tests/py/test_a.py::test_wide"] == {"lines": 5, "files": 2}
    markdown = summary.read_text(encoding="utf-8")
    assert "- Tests that ran application lines: 4" in markdown
    assert "1 groups are cases of one parametrized test" in markdown
    assert f"| {SOURCE} | 4 | 2 | 2 |" in markdown

