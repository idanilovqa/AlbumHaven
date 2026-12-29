"""Which song of an album a playlist entry means when its path and names alone do not say."""
import pytest

from music_app.services.lastfm_play_matching import LocalSong
from music_app.services.playlist_files import PlaylistEntry
from music_app.services.playlist_song_matching import _titled_alike

UNTITLED = [LocalSong(number, 1, ("Nobody",), "Untitled", "Nowhere", number=number, duration=seconds)
            for number, seconds in ((3, 200), (9, 320))]


@pytest.mark.parametrize(("known", "song"), [
    ({"number": 9}, 9), ({"number": 3}, 3), ({"seconds": 318}, 9), ({"number": 9, "seconds": 201}, 9), ({}, 3)])
def test_two_songs_of_one_title_are_told_apart_by_number_then_length(known, song):
    assert _titled_alike(PlaylistEntry("Untitled.flac", title="Untitled", **known), UNTITLED) == song


def test_different_titles_as_much_alike_need_the_number():
    songs = [LocalSong(1, 1, ("Nobody",), "Harbour (Night)", number=1), LocalSong(2, 1, ("Nobody",), "Harbour (Day)", number=2)]
    assert _titled_alike(PlaylistEntry("a.flac", title="Harbour", number=2), songs) == 2
    assert _titled_alike(PlaylistEntry("a.flac", title="Harbour"), songs) is None
