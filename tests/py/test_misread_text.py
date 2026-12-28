"""A title, album or artist whose bytes were read in the wrong encoding is offered and shown as it was written, by the
Problematic Files repair and the tag suggestions alike; a text that is right as it is stays untouched."""
from __future__ import annotations

import pytest

from music_app.services.metadata import build_text_repairs_for_entry, derive_readable_artist_credits
from music_app.services.problem_suggestions import build_problem_suggestions
from music_app.services.utils import collect_text_repairs, looks_like_mojibake, repair_display_text

FIELDS = ("title", "album", "album_artist", "artist")


def _western(data: bytes, encoding: str) -> str:
    """``data`` as a Western reader shows it; Windows-1252 leaves five bytes without a character, shown as Latin-1."""
    if encoding == "latin-1":
        return data.decode("latin-1")
    return "".join(bytes([byte]).decode("cp1252") if byte not in (0x81, 0x8D, 0x8F, 0x90, 0x9D) else chr(byte)
                   for byte in data)


def _offered(field: str, text: str) -> str | None:
    """What the tag suggestions offer for the field."""
    proposals = build_problem_suggestions("/fixture/01.mp3", {"path": "/fixture/01.mp3", field: text})
    return next((proposal["corrected"] for proposal in proposals if proposal["field"] == field), None)


def _repaired(field: str, text: str) -> str | None:
    """What Problematic Files' repair writes for the field (in title case)."""
    return build_text_repairs_for_entry({field: text}).get(field)


CYRILLIC = ["Клин", "Песня", "Ночь", "Песня о доме", "Москва и люди", "Белая река (Live 1988)", "Кто там?"]
OTHER = ["José", "Dvořan", "Rósa Sól", "Ελλάδα", "日本", "שלום", "Łódź"]


@pytest.mark.parametrize("field", FIELDS)
@pytest.mark.parametrize("encoding", ["latin-1", "cp1252"])
@pytest.mark.parametrize("meant", [*CYRILLIC, *OTHER])
def test_utf8_read_as_western_is_offered_as_written(meant, encoding, field):
    stored = _western(meant.encode("utf-8"), encoding)
    assert _offered(field, stored) == meant


@pytest.mark.parametrize("encoding", ["latin-1", "cp1252"])
@pytest.mark.parametrize("meant", CYRILLIC)
def test_utf8_cyrillic_read_as_western_is_shown_and_repaired_as_written(meant, encoding):
    stored = _western(meant.encode("utf-8"), encoding)
    assert looks_like_mojibake(stored)
    assert repair_display_text(stored) == meant
    assert collect_text_repairs(stored) == [meant]
    for field in FIELDS:
        assert (_repaired(field, stored) or "").casefold() == meant.casefold()


@pytest.mark.parametrize("field", FIELDS)
@pytest.mark.parametrize("meant", ["Песня", "Ночь", "Клин", "ПЕСНЯ", "Песня о доме", "Москва и люди", "Кто там?"])
def test_windows_1251_read_as_western_is_offered_as_written(meant, field):
    stored = _western(meant.encode("cp1251"), "cp1252")
    assert _offered(field, stored) == meant
    assert repair_display_text(stored) == meant
    assert (_repaired(field, stored) or "").casefold() == meant.casefold()


@pytest.mark.parametrize("encoding", ["latin-1", "cp1252"])
@pytest.mark.parametrize("meant", ["Клин", "Песня о доме", "Live в Москве"])
def test_a_text_misread_twice_is_read_twice(meant, encoding):
    stored = _western(_western(meant.encode("utf-8"), encoding).encode("utf-8"), encoding)
    assert _offered("title", stored) == meant
    assert repair_display_text(stored) == meant


def test_windows_1251_read_as_western_and_saved_as_misread_utf8_is_read_back():
    stored = _western(_western("Песня о доме".encode("cp1251"), "cp1252").encode("utf-8"), "cp1252")
    assert _offered("title", stored) == repair_display_text(stored) == "Песня о доме"


