"""The Edits Queue's Loose Tracks rows: a loose track's certain title correction, listed, decided and written by
the track, never by an album."""
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone

import pytest
from psycopg import OperationalError, Rollback, errors
from psycopg.errors import PipelineAborted

from music_app.services import musicbrainz_loose_track_edits as edits
from music_app.services.loose_track_states import write_many
from music_app.services.musicbrainz_corrections import MusicBrainzCorrectionService
from music_app.services.musicbrainz_loose_track_edits_postgres import LooseTrackEdits

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)


def _change(field="title", current="Harbuor Glass", proposed="Harbour Glass", **changes):
    return {"field": field, "current_value": current, "proposed_value": proposed, "certain": True, "state": "applied",
            "put_back": False, **changes}


def _stored(track_id=7, state="applied", *more, **changes):
    return {"library_id": 1, "track_id": track_id, "compared_title": "Harbuor Glass", "compared_artist": "Copper Tide",
            "compared_album": "", "sort_title": "copper tide harbuor glass",
            "changes": [_change(state=state, certain=state != "pending"), *more], **changes}


def test_a_loose_track_is_one_queue_item_named_by_its_track():
    item = edits.queue_item({**_stored(), "asked_at": "2026-12-27T10:00:00+00:00"})

    assert item["album_key"] == "loose-track:7"
    assert (item["artist_name"], item["album_title"]) == ("Copper Tide", "")
    assert item["rows"] == [{
        "field": "title", "disc_number": 0, "track_number": 0, "current_value": "Harbuor Glass",
        "proposed_value": "Harbour Glass", "kind": "loose_track", "mode": "auto", "state": "applied",
        "source": "musicbrainz", "track_title": "Harbuor Glass", "local_track_id": 7,
        # When its change was found: a Shift-click covers none found after the list was read.
        "asked_at": "2026-12-27T10:00:00+00:00"}]


def test_each_corrected_tag_is_a_row_of_its_own_in_one_order():
    item = edits.queue_item(_stored(7, "applied", _change("year", "2001", "1998"), _change("album", "", "Salt Roads"),
                                    _change("artist", "Coper Tide", "Copper Tide", state="pending", certain=False)))

    assert [(row["field"], row["proposed_value"], row["mode"]) for row in item["rows"]] == [
        ("title", "Harbour Glass", "auto"), ("album", "Salt Roads", "auto"), ("artist", "Copper Tide", "review"),
        ("year", "1998", "auto")]


def test_a_written_loose_track_is_named_by_its_new_tags_and_no_other_is():
    """The app shows a loose track by its tags; the match keeps the ones it was asked with."""
    def named(**changes):
        item = edits.queue_item(_stored(7, "applied", _change("artist", "Copper Tide", "The Copper Tide", **changes)))
        return item["artist_name"], {row["track_title"] for row in item["rows"]}

    assert named(written=False) == ("Copper Tide", {"Harbuor Glass"})
    assert named(written=True) == ("The Copper Tide", {"Harbuor Glass"})
    # Put back or changed since: the tag is no longer the one the change began with.
    assert named(written=True, current_value="Coper Tide") == ("Copper Tide", {"Harbuor Glass"})


def test_a_title_that_waits_for_a_person_is_a_review_row():
    row = edits.queue_item(_stored(state="pending"))["rows"][0]

    assert (row["mode"], row["state"]) == ("review", "pending")


@pytest.mark.parametrize("key, track_id", [("loose-track:7", 7), ("loose-track:0", None), ("loose-track:x", None),
                                           ("Copper Tide::Salt Roads", None), ("", None), (None, None)])
def test_only_a_loose_key_names_a_track(key, track_id):
    assert edits.track_id_of(key) == track_id


def test_picked_rows_part_into_album_rows_and_loose_tracks():
    album_row = {"album_key": "Copper Tide::Salt Roads", "field": "title", "current_value": "a", "proposed_value": "b"}
    loose_row = {"album_key": "loose-track:7", "field": "title", "current_value": "Harbuor Glass",
                 "proposed_value": "Harbour Glass"}

    albums, loose = edits.part_picked([album_row, loose_row])

    assert albums == [album_row]
    assert loose == [{"track_id": 7, "field": "title", "current_value": "Harbuor Glass", "proposed_value": "Harbour Glass"}]


