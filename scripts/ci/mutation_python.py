"""Mutation testing of one Python owner (P9-TESTARCH-005, first report). For information only: it gates nothing.

cosmic-ray changes the owner's source one small step at a time (a mutant) and runs the owner's tests
against each: a mutant the tests still pass on survived, and names behaviour no test checks. The run
is bounded twice: at most ``--mutants`` mutants are tried, sampled with a fixed seed so a repeat
tries the same ones, and the run stops after ``--minutes`` with the rest reported as not run.

    python scripts/ci/mutation_python.py --owner <id> --output <dir> [--mutants 60] [--minutes 35] [--summary <file>]

Owners: tests/ci/measurement-owners.json. cosmic-ray comes from requirements-mutation.txt, which
only the manual Mutation Testing workflow installs.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import subprocess
import sys
from collections import Counter
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
OWNERS = REPO_ROOT / "tests" / "ci" / "measurement-owners.json"
SEED = 20261224
# One run of an owner's tests; a mutant that makes them hang this long counts as killed.
TEST_TIMEOUT_SECONDS = 180
LISTED = 40
# Loaded by name from scripts/ci, which `run` puts on the test processes' import path.
PLUGIN = "mutation_pytest_plugin"


def owner_named(owner_id: str, owners_path: Path = OWNERS) -> dict:
    owners = json.loads(owners_path.read_text(encoding="utf-8"))["owners"]
    owner = next((entry for entry in owners if entry["id"] == owner_id), None)
    if owner is None:
        raise SystemExit(f"{owner_id!r} is not an owner in {owners_path.name}: {[entry['id'] for entry in owners]}")
    for file in (owner["python"]["source"], *owner["python"]["tests"]):
        if not (REPO_ROOT / file).is_file():
            raise SystemExit(f"{file} of owner {owner_id!r} does not exist; update {owners_path.name}.")
    return owner


def left_out_arguments(selection: dict) -> list[str]:
    """The pytest arguments that leave the owner's database-backed tests out (mutation_pytest_plugin.py)."""
    arguments = [
        *(part for name in selection.get("withoutFixtures", []) for part in ("--without-fixture", name)),
        *(part for node_id in selection.get("withoutTests", []) for part in ("--without-test", node_id)),
    ]
    return ["-p", PLUGIN, *arguments] if arguments else []


def config_text(selection: dict, python: str = sys.executable) -> str:
    """``selection``: the owner's ``python`` entry (source, tests and what to leave out)."""
    source, tests = selection["source"], selection["tests"]
    # cosmic-ray splits the command as a POSIX shell would, so the interpreter's path keeps no backslash.
    command = " ".join([
        f'"{Path(python).as_posix()}"', "-m", "pytest", "-x", "-q", "-p", "no:cacheprovider", *left_out_arguments(selection), *tests,
    ])
    return "\n".join([
        "[cosmic-ray]",
        f"module-path = {json.dumps(source)}",
        f"timeout = {TEST_TIMEOUT_SECONDS}.0",
        "excluded-modules = []",
        f"test-command = {json.dumps(command)}",
        "", "[cosmic-ray.distributor]", 'name = "local"', "",
    ])


def sampled(keys: list[tuple], count: int, seed: int = SEED) -> set[tuple]:
    """The mutants to try: all of them when they fit, else ``count`` chosen the same way on every run."""
    ordered = sorted(keys)
    return set(ordered if len(ordered) <= count else random.Random(seed).sample(ordered, count))


def summarize(owner: dict, mutants: list[dict]) -> dict:
    """``mutants``: one entry per mutant with its ``outcome`` (killed, survived, incompetent, not-sampled, not-run)."""
    counts = Counter(mutant["outcome"] for mutant in mutants)
    judged = counts["killed"] + counts["survived"]
    return {
        "owner": owner["id"], "name": owner["name"], "language": "python",
        "source": owner["python"]["source"], "tests": owner["python"]["tests"],
        "left-out": [*owner["python"].get("withoutFixtures", []), *owner["python"].get("withoutTests", [])],
        "note": owner["python"].get("note"),
        "mutants": len(mutants), **{name: counts[name] for name in ("killed", "survived", "incompetent", "not-sampled", "not-run")},
        "score": round(100 * counts["killed"] / judged, 1) if judged else None,
        "survivors": sorted(
            ({key: mutant[key] for key in ("line", "operator", "diff")} for mutant in mutants if mutant["outcome"] == "survived"),
            key=lambda mutant: (mutant["line"], mutant["operator"]),
        ),
    }


