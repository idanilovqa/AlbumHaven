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


def test_a_read_looks_its_families_up_by_key():
    """Neal Morse search (owner, 2026-12-09): joined to the names they follow from, the families and their members
    were read by a sequential scan of every family or alias in the library (6k rows each) on each read. Both are
    read by primary key."""
    from music_app.services.search_alias_maps import _keyed_alias_entries_sql

    for by_pattern in (False, True):
        sql = " ".join(_keyed_alias_entries_sql(by_pattern=by_pattern).split())
        families = sql.split("families as materialized (", 1)[1].split("), members as (", 1)[0]
        assert "entry.section = 'canonical_to_aliases'" in families
        # One probe of the primary key per name: against an array of names the planner counts on ten of them and
        # reads a table of a few pages whole.
        assert "entry.entry_key = wanted.canonical offset 0" in families
        members = sql.split("), members as (", 1)[1].split(") select ", 1)[0]
        assert "entry.section = 'alias_to_canonical'" in members
        assert "entry.entry_key = family_members.name offset 0" in members
        assert "any(array(" not in sql
        assert "canonicals" not in sql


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


def _keyed_rows(publication):
    return [
        {"section": "alias_to_canonical", "entry_key": "OWNER.", "payload": "Owner",
         "folded_key": "owner.", "canonical": "Owner"},
        {"section": "canonical_to_aliases", "entry_key": "Owner", "payload": ["Owner", "OWNER."],
         "folded_key": None, "canonical": "Owner"},
        {"section": "publication", "entry_key": publication, "payload": None, "folded_key": None, "canonical": None},
    ]


def test_a_warm_request_serves_names_and_queries_from_the_publications_cache(monkeypatch):
    monkeypatch.setattr(search_alias_maps, "ANSWER_CACHE", search_alias_maps._AliasAnswerCache())
    first = _Connection(_keyed_rows("lib:7"))
    cold = KeyedAliasMaps(first, publication="lib:7")
    cold.include_query("own")
    cold.include_names(["OWNER.", "Nobody"])

    warm_connection = _Connection([])
    warm = KeyedAliasMaps(warm_connection, publication="lib:7")
    warm.include_query("own")
    warm.include_names(["Owner.", "nobody"])

    assert warm_connection.calls == [], "a warm request reads no aliases"
    assert warm.alias_to_canonical == {"OWNER.": "Owner"}
    assert warm.canonical_to_aliases == {"Owner": ["Owner", "OWNER."]}
    assert len(first.calls) == 2


def test_a_new_publication_reads_again_and_a_read_from_another_publication_is_not_kept(monkeypatch):
    monkeypatch.setattr(search_alias_maps, "ANSWER_CACHE", search_alias_maps._AliasAnswerCache())
    KeyedAliasMaps(_Connection(_keyed_rows("lib:7")), publication="lib:7").include_names(["OWNER."])

    newer = _Connection(_keyed_rows("lib:9"))
    KeyedAliasMaps(newer, publication="lib:8").include_names(["OWNER."])
    assert len(newer.calls) == 1, "publication 8 does not see publication 7's answers"

    again = _Connection(_keyed_rows("lib:9"))
    KeyedAliasMaps(again, publication="lib:8").include_names(["OWNER."])
    assert len(again.calls) == 1, "rows read under publication 9 were not kept for a request at 8"


def test_the_answer_cache_is_bounded(monkeypatch):
    cache = search_alias_maps._AliasAnswerCache(max_names=2)
    cache.store_names("p", {"a": (), "b": (), "c": ()})
    assert set(cache.names("p", ["a", "b", "c"])) == {"b", "c"}


def test_a_cold_root_snapshot_on_the_owners_library_fits_without_evicting_queries():
    cache = search_alias_maps._AliasAnswerCache()
    cache.store_query("p", ("%own%",), ())
    cache.store_names("p", {"warm": ()})
    # About 19k alias names on the owner's library, all read by one cold root gallery snapshot.
    cache.store_names("p", {f"artist {index}": () for index in range(19_000)})

    assert cache.query("p", ("%own%",)) == ()
    assert set(cache.names("p", ["warm", "artist 0", "artist 18999"])) == {"warm", "artist 0", "artist 18999"}
