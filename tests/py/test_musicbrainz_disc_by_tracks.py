"""One disc of a larger release found by its tracks alone: a local album that is a bonus disc,
a second CD, or a disc titled unlike its release. Nothing calls MusicBrainz."""
from __future__ import annotations

from music_app.services.musicbrainz_enrichment import _match_tracks_alone

SET = "5d1b7e2a-0c4f-4a8e-9b1c-0000000000b1"
SINGLE = "5d1b7e2a-0c4f-4a8e-9b1c-0000000000b2"
GROUP = "5d1b7e2a-0c4f-4a8e-9b1c-0000000000c1"
SONGS = [("Glass Lantern", 241), ("Cold Harbour", 318), ("Ninth Wave", 205), ("Low Orbit", 277)]


class Mirror:
    def __init__(self, releases):
        self.releases, self.calls, self.remaining = releases, [], 50

    def call(self, method, *args, **_kwargs):
        self.calls.append((method, *args))
        self.remaining -= 1
        return {"classification": "complete", "release": self.releases[args[0]]}


def _medium(position, songs):
    return {"position": position, "tracks": [{"position": number, "title": title, "length": seconds * 1000}
                                             for number, (title, seconds) in enumerate(songs, start=1)]}


def _album(title, songs=SONGS):
    return {"id": 1, "title": title, "year": None, "tracks": [
        {"title": song, "duration_seconds": seconds, "disc_number": None, "track_number": number}
        for number, (song, seconds) in enumerate(songs, start=1)]}


def _open():
    return {"title": None, "group": None, "remote": {}, "signals": set(), "level": None, "release_id": None,
            "disc": None, "alternatives": []}


def _candidate(discs):
    return {"mbid": "artist", "albums": [_open()], "release_browse": [
        {"id": SET, "title": "The Long Coast", "release_group_id": GROUP, "date": "2012",
         "discs": [{"position": position, "title": "", "format": "CD", "track_count": count}
                   for position, count in discs]}]}


def test_a_disc_of_a_larger_release_is_found_by_its_tracks_alone():
    other = [(f"Song {number}", 200 + number) for number in range(12)]
    mirror = Mirror({SET: {"id": SET, "media": [_medium(1, other), _medium(2, SONGS)]}})
    candidate = _candidate([(1, 12), (2, 4)])

    _match_tracks_alone(candidate, [_album("Rarities 4")], mirror)

    evidence = candidate["albums"][0]
    assert (evidence["release_id"], evidence["disc"], evidence["level"]) == (SET, 2, "strong")
    assert mirror.calls == [("lookup_release_tracklist", SET)], "one lookup for the release"


def test_a_disc_whose_tracks_differ_is_never_chosen():
    mirror = Mirror({SET: {"id": SET, "media": [
        _medium(1, [(f"Song {number}", 200 + number) for number in range(12)]),
        _medium(2, [(f"Other {number}", 300 + number) for number in range(4)])]}})
    candidate = _candidate([(1, 12), (2, 4)])

    _match_tracks_alone(candidate, [_album("Rarities 4")], mirror)

    assert candidate["albums"][0]["level"] is None


def test_releases_of_the_albums_length_are_compared_nearest_year_first():
    releases = [{"id": f"5d1b7e2a-0c4f-4a8e-9b1c-0000000001{index:02d}", "title": f"Other {index}",
                 "release_group_id": f"5d1b7e2a-0c4f-4a8e-9b1c-0000000002{index:02d}", "date": str(1980 + index),
                 "discs": [{"position": 1, "title": "", "format": "CD", "track_count": 4}]} for index in range(6)]
    mirror = Mirror({release["id"]: {"id": release["id"], "media": [_medium(1, [("X", 1)] * 4)]} for release in releases})
    mirror.call = lambda method, *args, **kwargs: (mirror.calls.append(args[0]) or {"tracks": []})
    candidate = {"mbid": "artist", "albums": [_open()], "release_browse": releases}

    _match_tracks_alone(candidate, [{**_album("Bootleg"), "year": 1985}], mirror)

    assert mirror.calls[0] == releases[5]["release_group_id"], "1985 first"
