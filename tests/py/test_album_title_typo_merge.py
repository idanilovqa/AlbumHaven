"""One album whose files spell its title two ways in one folder is one album.

In one album folder, the files of two album titles that differ by one letter (one added, dropped, changed or
two swapped), with the same album artist, edition and year and no disc and track number in common, are one album
under the title most of its files carry. Titles of under six letters, or with any position in common, stay two
albums. Decided from the tags in one folder alone.
"""
from __future__ import annotations

from music_app.services.library import build_albums_from_file_cache

FOLDER = r"D:\Music\Downloads\Singer One - 1993 - Gospel Of Poets"


def _cache(*groups, folder=FOLDER, artist="Singer One", year=1993):
    cache = {}
    for album, numbers, *rest in groups:
        for number in numbers:
            path = rf"{folder}\{number:02d}. {album} Song {number}.mp3"
            cache[path] = {"path": path, "title": f"Song {number}", "track_number": number, "disc_number": None,
                           "artist": artist, "album_artist": rest[0] if rest else artist, "album": album,
                           "edition": "", "year": year, "duration_seconds": 200}
    return cache


def _albums(cache):
    return {album.name: sorted(track.track_number for track in album.tracks)
            for album in build_albums_from_file_cache(cache)}


def test_a_one_letter_title_typo_in_one_folder_is_the_same_album():
    assert _albums(_cache(("Gospel Of Poets", range(3, 13)), ("Gospel Of Peots", (1, 2)))) == {
        "Gospel Of Poets": list(range(1, 13))}


def test_a_dropped_letter_is_the_same_album_and_the_majority_title_wins():
    assert _albums(_cache(("Gospel Of Poet", (1, 2, 3)), ("Gospel Of Poets", range(4, 9)))) == {
        "Gospel Of Poets": list(range(1, 9))}


def test_titles_sharing_a_track_number_stay_two_albums():
    assert _albums(_cache(("Gospel Of Poets", range(1, 11)), ("Gospel Of Peots", (2, 11)))) == {
        "Gospel Of Poets": list(range(1, 11)), "Gospel Of Peots": [2, 11]}


def test_titles_further_apart_stay_two_albums():
    assert _albums(_cache(("Gospel Of Poets", range(3, 13)), ("Gospel Of Pilots", (1, 2)))) == {
        "Gospel Of Poets": list(range(3, 13)), "Gospel Of Pilots": [1, 2]}


def test_short_titles_stay_two_albums():
    assert _albums(_cache(("Tides", range(3, 9)), ("Tide", (1, 2)))) == {
        "Tides": list(range(3, 9)), "Tide": [1, 2]}


def test_another_album_artist_stays_its_own_album():
    assert _albums(_cache(("Gospel Of Poets", range(3, 13)), ("Gospel Of Peots", (1, 2), "Singer Two"))) == {
        "Gospel Of Poets": list(range(3, 13)), "Gospel Of Peots": [1, 2]}


def test_other_folders_never_join():
    cache = {**_cache(("Gospel Of Poets", range(3, 13))),
             **_cache(("Gospel Of Peots", (1, 2)), folder=r"D:\Music\Elsewhere\Gospel")}
    assert _albums(cache) == {"Gospel Of Poets": list(range(3, 13)), "Gospel Of Peots": [1, 2]}


import pytest  # noqa: E402


@pytest.mark.parametrize("larger, smaller", [
    ("Harbour Lights", "Harbour Lights2"),        # a number added: the second album of that name
    ("Ремиксы", "Ремиксы2"),                      # FTC-TAGS-065, -066, -067: four of nine tracks split off
    ("Harbour Lights2", "Harbour Lights3"),       # one number for another
    ("Harbour Vol. 1", "Harbour Vol. 2"),
    ("Harbour Lights 12", "Harbour Lights 21"),   # two digits swapped
    ("Harbour Lights II", "Harbour Lights III"),  # roman numerals
    ("Harbour Lights IV", "Harbour Lights VI"),
    ("Harbour Lights V", "Harbour Lights X"),
])
def test_titles_that_differ_by_a_number_stay_two_albums(larger, smaller):
    """A number in a title counts albums or parts: it is never a typo, so a part's number is never merged away
    (a split of four tracks into "Title2" stays a split when its folder is built again)."""
    assert _albums(_cache((larger, range(5, 10)), (smaller, (1, 2, 3, 4)))) == {
        larger: list(range(5, 10)), smaller: [1, 2, 3, 4]}


def test_a_letter_typo_beside_a_number_is_still_the_same_album():
    assert _albums(_cache(("Harbour Lights 2", range(3, 13)), ("Harbuor Lights 2", (1, 2)))) == {
        "Harbour Lights 2": list(range(1, 13))}


