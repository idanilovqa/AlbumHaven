"""A suite's parts in track titles: one parser for the matcher and the Edits Queue's compare."""
from __future__ import annotations

import pytest

from music_app.services.suite_titles import (
    SuitePart, album_suites, parse_suite_title, song_separator, strip_suite, suite_form, suite_key, suite_name_in,
    suite_runs, suite_title)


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
    ("Vela (Part 1) Tide", "Vela", 1, "part", "1", "Tide", "suffix"),
    ("Vela (Part II) Gulls", "Vela", 2, "part", "II", "Gulls", "suffix"),
    ("Vela (Part 3): Gulls", "Vela", 3, "part", "3", "Gulls", "suffix"),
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
    "Lantern Field Part Zero", "Lantern Field 0", "Lantern Field a) The Crossing", "Lantern Field Part 2 Tide",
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
    ["Lantern Field 2", "Lantern Field 3"],  # a suite is numbered from its first part
    ["Symphony No. 1", "Symphony No. 2"],  # a catalogue number is no suite index
    ["Track 1", "Track 2"], ["Song 1", "Song 2"], ["Untitled 1", "Untitled 2"],  # generic numbered titles are no suite
    ["Pista 1", "Pista 2"], ["Spår 1", "Spår 2"], ["Дорожка 1", "Дорожка 2"],  # nor what a ripping program writes
    ["Two: Glass Harbor", "Three: Salt Road"],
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


@pytest.mark.parametrize("title,form", [
    ("Lantern Field1", "Lantern Field I"),
    ("Lantern Field 2: Low Tide", "Lantern Field II: Low Tide"),
    ("Lantern Field (3)", "Lantern Field, Part 3"),
    ("Lantern Field A) The Crossing", "Lantern Field, Part I - The Crossing"),
    ("Lantern Field B): Low Tide", "Lantern Field, Part II: Low Tide"),
    ("Lantern Field (Part 2)", "Lantern Field, Part 2"),
    ("Vela (Part 1) Tide", "Vela, Part 1 - Tide"),
    ("Vela (Part II) Gulls", "Vela, Part II - Gulls"),
    ("Lantern Field Part III", "Lantern Field, Part III"),
    ("Lantern Field Part One: The Crossing", "Lantern Field, Part One: The Crossing"),
    ("Lantern Field: Part 4 - Low Tide", "Lantern Field, Part 4 - Low Tide"),
    ("Lantern Field II: Low Tide", "Lantern Field II: Low Tide"),
    ("One: Glass Harbor", "One: Glass Harbor"),
])
def test_a_suite_title_takes_the_one_form_for_its_index(title, form):
    # A bare number becomes Roman; a letter, a bracketed number and any "Part" read ", Part"; words, Roman
    # numerals and an index in front stay as written.
    assert suite_form(title, parse_suite_title(title)) == form


def _rule(local, remote):
    local_part, remote_part = parse_suite_title(local), parse_suite_title(remote)
    return suite_title(local, local_part, remote, remote_part)


