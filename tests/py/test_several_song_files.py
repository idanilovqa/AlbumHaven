"""An album held as a few long files: a file of several songs is offered no one song's title, artist or number."""
from __future__ import annotations

import pytest

from music_app.services.musicbrainz_correction_kinds import compare_album

SONGS = ("Copper Tide", "Willow Stair", "North Lantern Road", "Slow Ember", "Glass Weir")


def _album(files, *, runs=(), split=(), quality="order_exact", **fields):
    """``files``: each file's title and the release song it starts with; ``split``: those the pairing splits."""
    tracks = [{"track_id": 500 + number, "disc_number": None, "track_number": number, "title": title, "artist": "Fen Arbr"}
              for number, (title, _first) in enumerate(files, 1)]
    entries = [{"local_track_id": 500 + number, "disc_number": 1, "track_number": number, "release_disc": 1,
                "release_position": first, "joined": "split" if number in split else False}
               for number, (_title, first) in enumerate(files, 1)]
    return {"title": "Harbour", "release_title": "Harbour", "artist_name": "Fen Arbour",
            "release_credit": "Fen Arbour", "release_credit_parts": [], "tracks": tracks,
            "media": [{"position": 1, "tracks": [
                {"position": n, "title": title, "length": 200_000, "artist_credit": [{"name": "Fen Arbour"}]}
                for n, title in enumerate(SONGS, 1)]}],
            "pairing": {"match_quality": quality, "pairing": {(1, entry["track_number"]): (1, entry["release_position"])
                                                              for entry in entries}},
            "pairing_entries": entries,
            "several_files": [{"part": part, "local_track_id": 500 + part, "file_name": f"Side {part}.mp3",
                               "track_count": count, "fits": True, "cue_present": False}
                              for part, count in enumerate(runs, 1)], **fields}


def _song_rows(album):
    return {(row["field"], row["track_number"]) for row in compare_album(album)["rows"]
            if row["field"] in ("title", "artist", "track_number")}


def test_files_that_each_hold_a_run_of_songs_keep_their_titles_artists_and_numbers():
    album = _album([("Side A", 1), ("Side B", 4)], runs=(3, 2), split=(1, 2), proposals=[
        {"field": "track_number", "disc_number": 1, "track_number": 2, "current_value": "2", "proposed_value": "4",
         "kind": "track_order"}])
    assert _song_rows(album) == set()
    # What is said of the whole file or album stays: the album's title, and each file's own CUE sheet and split rows.
    rows = compare_album({**album, "title": "Harbor"})["rows"]
    assert [row["field"] for row in rows if row["disc_number"] == 0] == ["album", "cue", "split", "cue", "split"]


def test_a_run_of_the_files_a_discogs_release_names_is_offered_no_title_either():
    album = {**_album([("Side A", 1), ("Side B", 4)], runs=(3, 2)), "pairing_entries": [], "source": "discogs"}
    assert _song_rows(album) == set()


def test_a_file_of_one_song_beside_a_file_of_several_keeps_its_suggestions():
    album = _album([("Side A", 1), ("Glas Weir", 5)], split=(1,))
    assert _song_rows(album) == {("title", 2), ("artist", 2)}


@pytest.mark.parametrize("change", ["approved", "exceptions"])
def test_a_title_decided_on_before_does_not_come_back(change):
    row = ("title", 1, 1, "Side A", "Copper Tide")
    album = _album([("Side A", 1), ("Side B", 4)], runs=(3, 2), split=(1, 2),
                   **{change: {row} if change == "approved" else {row: "removed"}})
    assert _song_rows(album) == set()


def test_rows_stored_before_are_compared_again():
    from music_app.services.musicbrainz_corrections_postgres import _SEVERAL_FILES_INPUT_SQL, _SIGNATURES_SQL

    assert f"'several-songs:' || {_SEVERAL_FILES_INPUT_SQL}::text" in _SIGNATURES_SQL
    assert """case when decision.track_pairing @> '[{"joined": "split"}]'::jsonb then 'several-songs' end""" in _SIGNATURES_SQL
