"""The stored side of the Edits Queue's Loose Tracks rows on real isolated PostgreSQL: a title is listed in its
section, decided by its track and its change, owed to the writer, and marked written or put back. Names invented."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)


def _edits(fixture, **config):
    from music_app.services.musicbrainz_loose_track_edits_postgres import LooseTrackEdits

    return LooseTrackEdits({**fixture.config, **config}, connect=isolatedPostgres._connect)


def _seed(fixture, *states):
    """One stored title per state ("certain" or "review"), each on a track of its own; the track ids in order."""
    fixture.seed(*(fixture.entry(f"Copper Tide/Strays/{number:02d}.flac") for number in range(1, len(states) + 1)))
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        tracks = connection.execute("select id, library_id from library.local_tracks order by id").fetchall()
        for track, state in zip(tracks, states, strict=True):
            connection.execute(
                "insert into library.local_track_musicbrainz_matches (library_id, track_id, state, reason,"
                " compared_title, compared_artist, compared_album, compared_seconds, matcher_version, observed_at)"
                " values (%s, %s, %s, 'matched', %s, 'Copper Tide', '', 200, 1, %s)",
                (track["library_id"], track["id"], state, f"Harbuor Glass {track['id']}", NOW))
            _add(connection, track, "title", state, f"Harbuor Glass {track['id']}", f"Harbour Glass {track['id']}")
        connection.commit()
    return [int(track["id"]) for track in tracks]


def _add(connection, track, field, state, current, proposed):
    connection.execute(
        "insert into library.local_track_musicbrainz_corrections (library_id, track_id, field, state, current_value,"
        " proposed_value, sort_title) values (%s, %s, %s, %s, %s, %s, %s)",
        (track["library_id"], track["id"], field, state, current, proposed,
         f"copper tide harbuor glass {track['id']}"))


def _also(fixture, track_id, field, state, current, proposed):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        track = connection.execute("select id, library_id from library.local_tracks where id = %s", (track_id,)).fetchone()
        _add(connection, track, field, state, current, proposed)
        connection.commit()


def _shown(rows):
    return [(row["track_id"], [(change["field"], change["state"]) for change in row["changes"]]) for row in rows]


def _picked(track_id):
    return {"track_id": track_id, "field": "title", "current_value": f"Harbuor Glass {track_id}",
            "proposed_value": f"Harbour Glass {track_id}"}


def _write_tags(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(
            "insert into library.library_root_settings (library_id, settings_payload)"
            " select id, '{\"metadata_corrections\": \"write_tags\"}'::jsonb from library.libraries"
            " on conflict (library_id) do update set settings_payload = excluded.settings_payload")
        connection.commit()


def test_live_a_certain_title_is_applied_and_one_for_review_waits(watcher_repair_inventory):
    certain, review = _seed(watcher_repair_inventory, "certain", "review")
    edits = _edits(watcher_repair_inventory)

    assert edits.counts(now=NOW) == ({"applied": (1, 1), "review": (1, 1)}, 0)
    applied, more = edits.page(section="applied", after=None, limit=5, now=NOW)
    waiting, _more = edits.page(section="review", after=None, limit=5, now=NOW)
    assert _shown(applied) == [(certain, [("title", "applied")])] and applied[0]["changes"][0]["certain"] is True
    assert _shown(waiting) == [(review, [("title", "pending")])] and waiting[0]["changes"][0]["certain"] is False
    assert more is False and applied[0]["changes"][0]["proposed_value"] == f"Harbour Glass {certain}"


def test_live_each_tag_of_a_track_is_listed_decided_and_written_by_itself(watcher_repair_inventory):
    first, second = _seed(watcher_repair_inventory, "certain", "certain")
    _also(watcher_repair_inventory, first, "year", "certain", "2001", "1998")
    _also(watcher_repair_inventory, first, "artist", "review", "Coper Tide", "Copper Tide")
    edits = _edits(watcher_repair_inventory)
    decide = dict(from_states=("pending",), actor_account_id=None, now=NOW)

    assert edits.counts(now=NOW)[0] == {"applied": (2, 3), "review": (1, 1), "both": (1, 0)}, "the first stands in both"
    page, more = edits.page(section="applied", after=None, limit=1, now=NOW)
    assert (page[0]["track_id"], {change["field"] for change in page[0]["changes"]}, more) == (
        first, {"title", "year"}, True), "a page ends between tracks, never inside one"

    assert edits.decide(decision="approved", picked=[
        {"track_id": first, "field": "artist", "current_value": "Coper Tide", "proposed_value": "Copper Tide"}],
        **decide) == 1
    (due,) = edits.due(limit=10)
    assert [change["field"] for change in due["changes"]] == ["artist"], "only what was approved"

    _write_tags(watcher_repair_inventory)
    owed = {row["track_id"]: {change["field"] for change in row["changes"]} for row in edits.due(limit=10)}
    assert owed == {first: {"title", "year", "artist"}, second: {"title"}}
    (picked,) = edits.due(limit=10, picked=[{"track_id": first, "field": "year"}])
    assert [change["field"] for change in picked["changes"]] == ["year"]
    edits.written(picked, now=NOW)
    owed = {row["track_id"]: {change["field"] for change in row["changes"]} for row in edits.due(limit=10)}
    assert owed == {first: {"title", "artist"}, second: {"title"}}


def test_live_a_page_ends_at_its_limit_and_the_next_starts_after_its_last_track(watcher_repair_inventory):
    first, second, third = _seed(watcher_repair_inventory, "certain", "certain", "certain")
    edits = _edits(watcher_repair_inventory)

    page, more = edits.page(section="applied", after=None, limit=2, now=NOW)
    rest, rest_more = edits.page(section="applied", after=(page[-1]["sort_title"], page[-1]["track_id"]), limit=2,
                                 now=NOW)

    assert ([row["track_id"] for row in page], more) == ([first, second], True)
    assert ([row["track_id"] for row in rest], rest_more) == ([third], False)


def test_live_an_approved_title_is_owed_written_and_then_put_back_after_its_undo(watcher_repair_inventory):
    (track,) = _seed(watcher_repair_inventory, "review")
    edits = _edits(watcher_repair_inventory)
    decide = dict(actor_account_id=None, now=NOW)

    assert edits.due(limit=10) == []
    assert edits.decide(decision="approved", from_states=("pending",), picked=[_picked(track)],
                        **decide) == 1
    assert edits.counts(now=NOW) == ({"review": (1, 1)}, 1)
    (due,) = edits.due(limit=10)
    assert (due["track_id"], due["changes"][0]["put_back"], due["path"].endswith("01.flac")) == (track, False, True)

    edits.written(due, now=NOW)

    assert edits.due(limit=10) == [] and edits.counts(now=NOW) == ({"applied": (1, 1)}, 0)
    assert _shown(edits.page(section="applied", after=None, limit=5, now=NOW)[0]) == [(track, [("title", "applied")])]

    assert edits.decide(decision="undone", from_states=("applied",), picked=[_picked(track)],
                        **decide) == 1
    (owed,) = edits.due(limit=10, put_backs_only=True)
    assert owed["changes"][0]["put_back"] is True
    edits.written(owed, now=NOW)

    assert edits.due(limit=10) == []
    assert _shown(edits.page(section="applied", after=None, limit=5, now=NOW)[0]) == [(track, [("title", "undone")])]


def test_live_a_row_is_decided_only_by_the_change_it_showed(watcher_repair_inventory):
    (track,) = _seed(watcher_repair_inventory, "review")
    edits = _edits(watcher_repair_inventory)
    stale = {**_picked(track), "proposed_value": "Another Title"}

    assert edits.decide(decision="approved", from_states=("pending",), picked=[stale],
                        actor_account_id=None, now=NOW) == 0
    assert edits.due(limit=10) == []


def test_live_a_certain_title_is_written_only_where_the_library_writes_automatic_changes(watcher_repair_inventory):
    from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository

    (track,) = _seed(watcher_repair_inventory, "certain")
    edits = _edits(watcher_repair_inventory)
    queue = MusicBrainzCorrectionsPostgresRepository(watcher_repair_inventory.config, connect=isolatedPostgres._connect)

    assert edits.due(limit=10) == [] and edits.counts(now=NOW)[1] == queue.rows_to_write() == 0

    _write_tags(watcher_repair_inventory)

    assert [row["track_id"] for row in edits.due(limit=10)] == [track]
    assert edits.counts(now=NOW)[1] == queue.rows_to_write() == 1, "the hourly run starts for a loose track alone"
    browse_only = _edits(watcher_repair_inventory, SHARED_LIBRARY_BROWSE_ONLY=True)
    assert browse_only.due(limit=10) == []


def test_live_an_undone_title_that_was_never_written_owes_the_file_nothing(watcher_repair_inventory):
    (track,) = _seed(watcher_repair_inventory, "certain")
    edits = _edits(watcher_repair_inventory)

    assert edits.decide(decision="undone", from_states=("applied",), picked=[_picked(track)],
                        actor_account_id=None, now=NOW) == 1

    assert edits.due(limit=10, put_backs_only=True) == []
    assert _shown(edits.page(section="applied", after=None, limit=5, now=NOW)[0]) == [(track, [("title", "undone")])]


def _redo(edits, *tracks):
    return edits.decide(decision="redo", from_states=("undone",), picked=[_picked(track) for track in tracks],
                        actor_account_id=None, now=NOW)


def test_live_redo_applies_a_certain_title_again_and_approves_one_that_needed_it(watcher_repair_inventory):
    certain, review = _seed(watcher_repair_inventory, "certain", "review")
    edits = _edits(watcher_repair_inventory)
    edits.decide(decision="undone", from_states=("applied", "pending"), picked=[_picked(certain), _picked(review)],
                 actor_account_id=None, now=NOW)

    assert _redo(edits, certain, review) == 2

    assert _shown(edits.page(section="applied", after=None, limit=5, now=NOW)[0]) == [(certain, [("title", "applied")])]
    assert _shown(edits.page(section="review", after=None, limit=5, now=NOW)[0]) == [(review, [("title", "approved")])]
    assert [row["track_id"] for row in edits.due(limit=10)] == [review], "the certain one is still display only"
    later = NOW + timedelta(days=400)
    assert edits.counts(now=later)[0] == {"review": (1, 1)}, "an approved one waits for its write, whatever its undo said"


def test_live_an_undo_and_a_redo_of_a_loose_tracks_change_are_each_told_in_log_history(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    track, other = _seed(fixture, "certain", "review")
    _also(fixture, other, "artist", "review", "Copper Tyde", "Copper Tide")
    edits = _edits(fixture)

    def told():
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            return [(row["payload"]["action"], row["payload"].get("artist"), row["payload"]["message"],
                     "undo_ref" in row["payload"])
                    for row in connection.execute(
                        "select payload from ops.log_history_events"
                        " where payload->>'source' = 'musicbrainz' order by revision").fetchall()]

    assert edits.decide(decision="approved", from_states=("pending",), picked=[_picked(other)],
                        actor_account_id=None, now=NOW) == 1
    assert told() == [], "an approval is no entry"

    assert edits.decide(decision="undone", from_states=("applied",), picked=[_picked(track)],
                        actor_account_id=None, now=NOW) == 1
    back = f"Title: Harbour Glass {track} → Harbuor Glass {track}"
    assert told() == [("MusicBrainz change undone", "Copper Tide", back, False)], "from the new value back to the old"
    assert _redo(edits, track) == 1
    change = f"Title: Harbuor Glass {track} → Harbour Glass {track}"
    assert told()[1:] == [("MusicBrainz change redone", "Copper Tide", change, False)]

    # A change that is not the title names its song first.
    artist = {"track_id": other, "field": "artist", "current_value": "Copper Tyde", "proposed_value": "Copper Tide"}
    assert edits.decide(decision="undone", from_states=("pending",), picked=[artist], actor_account_id=None, now=NOW) == 1
    assert told()[2:] == [("MusicBrainz change undone", "Copper Tide",
                           f"Harbuor Glass {other} · Artist: Copper Tide → Copper Tyde", False)]

    # A press that decides nothing tells nothing.
    assert _redo(edits, track) == 0
    assert len(told()) == 3


def test_live_a_redone_title_is_written_again_once_its_old_value_was_put_back(watcher_repair_inventory):
    put_back, asked_early = _seed(watcher_repair_inventory, "review", "review")
    edits = _edits(watcher_repair_inventory)
    both = [_picked(put_back), _picked(asked_early)]
    edits.decide(decision="approved", from_states=("pending",), picked=both, actor_account_id=None, now=NOW)
    for due in edits.due(limit=10):
        edits.written(due, now=NOW)
    edits.decide(decision="undone", from_states=("applied",), picked=both, actor_account_id=None, now=NOW)
    first, second = edits.due(limit=10, put_backs_only=True)
    edits.written(first, now=NOW)

    # The second is redone while the writer is putting its old value back.
    assert _redo(edits, put_back, asked_early) == 2
    assert edits.due(limit=10, put_backs_only=True) == [], "no old value is owed any more"
    assert [row["track_id"] for row in edits.due(limit=10)] == [put_back], "the other file still has the new title"
    edits.written(second, now=NOW)

    assert [row["track_id"] for row in edits.due(limit=10)] == [put_back, asked_early]


def test_live_applied_titles_leave_the_queue_when_cleared_and_after_their_days(watcher_repair_inventory):
    certain, review = _seed(watcher_repair_inventory, "certain", "review")
    edits = _edits(watcher_repair_inventory)

    assert edits.clear_applied(now=NOW) == 1

    assert edits.counts(now=NOW + timedelta(seconds=1)) == ({"review": (1, 1)}, 0)
    assert edits.counts(now=NOW + timedelta(days=400))[0] == {"review": (1, 1)}


def test_live_the_time_of_a_loose_tracks_decisions_is_printed(watcher_repair_inventory, capsys):
    """What one decision and one write's record take, for a comparison between commits; it asserts their effect only."""
    import time

    tracks = _seed(watcher_repair_inventory, *["review"] * 40)
    edits = _edits(watcher_repair_inventory)
    taken = []
    for track in tracks:
        started = time.perf_counter()
        assert edits.decide(decision="approved", from_states=("pending",), picked=[_picked(track)],
                            actor_account_id=None, now=NOW) == 1
        taken.append(time.perf_counter() - started)
    taken.sort()
    with capsys.disabled():
        print(f"\n[loose-decision] median {taken[len(taken) // 2] * 1000:.2f} ms, slowest {taken[-1] * 1000:.2f} ms"
              f" over {len(taken)} decisions", flush=True)
    assert edits.counts(now=NOW)[0] == {"review": (40, 40)}


