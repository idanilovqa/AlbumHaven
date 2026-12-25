"""Leaves an owner's database-backed tests out of a mutation run (scripts/ci/mutation_python.py).

The Mutation Testing workflow provisions no database, so an owner's selection in
tests/ci/measurement-owners.json names what to leave out:

    --without-fixture NAME   every test that needs the fixture NAME, directly or through another fixture
    --without-test NODE_ID   one test by node id (all cases of a parametrized test)

Neither may rot: a name that matches no collected test ends the run with a usage error instead of
quietly selecting everything, or nothing.
"""
from __future__ import annotations

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("mutation testing")
    group.addoption("--without-fixture", action="append", default=[], metavar="NAME")
    group.addoption("--without-test", action="append", default=[], metavar="NODE_ID")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    left_out: dict[str, pytest.Item] = {}
    for fixture in config.getoption("--without-fixture"):
        matched = [item for item in items if fixture in getattr(item, "fixturenames", ())]
        if not matched:
            raise pytest.UsageError(f"--without-fixture {fixture}: no collected test uses this fixture.")
        left_out.update((item.nodeid, item) for item in matched)
    for node_id in config.getoption("--without-test"):
        matched = [item for item in items if item.nodeid.split("[", 1)[0] == node_id]
        if not matched:
            raise pytest.UsageError(f"--without-test {node_id}: no collected test has this node id.")
        left_out.update((item.nodeid, item) for item in matched)
    if left_out:
        config.hook.pytest_deselected(items=list(left_out.values()))
        items[:] = [item for item in items if item.nodeid not in left_out]
