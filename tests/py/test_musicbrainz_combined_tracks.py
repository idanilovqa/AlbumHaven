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


# A side-long work in more files than the release has tracks: two of its tracks are in two files each, every title
# headed by the work's.
WORK = [("Low Suite Part I (Lanterns)", 281), ("Low Suite Part I (Hymn To The Harbour Movement 1)", 161),
        ("Low Suite Part I (Hymn To The Harbour Movement 2)", 332), ("Low Suite Part I (Hymn To The Harbour Movement 3)", 252),
        ("Low Suite Part II (Paper Bat)", 198), ("Low Suite Part II (Noon Bell-Part 1)", 193),
        ("Low Suite Part II (Noon Bell-Part 2)", 336), ("Low Suite Part II (Undertow)", 130)]
WORK_RELEASE = [("Lanterns", 279), ("Hymn to the Harbour (Movements 1 & 2)", 494), ("Hymn to the Harbour (Movement 3)", 251),
                ("Paper Bat", 197), ("Noon Bell (In Two Parts)", 527), ("Undertow", 130)]


def test_release_tracks_split_over_several_files_pair_with_those_files():
    local, remote = _tracks(WORK, "duration_seconds"), _tracks(WORK_RELEASE, "length")
    assert joined_suites(local, remote) == ([(range(0, 1), 0), (range(1, 3), 1), (range(3, 4), 2), (range(4, 5), 3), (range(5, 7), 4),
                                             (range(7, 8), 5)], [])
    signals = album_signals({"title": "Low Suite", "tracks": local}, {"track_count": 6, "tracks": remote})
    assert {"track_list", "track_count", "durations"} <= signals and "tracks_differ" not in signals


def test_negative_files_of_other_lengths_or_other_songs_are_not_a_split_track():
    remote = _tracks(WORK_RELEASE, "length")
    longer = [*WORK[:2], (WORK[2][0], WORK[2][1] + 20), *WORK[3:]]
    assert joined_suites(_tracks(longer, "duration_seconds"), remote) == ([], [])
    # Lengths that add up by chance under songs of other names say nothing.
    others = [(f"Copper Road {number}", seconds) for number, (_title, seconds) in enumerate(WORK, 1)]
    assert joined_suites(_tracks(others, "duration_seconds"), remote) == ([], [])


# Every title agrees and every length to the second but one track's, somewhat longer than the release's.
LONGER = [(f"{word} Mantra", 360 + 30 * number) for number, word in enumerate(
    ("Amber", "Birch", "Cedar", "Dune", "Ember", "Fern", "Garnet", "Harbour", "Iris", "Juniper"))]


def _longer(extra):
    songs = [(title, seconds + (extra if title.startswith("Iris") else 0)) for title, seconds in LONGER]
    album = {"title": "Low Mantras", "tracks": _tracks(songs, "duration_seconds")}
    return album_signals(album, {"track_count": 10, "tracks": _tracks(LONGER, "length")})


def test_one_longer_track_among_agreeing_lengths_leaves_the_lengths_agreeing():
    assert "durations" in _longer(40)


def test_negative_a_track_of_quite_another_length_or_lengths_off_throughout_do_not_agree():
    assert "durations" not in _longer(200)
    names = [(title, seconds + (9 if number % 2 else -9)) for number, (title, seconds) in enumerate(LONGER)]
    album = {"title": "Low Mantras", "tracks": _tracks(names, "duration_seconds")}
    assert "durations" not in album_signals(album, {"track_count": 10, "tracks": _tracks(LONGER, "length")})


# A first volume at its own lengths, a song only that volume has, and one file of the tracks 13-20
# of a set joining both volumes, whose first twelve songs are cut to other lengths.
FIRST_VOLUME = [("Amber Road", 246), ("Quarry Bell", 136), ("Distant Father", 248), ("The Long River", 162),
                ("The Old Wall", 126), ("Paper Nymphs", 289), ("Amber Road Fantasy", 266), ("Pale Light", 202),
                ("Westering", 181), ("Hours", 211), ("Pilgrim", 119), ("Unending Lane", 351)]
BOTH_VOLUMES = [(title, seconds + apart) for (title, seconds), apart in
                zip(FIRST_VOLUME, [7, 9, -12, 4, -9, -18, 11, -7, 1, -3, 4, -5])] \
    + [("Stillness", 228), ("Dry Sea", 198), ("Late Spring", 315), ("Tin Moon", 311), ("Sand Reel", 329),
       ("Year of Salt", 269), ("Slow Passage", 157), ("Return", 256), ("First Grey", 194), ("High Range", 282)]


def test_a_set_with_songs_no_file_holds_is_not_the_album_by_a_matching_count():
    files = _tracks([*FIRST_VOLUME, ("Theme From Amber Road", 374), ("Amber Road Track 13-20", 2063)], "duration_seconds")
    album = {"title": "Amber Road", "year": 1980, "tracks": files}
    volume = album_signals(album, {"first_release_date": "1980", "tracks": _tracks(
        [*FIRST_VOLUME, ("Theme From Amber Road", 374)], "length")})
    both = album_signals(album, {"first_release_date": "1981", "tracks": _tracks(BOTH_VOLUMES, "length")})
    assert {"track_list", "track_count", "durations"} <= volume
    assert "track_count" not in both
    # Every song in a file: the set itself.
    whole = _tracks([*BOTH_VOLUMES[:12], ("Amber Road Track 13-22", 2539)], "duration_seconds")
    assert {"track_list", "track_count", "durations"} <= album_signals(
        {**album, "tracks": whole}, {"first_release_date": "1981", "tracks": _tracks(BOTH_VOLUMES, "length")})


# Remixes numbered in another order than the release's, one of them another cut by 4 s.
REMIXES = [("Low Tide (Harbour Mix)", 218), ("Low Tide (Night Remix)", 480), ("Low Tide (Tin Remix)", 291),
           ("Until Dawn (Slate Remix)", 364), ("Far Lane (Ember Remix)", 332)]


def _remixes_in_another_order(one_off_by, others_off_by=0):
    files = [("Low Tide (Tin Remix)", 291 - one_off_by),
             *((title, seconds + others_off_by) for title, seconds in [*REMIXES[:2], *REMIXES[3:]])]
    return album_signals({"title": "Tides Remixed", "year": 2012, "tracks": _tracks(files, "duration_seconds")},
                         {"first_release_date": "2012", "track_count": 5, "tracks": _tracks(REMIXES, "length")})


def test_songs_in_another_order_may_hold_one_a_few_seconds_off():
    assert {"track_list", "track_count", "durations"} <= _remixes_in_another_order(4)
    assert "durations" not in _remixes_in_another_order(30)
    assert "durations" not in _remixes_in_another_order(4, others_off_by=6), "every song off is another recording"
