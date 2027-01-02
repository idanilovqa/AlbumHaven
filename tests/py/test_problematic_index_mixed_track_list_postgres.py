"""An album that holds songs of another album is listed in the persisted Problematic Files index as "Mixed track
list", naming the album its foreign songs belong to (real Postgres).

The songs come from library.local_album_song_returns: a row says a song left its own album for one that already
held songs. The label stands while the song is still on the album it joined and goes when it leaves again; the
emptied album is never listed. Only the library owner sees it, as the other labels read with it.
"""
from __future__ import annotations

import pytest

from tests.py.test_problematic_index_musicbrainz_labels_postgres import (  # noqa: F401 (live fixtures)
    _album,
    _by_name,
    _labelled,
    _page,
    _sql,
    labelled_library,
    watcher_repair_inventory,
)

MIXED = "Mixed track list"


@pytest.fixture
def one_folder_library(watcher_repair_inventory, monkeypatch):  # noqa: F811 (the imported fixture)
    """The two albums' songs in one folder under their own numbers, and a good cover: the album that takes the other's
    song then holds two songs of one folder and one name, and has no problem of its own. The song that moves is
    number 1, so its own album lacks no number when the song is back on it alone."""
    fixture = watcher_repair_inventory
    own = {**fixture.entry("Owner/Plain Album/02.flac", album="Plain Album"), "track_number": 2}
    _labelled(fixture, monkeypatch, own, fixture.entry("Owner/Plain Album/01.flac", album="Quiet Album"))
    _sql(fixture, "update library.local_albums set cover_path = 'cover.jpg', metadata = metadata"
                  " || '{\"local_cover_width\": 1200, \"local_cover_height\": 1200}'::jsonb")
    return fixture


def _mark(fixture, album):
    """The song move's own mark, as its writer leaves it."""
    _sql(fixture, "insert into library.problematic_index_dirty_albums (library_id, album_id)"
                  " values (%(library_id)s, %(id)s) on conflict do nothing", dict(album))


def _song(fixture, album):
    [row] = _sql(fixture, "select tracks.id, files.private_path from library.local_tracks tracks"
                          " join library.local_track_files files on files.track_id = tracks.id"
                          " where tracks.album_id = %(id)s", dict(album))
    return row


def _move(fixture, song, *, to):
    """As a rename's save leaves the song: on the album its file's album tag now names."""
    moved = {"album": to["id"], "song": song["id"]}
    _sql(fixture, "update library.local_tracks set album_id = %(album)s where id = %(song)s", moved)
    _sql(fixture, "update library.local_track_files files set metadata = jsonb_set(files.metadata,"
                  " '{scan_cache,file_entry,album}', to_jsonb(albums.title))"
                  " from library.local_albums albums where albums.id = %(album)s and files.track_id = %(song)s", moved)
    _mark(fixture, to)


def _join(fixture):
    """Quiet Album's one song renamed onto Plain Album, which holds a song of its own."""
    plain, quiet = _album(fixture, "Plain Album"), _album(fixture, "Quiet Album")
    song = _song(fixture, quiet)
    _move(fixture, song, to=plain)
    _sql(fixture, "insert into library.local_album_song_returns (library_id, album_key, joined_album_key,"
                  " local_track_id) values (%(library_id)s, %(home)s, %(joined)s, %(song)s)",
         {"library_id": plain["library_id"], "home": quiet["album_key"], "joined": plain["album_key"],
          "song": song["id"]})
    _mark(fixture, quiet)
    return plain, quiet, song


def test_live_an_album_holding_another_albums_song_is_listed_naming_that_album_and_the_song(labelled_library):
    fixture = labelled_library
    assert MIXED not in (_by_name(_page(fixture)).get("Plain Album") or {}).get("problem_reasons", [])
    plain, quiet, song = _join(fixture)

    page = _by_name(_page(fixture))
    mixed = page["Plain Album"]
    assert MIXED in mixed["problem_reasons"]
    assert mixed["mixed_track_list"] == {
        "albums": [{"album_key": quiet["album_key"], "title": "Quiet Album"}],
        "songs": [{"path": song["private_path"], "album_key": quiet["album_key"]}]}
    assert "Quiet Album" not in page, "the album the song left is kept without songs and never listed"
    from music_app.services.musicbrainz_problem_labels import LABELS
    assert MIXED in LABELS, "the label is one the filter offers"


