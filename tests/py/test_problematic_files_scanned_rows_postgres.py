"""Problematic Files reads by key on a real database (audit 2026-12-09: H13, H18, BI-20).

One synthetic library is seeded at two sizes: 20 and 200 unrelated albums, each listed for its missing cover, and
as many loose files in folders of their own, each a loose group listed for its missing artist. Every read the
requests make runs once more under EXPLAIN ANALYZE, and the table rows Postgres read are counted
(``scanned_rows``): a read over every listed item or every loose file grows with the library, a keyed one does not.
"""
from __future__ import annotations

from pathlib import Path

import psycopg
import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.bounded_interactions import OperationCounts, measure_scale_pair
from tests.py.test_ignored_repair_intents_bounded_postgres import SIZES, _analyzed, _counted, _entry
from tests.py.test_isolated_postgres_live import _dedicated_database_urls_or_skip, _finish_live_startup

DETAIL_ROUTES = {
    "py:routes/api_read_asgi_routes.py#utilities_problematic_file_detail": lambda key: (
        f"/utilities/problematic-files/{key}", {}),
    "py:routes/api_read_asgi_routes.py#utilities_problematic_file_detail_query": lambda key: (
        "/utilities/problematic-files/detail", {"album_key": key}),
}


def _stray(music_dir, folder):
    """A loose file: no artist tag, so it forms no album and its folder is a loose group ("Missing artist")."""
    entry = _entry(music_dir, f"{folder}/01.flac", "Repair Album")
    entry.update(artist="", album_artist="")
    return entry


@pytest.fixture
def indexed_library(monkeypatch, tmp_path):
    import config as app_config
    from music_app.services import problematic_index
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
    from music_app.services.library_roots_postgres import PostgresLibraryRootSettingsStore
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter
    from tests.py.asgi_testing import create_test_asgi_app

    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    # The server's path: the persisted index (tests/py/conftest.py switches it off for every other test).
    monkeypatch.setenv(problematic_index.ENABLED_KEY, "1")

    def seed(unrelated):
        isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)
        monkeypatch.setenv("ALBUM_HAVEN_APP_DATABASE_URL", runtime_url)
        monkeypatch.setattr(app_config.Config, "ALBUM_HAVEN_APP_DATABASE_URL", runtime_url)
        app = create_test_asgi_app(tmp_path / f"app-{unrelated}", monkeypatch)
        config = app.state.config
        config["ALBUM_HAVEN_APP_DATABASE_URL"] = runtime_url
        config[problematic_index.ENABLED_KEY] = "1"
        music_dir = Path(config["MUSIC_DIR"])
        PostgresLibraryRootSettingsStore(config).save_settings({
            "main_library_roots": [{"id": "intents-main", "path": str(music_dir), "layout_mode": "artist"}],
            "hoarding_library_roots": [], "new_arrivals_roots": []})
        # The measured album (no cover, no year) and loose group sort first.
        entries = [_entry(music_dir, "Owner/A Kept Album/01.flac", "A Kept Album", year=None),
                   _stray(music_dir, "Owner/A Strays")]
        entries += [_entry(music_dir, f"Other {index:05d}/Album {index:05d}/01.flac", f"Album {index:05d}")
                    for index in range(unrelated)]
        entries += [_stray(music_dir, f"Strays {index:05d}") for index in range(unrelated)]
        PostgresScanCacheAdapter(config, connect=isolatedPostgres._connect).save_snapshot(
            {entry["path"]: entry for entry in entries}, "problematic-scanned-rows", 1.0,
            observed_library_root_ids={"intents-main"})
        _finish_live_startup(config)
        problematic_index.prepare_for_serving(PostgresLibraryBrowseRepository(config))
        return app

    try:
        yield seed, setup_url
    finally:
        problematic_index.wait_for_background_work()
        isolatedPostgres.reset_application_tables(setup_url)


