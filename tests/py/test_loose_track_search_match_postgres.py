"""Decision A (owner, 2026-11-29): a search answer says whether any loose track matches, from an indexed lookup in
the Loose Tracks store (0318), so the Loose Tracks dot shows with the search's first results frame."""
from __future__ import annotations

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)


@pytest.fixture
def store(watcher_repair_inventory):
    from music_app.services import library_browse_postgres as browse, loose_track_store

    fixture = watcher_repair_inventory
    fixture.seed(
        fixture.entry("Owner/Loose/Hidden Rarity.flac", album="", artist="Sigur Rós"),
        fixture.entry("Owner/Loose/100% Pure_Take.flac", album=""),
        fixture.entry("Owner/Album/01.flac", album="Kept Album"),
    )
    fixture.repository = browse.PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect)
    loose_track_store.prepare(fixture.repository._inventory_repository, fixture.repository._owned_connection_context)

    def match(query):
        with fixture.repository._owned_connection_context() as connection:
            return fixture.repository._library_loose_tracks_search_match(connection, {"q": query})

    fixture.match = match
    return fixture


def _library_read_matches(fixture, query):
    payload = fixture.repository.build_library_loose_tracks_payload(query_params={"q": query})
    return bool(payload["library_non_album_tracks"])


@pytest.mark.parametrize("query", [
    "rarity",          # title, any case
    "hidden rarity",   # file stem
    "sigur ros",       # artist, accents folded
    "100% pure_take",  # LIKE wildcards are literal
    "2026",            # year
    "kept album",      # an album track is not loose
    "rar%ity",         # a literal wildcard matches nothing
    "Nothing Here",
])
def test_live_the_search_answer_agrees_with_the_loose_tracks_read(store, query):
    assert store.match(query) is _library_read_matches(store, query)


def test_live_the_search_answer_waits_while_the_store_is_not_ready(store):
    from music_app.services import loose_track_store

    with store.repository._owned_connection_context() as connection:
        connection.execute(
            "update library.non_album_track_store_state set builder_version = %(old)s",
            {"old": loose_track_store.BUILDER_VERSION - 1},
        )
        connection.commit()
    assert store.match("rarity") is None, "the page's own Loose Tracks read answers instead"


def test_live_the_lookup_reads_the_store_through_its_indexes(store):
    from music_app.services import loose_track_store

    # A library-sized store of rows as wide as stored tracks; they match no search, as most of a real one's do.
    with isolatedPostgres._connect(store.setup_url) as connection:
        connection.execute(
            """insert into library.non_album_track_rows (library_id, track_id, track, search_folded, search_plain)
               select library_id, 1000000 + n,
                 jsonb_build_object('files', jsonb_build_array(jsonb_build_object('file_entry', repeat(md5(n::text), 20)))),
                 'artist ' || md5(n::text), md5(n::text)
               from (select distinct library_id from library.non_album_track_rows) library,
                 generate_series(1, 20000) n"""
        )
        connection.commit()
        # As autovacuum leaves a steady store: its GIN pending lists merged and its statistics current.
        connection.autocommit = True
        connection.execute("vacuum analyze library.non_album_track_rows")
    plans = []
    with store.repository._owned_connection_context() as connection:
        execute = connection.execute

        class Explaining:
            def execute(self, sql, params=None):
                if "search_folded like" in sql:
                    plans.extend(row["QUERY PLAN"] for row in execute("explain " + sql, params))
                return execute(sql, params)

        loose_track_store.read_search_candidates(
            Explaining(), folded_pattern="%rarity%", plain_pattern="%rarity%", artist_keys=["a:owner"], limit=50,
        )
    plan = "\n".join(plans)
    assert "Seq Scan on non_album_track_rows" not in plan, plan
    for index in ("non_album_track_rows_search_folded_trgm", "non_album_track_rows_search_plain_trgm",
                  "non_album_track_rows_scope_keys"):
        assert index in plan, plan


def test_live_a_searching_loose_tracks_read_reads_only_what_the_indexes_match(store, monkeypatch):
    """Search latency (owner, 12-01): a search's Loose Tracks read took 1.2-2.4 s reading the library-wide list for
    0 tracks. It reads only the candidates the store's indexes can match; an unsearched read keeps the list."""
    from music_app.services import loose_track_store

    whole_list = loose_track_store.read_candidates
    monkeypatch.setattr(loose_track_store, "read_candidates",
                        lambda *_a, **_k: pytest.fail("a search read the library-wide list"))
    assert _library_read_matches(store, "rarity") is True
    assert _library_read_matches(store, "Nothing Here") is False

    monkeypatch.setattr(loose_track_store, "read_candidates", whole_list)
    assert _library_read_matches(store, "") is True
