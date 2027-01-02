"""Log History entries of the Edits Queue's writes: each type with its label, date, files by name and old → new values,
and (real isolated PostgreSQL) found by its type, its date and a text search for a value."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from music_app.services import log_history as history
from music_app.services.musicbrainz_history import (
    EVENTS, change_text, conversion_text, decided_entries, loose_entries, record)
from tests.py.test_log_history_postgres import log_store  # noqa: F401  (the isolated store fixture)

ALBUM = {"album_title": "Harbor Lights", "artist_name": "Fixture Band"}
ROWS = [{"field": "album_artist", "disc_number": 0, "track_number": 0, "current_value": "Fixtur Band",
         "proposed_value": "Fixture Band"},
        {"field": "title", "disc_number": 1, "track_number": 2, "current_value": "Lantern Sng",
         "proposed_value": "Lantern Song"}]


@pytest.fixture()
def appended(monkeypatch):
    entries = []

    class Adapter:
        def __init__(self, _config):
            pass

        def append(self, item, *, scope):
            entries.append((item, scope))
            return item

    monkeypatch.setattr(history, "LogHistoryPostgresAdapter", Adapter)
    return entries


def test_a_tag_change_reads_each_fields_old_and_new_value_with_its_track():
    assert change_text(ROWS) == "Album artist: Fixtur Band → Fixture Band; Disc 1 track 2 title: Lantern Sng → Lantern Song"
    assert change_text([{"field": "year", "current_value": "", "proposed_value": "1998"}]) == "Year: (empty) → 1998"


@pytest.mark.parametrize("event_type", sorted(EVENTS))
def test_each_type_is_an_entry_with_its_label_date_album_and_file_names_only(appended, event_type):
    before = datetime.now(timezone.utc)
    record({}, event_type, library_id=4, account_id=7, album=ALBUM,
           files=["X:/Music/Fixture Band/Harbor Lights/02 Lantern Song.flac", "/srv/music/Harbor Lights.cue"],
           message=change_text(ROWS), reason="The file is locked." if event_type.endswith("failed") else None)
    [(entry, scope)] = appended
    assert (entry["action"], entry["event_type"], entry["album"], entry["artist"]) == (
        EVENTS[event_type], event_type, "Harbor Lights", "Fixture Band")
    assert entry["file_names"] == ["02 Lantern Song.flac", "Harbor Lights.cue"], "names only, never a folder"
    assert "Lantern Sng → Lantern Song" in entry["message"]
    assert datetime.fromisoformat(entry["timestamp"]) >= before - timedelta(seconds=1)
    assert (scope.library_id, scope.account_id) == (4, 7)
    assert entry.get("error") == ("The file is locked." if event_type.endswith("failed") else None)


@pytest.mark.parametrize("event_type,told", [("musicbrainz_change_undone", "Title: Quiet Water → quiet water"),
                                             ("musicbrainz_change_redone", "Title: quiet water → Quiet Water")])
def test_an_undone_change_reads_in_the_direction_it_went(event_type, told):
    change = {"album_key": "tide", "track_id": 5, "field": "title", "disc_number": 0, "track_number": 0,
              "current_value": "quiet water", "proposed_value": "Quiet Water"}
    assert [entry["message"] for entry in decided_entries(event_type, [change], {})] == [told]
    assert [entry["message"] for entry in loose_entries(event_type, [change])] == [told]


def test_a_conversion_is_listed_as_files_converted_and_reads_its_album_folder_count_and_format():
    assert EVENTS["files_convert"] == "Files converted"
    assert conversion_text("X:\\Music\\Fixture Breakwater\\Tide Tables", 3, "flac") == "Tide Tables: 3 files → FLAC"
    assert conversion_text("/music/Fixture Breakwater/Tide Tables", 1, "mp3") == "Tide Tables: 1 file → MP3"


def test_recording_never_fails_the_write(monkeypatch):
    def broken(*_args, **_kwargs):
        raise RuntimeError("down")

    monkeypatch.setattr(history, "append_log_history", broken)
    record({}, "file_split", library_id=4, account_id=7, album=ALBUM)


@pytest.mark.parametrize("event_type", sorted(EVENTS))
def test_each_type_is_found_by_its_type_its_date_and_a_value_it_changed(log_store, event_type):  # noqa: F811
    config, library = log_store["config"], log_store["libraries"][0]
    scope = history.HistoryScope(library_id=library, account_id=log_store["account"], origin_kind="request")
    record(config, event_type, library_id=library, account_id=log_store["account"], album=ALBUM,
           files=["X:/Music/Harbor Lights/02 Lantern Song.flac"], message=change_text(ROWS))
    other = "file_split" if event_type == "file_move" else "file_move"
    record(config, other, library_id=library, account_id=log_store["account"], album=ALBUM, message="another entry")
    now = datetime.now(timezone.utc)
    found = history.load_log_history_snapshot(config, scope=scope, query={
        "event_types": [EVENTS[event_type]], "text": "Lantern Song",
        "from_utc": (now - timedelta(minutes=5)).isoformat(), "to_utc": (now + timedelta(minutes=5)).isoformat()})
    assert [(item["event_type"], item["album"]) for item in found["items"]] == [(event_type, "Harbor Lights")]
    assert history.load_log_history_snapshot(config, scope=scope, query={
        "event_types": [EVENTS[event_type]], "to_utc": (now - timedelta(minutes=5)).isoformat()})["items"] == []
