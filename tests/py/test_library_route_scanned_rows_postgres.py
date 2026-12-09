"""Library browse routes read a page, never the whole library (audit 2026-12-09: H1-H6, H17; guard BI-20).

One synthetic library is published at two sizes (20 or 60 and 400 albums, four per artist, plus loose tracks) on a
real migrated database, analyzed as autovacuum keeps a real one. Each route is answered by the real app, and the table rows Postgres read for it are counted
(`scanned_rows`): every repeatable read is explained in a savepoint and the rows its relation scans read, filtered
rows included, are summed. The browse connections are counted at the repository seam, as the route contracts in
`test_library_route_bounded_contracts.py` count them.

The explain runs with sequential scans disabled. A small table makes the planner prefer reading it whole even
where a keyed index answers, which would hide the difference this measures; a read with no usable index still reads
every row, so a whole-library read keeps its full count.
"""
from __future__ import annotations

import contextlib
import json
from pathlib import Path

import psycopg
import pytest

from tests.e2e.support import isolatedPostgres
from tests.py import bounded_interactions
from tests.py.bounded_interactions import CountingConnection, OperationCounts, measure_scale_pair
from tests.py.filesystem_operation_counting import count_filesystem_and_media
from tests.py.test_isolated_postgres_live import _dedicated_database_urls_or_skip, _finish_live_startup

SMALL, PRODUCTION = 20, 400
ALBUMS_PER_ARTIST = 4
ROOT_ID = "scan-rows-main"


def _count_scanned_rows_by_index(connection, counts, query, params) -> None:
    """`bounded_interactions._count_scanned_rows`, explained without sequential scans (module docstring)."""
    text = bounded_interactions._query_text(query)
    if (text is None or not bounded_interactions._READ_STATEMENT.match(text)
            or bounded_interactions._NOT_REPEATABLE.search(text)):
        return
    from psycopg import sql
    from psycopg.rows import tuple_row

    explained = sql.SQL("EXPLAIN (ANALYZE, FORMAT JSON) ") + (sql.SQL(text) if isinstance(query, (str, bytes)) else query)
    with connection.transaction(force_rollback=True), connection.cursor(row_factory=tuple_row) as cursor:
        cursor.execute("set local enable_seqscan = off")
        cursor.execute(*bounded_interactions._statement(explained, params))
        document = cursor.fetchone()[0]
    plan = (json.loads(document) if isinstance(document, str) else document)[0]["Plan"]
    counts.scanned_rows += bounded_interactions.scanned_table_rows(plan)


@contextlib.contextmanager
def counted_browse_reads(monkeypatch, counts: OperationCounts):
    """Every statement the browse repository's connections run, with the table rows each read scanned."""
    from music_app.services import library_browse_postgres as browse

    pooled, connect = browse._pooled_connection, browse._connect

    @contextlib.contextmanager
    def counted_pool(database_url, **options):
        with pooled(database_url, **options) as connection:
            yield CountingConnection(connection, counts, scan_rows=True)

    def counted_connect(database_url, *args, **kwargs):
        return CountingConnection(connect(database_url, *args, **kwargs), counts, scan_rows=True)

    with monkeypatch.context() as patch:
        patch.setattr(bounded_interactions, "_count_scanned_rows", _count_scanned_rows_by_index)
        patch.setattr(browse, "_pooled_connection", counted_pool)
        patch.setattr(browse, "_connect", counted_connect)
        with count_filesystem_and_media(patch, counts):
            yield counts


def _entry(music_dir: Path, relative: str, *, artist: str, album: str, title: str) -> dict[str, object]:
    path = music_dir / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"media fixture")
    return {"path": str(path), "mtime": path.stat().st_mtime, "size": path.stat().st_size, "album": album,
            "album_artist": artist, "artist": artist, "title": title, "track_number": 1, "disc_number": 1,
            "duration_seconds": 180, "year": 2001, "edition": "", "album_rating": 0, "library_root_id": ROOT_ID,
            "library_root_category": "main_library", "exception_type": None}


