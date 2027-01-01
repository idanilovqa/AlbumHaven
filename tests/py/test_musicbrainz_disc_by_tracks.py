"""One disc of a larger release found by its tracks alone: a local album that is a bonus disc,
a second CD, or a disc titled unlike its release. Nothing calls MusicBrainz."""
from __future__ import annotations

import pytest

from music_app.services.musicbrainz_enrichment import _match_tracks_alone
from music_app.services.musicbrainz_release_identity import _decision, certainty_marker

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


TRANSLATED = [("Fyrtårnet", "The Lighthouse", 165), ("Bølgerne", "The Waves", 391), ("Isbjerget", "Glacier", 273),
              ("Tågen", "Fog", 438), ("Havnen", "Harbour", 199), ("Skibet", "Vessel", 292), ("Stormen", "Tempest", 351),
              ("Månen", "Moonlight", 267)]


def _translated(*, year=1999, songs=8, gaps=None, tagged=1999):
    """An album tagged in one language, and what the step makes of its release listed in another."""
    listed = [(title, seconds + (gaps or {}).get(place, 0)) for place, (_own, title, seconds)
              in enumerate(TRANSLATED[:songs])]
    mirror = Mirror({})
    mirror.call = lambda method, *args, **_kwargs: (
        {"tracks": _medium(1, listed)["tracks"], "release_id": SINGLE} if method == "release_group_tracks" else {})
    candidate = {"mbid": "artist", "albums": [_open()], "release_browse": [
        {"id": SINGLE, "title": "Book of Tides", "release_group_id": GROUP, "date": str(year),
         "release_group_first_release_date": str(year),
         "discs": [{"position": 1, "title": "", "format": "CD", "track_count": songs}]}]}
    album = {**_album("Tidevandets Bog", [(own, seconds) for own, _title, seconds in TRANSLATED[:songs]]), "year": tagged}
    _match_tracks_alone(candidate, [album], mirror)
    return album, candidate["albums"][0]


def test_an_album_tagged_in_another_language_is_its_release_group_and_never_its_edition():
    album, evidence = _translated(gaps={2: 1, 5: -1})

    decision = _decision(album, evidence)

    # The group alone: the edition would replace the titles of the files' language.
    assert (decision["state"], decision["release_group_mbid"], decision["release_mbid"]) == ("release_group", GROUP, None)


@pytest.mark.parametrize("unlike", [
    {"year": 1997},            # Sung again in another language some years later.
    {"tagged": None},
    {"gaps": {3: 4}},          # One song of another length: another recording.
    {"songs": 7},              # Too few lengths to say anything alone.
])
def test_equal_lengths_under_other_titles_are_no_evidence_without_the_year_every_song_and_eight_of_them(unlike):
    album, evidence = _translated(**unlike)

    assert _decision(album, evidence)["state"] == "unresolved"


class GroupMirror:
    """An artist's groups, one release each: (title, songs)."""

    def __init__(self, groups):
        self.groups, self.calls, self.remaining = groups, [], 50

    def call(self, method, group_id, **_kwargs):
        self.calls.append(method)
        self.remaining -= 1
        songs = self.groups[int(group_id[-2:])][1]
        tracks = [{"position": n, "title": title, "length": seconds * 1000} for n, (title, seconds) in enumerate(songs, 1)]
        if method == "release_group_tracks":
            return {"classification": "complete", "release_id": f"release-{group_id[-2:]}", "tracks": tracks}
        assert method == "release_group_editions"
        return {"classification": "complete", "releases": [
            {"id": f"release-{group_id[-2:]}", "date": "2023", "media": [{"position": 1, "tracks": tracks}]}]}


BRIGHT = [("Glass Lantern", 241), ("Cold Harbour", 318), ("Ninth Wave", 205), ("Low Orbit", 277), ("Salt Road", 190),
          ("Paper Moon", 260)]


def _by_songs(*groups, songs=BRIGHT):
    """The decision and its marker for an album ("Songs of the Clear Day") against an artist's groups titled otherwise."""
    mirror = GroupMirror(groups)
    candidate = {"mbid": "artist", "albums": [_open()], "release_browse": [
        {"id": f"release-{n:02d}", "title": title, "release_group_id": f"5d1b7e2a-0c4f-4a8e-9b1c-0000000003{n:02d}",
         "date": "2023", "discs": [{"position": 1, "title": "", "format": "CD", "track_count": len(listed)}]}
        for n, (title, listed) in enumerate(groups)]}
    album = {**_album("Songs of the Clear Day", songs), "year": 2023}
    _match_tracks_alone(candidate, [album], mirror)
    result = _decision(album, candidate["albums"][0])
    return result["state"], result.get("release_mbid"), certainty_marker(result["state"], result["signals"]), len(mirror.calls)


def _off(count, by=40):
    return [(title, seconds + (by if n < count else 0)) for n, (title, seconds) in enumerate(BRIGHT)]


def test_a_release_titled_otherwise_with_every_song_and_most_lengths_waits_for_approval():
    state, release, marker, calls = _by_songs(("Bright Hours", _off(2)))
    assert (state, release, marker) == ("release", "release-00", ("cautious", ["closest_edition"]))
    assert calls <= 2, "the group's tracks, and at most its editions"
    # Every length too: the release for certain, as before.
    assert _by_songs(("Bright Hours", BRIGHT))[:3] == ("release", "release-00", (None, None))
    # Of two such releases the one more lengths fit, and one that fits whole before both.
    assert _by_songs(("Bright Hours", _off(3)), ("Bright Days", _off(1)))[1] == "release-01"
    assert _by_songs(("Bright Hours", _off(2)), ("Bright Days", BRIGHT))[1:3] == ("release-01", (None, None))


def test_a_release_titled_otherwise_is_none_without_its_songs_or_half_its_lengths():
    other = [(f"Clear {title}", seconds) for title, seconds in _off(2)]
    one_shared = [BRIGHT[0]] + [(f"Song {n}", 100 + n) for n in range(5)]
    swapped = [_off(2)[1], _off(2)[0], *_off(2)[2:]]
    for listed in (_off(4), one_shared, swapped, [*_off(2)[:5], ("Other Song", 260)], other):
        assert _by_songs(("Songs of Another Day", listed))[0] == "unresolved", listed
    numbered = [(f"Track {n}", seconds) for n, (_title, seconds) in enumerate(BRIGHT, 1)]
    listed = [(title, seconds + (40 if n < 2 else 0)) for n, (title, seconds) in enumerate(numbered)]
    assert _by_songs(("Bright Hours", listed), songs=numbered)[0] == "unresolved"