def _totals(fixture):
    """The loose changes' stored totals by section (0961), as the filter's menu reads them."""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return {row["section"]: int(row["rows"]) for row in connection.execute(
            "select section, sum(row_count) as rows from library.musicbrainz_correction_state_counts"
            " where grouping = 'loose_track' group by section having sum(row_count) <> 0").fetchall()}


def _filtered(edits, states, left=(), section="review"):
    from music_app.services.edits_queue_states import queue_filter

    rows, _more = edits.page(section=section, after=None, limit=50, now=NOW + timedelta(seconds=1),
                             queue_filter=queue_filter(states, left, ()))
    return _shown(rows)


def test_live_the_stored_totals_follow_every_change_and_a_filtered_page_lists_what_they_count(watcher_repair_inventory):
    certain, kept, review, waiting = _seed(watcher_repair_inventory, "certain", "certain", "review", "review")
    edits = _edits(watcher_repair_inventory)
    assert _totals(watcher_repair_inventory) == {"state_applied": 2, "state_pending": 2}

    decide = dict(actor_account_id=None, now=NOW)
    assert edits.decide(decision="approved", from_states=("pending",), picked=[_picked(review)], **decide) == 1
    assert edits.decide(decision="undone", from_states=("applied",), picked=[_picked(certain)], **decide) == 1
    assert _totals(watcher_repair_inventory) == {
        "state_applied": 1, "state_approved": 1, "state_pending": 1, "state_undone": 1}
    assert _filtered(edits, ["state_approved"]) == [(review, [("title", "approved")])]
    assert _filtered(edits, ["state_pending"]) == [(waiting, [("title", "pending")])]
    assert sorted(_filtered(edits, ["state_applied", "state_undone"], section="applied")) == sorted([
        (certain, [("title", "undone")]), (kept, [("title", "applied")])])

    # Cleared, the applied ones leave the queue; the refresh then marks them, and the one still to be written stays
    # counted and listed for a filter that lists those.
    assert edits.clear_applied(now=NOW) == 2
    from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository

    with isolatedPostgres._connect(watcher_repair_inventory.setup_url) as connection:
        MusicBrainzCorrectionsPostgresRepository._mark_left_loose(connection)
        connection.commit()
    assert _totals(watcher_repair_inventory) == {"state_approved": 1, "state_pending": 1, "state_left_applied": 1}
    assert _filtered(edits, ["state_applied", "state_undone"], section="applied") == []
    assert _filtered(edits, ["state_applied"], ["state_applied"], section="applied") == [(kept, [("title", "applied")])]

    with isolatedPostgres._connect(watcher_repair_inventory.setup_url) as connection:
        connection.execute("delete from library.local_track_musicbrainz_corrections")
        connection.commit()
    assert _totals(watcher_repair_inventory) == {}


