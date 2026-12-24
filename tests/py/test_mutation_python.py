"""The Python half of the manual Mutation Testing workflow (scripts/ci/mutation_python.py, P9-TESTARCH-005)."""
from __future__ import annotations

import importlib.util
import shlex
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
OWNER = {
    "id": "sample", "name": "Sample",
    "python": {"source": "music_app/services/sample.py", "tests": ["tests/py/test_sample.py"]},
}


def _load():
    spec = importlib.util.spec_from_file_location("mutation_python", REPO_ROOT / "scripts" / "ci" / "mutation_python.py")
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
    text = mutation.config_text("music_app/services/sample.py", ["tests/py/test_sample.py"], python="C:\\Program Files\\Python\\python.exe")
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
