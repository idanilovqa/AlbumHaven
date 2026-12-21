"""Suites one side holds as parts and the other as one track, matched by the parts' summed length. Each
fixture is named for the library album whose shape it copies, with invented titles."""
from __future__ import annotations

from music_app.services.musicbrainz_evidence import album_signals, joined_suites

# album_406043: movements numbered on the album ("II - …"), the second and fourth a suite whose parts
# carry their own numerals ("II - Suite Name - i - Song"); the release holds each suite as one track.
LOCAL = [("I - Pale Meridian", 960), ("II - Feast in a Harbour Castle - i - The Barber and the Rooster", 379),
         ("II - Feast in a Harbour Castle - ii - Flying Fauna", 201),
         ("II - Feast in a Harbour Castle - iii - White Ship", 412),
         ("II - Feast in a Harbour Castle - iv - The Last Supper", 741), ("III - Loose Rigging", 334),
         ("IV - Orrin and the Lighthouse - i - Warm Sand (Asleep)", 205),
         ("IV - Orrin and the Lighthouse - ii - Far From the Shore", 463),
         ("IV - Orrin and the Lighthouse - iii - Soulmates", 369),
         ("IV - Orrin and the Lighthouse - iv - The Return", 283), ("V - Tidelines", 194)]
RELEASE = [("Pale Meridian", 960), ("Feast in a Harbour Castle", 1742), ("Loose Rigging", 334),
           ("Orrin and the Lighthouse", 1319), ("Tidelines", 195)]


def _tracks(rows, field):
    scale = 1000 if field == "length" else 1
    return [{"title": title, field: seconds * scale, "track_number": number}
            for number, (title, seconds) in enumerate(rows, start=1)]


def test_album_406043_each_suite_pairs_its_one_release_track_by_its_summed_length():
    merged, _split = joined_suites(_tracks(LOCAL, "duration_seconds"), _tracks(RELEASE, "length"))
    assert merged == [(range(1, 5), 1), (range(6, 10), 3)]
    album = {"title": "Tidelines", "year": 2020, "tracks": _tracks(LOCAL, "duration_seconds")}
    remote = {"first_release_date": "2020", "track_count": 5, "tracks": _tracks(RELEASE, "length")}
    signals = album_signals(album, remote)
    assert {"track_list", "track_count"} <= signals and "tracks_differ" not in signals


def test_album_406043_negative_movements_without_part_numerals_join_nothing():
    plain = [(f"{numeral} - Feast in a Harbour Castle - {song}", seconds) for numeral, (song, seconds) in
             zip(["II", "III", "IV", "V"], [("The Barber", 379), ("Flying Fauna", 201), ("White Ship", 412),
                                            ("The Last Supper", 741)])]
    merged, _split = joined_suites(_tracks([LOCAL[0], *plain], "duration_seconds"), _tracks(RELEASE, "length"))
    assert merged == []


# album_418544: an opera in four discs of many short files; the release holds each act as one track,
# as long as that disc's files together.
def _disc_tracks(lengths_by_disc):
    tracks, number = [], 0
    for disc, lengths in enumerate(lengths_by_disc, start=1):
        for position, seconds in enumerate(lengths, start=1):
            number += 1
            tracks.append({"id": number, "title": f"Scene {number}", "duration_seconds": seconds,
                           "disc_number": disc, "track_number": position})
    return tracks


ACTS = [("Act One, Scene One", 2365), ("Act One, Scene Two", 1593), ("Act Two, Scene Three", 3039),
        ("Act Two, Scene Four", 4132)]
DISCS = [[600, 548, 700, 500], [800, 787], [1000, 1025, 1000], [2000, 2114]]


def test_album_418544_each_disc_as_long_as_one_release_track_is_that_track():
    merged, _split = joined_suites(_disc_tracks(DISCS), _tracks(ACTS, "length"))
    assert merged == [(range(0, 4), 0), (range(4, 6), 1), (range(6, 9), 2), (range(9, 11), 3)]


def test_album_418544_negative_a_disc_of_another_length_joins_nothing():
    discs = [*DISCS[:3], [2000, 1800]]
    merged, _split = joined_suites(_disc_tracks(discs), _tracks(ACTS, "length"))
    assert merged == []


# album_4935: a concert in four files, each titled by its part with the songs it holds in brackets; the
# release lists every song.
CONCERT = [("First Part (Old Ember, When Rain Goes, The Admiral)", 1243), ("Second Part (Nine Bells, Lantern Ode, Siren Call)", 891)]
SONGS = [("Old Ember", 420), ("When Rain Goes", 401), ("The Admiral", 425), ("Nine Bells", 300),
         ("Lantern Ode", 290), ("Siren Call", 300)]


def test_album_4935_a_file_listing_its_songs_holds_those_release_tracks():
    _merged, split = joined_suites(_tracks(CONCERT, "duration_seconds"), _tracks(SONGS, "length"))
    assert split == [(0, range(0, 3)), (1, range(3, 6))]
    album = {"title": "Concert Letters", "tracks": _tracks(CONCERT, "duration_seconds")}
    signals = album_signals(album, {"track_count": 6, "tracks": _tracks(SONGS, "length")})
    assert {"track_list", "track_count"} <= signals


def test_album_4935_negative_a_listing_of_other_songs_holds_nothing():
    other = [("First Part (Copper Sky, Night Road, Old Bell)", 1243), ("Second Part (Nine Bells, Lantern Ode, Siren Call)", 891)]
    _merged, split = joined_suites(_tracks(other, "duration_seconds"), _tracks(SONGS, "length"))
    assert split == [(1, range(3, 6))]
