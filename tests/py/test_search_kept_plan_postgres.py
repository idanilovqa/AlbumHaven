"""A connection plans the search statement once and keeps the plan for every text that holds a trigram; a shorter or
non-Latin one is planned for itself (real isolated PostgreSQL): every kind of search gives the rows, in the order, of a plan made for its own values, also after the tables' statistics or indexes change,
and the planner setting never outlives the statement."""
from __future__ import annotations

import json

import psycopg
import pytest

from music_app.services import library_browse_postgres as browse
from tests.e2e.support import isolatedPostgres
from tests.py.search_doubles import explain_kept_plan
from tests.py.test_isolated_postgres_live import _dedicated_database_urls_or_skip
from tests.py.test_musicbrainz_release_identity_postgres import NOW, _seed

GROUP = "00000000-0000-4000-8000-0000000000b1"
RELEASE = "00000000-0000-4000-8000-0000000000c1"
SERIES = "00000000-0000-4000-8000-0000000000d1"
# What a search finds: the album keys, in the answer's order whatever that is.
SEARCHES = {
    "short artist name": ("amberline", {"rel-cedar", "rel-harbor", "rel-harbor-deluxe"}),
    "several words": ("amber cedar", {"rel-cedar"}),
    "many albums": ("common", {f"common-{number}" for number in range(60)}),
    "one letter": ("ю", {"rel-cyrillic"}),
    "two letters": ("db", {"rel-odd"}),
    "cyrillic": ("еверный", {"rel-cyrillic"}),
    "latin form of a cyrillic title": ("severnyy", {"rel-cyrillic"}),
    "series name": ("lantern tales", {"rel-cedar"}),
    "credited name": ("ivory lantern", {"rel-cedar"}),
    "corrected title": ("willow gate", {"rel-else"}),
    "corrected song artist": ("fennel row", {"rel-else"}),
    "an album of several editions": ("harbor field", {"rel-harbor", "rel-harbor-deluxe"}),
    "song title": ("quartz song", {"rel-odd"}),
    "file name": ("plainfile", {"rel-odd"}),
    "missing album": ("nothing", {"rel-none"}),
    "wildcard": ("amber%cedar", {"rel-cedar"}),
    "nothing": ("zzqqxx nowhere", set()),
}
# The answer of the statement as it stood before its lists of found albums became one hashed list and its track
# counts came from the grouped read, recorded from that statement on this fixture: each album's key and track count,
# in the answer's order (the year, then the title), and the missing albums' rows.
_COMMON_IN_ORDER = sorted(range(60), key=lambda number: (number % 7, f"Common Ground {number}"))
RECORDED = {
    "short artist name": [("rel-cedar", 2), ("rel-harbor", 2), ("rel-harbor-deluxe", 1)],
    "several words": [("rel-cedar", 2)],
    "many albums": [(f"common-{number}", 1) for number in _COMMON_IN_ORDER],
    "one letter": [("rel-cyrillic", 1)],
    "two letters": [("rel-odd", 1)],
    "cyrillic": [("rel-cyrillic", 1)],
    "latin form of a cyrillic title": [("rel-cyrillic", 1)],
    "series name": [("rel-cedar", 2)],
    "credited name": [("rel-cedar", 2)],
    "corrected title": [("rel-else", 2)],
    "corrected song artist": [("rel-else", 2)],
    "an album of several editions": [("rel-harbor", 2), ("rel-harbor-deluxe", 1)],
    "song title": [("rel-odd", 1)],
    "file name": [("rel-odd", 1)],
    "missing album": [],
    "wildcard": [("rel-cedar", 2)],
    "nothing": [],
}
RECORDED_MISSING = {"missing album": ["rel-none", "rel-none"]}
PLANNED_FOR_ITSELF = {"one letter", "two letters", "cyrillic"}
KEPT = SEARCHES.keys() - PLANNED_FOR_ITSELF