def test_live_a_run_over_the_loose_tracks_rest_leaves_those_already_read(watcher_repair_inventory):
    from music_app.services.musicbrainz_correction_decision_runs import MusicBrainzCorrectionDecisionRuns

    _seed(watcher_repair_inventory, "review", "review", "review")
    edits = _edits(watcher_repair_inventory)
    listed = edits.page(section="review", after=None, limit=9, now=NOW)[0]
    assert len(listed) == 3
    runs = MusicBrainzCorrectionDecisionRuns(watcher_repair_inventory.config, connect=isolatedPostgres._connect)

    # The page read its first track; the selection covers what follows.
    rest = {"section": "review", "kind": "loose_track", "after_title": listed[0]["sort_title"], "after_key": "",
            "after_track": listed[0]["track_id"], "before": 1, "changes": 2}
    # Read before the tracks were asked: nothing of them was seen, so nothing is decided.
    runs.start(action="approve", sections=["review"], actor_account_id=None, observed_at=NOW,
               seen=(0, NOW - timedelta(days=900)), rests=[rest])
    while runs.decide_next(observed_at=NOW)[0]:
        pass
    assert {state for _track, changes in _shown(edits.page(section="review", after=None, limit=9, now=NOW)[0])
            for _field, state in changes} == {"pending"}

    started = runs.start(action="approve", sections=["review"], actor_account_id=None, observed_at=NOW, seen=(0, NOW),
                         rests=[rest])
    while runs.decide_next(observed_at=NOW)[0]:
        pass

    assert started["total_changes"] == 2
    assert [changes for _track, changes in _shown(edits.page(section="review", after=None, limit=9, now=NOW)[0])] == [
        [("title", "pending")], [("title", "approved")], [("title", "approved")]]


