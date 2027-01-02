"""The Edits Queue search: what a change is found by, what a typed query asks, and the pages a search lists."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from music_app.services.musicbrainz_corrections import MusicBrainzCorrectionService
from music_app.services.musicbrainz_corrections_search import (
    QUERY_MAX_LENGTH, QUERY_MAX_WORDS, QUERY_WORD_MIN, SEARCH_ROW_LIMIT, _key, joined_kinds, row_search_text,
    search_patterns, search_text, shared_values)
from music_app.services.view_search import search_terms_match_fields

NOW = datetime(2026, 5, 1, 12, tzinfo=timezone.utc)
KEYS = json.loads((Path(__file__).parents[1] / "fixtures" / "edits-queue-search-keys.json").read_text("utf-8"))["keys"]
ALBUM = {"artist_name": "Mira Vale", "title": "Copper Hills", "tracks": [
    {"track_number": 5, "disc_number": None, "title": "low water"},
    {"track_number": 6, "disc_number": None, "title": "harbor bells"},
    {"track_number": 6, "disc_number": 2, "title": "Quiet Pier"}]}


@pytest.mark.parametrize("name,key", KEYS)
def test_a_names_key_ignores_case_latin_accents_punctuation_and_spacing(name, key):
    assert _key(name) == key


def test_a_change_is_found_by_its_albums_artist_and_title_its_song_and_both_values():
    row = {"field": "artist", "disc_number": 1, "track_number": 6, "current_value": "Mira Vale",
           "proposed_value": "Mira Vale & Guest"}

    assert row_search_text(ALBUM, row).split("\n") == ["miravale", "copperhills", "harborbells", "miravaleguest"]
    # The song of its own disc; an album's own change names no song; a year is found by its digits.
    assert "quietpier" in row_search_text(ALBUM, {**row, "disc_number": 2})
    assert row_search_text(ALBUM, {"field": "year", "disc_number": 0, "track_number": 0, "current_value": "1998",
                                   "proposed_value": "2001"}) == "miravale\ncopperhills\n1998\n2001"
    assert search_text(["", None, "  ", "-"]) == ""


def test_a_title_and_the_edition_changing_with_it_are_one_change_with_one_text_under_the_titles_kind():
    title = {"field": "album", "kind": "album_title", "mode": "auto", "current_value": "Coper Hills (Live)",
             "proposed_value": "Copper Hills"}
    edition = {"field": "edition", "kind": "edition_suffix", "mode": "auto", "current_value": "", "proposed_value": "Live"}
    year = {"field": "year", "kind": "original_year", "mode": "auto", "current_value": "1998", "proposed_value": "2001"}
    rows = [title, edition, year]

    assert joined_kinds(rows, 9) == {"album": "album_title", "edition": "album_title"}
    assert joined_kinds([{**title, "kind": "edition_suffix"}, edition], 9) == {}, "one kind lists them together already"
    assert joined_kinds([title, {**edition, "mode": "review"}], 9) == {} and joined_kinds([edition, year], 9) == {}
    texts = {row["field"]: set(row_search_text(ALBUM, row, shared_values(rows)).split("\n")) for row in rows}
    assert texts["album"] == texts["edition"] == {"miravale", "copperhills", "coperhillslive", "live"}
    assert texts["year"] == {"miravale", "copperhills", "1998", "2001"}


@pytest.mark.parametrize("query,names,found", [
    ("harbor", ["Mira Vale", "Copper Hills", "harbor bells"], True),
    ("HARBOR  bells", ["Mira Vale", "Copper Hills", "harbor bells"], True),
    ("mira bells", ["Mira Vale", "Copper Hills", "harbor bells"], True),  # words may be in different names
    ("mira ferry", ["Mira Vale", "Copper Hills", "harbor bells"], False),  # every word must be found
    ("valecopper", ["Mira Vale", "Copper Hills"], False),  # a word never spans two names
    ("acdc", ["AC/DC"], True),
    ("deja", ["D\u00e9j\u00e0 Vu"], True),
    ("reconfort", ["R\u00e9confort"], True),  # typed without the accent
    ("R\u00c9CONF", ["Reconfort"], True),  # and typed with one the name does not have
    ("\u0431\u043e\u0438", ["\u0411\u043e\u0439"], False),  # only Latin accents fold
    # A Cyrillic title is found by a part of it, whatever the case typed.
    ("\u0424\u041e\u041d\u0410\u0420", ["\u0421\u0438\u043d\u0438\u0435 \u0444\u043e\u043d\u0430\u0440\u0438 \u0438 \u0432\u0435\u0442\u0435\u0440"], True),
    ("\u0432\u0435\u0442\u0435\u0440 \u0441\u0438\u043d", ["\u0421\u0438\u043d\u0438\u0435 \u0424\u043e\u043d\u0430\u0440\u0438 \u0438 \u0412\u0435\u0442\u0435\u0440"], True),
])
def test_a_query_finds_what_the_shared_search_rule_finds(query, names, found):
    """The stored text compared by the query's patterns answers as ``search_terms_match_fields`` does."""
    stored = search_text(names)
    patterns = [pattern.strip("%") for pattern in search_patterns(query)]

    assert all(pattern in stored for pattern in patterns) is found
    assert search_terms_match_fields(query.split(), names) is found