@pytest.fixture
def library(monkeypatch):
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    _setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        run = connection.execute
        run("insert into library.library_roots (library_id, root_path, root_kind, is_active)"
            " select library_id, 'fixture-root', 'main_library', true from library.local_albums limit 1")
        run("insert into library.local_albums (library_id, artist_id, album_key, title, release_year, metadata)"
            " select library_id, artist_id, 'rel-harbor-deluxe', title, release_year, '{\"edition\": \"Deluxe Edition\"}'"
            " from library.local_albums where album_key = 'rel-harbor'")
        for key, title in (("rel-cyrillic", "Северный юг"), ("rel-odd", "Adbeck")):
            run("insert into library.local_albums (library_id, artist_id, album_key, title, release_year, metadata)"
                " select library_id, artist_id, %s, %s, 2001, '{}' from library.local_albums where album_key = 'rel-else'",
                (key, title))
        run("insert into library.local_albums (library_id, artist_id, album_key, title, release_year, metadata)"
            " select library_id, artist_id, 'common-' || number, 'Common Ground ' || number, 1990 + number % 7, '{}'"
            " from library.local_albums, generate_series(0, 59) number where album_key = 'rel-else'")
        # Albums no search here finds, so that the tables are no longer small enough to be read whole: a plan made
        # for its values then reads the indexes a kept plan reads, as in a real library.
        run("insert into library.local_albums (library_id, artist_id, album_key, title, release_year, metadata)"
            " select library_id, artist_id, 'zed-' || number, 'Zed ' || number, 1980, '{}'"
            " from library.local_albums, generate_series(0, 3999) number where album_key = 'rel-else'")
        run("insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
            " track_number, duration_seconds, metadata) select library_id, id, artist_id, album_key || '-1',"
            " case album_key when 'rel-odd' then 'Quartz Song' else 'Tune' end, 1, 1, 200, '{}' from library.local_albums"
            " where not exists (select 1 from library.local_tracks tracks where tracks.album_id = local_albums.id)")
        run("insert into library.local_track_files (track_id, library_root_id, private_path, metadata)"
            " select tracks.id, (select max(id) from library.library_roots), 'fixture-root/' || tracks.id || '/'"
            " || case tracks.track_key when 'rel-odd-1' then 'plainfile' else 'x' end || '.flac',"
            " jsonb_build_object('scan_cache', jsonb_build_object('stale', tracks.track_key like 'rel-none-%'))"
            " from library.local_tracks tracks")
        run("update library.local_albums set corrected_title = 'Willow Gate' where album_key = 'rel-else'")
        run("update library.local_tracks set corrected_artist = 'Fennel Row' where track_key = 'rel-else-1'")
        run("insert into library.local_album_featured_artists (library_id, album_id, artist_id, featured_kind)"
            " select library_id, id, artist_id, 'owner' from library.local_albums")
        run("insert into library.local_album_latin_titles (album_id, library_id, source_title, latin, search_key)"
            " select id, library_id, title, 'Severnyy yug', 'severnyyyug' from library.local_albums"
            " where album_key = 'rel-cyrillic'")
        run("insert into integration.musicbrainz_release_groups (mbid, title, genres, refreshed_at)"
            " values (%s, 'Amber Cedar', '[{\"name\": \"slow rock\", \"count\": 2}]', %s)", (GROUP, NOW))
        run("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, artist_credit, media,"
            " refreshed_at) values (%s, %s, 'Amber Cedar', %s, '[]', %s)",
            (RELEASE, GROUP, json.dumps([{"name": "Ivory Lantern", "artist_name": "Amberline"}]), NOW))
        run("insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
            " release_mbid, matcher_version, observed_at) select library_id, album_key, 'release', %s, %s, 14, %s"
            " from library.local_albums where album_key = 'rel-cedar'", (GROUP, RELEASE, NOW))
        run("insert into integration.musicbrainz_series (mbid, name, refreshed_at) values (%s, 'Lantern Tales', %s)",
            (SERIES, NOW))
        run("insert into integration.musicbrainz_release_group_series (release_group_mbid, series_mbid)"
            " values (%s, %s)", (GROUP, SERIES))
        run("analyze")
    try:
        yield setup_url, runtime_url
    finally:
        isolatedPostgres.reset_application_tables(setup_url)


def _search(connection, query):
    """One search as the app runs it, and the statement it ran."""
    ran = []

    class Recording:
        _connection = connection

        def execute(self, statement, params=None, **options):
            if params is not None:
                ran.append((statement, params))
            return connection.execute(statement, params, **options)

    repository = browse.PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"})
    rows = repository._load_search_rows(query, browse._root_sidebar_view_state({}), connection=Recording(),
                                        alias_to_canonical={}, canonical_to_aliases={})
    assert len(ran) == 1
    return rows, ran[0]


def _own_plan_rows(connection, statement, params):
    """The same statement planned for these values alone, as before a plan was kept."""
    return browse._SearchPreviewRows(connection.execute(statement, params, prepare=False).fetchall())


def _assert_same_rows(connection, kind):
    query, found = SEARCHES[kind]
    rows, (statement, params) = _search(connection, query)
    own = _own_plan_rows(connection, statement, params)
    assert list(rows) == list(own) and rows.missing_album_rows == own.missing_album_rows, kind
    assert {row["album_key"] for row in [*rows, *rows.missing_album_rows]} == found, kind
    return statement, params


