"""A name from outside means the library's song of that title, album and length, whoever is credited for it."""
from __future__ import annotations

import pytest

from music_app.services.scrobble_matching import LocalSong
from music_app.services.song_identity import SongIdentity, same_album, same_artist


def _album(first_id, album_id, album, titles, artist="Artist", lengths=()):
    """Song n of an album is 200 + 10n seconds long unless `lengths` says otherwise."""
    credits = artist if isinstance(artist, list) else [artist] * len(titles)
    return [LocalSong(first_id + n, album_id, (credits[n],), title, album, 1, n + 1,
                      float(lengths[n] if lengths else 200 + 10 * n)) for n, title in enumerate(titles)]


def _found(songs, artist, title, album="", heard=(), sent=()):
    identity = SongIdentity(songs)
    identity.learn([(artist, title, album, heard), *sent])
    found = identity.find(artist, title, album, heard)
    return found and [song.id for song in found.songs]


WORKS = _album(1, 10, "Composer: Complete Works", ["Symphony No.2 - III. Adagio", "Dance, Op.12"], "The Soloist")
FILM = _album(11, 20, "The Crossing", ["Main Title", "River Song", "Storm"], ["Composer", "Ann Lee & Bo Ray", "Composer"])
BAND = _album(21, 30, "Old Days", ["Morning", "The Long Road", "Evening"], "Night Family")


@pytest.mark.parametrize("songs, artist, title, album, song_id", [
    # A composer for the soloist's record, one singer of a cast, a member for the band.
    (WORKS, "Composer", "Symphony No.2 - III. Adagio", "Complete Works", 1),
    (FILM, "Cy Fox", "River Song", "The Crossing (Original Motion Picture Soundtrack)", 12),
    (BAND, "Member", "Morning", "Night Family - Old Days", 21),
])
def test_the_title_and_album_name_a_song_credited_to_someone_else(songs, artist, title, album, song_id):
    others = [(artist, song.title, album, ()) for song in songs]
    assert _found(songs, artist, title, album, sent=others) == [song_id]


def test_a_cover_on_an_album_of_the_same_name_is_not_the_song():
    # Alone, one title on an album that merely shares a word, and plays that were never as long.
    assert _found(BAND, "Stranger", "Morning", "Old Days Again") is None
    assert _found(BAND, "Stranger", "Morning", "Old Days", heard=[90, 95, 300]) is None
    single = _album(1, 10, "Snow", ["Snow"], "Band")
    assert _found(single, "Stranger", "Snow", "Snow") is None


@pytest.mark.parametrize("left, right, same", [
    ("Черный Лед", "Чёрный Лёд", True), ("Chorny Led", "Чёрный Лёд", True), ("Ioearth", "IO Earth", True),
    ("Lee Ann", "Ann Lee", True), ("Ann Lee, Bo Ray", "Bo Ray", True), ("Band 2", "Band 3", False),
    ("Rust", "Dust", False), ("Night Family", "Night Families Choir", False),
])
def test_spellings_alphabets_and_joint_credits_are_one_artist(left, right, same):
    assert same_artist(left, right) is same_artist(right, left) is same


@pytest.mark.parametrize("left, right, same", [
    ("Letters From a Harbour", "Band Pt.2: Letters From A Harbour", False), ("The Crossing OST", "The Crossing", True),
    ("Letters From a Harbour", "Band: Letters From A Harbour", True), ("Journey", "Journey: The Longest Road", True),
    ("White Winter", "A Winter Album", False), ("Crossing 2 (Soundtrack)", "Crossing", False), ("Works, Vol. 1", "Works", True),
    ('Songs from the film "Crossing"', "Crossing", True), ("Greatest Hits", "The Best Of", False),
])
def test_an_album_goes_by_its_telling_words(left, right, same):
    assert same_album(left, right) is same_album(right, left) is same


@pytest.mark.parametrize("artist, title, album, heard, song_ids", [
    ("Night Family", "Long Road (from the film)", "Old Days", (), [22]),
    ("Night Family", "Long Rode", "Old Days", [210], [22]),
    # As long, but another number: another part.
    ("Night Family", "The Long Road 2 and 3", "Old Days", [500, 510, 520], None),
    ("Night Family", "The Long Road Twenty Five Years Later", "Old Days", [210], [22]),
    # No album: a loose title needs plays exactly as long.
    ("Night Family", "The Longest Road", "", [210, 211], [22]), ("Night Family", "The Longest Road", "", [250], None),
])
def test_a_loose_title_needs_the_album_or_the_length(artist, title, album, heard, song_ids):
    assert _found(BAND, artist, title, album, heard) == song_ids


def test_recordings_told_apart_by_their_date_stay_apart():
    songs = _album(1, 10, "The Song", ["The Song (live, 2002-10-10: Harbour)", "The Song (live, 2002-05-05: Hill)"],
                   "Band", [275, 273])
    assert _found(songs, "Band", "The Song (live in Harbour 2002-10-10)", "The Song", [274]) == [1]
    assert _found(songs, "Band", "The Song (live in Hill 2002-05-05)", "The Song", [274]) == [2]


def test_of_several_near_titles_the_very_one_is_the_song():
    songs = _album(1, 10, "The Crossing", ["River Song", "River Song (Holy Land)"], "Composer", [362, 362])
    assert _found(songs, "Singer", 'River Song - From "The Crossing"', "The Crossing", [367]) == [1]


