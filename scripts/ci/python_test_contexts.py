"""Which tests run which application lines (P9-AUD-PYTEST-001). For information only: it flags, it never fails.

Reads a combined coverage.py data file recorded with one context per test (``--cov-context=test``)
and writes, without keeping the raw per-test data:

- ``python-test-contexts.json``: per test its covered line and file counts, the groups of tests that
  cover exactly the same lines, and each test whose lines are a strict subset of another test's;
- ``python-owner-line-tests.json``: for each owner source in ``tests/ci/measurement-owners.json``,
  the tests that run each line;
- ``python-test-contexts.md``: the summary of both.

A flag is a candidate, not a verdict: equal or contained line sets say nothing about what a test
asserts. A line that runs once per process (an import, a cached value) belongs to whichever test
reached it first.

    python scripts/ci/python_test_contexts.py --data <.coverage> --owners <json> --output <dir> [--summary <file>]

The data file is read as SQLite in coverage.py's documented schema, so this module needs no package.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path

PHASES = ("|setup", "|run", "|teardown")
LISTED = 20

TestLines = dict[str, dict[str, int]]


def read_test_lines(data_file: Path) -> TestLines:
    """Each test's covered lines as one bit mask per file (bit n is line n), over all its phases."""
    tests: TestLines = defaultdict(dict)
    with closing(sqlite3.connect(f"file:{data_file.as_posix()}?mode=ro", uri=True)) as database:
        rows = database.execute(
            "select context.context, file.path, line_bits.numbits from line_bits"
            " join context on context.id = line_bits.context_id join file on file.id = line_bits.file_id"
        )
        for context, path, numbits in rows:
            test = next((context[: -len(phase)] for phase in PHASES if context.endswith(phase)), None)
            mask = int.from_bytes(numbits, "little")
            if test is None or not mask:
                continue
            files = tests[test]
            path = path.replace("\\", "/")
            files[path] = files.get(path, 0) | mask
    return dict(tests)


def _contains(larger: dict[str, int], smaller: dict[str, int]) -> bool:
    return all(mask & ~larger.get(path, 0) == 0 for path, mask in smaller.items())


def _line_count(files: dict[str, int]) -> int:
    return sum(mask.bit_count() for mask in files.values())


def overlap(tests: TestLines) -> dict:
    """Groups of tests with identical lines, and for each distinct line set its smallest strict superset."""
    groups: dict[tuple, list[str]] = defaultdict(list)
    for test in sorted(tests):
        groups[tuple(sorted(tests[test].items()))].append(test)
    distinct = [(members, dict(key), sum(mask.bit_count() for _, mask in key)) for key, members in groups.items()]
    by_file: dict[str, list[int]] = defaultdict(list)
    for index, (_, files, _) in enumerate(distinct):
        for path in files:
            by_file[path].append(index)
    subsets = {}
    for index, (members, files, lines) in enumerate(distinct):
        # A superset covers every file of this set, so the file fewest sets touch names all candidates.
        rarest = min(files, key=lambda path: len(by_file[path]))
        larger = [other for other in by_file[rarest] if other != index and distinct[other][2] > lines
                  and _contains(distinct[other][1], files)]
        if larger:
            smallest = min(larger, key=lambda other: (distinct[other][2], distinct[other][0][0]))
            for member in members:
                subsets[member] = {"within": distinct[smallest][0][0], "supersets": len(larger)}
    identical = sorted((members for members, _, _ in distinct if len(members) > 1), key=lambda members: (-len(members), members))
    return {"identical": identical, "subsets": subsets}


def owner_line_tests(tests: TestLines, sources: list[str]) -> dict:
    """Per owner source: line ranges with the tests that run them, each distinct test set stored once."""
    names = sorted(tests)
    index_of = {name: index for index, name in enumerate(names)}
    sets: dict[tuple[int, ...], int] = {}
    files = {}
    for source in sources:
        by_line: dict[int, list[int]] = defaultdict(list)
        for name in names:
            mask = tests[name].get(source, 0)
            while mask:
                lowest = mask & -mask
                by_line[lowest.bit_length() - 1].append(index_of[name])
                mask ^= lowest
        ranges: list[list[int]] = []
        for line in sorted(by_line):
            set_id = sets.setdefault(tuple(by_line[line]), len(sets))
            if ranges and ranges[-1][1] == line - 1 and ranges[-1][2] == set_id:
                ranges[-1][1] = line
            else:
                ranges.append([line, line, set_id])
        files[source] = {
            "lines": len(by_line),
            "linesRunByOneTest": sum(1 for covering in by_line.values() if len(covering) == 1),
            "tests": len({test for covering in by_line.values() for test in covering}),
            "ranges": ranges,
        }
    return {"tests": names, "sets": [list(members) for members in sets], "files": files}


def same_function(members: list[str]) -> bool:
    return len({member.split("[", 1)[0] for member in members}) == 1


def to_markdown(tests: TestLines, flagged: dict, owners: dict) -> str:
    identical, subsets = flagged["identical"], flagged["subsets"]
    lines = [
        "## Python tests by the lines they run", "",
        "For information only. A flag is a candidate to look at, not proof that a test is redundant.", "",
        f"- Tests that ran application lines: {len(tests)}",
        f"- Groups of tests running exactly the same lines: {len(identical)} ({sum(map(len, identical))} tests;"
        f" {sum(1 for members in identical if same_function(members))} groups are cases of one parametrized test)",
        f"- Tests whose lines are a strict subset of another test's: {len(subsets)}", "",
        "### Largest groups of tests running the same lines", "", "| Tests | Lines | First test |", "|---|---|---|",
    ]
    for members in identical[:LISTED]:
        lines.append(f"| {len(members)} | {_line_count(tests[members[0]])} | `{members[0]}` |")
    lines += ["", "### Owner sources", "", "| Source | Lines run | Run by one test only | Tests |", "|---|---|---|---|"]
    for source, entry in owners["files"].items():
        lines.append(f"| {source} | {entry['lines']} | {entry['linesRunByOneTest']} | {entry['tests']} |")
    return "\n".join(lines) + "\n"


def main(arguments: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--owners", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--summary", type=Path)
    options = parser.parse_args(arguments)
    tests = read_test_lines(options.data)
    flagged = overlap(tests)
    sources = [owner["python"]["source"] for owner in json.loads(options.owners.read_text(encoding="utf-8"))["owners"]]
    owners = owner_line_tests(tests, sources)
    report = {
        "tests": {name: {"lines": _line_count(files), "files": len(files)} for name, files in sorted(tests.items())},
        **flagged,
    }
    markdown = to_markdown(tests, flagged, owners)
    options.output.mkdir(parents=True, exist_ok=True)
    (options.output / "python-test-contexts.json").write_text(json.dumps(report, separators=(",", ":")) + "\n", encoding="utf-8")
    (options.output / "python-owner-line-tests.json").write_text(json.dumps(owners, separators=(",", ":")) + "\n", encoding="utf-8")
    (options.output / "python-test-contexts.md").write_text(markdown, encoding="utf-8")
    if options.summary:
        with options.summary.open("a", encoding="utf-8") as summary:
            summary.write(markdown)
    print(markdown)


if __name__ == "__main__":
    main()
