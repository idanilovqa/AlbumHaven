"""Finding one song on Last.fm that its artist's list does not hold. All names are invented."""
import pytest

from music_app.services.lastfm_song_search import RemoteSong, find_by_album, find_song, names_in_path, same_work
from music_app.services.song_identity import stands_for_many


class _Lastfm:
    def __init__(self, *songs):
        self.songs = [RemoteSong(*song) for song in songs]
        self.asked = []

    def read(self, artist, title):
        self.asked.append((artist, title))
        return next((song for song in self.songs
                     if (song.artist.lower(), song.title.lower()) == (artist.lower(), title.lower())), None)

    def search(self, words, artist):
        self.asked.append(("search", words, artist))
        return [RemoteSong(song.artist, song.title, 0, 5) for song in self.songs]


def _find(lastfm, artist, *titles):
    found = find_song([artist], titles, lastfm.read, lastfm.search)
    return found and (found.artist, found.title, found.plays)


def test_a_song_below_the_lists_end_is_one_request():
    lastfm = _Lastfm(("Quiet Harbour", "Evening Lanterns", 12))
    assert _find(lastfm, "Quiet  Harbour", "Evening Lanterns") == ("Quiet Harbour", "Evening Lanterns", 12)
    assert len(lastfm.asked) == 1


@pytest.mark.parametrize("artist, title, listed", [
    # A joint credit: one of its artists, or the same artists written in another way.
    ("Anna Lindqvist, Harbour Chamber Orchestra", "Suite No. 2 in G Minor: III. Finale",
     ("Harbour Chamber Orchestra", "Suite No. 2 in G minor: III. Finale", 9)),
    ("Quiet Harbour + Tide & Co", "Paper Moonlight", ("Quiet Harbour feat. Tide & Co", "Paper Moonlight", 9)),
    # The composer before the performer.
    ("Anna Lindqvist / Harbour Orchestra", "Evening Lanterns", ("Composer (Anna Lindqvist)", "Evening Lanterns", 9)),
    # A misspelled title, and one that leaves out the work's name.
    ("Quiet Harbour", "Evenning Lanterns", ("Quiet Harbour", "Evening Lanterns", 9)),
    ("Quiet Harbour", "Harbour Passion, HP 4: Evening Lanterns Burning", ("Quiet Harbour", "Evening Lanterns Burning", 9)),
])
def test_another_credit_or_spelling_is_found_by_the_search(artist, title, listed):
    assert _find(_Lastfm(listed), artist, title) == listed


@pytest.mark.parametrize("listed", [
    ("Other Band", "Evening Lanterns", 900), ("Quiet Harbour", "Paper Moonlight", 900),
    ("Quiet Harbour", "Evening Lanterns (Live)", 900), ("Quiet Harbour", "Evening Lanterns (Tide Remix)", 900),
], ids=["another artist", "another song", "live", "remix"])
def test_another_song_artist_or_version_is_not_taken(listed):
    assert _find(_Lastfm(listed), "Quiet Harbour", "Evening Lanterns") is None


def test_a_joint_credit_is_searched_near_each_of_its_artists():
    lastfm = _Lastfm(("Harbour Chamber Orchestra", "Passion, HP 244, Part 1: No. 12, Recitative \"Evening Lanterns Burning\"", 22))
    everything = lastfm.search
    lastfm.search = lambda words, artist: everything(words, artist) if artist == "Harbour Chamber Orchestra" else []
    assert _find(lastfm, "Anna Lindqvist, Harbour Chamber Orchestra", "Passion, HP 244: Evening Lanterns Burning")[2] == 22


@pytest.mark.parametrize("artist, title, listed", [
    ("Quiet Harbour", "IV - Lanterns", ("Quiet Harbour", "Lanterns", 9)),
    ("М. Пример и С. Образец", "Фонари", ("С. Образец", "Фонари", 9)),
    ("Quiet Harbour", "Canзгo", ("Quiet Harbour", "Canção", 9)),
], ids=["a numeral before the title", "a joint credit in Russian", "garbled letters"])
def test_a_name_written_with_something_more_or_garbled_is_understood(artist, title, listed):
    lastfm = _Lastfm(listed)
    lastfm.search = lambda _words, _artist: []
    assert _find(lastfm, artist, title) == listed


