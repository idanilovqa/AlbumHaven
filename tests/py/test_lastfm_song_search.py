"""Finding one song on Last.fm that its artist's list does not hold. All names are invented."""
import pytest

from music_app.services.lastfm_song_search import RemoteSong, find_song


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


def test_the_nearest_title_wins_and_of_equal_ones_the_most_played():
    lastfm = _Lastfm(("Quiet Harbour & Tide", "Evening Lanterns Burning Low", 900), ("Quiet Harbour & Tide", "Evening Lanterns", 3),
                     ("The Quiet Harbour, Tide", "Evening Lanterns", 40))
    assert _find(lastfm, "Tide with Quiet Harbour", "Evening Lanterns") == (
        "The Quiet Harbour, Tide", "Evening Lanterns", 40)


def test_a_song_without_a_name_asks_nothing():
    lastfm = _Lastfm()
    assert _find(lastfm, "Quiet Harbour", "") is None and _find(lastfm, "", "Evening Lanterns") is None
    assert lastfm.asked == []
