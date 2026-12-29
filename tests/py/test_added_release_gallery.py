"""Albums added with Add to Library as gallery albums, without a database: their rows, their payload and the
statements a publication runs. test_added_release_gallery_postgres.py proves them on a real store."""
from __future__ import annotations

from datetime import date

import pytest

from music_app.services import added_release_gallery as added
from music_app.services.release_identity import release_identity_key


def _row(**changes):
    return {
        "added_release_id": 7, "identity_key": release_identity_key("The Artist", "Wanted"), "artist": "The Artist",
        "title": "Wanted", "release_date": date(2027, 3, 12), "date_precision": "day", "release_type": "Album",
        "track_count": 9, "length_seconds": 2700, "has_cover": True, "local_artist_name": None, "local_titles": [],
        **changes,
    }


class _Connection:
    def __init__(self, answers=()):
        self.calls, self._answers = [], list(answers)

    def execute(self, sql, params=None):
        self.calls.append((sql, params))
        rows = self._answers.pop(0) if self._answers else []
        return type("Cursor", (), {"fetchall": lambda _self: rows, "fetchone": lambda _self: rows[0] if rows else None})()


def test_only_an_added_key_names_a_release():
    assert added.added_release_id(added.added_release_key(7)) == 7
    for key in ("artist::wanted", "added-release::", "added-release::7b", "added-release::-7", "", None):
        assert added.added_release_id(key) is None
    assert added.split_added_keys(["artist::wanted", "added-release::7"]) == (["artist::wanted"], ["added-release::7"])


def test_only_the_command_itself_asks_for_the_want_list():
    assert all(added.is_want_list_query(query) for query in (":want", " :Want "))
    assert not any(added.is_want_list_query(query) for query in ("want", ":wanted", ":want more", "", None))


def test_a_want_list_search_matches_no_text():
    from music_app.services.library_browse_postgres import _missing_album_projection_payloads

    rows = added.load_published_added_rows(_Connection([[_row()]]), ["added-release::7"])
    state = {"visible_library_categories": ["main_library"]}
    assert [album["key"] for album in _missing_album_projection_payloads(rows, view_state=state, query=":want")] == ["added-release::7"]
    assert _missing_album_projection_payloads(rows, view_state=state, query="no such album") == []


@pytest.mark.parametrize(("precision", "shown"), [("day", "2027-03-12"), ("month", "2027-03"), ("year", "2027")])
def test_the_release_date_is_as_precise_as_it_is_known(precision, shown):
    [row] = added.load_published_added_rows(_Connection([[_row(date_precision=precision)]]), ["added-release::7"])
    assert row["release_date"] == shown


def test_an_album_the_library_holds_as_files_is_not_published_and_a_different_one_is():
    held = _row(local_artist_name="Artist", local_titles=["Wanted (Deluxe Edition)"])
    other = _row(added_release_id=8, local_artist_name="Artist", local_titles=["Another Album"])
    rows = added.load_publishable_added_rows(_Connection([[held, other]]), ["added-release::7", "added-release::8"])
    # Under the library's own spelling of the artist.
    assert [(row["album_key"], row["artist_name"]) for row in rows] == [("added-release::8", "Artist")]


def test_the_payload_is_an_added_album_never_a_missing_one_and_plays_nothing():
    from music_app.services.library_browse_postgres import _missing_album_projection_payloads

    rows = added.load_published_added_rows(_Connection([[_row()]]), ["added-release::7"])
    [album] = _missing_album_projection_payloads(rows, view_state={"visible_library_categories": ["main_library"]})
    expected = {
        "key": "added-release::7", "inventory_status": "added", "name": "Wanted", "album_artist": "The Artist",
        "year": 2027, "release_date": "2027-03-12", "track_count_preview": 9, "total_duration_seconds": 2700,
        "cover_preview_url": "/home/releases/7/cover?size=thumb", "library_root_category": "main_library",
        "can_play": False, "tracks": [],
    }
    assert {field: album[field] for field in expected} == expected
    assert not album.get("missing_since")
    assert _missing_album_projection_payloads(rows, view_state={"visible_library_categories": ["hoard"]}) == []


def test_reads_without_added_keys_run_no_statement():
    connection = _Connection()
    assert added.load_published_added_rows(connection, ["artist::wanted"]) == []
    assert added.load_publishable_added_rows(connection, ["artist::wanted"]) == []
    assert added.load_artist_added_release_rows(connection, scope_key="scope", artist_ids=[""]) == []
    assert added.added_keys_of_changed_albums(
        connection, {"library_id": 1, "has_added_releases": False}, album_ids=[1], album_keys=["artist::wanted"]) == []
    assert connection.calls == []


def test_a_change_of_local_albums_names_the_added_albums_of_the_same_artists():
    connection = _Connection([
        [{"name": "The Artist"}],
        [{"id": 7, "identity_key": release_identity_key("Artist", "Wanted")},
         {"id": 8, "identity_key": release_identity_key("Stranger", "Wanted")},
         {"id": 9, "identity_key": release_identity_key("Removed", "Gone")}],
    ])
    keys = added.added_keys_of_changed_albums(
        connection, {"library_id": 1, "has_added_releases": True}, album_ids=[5], album_keys=["Removed::gone"])
    assert keys == ["added-release::7", "added-release::9"]


def test_a_library_whose_gallery_is_not_prepared_publishes_nothing():
    connection = _Connection([[{"generation": None}]])
    added.publish_added_release(connection, {}, 4, 7)
    assert len(connection.calls) == 1
