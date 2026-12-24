"""Names damaged by a wrong code page read back as they were written."""
from __future__ import annotations

import pytest

from music_app.services.name_repair import kana_as_latin, repaired_names, script_parts


@pytest.mark.parametrize("sent, written", [
    ("Bjшrn Nшkken", "Bjørn Nøkken"),
    ("Mitternacht lцwe", "Mitternacht löwe"),
    ("Sэn", "Sýn"),
    ("Êî÷åãàð", "Кочегар"),
    ("Äîðîãà â ðàé", "Дорога в рай"),
    ("NjÃ¶rd", "Njörd"),
    ("Cоч. 23", "Соч. 23"),
    ("No Оne", "No One"),
    ("青葉抄".encode("cp932").decode("cp1251"), "青葉抄"),
    ("夢".encode("cp932").decode("cp1251"), "夢"),
    ("時速5センチメートル".encode("cp932").decode("latin-1"), "時速5センチメートル"),
])
def test_a_garbled_name_reads_as_it_was_written(sent, written):
    assert repaired_names(sent)[0] == written


@pytest.mark.parametrize("name", [
    "", "Plain", "Дорога", "Дорога № 5", "«Птица» – 2", "Été à Noël", "Jóna", "青葉抄", "Motörkopf", "Ёлка…", "Öröm",
    "Окно - Группа ветра", "Straße", "Æther",
])
def test_a_sound_name_is_left_alone(name):
    assert repaired_names(name) == ()


def test_a_name_in_two_scripts_is_also_each_of_them():
    assert script_parts("Akane (茜)") == ("Akane", "茜")
    assert script_parts("かげろう [KAGEROU]") == ("KAGEROU", "かげろう")
    assert script_parts("Plain") == script_parts("青葉抄") == ()


@pytest.mark.parametrize("kana, latin", [
    ("さくら", "sakura"), ("カブキロジカル", "kabukirojikaru"), ("きょうと", "kyoto"), ("がっこう", "gakko"),
    ("しんじ", "shinji"), ("メートル", "metoru"),
])
def test_kana_reads_as_its_latin_spelling(kana, latin):
    assert kana_as_latin(kana) == latin


def test_kanji_has_no_reading_of_its_own():
    assert kana_as_latin("桜") == ""
