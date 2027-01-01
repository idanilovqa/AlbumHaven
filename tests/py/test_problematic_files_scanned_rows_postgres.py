"""Problematic Files reads by key on a real database (audit 2026-12-09: H13, H18, BI-20).

One synthetic library is seeded at a number of unrelated tracks: half in albums of ten, each listed for its missing
cover, half in loose folders of ten, each a loose group listed for its missing artist. Every read the requests make
is measured (``scanned_rows``, tests/py/bounded_interactions.py): a read over every listed item or every loose file
grows with the library, a keyed one does not.
"""
from __future__ import annotations

from pathlib import Path

import psycopg
import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.bounded_interactions import OperationCounts, measure_scale_pair
from tests.py.test_ignored_repair_intents_bounded_postgres import SIZES, _analyzed, _counted, _entry
from tests.py.test_isolated_postgres_live import _dedicated_database_urls_or_skip, _finish_live_startup

# The detail routes' registered contract: its cardinalities and its in-process budgets, which
# tests/py/test_library_route_bounded_contracts.py measures, and scanned_rows, which only a real database measures.
# This contract checks scanned_rows alone; it runs 16 statements, over the in-process contract's 5.
DETAIL_SIZES = (20, 160000)
DETAIL_BUDGETS = {"membership_rows": 0, "candidate_rows": 12, "sql_statements": 5, "filesystem_enumerations": 0,
                  "returned_rows": 23, "pending_intent_rows": 2, "scanned_rows": 381}
DETAIL_ROUTES = {
    "py:routes/api_read_asgi_routes.py#utilities_problematic_file_detail": lambda key: (
        f"/utilities/problematic-files/{key}", {}),
    "py:routes/api_read_asgi_routes.py#utilities_problematic_file_detail_query": lambda key: (
        "/utilities/problematic-files/detail", {"album_key": key}),
}


TRACKS_PER_FOLDER = 10


def _stray(music_dir, folder, number=1, write=True):
    """A loose file: no artist tag, so it forms no album and its folder is a loose group ("Missing artist")."""
    entry = _entry(music_dir, f"{folder}/{number:02d}.flac", "Repair Album", number=number, write=write)
    entry.update(artist="", album_artist="")
    return entry


def _unrelated_entries(music_dir, tracks):
    """``tracks`` unrelated tracks: half in albums of ten tracks, each album by its own artist, half in loose
    folders of ten files. The library grows by artists, as a real one does: one artist owning every album would
    make each seeding batch recount that artist (0369's triggers), seeding in time quadratic in the size."""
    entries = []
    for folder in range(tracks // (2 * TRACKS_PER_FOLDER)):
        for number in range(1, TRACKS_PER_FOLDER + 1):
            # Only the measured album and group are opened: the unrelated tracks' files are not written.
            album = _entry(music_dir, f"Other {folder:05d}/Album {folder:05d}/{number:02d}.flac",
                           f"Album {folder:05d}", number=number, write=False)
            album.update(artist=f"Other {folder:05d}", album_artist=f"Other {folder:05d}")
            entries.append(album)
            entries.append(_stray(music_dir, f"Strays {folder:05d}", number, write=False))
    return entries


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

    def app_for(tracks):
        """An app on the seeded library of ``tracks``: each call is a new app, with none of another's state."""
        app = create_test_asgi_app(tmp_path / f"app-{tracks}", monkeypatch)
        app.state.config["ALBUM_HAVEN_APP_DATABASE_URL"] = runtime_url
        app.state.config[problematic_index.ENABLED_KEY] = "1"
        return app

    def seed(tracks):
        isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)
        monkeypatch.setenv("ALBUM_HAVEN_APP_DATABASE_URL", runtime_url)
        monkeypatch.setattr(app_config.Config, "ALBUM_HAVEN_APP_DATABASE_URL", runtime_url)
        app = app_for(tracks)
        config = app.state.config
        music_dir = Path(config["MUSIC_DIR"])
        PostgresLibraryRootSettingsStore(config).save_settings({
            "main_library_roots": [{"id": "intents-main", "path": str(music_dir), "layout_mode": "artist"}],
            "hoarding_library_roots": [], "new_arrivals_roots": []})
        # The measured album (no cover, no year) and loose group sort first.
        entries = [_entry(music_dir, "Owner/A Kept Album/01.flac", "A Kept Album", year=None),
                   _stray(music_dir, "Owner/A Strays")]
        entries += _unrelated_entries(music_dir, tracks)
        PostgresScanCacheAdapter(config, connect=isolatedPostgres._connect).save_snapshot(
            {entry["path"]: entry for entry in entries}, "problematic-scanned-rows", 1.0,
            observed_library_root_ids={"intents-main"})
        _finish_live_startup(config)
        problematic_index.prepare_for_serving(PostgresLibraryBrowseRepository(config))
        return app

    try:
        yield seed, app_for, setup_url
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


