"""The folder rule of album separation: which folders of one tag album become separate albums.

Folders with the same album artist and album tags separate only when the same disc and track number holds
different songs and they share no song title (generic titles ignored). Nested folders, parts of one album folder,
names that differ only by CD, Part or Bonus, and shared songs keep them together. Interleaving numbers and
different discs stay one album; the same songs twice are one album with a duplicate copy.
"""
from __future__ import annotations

import pytest

from music_app.services.album_separation import folder_separation_parts


def _tracks(folder: str, titles: list[str], *, disc: int | None = None, start: int = 1) -> list[dict[str, object]]:
    return [{"folder": folder, "disc_number": disc, "track_number": start + index, "title": title}
            for index, title in enumerate(titles)]


def test_same_positions_holding_different_songs_separate_the_folders():
    tampa = _tracks("Band/Solenium (Tampa)", [f"Tampa song {n}" for n in range(1, 10)])
    polish = _tracks("Band/Solenium (Polish)", [f"Polish song {n}" for n in range(1, 11)])
    assert folder_separation_parts(tampa + polish) == [["Band/Solenium (Polish)"], ["Band/Solenium (Tampa)"]]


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


from music_app.services.album_separation import album_in_multiple_folders  # noqa: E402


# One album whose tracks sit in folders that are not one album folder is
# "Album in multiple folders", which Combine joins. Disc, part and bonus folders of one album folder, and nested
# folders, are one album folder; an album the folder rule separates is several albums, not one in several folders.
def test_one_album_in_two_unrelated_folders_is_in_multiple_folders():
    odd = [{"folder": "Band/Album a", "disc_number": None, "track_number": n, "title": f"Song {n}"} for n in (1, 3, 5)]
    even = [{"folder": "Other/Album b", "disc_number": None, "track_number": n, "title": f"Song {n}"} for n in (2, 4, 6)]
    assert album_in_multiple_folders(odd + even) is True
    disc_two = _tracks("Elsewhere/Album second", ["D", "E"], disc=2)
    assert album_in_multiple_folders(_tracks("Band/Album first", ["A", "B"], disc=1) + disc_two) is True


def test_one_album_folder_with_its_disc_or_nested_folders_is_not_in_multiple_folders():
    assert album_in_multiple_folders(_tracks("Band/Album", ["A", "B"])) is False
    assert album_in_multiple_folders(_tracks("Band/Album", ["A"]) + _tracks("Band/Album/Extras", ["B"])) is False
    for names in (("CD1", "CD2"), ("Album", "Album (Bonus)")):
        tracks = _tracks(f"Band/Album/{names[0]}", ["A", "B"]) + _tracks(f"Band/Album/{names[1]}", ["C", "D"])
        assert album_in_multiple_folders(tracks) is False, names


def test_an_album_the_folder_rule_separates_is_not_in_multiple_folders():
    tampa = _tracks("Band/Solenium (Tampa)", [f"Tampa song {n}" for n in range(1, 10)])
    polish = _tracks("Band/Solenium (Polish)", [f"Polish song {n}" for n in range(1, 11)])
    assert album_in_multiple_folders(tampa + polish) is False


def test_album_folder_groups_join_disc_and_nested_folders_and_list_unrelated_ones_apart():
    from music_app.services.album_separation import album_folder_groups

    tracks = (_tracks("Band/Album/CD1", ["A"], disc=1) + _tracks("Band/Album/CD2", ["B"], disc=2)
              + _tracks("Other/Album", ["C"], disc=3))
    assert album_folder_groups(tracks) == [["Band/Album/CD1", "Band/Album/CD2"], ["Other/Album"]]
    tampa = _tracks("Band/Solenium (Tampa)", [f"Tampa song {n}" for n in range(1, 10)])
    polish = _tracks("Band/Solenium (Polish)", [f"Polish song {n}" for n in range(1, 11)])
    assert album_folder_groups(tampa + polish) == []