def test_a_word_of_roman_letters_that_is_no_numeral_can_still_be_a_typo():
    assert _albums(_cache(("Harbour Civic", range(3, 13)), ("Harbour Civil", (1, 2)))) == {
        "Harbour Civic": list(range(1, 13))}


@pytest.mark.parametrize("set_by_user", ["Gospel Of Peots", "Gospel Of Poets"])
def test_a_title_a_user_set_in_edit_tags_is_never_joined_by_the_typo_rule(set_by_user):
    """A split the user saved stays a split when its folder is built again, whichever side they titled."""
    from music_app.services.album_title_typos import titles_set_by_user
    from music_app.services.user_titled_albums import title_identity

    cache = _cache(("Gospel Of Poets", range(3, 13)), ("Gospel Of Peots", (1, 2)))
    token = titles_set_by_user.set(frozenset({title_identity({"album_artist": "Singer One", "album": set_by_user})}))
    try:
        assert _albums(cache) == {"Gospel Of Poets": list(range(3, 13)), "Gospel Of Peots": [1, 2]}
    finally:
        titles_set_by_user.reset(token)
    assert _albums(cache) == {"Gospel Of Poets": list(range(1, 13))}, "outside that build the rule is unchanged"


def test_another_artists_title_set_by_a_user_keeps_nothing_apart():
    from music_app.services.album_title_typos import titles_set_by_user
    from music_app.services.user_titled_albums import title_identity

    token = titles_set_by_user.set(frozenset({title_identity({"album_artist": "Singer Two", "album": "Gospel Of Peots"})}))
    try:
        assert _albums(_cache(("Gospel Of Poets", range(3, 13)), ("Gospel Of Peots", (1, 2)))) == {
            "Gospel Of Poets": list(range(1, 13))}
    finally:
        titles_set_by_user.reset(token)


def _numbered_folder(albums):
    """One folder of numbered albums of twelve files; every fiftieth has two more files under a misspelt title."""
    def files(title, numbers):
        return [{"album_artist": "Singer One", "album": title, "year": 1993, "track_number": number} for number in numbers]

    buckets = {}
    for index in range(albums):
        buckets[(FOLDER, f"numbered album {index}", "")] = files(f"numbered album {index}", range(3, 15))
        if index % 50 == 0:
            buckets[(FOLDER, f"numbered albun {index}", "")] = files(f"numbered albun {index}", (1, 2))
    return buckets


def test_a_folder_of_numbered_albums_compares_titles_in_step_with_its_size(monkeypatch):
    """Titles that differ by a digit are never typos, so they are not compared at all: the comparisons grow with
    the folder, and the misspelt titles among them still join."""
    from music_app.services import album_title_typos

    compared = {}
    for albums in (1_500, 3_000):
        calls = []
        one_edit_apart = album_title_typos._one_edit_apart
        monkeypatch.setattr(album_title_typos, "_one_edit_apart",
                            lambda left, right, real=one_edit_apart: calls.append(1) or real(left, right))
        buckets = _numbered_folder(albums)
        album_title_typos.join_title_typos(buckets, artist_key=lambda name: str(name).casefold(),
                                            number=lambda value: int(value) if value else None)
        monkeypatch.undo()
        compared[albums] = len(calls)
        assert len(buckets) == albums, "every misspelt title joined its album"
        assert all(len(buckets[(FOLDER, f"numbered album {index}", "")]) == (14 if index % 50 == 0 else 12)
                   for index in range(albums))
    assert compared == {1_500: 60, 3_000: 120}, "each misspelt title and its album, once from either side"


def test_titles_found_by_key_are_those_comparing_every_pair_finds():
    from itertools import permutations

    from music_app.services.album_title_typos import _numbering_apart, _one_edit_apart, _typo_candidates

    titles = ["gospel of poets", "gospel of peots", "gospel of poet", "gospel of pilots", "gospel of poets 2",
              "gospel of poets 3", "gospel of poets2", "gospel of peots 2", "gospel 1 of poets", "gospel 1 fo poets",
              "gospel 12 of poets", "gospel 21 of poets", "gospel of poets ii", "gospel of poets iii",
              "gospel of poets vi", "gospel of poets iv", "gospel of poets mix", "gospel of poets mxi",
              "gospel of poets 1a", "gospel of poets a1", "gospell of poets", "gosspel of poets", "gospel  of poets",
              "9ospel of poets", "gospel of poets!", "٣ gospel of poets", "٤ gospel of poets",
              *(f"numbered album {index}" for index in range(120)), "numbered albun 7", "numbered albu 7",
              "numbered album x", "numbered album y", "nubmered album 7"]
    every_pair = {title: set() for title in titles}
    for left, right in permutations(titles, 2):
        if _one_edit_apart(left, right) and not _numbering_apart(left, right):
            every_pair[left].add(right)
    assert sum(map(len, every_pair.values())) > 20, "the titles hold typos to find"
    assert _typo_candidates(titles) == every_pair
