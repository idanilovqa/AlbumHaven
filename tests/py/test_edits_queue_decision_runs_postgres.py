"""Approve all and Undo all as a background run on real isolated PostgreSQL (0930): what it decides, where it goes on
after a stop, and what it says of itself."""
from __future__ import annotations

from music_app.services import musicbrainz_correction_decision_runs as decision_runs_module
from tests.e2e.support import isolatedPostgres
from tests.py.edits_queue_runs_testing import decision_runs
from tests.py.test_edits_queue_search_postgres import _searched
from tests.py.test_musicbrainz_release_identity_postgres import NOW


def _states(service):
    return {(album["album_key"], row["field"], row["disc_number"], row["track_number"], row["proposed_value"]): row["state"]
            for part in service.edits_queue_sections()["sections"].values() for page in part["pages"].values()
            for album in page["albums"] for row in album["rows"]}


def _begun(monkeypatch, action, sections):
    setup_url, service = _searched(monkeypatch)
    monkeypatch.setattr(decision_runs_module, "RUN_ALBUMS", 1)
    runs = decision_runs(service._repository)
    before = _states(service)
    started = runs.start(action=action, sections=sections, actor_account_id=None, observed_at=NOW)
    return setup_url, service, runs, before, started


def test_undo_all_goes_album_by_album_keeps_its_place_and_ends_with_every_change_undone(monkeypatch):
    _url, service, runs, before, started = _begun(monkeypatch, "undo", ["review", "applied"])
    assert started["total_changes"] == len(before) > 0
    assert _states(service) == before, "the request itself decides nothing"
    assert runs.start(action="approve", sections=["review"], actor_account_id=None, observed_at=NOW) is None, \
        "one run at a time"

    seen = [service.edits_queue_sections()["deciding"]]
    more = True
    while more:
        # A worker of its own for each batch, as after a restart: the run's place is all it needs.
        more, _decided, _undone_by = decision_runs(service._repository).decide_next(observed_at=NOW)
        seen.append(service.edits_queue_sections()["deciding"])

    assert seen[0] == {"action": "undo", "checked": 0, "total": len(before), "running": True, "failed": False}
    checked = [run["checked"] for run in seen if run]
    assert checked == sorted(checked) and 0 < checked[1] < len(before), "a stop between batches loses nothing"
    assert seen[-1] is None and runs.latest()["checked_changes"] == len(before)
    assert set(_states(service).values()) <= {"undone"}
    assert runs.decide_next(observed_at=NOW) == (False, 0, None), "an ended run is not gone on with"


def test_approve_all_and_its_unapprove_leave_automatic_changes_as_they_are(monkeypatch):
    _url, service, runs, before, _started = _begun(monkeypatch, "approve", ["review"])
    waiting = {key for key, state in before.items() if state == "pending"}
    assert waiting

    def finish():
        while runs.decide_next(observed_at=NOW)[0]:
            pass

    finish()
    assert _states(service) == {**before, **dict.fromkeys(waiting, "approved")}
    assert runs.start(action="unapprove", sections=["review"], actor_account_id=None, observed_at=NOW)
    finish()
    assert _states(service) == before


def test_a_change_compared_after_the_request_was_not_on_the_page_and_waits(monkeypatch):
    setup_url, service, runs, before, _started = _begun(monkeypatch, "approve", ["review"])
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_album_musicbrainz_corrections set signature = 'recompute'"
                           " where album_key = 'rel-cedar'")
        ids = [row["id"] for row in connection.execute(
            "select id from library.local_albums where album_key = 'rel-cedar'").fetchall()]
    assert service._repository.refresh(album_ids=ids, observed_at=NOW) == 1

    while runs.decide_next(observed_at=NOW)[0]:
        pass

    after = _states(service)
    assert {key: state for key, state in after.items() if key[0] == "rel-cedar"} == \
        {key: state for key, state in before.items() if key[0] == "rel-cedar"}
    assert "pending" not in {state for key, state in after.items() if key[0] != "rel-cedar"}


def test_a_run_that_cannot_go_on_ends_where_it_stands_and_another_can_start(monkeypatch):
    _url, service, runs, _before, _started = _begun(monkeypatch, "undo", ["review", "applied"])
    runs.decide_next(observed_at=NOW)
    partly = _states(service)

    runs.fail(observed_at=NOW)

    assert runs.latest()["failed"] is True and service.edits_queue_sections()["deciding"] is None
    assert _states(service) == partly and set(partly.values()) - {"undone"}
    assert runs.start(action="undo", sections=["review", "applied"], actor_account_id=None, observed_at=NOW)
