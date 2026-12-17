"""The folder rule of album separation: which folders of one tag album become separate albums.

Folders with the same album artist and album tags separate only when the same disc and track number holds
different songs and they share no song title (generic titles ignored). Nested folders, parts of one album folder,
names that differ only by CD, Part or Bonus, and shared songs keep them together. Interleaving numbers and
different discs stay one album; the same songs twice are one album with a duplicate copy.
"""
from __future__ import annotations

from music_app.services.album_separation import folder_separation_parts


def _tracks(folder: str, titles: list[str], *, disc: int | None = None, start: int = 1) -> list[dict[str, object]]:
    return [{"folder": folder, "disc_number": disc, "track_number": start + index, "title": title}
            for index, title in enumerate(titles)]


def test_same_positions_holding_different_songs_separate_the_folders():
    tampa = _tracks("Band/Millenium (Tampa)", [f"Tampa song {n}" for n in range(1, 10)])
    polish = _tracks("Band/Millenium (Polish)", [f"Polish song {n}" for n in range(1, 11)])
    assert folder_separation_parts(tampa + polish) == [["Band/Millenium (Polish)"], ["Band/Millenium (Tampa)"]]


def test_interleaving_track_numbers_stay_one_album():
    odd = [{"folder": "Band/Album a", "disc_number": None, "track_number": n, "title": f"Song {n}"} for n in (1, 3, 5)]
    even = [{"folder": "Band/Album b", "disc_number": None, "track_number": n, "title": f"Song {n}"} for n in (2, 4, 6)]
    assert folder_separation_parts(odd + even) == [["Band/Album a", "Band/Album b"]]


def test_different_discs_stay_one_album():
    one = _tracks("Band/Album first", ["A", "B", "C"], disc=1)
    two = _tracks("Band/Album second", ["D", "E", "F"], disc=2)
    assert folder_separation_parts(one + two) == [["Band/Album first", "Band/Album second"]]


def test_the_same_songs_twice_stay_one_album_for_the_duplicate_check():
    songs = ["Alpha", "Beta", "Gamma"]
    parts = folder_separation_parts(_tracks("Band/Album", songs) + _tracks("Incoming/Album [FLAC]", songs))
    assert parts == [["Band/Album", "Incoming/Album [FLAC]"]]


def test_one_shared_song_title_keeps_clashing_folders_together():
    first = _tracks("Band/Album v1", ["Alpha", "Beta", "Gamma"])
    second = _tracks("Band/Album v2", ["Delta", "Beta (Live)", "Gamma"])
    assert folder_separation_parts(first + second) == [["Band/Album v1", "Band/Album v2"]]


def test_generic_titles_are_not_a_shared_song():
    first = _tracks("Band/Album one", ["Intro", "Alpha", "Beta"])
    second = _tracks("Band/Album two", ["Intro", "Gamma", "Delta"])
    assert folder_separation_parts(first + second) == [["Band/Album one"], ["Band/Album two"]]


def test_nested_folders_stay_one_album():
    outer = _tracks("Band/Album", ["Alpha", "Beta"])
    inner = _tracks("Band/Album/Extras", ["Gamma", "Delta"])
    assert folder_separation_parts(outer + inner) == [["Band/Album", "Band/Album/Extras"]]


def test_disc_part_and_bonus_folders_of_one_album_folder_stay_one_album():
    for names in (("CD1", "CD2"), ("Disc 1", "Disc 2"), ("Part I", "Part II"), ("Album CD 1", "Album CD 2"),
                  ("Album", "Album (Bonus)"), ("Album", "Album - Bonus Tracks")):
        tracks = _tracks(f"Band/Album/{names[0]}", ["Alpha", "Beta"]) + _tracks(f"Band/Album/{names[1]}", ["Gamma", "Delta"])
        assert folder_separation_parts(tracks) == [sorted(f"Band/Album/{name}" for name in names)], names


def test_a_third_folder_joins_only_a_part_it_does_not_clash_with():
    tampa = _tracks("Band/Tampa", ["T1", "T2", "T3"])
    polish = _tracks("Band/Polish", ["P1", "P2", "P3"])
    bonus = [{"folder": "Band/Polish extra", "disc_number": None, "track_number": 4, "title": "P4"}]
    # Folders are taken in path order; each joins the first part it doesn't clash with.
    assert folder_separation_parts(tampa + polish + bonus) == [["Band/Polish", "Band/Polish extra"], ["Band/Tampa"]]


def test_one_folder_or_unnumbered_tracks_never_separate():
    assert folder_separation_parts(_tracks("Band/Album", ["A", "B"])) == [["Band/Album"]]
    unnumbered = [{"folder": folder, "disc_number": None, "track_number": None, "title": title}
                  for folder, title in (("Band/x", "A"), ("Band/y", "B"))]
    assert folder_separation_parts(unnumbered) == [["Band/x", "Band/y"]]
    assert folder_separation_parts([]) == []


def test_the_decision_reads_only_the_given_tracks_once():
    class Counting(list):
        iterations = 0

        def __iter__(self):
            Counting.iterations += 1
            return super().__iter__()

    tracks = Counting(_tracks("Band/a", [f"A{n}" for n in range(1, 400)]) + _tracks("Band/b", [f"B{n}" for n in range(1, 400)]))
    assert folder_separation_parts(tracks) == [["Band/a"], ["Band/b"]]
    assert Counting.iterations == 1
