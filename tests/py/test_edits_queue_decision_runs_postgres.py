"""Approve all and Undo all as a background run on real isolated PostgreSQL (0930): what it decides, where it goes on
after a stop, and what it says of itself."""
from __future__ import annotations

from datetime import timedelta

import pytest

from music_app.services import musicbrainz_correction_decision_runs as decision_runs_module
from tests.e2e.support import isolatedPostgres
from tests.py.edits_queue_runs_testing import decision_runs
from tests.py.test_edits_queue_search_postgres import _searched
from tests.py.test_musicbrainz_corrections_postgres import _credit, _decide, _medium, _store_release
from tests.py.test_musicbrainz_release_identity_postgres import NOW


def _states(service):
    return {(album["album_key"], row["field"], row["disc_number"], row["track_number"], row["proposed_value"]): row["state"]
            for part in service.edits_queue_sections()["sections"].values() for page in part["pages"].values()
            for album in page["albums"] for row in album["rows"]}


def _begun(monkeypatch, action, sections):
    setup_url, service = _searched(monkeypatch)
    monkeypatch.setattr(decision_runs_module, "RUN_ALBUMS", 1)
    # The app's service holds the repository with the background run.
    service._repository = runs = decision_runs(service._repository)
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


def _told(setup_url):
    with isolatedPostgres._connect(setup_url) as connection:
        return [(row["payload"]["action"], row["payload"]["album"], row["payload"]["message"], row["payload"].get("count"))
                for row in connection.execute(
                    "select payload from ops.log_history_events"
                    " where payload->>'source' = 'musicbrainz' order by revision").fetchall()]


def test_an_undo_of_the_whole_queue_is_one_log_history_entry_with_its_count_and_an_approval_is_none(monkeypatch):
    setup_url, service, runs, before, _started = _begun(monkeypatch, "undo", ["review", "applied"])
    more = True
    while more:
        assert _told(setup_url) == [], "nothing is told before the run's end"
        more, _decided, _undone_by = runs.decide_next(observed_at=NOW)

    assert len(before) > 1
    assert _told(setup_url) == [("MusicBrainz change undone", "", f"{len(before)} changes", len(before))]


def test_an_approval_of_the_whole_queue_is_no_log_history_entry(monkeypatch):
    setup_url, _service, runs, _before, _started = _begun(monkeypatch, "approve", ["review"])
    while runs.decide_next(observed_at=NOW)[0]:
        pass

    assert runs.latest()["completed_at"] is not None and _told(setup_url) == []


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


_DECIDED_FROM = {"approve": ("pending",), "unapprove": ("approved",), "undo": ("pending", "approved", "applied")}


def _with_some_decided(monkeypatch, action):
    """The queue with a part of its changes approved and, where automatic ones are undone too, a part of those undone."""
    setup_url, service, runs, _before, _started = _begun(monkeypatch, "undo", ["review", "applied"])
    runs.fail(observed_at=NOW)
    listed = service.edits_queue_sections()["sections"]
    of = lambda section: [(album["album_key"], row) for page in listed[section]["pages"].values() for album in page["albums"]
                          for row in album["rows"]]
    assert _decide_by_hand(service, "approve", "review", *of("review")[0])
    if action == "undo":
        assert _decide_by_hand(service, "undo", "applied", *next(
            entry for entry in of("applied") if entry[1]["state"] == "applied"))
    return setup_url, service, runs


def _decide_by_hand(service, action, section, album_key, row):
    return service.decide_rows(action=action, section=section, actor_account_id=None, rows=[{"album_key": album_key, **{
        field: row[field] for field in ("field", "disc_number", "track_number", "current_value", "proposed_value")}}])


@pytest.mark.parametrize("action,sections", [
    ("approve", ["review"]), ("unapprove", ["review"]), ("undo", ["review", "applied"])])
