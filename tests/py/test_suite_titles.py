"""A suite's parts in track titles: one parser for the matcher and the Edits Queue's compare."""
from __future__ import annotations

import pytest

from music_app.services.suite_titles import SuitePart, album_suites, parse_suite_title, strip_suite, suite_key


@pytest.mark.parametrize("title,name,index,kind,numeral,song,placement", [
    ("One: Glass Harbor", "", 1, "word", "One", "Glass Harbor", "prefix"),
    ("Two - Glass Harbor", "", 2, "word", "Two", "Glass Harbor", "prefix"),
    ("Three: Lantern Field - The Crossing", "Lantern Field", 3, "word", "Three", "The Crossing", "prefix"),
    ("Lantern Field, Part 1 - The Crossing", "Lantern Field", 1, "part", "1", "The Crossing", "suffix"),
    ("Lantern Field, Part IV - The Crossing", "Lantern Field", 4, "part", "IV", "The Crossing", "suffix"),
    ("Lantern Field II: The Crossing", "Lantern Field", 2, "roman", "II", "The Crossing", "suffix"),
    ("Lantern Field 3: The Crossing", "Lantern Field", 3, "arabic", "3", "The Crossing", "suffix"),
    ("Lantern Field Part 2", "Lantern Field", 2, "part", "2", "", "suffix"),
    ("Lantern Field Part III", "Lantern Field", 3, "part", "III", "", "suffix"),
    ("Lantern Field (Part 1)", "Lantern Field", 1, "part", "1", "", "suffix"),
    ("Lantern Field (Part II)", "Lantern Field", 2, "part", "II", "", "suffix"),
    ("Lantern Field Part One: The Crossing", "Lantern Field", 1, "part", "One", "The Crossing", "suffix"),
    ("Lantern Field, Pt. 2", "Lantern Field", 2, "part", "2", "", "suffix"),
    ("Lantern Field A) The Crossing", "Lantern Field", 1, "letter", "A", "The Crossing", "suffix"),
    ("Lantern Field B)", "Lantern Field", 2, "letter", "B", "", "suffix"),
    ("Lantern Field1", "Lantern Field", 1, "arabic", "1", "", "suffix"),
    ("Lantern Field 2", "Lantern Field", 2, "arabic", "2", "", "suffix"),
    ("Lantern Field (3)", "Lantern Field", 3, "arabic", "3", "", "suffix"),
    ("Lantern Field — Part 2 — The Crossing", "Lantern Field", 2, "part", "2", "The Crossing", "suffix"),
])
def test_each_suite_form_gives_its_name_index_and_song(title, name, index, kind, numeral, song, placement):
    part = parse_suite_title(title)

    assert part is not None
    assert (part.name, part.index, part.kind, part.numeral, part.song, part.placement) == (
        name, index, kind, numeral, song, placement)


@pytest.mark.parametrize("title,part_numeral", [
    ("Lantern Field, Part 1", "arabic"), ("Lantern Field, Part IV", "roman"), ("Lantern Field Part One", "word")])
def test_a_part_index_says_how_its_number_is_written(title, part_numeral):
    assert parse_suite_title(title).part_numeral == part_numeral


@pytest.mark.parametrize("title", [
    "Glass Harbor", "", "   ", "Part 2", "1. Glass Harbor", "01 - Glass Harbor", "Lantern Field (Live)",
    "Lantern Field Part Zero", "Lantern Field 0", "Lantern Field a) The Crossing",
])
def test_a_title_without_a_suite_index_is_no_part(title):
    assert parse_suite_title(title) is None


def test_a_suite_holds_two_or_more_titles_sharing_its_name_with_ascending_indexes():
    titles = ["Opening", "Lantern Field I: The Crossing", "Lantern Field II: Low Tide", "Lantern Field III", "Closing"]

    found = album_suites(titles)

    assert [part and (part.name, part.index) for part in found] == [
        None, ("Lantern Field", 1), ("Lantern Field", 2), ("Lantern Field", 3), None]


@pytest.mark.parametrize("titles", [
    ["Opening", "Here Am I", "Closing"],  # a lone Roman "I" is a word, not a suite
    ["Lantern Field 2", "Closing"],  # a lone number is a take or a sequel
    ["Lantern Field 2", "Lantern Field 1"],  # descending: not one suite
    ["Lantern Field 1", "Lantern Field 1"],  # the same index twice
])
def test_titles_that_only_look_numbered_hold_no_suite(titles):
    assert album_suites(titles) == [None] * len(titles)


def test_a_suite_numbered_in_words_in_front_is_one_suite_with_or_without_a_shared_name():
    unnamed = album_suites(["One: Glass Harbor", "Two: Salt Road", "Three: Open Water"])
    named = album_suites(["One: Lantern Field - Glass Harbor", "Two: Lantern Field - Salt Road", "Coda"])

    assert [(part.name, part.index, part.song) for part in unnamed] == [
        ("", 1, "Glass Harbor"), ("", 2, "Salt Road"), ("", 3, "Open Water")]
    assert [part and (part.name, part.index, part.song) for part in named] == [
        ("Lantern Field", 1, "Glass Harbor"), ("Lantern Field", 2, "Salt Road"), None]


def test_a_suite_name_groups_across_case_punctuation_and_part_forms():
    found = album_suites(["Lantern Field, Part 1", "LANTERN FIELD (Part 2)", "lantern-field Part Three"])

    assert [part.index for part in found] == [1, 2, 3]
    assert len({suite_key(part)[0] for part in found}) == 1


def test_a_suite_key_is_the_same_whatever_form_names_the_index():
    forms = ["Lantern Field, Part 2", "Lantern Field II", "Lantern Field 2:", "Lantern Field B)", "Lantern Field (Part Two)"]

    assert {suite_key(parse_suite_title(form)) for form in forms} == {("lantern field", 2)}


def test_stripping_the_suite_leaves_the_song_or_the_whole_title_when_there_is_none():
    assert strip_suite("Lantern Field II: Low Tide", parse_suite_title("Lantern Field II: Low Tide")) == "Low Tide"
    assert strip_suite("One: Glass Harbor", parse_suite_title("One: Glass Harbor")) == "Glass Harbor"
    assert strip_suite("Lantern Field III", parse_suite_title("Lantern Field III")) == "Lantern Field III"
    assert strip_suite("Glass Harbor", None) == "Glass Harbor"


def test_a_suite_part_is_a_frozen_value():
    part = parse_suite_title("Lantern Field II")

    assert isinstance(part, SuitePart)
    with pytest.raises(AttributeError):
        part.index = 3  # type: ignore[misc]
