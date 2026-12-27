"""The Edits Queue's Loose Tracks rows: a loose track's certain title correction, listed, decided and written by
the track, never by an album."""
from datetime import datetime, timezone

import pytest

from music_app.services import musicbrainz_loose_track_edits as edits
from music_app.services.musicbrainz_corrections import MusicBrainzCorrectionService

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)


def _stored(track_id=7, state="applied", **changes):
    return {"library_id": 1, "track_id": track_id, "compared_title": "Harbuor Glass", "compared_artist": "Copper Tide",
            "compared_album": "", "proposed_title": "Harbour Glass", "sort_title": "copper tide harbuor glass",
            "state": state, "certain": True, **changes}


def test_a_loose_track_is_one_queue_item_named_by_its_track():
    item = edits.queue_item(_stored())

    assert item["album_key"] == "loose-track:7"
    assert (item["artist_name"], item["album_title"]) == ("Copper Tide", "")
    assert item["rows"] == [{
        "field": "title", "disc_number": 0, "track_number": 0, "current_value": "Harbuor Glass",
        "proposed_value": "Harbour Glass", "kind": "loose_track", "mode": "auto", "state": "applied",
        "source": "musicbrainz", "track_title": "Harbuor Glass", "local_track_id": 7}]


def test_a_title_that_waits_for_a_person_is_a_review_row():
    row = edits.queue_item(_stored(state="pending", certain=False))["rows"][0]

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
    assert loose == [{"track_id": 7, "current_value": "Harbuor Glass", "proposed_value": "Harbour Glass"}]


def test_a_write_saves_the_new_title_and_a_put_back_the_old_one():
    due = {"path": "D:/music/loose/Harbuor Glass.mp3", "compared_title": "Harbuor Glass",
           "proposed_title": "Harbour Glass", "put_back": False}

    assert edits.tag_updates(due) == {"D:/music/loose/Harbuor Glass.mp3": {"title": "Harbour Glass"}}
    assert edits.tag_updates({**due, "put_back": True}) == {"D:/music/loose/Harbuor Glass.mp3": {"title": "Harbuor Glass"}}


def test_the_log_history_entry_names_the_track_its_file_and_both_values_but_no_folder():
    due = {"path": "D:/music/loose/Harbuor Glass.mp3", "compared_title": "Harbuor Glass",
           "compared_artist": "Copper Tide", "compared_album": "", "proposed_title": "Harbour Glass", "put_back": False}

    written = edits.history_entry(due)
    put_back = edits.history_entry({**due, "put_back": True})

    assert (written["event_type"], put_back["event_type"]) == ("musicbrainz_correction", "musicbrainz_correction_undo")
    assert written["message"] == "Title: Harbuor Glass → Harbour Glass"
    assert put_back["message"] == "Title: Harbour Glass → Harbuor Glass"
    assert written["file_names"] == ["Harbuor Glass.mp3"] and written["artist"] == "Copper Tide"
    assert "D:/music" not in str(written)


class _Albums:
    """The album side of the queue, empty: every call is recorded."""

    def __init__(self):
        self.decided = []

    def kinds(self, *, section):
        return [{"kind": "case", "albums": 2, "rows": 3}] if section == "applied" else [], 4

    def kind_pages(self, *, section, kinds, after, limit, rows, **_through):
        return {kind: {"albums": [], "more": False} for kind in kinds}

    def settings(self):
        return {"auto_submit_bulks": False, "changed_at": None}

    def decide(self, **call):
        self.decided.append(call)
        return len(call["rows"] or ())


class _Loose:
    def __init__(self, stored=()):
        self.stored, self.calls = list(stored), []

    def counts(self, *, now):
        applied = [row for row in self.stored if row["state"] != "pending"]
        return {"applied": len(applied), "review": len(self.stored) - len(applied)}, 1

    def page(self, *, section, after, limit, now):
        self.calls.append(("page", section, after, limit))
        rows = [row for row in self.stored if (row["state"] == "pending") == (section == "review")]
        return rows[:limit], len(rows) > limit

    def decide(self, **call):
        self.calls.append(("decide", call))
        return len(call["picked"]) if call["picked"] is not None else len(self.stored)


def _service(loose, albums=None):
    return MusicBrainzCorrectionService(albums or _Albums(), now=lambda: NOW, loose_tracks=loose)


def test_the_queue_lists_loose_tracks_as_a_kind_of_their_own_after_the_album_kinds():
    queue = _service(_Loose([_stored(), _stored(8, state="pending", certain=False)])).edits_queue(section="applied")

    assert queue["kinds"] == [{"kind": "case", "albums": 2, "rows": 3}, {"kind": "loose_track", "albums": 1, "rows": 1}]
    assert [album["album_key"] for album in queue["pages"]["loose_track"]["albums"]] == ["loose-track:7"]
    assert queue["pages"]["loose_track"]["albums"][0]["rows"][0]["label"] == "Title"
    assert queue["write_count"] == 5


def test_a_section_without_loose_tracks_lists_no_such_kind_and_reads_no_page():
    loose = _Loose([_stored()])

    queue = _service(loose).edits_queue(section="review")

    assert queue["kinds"] == [] and queue["pages"] == {}
    assert loose.calls == []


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
    assert loose.calls == [("decide", {"decision": "undone", "from_states": ("applied",), "section": None,
                                        "picked": [{"track_id": 7, "current_value": "Harbuor Glass",
                                                    "proposed_value": "Harbour Glass"}],
                                        "actor_account_id": 3, "now": NOW})]


def test_only_loose_rows_picked_leave_the_album_side_alone():
    albums, loose = _Albums(), _Loose([_stored(state="pending", certain=False)])
    loose_row = {"album_key": "loose-track:7", "field": "title", "disc_number": 0, "track_number": 0,
                 "current_value": "Harbuor Glass", "proposed_value": "Harbour Glass"}

    assert _service(loose, albums).decide_rows(action="approve", section="review", rows=[loose_row],
                                               actor_account_id=3) == 1
    assert albums.decided == []


def test_a_whole_section_is_decided_on_both_sides():
    albums, loose = _Albums(), _Loose([_stored(state="pending", certain=False)])

    _service(loose, albums).decide_rows(action="approve", section="review", rows=None, actor_account_id=3)

    assert albums.decided[0]["section"] == "review"
    assert loose.calls[0][1]["section"] == "review" and loose.calls[0][1]["picked"] is None


def test_clear_applied_clears_the_loose_tracks_too():
    class Cleared(_Albums):
        def clear_applied(self, **_call):
            return 2

    class Loose(_Loose):
        def clear_applied(self, *, now):
            return 3

    assert _service(Loose(), Cleared()).clear_applied(actor_account_id=3) == 5