def _database_clock(setup_url):
    with psycopg.connect(setup_url) as connection:
        return connection.execute("select clock_timestamp()").fetchone()[0]


def _forget_detail_reads(setup_url, since):
    """Undoes what a detail read leaves for the next one: the track references it minted and the process's
    alias answers."""
    from music_app.services import search_alias_maps

    with psycopg.connect(setup_url) as connection:
        connection.execute("delete from library.track_references where first_seen_at >= %s", (since,))
    search_alias_maps.ANSWER_CACHE.clear()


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
        # An opened entry names its supposed artist, which the rows of a whole list do not carry.
        rows = repository._load_problematic_loose_file_rows(
            connection=connection, limit=None, album_keys={item_key}, seed_private_paths=set(item["track_paths"]),
        )
        rows = browse._lay_pending_ignored_repairs(browse._attach_supposed_artists(connection, rows), connection)
        payload = repository._build_problematic_files_payload_from_rows(
            connection=connection, rows=rows, missing_rows=[], include_initial_detail=False, cache_albums=True,
        )
    return browse._problematic_album_detail_payload(payload[browse._PROBLEMATIC_PAGE_ALBUMS_KEY][item_key])


def test_live_a_loose_entry_whose_file_was_deleted_answers_not_found(indexed_library):
    """A listed Loose Tracks entry answers its details until its file is deleted; once the watcher's pass has
    recorded that, both detail routes answer 404, which the page shows as "Entry no longer exists"."""
    from types import SimpleNamespace

    from music_app.services import problematic_index
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler
    from tests.py.asgi_testing import decode_json, run_asgi_request
    from tests.py.test_isolated_postgres_live import _finish_live_reconciliation

    seed, _app_for, setup_url = indexed_library
    app = seed(20)
    config = app.state.config
    _album_key, loose_key = _measured_keys(setup_url)
    for route in DETAIL_ROUTES.values():
        assert _get(app, *route(loose_key))["name"] == "Loose Tracks"

    music_dir = Path(config["MUSIC_DIR"])
    deleted = music_dir / "Owner" / "A Strays" / "01.flac"
    deleted.unlink()
    TargetedLibraryReconciler(
        config, repository=PostgresScanCacheAdapter(config, connect=isolatedPostgres._connect),
        root_definitions=[{"id": "intents-main", "path": str(music_dir), "layout_mode": "artist",
                           "category": "main_library_roots"}],
        metadata_reader=lambda path: {"path": str(path)}, wait=lambda _seconds: None,
    ).reconcile(SimpleNamespace(
        root_id="intents-main", paths=(), deleted_paths=(deleted,), deleted_subtrees=(), moves=()))
    _finish_live_reconciliation(config)
    # The background pass the watcher's marks queue.
    problematic_index.refresh(PostgresLibraryBrowseRepository(config))
    problematic_index.wait_for_background_work()

    for route in DETAIL_ROUTES.values():
        path, query = route(loose_key)
        status, _headers, body = run_asgi_request(app, "GET", path, query=query)
        assert status == 404, body
        assert decode_json(body) == {"ok": False, "error": "Problematic album not found."}


