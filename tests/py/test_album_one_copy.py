"""One copy's songs of an album held more than once: which copy, and which file of another copy is which song."""
from __future__ import annotations

from music_app.services.album_one_copy_postgres import one_copy

SONGS = (("Copper Tide", 201), ("Willow Stair", 188), ("North Lantern Road", 254), ("Slow Ember", 305))


def _files(first_id, folder, songs=SONGS, *, disc=1, copy=None, format="mp3", start=1):
    return [{"id": first_id + number, "title": title, "track_number": number, "disc_number": disc, "duration_seconds": seconds,
             "artist": "Fen Arbour", "folder": folder, "format": format, "copy": copy} for number, (title, seconds) in enumerate(songs, start)]


def _one(*copies, stored=False, title="Harbour"):
    tracks = [track for files in copies for track in files]
    album = one_copy({"id": 7, "title": title, "tracks": tracks}, stored=stored)
    seen = [track["id"] for track in album["tracks"]] + [track["id"] for track, _song in album["copies"]] + [track["id"] for track in album["unpaired"]]
    assert sorted(seen) == sorted(track["id"] for track in tracks), "every file is in one place"
    assert {id(song) for _track, song in album["copies"]} <= {id(track) for track in album["tracks"]}
    return album


def _ids(tracks):
    return [track["id"] for track in tracks]


def _pairs(album):
    return sorted((track["id"], song["id"]) for track, song in album["copies"])


def test_an_album_held_once_is_as_it_is():
    album = _one(_files(10, "Harbour"))
    assert _ids(album["tracks"]) == [11, 12, 13, 14] and not album["copies"] and not album["unpaired"]


def test_of_two_copies_the_stored_result_tells_apart_one_counts_and_each_file_of_the_other_has_its_song():
    # One song is six seconds longer in the second copy, which folding files alone takes for another song.
    longer = tuple((title, seconds + 6 * (title == "Slow Ember")) for title, seconds in SONGS)
    album = _one(_files(10, "A", copy=1), _files(20, "B", longer, copy=2), stored=True)
    assert _ids(album["tracks"]) == [11, 12, 13, 14] and not album["unpaired"]
    assert _pairs(album) == [(21, 11), (22, 12), (23, 13), (24, 14)]


def test_the_copy_with_more_songs_counts_then_the_one_with_more_filled_tags_whatever_the_order():
    short, whole = _files(10, "A", SONGS[:3], copy=1), _files(20, "B", copy=2)
    assert _ids(_one(short, whole, stored=True)["tracks"]) == _ids(_one(whole, short, stored=True)["tracks"]) == [21, 22, 23, 24]
    untagged = [{**track, "disc_number": None, "title": "Track 01" if track["track_number"] == 1 else track["title"]} for track in _files(10, "A", copy=1)]
    album = _one(untagged, whole, stored=True)
    assert _ids(album["tracks"]) == [21, 22, 23, 24] and _pairs(album) == [(11, 21), (12, 22), (13, 23), (14, 24)]


def test_a_song_only_the_other_copy_has_is_named_as_unpaired():
    album = _one(_files(10, "A", copy=1), _files(20, "B", (*SONGS[:2], ("Weir Overture", 97)), copy=2), stored=True)
    assert _ids(album["tracks"]) == [11, 12, 13, 14] and _ids(album["unpaired"]) == [23]


def test_songs_of_a_copy_numbered_otherwise_are_paired_by_title():
    album = _one(_files(10, "A", copy=1), _files(20, "B", copy=2, start=5), stored=True)
    assert _pairs(album) == [(25, 11), (26, 12), (27, 13), (28, 14)]


def test_files_of_no_copy_stay_beside_the_copy_kept():
    second_disc = _files(30, "Disc 2", (("Paper Harbour", 176), ("The Glass Weir", 219)), disc=2)
    album = _one(_files(10, "A", copy=1), _files(20, "B", copy=2), second_disc, stored=True)
    assert _ids(album["tracks"]) == [11, 12, 13, 14, 31, 32] and len(album["copies"]) == 4


def test_a_third_copy_the_stored_result_misses_is_folded_too():
    album = _one(_files(10, "A", copy=1), _files(20, "B", copy=2), _files(30, "C", disc=None), stored=True)
    assert len(album["tracks"]) == 4 and len(album["copies"]) == 8 and not album["unpaired"]


# Without a current stored result: from the files alone.