def test_live_the_label_goes_when_the_song_leaves_the_album_it_joined(labelled_library):
    fixture = labelled_library
    plain, quiet, song = _join(fixture)
    assert MIXED in _by_name(_page(fixture))["Plain Album"]["problem_reasons"]

    # Renamed back: the song is on its own album again. Its row may outlive that for a moment and says nothing.
    _move(fixture, song, to=quiet)
    _mark(fixture, plain)
    page = _by_name(_page(fixture))
    assert MIXED not in (page.get("Plain Album") or {}).get("problem_reasons", [])
    assert "mixed_track_list" not in (page.get("Plain Album") or {})
    assert MIXED not in (page.get("Quiet Album") or {}).get("problem_reasons", []), (
        "a song on its own album makes no mixed track list")


def test_live_only_the_owner_sees_the_mixed_track_list(labelled_library):
    fixture = labelled_library
    _join(fixture)
    listed = _by_name(_page(fixture, owner=False)).get("Plain Album") or {}
    assert MIXED not in listed.get("problem_reasons", [])
    assert "mixed_track_list" not in listed


def test_live_album_details_mark_the_foreign_song_with_the_album_it_belongs_to(labelled_library):
    fixture = labelled_library
    plain, _quiet, song = _join(fixture)
    own = _sql(fixture, "select files.private_path from library.local_tracks tracks"
                        " join library.local_track_files files on files.track_id = tracks.id"
                        " where tracks.album_id = %(id)s and tracks.id <> %(song)s",
               {"id": plain["id"], "song": song["id"]})[0]["private_path"]

    detail = fixture.repository.build_album_detail_payload_by_id(plain["id"])
    tracks = {track["path"]: track for track in detail["tracks"]}
    assert tracks[song["private_path"]]["is_problematic"] is True
    assert tracks[song["private_path"]]["problem_reasons"] == ["Belongs to Quiet Album"]
    assert "Belongs to Quiet Album" not in (tracks[own].get("problem_reasons") or []), (
        "the album's own song carries no such mark")


def test_live_the_foreign_songs_icon_opens_the_albums_own_entry_with_its_mixed_track_list(labelled_library):
    """An album with problems of its own is listed under its own key. Opened by a song before the list is loaded,
    its detail has no row to take the label from, so the answer carries it."""
    fixture = labelled_library
    plain, _quiet, song = _join(fixture)
    by_track = fixture.repository.build_problematic_file_detail_payload_for_track_path

    opened = by_track(song["private_path"], musicbrainz_owner=True)
    listed = _by_name(_page(fixture))["Plain Album"]
    assert opened["key"] == listed["key"] == plain["album_key"], "the album is listed by its own problems"
    assert opened["detail_loaded"] is True
    assert MIXED in opened["problem_reasons"]
    assert opened["mixed_track_list"] == listed["mixed_track_list"]
    assert [reason for reason in listed["problem_reasons"] if reason not in opened["problem_reasons"]] == []

    plainly = by_track(song["private_path"])
    assert MIXED not in plainly["problem_reasons"] and "mixed_track_list" not in plainly, (
        "the labels are the library owner's alone")


def test_live_the_foreign_songs_icon_opens_the_entry_of_an_album_listed_by_its_labels_alone(one_folder_library):
    fixture = one_folder_library
    plain, quiet, song = _join(fixture)
    by_track = fixture.repository.build_problematic_file_detail_payload_for_track_path

    opened = by_track(song["private_path"], musicbrainz_owner=True)
    listed = _by_name(_page(fixture))["Plain Album"]
    assert opened["key"] == listed["key"] == f"musicbrainz-album:{plain['album_key']}", (
        f"the album has problems of its own: {opened['problem_reasons']} opened, {listed['problem_reasons']} listed")
    assert MIXED in opened["problem_reasons"]
    assert opened["mixed_track_list"] == listed["mixed_track_list"]
    # What the client needs to take the answer as an opened entry and to find it again by the song.
    assert opened["detail_loaded"] is True
    assert opened["problematic_track_paths"] == [song["private_path"]]
    assert (opened["tracks"], opened["repair_preview_rows"], opened["track_problem_rows"]) == ([], [], [])

    assert by_track(song["private_path"]) is None, "the labels are the library owner's alone"

    # Back on its own album the song is on an album no entry lists.
    _move(fixture, song, to=quiet)
    _mark(fixture, plain)
    back = by_track(song["private_path"], musicbrainz_owner=True)
    assert back is None, f"its own album is listed: {back['problem_reasons']}"
