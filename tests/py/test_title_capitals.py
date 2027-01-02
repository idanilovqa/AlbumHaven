"""A title's capitals follow its language, whichever source writes them."""
from __future__ import annotations

import pytest

from music_app.services.title_capitals import settled_capitals, title_language, voted_language, with_accents


@pytest.mark.parametrize(("tag", "source", "taken"), [
    ("Keys to the Harbour", "Keys To The Harbour", "Keys to the Harbour"),
    ("Keys To The Harbour", "Keys to the Harbour", "Keys to the Harbour"),
    ("keys to the harbour", "Keys To The Harbour", "Keys to the Harbour"),
    ("Turn the Lantern on", "Turn The Lantern On", "Turn the Lantern On"),
    ("Steady Lantern", "steady lantern", "Steady Lantern"),
    ("Shore (Live)", "Shore (live)", "Shore (Live)"),
    ("Tide & the Shore", "Tide & The Shore", "Tide & the Shore"),
    ("Late Night In '85", "Late Night in '85", "Late Night in '85"),
    ("Shore: the Harbour", "Shore: The Harbour", "Shore: The Harbour"),
    ("KEYS TO THE HARBOUR", "Keys to the Harbour", "Keys to the Harbour"),
    ("Keys to the Harbour", "KEYS TO THE HARBOUR", "Keys to the Harbour"),
    ("Dont look to the Shore", "Don’t Look To the Shore", "Don’t Look to the Shore"),
])
def test_english_titles_capitalise_all_but_the_small_words(tag, source, taken):
    assert settled_capitals(tag, source, "en", trusted=False) == taken


def test_an_edited_source_lowers_by_its_own_guideline_and_raises_no_small_word():
    for tag, source in (("Shore (Live)", "Shore (live)"), ("Tide From the Shore", "Tide from the Shore"),
                        ("Vela Serena", "Vela serena")):
        assert settled_capitals(tag, source, "en", trusted=True) == source
        assert settled_capitals(tag, source, "en", trusted=False) == tag
    for tag, source in (("Tide of the Shore", "Tide Of The Shore"), ("Tide of the Shore", "TIDE OF THE SHORE")):
        assert settled_capitals(tag, source, "en", trusted=True) == tag


def test_only_an_edited_source_tells_an_adverb_from_a_preposition():
    assert settled_capitals("Come on over", "Come On Over", "en", trusted=True) == "Come On Over"
    assert settled_capitals("Come on Over", "Come On Over", "en", trusted=False) == "Come on Over"
    # The last word has its capital, whoever writes it.
    assert settled_capitals("Sail out", "Sail Out", "en", trusted=False) == "Sail Out"
    assert settled_capitals("Sail Out", "Sail out", "en", trusted=False) == "Sail Out"
    assert settled_capitals("Goodbye (To the Shore)", "Goodbye (to the Shore)", "en", trusted=True) == "Goodbye (to the Shore)"
    assert settled_capitals("Goodbye (to the Shore)", "Goodbye (To the Shore)", "en", trusted=False) == "Goodbye (to the Shore)"


@pytest.mark.parametrize(("tag", "source", "taken"), [
    ("Тихая гавань", "Тихая Гавань", "Тихая гавань"),
    ("Тихая Гавань", "Тихая гавань", "Тихая гавань"),
    ("тихая гавань", "Тихая Гавань", "Тихая гавань"),
    ("Гавань. вход", "Гавань. Вход", "Гавань. Вход"),
    ("Гавань (для тех, кто ждёт)", "Гавань (Для Тех, Кто Ждёт)", "Гавань (для тех, кто ждёт)"),
    ("Тихая гавань", "ТИХАЯ ГАВАНЬ", "Тихая гавань"),
    ("Рок-н-ролл", "Рок-Н-Ролл", "Рок-н-ролл"),
])
def test_cyrillic_titles_never_gain_a_capital_inside(tag, source, taken):
    assert settled_capitals(tag, source, "cyrillic", trusted=True) == taken


def test_without_a_rule_only_a_trusted_source_recases():
    assert settled_capitals("La Marche Lente", "La marche lente", "fr", trusted=True) == "La marche lente"
    assert settled_capitals("La Marche Lente", "La marche lente", "fr", trusted=False) == "La Marche Lente"
    assert settled_capitals("Ada north", "Ada North!", None, trusted=False) == "Ada north!"


def test_a_title_s_own_words_name_its_language_before_its_album_s():
    album = voted_language(["The Shore of Tides", "You and Your Harbour"])
    assert album == "en" and title_language("Copper Lantern", album) == "en"
    assert title_language("Тихая гавань", album) == "cyrillic"
    assert title_language("Les bateaux et la mer", album) == "fr"
    assert title_language("Tystnaden är här", album) != "en" and title_language("Étoile", album) is None
    assert voted_language(["Copper Lantern"]) is None


@pytest.mark.parametrize(("tag", "source", "kept"), [
    ("Björn", "Bjorn", "Björn"), ("björn", "Bjorn", "Björn"), ("Bjorn", "Björn", "Björn"), ("Étoile", "ETOILE", "ÉTOILE"),
    ("Зелёный мыс", "Зеленый мыс", "Зелёный мыс"), ("Мой", "Мои", "Мои"), ("Élan", "Èlan", "Èlan"),
    ("が", "か", "か"), ("Läntern (Live)", "The Lantern", "The Läntern")])
def test_an_accent_the_source_leaves_out_stays(tag, source, kept):
    assert with_accents(tag, source) == kept