def test_a_run_counts_and_passes_only_the_changes_it_decides(monkeypatch, action, sections):
    setup_url, service, runs = _with_some_decided(monkeypatch, action)
    before = _states(service)
    to_decide = {key for key, state in before.items() if state in _DECIDED_FROM[action]}
    assert to_decide and set(before) - to_decide, "some are decided already"
    assert runs.states_ready()[0], "the run counts by the states"
    with isolatedPostgres._connect(setup_url) as connection:
        # An album's written change is not undone here: seven of them are in no run's total.
        connection.execute("insert into library.musicbrainz_correction_state_counts"
                           " (library_id, section, grouping, leaves_at, album_count, row_count)"
                           " select library_id, 'state_written', 'case', 'infinity', 7, 7"
                           " from library.local_albums where album_key = 'rel-cedar'")

    assert runs.start(action=action, sections=sections, actor_account_id=None,
                      observed_at=NOW)["total_changes"] == len(to_decide)
    more, done = True, 0
    while more:
        more, decided, _undone_by = runs.decide_next(observed_at=NOW)
        done += decided
        run = runs.latest()
        assert run["checked_changes"] == (done if run["completed_at"] is None else len(to_decide))
    assert done == len(to_decide), "the progress reached its end by what was decided"
    after = _states(service)
    assert {key for key, state in before.items() if after.get(key) != state} == to_decide


def test_with_nothing_left_to_decide_no_run_starts(monkeypatch):
    _url, service, runs, _before, _started = _begun(monkeypatch, "undo", ["review", "applied"])
    while runs.decide_next(observed_at=NOW)[0]:
        pass
    assert _states(service), "what was undone is still listed"
    last = runs.latest()

    for action, sections in (("undo", ["review", "applied"]), ("approve", ["review"]), ("unapprove", ["review"])):
        assert runs.start(action=action, sections=sections, actor_account_id=None, observed_at=NOW) is None, action
    assert runs.latest() == last


def test_a_change_decided_by_hand_while_the_run_goes_on_never_keeps_its_progress_from_the_end(monkeypatch):
    setup_url, service, runs, _before, _started = _begun(monkeypatch, "undo", ["review"])
    runs.fail(observed_at=NOW)
    _with_albums_alike(setup_url, service)
    total = runs.start(action="approve", sections=["review"], actor_account_id=None, observed_at=NOW)["total_changes"]
    assert runs.decide_next(observed_at=NOW)[0]
    waiting = [(album["album_key"], row) for page in service.edits_queue_sections()["sections"]["review"]["pages"].values()
               for album in page["albums"] for row in album["rows"] if row["state"] == "pending"]
    assert waiting, "the run has more to do"
    assert _decide_by_hand(service, "approve", "review", *waiting[-1])

    more, done = True, runs.latest()["checked_changes"]
    while more:
        more, decided, _undone_by = runs.decide_next(observed_at=NOW)
        done += decided
        assert runs.latest()["checked_changes"] <= total
    assert done < total, "one of them was not the run's"
    assert runs.latest()["checked_changes"] == total and runs.latest()["completed_at"] is not None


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


def test_a_run_over_a_kinds_rest_decides_what_follows_its_place_and_nothing_else(monkeypatch):
    setup_url, service, runs, _before, _started = _begun(monkeypatch, "undo", ["review"])
    runs.fail(observed_at=NOW)
    _with_albums_alike(setup_url, service)
    queue = service.edits_queue_sections()
    pages = {(section, kind): page["albums"] for section, part in queue["sections"].items()
             for kind, page in part["pages"].items()}
    before = _states(service)
    # The kind with the most albums, read up to its first.
    (section, kind), albums = max(pages.items(), key=lambda entry: len(entry[1]))
    assert len(albums) > 1
    rest = [(album["album_key"], row) for album in albums[1:] for row in album["rows"]]

    started = service.start_decision_run(action="undo", section=None, actor_account_id=None, seen=queue["seen"], rests=[
        {"section": section, "kind": kind, "after": (albums[0]["sort_title"], albums[0]["album_key"]),
         "before": sum(row["state"] in ("pending", "approved", "applied") for row in albums[0]["rows"]),
         "changes": len(rest)}])

    asked = [row for _key, row in rest if row["state"] in ("pending", "approved", "applied")]
    assert started["total"] == len(asked)
    while runs.decide_next(observed_at=NOW)[0]:
        pass
    after = _states(service)
    changed = {key for key, state in before.items() if after.get(key) != state}
    asked = {(key, row["field"], row["disc_number"], row["track_number"], row["proposed_value"]) for key, row in rest
             if row["state"] != "undone"}
    assert asked and asked <= changed
    # Beyond them only an album's title with its edition, which are one change.
    assert {key[0] for key in changed} == {key[0] for key in asked}, "no other album"
    assert all(key[1] in ("album", "edition") for key in changed - asked)
    assert runs.latest()["checked_changes"] == started["total"]