def test_live_undo_all_counts_and_undoes_the_loose_tracks_written_changes_too(watcher_repair_inventory):
    from music_app.services.musicbrainz_correction_decision_runs import MusicBrainzCorrectionDecisionRuns

    written, _applied, undone = _seed(watcher_repair_inventory, "certain", "certain", "certain")
    edits = _edits(watcher_repair_inventory)
    assert edits.decide(decision="undone", from_states=("applied",), picked=[_picked(undone)], actor_account_id=None, now=NOW) == 1
    with isolatedPostgres._connect(watcher_repair_inventory.setup_url) as connection:
        connection.execute("update library.local_track_musicbrainz_corrections set written_at = %s where track_id = %s",
                           (NOW, written))
        connection.commit()
    assert _totals(watcher_repair_inventory) == {"state_applied": 1, "state_written": 1, "state_undone": 1}
    runs = MusicBrainzCorrectionDecisionRuns(watcher_repair_inventory.config, connect=isolatedPostgres._connect)

    started = runs.start(action="undo", sections=["review", "applied"], actor_account_id=None, observed_at=NOW)
    more, done = True, 0
    while more:
        more, decided, _undone_by = runs.decide_next(observed_at=NOW)
        done += decided

    assert started["total_changes"] == done == 2, "the written and the applied one, not the undone one"
    assert _totals(watcher_repair_inventory) == {"state_undone": 3}
    assert runs.start(action="undo", sections=["review", "applied"], actor_account_id=None, observed_at=NOW) is None


