"""The language of a title, told without asking anyone (``title_languages``): what is left out of machine translation."""
from __future__ import annotations

import pytest

from music_app.services.title_languages import LANGUAGES, hide_excluded_translations, possible_languages, settled_language


@pytest.mark.parametrize("title, fits, not_fits", [
    ("Стеклянные кораблики", {"rus"}, {"ukr", "bul", "jpn", "deu"}),
    ("Гавань", {"rus", "ukr", "bul"}, {"jpn"}),
    ("Скляна гавань її", {"ukr"}, {"rus"}),
    ("Љубав", {"srp"}, {"rus", "ukr"}),
    ("夜明けの歌", {"jpn"}, {"zho"}),
    ("天空之城", {"jpn", "zho"}, {"kor"}),
    ("사랑의 노래", {"kor"}, {"jpn"}),
    ("Η αγάπη", {"ell"}, {"rus"}),
    ("Schön ist die Welt und der Himmel", {"deu"}, {"fra", "swe"}),
    ("Über", {"deu"}, {"pol", "dan"}),
    ("Żółć", {"pol"}, {"deu"}),
    ("The Café of Dreams", set(), {"fra", "spa"}),
    # Written in two languages: the part in another script decides, and two such parts both count.
    ("Гавань (Live at the Harbour)", {"rus"}, {"deu"}),
    ("Гавань 夜明け", {"rus", "jpn"}, {"zho"}),
    ("1999", set(), set(LANGUAGES)),
    ("♪ … 7/8", set(), set(LANGUAGES)),
])
def test_the_letters_and_the_words_say_which_languages_a_title_can_be_in(title, fits, not_fits):
    found = possible_languages(title)
    assert fits <= found and not found & not_fits


@pytest.mark.parametrize("title, release, expected", [
    ("Гавань", "rus", "rus"), ("Гавань", "bul", "bul"),
    # A language the settings do not list still says that the title is in none of the listed ones.
    ("Гавань", "kaz", "kaz"),
    ("天空之城", "zho", "zho"), ("天空之城", "cmn", "zho"), ("天空之城", "jpn", "jpn"), ("Über", "fin", "fin"),
    # The release's language does not fit the title's letters: the letters decide.
    ("Гавань", "eng", None), ("Гавань", "jpn", None), ("Скляна гавань її", "rus", None), ("夜明けの歌", "zho", None),
    ("Гавань", "mul", None), ("Гавань", "", None), ("Гавань", None, None), ("1999", "rus", None),
])
def test_the_release_s_language_decides_where_it_fits_the_letters(title, release, expected):
    assert settled_language(title, release) == expected


def test_an_excluded_language_s_titles_keep_no_translation_of_any_source():
    def album():
        return {"title": "Гавань", "title_machine_translation": "Harbour", "track_rows": [
            {"title": "Гавань", "title_translation": "Harbour"},
            {"title": "Кораблики", "title_translation": "Boats", "title_translation_machine": True},
            {"title": "夜明け", "title_translation": "Dawn", "title_translation_machine": True},
            {"title": "Paper Boats"}]}

    shown = hide_excluded_translations(album(), {"excluded": ["rus"], "release": None})
    assert "title_machine_translation" not in shown
    assert shown["track_rows"] == [{"title": "Гавань"}, {"title": "Кораблики"}, album()["track_rows"][2], {"title": "Paper Boats"}]
    for languages in (None, {"excluded": ["jpn"], "release": "rus"}):
        shown = hide_excluded_translations(album(), languages)
        assert shown["title_machine_translation"] == "Harbour" and shown["track_rows"][0] == album()["track_rows"][0]
    # The release says Bulgarian: leaving Russian out does not touch it.
    assert hide_excluded_translations(album(), {"excluded": ["rus"], "release": "bul"}) == album()
    assert hide_excluded_translations(None, None) is None
