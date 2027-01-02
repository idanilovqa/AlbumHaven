"""What the matching run lists for its owner: names without a sure song, what each may be, and missing albums."""
import pytest

from music_app.services.lastfm_unmatched import _alike, can_be, missing_albums, unmatched_names
from music_app.services.scrobble_matching import LocalSong, Match, Play, PlayMatcher
from music_app.services.song_names import artist_key

T = 1_700_000_000


def _songs(*rows):
    return {number: LocalSong(id=number, album_id=album_id, artists=(artist,), title=title, album=album, number=number,
                              duration=200.0 + number)
            for number, (artist, title, album, album_id) in enumerate(rows, 1)}


def _lists(songs, plays, *, linked=None, related=None, lengths=None, apart=1000):
    plays = [Play(T + apart * number, *play) for number, play in enumerate(plays)]
    names = {}
    matched = [(names.setdefault((play.artist, play.title, play.album), len(names) + 1), play, match)
               for play, match in zip(plays, PlayMatcher(list(songs.values())).match_plays(plays))]
    keys = {name_id: artist_key(play.artist) for name_id, play, _match in matched}
    artists = {name: number for number, name in enumerate(dict.fromkeys(song.artists[0] for song in songs.values()), 1)}
    held = {artist_key(name): {number} for name, number in artists.items()}
    rows = unmatched_names(matched, songs, keys, {**held, **(linked or {})},
                           {song.id: artists[song.artists[0]] for song in songs.values()}, related or {}, lengths)
    return {(row.artist, row.title, row.album): row for row in rows}, missing_albums(matched, songs, keys)


HELD = _songs(("Quiet Harbour", "Evening Lanterns", "Harbour Songs", 1), ("Quiet Harbour", "Salt Road", "Harbour Songs", 1),
              ("Other Band", "Paper Moonlight", "Elsewhere", 2))


def test_a_similar_title_of_the_artist_is_suggested():
    rows, _albums = _lists(HELD, [("Quiet Harbour", "Evening Lantern Parade", "")] * 2)
    [row] = rows.values()
    assert (row.section, row.reason, row.candidates, row.plays) == ("need", "similar_title", [1], 2)


@pytest.mark.parametrize("held_title, played", [("The Courtyard", "The Boatyard"), ("Great Lantern", "Heart of Lantern")])
def test_a_title_that_only_shares_a_word_and_some_letters_is_not_suggested(held_title, played):
    held = _songs(("Quiet Harbour", held_title, "Harbour Songs", 1))
    rows, _albums = _lists(held, [("Quiet Harbour", played, "")])
    assert [(row.section, row.candidates) for row in rows.values()] == [("none", [])]


@pytest.mark.parametrize("held_title, held_album, played, album", [
    ("Evening Lanterns 2", "Harbour Songs", "Evening Lanterns 3", ""),
    ("Evening Lantern", "Harbour Songs: Part 2", "Evening Lanterns", "Harbour Songs: Part 3")])
def test_a_song_or_album_with_another_number_is_not_suggested(held_title, held_album, played, album):
    rows, _albums = _lists(_songs(("Quiet Harbour", held_title, held_album, 1)), [("Quiet Harbour", played, album)])
    assert [(row.section, row.candidates) for row in rows.values()] == [("none", [])]


@pytest.mark.parametrize("played, album, suggested", [
    ("Evening Lanterns", "Nowhere", []), ("Evening Lantern", "Nowhere", []), ("Evening Lantern", "Harbour Songs", [1]),
    ("Evening Lanterns", "", [1]), ("Opening Lanterns", "", []), ("Salt Rood", "", []), ("Closing Lanterns", "", []), ("Evening of Lanterns", "", [1]), ("Evening of Harbours", "", []), ("Evenink Lanterns", "", [1]), ("Evening Lanterns #2", "", [1])])
def test_a_song_is_suggested_for_a_title_like_its_own_and_only_on_the_album_the_play_names(played, album, suggested):
    assert _alike(HELD.values(), played, album, 2020) == (suggested, False)


@pytest.mark.parametrize("played, suggested", [("Lanterns VI (Evening Ascent 1) - live", [1]), ("Lanterns VII (Evening Ascent 2)", []),
                                                 ("Lanterns, Part 2 (Evening Ascent 1)", [1]), ("Lanterns, Part 3 - VI (Evening Ascent 1)", [])])
def test_a_numbered_part_is_suggested_for_its_own_number_only(played, suggested):
    held = _songs(("Quiet Harbour", "Lanterns, Part 2 - VI (Evening Ascent 1)", "Harbour Songs", 1))
    assert _alike(held.values(), played, "", 2020) == (suggested, False)


def test_a_song_the_named_album_does_not_hold_is_looked_for_on_the_artists_other_albums_and_said_so():
    held = {1: LocalSong(1, 1, ("Quiet Harbour",), "Evening Lanterns", "Harbour Songs", year=2004),
            2: LocalSong(2, 2, ("Quiet Harbour",), "Salt Road", "Pier", year=2003),
            3: LocalSong(3, 3, ("Quiet Harbour",), "Salt Road", "Later", year=2019)}
    assert _alike(held.values(), "Salt Road", "Harbour Songs (Special Edition CD 2)", 2010) == ([2], True)
    assert _alike(held.values(), "Salt Road", "Harbour Songs", 2020) == ([2, 3], True)
    assert _alike(held.values(), "Salt Road", "Barn", 2020) == ([], False)