def test_a_name_in_any_script_is_stored_and_asked_in_ascii_so_the_index_answers_in_every_database_locale():
    """A trigram index under the "C" locale knows ASCII letters alone: a Cyrillic word must not need the locale."""
    stored = search_text(["\u0421\u0438\u043d\u0438\u0435 \u0444\u043e\u043d\u0430\u0440\u0438", "Copper Hills"])
    (pattern,) = search_patterns("\u0424\u041e\u041d\u0410\u0420")

    assert stored.isascii() and pattern.isascii()
    assert stored.splitlines()[1] == "copperhills", "an ASCII name is stored as it was"
    assert pattern.strip("%") in stored.splitlines()[0], "a part of the name is a part of its text"
    # Each letter is as long as any other, so a part never begins or ends inside a letter.
    assert len(stored.splitlines()[0]) == 7 * len("\u0441\u0438\u043d\u0438\u0435\u0444\u043e\u043d\u0430\u0440\u0438")
    # One letter of another script is word enough for the index; the three-letter rule counts typed letters.
    with pytest.raises(ValueError):
        search_patterns("\u0444\u043e")


def test_a_querys_patterns_are_one_per_word_and_an_overlong_query_is_refused():
    assert search_patterns("") == search_patterns("  ") == search_patterns("- / !") == []
    assert search_patterns(" Harbor  harbor BELLS ") == ["%harbor%", "%bells%"]
    assert len(search_patterns(" ".join(f"word{number}" for number in range(QUERY_MAX_WORDS)))) == QUERY_MAX_WORDS
    with pytest.raises(ValueError):
        search_patterns(" ".join(f"word{number}" for number in range(QUERY_MAX_WORDS + 1)))
    with pytest.raises(ValueError):
        search_patterns("x" * (QUERY_MAX_LENGTH + 1))
    # One word must be long enough for the index; shorter words beside it narrow what it found.
    assert QUERY_WORD_MIN == 3 and search_patterns("k9 harbor") == ["%k9%", "%harbor%"]
    for short in ("k9", "a b", "é"):
        with pytest.raises(ValueError):
            search_patterns(short)


class Repository:
    """The albums a search found, as ``search`` returns them."""

    def __init__(self, found, partial=False):
        self.found, self.partial, self.calls = found, partial, []

    def settings(self):
        return {"auto_submit_bulks": False, "changed_at": NOW - timedelta(minutes=30)}

    def kinds(self, *, sections):
        return {section: [{"kind": "case", "albums": 40, "rows": 90}, {"kind": "spacing", "albums": 2, "rows": 2}]
                for section in sections}, 17

    def kind_pages(self, **kwargs):
        raise AssertionError("a search reads no page of the whole queue")

    def search(self, *, sections, patterns, limit):
        self.calls.append((tuple(sections), list(patterns), limit))
        return [album for album in self.found if album["section"] in sections], self.partial