def _due(*changes, compared_album=""):
    return {"path": "made-up/loose/Harbuor Glass.mp3", "compared_title": "Harbuor Glass",
            "compared_artist": "Copper Tide", "compared_album": compared_album, "changes": list(changes)}


def test_one_save_writes_every_new_tag_and_puts_an_undone_one_back():
    due = _due(_change(), _change("album", "", "Salt Roads"), _change("year", "2001", "1998", put_back=True))

    assert edits.tag_updates(due) == {"made-up/loose/Harbuor Glass.mp3": {
        "title": "Harbour Glass", "album": "Salt Roads", "year": "2001"}}


def test_only_an_album_that_is_written_or_put_back_changes_what_keeps_the_file_loose():
    written, undone = _change("album", "", "Salt Roads"), _change("album", "", "Salt Roads", put_back=True)

    assert edits.album_written(_due(_change(), written), put_back=False) == "Salt Roads"
    assert edits.album_written(_due(undone), put_back=False) is None
    assert edits.album_written(_due(undone), put_back=True) == "Salt Roads"
    assert edits.album_written(_due(_change()), put_back=False) is None


def test_the_log_history_names_the_track_its_file_and_each_tags_values_but_no_folder():
    [written] = edits.history_entries(_due(_change("year", "2001", "1998"), _change()))
    [put_back] = edits.history_entries(_due(_change(put_back=True)))

    assert (written["event_type"], put_back["event_type"]) == ("musicbrainz_correction", "musicbrainz_correction_undo")
    assert written["message"] == "Title: Harbuor Glass → Harbour Glass; Year: 2001 → 1998"
    assert put_back["message"] == "Title: Harbour Glass → Harbuor Glass"
    assert written["file_names"] == ["Harbuor Glass.mp3"] and written["artist"] == "Copper Tide"
    assert "made-up/loose" not in str(written)


def test_a_save_that_writes_and_puts_back_is_logged_as_both():
    entries = edits.history_entries(_due(_change(), _change("year", "2001", "1998", put_back=True)))

    assert [entry["event_type"] for entry in entries] == ["musicbrainz_correction", "musicbrainz_correction_undo"]


class _Albums:
    """The album side of the queue, empty: every call is recorded."""

    def __init__(self):
        self.decided = []

    def kinds(self, *, sections):
        return {section: [{"kind": "case", "albums": 2, "rows": 3}] if section == "applied" else [] for section in sections}, 4

    def kind_pages(self, *, section, kinds, after, limit, rows, **_through):
        return {kind: {"albums": [], "more": False} for kind in kinds}

    def settings(self):
        return {"auto_submit_bulks": False, "changed_at": None}

    def decide(self, **call):
        self.decided.append(call)
        return len(call["rows"] or ())


class _Loose:
    def __init__(self, stored=()):
        self.stored, self.calls, self.counted = list(stored), [], 0

    def counts(self, *, now):
        self.counted += 1
        counted = {}
        for row in self.stored:
            for change in row["changes"]:
                tracks, rows = counted.get(section := "review" if change["state"] == "pending" else "applied", (set(), 0))
                counted[section] = (tracks | {row["track_id"]}, rows + 1)
        return {section: (len(tracks), rows) for section, (tracks, rows) in counted.items()}, 1

    def page(self, *, section, after, limit, now):
        self.calls.append(("page", section, after, limit))
        rows = [row for row in self.stored if (row["changes"][0]["state"] == "pending") == (section == "review")]
        return rows[:limit], len(rows) > limit

    def decide(self, **call):
        self.calls.append(("decide", call))
        return len(call["picked"])


def _service(loose, albums=None):
    return MusicBrainzCorrectionService(albums or _Albums(), now=lambda: NOW, loose_tracks=loose)


