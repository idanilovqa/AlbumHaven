"""What the matching run lists for its owner: names without a sure song, what each may be, and missing albums."""
import pytest

from music_app.services.lastfm_unmatched import can_be, missing_albums, unmatched_names
from music_app.services.scrobble_matching import LocalSong, Match, Play, PlayMatcher
from music_app.services.song_names import artist_key

T = 1_700_000_000


def _songs(*rows):
    return {number: LocalSong(id=number, album_id=album_id, artists=(artist,), title=title, album=album, number=number,
                              duration=200.0 + number)
            for number, (artist, title, album, album_id) in enumerate(rows, 1)}


def _lists(songs, plays, *, linked=None, related=None):
    plays = [Play(T + 1000 * number, *play) for number, play in enumerate(plays)]
    names = {}
    matched = [(names.setdefault((play.artist, play.title, play.album), len(names) + 1), play, match)
               for play, match in zip(plays, PlayMatcher(list(songs.values())).match_plays(plays))]
    keys = {name_id: artist_key(play.artist) for name_id, play, _match in matched}
    artists = {name: number for number, name in enumerate(dict.fromkeys(song.artists[0] for song in songs.values()), 1)}
    held = {artist_key(name): {number} for name, number in artists.items()}
    rows = unmatched_names(matched, songs, keys, {**held, **(linked or {})},
                           {song.id: artists[song.artists[0]] for song in songs.values()}, related or {})
    return {(row.artist, row.title, row.album): row for row in rows}, missing_albums(matched, songs, keys)


HELD = _songs(("Quiet Harbour", "Evening Lanterns", "Harbour Songs", 1), ("Quiet Harbour", "Salt Road", "Harbour Songs", 1),
              ("Other Band", "Paper Moonlight", "Elsewhere", 2))


def test_a_similar_title_of_the_artist_is_suggested():
    rows, _albums = _lists(HELD, [("Quiet Harbour", "Evening Lantern Parade", "")] * 2)
    [row] = rows.values()
    assert (row.section, row.reason, row.candidates, row.plays) == ("need", "similar_title", [1], 2)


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
