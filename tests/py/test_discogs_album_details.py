"""Album Details of an album MusicBrainz has no release for: its Discogs release fills the same
release type MusicBrainz fills, labelled Discogs."""
from __future__ import annotations

from music_app.services.discogs_album_details import discogs_album_details

RELEASE = {"id": 4402, "title": "Fixture Lanterns", "release_year": "2003",
           "formats": [{"name": "CD", "qty": "1", "descriptions": ["Album", "Compilation", "Remastered"]}],
           "genres": ["Rock"], "styles": ["Folk Rock", "Rock"]}


def test_a_discogs_release_names_the_type_album_details_show():
    assert discogs_album_details(RELEASE) == {"source": "discogs", "type_label": "Compilation"}


def test_an_ep_keeps_its_type_first_and_a_release_without_a_known_type_keeps_the_tag():
    ep = {**RELEASE, "formats": [{"name": "Vinyl", "descriptions": ['12"', "EP", "Live"]}]}
    untyped = {**RELEASE, "formats": [{"name": "File", "descriptions": ["MP3"]}]}

    assert discogs_album_details(ep)["type_label"] == "EP • Live"
    assert discogs_album_details(untyped) == {"source": "discogs"}


def test_no_release_gives_nothing():
    assert discogs_album_details(None) is None


def test_the_album_key_comes_with_the_details_for_edit_tags():
    assert discogs_album_details({**RELEASE, "album_key": "lanterns"}) == {
        "source": "discogs", "album_key": "lanterns", "type_label": "Compilation"}
