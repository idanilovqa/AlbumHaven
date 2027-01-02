"""Which plays on another artist's page belong to an album."""
import pytest

from music_app.services.lastfm_strays import Album, Listing, divided, stray

SONGS = frozenset({"harbour", "tide", "deep cut", "last ferry"})
ALBUM = Album("Night Harbour", "night harbour", SONGS, SONGS)
LISTED = {"harbour": 90, "tide": 80, "deep cut": 70, "another": 500}


def _stray(artist="Owen Example & The Others", album=ALBUM, own_plays=1000, own_mbids=(), **listing):
    given = {"page_id": 5, "artist": "Owen Example", "plays": 300, "songs": LISTED, **listing}
    return stray(album, artist, own_plays, own_mbids, Listing(**given))


@pytest.mark.parametrize("artist", ["Owen Example", "The Owen Example Band", "OWEN EXAMPLE & THE OTHERS", "Owen Example and the Others"])
def test_a_connected_artists_page_gives_the_album_and_its_songs_back_however_much_it_was_heard(artist):
    found = _stray(artist=artist, plays=30_000)
    assert (found.plays, dict(found.songs), found.total) == (30_000, {"harbour": 90, "tide": 80, "deep cut": 70}, 30_000)


def test_an_unconnected_artists_page_gives_back_an_album_it_lists_with_its_songs():
    assert _stray(artist="Iron Lantern").plays == 300


@pytest.mark.parametrize("changed", [
    {"plays": 1000}, {"songs": {"harbour": 90}}, {"mbids": frozenset({"their-own"})},
], ids=["heard as much there", "one song of its title", "a release of their own"])
def test_an_unconnected_artists_page_keeps_what_may_be_its_own_album(changed):
    assert _stray(**{"artist": "Iron Lantern", **changed}) is None


def test_the_same_musicbrainz_id_is_the_same_album():
    assert _stray(artist="Iron Lantern", mbids=frozenset({"one"}), own_mbids={"one", "two"}).plays == 300


def test_a_connected_artist_with_none_of_the_songs_gives_only_an_album_of_a_telling_title():
    assert _stray(songs={}) is None
    long = Album("Songs From The Night Harbour Lights", "songs from the night harbour lights", SONGS, SONGS)
    assert (_stray(album=long, songs={}).plays, _stray(songs={}, sure=True).plays) == (300, 300)


def test_a_song_on_a_compilation_does_not_give_it_the_artists_own_album_of_that_name():
    assert _stray(album=Album("Greatest Hits", "greatest hits", SONGS, SONGS), artist="Copper Lane", related=True,
                  songs={"harbour": 900}, plays=100000, mbids=frozenset({"another"})) is None


def test_a_song_goes_with_no_more_plays_than_the_album_and_shares_a_title_the_other_artist_has_too():
    found = _stray(songs={"harbour": 900, "tide": 800, "deep cut": 70}, elsewhere=frozenset({"tide"}))
    assert dict(found.songs) == {"harbour": 300, "tide": 75, "deep cut": 70}
    assert found.total == 445


def test_a_guests_song_and_a_name_every_album_has_stay():
    album = Album("Night Harbour", "night harbour", SONGS | {"intro"}, SONGS - {"tide"} | {"intro"})
    found = _stray(album=album, songs={**LISTED, "intro": 60})
    assert set(found.songs) == {"harbour", "deep cut"}


def test_a_song_of_two_albums_of_one_page_gives_no_more_plays_than_the_page_lists():
    both, second = divided([{"harbour": (800, 800), "tide": (50, 90)}, {"harbour": (400, 800), "tide": (30, 90)}])
    assert both["harbour"] + second["harbour"] == 800 and both["harbour"] > second["harbour"]
    assert (both["tide"], second["tide"]) == (50, 30)
