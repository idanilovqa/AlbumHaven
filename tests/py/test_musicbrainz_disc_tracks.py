"""A disc of a larger release is matched by its own title only with its tracks agreeing too."""
from __future__ import annotations

import pytest

from music_app.services.musicbrainz_enrichment import _fetch_tracks
from music_app.services.musicbrainz_evidence import album_level, album_signals

RELEASE = "44444444-4444-4444-8444-444444444444"
SONGS = [("Wolves of the Sea", 250), ("Shipwrecked", 230), ("Nancy the Tavern Wench", 210)]


class Mirror:
    def __init__(self, media):
        self.media, self.calls = media, []

    def call(self, method, *args, **kwargs):
        self.calls.append((method, args))
        assert method == "lookup_release_tracklist"
        return {"classification": "complete", "release": {"id": RELEASE, "media": self.media}}


def _disc_evidence(album):
    remote = {"first_release_date": "2014-08-01", "track_count": 3}
    signals = album_signals(album, remote)
    return {"title": "exact", "group": {"id": "55555555-5555-4555-8555-555555555555"}, "remote": remote,
            "signals": signals, "level": album_level("exact", signals), "release_id": RELEASE, "disc": 2}


def _medium(position, songs):
    return {"position": position, "tracks": [{"title": title, "length": seconds * 1000} for title, seconds in songs]}


ALBUM = {"title": "Rümplugged", "year": 2014,
         "tracks": [{"title": title, "duration_seconds": seconds} for title, seconds in SONGS]}


@pytest.mark.parametrize(("disc_two", "level"), [
    # The bonus disc holds these songs: its tracks make the disc certain.
    (SONGS, "strong"),
    # Another disc's songs under the same count and year: not this album.
    ([("Sunset on the Golden Age", 680), ("1741", 330), ("Magnetic North", 400)], None),
])
def test_a_disc_match_is_compared_with_that_discs_tracks(disc_two, level):
    evidence = _disc_evidence(ALBUM)
    mirror = Mirror([_medium(1, [("Walk the Plank", 220), ("Drink", 240), ("Mead from Hell", 200)]),
                     _medium(2, disc_two)])

    assert _fetch_tracks(evidence, ALBUM, mirror) is True

    assert mirror.calls == [("lookup_release_tracklist", (RELEASE,))]
    assert evidence["level"] == level
    assert ("track_list" in evidence["signals"]) is (level == "strong")


@pytest.mark.parametrize(("disc_two", "state", "diagnostic"), [
    (SONGS, "release", None),
    ([("Sunset on the Golden Age", 680), ("1741", 330), ("Magnetic North", 400)], "unresolved", "tracks_differ"),
    # No tracks to compare: a disc's title, count and year alone never decide it.
    (None, "unresolved", "title_only"),
], ids=["its tracks agree", "its tracks differ", "no tracks"])
def test_a_disc_is_decided_only_on_its_own_tracks(disc_two, state, diagnostic):
    from music_app.services.musicbrainz_release_identity import _decision

    evidence = _disc_evidence(ALBUM)
    if disc_two is not None:
        _fetch_tracks(evidence, ALBUM, Mirror([_medium(1, [("Walk the Plank", 220)]), _medium(2, disc_two)]))

    result = _decision(ALBUM, evidence)

    assert (result["state"], result["diagnostic"]) == (state, diagnostic)