def _measured_keys(setup_url):
    """The measured album's and loose group's item keys, read from the index by the test's own connection."""
    with psycopg.connect(setup_url) as connection:
        album = connection.execute(
            "select item_key from library.problematic_index_items where item ->> 'name' = 'A Kept Album'").fetchone()
        loose = connection.execute(
            """select groups.item_key from library.problematic_loose_groups groups
               join library.problematic_index_items items
                 on items.library_id = groups.library_id and items.item_key = groups.item_key
               where groups.folder like %s""", ("%/a strays",)).fetchone()
    assert album and loose, "The seeded album and loose group are indexed."
    return album[0], loose[0]


def _get(app, path, query):
    from tests.py.asgi_testing import decode_json, run_asgi_request

    status, _headers, body = run_asgi_request(app, "GET", path, query=query)
    assert status == 200, body
    return decode_json(body)


def _detail_by_every_loose_header(repository, item_key):
    """A loose group's detail as it was read before H18: the group found among every loose file's group header,
    seeded by the indexed item's track paths."""
    import json

    from music_app.services import library_browse_postgres as browse, problematic_index

    with repository._browse_connection_context() as connection:
        row = connection.execute(
            f"""select item from library.problematic_index_items
                where library_id = ({problematic_index._LIBRARY_SQL}) and item_key = %s""", (item_key,)).fetchone()
        item = browse._row_mapping(row)["item"]
        item = json.loads(item) if isinstance(item, str) else item
        rows = browse._lay_pending_ignored_repairs(repository._load_problematic_loose_file_rows(
            connection=connection, limit=None, album_keys={item_key}, seed_private_paths=set(item["track_paths"]),
        ), connection)
        payload = repository._build_problematic_files_payload_from_rows(
            connection=connection, rows=rows, missing_rows=[], include_initial_detail=False, cache_albums=True,
        )
    return browse._problematic_album_detail_payload(payload[browse._PROBLEMATIC_PAGE_ALBUMS_KEY][item_key])


@pytest.mark.parametrize("interaction_id", list(DETAIL_ROUTES))
def test_live_problematic_detail_reads_its_album_and_loose_group_by_key(indexed_library, interaction_id):
    """H18: a loose group's detail finds its files by the group's (root, folder) key, never by grouping every
    loose file of the library; an album's detail reads its own rows. Both answer what they answered before."""
    from music_app.services import problematic_index
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    seed, setup_url = indexed_library
    route = DETAIL_ROUTES[interaction_id]

    def run(unrelated):
        app = seed(unrelated)
        album_key, loose_key = _measured_keys(setup_url)
        _analyzed(setup_url)
        counts = OperationCounts()
        with _counted(counts, scan_rows=True):
            album = _get(app, *route(album_key))
            loose = _get(app, *route(loose_key))
        assert album["key"] == album_key and "Missing cover art" in album["problem_reasons"]
        assert loose["key"] == loose_key and loose["name"] == "Loose Tracks"
        assert "Missing artist" in loose["problem_reasons"] and len(loose["tracks"]) == 1
        # The same detail the group's header read built (before H18), from the same index item.
        repository = PostgresLibraryBrowseRepository(app.state.config)
        assert problematic_index.indexed_loose_group_detail(repository, loose_key) == _detail_by_every_loose_header(
            repository, loose_key)
        return counts

    measure_scale_pair(
        interaction_id=interaction_id, small=SIZES[0], large=SIZES[1], run=run,
        budgets={"sql_statements": 16, "scanned_rows": 380}, growth=("scanned_rows", 0),
    )


# The first page's reasons as they were read before 0368: every indexed item's reasons, under an active root or
# none. The oracle the counts must equal.
_EVERY_ITEM_REASONS_SQL = """
    select coalesce(array_agg(distinct reason order by reason), '{{}}') as reasons from (
      select {mapping} as reason
      from library.problematic_index_items items
      left join library.library_roots roots on roots.id = items.root_id
      cross join lateral jsonb_array_elements_text(coalesce(items.item -> 'problem_reasons', '[]'::jsonb)) reason
      where items.root_id is null or roots.is_active is true) reasons
    where reason <> ''
"""


