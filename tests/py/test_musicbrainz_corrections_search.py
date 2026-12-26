"""The Edits Queue search: what a change is found by, what a typed query asks, and the pages a search lists."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from music_app.services.musicbrainz_corrections import EDITS_QUEUE_PAGE_ROWS, MusicBrainzCorrectionService
from music_app.services.musicbrainz_corrections_search import (
    QUERY_MAX_LENGTH, QUERY_MAX_WORDS, SEARCH_ROW_LIMIT, _key, row_search_text, search_patterns, search_text)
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
    # The song of its own disc; an album's own change names no song; a bare number is no name.
    assert "quietpier" in row_search_text(ALBUM, {**row, "disc_number": 2})
    assert row_search_text(ALBUM, {"field": "year", "disc_number": 0, "track_number": 0, "current_value": "1998",
                                   "proposed_value": "2001"}) == "miravale\ncopperhills"
    assert search_text(["", None, "  ", "7"]) == ""


@pytest.mark.parametrize("query,names,found", [
    ("harbor", ["Mira Vale", "Copper Hills", "harbor bells"], True),
    ("HARBOR  bells", ["Mira Vale", "Copper Hills", "harbor bells"], True),
    ("mira bells", ["Mira Vale", "Copper Hills", "harbor bells"], True),  # words may be in different names
    ("mira ferry", ["Mira Vale", "Copper Hills", "harbor bells"], False),  # every word must be found
    ("valecopper", ["Mira Vale", "Copper Hills"], False),  # a word never spans two names
    ("acdc", ["AC/DC"], True),
    ("deja", ["D\u00e9j\u00e0 Vu"], True),
    ("\u0431\u043e\u0438", ["\u0411\u043e\u0439"], False),  # only Latin accents fold
])
def test_a_query_finds_what_the_shared_search_rule_finds(query, names, found):
    """The stored text compared by the query's patterns answers as ``search_terms_match_fields`` does."""
    stored = search_text(names)
    patterns = [pattern.strip("%") for pattern in search_patterns(query)]

    assert all(pattern in stored for pattern in patterns) is found
    assert search_terms_match_fields(query.split(), names) is found


def test_a_querys_patterns_are_one_per_word_and_an_overlong_query_is_refused():
    assert search_patterns("") == search_patterns("  ") == search_patterns("- / !") == []
    assert search_patterns(" Harbor  harbor BELLS ") == ["%harbor%", "%bells%"]
    assert len(search_patterns(" ".join(f"w{number}" for number in range(QUERY_MAX_WORDS)))) == QUERY_MAX_WORDS
    with pytest.raises(ValueError):
        search_patterns(" ".join(f"w{number}" for number in range(QUERY_MAX_WORDS + 1)))
    with pytest.raises(ValueError):
        search_patterns("x" * (QUERY_MAX_LENGTH + 1))


class Repository:
    """Stored groups a search found, as ``search`` returns them, and the pages asked of them."""

    def __init__(self, found, partial=False):
        self.found, self.partial, self.calls = found, partial, []

    def settings(self):
        return {"auto_submit_bulks": False, "changed_at": NOW - timedelta(minutes=30)}

    def kinds(self, *, section):
        self.calls.append(("kinds", section))
        return [{"kind": "case", "albums": 40, "rows": 90}, {"kind": "spacing", "albums": 2, "rows": 2}], 17

    def kind_pages(self, **kwargs):
        raise AssertionError("a search reads no page of the whole queue")

    def search(self, *, sections, patterns, limit):
        self.calls.append(("search", tuple(sections), list(patterns), limit))
        return [group for group in self.found if group["section"] in sections], self.partial

    def search_pages(self, *, section, listed, patterns, limit):
        self.calls.append(("search_pages", section, [dict(entry) for entry in listed], list(patterns), limit))
        pages = {}
        for entry in listed:
            page = pages.setdefault(entry["kind"], {"albums": [], "more": False, "reached": True})
            if entry["kept"] and len(page["albums"]) < limit:
                page["albums"].append({"album_key": entry["album_key"], "sort_title": entry["sort_title"], "rows": []})
            else:
                page["more"] = True
        return pages


def _group(section, kind, key, rows=1, title=None):
    return {"section": section, "kind": kind, "album_key": key, "rows": rows, "sort_title": title or key}


def test_a_searched_queue_counts_and_lists_only_what_was_found_and_write_to_files_keeps_the_whole_queues_count():
    repository = Repository([_group("review", "case", "b", 2), _group("review", "case", "a"),
                             _group("applied", "case", "c", 3), _group("applied", "spacing", "d")], partial=True)
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)

    queue = service.edits_queue_sections(query="Harbor bells", collapsed=frozenset({"spacing"}))

    assert queue["sections"]["review"]["kinds"] == [{"kind": "case", "albums": 2, "rows": 3}]
    assert queue["sections"]["applied"]["kinds"] == [{"kind": "case", "albums": 1, "rows": 3},
                                                     {"kind": "spacing", "albums": 1, "rows": 1}]
    assert [album["album_key"] for album in queue["sections"]["review"]["pages"]["case"]["albums"]] == ["a", "b"]
    assert list(queue["sections"]["applied"]["pages"]) == ["case"], "a closed kind's page waits"
    assert queue["write_count"] == 17 and queue["partial"] is True
    # One search for both sections, with the typed words as patterns and the read's limit.
    assert [call for call in repository.calls if call[0] == "search"] == [
        ("search", ("review", "applied"), ["%harbor%", "%bells%"], SEARCH_ROW_LIMIT)]
    assert "partial" not in MusicBrainzCorrectionService(_Whole(), now=lambda: NOW).edits_queue_sections()


class _Whole(Repository):
    def __init__(self):
        super().__init__([])

    def kind_pages(self, **kwargs):
        return {kind: {"albums": [], "more": False} for kind in kwargs["kinds"]}

    def search(self, **kwargs):
        raise AssertionError("an empty search box searches nothing")


def test_a_searchs_next_page_follows_the_previous_pages_last_album_and_ends_at_about_a_pages_rows():
    rows = EDITS_QUEUE_PAGE_ROWS // 2
    found = [_group("review", "case", f"k{number}", rows, f"title {number}") for number in range(5)]
    repository = Repository(found)
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)

    first = service.edits_queue_page(section="review", kind="case", after=None, limit=50, query="title")
    after = ("title 1", "k1")
    second = service.edits_queue_page(section="review", kind="case", after=after, limit=50, query="title")

    # Two albums fill a page's rows; the third is only what says more follow.
    assert [album["album_key"] for album in first["albums"]] == ["k0", "k1"] and first["more"] is True
    assert [album["album_key"] for album in second["albums"]] == ["k2", "k3"] and second["more"] is True
    last = service.edits_queue_page(section="review", kind="case", after=("title 3", "k3"), limit=50, query="title")
    assert [album["album_key"] for album in last["albums"]] == ["k4"] and last["more"] is False
    assert service.edits_queue_page(section="review", kind="spacing", after=None, limit=50, query="title") == {
        "albums": [], "more": False}


def test_a_searchs_page_asks_for_at_most_one_album_more_than_it_lists():
    found = [_group("applied", "case", f"k{number:03}") for number in range(300)]
    repository = Repository(found)
    service = MusicBrainzCorrectionService(repository, now=lambda: NOW)

    page = service.edits_queue_page(section="applied", kind="case", after=None, limit=20, query="k")

    asked = next(call for call in repository.calls if call[0] == "search_pages")
    assert len(asked[2]) == 21 and len(page["albums"]) == 20 and page["more"] is True