def _with_albums_alike(setup_url, service):
    """Three more albums, each with the same one change waiting: a guest its release credits on the second song."""
    with isolatedPostgres._connect(setup_url) as connection:
        for number, title in enumerate(("Birch Cove", "Copper Lane", "Dune Harbour"), start=1):
            key, release = f"rel-alike-{number}", f"00000000-0000-4000-8000-0000000000d{number}"
            connection.execute(
                "with album as (insert into library.local_albums (library_id, artist_id, album_key, title, release_year, metadata)"
                " select library_id, artist_id, %(key)s, %(title)s, release_year, metadata from library.local_albums"
                " where album_key = 'rel-cedar' returning id, library_id, artist_id)"
                " insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
                " track_number, duration_seconds, metadata) select library_id, id, artist_id, %(key)s || '-' || n,"
                " 'Song ' || n, 1, n, 200, '{}'::jsonb from album cross join generate_series(1, 2) n",
                {"key": key, "title": title})
            _store_release(connection, release, title, _credit("Amberline"),
                           [_medium(1, ("Song 1", "Amberline"), ("Song 2", "Amberline", "Guest Singer"))])
            _decide(connection, key, release=release)
    assert service._repository.refresh(observed_at=NOW) == 3


def _unread_rest(service):
    """The kind with the most albums waiting, read up to its first: its rest, its other albums, and the read's end."""
    queue = service.edits_queue_sections()
    kind, albums = max(((kind, page["albums"]) for kind, page in queue["sections"]["review"]["pages"].items()),
                       key=lambda entry: len(entry[1]))
    assert len(albums) > 2
    return {"section": "review", "kind": kind, "after": (albums[0]["sort_title"], albums[0]["album_key"]),
            "before": sum(row["state"] in ("pending", "approved") for row in albums[0]["rows"]),
            "changes": sum(len(album["rows"]) for album in albums[1:])}, albums[1:], queue["seen"]


def test_a_selections_rest_is_counted_whole_after_the_page_decided_a_part_of_the_read_rows(monkeypatch):
    setup_url, service, runs, _before, _started = _begun(monkeypatch, "undo", ["review"])
    runs.fail(observed_at=NOW)
    _with_albums_alike(setup_url, service)
    queue = service.edits_queue_sections()
    kind, albums = max(((kind, page["albums"]) for kind, page in queue["sections"]["review"]["pages"].items()),
                       key=lambda entry: len(entry[1]))
    # Two albums were read. The first is selected and approved by name, the second is not, the unread ones are.
    picked, kept, unread = albums[0], albums[1], albums[2:]
    assert unread and {row["state"] for album in albums for row in album["rows"]} == {"pending"}
    for row in picked["rows"]:
        assert _decide_by_hand(service, "approve", "review", picked["album_key"], row)
    waiting = sum(len(album["rows"]) for album in unread)

    started = service.start_decision_run(action="approve", section=None, actor_account_id=None, seen=queue["seen"], rests=[
        {"section": "review", "kind": kind, "after": (kept["sort_title"], kept["album_key"]),
         "before": len(kept["rows"]), "changes": waiting}])
    more, done = True, 0
    while more:
        more, decided, _undone_by = runs.decide_next(observed_at=NOW)
        done += decided

    assert started["total"] == done == waiting, "the ones approved by name take nothing from the rest's total"
    assert runs.latest()["checked_changes"] == waiting
    now = {(album["album_key"], row["state"]) for album in service.edits_queue_sections()["sections"]["review"]["pages"][
        kind]["albums"] for row in album["rows"]}
    assert now == {(kept["album_key"], "pending"), *((album["album_key"], "approved") for album in (picked, *unread))}