def _album(section, kind, key, rows=1, title=None):
    return {"section": section, "kind": kind, "album_key": key, "sort_title": title or key, "album_title": key,
            "rows": [{"field": "title", "disc_number": 1, "track_number": number + 1, "current_value": "x",
                      "proposed_value": "X", "kind": kind, "state": "applied"} for number in range(rows)]}


def test_a_searched_queue_counts_and_lists_everything_it_found_in_one_read_and_write_to_files_keeps_its_count():
    repository = Repository([_album("review", "case", "b", 2, "birch"), _album("review", "case", "a", 1, "cedar"),
                             _album("review", "case", "c", 1, "birch"), _album("applied", "case", "d", 3),
                             _album("applied", "spacing", "e")], partial=True)
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)

    queue = service.edits_queue_sections(query="Harbor bells", collapsed=frozenset({"spacing"}))

    review, applied = queue["sections"]["review"], queue["sections"]["applied"]
    assert review["kinds"] == [{"kind": "case", "albums": 3, "rows": 4}]
    assert applied["kinds"] == [{"kind": "case", "albums": 1, "rows": 3}, {"kind": "spacing", "albums": 1, "rows": 1}]
    # In the queue's own order: by the album's title, then its key.
    assert [album["album_key"] for album in review["pages"]["case"]["albums"]] == ["b", "c", "a"]
    # Everything found comes at once, a closed kind's too: a search has no further page.
    assert list(applied["pages"]) == ["case", "spacing"]
    assert all(page["more"] is False for part in (review, applied) for page in part["pages"].values())
    assert "section" not in review["pages"]["case"]["albums"][0]
    assert review["pages"]["case"]["albums"][0]["rows"][0]["label"], "found rows are labelled as the queue's are"
    assert queue["write_count"] == 17 and queue["partial"] is True
    # One search for both sections, with the typed words as patterns and the read's limit.
    assert repository.calls == [(("review", "applied"), ["%harbor%", "%bells%"], SEARCH_ROW_LIMIT)]
    assert SEARCH_ROW_LIMIT <= 200, "a search stays within the queue read's row budget"


def test_a_found_album_waiting_and_applied_under_one_kind_is_told_so_that_its_heading_counts_it_once():
    repository = Repository([_album("review", "case", "a"), _album("applied", "case", "a", 2), _album("applied", "case", "b"),
                             _album("review", "spacing", "b"), _album("applied", "spacing", "c")])

    found = MusicBrainzCorrectionService(repository, now=lambda: NOW).edits_queue_sections(query="harbor")["sections"]

    assert found["applied"]["kinds"] == [{"kind": "case", "albums": 2, "rows": 3, "in_both": 1},
                                         {"kind": "spacing", "albums": 1, "rows": 1}]
    assert all("in_both" not in group for group in found["review"]["kinds"])


def test_a_search_that_finds_nothing_lists_no_kind_and_an_empty_box_searches_nothing():
    service = MusicBrainzCorrectionService(Repository([]), now=lambda: NOW)

    queue = service.edits_queue(section="review", query="lighthouse")

    assert queue["kinds"] == [] and queue["pages"] == {} and queue["partial"] is False and queue["write_count"] == 17

    class Whole(Repository):
        def kind_pages(self, **kwargs):
            return {kind: {"albums": [], "more": False} for kind in kwargs["kinds"]}

        def search(self, **kwargs):
            raise AssertionError("an empty search box searches nothing")

    whole = MusicBrainzCorrectionService(Whole([]), now=lambda: NOW).edits_queue_sections(query="  ")
    assert "partial" not in whole and [kind["kind"] for kind in whole["sections"]["review"]["kinds"]] == ["case", "spacing"]