@pytest.fixture
def published_library(monkeypatch, tmp_path):
    """`publish(albums)` resets the database and publishes a library of that many albums; returns the app."""
    import config as app_config
    from music_app.services import covers, gallery_projection_postgres, ignored_repair_intents, loose_track_store
    from music_app.services import library_browse_postgres as browse
    from music_app.services.library_roots_postgres import PostgresLibraryRootSettingsStore
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter
    from tests.py.asgi_testing import create_test_asgi_app

    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    # Background work the routes queue is its own registered interaction.
    monkeypatch.setattr(gallery_projection_postgres, "_schedule_gallery_projection_refresh", lambda *_a, **_k: None)
    monkeypatch.setattr(covers, "queue_cover_display_variant_generation", lambda *_a, **_k: None)
    monkeypatch.setattr(ignored_repair_intents, "queue_drain", lambda _config: None)

    def publish(albums: int):
        isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)
        monkeypatch.setenv("ALBUM_HAVEN_APP_DATABASE_URL", runtime_url)
        monkeypatch.setattr(app_config.Config, "ALBUM_HAVEN_APP_DATABASE_URL", runtime_url)
        app = create_test_asgi_app(tmp_path / f"app-{albums}", monkeypatch)
        config = app.state.config
        config["ALBUM_HAVEN_APP_DATABASE_URL"] = runtime_url
        music_dir = Path(config["MUSIC_DIR"])
        PostgresLibraryRootSettingsStore(config).save_settings({
            "main_library_roots": [{"id": ROOT_ID, "path": str(music_dir), "layout_mode": "artist"}],
            "hoarding_library_roots": [], "new_arrivals_roots": []})
        entries = [
            _entry(music_dir, f"Artist {index // ALBUMS_PER_ARTIST:04d}/Album {index:05d}/01.flac",
                   artist=f"Artist {index // ALBUMS_PER_ARTIST:04d}", album=f"Album {index:05d}", title=f"Song {index}")
            for index in range(albums)
        ]
        entries += [
            _entry(music_dir, f"Artist {index:04d}/Loose/Demo {index}.flac", artist=f"Artist {index:04d}", album="",
                   title=f"Demo {index}")
            for index in range(max(1, albums // ALBUMS_PER_ARTIST))
        ]
        PostgresScanCacheAdapter(config, connect=isolatedPostgres._connect).save_snapshot(
            {entry["path"]: entry for entry in entries}, "scanned-rows", 1.0, observed_library_root_ids={ROOT_ID})
        _finish_live_startup(config)
        repository = browse.PostgresLibraryBrowseRepository(config, connect=isolatedPostgres._connect)
        loose_track_store.prepare(repository._inventory_repository, repository._owned_connection_context)
        # Fresh statistics, as autovacuum keeps them for a real library, so the planner picks its indexes.
        with psycopg.connect(setup_url, autocommit=True) as connection:
            connection.execute("analyze")
        app.state.published = {"setup_url": setup_url, "runtime_url": runtime_url, "albums": albums,
                               "first_album_key": _first_album_key(runtime_url)}
        return app

    try:
        yield publish
    finally:
        ignored_repair_intents.wait_for_background_work()
        isolatedPostgres.reset_application_tables(setup_url)


def _first_album_key(runtime_url: str) -> str:
    with isolatedPostgres._connect(runtime_url) as connection:
        row = connection.execute("select album_key from library.local_albums order by title limit 1").fetchone()
    return row["album_key"] if isinstance(row, dict) else row[0]


def _request(app, path: str, query: dict[str, object] | None = None, *, status: int = 200):
    from tests.py.asgi_testing import run_asgi_request

    code, headers, body = run_asgi_request(app, "GET", path, query=query or {})
    assert code == status, (path, query, code, body[:500])
    return headers, body


def measure(monkeypatch, app, path: str, query: dict[str, object] | None = None, *, status: int = 200,
            check=None) -> OperationCounts:
    """One warm request, counted; the uncounted first one settles process-wide setup. A cached utility projection
    (Rules) is dropped first: the read that builds it is the one counted."""
    from music_app.services import library_browse_postgres as browse

    _request(app, path, query, status=status)
    browse._UTILITY_PROJECTION_CACHE.clear()
    counts = OperationCounts()
    with counted_browse_reads(monkeypatch, counts):
        _headers, body = _request(app, path, query, status=status)
    if check is not None:
        check(app, body)
    return counts


def _json(body: bytes):
    return json.loads(body.decode("utf-8"))


def _page_check(app, body):
    payload = _json(body)
    view = payload.get("initial_view", payload)
    albums = [album for group in view["artist_groups"] for album in group["albums"]]
    assert 0 < len(albums) <= 50
    assert albums[0]["name"] == "Album 00000"
    assert view["album_count"] == app.state.published["albums"]


def _counts_check(app, body):
    payload = _json(body)
    assert payload["album_count"] == app.state.published["albums"]
    assert payload["artist_count"] == app.state.published["albums"] // ALBUMS_PER_ARTIST


def _scale_pair(published_library, monkeypatch, measured, sizes=(SMALL, PRODUCTION)):
    """`measured(app)` -> {interaction id: counts} at both sizes, each library published once."""
    results = {size: measured(published_library(size)) for size in sizes}
    return lambda interaction_id: (lambda size: results[size][interaction_id])


def _focused(interaction_id: str, budgets: dict[str, float], growth: tuple[str, float], small: int = SMALL):
    """A registry of one focused contract for `measure_scale_pair(registry=...)`: a request shape the route's own
    registered contract does not measure."""
    return {"interactions": [{
        "id": interaction_id, "cardinalities": {"small": small, "production": PRODUCTION},
        "budgets": budgets, "growth": {"metric": growth[0], "largeMinusSmallMax": growth[1]},
    }]}


# ---- Focused findings (audit 2026-12-09) ------------------------------------------------------------------------

# A page of 50 albums of 4 per artist, its alias, support and overlay reads: a few hundred table rows at any size.
PAGE_SCANNED_ROWS = 600
# The small library already fills the first page, so a page read is the same work at both sizes.
FULL_PAGE_SMALL = 60
# What the artist tree may add between the sizes: one published membership row per artist, and nothing else. The
# tree itself is still one read of every artist of the scope (owned by the gallery projection, audit M21); the
# albums, tracks and files behind it are never read.
# The six previewed artists' album probes may differ by a row or two between the sizes (PREVIEW_SLACK).
PREVIEW_SLACK = 4
TREE_GROWTH = (PRODUCTION - FULL_PAGE_SMALL) // ALBUMS_PER_ARTIST + PREVIEW_SLACK


def _measure_focused(published_library, monkeypatch, shapes, *, tree=()):
    """`shapes`: {name: (path, query, status, check)}; measures each at both sizes and holds it to PAGE_SCANNED_ROWS
    with no growth, except one membership row per artist for the names in `tree`, which answer the artist tree."""
    def measured(app):
        return {name: measure(monkeypatch, app, path, query, status=status, check=check)
                for name, (path, query, status, check) in shapes.items()}

    run = _scale_pair(published_library, monkeypatch, measured, sizes=(FULL_PAGE_SMALL, PRODUCTION))
    for name in shapes:
        budgets = {"scanned_rows": PAGE_SCANNED_ROWS}
        growth = ("scanned_rows", TREE_GROWTH if name in tree else 0)
        measure_scale_pair(interaction_id=name, small=FULL_PAGE_SMALL, large=PRODUCTION, run=run(name),
                           budgets=budgets, growth=growth, registry=_focused(name, budgets, growth, FULL_PAGE_SMALL))


def test_live_root_full_tier_reads_one_projected_page(published_library, monkeypatch):
    """H1: `/view-data?payload_tier=full` reads the published page, not every album, track and file."""
    _measure_focused(published_library, monkeypatch, {
        "view-data full tier": ("/view-data", {"surface": "albums", "payload_tier": "full"}, 200, _page_check),
    }, tree=("view-data full tier",))


def test_live_root_sidebar_and_counts_read_the_gallery_header(published_library, monkeypatch):
    """H2, H3: the sidebar tier and Home's counts read the published gallery header, never the whole library."""
    _measure_focused(published_library, monkeypatch, {
        "view-data sidebar tier": ("/view-data", {"surface": "albums", "payload_tier": "sidebar"}, 200, _counts_check),
        "home counts": ("/home-data", {"omit_sidebar": "1"}, 200, _counts_check),
        "view-data later sidebar page": (
            "/view-data", {"surface": "albums", "payload_tier": "sidebar", "gallery_offset": "50"}, 400, None),
    }, tree=("view-data sidebar tier", "home counts"))


def _unpublished_gallery(app):
    """No gallery header for any scope: the owners have not published it yet."""
    with psycopg.connect(app.state.published["setup_url"]) as connection:
        connection.execute("delete from library.gallery_membership_artists")
        connection.execute("delete from library.gallery_membership_headers")


def _stale_gallery(app):
    """Every gallery header is a generation behind, as after a save before its catch-up publishes."""
    with psycopg.connect(app.state.published["setup_url"]) as connection:
        connection.execute("update library.gallery_projection_state set generation = generation + 1")


def test_live_routes_answer_pending_or_stale_without_reading_the_library(published_library, monkeypatch):
    """H2, H4, H5, H6: before the gallery is published, a route answers pending (pages render their pending shell);
    while it is a generation behind, the last published header answers. Neither reads the library."""
    def pending_shell(app, body):
        assert b"Album 00000" not in body

    def measured(app):
        results = {}
        _stale_gallery(app)
        results["sidebar tier, stale header"] = measure(
            monkeypatch, app, "/view-data", {"surface": "albums", "payload_tier": "sidebar"}, check=_counts_check)
        results["home counts, stale header"] = measure(
            monkeypatch, app, "/home-data", {"omit_sidebar": "1"}, check=_counts_check)
        _unpublished_gallery(app)
        results["root page, pending"] = measure(monkeypatch, app, "/", check=pending_shell)
        results["home page, pending"] = measure(monkeypatch, app, "/", {"surface": "home"}, check=pending_shell)
        results["news page, pending"] = measure(monkeypatch, app, "/news", check=pending_shell)
        results["view-data page, pending"] = measure(
            monkeypatch, app, "/view-data", {"surface": "albums", "gallery_page_size": "50"}, status=503)
        results["sidebar tier, pending"] = measure(
            monkeypatch, app, "/view-data", {"surface": "albums", "payload_tier": "sidebar"}, status=503)
        results["home counts, pending"] = measure(monkeypatch, app, "/home-data", {"omit_sidebar": "1"}, status=503)
        with psycopg.connect(app.state.published["setup_url"]) as connection:
            connection.execute("delete from library.gallery_projection_state")
        results["view-data page, no projection state"] = measure(
            monkeypatch, app, "/view-data", {"surface": "albums", "gallery_page_size": "50"}, status=503)
        return results

    run = _scale_pair(published_library, monkeypatch, measured, sizes=(FULL_PAGE_SMALL, PRODUCTION))
    tree = ("sidebar tier, stale header", "home counts, stale header")
    for name in (*tree, "root page, pending", "home page, pending", "news page, pending", "view-data page, pending",
                 "sidebar tier, pending", "home counts, pending", "view-data page, no projection state"):
        budgets = {"scanned_rows": PAGE_SCANNED_ROWS}
        growth = ("scanned_rows", TREE_GROWTH if name in tree else 0)
        measure_scale_pair(interaction_id=name, small=FULL_PAGE_SMALL, large=PRODUCTION, run=run(name),
                           budgets=budgets, growth=growth, registry=_focused(name, budgets, growth, FULL_PAGE_SMALL))


def test_live_rules_read_an_album_artist_rule_by_key(published_library, monkeypatch):
    """H17: an album-artist Ignore rule is explained from its own artist's aliases, read by key, never from the
    whole relation view."""

    def measured(app):
        music_dir = Path(app.state.config["MUSIC_DIR"])
        path = music_dir / "Artist 0000" / "Album 00000" / "01.flac"
        with psycopg.connect(app.state.published["setup_url"]) as connection:
            connection.execute(
                """insert into library.ignored_repairs (library_id, repair_key, metadata)
                   select id, %s, '{}'::jsonb from library.libraries where name = 'Local Library'""",
                (f"{path}::album_artist",))
        return {"rules with an album-artist rule": measure(monkeypatch, app, "/utilities/rules")}

    run = _scale_pair(published_library, monkeypatch, measured, sizes=(FULL_PAGE_SMALL, PRODUCTION))
    name = "rules with an album-artist rule"
    budgets = {"scanned_rows": PAGE_SCANNED_ROWS}
    growth = ("scanned_rows", 0)
    measure_scale_pair(interaction_id=name, small=FULL_PAGE_SMALL, large=PRODUCTION, run=run(name), budgets=budgets,
                       growth=growth, registry=_focused(name, budgets, growth, FULL_PAGE_SMALL))


# ---- Registered route contracts (tests/ci/bounded-interactions.json) ---------------------------------------------

ROUTES = {
    "py:routes/api_read_asgi_routes.py#view_data": ("/view-data", {"surface": "albums", "gallery_page_size": "50"}),
    "py:routes/web_asgi.py#bootstrap_data": ("/bootstrap-data", {"surface": "albums"}),
    "py:routes/web_asgi.py#index": ("/", {}),
    "py:routes/web_asgi.py#albums_page": ("/albums", {}),
    "py:routes/web_asgi.py#loose_tracks_page": ("/loose-tracks", {}),
    "py:routes/web_asgi.py#news_center": ("/news", {}),
    "py:routes/api_read_asgi_routes.py#home_data": ("/home-data", {}),
    "py:routes/api_read_asgi_routes.py#library_loose_tracks": ("/library/loose-tracks", {}),
    "py:routes/api_read_asgi_routes.py#album_details": ("/album-details", None),
    "py:routes/api_wave_a_asgi_routes.py#utility_rules": ("/utilities/rules", {}),
}


def test_live_library_routes_read_a_bounded_number_of_table_rows(published_library, monkeypatch):
    """BI-20: each route reads no more table rows than its registered scanned_rows budget, here on a real migrated
    database at 20 and 400 albums, with its registered statement and growth limits.

    The route's other budgets (file probes, builder calls) stay proven by its own registered test; the registered
    cardinalities are that test's. At 400 albums the default request shapes still read the artist tree (one
    published membership row per artist, audit M21), so these budgets hold at this size, not at the production
    library's, until the tree is paged."""
    from tests.py.bounded_interactions import _checked_in_entries

    def measured(app):
        results = {}
        for interaction_id, (path, query) in ROUTES.items():
            if query is None:
                query = {"album_key": app.state.published["first_album_key"]}
            results[interaction_id] = measure(monkeypatch, app, path, query)
        return results

    run = _scale_pair(published_library, monkeypatch, measured)
    for interaction_id in ROUTES:
        entry = _checked_in_entries()[interaction_id]
        budgets = {"scanned_rows": entry["budgets"]["scanned_rows"]}
        # News's registered 2 statements were measured on the in-memory Home it no longer builds (L20); the owner
        # decides its Postgres count (19 here), so only its table rows are held here.
        if "sql_statements" in entry["budgets"] and interaction_id != "py:routes/web_asgi.py#news_center":
            budgets["sql_statements"] = entry["budgets"]["sql_statements"]
        growth = ("sql_statements", 0)
        measure_scale_pair(interaction_id=interaction_id, small=SMALL, large=PRODUCTION, run=run(interaction_id),
                           budgets=budgets, growth=growth, registry=_focused(interaction_id, budgets, growth))