def to_markdown(summary: dict) -> str:
    score = "n/a" if summary["score"] is None else f"{summary['score']}%"
    lines = [
        f"## Mutation testing: {summary['name']} (Python)", "",
        f"`{summary['source']}` against {', '.join(f'`{test}`' for test in summary['tests'])}. For information only.", "",
        *([f"Left out, because this run has no database: {', '.join(f'`{name}`' for name in summary['left-out'])}.", ""] if summary["left-out"] else []),
        *([summary["note"], ""] if summary["note"] else []),
        "| Mutants found | Killed | Survived | Could not run | Not sampled | Not run in time | Killed of those judged |",
        "|---|---|---|---|---|---|---|",
        f"| {summary['mutants']} | {summary['killed']} | {summary['survived']} | {summary['incompetent']} |"
        f" {summary['not-sampled']} | {summary['not-run']} | {score} |",
    ]
    if summary["survivors"]:
        lines += ["", "Surviving mutants (the tests passed with this change):", "", "| Line | Change |", "|---|---|"]
        lines += [f"| {mutant['line']} | {mutant['operator']} |" for mutant in summary["survivors"][:LISTED]]
        if len(summary["survivors"]) > LISTED:
            lines.append(f"\n{len(summary['survivors']) - LISTED} more in the JSON report.")
    return "\n".join(lines) + "\n"


def _stop(process: subprocess.Popen) -> None:
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True, check=False)
    else:
        process.kill()
    process.wait()


def run(owner: dict, output: Path, mutants: int, minutes: float) -> dict | None:
    """The owner's summary, or None when its tests fail on the unchanged source."""
    from cosmic_ray.work_db import WorkDB, use_db
    from cosmic_ray.work_item import TestOutcome, WorkerOutcome, WorkResult

    source = owner["python"]["source"]
    output.mkdir(parents=True, exist_ok=True)
    config = output / f"{owner['id']}.toml"
    session = output / f"{owner['id']}.sqlite"
    session.unlink(missing_ok=True)
    config.write_text(config_text(owner["python"]), encoding="utf-8")
    cosmic_ray = [sys.executable, "-m", "cosmic_ray.cli"]
    environment = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, [str(Path(__file__).parent), os.environ.get("PYTHONPATH")]))}
    if subprocess.run([*cosmic_ray, "baseline", str(config)], cwd=REPO_ROOT, env=environment, check=False).returncode:
        config.unlink()
        return None
    subprocess.run([*cosmic_ray, "init", str(config), str(session)], cwd=REPO_ROOT, check=True)

    def key(item) -> tuple:
        mutation = item.mutations[0]
        return (tuple(mutation.start_pos), mutation.operator_name, mutation.occurrence, item.job_id)

    with use_db(session, WorkDB.Mode.open) as database:
        items = list(database.pending_work_items)
        chosen = sampled([key(item) for item in items], mutants)
        left_out = [item.job_id for item in items if key(item) not in chosen]
        database.set_multiple_results(left_out, WorkResult(worker_outcome=WorkerOutcome.SKIPPED, output="not sampled"))

    original = (REPO_ROOT / source).read_bytes()
    process = subprocess.Popen([*cosmic_ray, "exec", str(config), str(session)], cwd=REPO_ROOT, env=environment)
    try:
        process.wait(timeout=minutes * 60)
    except subprocess.TimeoutExpired:
        _stop(process)
    finally:
        # cosmic-ray edits the source in place; a stopped run can leave a mutant behind.
        (REPO_ROOT / source).write_bytes(original)

    records = []
    with use_db(session, WorkDB.Mode.open) as database:
        results = {item.job_id: result for item, result in database.completed_work_items}
        for item in database.work_items:
            result = results.get(item.job_id)
            if result is None:
                outcome = "not-run"
            elif result.worker_outcome == WorkerOutcome.SKIPPED:
                outcome = "not-sampled"
            elif result.test_outcome == TestOutcome.SURVIVED:
                outcome = "survived"
            elif result.test_outcome == TestOutcome.KILLED:
                outcome = "killed"
            else:
                outcome = "incompetent"
            mutation = item.mutations[0]
            records.append({
                "outcome": outcome, "line": mutation.start_pos[0], "operator": mutation.operator_name,
                "diff": result.diff if result else None,
            })
    with (output / f"mutation-python-{owner['id']}.html").open("w", encoding="utf-8") as html:
        render = "from cosmic_ray.tools.html import report_html; report_html()"
        subprocess.run([sys.executable, "-c", render, "--hide-skipped", str(session)], cwd=REPO_ROOT, stdout=html, check=False)
    config.unlink()
    session.unlink()
    return summarize(owner, records)


def main(arguments: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--owner", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--mutants", type=int, default=60)
    parser.add_argument("--minutes", type=float, default=35)
    parser.add_argument("--summary", type=Path)
    options = parser.parse_args(arguments)
    owner = owner_named(options.owner)
    summary = run(owner, options.output.resolve(), options.mutants, options.minutes)
    if summary is None:
        markdown = (
            f"## Mutation testing: {owner['name']} (Python)\n\n"
            "Nothing was measured: the owner's tests fail on the unchanged source, or a test it leaves out no longer "
            "exists (the log above has their output).\n"
        )
    else:
        markdown = to_markdown(summary)
        (options.output / f"mutation-python-{owner['id']}.json").write_text(json.dumps(summary, indent=1) + "\n", encoding="utf-8")
    (options.output / f"mutation-python-{owner['id']}.md").write_text(markdown, encoding="utf-8")
    if options.summary:
        with options.summary.open("a", encoding="utf-8") as file:
            file.write(markdown)
    print(markdown)
    if summary is None:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