@pytest.mark.parametrize("local,remote,proposed", [
    # The local tags name the suite and the release does not: its name and index stay, the song is corrected.
    ("One: Glass Harbor", "Glass Harbour", "One: Glass Harbour"),
    ("Lantern Field 1 - Glass Harbor", "Glass Harbour", "Lantern Field I - Glass Harbour"),
    # One naming no song of its own keeps its name and index and takes the release's song after it.
    ("Lantern Field III", "The Crossing", "Lantern Field III - The Crossing"),
    ("Lantern Field (3)", "Lantern Field", "Lantern Field, Part 3"),
    # The release names the suite and the local tags do not: the release's titles, in the one form.
    ("Glass Harbor", "Lantern Field, Part 1 - Glass Harbour", "Lantern Field, Part 1 - Glass Harbour"),
    ("Glass Harbor", "Lantern Field A) Glass Harbour", "Lantern Field, Part I - Glass Harbour"),
    # Both name it: the release's form, number words kept from either side, a song kept where only one has it.
    ("Lantern Field 1", "Lantern Field A)", "Lantern Field, Part I"),
    ("Lantern Field Part One", "Lantern Field, Part 1", "Lantern Field, Part One"),
    ("Lantern Field, Part 1", "Lantern Field, Part One", "Lantern Field, Part One"),
    ("Lantern Field, Part 1 - Glass Harbor", "Lantern Field, Part I", "Lantern Field, Part I - Glass Harbor"),
    ("Lantern Field II: Low Tyde", "Lantern Field II: Low Tide", "Lantern Field II: Low Tide"),
    # A named index stays against a release form that is rewritten anyway.
    ("Lantern Field, Part I", "Lantern Field (1)", "Lantern Field, Part I"),
    ("Lantern Field Part 1", "Lantern Field (1)", "Lantern Field, Part 1"),
    # Neither: the release's title.
    ("Glass Harbor", "Glass Harbour", "Glass Harbour"),
])
def test_whichever_side_names_the_suite_keeps_it(local, remote, proposed):
    assert _rule(local, remote) == proposed


def test_a_song_added_to_a_part_follows_the_separator_its_suite_already_uses():
    part = parse_suite_title("Lantern Field III")

    assert suite_title("Lantern Field III", part, "The Crossing", None, separator=": ") == "Lantern Field III: The Crossing"
    assert song_separator(parse_suite_title("Lantern Field II: Low Tide")) == ": "
    assert song_separator(parse_suite_title("Lantern Field - II - Low Tide")) == " - "
    assert song_separator(part) is None


@pytest.mark.parametrize("title,index,kind", [
    ("Lantern Field Part III", 3, "part"), ("Lantern Field Part I", 1, "part"),  # III never reads as I
    ("Lantern Field, Pt.1", 1, "part"), ("Lantern Field (II)", 2, "roman"), ("Lantern Field XXXIX", 39, "roman"),
])
def test_the_matchers_cases_read_their_index(title, index, kind):
    part = parse_suite_title(title)

    assert (part.name, part.index, part.kind) == ("Lantern Field", index, kind)


def test_a_bracketed_roman_index_reads_part_like_a_bracketed_number():
    assert suite_form("Lantern Field (II)", parse_suite_title("Lantern Field (II)")) == "Lantern Field, Part II"


@pytest.mark.parametrize("titles", [
    ["I Wonder", "Here Am I"],  # the pronoun "I" is no index
    ["One Way Out", "Two Way Street"],  # a number word counts only in front of a separator or after "Part"
    ["Lantern Field XL", "Lantern Field XLI"],  # Roman indexes run 1 to 39
])
def test_words_that_only_look_like_indexes_hold_no_suite(titles):
    assert album_suites(titles) == [None] * len(titles)


def test_suite_runs_are_consecutive_tracks_of_one_suite_with_indexes_rising_by_one():
    titles = ["Opening", "Cords I", "Cords II", "Cords III", "Interlude", "Cords IV", "Coda",
              "One: Glass Harbor", "Two: Salt Road"]

    # end is exclusive; a track between two parts ends the run, and the parts after it start another.
    assert suite_runs(titles) == [(1, 4, "Cords"), (5, 6, "Cords"), (7, 9, "")]


def test_a_title_names_a_suite_when_it_holds_the_name_as_whole_words():
    assert suite_name_in("Cords (Suite in Five Parts)", "cords")
    assert suite_name_in("CORDS: a suite", "Cords")
    assert not suite_name_in("Discords", "Cords")
    assert not suite_name_in("Cords", "")


def test_a_bracketed_part_followed_by_its_song_is_a_suite_part():
    found = album_suites(["Vela (Part 1) Tide", "Vela (Part 2) Gulls", "Vela (Part 3)"])

    assert [(part.name, part.index, part.song) for part in found] == [
        ("Vela", 1, "Tide"), ("Vela", 2, "Gulls"), ("Vela", 3, "")]
    assert suite_runs(["Vela (Part 1) Tide", "Vela (Part 2) Gulls"]) == [(0, 2, "Vela")]
