"""The keyed alias reads of a search (owner, 2026-12-04), without a database."""
from __future__ import annotations

from music_app.services import search_alias_maps
from music_app.services.search_alias_maps import KeyedAliasMaps, _folded_variants, _query_patterns


class _Connection:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def execute(self, sql, params):
        self.calls.append(params)
        return type("Cursor", (), {"fetchall": lambda _self: list(self.rows)})()


def test_names_fold_as_the_0341_indexes_do_for_either_postgres_case_folding():
    assert _folded_variants("  Sigur   Rós ") == {"sigur ros"}
    # Postgres 18 folds case with casefold, earlier versions with lower: both are asked for.
    assert _folded_variants("Weiß") == {"weiß", "weiss"}
    assert _folded_variants("Й") == {"й"}, "Cyrillic letters keep their marks"
    assert _folded_variants("  ") == set()


def test_a_query_matches_literally_unless_it_carries_like_wildcards():
    assert _query_patterns("Sigur Rós") == ["%sigur ros%"]
    assert _query_patterns("a\\b") == ["%a\\\\b%"]
    # One matcher applies a wildcard query as a LIKE pattern, the others literally; the pattern covers both.
    assert _query_patterns("be_a") == ["%be_a%"]
    assert _query_patterns("") == []


def test_maps_grow_in_place_and_ask_for_each_name_once():
    connection = _Connection([
        {"section": "alias_to_canonical", "entry_key": "OWNER.", "payload": "Owner"},
        {"section": "canonical_to_aliases", "entry_key": "Owner", "payload": ["Owner", "OWNER."]},
    ])
    maps = KeyedAliasMaps(connection)
    held = maps.alias_to_canonical

    maps.include_names(["OWNER.", "owner."])
    maps.include_names(["Owner.", "OWNER."])

    assert held is maps.alias_to_canonical and held == {"OWNER.": "Owner"}
    assert maps.canonical_to_aliases == {"Owner": ["Owner", "OWNER."]}
    assert len(connection.calls) == 1, "a name already asked for is not read again"
    assert connection.calls[0] == {"patterns": [], "folded_names": ["owner."]}


def test_a_query_read_asks_by_pattern():
    connection = _Connection([])
    maps = KeyedAliasMaps(connection)

    maps.include_query("Rós")

    assert connection.calls == [{"patterns": ["%ros%"], "folded_names": []}]


def test_include_alias_names_leaves_whole_maps_alone():
    whole = {"alias_to_canonical": {"A": "B"}, "canonical_to_aliases": {}}
    search_alias_maps.include_alias_names(whole, ["anything"])
    assert whole == {"alias_to_canonical": {"A": "B"}, "canonical_to_aliases": {}}


def test_row_artist_names_reads_each_rows_artist_and_featured_credits():
    rows = [
        {"artist_name": "Owner", "album_featured_artists": '[{"artist_name": "Guest"}]'},
        {"artist_name": " ", "album_artist": "Other"},
    ]
    assert search_alias_maps.row_artist_names(rows) == {"Owner", "Guest", "Other"}