def test_live_problematic_detail_reads_its_album_and_loose_group_by_key(indexed_library):
    """H18: a loose group's detail finds its files by the group's (root, folder) key, never by grouping every
    loose file of the library; an album's detail reads its own rows. Both answer what they answered before.

    Each size is seeded once and both detail routes are measured on it, each through a new app. A detail read
    mints the public references of the tracks it shows and fills the process's alias answer cache; both are
    undone after each route, so each measurement starts where a fresh seed would."""
    from music_app.services import problematic_index
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    seed, app_for, setup_url = indexed_library

    def measured(app, route, album_key, loose_key):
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
        # scanned_rows alone: the in-process contract owns the other budgets.
        kept = OperationCounts(scanned_rows=counts.scanned_rows, unmeasured_reads=counts.unmeasured_reads)
        # Each statement's share and plan go along, so a failed budget names the statements that read the rows.
        for record in ("scanned_by_statement", "scanned_by_table", "plan_by_statement"):
            setattr(kept, record, getattr(counts, record, type(counts.__dict__.get(record, ()))()))
        return kept

    results = {}
    for tracks in DETAIL_SIZES:
        seed(tracks)
        album_key, loose_key = _measured_keys(setup_url)
        _analyzed(setup_url)
        for interaction_id, route in sorted(DETAIL_ROUTES.items()):
            started = _database_clock(setup_url)
            results[interaction_id, tracks] = measured(app_for(tracks), route, album_key, loose_key)
            _forget_detail_reads(setup_url, started)
            print(f"{interaction_id} at {tracks} tracks: scanned_rows={results[interaction_id, tracks].scanned_rows}")
            for rows, label in getattr(results[interaction_id, tracks], "scanned_by_statement", ()):
                print(f"  {rows} rows: {label}")

    failures = []
    for interaction_id in sorted(DETAIL_ROUTES):
        try:
            measure_scale_pair(
                interaction_id=interaction_id, small=DETAIL_SIZES[0], large=DETAIL_SIZES[1],
                run=lambda tracks, interaction_id=interaction_id: results[interaction_id, tracks],
                budgets=DETAIL_BUDGETS, growth=("scanned_rows", 0),
            )
        except AssertionError as error:
            failures.append(str(error))
    assert not failures, "\n".join(failures)


def _every_item_counts(setup_url):
    """The oracle: (root key, filter reason) -> items, counted in Python from every indexed item's reasons with the
    list's own mapping (library_browse_postgres._problematic_filter_reason), and the active root ids."""
    import json
    from collections import Counter

    from music_app.services import library_browse_postgres as browse

    with psycopg.connect(setup_url) as connection:
        items = connection.execute("select root_id, item from library.problematic_index_items").fetchall()
        active = {row[0] for row in connection.execute("select id from library.library_roots where is_active")}
    counts = Counter()
    for root_id, item in items:
        item = json.loads(item) if isinstance(item, str) else item
        reasons = item.get("problem_reasons")
        named = {browse._problematic_filter_reason(reason) for reason in reasons} if isinstance(reasons, list) else set()
        counts.update((root_id or 0, reason) for reason in named if reason)
    return dict(counts), active


def _stored_counts(setup_url):
    with psycopg.connect(setup_url) as connection:
        return {(root_key, reason): count for root_key, reason, count in connection.execute(
            "select root_key, filter_reason, item_count from library.problematic_index_reason_counts")}


def _expected_reasons(setup_url):
    counts, active = _every_item_counts(setup_url)
    return sorted({reason for root_key, reason in counts if root_key == 0 or root_key in active})


def _first_page_reasons(app):
    payload = _get(app, "/utilities/problematic-files", {"limit": "50"})
    assert payload["projection_cache_status"] == "indexed"
    return payload["problem_reason_types"]


def _assert_counts_follow_the_items(app, setup_url):
    """0368's triggers keep every count equal to the items' (no row at 0), and the page names the reasons of the
    items under an active root or none."""
    assert _stored_counts(setup_url) == _every_item_counts(setup_url)[0]
    shown = _first_page_reasons(app)
    assert shown == _expected_reasons(setup_url)
    return shown


