"""The genre map of New Releases (owner, 2027-01-01): an album is found under every filter its exact genres belong to."""
import pytest

from music_app.services.release_genres import filter_genres, genre_for_tags, shown_genres


# Prog Archives' own list of sub-genres, and what MusicBrainz and Discogs call them.
@pytest.mark.parametrize("name", (
    "canterbury scene", "crossover prog", "eclectic prog", "experimental metal", "post-metal", "heavy prog", "raga rock",
    "jazz-rock", "jazz fusion", "krautrock", "neo-progressive rock", "neo-prog", "post-rock", "math rock", "prog folk",
    "progressive electronic", "progressive metal", "progressive rock", "psychedelic rock", "space rock", "rock in opposition",
    "avant-prog", "symphonic prog", "symphonic rock", "technical death metal", "progressive death metal", "zeuhl", "art rock",
    "avant-garde metal", "progressive pop", "djent", "avant-garde rock",
))
def test_prog_holds_every_kind_of_prog(name):
    assert "Prog" in filter_genres([name])


@pytest.mark.parametrize("name", ("progressive house", "progressive trance", "progressive bluegrass", "pop rock", "thrash metal", "folk"))
def test_prog_holds_nothing_else(name):
    assert "Prog" not in filter_genres([name])


@pytest.mark.parametrize(("tags", "main", "filters"), (
    (["progressive metal"], "Prog", ["Prog", "Metal"]),
    (["progressive rock"], "Prog", ["Prog", "Rock"]),
    (["prog folk"], "Prog", ["Prog", "Folk"]),
    (["jazz fusion"], "Jazz", ["Jazz", "Prog"]),
    (["black metal", "rock"], "Metal", ["Metal"]),
    (["hard rock"], "Rock", ["Rock", "Metal"]),
    (["ambient black metal"], "Metal", ["Metal"]),
    (["folk metal"], "Metal", ["Metal", "Folk"]),
    (["synth-pop"], "Electronic", ["Electronic", "Pop"]),
    (["pop rock"], "Rock", ["Rock", "Pop"]),
    (["afrobeat"], "World", ["World"]),
    (["celtic"], "Folk", ["Folk", "World"]),
    ([], "Pop", ["Pop"]),
))
def test_an_album_is_found_under_every_genre_it_belongs_to(tags, main, filters):
    assert filter_genres(tags, main) == filters
    assert not tags or genre_for_tags(tags) == main


def test_a_card_names_the_exact_genres():
    assert shown_genres(["Metal", "Black Metal"], ["Atmospheric Black Metal", "ambient", "dark jazz"]) == [
        "black metal", "atmospheric black metal", "ambient"]
    assert shown_genres(["Metal"]) == ["metal"]
