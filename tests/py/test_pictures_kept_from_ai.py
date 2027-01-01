import pytest

from music_app.services.pictures_kept_from_ai import kept_from_ai


@pytest.mark.parametrize("places", [
    ("discogs",), ("Discogs",), ("discogs_master",), ("Cover from Discogs",), (None, "deezer", "discogs"),
    ("https://i.discogs.com/a.jpg",), ("http://www.discogs.com/release/5",), ("https://discogs.com/release/5",),
    ("https://I.Discogs.com./a.jpg",), ("i.discogs.com/a.jpg",), ("//img.discogs.com/a.jpg",),
    ("https://user@i.discogs.com:443/a.jpg",), ("i.discogs.com/a.jpg?ref=https://pages.example",),
    ("/cover?url=https://i.discogs.com/a.jpg",), ("Cover from Discogs (https://pages.example)",), ("https://[i.discogs.com/a.jpg",),
    # The address asked for is another site's; the one it was read from in the end is not.
    ("https://images.example/a.jpg", "https://img.discogs.com/a.jpg")])
def test_a_picture_known_from_discogs_by_any_of_its_places_is_kept_from_ai(places):
    assert kept_from_ai(*places)


@pytest.mark.parametrize("places", [
    (), (None, ""), ("deezer", "musicbrainz", "cover_art_archive"), ("https://coverartarchive.org/release/1.jpg",),
    ("https://images.example/discogs.com/a.jpg",), ("https://notdiscogs.com/a.jpg",), ("https://discogs.com.example/a.jpg",),
    ("https://images.example/a.jpg?from=discogs",)])
def test_a_picture_of_another_source_is_not_kept_though_an_address_names_discogs_elsewhere(places):
    assert not kept_from_ai(*places)