def test_sibling_folders_starting_with_a_disc_number_are_parts_of_one_album_folder():
    """A bonus disc's folder carries its own subtitle ("CD2 - Nine Nights After"): siblings whose names both start
    with a CD, Disc or Disk number are the discs of their parent album folder, whatever follows the number."""
    from music_app.services.album_separation import album_folder_groups

    for names in (("CD1 - Ten Floors Below", "CD2 - Nine Nights After"), ("Disc 1 - Main", "Disc 2 - Extras"),
                  ("CD1", "CD2 (Live)"), ("Disk 1", "Disk 2 - Demos")):
        main = _tracks(f"Band/Ten Floors Below/{names[0]}", ["Alpha", "Beta"], disc=1)
        bonus = _tracks(f"Band/Ten Floors Below/{names[1]}", ["Gamma", "Delta"], disc=2)
        folders = sorted(f"Band/Ten Floors Below/{name}" for name in names)
        assert folder_separation_parts(main + bonus) == [folders], names
        assert album_folder_groups(main + bonus) == [folders], names
        assert album_in_multiple_folders(main + bonus) is False, names
    # The same disc number twice, or a name that only contains "cd", says nothing: the songs' own discs do.
    for names in (("CD1 - Ten Floors Below", "CD1 - Nine Nights After"), ("Ten Floors Below", "CDs I Own")):
        first = _tracks(f"Band/Ten Floors Below/{names[0]}", ["Alpha", "Beta"])[:1]
        second = _tracks(f"Band/Ten Floors Below/{names[1]}", ["Alpha", "Beta"])[1:]
        assert album_in_multiple_folders(first + second) is True, names
        assert album_in_multiple_folders([*first, {**second[0], "disc_number": 2}]) is False, names
    # Under different parents they are different album folders.
    tracks = _tracks("Band/Ten Floors Below/CD1 - Main", ["Alpha"], disc=1) + _tracks("Band/Other/CD2 - Bonus", ["Gamma"], disc=2)
    assert album_in_multiple_folders(tracks) is True


@pytest.mark.parametrize("names", [
    ("Harbour Songs (CD1) - The Quiet Years", "Harbour Songs (CD2) - The Quiet Years"),
    ("(Disc 1) Ebb", "(Disc 2) Flow"), ("Disc One", "Disc Two"), ("Act One", "Act Two"), ("(one)", "(two)"),
    ("1", "2"), ("2016 - CD 1 Harbour Songs", "2016 - CD 2 Night Ferry"), ("CD#1-Harbour Songs", "CD#2-Ferry (1863)"),
    ("001 CD 1. Harbour Songs - 2003", "002 CD 2. Suites & Bonus Tracks - 2003"),
    ("Harbour Songs 1988-2006 CD1 - Singles - 2006", "Harbour Songs 1988-2006 CD3 - Rarities - 2006"),
    ("2007 Harbour  Live CD1(160-224kbs)", "2007 Harbour  Live CD2 (160-224kbs)"),
    ("Harbour Songs CD1 (2008)", "Harbour Songs CD2 (2008)"), ("CD", "DVD"), ("A", "B"),
    ("01 Harbour Songs", "02 Ferry Songs [Bonus EP]"), ("1 - Ebb", "2 - Flow"), ("Harbour, Volume I", "Ferry, Vol. 2"),
    ("I отделение", "II отделение"), ("Часть 1 - Волна", "Часть 2 - Прибой"), ("Первый диск", "Второй диск"),
    ("Песни (Часть первая)", "Песни (Часть вторая)"), ("Disco uno", "Disco dos"), ("Primera parte", "Segunda parte"),
    ("Acto I", "Acto II"), ("First Act", "Second Act"),
])
def test_sibling_folders_naming_different_discs_anywhere_are_one_album_folder(names):
    from music_app.services.album_separation import album_folder_groups

    # The same numbers in both, and one song on both: the folder rule keeps one album, and only the names tell.
    tracks = [track for name, song in zip(names, "XY") for track in _tracks(
        f"Band/Set/{name}", ["Overture at Sea", f"{song} one", f"{song} two"])]
    assert len(album_folder_groups(tracks)) == 1, names
    # Under other parents a disc folder may hold the whole album.
    apart = [{**track, "folder": track["folder"].replace("Set", "Other") if track["folder"].endswith(names[1])
              else track["folder"]} for track in tracks]
    assert len(album_folder_groups(apart)) == 2, names


@pytest.mark.parametrize("names", [
    ("2004 - Harbour Songs", "2005 - Harbour Songs"), ("Harbour Songs", "Harbour Songs (2 CD)"),
    ("Harbour Songs (1 CD)", "Harbour Songs (2 CD)"), ("Harbour Songs, Part II", "2016 - Harbour Songs Part 2"),
    ("Score", "Expanded Score"), ("CD1 - Harbour Songs", "Disc 1 - Harbour Songs"), ("CD", "LP"),
    ("Harbour Songs", "Harbour Songs [320]"),
])
def test_sibling_folders_that_do_not_name_two_discs_stay_two_album_folders(names):
    from music_app.services.album_separation import album_folder_groups

    tracks = [track for name in names for track in _tracks(f"Band/Set/{name}", ["Overture at Sea", "Tide"])]
    assert len(album_folder_groups(tracks)) == 2, names