def test_live_first_page_reasons_come_from_the_counts_and_equal_every_items_reasons(indexed_library, monkeypatch):
    """H13: the first page names the reasons of every listed item (active roots only), read from 0368's counts,
    which the item triggers keep current through inserts, updates and deletes. Before their one-time backfill
    completes the page names none and the background pass is asked to count them; the pass then writes the same
    list."""
    from psycopg.types.json import Jsonb

    from music_app.services import problematic_index
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    seed, _app_for, setup_url = indexed_library
    app = seed(SIZES[0])

    shown = _assert_counts_follow_the_items(app, setup_url)
    assert {"Missing artist", "Missing cover art"} <= set(shown)

    # A deactivated root's loose groups leave the list, and their reasons with them; reactivated, they return.
    with psycopg.connect(setup_url) as connection:
        connection.execute("update library.library_roots set is_active = false")
    hidden = _assert_counts_follow_the_items(app, setup_url)
    assert "Missing artist" not in hidden
    with psycopg.connect(setup_url) as connection:
        connection.execute("update library.library_roots set is_active = true")
    assert _assert_counts_follow_the_items(app, setup_url) == shown

    # Updates (review pass 1, S8): an item's reasons change, then change back; a loose group moves from its root
    # to none and back, and an album item onto the root and back, its counts moving between the root keys.
    with psycopg.connect(setup_url) as connection:
        kept_key, kept_item = connection.execute(
            "select item_key, item from library.problematic_index_items where item ->> 'name' = 'A Kept Album'"
        ).fetchone()
        loose_key, root_id = connection.execute(
            "select item_key, root_id from library.problematic_index_items where root_id is not null limit 1"
        ).fetchone()
        connection.execute(
            "update library.problematic_index_items set item = %s where item_key = %s",
            (Jsonb({**kept_item, "problem_reasons": ["Year mismatch (2001, 2002)", "Inconsistent year",
                                                      "Incomplete track order: 1, 3"]}), kept_key))
    changed = _assert_counts_follow_the_items(app, setup_url)
    assert {"Year mismatch", "Incomplete track order"} <= set(changed)
    with psycopg.connect(setup_url) as connection:
        connection.execute("update library.problematic_index_items set item = %s where item_key = %s",
                           (Jsonb(kept_item), kept_key))
        connection.execute("update library.problematic_index_items set root_id = null where item_key = %s",
                           (loose_key,))
    _assert_counts_follow_the_items(app, setup_url)
    with psycopg.connect(setup_url) as connection:
        connection.execute("update library.problematic_index_items set root_id = %s where item_key = %s",
                           (root_id, loose_key))
        connection.execute("update library.problematic_index_items set root_id = %s where item_key = %s",
                           (root_id, kept_key))
    _assert_counts_follow_the_items(app, setup_url)
    with psycopg.connect(setup_url) as connection:
        connection.execute("update library.problematic_index_items set root_id = null where item_key = %s",
                           (kept_key,))
    assert _assert_counts_follow_the_items(app, setup_url) == shown

    # Items written per key keep the counts current: an item goes, then comes back.
    with psycopg.connect(setup_url) as connection:
        stored = connection.execute(
            "select * from library.problematic_index_items where item_key = %s", (kept_key,)).fetchone()
        connection.execute("delete from library.problematic_index_items where item_key = %s", (kept_key,))
    _assert_counts_follow_the_items(app, setup_url)
    with psycopg.connect(setup_url) as connection:
        connection.execute(
            f"insert into library.problematic_index_items values ({', '.join(['%s'] * len(stored))})",
            [Jsonb(value) if isinstance(value, dict) else value for value in stored])
    assert _assert_counts_follow_the_items(app, setup_url) == shown

    # Without the completion marker (items indexed before 0368) the page names no reason and queues the pass.
    queued = []
    with monkeypatch.context() as patched:
        patched.setattr(problematic_index, "queue_maintenance", lambda repository: queued.append(repository))
        with psycopg.connect(setup_url) as connection:
            connection.execute("delete from library.problematic_index_reason_counts_state")
            connection.execute("delete from library.problematic_index_reason_counts")
        assert _first_page_reasons(app) == [] and queued
    problematic_index.prepare_for_serving(PostgresLibraryBrowseRepository(app.state.config))
    assert _assert_counts_follow_the_items(app, setup_url) == shown


def test_live_the_counted_filter_reason_is_the_lists_filter_reason(monkeypatch):
    """0368's library.problematic_filter_reason, which the page filter and the counts call, names a reason as the
    list's library_browse_postgres._problematic_filter_reason (and the client) does."""
    from music_app.services import library_browse_postgres as browse

    reasons = ["Inconsistent year", " Inconsistent year ", "Year mismatch (2001, 2002)", "Year mismatch",
               "Incomplete track order: 1, 3", "Incomplete track order:", "Missing cover art", "  ", "",
               "Files missing", "Year mismatched?", "year mismatch"]
    _setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    with psycopg.connect(runtime_url) as connection:
        counted = [row[0] for row in connection.execute(
            "select library.problematic_filter_reason(reason) from unnest(%s::text[]) with ordinality as r(reason, n)"
            " order by n", (reasons,))]
    assert counted == [browse._problematic_filter_reason(reason) for reason in reasons]
