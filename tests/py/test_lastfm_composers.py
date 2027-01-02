"""Who composed a song, and which page under the composer's name is the piece."""
import pytest

from music_app.services.lastfm_composers import find_under_composer, is_composer, names_beside, work_titles
from music_app.services.lastfm_song_search import RemoteSong, is_placeholder_title
from music_app.services.scrobble_matching import LocalSong


@pytest.mark.parametrize("tags, composer", [
    ([("Classical", 100), ("romantic", 40), ("composers", 18)], True),
    ([("contemporary classical", 100), ("composer", 17)], True),
    ([("Soundtrack", 100), ("Classical", 62), ("composers", 21)], False),
    ([("singer-songwriter", 100), ("composer", 20)], False),
    ([("Classical", 100), ("conductor", 30)], False), ([("Classical", 100), ("composer", 1)], False), ([], False),
])
def test_last_fms_tags_tell_a_classical_composer(tags, composer):
    assert is_composer(tags) is composer


def _song(title, album="", artists=("Harbour Quartet",), folder=""):
    return LocalSong(1, 1, artists, title, album, folder=folder)


def test_the_composer_is_named_in_the_credit_or_before_a_colon_or_dash():
    assert set(names_beside(_song("Vellmann: Lantern Dance", "Orlo Finch - Works", ("Ada Hale, Harbour Quartet",)))) == {
        "vellmann", "orlo finch", "ada hale", "harbour quartet"}
    assert names_beside(_song("Tide", "Harbour Quartet: Live")) == {}
    assert names_beside(_song("Symphony No. 3: I. Allegro", "Works")) == {}
    assert set(names_beside(_song("Tide", "Works"), "Osric Vellmann")) == {"osric vellmann"}


def test_a_name_many_works_share_is_asked_for_with_its_work_only():
    assert work_titles(_song("Overture", "Vellmann - The Ferryman"), ["Vellmann"])[0] == "The Ferryman: Overture"
    assert work_titles(_song("Vellmann: Lantern Dance", "Works"), ["Vellmann"])[0] == "Lantern Dance"
    assert work_titles(_song("Overture", "Overture"), ["Vellmann"]) == []


def test_the_pieces_most_played_page_under_any_form_of_the_name():
    pages = {("Vellmann", "Lantern Dance"): 5, ("Osric Vellmann", "Lantern Dance"): 900, ("Ada Vellman", "Lantern Dance"): 7000}
    found = find_under_composer(
        "Vellmann", ["Lantern Dance"],
        lambda artist, title: RemoteSong(artist, title, pages[artist, title]) if (artist, title) in pages else None,
        lambda _words, _artist: [RemoteSong(artist, title) for artist, title in pages] + [
            RemoteSong("Osric Vellmann", "Another Dance")])
    assert (found.artist, found.plays) == ("Osric Vellmann", 900)


@pytest.mark.parametrize("title, placeholder", [
    ("Track 3", True), ("Pista 24", True), ("[29]", True), ("1979", False), ("Track of Tears", False), ("7 Days", False)])
def test_a_rippers_name_for_an_unknown_song_is_no_title(title, placeholder):
    assert is_placeholder_title(title) is placeholder