def test_sibling_folders_whose_songs_carry_different_discs_are_one_album_folder():
    from music_app.services.album_separation import album_folder_groups

    ebb = _tracks("Band/2004 - Ebb", ["Alpha", "Beta"], disc=1)
    flow = _tracks("Band/2004 - Flow", ["Gamma", "Delta"], disc=2)
    assert album_folder_groups(ebb + flow) == [["Band/2004 - Ebb", "Band/2004 - Flow"]]
    # Songs of one disc in both are not two discs.
    assert len(album_folder_groups(ebb + _tracks("Band/2004 - Flow", ["Alpha"], disc=1) + flow)) == 2


def test_why_a_folder_outside_the_album_folder_stays_where_it_is():
    from music_app.services.album_separation import (
        FOLDER_HOLDS_COPIES, FOLDER_IS_A_DISC, FOLDER_PLACE_TAKEN, why_folder_stays)

    home = _tracks("Ebb", ["Alpha", "Beta"])
    rest = [{**track, "track_number": track["track_number"] + 2} for track in _tracks("Other/Ebb", ["Gamma", "Delta"])]
    assert why_folder_stays(home, rest) is None
    assert why_folder_stays(home, [*rest, {**rest[0], "track_number": 9, "title": "ALPHA"}]) == FOLDER_HOLDS_COPIES
    assert why_folder_stays(home, _tracks("Other/Ebb", ["Gamma"], disc=2)) == FOLDER_IS_A_DISC
    assert why_folder_stays(home, _tracks("Other/Ebb", ["Gamma"])) == FOLDER_PLACE_TAKEN
    assert why_folder_stays(home, [rest[0], {**rest[1], "track_number": 3}]) == FOLDER_PLACE_TAKEN, "two at one place"


def test_sibling_edition_folders_whose_numbers_hold_other_songs_separate_even_sharing_songs():
    original = _tracks("Composer/1969 - Score/1996 - Original Edition", ["Opening", "Theme", "March", "Finale"])
    extended = _tracks("Composer/1969 - Score/2001 - Extended Edition",
                       ["Opening", "Prelude", "Theme (Short)", "Interlude", "March", "Finale"])
    assert folder_separation_parts(original + extended) == [["Composer/1969 - Score/1996 - Original Edition"],
                                                            ["Composer/1969 - Score/2001 - Extended Edition"]]


def test_sibling_edition_folders_holding_the_same_songs_stay_one_album_for_the_duplicate_check():
    songs = ["Opening", "Theme", "March"]
    parts = folder_separation_parts(_tracks("Composer/Score/Original Edition", songs)
                                    + _tracks("Composer/Score/Remastered Edition", songs))
    assert parts == [["Composer/Score/Original Edition", "Composer/Score/Remastered Edition"]]


def test_edition_folders_under_different_parents_follow_the_shared_song_rule():
    first = _tracks("Composer/Score/Original Edition", ["Opening", "Theme", "March"])
    second = _tracks("Incoming/Score/Extended Edition", ["Opening", "Prelude", "Theme"])
    assert folder_separation_parts(first + second) == [["Composer/Score/Original Edition",
                                                        "Incoming/Score/Extended Edition"]]


def test_folders_named_for_two_releases_separate_even_under_different_parents_and_sharing_songs():
    album = _tracks("Band/Albums/1994 - Sky Road (2017, North Press)",
                    ["Sky Road", "Sand House", "Night Tram", "Love, Friends", "Song 5"])
    single = _tracks("Band/Singles, EPs/1994 - Sky Road (1994, Old Press)",
                     ["Sky Road", "Sand House", "Love, Friends", "Sky Road (Version)"])
    assert folder_separation_parts(album + single) == [["Band/Albums/1994 - Sky Road (2017, North Press)"],
                                                       ["Band/Singles, EPs/1994 - Sky Road (1994, Old Press)"]]


