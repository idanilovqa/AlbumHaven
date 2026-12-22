"""Split the Python suite into parallel CI shards by measured time.

Each shard collects the whole suite and keeps only the units assigned to it,
so every shard computes the same assignment and no test runs twice or not at
all. A unit is a test file, which keeps module fixtures to one setup per run,
except a single test the weights list by node id: one that runs longer than
``OWN_UNIT_SECONDS`` gets a shard place of its own, so it cannot hold its file's
shard past the others.

Refresh the weights from complete runs, one folder per run holding each shard's JUnit report once
(``pytest-results.xml``, searched recursively), with
``python tests/py/pytest_shards.py <run-folder> [<run-folder> ...]``. Each unit
weighs its slowest measured run: several files run at one of two speeds from run
to run, and a median would plan their shard for the fast one.
"""
from __future__ import annotations

import json
import statistics
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Callable, Container, Iterable, Mapping
from pathlib import Path

SHARD_ENV = "ALBUM_HAVEN_PYTEST_SHARD"
WEIGHTS_PATH = Path(__file__).resolve().parents[1] / "ci" / "pytest-shard-weights.json"
OWN_UNIT_SECONDS = 120.0


def parse_shard(selection: str) -> tuple[int, int]:
    """``"2/3"`` -> ``(2, 3)``."""
    try:
        index, count = (int(part) for part in selection.split("/"))
    except ValueError:
        raise ValueError(f"{SHARD_ENV} must look like 2/3, got {selection!r}") from None
    if not 1 <= index <= count:
        raise ValueError(f"{SHARD_ENV} must name a shard from 1 to {count}, got {selection!r}")
    return index, count


def shard_unit(node_id: str, own_units: Container[str]) -> str:
    """The test's own node id when it is its own unit (the weights list it), else its file."""
    return node_id if node_id in own_units else node_id.split("::", 1)[0]


def shard_owners(units: Iterable[str], weights: Mapping[str, float], count: int) -> dict[str, int]:
    """Assign each unit to a shard number, heaviest unit first onto the lightest shard.

    A unit missing from ``weights`` (a new file) weighs the median unit.
    """
    default = statistics.median(weights.values()) if weights else 1.0
    loads = [0.0] * count
    owners: dict[str, int] = {}
    for name in sorted(set(units), key=lambda unit: (-weights.get(unit, default), unit)):
        shard = loads.index(min(loads))
        owners[name] = shard + 1
        loads[shard] += weights.get(name, default)
    return owners


def worker_order(item_units: list[str], weights: Mapping[str, float], workers: int) -> list[int]:
    """The order to hand a shard's tests to ``workers`` pytest-xdist workers, as indexes into ``item_units``.

    Work stealing first gives each worker one contiguous part of the list, sized by test count
    (``len(pending) // workers_left``), and later moves only tests not yet started. So each part
    starts with the heavy units planned for that worker, heaviest first, and light tests fill it to
    its size in their collection order. A heavy unit weighs over a quarter of a worker's share: left
    to the end of a part, it would run after the others had finished.
    """
    if workers <= 1 or not item_units:
        return list(range(len(item_units)))
    default = statistics.median(weights.values()) if weights else 1.0
    members: dict[str, list[int]] = {}
    for index, unit in enumerate(item_units):
        members.setdefault(unit, []).append(index)
    weight = {unit: weights.get(unit, default) for unit in members}
    threshold = sum(weight.values()) / workers / 4
    heavy = sorted((unit for unit in members if weight[unit] > threshold), key=lambda unit: (-weight[unit], unit))
    planned: list[list[str]] = [[] for _ in range(workers)]
    loads = [0.0] * workers
    for unit in heavy:
        part = loads.index(min(loads))
        planned[part].append(unit)
        loads[part] += weight[unit]
    heavy_units = set(heavy)
    light = [index for index, unit in enumerate(item_units) if unit not in heavy_units]
    order: list[int] = []
    for part in range(workers):
        size = (len(item_units) - len(order)) // (workers - part)
        order.extend(index for unit in planned[part] for index in members[unit])
        take = max(0, size - sum(len(members[unit]) for unit in planned[part]))
        if part == workers - 1:
            take = len(light)
        order.extend(light[:take])
        light = light[take:]
    return order


def load_weights() -> dict[str, float]:
    return json.loads(WEIGHTS_PATH.read_text(encoding="utf-8"))


def _junit_node_id(case: ET.Element) -> str:
    """``tests.py.test_x.TestCase`` + ``test_y`` -> ``tests/py/test_x.py::TestCase::test_y``."""
    parts = case.get("classname", "").split(".")
    return "::".join(["/".join(parts[:3]) + ".py", *parts[3:], case.get("name", "")])


def junit_test_seconds(junit_paths: Iterable[Path]) -> dict[str, float]:
    """Seconds per test node id in one complete run, from the JUnit reports of all its shards."""
    seconds: Counter[str] = Counter()
    for junit_path in junit_paths:
        for case in ET.parse(junit_path).getroot().iter("testcase"):
            seconds[_junit_node_id(case)] += float(case.get("time") or 0)
    return dict(seconds)


def slowest_weights(runs: Iterable[Mapping[str, float]]) -> dict[str, float]:
    """Unit weights from per-test seconds of complete runs: a test whose median passes ``OWN_UNIT_SECONDS`` is its
    own unit, every other test counts toward its file; each unit weighs its slowest run that measured it."""
    runs = list(runs)
    own = {test for test, seconds in _per_name(runs, statistics.median).items() if seconds > OWN_UNIT_SECONDS}
    unit_runs = []
    for run in runs:
        units: Counter[str] = Counter()
        for test, seconds in run.items():
            units[shard_unit(test, own)] += seconds
        unit_runs.append(units)
    return {unit: round(seconds, 1) for unit, seconds in sorted(_per_name(unit_runs, max).items())}


def _per_name(runs: Iterable[Mapping[str, float]], combine: Callable[[list[float]], float]) -> dict[str, float]:
    measured: dict[str, list[float]] = {}
    for run in runs:
        for name, seconds in run.items():
            measured.setdefault(name, []).append(seconds)
    return {name: combine(values) for name, values in measured.items()}


if __name__ == "__main__":
    weights = slowest_weights(junit_test_seconds(Path(run).rglob("pytest-results.xml")) for run in sys.argv[1:])
    WEIGHTS_PATH.write_text(json.dumps(weights, indent=2) + "\n", encoding="utf-8")
