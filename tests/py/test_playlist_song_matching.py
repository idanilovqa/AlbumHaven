"""Which song of an album a playlist entry means when its path and names alone do not say."""
import pytest

from music_app.services.lastfm_play_matching import LocalSong
from music_app.services.playlist_files import PlaylistEntry
from music_app.services.playlist_song_matching import _is_meant, _titled_alike

UNTITLED = [LocalSong(number, 1, ("Nobody",), "Untitled", "Nowhere", number=number, duration=seconds)
            for number, seconds in ((3, 200), (9, 320))]


@pytest.mark.parametrize(("known", "song"), [
    ({"number": 9}, 9), ({"number": 3}, 3), ({"seconds": 318}, 9), ({"number": 9, "seconds": 201}, 9), ({}, 3)])
def test_two_songs_of_one_title_are_told_apart_by_number_then_length(known, song):
    assert _titled_alike(PlaylistEntry("Untitled.flac", title="Untitled", **known), UNTITLED) == song


@pytest.mark.parametrize(("sent", "held", "meant"), [
    # The title, the number and the length of each. The same title is the song whatever its length.
    (("Harbour", 2, 200), ("Harbour", 2, 420), True),
    (("Harbour", 2, 200), ("The Harbour", 5, 420), True),
    (("In Memorium", 11, 1228), ("In Memoriam", 11, 479), True),
    # Another title needs the length.
    (("Song of the Nile", 7, 480), ("Song of the Stars", 2, 614), False),
    (("Spirit", 11, 295), ("Lunga (Spirit Dance)", 1, 415), False),
    # The library's song holds the one sent.
    (("Paradise", 8, 313), ("Paradise / The Spell", 8, 762), True),
    (("Harbour Lights (Night Suite)", 4, 64), ("Night Suite", 1, 951), True),
    # A live recording is another one, unless its length or its place on the album agrees.
    (("Harbour [Live]", 11, 302), ("Harbour", 4, 234), False),
    (("Harbour (live)", 4, 235), ("Harbour", 4, 234), True),
])
def test_a_song_found_by_its_names_is_the_one_sent_by_its_length_too(sent, held, meant):
    title, number, seconds = sent
    song = LocalSong(1, 1, ("Nobody",), held[0], "Nowhere", number=held[1], duration=held[2])
    assert _is_meant(PlaylistEntry("a.flac", album="Nowhere", title=title, number=number, seconds=seconds), song) is meant


def test_different_titles_as_much_alike_need_the_number():
    songs = [LocalSong(1, 1, ("Nobody",), "Harbour (Night)", number=1), LocalSong(2, 1, ("Nobody",), "Harbour (Day)", number=2)]
    assert _titled_alike(PlaylistEntry("a.flac", title="Harbour", number=2), songs) == 2
    assert _titled_alike(PlaylistEntry("a.flac", title="Harbour"), songs) is None