def _kept_plans(connection):
    return connection.execute("select generic_plans, custom_plans from pg_prepared_statements"
                              " where statement like '%search_candidate_album_ids%'").fetchall()


def test_live_every_kind_of_search_gives_the_same_rows_on_the_kept_plan(library):
    _setup_url, runtime_url = library
    with isolatedPostgres._connect(runtime_url) as connection:
        for _pass in range(2):
            for kind in SEARCHES:
                _assert_same_rows(connection, kind)
        plans = _kept_plans(connection)
    # One plan, and one without the prefilter for a wildcard: never a plan per search.
    kept = [plan for plan in plans if plan["generic_plans"]]
    assert len(kept) == 2 and sum(plan["generic_plans"] for plan in kept) == 2 * len(KEPT), plans
    assert all(plan["custom_plans"] == 0 for plan in kept)


def test_live_every_kind_of_search_returns_the_recorded_albums_counts_and_order(library):
    _setup_url, runtime_url = library
    assert RECORDED.keys() == SEARCHES.keys()
    with isolatedPostgres._connect(runtime_url) as connection:
        for kind, (query, _found) in SEARCHES.items():
            rows, _ran = _search(connection, query)
            assert [(row["album_key"], row["track_count"]) for row in rows] == RECORDED[kind], kind
            assert [row["album_key"] for row in rows.missing_album_rows] == RECORDED_MISSING.get(kind, []), kind


def test_live_the_setting_ends_with_the_search_also_when_it_fails(library):
    _setup_url, runtime_url = library
    mode = "select current_setting('plan_cache_mode') as mode"
    with isolatedPostgres._connect(runtime_url) as connection:
        _search(connection, "amber")
        assert connection.execute(mode).fetchone()["mode"] == "auto", "the same transaction's next statement"
        connection.commit()
        assert connection.execute(mode).fetchone()["mode"] == "auto"
        connection.execute("set local statement_timeout = 1")
        with pytest.raises(psycopg.errors.QueryCanceled):
            for _attempt in range(200):
                _search(connection, "common")
        connection.rollback()
        assert connection.execute(mode).fetchone()["mode"] == "auto"
        _assert_same_rows(connection, "many albums")


def test_live_a_kept_plan_is_right_after_new_rows_new_statistics_and_another_index(library):
    setup_url, runtime_url = library
    index = "local_albums_kept_plan_probe_idx"
    with isolatedPostgres._connect(runtime_url) as connection:
        for kind in SEARCHES:
            _assert_same_rows(connection, kind)
        connection.commit()
        try:
            for change in (
                "update library.local_albums set title = 'Uncommon ' || album_key where album_key like 'common-1%'",
                "analyze library.local_albums",
                f"create index {index} on library.local_albums (lower(title), id)",
                f"drop index library.{index}",
            ):
                with isolatedPostgres._connect(setup_url) as other:
                    other.execute(change)
                for kind in SEARCHES:
                    _assert_same_rows(connection, kind)
                connection.commit()
        finally:
            with isolatedPostgres._connect(setup_url) as other:
                other.execute(f"drop index if exists library.{index}")


def test_live_the_kept_plan_reads_no_more_than_a_plan_of_its_own(library):
    """Blocks read, not time: a plan made without the values may pick another index."""
    _setup_url, runtime_url = library
    with isolatedPostgres._connect(runtime_url) as connection:
        for kind in sorted(KEPT):
            query, _found = SEARCHES[kind]
            _rows, (statement, params) = _search(connection, query)
            own = connection.execute("explain (analyze, buffers, format json) " + statement, params,
                                     prepare=False).fetchone()["QUERY PLAN"][0]["Plan"]
            kept = explain_kept_plan(connection, statement, params)["Plan"]
            assert kept["Actual Rows"] == own["Actual Rows"], kind
            read = [plan["Shared Hit Blocks"] + plan["Shared Read Blocks"] for plan in (kept, own)]
            print(f"{kind}: {read[0]} blocks on the kept plan, {read[1]} on its own")
            assert read[0] <= read[1] * 1.25 + 50, (kind, read)


def test_live_a_common_word_never_compares_every_pair_of_found_albums(library):
    """Postgres expects a handful of albums and may join two lists of them row by row: 63 M comparisons for 11,000."""
    _setup_url, runtime_url = library
    with isolatedPostgres._connect(runtime_url) as connection:
        _rows, (statement, params) = _search(connection, "common")
        plan = explain_kept_plan(connection, statement, params)

    def compared(node):
        yield node.get("Rows Removed by Join Filter") or 0
        for child in node.get("Plans") or ():
            yield from compared(child)

    found = len(SEARCHES["many albums"][1])
    assert max(compared(plan["Plan"])) < found * found / 2