def test_the_titles_of_an_album_by_no_one_name_their_artist():
    album = ["Evening Lanterns", "Paper Moonlight", "Harbour at Dawn", "The Lamplighter's Walk"]
    lastfm = _Lastfm(*[("Quiet Harbour", title, 9) for title in album], ("Other Band", album[0], 900),
                     ("Various Artists", album[0], 5000), ("Quiet Harbour", "Evening Lanterns (Live)", 70))
    found = find_by_album(album[0], album, lastfm.read, lastfm.search)
    assert (found.artist, found.title, found.plays) == ("Quiet Harbour", album[0], 9)
    # Two titles in common are chance; so is an artist that has the others but not this one.
    assert find_by_album(album[0], album, *_lastfm_of(("Quiet Harbour", album[:2]))) is None
    assert find_by_album(album[0], album, *_lastfm_of(("Quiet Harbour", album[1:]))) is None
    assert find_by_album(album[0], album[:2], *_lastfm_of(("Quiet Harbour", album))) is None
    assert find_by_album("Track 01", album, *_lastfm_of(("Quiet Harbour", [*album, "Track 01"]))) is None


def _lastfm_of(*held):
    lastfm = _Lastfm(*[(artist, title, 9) for artist, titles in held for title in titles])
    return lastfm.read, lastfm.search


@pytest.mark.parametrize("name, many", [("Various", True), ("V.A.", True), ("VA", True), ("Various Artists", True),
                                        ("Various Harbours", False), ("Vanessa", False)])
def test_a_name_for_several_artists_is_no_artist(name, many):
    assert stands_for_many(name) is many


@pytest.mark.parametrize("listed, same", [
    ("Symphony No. 36 in C major, HP 425 \"Harbour\": IV. Presto", True), ("IV. Presto", False),
    ("Tide Music: Presto", False), ("Symphony No. 41 in C major, HP 551: IV. Presto", False),
])
def test_a_movement_is_of_the_same_work(listed, same):
    assert same_work("Harbour Pictures, HP 85: X. Lantern Dance", "Harbour Pictures - Lantern Dance")
    title = "Symphony No. 36 in C Major, HP 425, 'Harbour': IV. Presto"
    assert (_find(_Lastfm(("Harbour Chamber Orchestra", listed, 9)), "Harbour Chamber Orchestra", title) is not None) == same


def test_the_nearest_title_wins_and_of_equal_ones_the_most_played():
    lastfm = _Lastfm(("Quiet Harbour & Tide", "Evening Lanterns Burning Low", 900), ("Quiet Harbour & Tide", "Evening Lanterns", 3),
                     ("The Quiet Harbour, Tide", "Evening Lanterns", 40))
    assert _find(lastfm, "Tide with Quiet Harbour", "Evening Lanterns") == (
        "The Quiet Harbour, Tide", "Evening Lanterns", 40)


def test_a_song_without_a_name_asks_nothing():
    lastfm = _Lastfm()
    assert _find(lastfm, "Quiet Harbour", "") is None and _find(lastfm, "", "Evening Lanterns") is None
    assert lastfm.asked == []


@pytest.mark.parametrize("title, folders, guesses", [
    ("Quiet Harbour - Evening Lanterns", ["Mixed"], [("Quiet Harbour", ("Evening Lanterns",), True),
                                                   ("Mixed", ("Quiet Harbour - Evening Lanterns", "Evening Lanterns"), False)]),
    ("CD1 - 04 - Paper Moonlight", ["CD1_320", "1984 - Tide Tables", "Quiet Harbour"],
     [("CD1_320", ("Paper Moonlight",), False), ("Tide Tables", ("Paper Moonlight",), False),
      ("Quiet Harbour", ("Paper Moonlight",), False)]),
    ("05 - 7 Lanterns", ["a"], [("a", ("7 Lanterns",), False)]),
    ("05. Paper Moonlight", ["quiet harbour - tide tables (2026)"], [("quiet harbour", ("Paper Moonlight",), True)]),
    ("Paper Moonlight", ["a", "b", "c", "d", "Quiet Harbour"],
     [(folder, ("Paper Moonlight",), False) for folder in "abcd"]),
    ("", ["Quiet Harbour"], []),
], ids=["artist in the file name", "disc, place and year", "a number in the title", "artist and album in the folder", "too far up", "no title"])
def test_a_files_path_names_its_artist(title, folders, guesses):
    assert names_in_path(title, folders) == guesses


@pytest.mark.parametrize("title", ["Track01", "A Singer - Harbour Song", ""])
def test_a_file_without_an_artist_is_found_under_the_names_its_file_carries(monkeypatch, title):
    from music_app.services import lastfm_song_lookup as lookup

    monkeypatch.setattr(lookup.store, "path_of", lambda _connection, _track: "root\\Some Folder\\A Singer - Harbour Song.mp3")
    monkeypatch.setattr(lookup.store, "is_library_artist", lambda _connection, _name: False)
    asked = []

    def read(artist, song):
        asked.append((artist, song))
        return RemoteSong("A Singer", "Harbour Song", 500, 40) if (artist, song) == ("A Singer", "Harbour Song") else None

    found = lookup._find_by_path(None, 7, title, read, lambda _words, _artist: [])
    assert found is not None and (found.artist, found.plays) == ("A Singer", 500)
    assert asked[0] == ("A Singer", "Harbour Song")