@pytest.mark.parametrize("encoding", ["latin-1", "cp1252"])
@pytest.mark.parametrize("meant", ["Клин - Best Of", "Live в Москве", "DJ Иван feat. Anna", "Песня №1"])
def test_a_mix_of_latin_and_cyrillic_is_offered_as_written(meant, encoding):
    assert _offered("title", _western(meant.encode("utf-8"), encoding)) == meant


@pytest.mark.parametrize("field", FIELDS)
@pytest.mark.parametrize("text", [
    "Björn", "Rósa Sól", "Törfhaus", "José Martínez", "Ñandú (Edit)", "Þórr", "ÅÄÖ", "äöüß", "ÄÖÜß",
    "Émile Blanc", "CAFÉ…", "“CAFÉ”", "«BLÅ»", "TVÅ…", "BLÅ’s", "JÄ“", "AMANHÃ…", "«MANHÃ»", "“AMANHÃ”", "JOSÉ®", "SÃO PAULO",
    "“Désolé”…", "fiancé’”", "Æ×Å", "3×½", "Ágætur dagur", "Où ça?", "Ísland", "Bel-Âge", "ÆØÅ", "Čeština", "Łódź",
    "Der Bäcker saß draußen", "Weiß, süß äh", "Blёm", "Luftушки",
    "Клин", "Песня о доме", "Live в Москве", "日本", "Ελλάδα", "Plain Title", "",
])
def test_a_text_that_is_right_stays_untouched(text, field):
    assert _offered(field, text) is None
    assert _repaired(field, text) is None
    assert repair_display_text(text) == text
    assert collect_text_repairs(text) == []


@pytest.mark.parametrize("text", ["Björn Ð\u009aÐ»Ð¸Ð½", "Ð\u009aÐ»Ð¸Ð", "Клин Ð\u009aÐ»Ð¸Ð½"])
def test_a_text_only_partly_misread_gets_no_certain_reading(text):
    from music_app.services.utils import misread_text_reading

    assert misread_text_reading(text) is None


@pytest.mark.parametrize("meant", ["écoles du matin", "un pas à la fois"])
def test_western_text_misread_as_cyrillic_and_then_as_western_is_not_offered_as_cyrillic(meant):
    stored = _western(meant.encode("cp1252").decode("cp1251").encode("utf-8"), "latin-1")
    assert _offered("title", stored) is None


@pytest.mark.parametrize("field", FIELDS)
@pytest.mark.parametrize("meant", [
    "The Baker’s Day", "I’m Not Here, It’s Late", "Hits From 80’s", "The Players’ Song", "’Round Noon", "North – South – West",
    "1970–1975", "Stories… Again", "Return … (Again)", "“Quoted” Song", "L’Été – Fin",
])
def test_windows_punctuation_read_as_latin_1_is_offered_as_written(meant, field):
    stored = meant.encode("cp1252").decode("latin-1")
    assert _offered(field, stored) == meant
    assert repair_display_text(stored) == meant
    assert collect_text_repairs(stored) == [meant]


@pytest.mark.parametrize("text", [
    "One\x81Two", "One\x8dTwo", "Baker\x92s\x90 Day", "One \x92 Two", "One\x96 Two", "One\x80", "It\x92's One", "\x83e\x83X\x83g",
])
def test_a_control_character_that_is_no_fitting_punctuation_stays(text):
    assert _offered("title", text) is None
    assert repair_display_text(text) == text


def test_the_scan_reads_an_artist_credit_misread_twice():
    stored = _western(_western("Клин".encode("utf-8"), "latin-1").encode("utf-8"), "latin-1")
    credits = derive_readable_artist_credits({"artist": stored, "album_artist": stored})
    assert (credits["artist"], credits["album_artist"]) == ("Клин", "Клин")