def _first_page_reasons(app):
    payload = _get(app, "/utilities/problematic-files", {"limit": "50"})
    assert payload["projection_cache_status"] == "indexed"
    return payload["problem_reason_types"]


def test_live_first_page_reasons_come_from_the_counts_and_equal_every_items_reasons(indexed_library, monkeypatch):
    """H13: the first page names the reasons of every listed item (active roots only), read from 0368's counts,
    which the item trigger keeps current. Before their one-time backfill completes the page names none and the
    background pass is asked to count them; the pass then writes the same list."""
    from psycopg.types.json import Jsonb

    from music_app.services import problematic_index
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    seed, setup_url = indexed_library
    app = seed(SIZES[0])
    # The page's mapping, run without parameters: its escaped percent signs are literal.
    mapping = problematic_index._FILTER_REASON_SQL.format(reason="reason").replace("%%", "%")

    def expected():
        with psycopg.connect(setup_url) as connection:
            return list(connection.execute(_EVERY_ITEM_REASONS_SQL.format(mapping=mapping)).fetchone()[0])

    shown = _first_page_reasons(app)
    assert {"Missing artist", "Missing cover art"} <= set(shown)
    assert shown == expected()

    # A deactivated root's loose groups leave the list, and their reasons with them; reactivated, they return.
    with psycopg.connect(setup_url) as connection:
        connection.execute("update library.library_roots set is_active = false")
    hidden = _first_page_reasons(app)
    assert "Missing artist" not in hidden and hidden == expected()
    with psycopg.connect(setup_url) as connection:
        connection.execute("update library.library_roots set is_active = true")
    assert _first_page_reasons(app) == expected() == shown

    # Items written per key keep the counts current: an item goes, then comes back.
    with psycopg.connect(setup_url) as connection:
        stored = connection.execute(
            "select * from library.problematic_index_items where item ->> 'name' = 'A Kept Album'").fetchone()
        connection.execute("delete from library.problematic_index_items where item_key = %s", (stored[1],))
    assert _first_page_reasons(app) == expected()
    with psycopg.connect(setup_url) as connection:
        connection.execute(
            f"insert into library.problematic_index_items values ({', '.join(['%s'] * len(stored))})",
            [Jsonb(value) if isinstance(value, dict) else value for value in stored])
    assert _first_page_reasons(app) == expected() == shown

    # Without the completion marker (items indexed before 0368) the page names no reason and queues the pass.
    queued = []
    with monkeypatch.context() as patched:
        patched.setattr(problematic_index, "queue_maintenance", lambda repository: queued.append(repository))
        with psycopg.connect(setup_url) as connection:
            connection.execute("delete from library.problematic_index_reason_counts_state")
            connection.execute("delete from library.problematic_index_reason_counts")
        assert _first_page_reasons(app) == [] and queued
    problematic_index.prepare_for_serving(PostgresLibraryBrowseRepository(app.state.config))
    assert _first_page_reasons(app) == shown


def test_live_the_counted_filter_reason_is_the_pages_filter_reason(monkeypatch):
    """0368's library.problematic_filter_reason is problematic_index._FILTER_REASON_SQL, which the page filter
    and the client name a reason by."""
    from music_app.services import problematic_index

    reasons = ["Inconsistent year", " Inconsistent year ", "Year mismatch (2001, 2002)", "Year mismatch",
               "Incomplete track order: 1, 3", "Incomplete track order:", "Missing cover art", "  ", "",
               "Album not found", "Year mismatched?", "year mismatch"]
    _setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    with psycopg.connect(runtime_url) as connection:
        rows = connection.execute(
            "select library.problematic_filter_reason(reason) as counted, "
            + problematic_index._FILTER_REASON_SQL.format(reason="reason")
            + " as filtered from unnest(%s::text[]) reason",
            (reasons,),
        ).fetchall()
    assert [row[0] for row in rows] == [row[1] for row in rows]
