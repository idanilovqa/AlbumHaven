"""A name beats a length in track pairing: a file titled like a release track pairs with it even off in
length, and a length alone never pairs two unrelated real titles. Each fixture is named for the
library album whose shape it copies, with invented titles."""
from __future__ import annotations

from music_app.services.musicbrainz_track_order import pair_tracks


def _local(rows):
    return [{"id": number, "title": title, "duration_seconds": seconds, "disc_number": 1, "track_number": number}
            for number, (title, seconds) in enumerate(rows, start=1)]


def _release(rows):
    return {"id": "rel", "title": "Album", "media": [{"position": 1, "track_count": len(rows), "tracks": [
        {"position": number, "title": title, "length": int(seconds * 1000) if seconds else None}
        for number, (title, seconds) in enumerate(rows, start=1)]}]}


def _places(paired):
    return [(row["track_number"], row["release_position"]) for row in paired["pairing"]]


# album_3967: a live album whose first songs run longer locally (another transfer); every title is the
# release's, in order, and none of those lengths fits another release track.
ALBUM_3967_RELEASE = [("Goodbye Grey Heron", 167.9), ("Mister Lowland", 255.6), ("Nine Hours Too Long", 319.5),
                      ("Out on the Water Road", 195.1), ("Baby Don't Fret", 279.4), ("Harbour Blues", 241.4),
                      ("Take It Slow (Version One)", 259.4), ("I Don't Mind No More", 197.7),
                      ("Do the Wester", 253.9), ("The River Lane", 318.4)]


def test_album_3967_titles_pair_their_own_release_tracks_though_the_lengths_differ():
    local = _local([("Goodbye Grey Heron", 214), ("Mister Lowland", 238), ("Nine Hours Too Long", 307),
                    ("Out On The Water Road", 189), ("Baby Don't Fret", 279), ("Harbour Blues", 229),
                    ("Take It Slow (Ver 1)", 253), ("I Don't Mind No More", 197), ("Do The Wester", 253),
                    ("The River Lane", 324)])
    paired = pair_tracks(local, _release(ALBUM_3967_RELEASE))
    assert (paired["quality"], paired["unpaired"], paired["missing"]) == ("order_exact", [], [])
    assert _places(paired) == [(number, number) for number in range(1, 11)]


def test_album_3967_negative_a_title_pair_far_off_in_length_stays_unpaired():
    # Three times the release's length is another recording, whatever its name.
    rows = [(title, seconds) for title, seconds in ALBUM_3967_RELEASE]
    rows[0] = ("Goodbye Grey Heron", 600)
    paired = pair_tracks(_local(rows), _release(ALBUM_3967_RELEASE))
    assert paired["unpaired"] == [0]


def test_album_3967_negative_a_misnamed_file_whose_length_fits_another_free_track_pairs_by_length():
    # The files' audio is in order and two names are swapped: each length fits its own place exactly.
    rows = list(ALBUM_3967_RELEASE)
    rows[1], rows[2] = (rows[2][0], rows[1][1]), (rows[1][0], rows[2][1])
    paired = pair_tracks(_local(rows), _release(ALBUM_3967_RELEASE))
    assert _places(paired)[1:3] == [(2, 2), (3, 3)]


# album_416349: a suite cut at another point locally: track 3 runs 26 s short and track 4 24 s long,
# together the release's two tracks; both titles are the release's.
def test_album_416349_a_shifted_split_point_pairs_both_tracks_in_place():
    release = [("Opening Gambit", 312), ("Queen's Walk", 287), ("An Unfair Board", 401), ("Only the Pawn", 356),
               ("Endgame", 498)]
    local = _local([("Opening Gambit", 312), ("Queen's Walk", 288), ("An Unfair Board", 375),
                    ("Only the Pawn", 380), ("Endgame", 497)])
    paired = pair_tracks(local, _release(release))
    assert (paired["quality"], paired["unpaired"], paired["missing"]) == ("order_exact", [], [])
    assert _places(paired) == [(number, number) for number in range(1, 6)]


# album_410516: an expanded score whose extra cues happen to run as long as other cues of the release.
ALBUM_410516_RELEASE = [("Main Title", 189.7), ("Signal From Orbit", 312.9), ("Lantern Lies", 44.8),
                        ("The Quiet Cave", 74.9), ("Hymn of the Deep", 90.6), ("End Title", 524.5)]


def test_album_410516_a_length_alone_never_pairs_two_unrelated_titles():
    local = _local([("Main Title", 188), ("Signal From Orbit", 308), ("Coral Gate", 43),
                    ("Ash in the Lantern", 74), ("Copper Field Rising", 90), ("End Title", 523)])
    paired = pair_tracks(local, _release(ALBUM_410516_RELEASE))
    assert _places(paired) == [(1, 1), (2, 2), (6, 6)]
    assert sorted(paired["unpaired"]) == [2, 3, 4]
    assert [row["release_position"] for row in paired["missing"]] == [3, 4, 5]


def test_album_412140_negative_a_title_one_spelling_apart_still_pairs_by_its_length():
    release = [("Gray", 301), ("Wish", 255), ("Arrival", 412)]
    paired = pair_tracks(_local([("Grey", 300), ("Wash", 254), ("Arrival", 411)]), _release(release))
    assert (_places(paired), paired["unpaired"]) == ([(1, 1), (2, 2), (3, 3)], [])


def test_album_4922_negative_a_title_in_another_script_or_a_placeholder_still_pairs_by_its_length():
    release = [("Северный ветер", 240), ("-30", 198), ("Track 3", 305), ("Long Road", 260)]
    local = _local([("North Wind", 241), ("Минус 30", 199), ("Low Tide", 306), ("Long Road", 260)])
    paired = pair_tracks(local, _release(release))
    assert (_places(paired), paired["unpaired"]) == ([(1, 1), (2, 2), (3, 3), (4, 4)], [])
    unknown = _local([("Track 1", 240), ("?", 198), ("Low Tide", 306), ("Long Road", 260)])
    assert pair_tracks(unknown, _release(release))["unpaired"] == []


def test_album_410516_a_file_named_like_a_taken_track_never_pairs_an_unnamed_one_by_length():
    # "Main Title" again (an alternate cue) is misnamed against the taken one; its length fits a cue no
    # file names, which is another song.
    release = ALBUM_410516_RELEASE[:3] + [("The Quiet Cave", 120)] + ALBUM_410516_RELEASE[4:]
    local = _local([("Main Title", 188), ("Signal From Orbit", 308), ("Lantern Lies", 44), ("Main Title", 121),
                    ("Hymn of the Deep", 90), ("End Title", 523)])
    paired = pair_tracks(local, _release(release))
    assert (paired["unpaired"], [row["release_position"] for row in paired["missing"]]) == ([3], [4])