def test_the_same_title_by_an_unrelated_artist_is_not_suggested():
    rows, _albums = _lists(HELD, [("Quiet Harbour", "Paper Moonlight", ""), ("Nobody Here", "Paper Moonlight", "")])
    assert [(row.section, row.reason, row.candidates) for row in rows.values()] == [
        ("none", "song_not_in_library", []), ("none", "artist_not_in_library", [])]


def test_an_artist_tied_by_a_single_play_is_no_source_of_suggestions():
    rows, _albums = _lists(HELD, [("Nobody Here", "Paper Moonlights", "")], linked={"nobody here": {2}})
    assert [row.section for row in rows.values()] == ["none"]


def test_the_same_title_by_the_artists_family_is_suggested():
    rows, _albums = _lists(HELD, [("Quiet Harbour", "Paper Moonlight", "")],
                           related={("quiet harbour", "Paper Moonlight"): [3]})
    [row] = rows.values()
    assert (row.section, row.reason, row.candidates) == ("need", "related_artist", [3])


def test_a_related_artists_song_on_another_album_than_the_played_one_is_not_suggested():
    rows, _albums = _lists(HELD, [("Quiet Harbour", "Paper Moonlight", "Somewhere")],
                           related={("quiet harbour", "Paper Moonlight"): [3]})
    assert [(row.section, row.candidates) for row in rows.values()] == [("none", [])]


def test_each_edition_is_its_own_row_with_the_version_it_counts_on():
    rows, albums = _lists(HELD, [("Quiet Harbour", "Salt Road", "Live at the Pier")] * 3
                          + [("Quiet Harbour", "Salt Road", "Live in the Barn")])
    assert {name[2]: (row.section, row.track_id, row.plays) for name, row in rows.items()} == {
        "Live at the Pier": ("version", 2, 3), "Live in the Barn": ("version", 2, 1)}
    assert {(album.album, album.songs, album.plays, album.counted) for album in albums} == {
        ("Live at the Pier", 1, 3, 3), ("Live in the Barn", 1, 1, 1)}


def test_an_album_the_library_has_is_not_missing_though_a_song_of_it_is():
    _rows, albums = _lists(HELD, [("Quiet Harbour", "Unknown Hymn", "Harbour Songs"), ("Nobody Here", "Tune", "Nowhere")])
    assert [(album.artist, album.album, album.counted) for album in albums] == [("Nobody Here", "Nowhere", 0)]


@pytest.mark.parametrize("played, title, fits", [
    ("Evening Lanterns (Radio Edit)", "Evening Lanterns", True), ("Evening Lanterns", "Evening Lantern", True),
    ("Evening Lanterns", "Salt Road", False), ("Road", "The Long and Winding Road to Nowhere", False), ("", "Salt", False)])
def test_only_a_song_with_a_fitting_title_can_be_chosen(played, title, fits):
    assert can_be(played, title) is fits


@pytest.mark.parametrize("length, section, song", [
    # Song 1 lasts 201 s. As long as Last.fm says: placed there. Not known, or another length: still a suggestion.
    (202, "length", 1), (None, "need", None), (240, "need", None)])
def test_the_one_similar_song_that_is_as_long_as_last_fm_says_is_the_played_one(length, section, song):
    rows, _albums = _lists(HELD, [("Quiet Harbour", "Evening Lantern Parade", "")] * 2, lengths={1: length})
    [row] = rows.values()
    assert (row.section, row.track_id, row.candidates) == (section, song, [1])


ALBUM = _songs(("Quiet Harbour", "First Light", "Harbour Songs", 1), ("Quiet Harbour", "Evening Lanterns", "Harbour Songs", 1),
               ("Quiet Harbour", "Salt Road", "Harbour Songs", 1))


@pytest.mark.parametrize("before, apart, length, section", [
    # Song 2 lasts 202 s. Between its neighbours and played through: placed. One sign alone, or a length on
    # Last.fm that is another song's: still a suggestion.
    (True, 202, None, "length"), (True, 1000, None, "length"), (False, 202, None, "length"),
    (False, 1000, None, "need"), (True, 202, 300, "need")])
def test_a_similar_name_heard_in_its_place_on_the_album_is_that_song(before, apart, length, section):
    plays = [("Quiet Harbour", "First Light", "")] * before + [
        ("Quiet Harbour", "Evening Lantern Parade", ""), ("Quiet Harbour", "Salt Road", "")]
    rows, _albums = _lists(ALBUM, plays, lengths={1 + before: length}, apart=apart)
    [row] = rows.values()
    assert (row.section, row.track_id) == (section, 2 if section == "length" else None)


@pytest.mark.parametrize("length, year, suggested", [
    # Song 3 lasts 203 s and came out in 2001; the plays are of 2023.
    (None, 2001, [3]), (205, 2001, [3]), (260, 2001, []), (205, 2030, [])])
def test_a_related_artists_song_of_the_title_is_suggested_without_an_album_only_when_year_and_length_fit(
        length, year, suggested):
    from dataclasses import replace

    held = {**HELD, 3: replace(HELD[3], year=year)}
    rows, _albums = _lists(held, [("Quiet Harbour", "Paper Moonlight", "")],
                           related={("quiet harbour", "Paper Moonlight"): [3]}, lengths={1: length})
    [row] = rows.values()
    assert (row.section, row.candidates) == ("need" if suggested else "none", suggested)