def test_folders_named_for_two_releases_holding_the_same_songs_stay_one_album_for_the_duplicate_check():
    songs = ["Sky Road", "Sand House"]
    parts = folder_separation_parts(_tracks("Band/Albums/Sky Road (2017, North Press)", songs)
                                    + _tracks("Band/Copies/Sky Road (1994, Old Press)", songs))
    assert parts == [["Band/Albums/Sky Road (2017, North Press)", "Band/Copies/Sky Road (1994, Old Press)"]]


def _timed(folder: str, songs: list[tuple[str, float]]) -> list[dict[str, object]]:
    return [{"folder": folder, "disc_number": None, "track_number": index + 1, "title": title,
             "duration_seconds": seconds} for index, (title, seconds) in enumerate(songs)]


def test_the_same_songs_twice_under_other_titles_stay_one_album_when_every_length_agrees():
    lengths = [212.0, 187.4, 301.0, 254.9, 199.0]
    plain = _timed("Band/Glass Weir", [(f"Song {n}", seconds) for n, seconds in enumerate(lengths, 1)])
    numbered = _timed("Incoming/Glass Weir (Live Copy)", [
        (f"{n:02d}.Song {n} (Marta Orrin, guitar)", seconds + 1.5) for n, seconds in enumerate(lengths, 1)])
    assert folder_separation_parts(plain + numbered) == [["Band/Glass Weir", "Incoming/Glass Weir (Live Copy)"]]


def test_a_real_clash_with_different_lengths_still_separates():
    first = _timed("Band/Copper Fen (One)", [(f"North {n}", 200.0 + n) for n in range(1, 6)])
    second = _timed("Band/Copper Fen (Two)", [(f"South {n}", 260.0 + n) for n in range(1, 6)])
    assert folder_separation_parts(first + second) == [["Band/Copper Fen (One)"], ["Band/Copper Fen (Two)"]]


def test_a_leading_track_number_in_a_title_is_not_part_of_the_song():
    first = _tracks("Band/Low Meridian a", ["Alpha", "Beta", "Gamma"])
    second = _tracks("Band/Low Meridian b", ["01.Delta", "02 - Epsilon", "03. Gamma"])
    assert folder_separation_parts(first + second) == [["Band/Low Meridian a", "Band/Low Meridian b"]], (
        "the shared song Gamma keeps them together once its number is dropped")


def test_edition_folders_with_equal_lengths_at_clashing_positions_still_separate():
    original = _timed("Band/2011 - Original Edition", [(f"Old {n}", 200.0 + n) for n in range(1, 5)])
    extended = _timed("Band/2014 - Extended Edition", [(f"New {n}", 200.0 + n) for n in range(1, 5)])
    assert folder_separation_parts(original + extended) == [
        ["Band/2011 - Original Edition"], ["Band/2014 - Extended Edition"]]


def test_a_bonus_disc_folder_with_a_subtitle_joins_its_album_folder():
    album = _tracks("Band/Harbor Lights", [f"Song {n}" for n in range(1, 13)])
    bonus = _tracks("Band/bonus disk (live at Tidal Hall)", [f"Live {n}" for n in range(1, 6)])
    marked = _tracks("Band/Harbor Lights - Bonus CD (Demos)", [f"Demo {n}" for n in range(1, 6)])
    assert folder_separation_parts(album + bonus) == [["Band/Harbor Lights", "Band/bonus disk (live at Tidal Hall)"]]
    assert folder_separation_parts(album + marked) == [["Band/Harbor Lights", "Band/Harbor Lights - Bonus CD (Demos)"]]


def test_numbered_volume_folders_with_subtitles_are_parts_of_one_album_folder():
    volumes = [_tracks(f"Band/Collected Letters/vol.{n} {1800 + 10 * n} - {1809 + 10 * n}",
                       [f"Letter {n}-{k}" for k in range(1, 6)]) for n in (1, 2, 3)]
    assert folder_separation_parts([track for volume in volumes for track in volume]) == [
        [f"Band/Collected Letters/vol.{n} {1800 + 10 * n} - {1809 + 10 * n}" for n in (1, 2, 3)]]


def test_the_same_volume_number_twice_is_not_two_parts_of_one_folder():
    first = _tracks("Band/Collected Letters/vol.1 First Print", [f"Letter {k}" for k in range(1, 4)])
    second = _tracks("Band/Collected Letters/vol.1 Other Print", [f"Note {k}" for k in range(1, 4)])
    assert folder_separation_parts(first + second) == [
        ["Band/Collected Letters/vol.1 First Print"], ["Band/Collected Letters/vol.1 Other Print"]]
