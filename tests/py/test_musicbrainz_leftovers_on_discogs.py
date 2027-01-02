"""A set of an album's songs that no MusicBrainz release holds, every song on the album's stored Discogs
release, is a set of that release ("other_release", matcher 12); the stored release is read, Discogs is
never searched. Names invented."""
from __future__ import annotations

from music_app.services.musicbrainz_leftovers import on_discogs_release

DISCOGS = {"id": 4401, "title": "Lantern Bay (Deluxe)",
           "tracks": [{"position": "1", "title": "Morning Pier"}, {"position": "2", "title": "Iron Gull"},
                      {"position": "11", "title": "Iron Gull (Demo)"}, {"position": "12", "title": "Tide Clock"}]}
ALBUM = {"tracks": [{"id": 1, "title": "Morning Pier"}, {"id": 11, "title": "Iron Gull (demo)"},
                    {"id": 12, "title": "Tide Clock"}, {"id": 13, "title": "Glass Harbour"}]}


def test_a_set_found_nowhere_on_musicbrainz_but_on_the_albums_discogs_release_is_that_release():
    sets = [{"folder": "Bonus", "outcome": "none", "track_ids": [11, 12]}]
    assert on_discogs_release(sets, ALBUM, DISCOGS) == [
        {"folder": "Bonus", "outcome": "other_release", "track_ids": [11, 12], "discogs_release_id": 4401}]


def test_negative_a_song_the_release_lacks_another_outcome_or_no_stored_release_change_nothing():
    partly = [{"folder": "Bonus", "outcome": "none", "track_ids": [12, 13]}]
    assert on_discogs_release(partly, ALBUM, DISCOGS) == partly
    placed = [{"folder": "Bonus", "outcome": "own_release", "track_ids": [11, 12], "release_mbid": "x"}]
    assert on_discogs_release(placed, ALBUM, DISCOGS) == placed
    found = [{"folder": "Bonus", "outcome": "none", "track_ids": [11, 12]}]
    assert on_discogs_release(found, ALBUM, None) == found
    assert on_discogs_release(found, ALBUM, {"id": 4401, "tracks": []}) == found