def test_a_whole_suite_is_not_one_of_its_parts_unless_as_long():
    suite = _album(1, 10, "Suite", ["Suite: I. Dawn", "Suite: II. Noon", "Suite: III. Dusk"], "Band")
    assert _found(suite, "Band", "Suite", "Suite", [630, 631, 632]) is None
    assert _found(suite, "Band", "Suite", "Suite", [200, 201]) == [1]


def test_an_album_named_by_the_same_words_in_another_order_is_that_album():
    """The artist's name is in another alphabet, and only one of the album's songs was sent."""
    songs = [LocalSong(1, 10, ("Прибой",), "Гавань", "Дальний Берег.  Сборник Прибоя. Том IV", 1, 1, 326.0),
             LocalSong(2, 20, ("Прибой",), "Гавань", "Маяки", 1, 1, 245.0)]
    identity = SongIdentity(songs)
    for album in ("Сборник Прибоя, Том 4 (Дальний Берег)", "Сборник Прибоя, Том IV (Дальний Берег)"):
        assert [song.id for song in identity.find("Surfline", "Гавань", album).songs] == [1]
    # The album is named in full: how long the plays seemed to last does not outweigh it.
    assert [song.id for song in identity.find(
        "Surfline", "Гавань", "Сборник Прибоя, Том 4 (Дальний Берег)", (157, 156, 158)).songs] == [1]
    # Another volume is another album, and two or three plain words are anyone's.
    assert identity.find("Surfline", "Гавань", "Сборник Прибоя, Том 3 (Дальний Берег)") is None
    short = SongIdentity([LocalSong(1, 10, ("Прибой",), "Гавань", "Белый Город", 1, 1, 326.0)])
    assert short.find("Surfline", "Гавань", "Город Белый") is None


def test_a_number_is_read_however_it_is_written():
    songs = _album(1, 10, "Classics", ["Symphony No. 40 in G Minor: I. Allegro", "Hit No1 Smash"], "Orchestra")
    assert _found(songs, "Orchestra", "Symphony No. 40: I. Allegro", "Classics", [200]) == [1]
    assert _found(songs, "Orchestra", "Symphony No. 41: I. Allegro", "Classics", [200]) is None
    assert _found(songs, "Orchestra", "Hit #1 Smash") == [2]


def test_a_title_written_with_other_little_words_needs_no_length():
    songs = _album(1, 10, "Harbour", ["Your Lantern", "Go Home Mister Dull Man", "Flight"], "Йорин")
    assert _found(songs, "Иорин", "O Your Lantern") == [1]
    # The artist's only song of this title, whatever the gaps between plays say.
    assert _found(songs, "Иорин", "O Your Lantern", heard=(160, 160, 159)) == [1]
    assert _found(songs, "Иорин", "Go Home Mr. Dull Man") == [2]
    # One letter can make another word, and so another song.
    assert _found(songs, "Иорин", "Fight") is None


def test_the_name_of_a_movement_alone_names_nothing():
    songs = _album(1, 10, "Classics", ["Concerto in A: III. Allegro", "Sonata in B: III. Allegro"], "Orchestra")
    assert _found(songs, "Composer", "Quartet in C: III. Allegro", "Classics") is None


def test_another_version_is_the_song_only_when_exactly_as_long():
    assert _found(BAND, "Night Family", "Morning (live)", "Old Days") is None
    assert _found(BAND, "Night Family", "Morning (live)", "Old Days", [201]) == [21]
    assert _found(BAND, "Night Family", "Morning", "Live in Town", [260, 262]) is None
    # "Live" inside the name of a song says nothing about the recording.
    songs = _album(1, 10, "First", ["Live Forever"], "Band")
    assert _found(songs, "Band", "Live Forever", "Live in Town", [240]) is None


def test_an_album_under_an_unknown_name_is_the_one_whose_songs_are_as_long():
    live = [("Night Family", song.title, "9:07 (Live)", [int(song.duration)]) for song in BAND]
    assert _found(BAND, "Night Family", "Evening", "9:07 (Live)", [220], live) == [23]
    other = [("Night Family", song.title, "9:07 (Live)", [int(song.duration) + 30]) for song in BAND]
    assert _found(BAND, "Night Family", "Evening", "9:07 (Live)", [250], other) is None


def test_a_name_in_another_form_needs_a_title_always_as_long():
    assert _found(BAND, "Families of Night", "The Long Road", "Bootleg", [210, 211]) == [22]
    assert _found(BAND, "Families of Night", "The Long Road", "Bootleg", [210, 280, 290]) is None
    assert _found(BAND, "Stranger", "The Long Road", "Bootleg", [210, 211]) is None
    # One play is enough for a title of several words, not for a common one.
    assert _found(BAND, "Families of Night", "The Long Road", "Bootleg", [210]) == [22]
    assert _found(BAND, "Families of Night", "Morning", "Bootleg", [200]) is None


def test_the_very_album_comes_before_its_special_edition():
    songs = _album(1, 10, "Crossing", ["Song"], "One & Two") + _album(11, 20, "Crossing: Special Edition", ["Song"], "Two")
    assert _found(songs, "Two", "Song", "Crossing") == [1]