def test_two_folders_or_two_formats_are_copies_and_a_missing_disc_number_is_disc_1():
    for other in (_files(20, "B", disc=None), _files(20, "A", format="flac")):
        album = _one(_files(10, "A"), other)
        assert len(album["tracks"]) == 4 and len(album["copies"]) == 4 and not album["unpaired"]
    assert _ids(_one(_files(20, "B", disc=None), _files(10, "A"))["tracks"]) == [11, 12, 13, 14], "the one with disc numbers"


def test_when_one_song_differs_by_more_seconds_the_folder_still_counts_once():
    longer = tuple((title, seconds + 6 * (title == "Slow Ember")) for title, seconds in SONGS)
    for other in (_files(20, "B", longer, disc=None), _files(20, "A", longer, format="flac")):
        album = _one(_files(10, "A"), other)
        assert len(album["tracks"]) == 4 and len(album["copies"]) == 4 and not album["unpaired"]


def test_when_files_disagree_at_a_place_the_larger_folder_is_taken():
    other = (*SONGS[:2], ("Another Song", 100))
    album = _one(_files(10, "A", other), _files(20, "B"))
    assert _ids(album["tracks"]) == [21, 22, 23, 24] and _ids(album["unpaired"]) == [13]


def test_a_folder_with_garbled_titles_is_a_copy_when_every_length_agrees():
    garbled = tuple((f"{number:02d}.?? ({title[:3]})", seconds) for number, (title, seconds) in enumerate(SONGS, 1))
    album = _one(_files(10, "A"), _files(20, "B", garbled))
    assert _ids(album["tracks"]) == [11, 12, 13, 14] and len(album["copies"]) == 4
    other = tuple((title, seconds + 30 * (number == 0)) for number, (title, seconds) in enumerate(garbled))
    assert len(_one(_files(10, "A"), _files(20, "B", other))["tracks"]) == 8


def test_a_two_disc_album_held_twice_keeps_one_of_each_disc():
    second = (("Paper Harbour", 176), ("The Glass Weir", 219), ("Moth and Lamp", 243))
    longer = tuple((title, seconds + 9) for title, seconds in second)
    album = _one(_files(10, "A/CD1"), _files(20, "A/CD2", second, disc=2), _files(30, "B/CD1"), _files(40, "B/CD2", longer, disc=2))
    assert [(track["disc_number"], track["title"]) for track in album["tracks"]] == [
        *((1, title) for title, _seconds in SONGS), *((2, title) for title, _seconds in second)]
    assert len(album["copies"]) == 7


def test_two_discs_without_disc_numbers_or_two_editions_are_no_copies():
    second = (("Paper Harbour", 176), ("The Glass Weir", 219), ("Moth and Lamp", 243))
    shorter = (("Copper Tide", 202), ("Slow Ember", 304), ("Weir Overture", 97), ("Willow Stair", 189))
    for other in (second, shorter):
        assert len(_one(_files(10, "A", disc=None), _files(20, "B", other, disc=None))["tracks"]) == 4 + len(other)


def test_a_title_track_as_long_as_the_other_side_of_the_record_is_a_song():
    side = (("Paper Harbour", 640), ("The Glass Weir", 660))
    for number in (1, 3):
        title_track = [{**_files(90, "A")[0], "title": "Harbour", "track_number": number, "duration_seconds": 1290}]
        album = _one(_files(10, "A", side, start=1 if number == 3 else 2), title_track)
        assert len(album["tracks"]) == 3 and not album["unpaired"]
        named_a_copy = _one(_files(10, "A", side, start=1 if number == 3 else 2, copy=1), [{**title_track[0], "copy": 2}], stored=True)
        assert len(named_a_copy["tracks"]) == 3 and not named_a_copy["unpaired"]
    second_disc = [{**title_track[0], "folder": "A/CD 2", "disc_number": 2, "track_number": 1}]
    assert len(_one(_files(10, "A/CD 1", side), second_disc)["tracks"]) == 3


def test_a_file_of_the_whole_album_is_no_song_of_it():
    songs = tuple((title, seconds + 200) for title, seconds in SONGS)
    whole = {**_files(90, "A")[0], "title": "Harbour", "track_number": 9, "duration_seconds": sum(seconds for _title, seconds in songs)}
    album = _one(_files(10, "A", songs), [whole])
    assert len(album["tracks"]) == 4 and _ids(album["unpaired"]) == [91]
    held_twice = _one([*_files(10, "A", songs, copy=1), {**whole, "copy": 1}], [*_files(20, "B", songs, copy=2), {**whole, "id": 92, "copy": 2}], stored=True)
    assert _ids(held_twice["tracks"]) == [11, 12, 13, 14] and _ids(held_twice["unpaired"]) == [91, 92]