def test_live_approve_all_and_undo_all_decide_the_loose_tracks_by_track_as_the_headings_count_them(
        watcher_repair_inventory, monkeypatch):
    from music_app.services import musicbrainz_correction_decision_runs as decision_runs

    certain, first, second, asked_again = _seed(watcher_repair_inventory, "certain", "review", "review", "review")
    _also(watcher_repair_inventory, first, "year", "review", "2001", "1998")
    monkeypatch.setattr(decision_runs, "RUN_LOOSE_TRACKS", 1)
    edits = _edits(watcher_repair_inventory)
    runs = lambda: decision_runs.MusicBrainzCorrectionDecisionRuns(watcher_repair_inventory.config,
                                                                    connect=isolatedPostgres._connect)

    def decide(action, sections):
        started = runs().start(action=action, sections=sections, actor_account_id=None, observed_at=NOW)
        checked, more = [], True
        while more:
            more, _decided, _undone_by = runs().decide_next(observed_at=NOW)  # a worker of its own each time, as after a restart
            checked.append(runs().latest()["checked_changes"])
        return started["total_changes"], checked

    with isolatedPostgres._connect(watcher_repair_inventory.setup_url) as connection:
        connection.execute("update library.local_track_musicbrainz_matches set observed_at = %s where track_id = %s",
                           (NOW + timedelta(minutes=1), asked_again))
        connection.commit()
    total, checked = decide("approve", ["review"])

    assert total == edits.counts(now=NOW)[0]["review"][1] == 4
    assert checked == sorted(checked) and checked[1:4] == [2, 3, 3] and checked[-1] == 4
    assert _shown(edits.page(section="review", after=None, limit=9, now=NOW)[0]) == [
        (first, [("title", "approved"), ("year", "approved")]), (second, [("title", "approved")]),
        (asked_again, [("title", "pending")])], "one compared after the request was not on the page"

    assert decide("approve", ["review"])[0] == 1, "the approved ones are not counted again"
    with isolatedPostgres._connect(watcher_repair_inventory.setup_url) as connection:
        connection.execute("update library.local_track_musicbrainz_corrections set written_at = %s where track_id = %s",
                           (NOW, second))
        connection.commit()
    total, checked = decide("undo", ["review", "applied"])
    assert total == 5 and checked[-2:] == [4, 5], "a written one is undone, and counted, as an applied one"
    assert {state for _track, changes in _shown(edits.page(section="applied", after=None, limit=9, now=NOW)[0])
            for _field, state in changes} == {"undone"}
    assert certain in [row["track_id"] for row in edits.page(section="applied", after=None, limit=9, now=NOW)[0]]
