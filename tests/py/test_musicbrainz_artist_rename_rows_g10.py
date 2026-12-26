"""An album an artist rename covers (Edits Queue's artist_rename, 0443) holds one artist row per field and track,
the rename's: the comparer adds no separate album or track artist change beside it. A track the release credits
to another artist (a recording credit, G10) keeps that credit and gets no rename row."""
from __future__ import annotations

from music_app.services.musicbrainz_correction_kinds import compare_album
from tests.py.test_musicbrainz_correction_kinds import ORDER_EXACT, _album, _renamed


def _artist_rows(album):
    return sorted((row["field"], row["disc_number"], row["track_number"], row["kind"])
                  for row in compare_album(album)["rows"] if row["field"] in ("album_artist", "artist"))


def _credited(album, *credits):
    album["release_credit"] = "Lund Moor Nash"
    album["release_credit_parts"] = [{"name": "Lund Moor Nash"}]
    for medium in album["media"]:
        for track, credit in zip(medium["tracks"], credits):
            track["artist_credit"] = [{"name": "Lund Moor Nash"}]
            if credit:
                track["recording_artist_credit"] = [{"name": credit}]
    return album


def test_g10_a_renamed_artists_album_has_one_artist_row_per_field_and_track_the_renames():
    album = _credited(_renamed(_album(["Song 1", "Song 2"], ["Song 1", "Song 2"], pairing=ORDER_EXACT)), None, None)
    assert _artist_rows(album) == [("album_artist", 0, 0, "artist_rename"), ("artist", 1, 1, "artist_rename"),
                                   ("artist", 1, 2, "artist_rename")]


def test_g10_a_track_another_artist_recorded_keeps_its_own_credit_and_gets_no_rename_row():
    # A rename renames only the tracks still credited to the renamed artist.
    album = _credited(_renamed(_album(["Song 1", "Song 2"], ["Song 1", "Song 2"], pairing=ORDER_EXACT)),
                      None, "Fen Ash")
    rows = sorted((row["field"], row["track_number"], row["proposed_value"], row["kind"])
                  for row in compare_album(album)["rows"] if row["field"] in ("album_artist", "artist"))
    assert rows == [("album_artist", 0, "Lund Moor Nash", "artist_rename"),
                    ("artist", 1, "Lund Moor Nash", "artist_rename"),
                    ("artist", 2, "Fen Ash", "track_artist_renamed")]