def test_the_queue_lists_loose_tracks_as_a_kind_of_their_own_after_the_album_kinds():
    queue = _service(_Loose([_stored(), _stored(8, state="pending")])).edits_queue(section="applied")

    assert queue["kinds"] == [{"kind": "case", "albums": 2, "rows": 3}, {"kind": "loose_track", "albums": 1, "rows": 1}]
    assert [album["album_key"] for album in queue["pages"]["loose_track"]["albums"]] == ["loose-track:7"]
    assert queue["pages"]["loose_track"]["albums"][0]["rows"][0]["label"] == "Title"
    assert queue["write_count"] == 5


def test_a_track_with_several_changes_is_counted_once_with_all_its_rows():
    queue = _service(_Loose([_stored(7, "applied", _change("year", "2001", "1998"))])).edits_queue(section="applied")

    assert {"kind": "loose_track", "albums": 1, "rows": 2} in queue["kinds"]
    assert [row["label"] for row in queue["pages"]["loose_track"]["albums"][0]["rows"]] == ["Title", "Year"]


def test_a_section_without_loose_tracks_lists_no_such_kind_and_reads_no_page():
    loose = _Loose([_stored()])

    queue = _service(loose).edits_queue(section="review")

    assert queue["kinds"] == [] and queue["pages"] == {}
    assert loose.calls == []


def test_the_open_queue_counts_the_loose_tracks_once_for_both_sections():
    loose = _Loose([_stored(7, "pending"), _stored(8), _stored(9)])

    queue = _service(loose).edits_queue_sections()

    assert queue["sections"]["review"]["kinds"] == [{"kind": "loose_track", "albums": 1, "rows": 1}]
    assert {"kind": "loose_track", "albums": 2, "rows": 2} in queue["sections"]["applied"]["kinds"]
    assert queue["write_count"] == 5, "the albums' four and the loose tracks' one, not one a section"
    assert loose.counted == 1


def test_a_collapsed_loose_kind_is_counted_but_its_page_is_not_read():
    loose = _Loose([_stored()])

    queue = _service(loose).edits_queue(section="applied", collapsed=frozenset({"loose_track"}))

    assert {"kind": "loose_track", "albums": 1, "rows": 1} in queue["kinds"]
    assert "loose_track" not in queue["pages"] and loose.calls == []


def test_the_next_page_of_loose_tracks_starts_after_the_last_track_shown():
    loose = _Loose([_stored(track_id) for track_id in (7, 8, 9)])

    page = _service(loose).edits_queue_page(section="applied", kind="loose_track",
                                             after=("copper tide harbuor glass", "loose-track:7"), limit=2)

    assert loose.calls == [("page", "applied", ("copper tide harbuor glass", 7), 2)]
    assert page["more"] is True and len(page["albums"]) == 2


def test_a_decision_goes_to_each_side_with_its_own_rows():
    albums, loose = _Albums(), _Loose([_stored()])
    album_row = {"album_key": "Copper Tide::Salt Roads", "field": "title", "disc_number": 1, "track_number": 2,
                 "current_value": "a", "proposed_value": "b"}
    loose_row = {"album_key": "loose-track:7", "field": "title", "disc_number": 0, "track_number": 0,
                 "current_value": "Harbuor Glass", "proposed_value": "Harbour Glass"}

    decided = _service(loose, albums).decide_rows(action="undo", section="applied", rows=[album_row, loose_row],
                                                  actor_account_id=3)

    assert decided == 2
    assert albums.decided[0]["rows"] == [album_row]
    assert loose.calls == [("decide", {"decision": "undone", "from_states": ("applied",),
                                        "picked": [{"track_id": 7, "field": "title",
                                                    "current_value": "Harbuor Glass",
                                                    "proposed_value": "Harbour Glass"}],
                                        "actor_account_id": 3, "now": NOW})]


