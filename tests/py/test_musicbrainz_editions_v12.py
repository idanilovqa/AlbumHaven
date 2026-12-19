"""Which edition, disc or release an album is (matcher 12): tolerances, separate releases before box sets and
joined releases, a disc of a larger release, editions whose extra disc matches. Hand-built tracklists; nothing
calls MusicBrainz.
"""
from __future__ import annotations

from music_app.services.musicbrainz_evidence import album_signals
from music_app.services.musicbrainz_track_order import pair_tracks

TITLES = ["First Glow", "Quiet Away", "The Glass Plateau", "Above Harbour", "An Arc Of Swallows", "Not Yet Named",
          "The Cold Air", "Among Fields Of Salt", "Wind In Low Fences", "Fading Glow"]
SECONDS = [427, 89, 254, 174, 385, 230, 133, 204, 237, 254]


def _local(titles=TITLES, seconds=SECONDS, title="Glass Plateau"):
    return {"title": title, "year": 1980, "tracks": [
        {"title": name, "duration_seconds": length, "disc_number": 1, "track_number": number}
        for number, (name, length) in enumerate(zip(titles, seconds), start=1)]}


def _remote(titles=TITLES, seconds=SECONDS):
    return [{"position": number, "title": name, "length": length * 1000}
            for number, (name, length) in enumerate(zip(titles, seconds), start=1)]


def test_the_same_title_at_the_same_place_4_seconds_apart_is_that_track():
    """A title pair holds within 3 s or 3% of the track's length: 4 s of 389 s."""
    remote = _remote(seconds=[428, 89, 254, 176, 389, 231, 134, 205, 238, 254])
    paired = pair_tracks(_local()["tracks"], {"media": [{"position": 1, "format": "CD", "tracks": remote}]})
    assert (paired["quality"], paired["unpaired"], paired["missing"]) == ("order_exact", [], [])
    assert {"durations", "track_list", "track_count"} <= album_signals(_local(), {"first_release_date": "1980",
                                                                                  "tracks": remote})
