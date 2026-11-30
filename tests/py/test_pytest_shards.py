import re
from pathlib import Path

import pytest

from tests.py import pytest_shards

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "pr-gates.yml"


def _python_job() -> str:
    """The Python job of the PR pipeline."""
    workflow = WORKFLOW.read_text(encoding="utf-8")
    return workflow.split("\n  test_python:", 1)[1].split("\n  e2e_production_parity:", 1)[0]


def _ci_shard_count() -> int:
    shards = [int(value) for value in re.search(r"\n\s+shard: \[([0-9, ]+)\]", _python_job()).group(1).split(",")]
    assert shards == list(range(1, len(shards) + 1))
    return len(shards)


def test_the_pr_pipeline_runs_four_python_shards_within_the_thirty_minute_step():
    assert _ci_shard_count() == 4
    assert "timeout-minutes: 30" in _python_job()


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
