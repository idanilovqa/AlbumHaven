"""An album whose files lost their disc tags keeps its discs: the disc its folder names, or the release's disc that
lists each file at its own number."""
from __future__ import annotations

import pytest

from music_app.services.musicbrainz_release_identity import _pair_second_run, certainty_marker
from music_app.services.musicbrainz_track_order import on_release_discs, pair_tracks
from music_app.services.tracklist_sections import matchable_tracks, tag_places

WORDS = "Amber Birch Cedar Dune Ember Fern Grove Heath Iris Jade Kelp Larch Moss Nettle Oak Pine".split()
MAIN = [(f"Harbour Song {word}", 200 + 7 * n) for n, word in enumerate(WORDS)]
BONUS = [(f"Night Tale {word}", 111 + 13 * n) for n, word in enumerate("Ash Bay Coal Dew Elm Frost Gale Hail".split())]
AGAIN = [(title, seconds + 40) for title, seconds in MAIN[:8]]
RETITLED = [(f"Bonus {n}", seconds) for n, (_title, seconds) in enumerate(BONUS, 1)]
HALF_RETITLED = BONUS[:4] + RETITLED[4:]


def _release(*discs):
    return {"id": "r", "title": "Quiet Harbour", "media": [{"position": disc, "tracks": [
        {"position": n, "title": title, "length": seconds * 1000, "recording_id": None}
        for n, (title, seconds) in enumerate(songs, 1)]} for disc, songs in enumerate(discs, 1)]}


def _files(*runs, folders=(), discs=()):
    """The runs' files as an album lists them: by disc tag, then number."""
    return sorted(({"id": 100 * run + n, "disc_number": discs[run - 1] if discs else None, "track_number": n,
                    "title": title, "duration_seconds": seconds, **({"folder": folders[run - 1]} if folders else {})}
                   for run, songs in enumerate(runs, 1) for n, (title, seconds) in enumerate(songs, 1)),
                  key=lambda track: (track["disc_number"] or 99, track["track_number"], track["id"]))


def _places(pairing):
    return {entry["local_track_id"]: (entry["release_disc"], entry["release_position"]) for entry in pairing}


@pytest.mark.parametrize("second", [BONUS, HALF_RETITLED, AGAIN])
def test_a_second_run_of_numbers_is_the_release_s_second_disc(second):
    listed = AGAIN if second is AGAIN else BONUS
    files, release = _files(MAIN, second), _release(MAIN, listed)
    first = pair_tracks(files, {"media": release["media"][:1]})
    result = {"state": "release", "release_mbid": "r", "disc_position": 1, "signals": ["durations", "superset"],
              "edition": {"track_pairing": first["pairing"][:16]}}
    _pair_second_run({"tracks": files}, result, release)
    assert _places(result["edition"]["track_pairing"]) == {
        **{100 + n: (1, n) for n in range(1, 17)}, **{200 + n: (2, n) for n in range(1, 9)}}
    # The files are named by their own places: no tag says disc 2 yet.
    assert {entry["disc_number"] for entry in result["edition"]["track_pairing"]} == {1}
    assert result["disc_position"] is None and "superset" not in result["signals"]
    assert {"track_list", "track_count"} <= set(result["signals"])
    # Songs placed by their lengths alone never make a match certain.
    assert certainty_marker("release", result["signals"]) == (
        ("cautious", ["lengths_proven"]) if second is HALF_RETITLED else (None, None))


@pytest.mark.parametrize("files", [
    _files(MAIN, [(title, seconds + 60) for title, seconds in RETITLED]),  # no disc of the release has these songs
    _files(MAIN, MAIN[:8]),  # a second copy of disc 1
    _files(MAIN, RETITLED),  # disc 2's lengths alone, whole
    _files(MAIN, RETITLED[:3]),  # or a few files of it
    _files(MAIN, BONUS[:3] + RETITLED[3:]),  # more than half by length only
    _files(MAIN[:7] + [(f"Tune {n}", seconds) for n, (_title, seconds) in enumerate(MAIN[7:], 8)], BONUS),  # disc 1 so
    _files(MAIN, BONUS[:7] + [("Bonus 8", None)]),  # a file under another title whose length is not known
    _files(MAIN, BONUS, discs=(1, 2)),  # the tags already say
    _files(MAIN + BONUS),  # numbered on: no second run
])
def test_files_that_are_no_second_disc_are_left_as_they_were(files):
    assert on_release_discs(files, _release(MAIN, BONUS)) is None


def test_two_files_that_fit_two_discs_either_way_are_not_told_apart():
    same = [("One", 200), ("Two", 210)]
    assert on_release_discs(_files([("A", 200), ("B", 210)], [("C", 200), ("D", 210)]), _release(same, same)) is None


def test_untagged_files_in_disc_folders_are_on_their_folder_s_disc_and_keep_their_tag_place():
    folders = ("Quiet Harbour/CD1 - Quiet Harbour", "Quiet Harbour/CD2 - Night Tales",
               "Quiet Harbour/CD3 - Instrumental Tracks")
    tracks = matchable_tracks(_files(MAIN, BONUS, AGAIN, folders=folders))
    assert [(track["disc_number"], track["track_number"]) for track in tracks] == [
        (disc, n) for disc, songs in enumerate((MAIN, BONUS, AGAIN), 1) for n in range(1, len(songs) + 1)]
    paired = pair_tracks(tracks, _release(MAIN, BONUS, AGAIN))
    assert paired["quality"] == "order_exact" and len(paired["pairing"]) == 32
    decision = {"edition": {"track_pairing": paired["pairing"], "unpaired_release_positions": paired["missing"]}}
    tag_places(tracks, decision)
    assert {entry["disc_number"] for entry in paired["pairing"]} == {1}
    assert _places(paired["pairing"])[301] == (3, 1)


def test_a_disc_tag_outweighs_the_folder_and_one_disc_folder_alone_says_nothing():
    tagged = _files(MAIN, BONUS, folders=("CD1", "CD1"), discs=(1, 2))
    assert matchable_tracks(tagged) == tagged
    lone = _files(MAIN, folders=("Quiet Harbour CD2",))
    assert matchable_tracks(lone) == lone


def test_a_tagged_file_sharing_a_folder_disc_s_place_keeps_its_tag():
    tracks = matchable_tracks(_files(MAIN[:2], BONUS[:2], AGAIN[:2], discs=(2, None, None),
                                     folders=("Quiet Harbour", "Quiet Harbour/CD2", "Quiet Harbour/CD1")))
    pairing = [{"local_track_id": track["id"], "disc_number": track["disc_number"], "track_number": track["track_number"]}
               for track in tracks]
    assert [entry["disc_number"] for entry in pairing].count(2) == 4, "a tagged file and an untagged one at each place"
    tag_places(tracks, {"edition": {"track_pairing": pairing}})
    assert {entry["local_track_id"]: entry["disc_number"] for entry in pairing} == {
        101: 2, 102: 2, 201: 0, 202: 0, 301: 0, 302: 0}
