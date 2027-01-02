import json
from pathlib import Path

import pytest

from tests.py import pytest_shards

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "pr-gates.yml"
WAVES = Path(__file__).resolve().parents[2] / "tests" / "ci" / "ci-waves.json"


def _python_job() -> str:
    """The Python job of the PR pipeline."""
    workflow = WORKFLOW.read_text(encoding="utf-8")
    return workflow.split("\n  test_python:", 1)[1].split("\n  e2e_production_parity:", 1)[0]


def _ci_shard_count() -> int:
    """The shards the plan splits over the Python job and its wave-two copy, as the job runs them."""
    shards = json.loads(WAVES.read_text(encoding="utf-8"))["split"]["test_python"]["units"]
    assert shards == list(range(1, len(shards) + 1))
    job = _python_job()
    # The job takes its shards from the plan's list of those units and tells each one their total.
    assert "shard: ${{ fromJSON(needs.review_scope.outputs.test_python_wave1_json" in job
    assert f"ALBUM_HAVEN_PYTEST_SHARD: ${{{{ matrix.shard }}}}/{len(shards)}\n" in job.replace("\r\n", "\n")
    return len(shards)


def test_the_pr_pipeline_runs_fourteen_python_shards_of_three_workers_within_the_thirty_minute_step():
    assert _ci_shard_count() == 14
    assert "PYTEST_WORKERS: 3" in _python_job()
    assert "-n $env:PYTEST_WORKERS --dist worksteal" in _python_job()
    # The job sets the limit once; its wave-two copy takes the same value by alias.
    assert "timeout-minutes: &python-timeout-minutes 30" in _python_job()
    assert "timeout-minutes: *python-timeout-minutes" in _python_job()


def test_every_file_lands_in_exactly_one_shard_and_heavy_files_spread_out():
    weights = {"a.py": 10.0, "b.py": 9.0, "c.py": 8.0, "d.py": 1.0, "e.py": 1.0}

    owners = pytest_shards.shard_owners([*weights, "new.py", "a.py"], weights, 3)

    assert sorted(owners) == ["a.py", "b.py", "c.py", "d.py", "e.py", "new.py"]
    assert {owners["a.py"], owners["b.py"], owners["c.py"]} == {1, 2, 3}
    assert set(owners.values()) <= {1, 2, 3}


def test_the_assignment_does_not_depend_on_collection_order():
    weights = pytest_shards.load_weights()
    files = sorted(weights)

    assert pytest_shards.shard_owners(files, weights, 3) == pytest_shards.shard_owners(reversed(files), weights, 3)


def test_the_checked_in_weights_split_the_suite_evenly_across_the_ci_shards():
    weights = pytest_shards.load_weights()
    count = _ci_shard_count()
    loads = [0.0] * count
    for file, shard in pytest_shards.shard_owners(weights, weights, count).items():
        loads[shard - 1] += weights[file]

    assert max(loads) <= 1.05 * sum(loads) / count


@pytest.mark.parametrize("selection", ["", "3", "0/3", "4/3", "a/b"])
def test_a_malformed_shard_selection_is_refused(selection):
    with pytest.raises(ValueError, match="ALBUM_HAVEN_PYTEST_SHARD"):
        pytest_shards.parse_shard(selection)


def test_shard_selection_parses_index_and_count():
    assert pytest_shards.parse_shard("2/3") == (2, 3)


def test_a_test_the_weights_list_by_node_id_is_its_own_unit_apart_from_its_file():
    weights = {"a.py": 5.0, "a.py::test_long": 50.0}

    assert pytest_shards.shard_unit("a.py::test_long", weights) == "a.py::test_long"
    assert pytest_shards.shard_unit("a.py::test_short[1]", weights) == "a.py"
    owners = pytest_shards.shard_owners(["a.py", "a.py::test_long"], weights, 2)
    assert owners["a.py"] != owners["a.py::test_long"]


def test_refreshed_weights_split_off_tests_by_median_and_weigh_each_unit_by_its_slowest_run():
    long_test, short_test = "tests/py/test_a.py::test_long", "tests/py/test_a.py::test_short"
    runs = [
        {long_test: 300.0, short_test: 2.0},
        {long_test: 100.0, short_test: 4.0},  # a fast runner: still its own unit, by its median
        {long_test: 200.0, short_test: 3.0, "tests/py/test_b.py::test_new": 1.0},
    ]

    assert pytest_shards.slowest_weights(runs) == {
        long_test: 300.0,
        "tests/py/test_a.py": 4.0,
        "tests/py/test_b.py": 1.0,
    }


def test_each_worker_part_starts_with_its_planned_heavy_units_and_keeps_every_test_once():
    item_units = ["light.py"] * 9 + ["heavy-a.py"] * 2 + ["heavy-b.py"] + ["small.py"] * 4
    weights = {"light.py": 9.0, "heavy-a.py": 60.0, "heavy-b.py": 50.0, "small.py": 4.0}

    order = pytest_shards.worker_order(item_units, weights, 2)

    assert sorted(order) == list(range(len(item_units)))
    first_size = len(item_units) // 2
    assert [item_units[index] for index in order[:2]] == ["heavy-a.py", "heavy-a.py"]
    assert item_units[order[first_size]] == "heavy-b.py"


def test_one_worker_keeps_the_collection_order():
    assert pytest_shards.worker_order(["b.py", "a.py", "b.py"], {"a.py": 1.0, "b.py": 9.0}, 1) == [0, 1, 2]
