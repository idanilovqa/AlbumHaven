"""A track whose shown artist is a correction gets its credit line from that artist (Album Details)."""
from __future__ import annotations

from music_app.services.library_browse_postgres import _apply_corrected_track_credits, _link_track_credits
from music_app.services.track_rows import build_track_row_payload


def _album(*tracks):
    album = {"album_artist": "Stonewake", "artist": "Stonewake", "tracks": list(tracks)}
    album["track_rows"] = [build_track_row_payload(track, album=album) for track in tracks]
    return album


def _track(number, **fields):
    return {"path": f"{number}.flac", "title": f"Song {number}", "artist": "Stonewake", "album_artist": "Stonewake",
            "track_number": number, **fields}


def test_a_guest_the_correction_adds_shows_as_a_feat_line_though_the_tag_names_the_album_artist_alone():
    album = _album(_track(1), _track(2, display_artist="Stonewake feat. Mira Halden"),
                   _track(3, display_artist="Other Band; Oren Vale"))
    assert [row["secondary_artist"] for row in album["track_rows"]] == [None, None, None], "the tags credit no guest"

    rows = _apply_corrected_track_credits(album)["track_rows"]

    assert [row["secondary_artist"] for row in rows] == [None, "feat. Mira Halden", "Other Band / Oren Vale"]
    assert rows[1]["secondary_credit"] == [{"lead": "feat. ", "name": "Mira Halden", "join": ""}]
    assert [part["name"] for part in rows[2]["secondary_credit"]] == ["Other Band", "Oren Vale"], "a part per name"
    assert [track["artist"] for track in album["tracks"]] == ["Stonewake"] * 3, "the tags stay"


def test_each_name_of_a_corrected_line_links_to_its_gallery_when_the_library_has_one():
    album = _apply_corrected_track_credits(
        _album(_track(1, display_artist="Mira Halden; Oren Vale")))

    parts = _link_track_credits(album, {"mira halden": "Mira Halden"})["track_rows"][0]["secondary_credit"]

    assert [(part["name"], part["artist"]) for part in parts] == [("Mira Halden", "Mira Halden"), ("Oren Vale", None)]


def test_the_gallery_lookup_takes_the_names_of_the_albums_corrected_track_artists_by_its_key():
    from music_app.services.library_browse_postgres import _ALBUM_CREDIT_GALLERIES_COLUMN

    column = " ".join(_ALBUM_CREDIT_GALLERIES_COLUMN.split())
    assert "from library.local_tracks corrected" in column
    assert "where corrected.album_id = album.id and corrected.corrected_artist is not null" in column


def test_a_corrected_artist_replaces_the_tag_line_and_one_that_is_the_album_artist_shows_none():
    album = _album(_track(1, artist="Stonewake feat. Old Guest", display_artist="Stonewake"),
                   _track(2, artist="Other Band", display_artist="Other Band & Mira Halden"))
    assert [row["secondary_artist"] for row in album["track_rows"]] == ["feat. Old Guest", "Other Band"]

    rows = _apply_corrected_track_credits(album)["track_rows"]

    assert (rows[0]["secondary_artist"], rows[0]["secondary_credit"]) == (None, None)
    assert rows[1]["secondary_artist"] != "Other Band" and "Mira Halden" in rows[1]["secondary_artist"]
