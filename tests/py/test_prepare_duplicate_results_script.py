import io
from types import SimpleNamespace

import pytest

from music_app.services import loose_track_store, problematic_index
from scripts import prepare_duplicate_results

READY = {"problematic_index": "ready", "duplicate_results": "ready", "changed_albums_waiting": 0,
         "changed_loose_groups_waiting": 0, "changed_cue_sheets_waiting": 0}
REPOSITORY = SimpleNamespace(_inventory_repository="inventory", _owned_connection_context="connect")


@pytest.fixture(autouse=True)
def _loose_tracks_store(monkeypatch):
    """The step also builds the Loose Tracks store; these cases cover the index, so the store is ready."""
    built = []

    def prepare(inventory, connect, *, progress=None):
        built.append((inventory, connect))
        progress("batch", done=500, total=159547, tracks=2)

    monkeypatch.setattr(loose_track_store, "prepare", prepare)
    monkeypatch.setattr(loose_track_store, "serving_readiness", lambda _connect: "ready")
    return built


def _run(*arguments):
    output, errors = io.StringIO(), io.StringIO()
    code = prepare_duplicate_results.main(
        arguments, stdout=output, stderr=errors, repository_factory=lambda: REPOSITORY,
    )
    return code, output.getvalue(), errors.getvalue()


@pytest.mark.parametrize("arguments, rebuild", [((), False), (("--rebuild",), True)])
def test_the_step_reports_progress_and_exits_zero_only_once_ready(monkeypatch, arguments, rebuild):
    asked = []

    def prepare(repository, *, rebuild_duplicates, report):
        asked.append((repository, rebuild_duplicates))
        report("Duplicate results", 500, 14866)

    monkeypatch.setattr(problematic_index, "prepare_for_serving", prepare)
    monkeypatch.setattr(problematic_index, "serving_readiness", lambda _repository: dict(READY))

    code, output, errors = _run(*arguments)

    assert (code, errors, asked) == (0, "", [(REPOSITORY, rebuild)])
    assert "Duplicate results: 500/14866" in output
    assert "Loose Tracks store: 500/159547" in output
    assert "READY" in output and "loose_tracks_store=ready" in output


@pytest.mark.parametrize("state", ["missing", "building", "failed", "outdated"])
def test_the_step_fails_while_the_loose_tracks_store_is_not_ready(monkeypatch, state):
    monkeypatch.setattr(problematic_index, "prepare_for_serving", lambda *_a, **_k: None)
    monkeypatch.setattr(problematic_index, "serving_readiness", lambda _repository: dict(READY))
    monkeypatch.setattr(loose_track_store, "serving_readiness", lambda _connect: state)

    code, _output, errors = _run()

    assert code == 1 and f"loose_tracks_store={state}" in errors


def test_the_check_does_not_build_the_loose_tracks_store(monkeypatch, _loose_tracks_store):
    monkeypatch.setattr(problematic_index, "serving_readiness", lambda _repository: dict(READY))

    assert _run("--check")[0] == 0
    assert _loose_tracks_store == [], "--check changes nothing"


@pytest.mark.parametrize("field, value", [
    ("problematic_index", None),
    ("duplicate_results", "building"),
    ("changed_albums_waiting", 3),
    ("changed_loose_groups_waiting", 2),
    ("changed_cue_sheets_waiting", 1),
])
def test_the_check_changes_nothing_and_fails_while_not_ready(monkeypatch, field, value):
    monkeypatch.setattr(problematic_index, "prepare_for_serving", lambda *_a, **_k: pytest.fail("--check must not write"))
    monkeypatch.setattr(problematic_index, "serving_readiness", lambda _repository: {**READY, field: value})

    code, output, errors = _run("--check")

    assert (code, output) == (1, "")
    assert "do not start serving" in errors


@pytest.mark.parametrize("error, shown", [
    (problematic_index.PreparationError("stop every writer first"), "stop every writer first"),
    (RuntimeError("postgresql://user:secret@host/db"), "RuntimeError"),
])
def test_a_failure_exits_non_zero_without_quoting_the_connection(monkeypatch, error, shown):
    def fail(*_arguments, **_options):
        raise error

    monkeypatch.setattr(problematic_index, "prepare_for_serving", fail)

    code, _output, errors = _run()

    assert code == 1
    assert shown in errors
    assert "secret" not in errors