def test_a_change_that_came_after_the_page_was_read_is_not_decided_with_the_selection(monkeypatch):
    setup_url, service, runs, _before, _started = _begun(monkeypatch, "undo", ["review"])
    runs.fail(observed_at=NOW)
    _with_albums_alike(setup_url, service)
    rest, unread, seen = _unread_rest(service)
    late = unread[0]["album_key"]
    # Between the click and Approve the album is compared again: its changes are stored anew.
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_album_musicbrainz_corrections set signature = 'recompute'"
                           " where album_key = %s", (late,))
        ids = [row["id"] for row in connection.execute(
            "select id from library.local_albums where album_key = %s", (late,)).fetchall()]
    before = _states(service)
    assert service._repository.refresh(album_ids=ids, observed_at=NOW) == 1
    page = service.edits_queue_page(section="review", kind=rest["kind"], after=rest["after"], limit=50, seen=seen)
    assert {album["album_key"]: {row["late"] for row in album["rows"]} for album in page["albums"]} == {
        album["album_key"]: {album["album_key"] == late} for album in unread}

    assert service.start_decision_run(action="approve", section=None, actor_account_id=None, seen=seen, rests=[rest])
    while runs.decide_next(observed_at=NOW)[0]:
        pass

    after = _states(service)
    assert {state for key, state in after.items() if key[0] == late} == \
        {state for key, state in before.items() if key[0] == late}
    approved = {key[0] for key, state in after.items() if state == "approved" and before[key] != "approved"}
    assert approved == {album["album_key"] for album in unread[1:]}


def test_what_another_tab_decided_after_the_page_was_read_stays_and_the_run_counts_what_is_left(monkeypatch):
    setup_url, service, runs, _before, _started = _begun(monkeypatch, "undo", ["review"])
    runs.fail(observed_at=NOW)
    _with_albums_alike(setup_url, service)
    rest, unread, (row_id, _read_at) = _unread_rest(service)
    picked = lambda album: [{"album_key": album["album_key"], **{field: row[field] for field in (
        "field", "disc_number", "track_number", "current_value", "proposed_value")}} for row in album["rows"]]
    seen = (row_id, NOW - timedelta(minutes=1))
    undone, approved = unread[0], unread[1]
    assert service.decide_rows(action="undo", section="review", rows=picked(undone), actor_account_id=None)
    assert service.decide_rows(action="approve", section="review", rows=picked(approved), actor_account_id=None)
    before = _states(service)

    started = service.start_decision_run(action="undo", section=None, actor_account_id=None, seen=seen, rests=[rest])
    while runs.decide_next(observed_at=NOW)[0]:
        pass

    assert started["total"] == rest["changes"] - len(undone["rows"]), "what left the queue is not counted"
    after = _states(service)
    for album in (undone, approved):
        assert {key: state for key, state in after.items() if key[0] == album["album_key"]} == \
            {key: state for key, state in before.items() if key[0] == album["album_key"]}


def test_a_run_that_cannot_go_on_ends_where_it_stands_and_another_can_start(monkeypatch):
    _url, service, runs, _before, _started = _begun(monkeypatch, "undo", ["review", "applied"])
    runs.decide_next(observed_at=NOW)
    partly = _states(service)

    runs.fail(observed_at=NOW)

    assert runs.latest()["failed"] is True and service.edits_queue_sections()["deciding"] is None
    assert _states(service) == partly and set(partly.values()) - {"undone"}
    undone = sum(state == "undone" for state in partly.values())
    assert _told(_url) == [("MusicBrainz change undone", "", f"{undone} change{'' if undone == 1 else 's'}", undone)], \
        "a stopped Undo tells what it undid"
    assert runs.start(action="undo", sections=["review", "applied"], actor_account_id=None, observed_at=NOW)