class _Tried:
    """A stand-in for the database of one decision: what is asked of it, and whether a folder is busy the first time."""

    def __init__(self, folder_changes, busy=()):
        self.folder_changes, self.busy, self.asked, self.given_back = folder_changes, list(busy), [], 0

    def __enter__(self):
        return self

    def __exit__(self, kind, _error, _trace):
        self.given_back += kind is Rollback
        return kind is Rollback

    def transaction(self, **_options):
        return self

    def pipeline(self):
        return nullcontext()

    def cursor(self, **_options):
        return self

    def execute(self, sql, _params=None):
        self.asked.append("setting" if "set_config" in sql else "wait" if sql.startswith("select 1") else
                          "folders of the picked" if sql.rstrip().endswith("('album', 'artist')") else
                          "what the entry tells" if sql.rstrip().endswith("order by changes.track_id, changes.field") else
                          "folders and changes" if "busy as materialized" in sql else "changes")
        return self

    def fetchall(self):
        return [] if self.asked[-1] == "what the entry tells" else self.folder_changes

    def fetchone(self):
        # Read once the setting after the statement has been sent too.
        return {"written": 2, "busy": self.busy.pop(0) if "folders and changes" in self.asked[-2:] and self.busy else None}


@pytest.mark.parametrize("decision", ["approved", "undone", "redo"])
def test_an_artist_is_decided_with_its_folder_in_one_question_and_without_one_no_folder_is_asked(decision):
    def asked(folder_changes, busy=()):
        tried = _Tried(folder_changes, busy)
        decided = LooseTrackEdits({}, connect=lambda _url: tried).decide(
            decision=decision, from_states=("pending",), actor_account_id=None, now=NOW,
            picked=[{"track_id": 7, **_change("artist", "Coper Tide", "Copper Tide")}])
        assert decided == 2
        return tried.asked, tried.given_back

    songs = [{"track_id": track, **_change("artist", "Coper Tide", "Copper Tide")} for track in (7, 8)]
    decides = ["setting", "folders and changes", "setting"]
    # An Undo and a Redo read once what their Log History entry tells, however many changes they decide.
    first = ["folders of the picked", *([] if decision == "approved" else ["what the entry tells"])]
    assert asked([]) == ([*first, "changes"], 0)
    assert asked(songs) == ([*first, *decides], 0)
    assert asked(songs, busy=[3]) == ([*first, *decides, "wait", *decides], 1), \
        "a busy folder: what was taken is given back, then the wait, then all of it anew"


class _Sent:
    """A connection whose pipeline ends as psycopg's does when part of the answers came first: the statement's own
    error, and over it that of the rest."""

    def __init__(self, failed, rest):
        self.failed, self.rest = failed, rest

    @contextmanager
    def pipeline(self):
        yield
        try:
            raise self.failed
        finally:
            raise self.rest

    def cursor(self, **_options):
        return self

    def execute(self, _sql, _params=None):
        return self


@pytest.mark.parametrize("failed, rest", [
    (errors.DeadlockDetected("deadlock detected"), PipelineAborted("pipeline aborted")),
    (errors.AdminShutdown("terminating connection"), OperationalError("the connection is lost"))])
def test_a_write_of_many_changes_raises_what_failed_not_that_the_rest_was_not_run(failed, rest):
    with pytest.raises(type(failed)) as raised:
        write_many(_Sent(failed, rest), "select 1", {})
    assert raised.value is failed


def test_a_write_tried_again_after_an_error_raises_its_own_error_not_the_one_before():
    failed = errors.LockNotAvailable("lock not available")
    with pytest.raises(errors.LockNotAvailable) as raised:
        try:
            raise errors.DeadlockDetected("deadlock detected")
        except errors.DeadlockDetected:
            write_many(_Sent(failed, PipelineAborted("pipeline aborted")), "select 1", {})
    assert raised.value is failed


def test_only_loose_rows_picked_leave_the_album_side_alone():
    albums, loose = _Albums(), _Loose([_stored(state="pending")])
    loose_row = {"album_key": "loose-track:7", "field": "title", "disc_number": 0, "track_number": 0,
                 "current_value": "Harbuor Glass", "proposed_value": "Harbour Glass"}

    assert _service(loose, albums).decide_rows(action="approve", section="review", rows=[loose_row],
                                               actor_account_id=3) == 1
    assert albums.decided == []


def test_clear_applied_clears_the_loose_tracks_too():
    class Cleared(_Albums):
        def clear_applied(self, **_call):
            return 2

    class Loose(_Loose):
        def clear_applied(self, *, now):
            return 3

    assert _service(Loose(), Cleared()).clear_applied(actor_account_id=3) == 5
