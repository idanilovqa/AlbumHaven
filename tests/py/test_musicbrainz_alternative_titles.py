"""Alternative album titles from the matched MusicBrainz release (Delivery 2, S4, item I)."""
from __future__ import annotations

from music_app.services.library_browse_postgres import _alternative_album_titles


def test_alternative_titles_are_other_names_not_respellings_or_edition_suffixes():
    assert _alternative_album_titles("Wendah Ïlor", ("Tamsin et Isolin", "Wendah Ilor")) == ["Tamsin et Isolin"]
    assert _alternative_album_titles("Place To Stay", ("Place to Stay", "Place to Stay")) == []
    assert _alternative_album_titles("Aces & Eights (Live)", ("Aces & Eights", None)) == []
    assert _alternative_album_titles("Harbor Cafe", ("Harbor Café",)) == []
    assert _alternative_album_titles("", ("Anything",)) == []
    # A subtitle on MusicBrainz is no other name, also beside an edition in the tag's title.
    for title in ("Harbour", "Harbour (Deluxe Edition)", "Harbour (20th Anniversary Edition Remix)"):
        assert _alternative_album_titles(title, ("Harbour", "Harbour: A Sea Story")) == []


def test_an_alternative_title_comes_only_from_musicbrainz_never_from_a_tag_that_differs():
    """Regression: a typo in the tag and a wrong match each showed as "a.k.a.".
    MusicBrainz's other title of the album is one; the tag's own difference is a Data
    Correction, never another name, and a script difference is a transliteration (S7)."""
    assert _alternative_album_titles("Dubble Lantern", ("Double Lantern", "Double Lantern")) == []
    assert _alternative_album_titles("Harbor Songs", ("Sunrise Over Kestova", "Sunrise Over Kestova")) == []
    assert _alternative_album_titles("Синие окна", ("Sinie okna", "Sinie Okna")) == []
    # A disc of a larger release matches its group only (no release, so no release title): the tag
    # names the disc ("Kestova Unplugged" is disc 2 of the group), never another name of the group.
    assert _alternative_album_titles("Kestova Unplugged", (None, "Sunset Over Kestova")) == []
    # The tag naming one MusicBrainz title shows the other, with or without an edition suffix.
    assert _alternative_album_titles("Wendah Ilor (Remastered)", ("Tamsin et Isolin", "Wendah Ilor")) == [
        "Tamsin et Isolin"]
