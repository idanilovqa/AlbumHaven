"""Library browse routes read a page, never the whole library (audit 2026-12-09: H1-H6, H17; guard BI-20).

A synthetic library is published on a real migrated database: one album through a scan's save, the others as its
rows cloned in SQL (as test_isolated_postgres_live's journal replay seeds 15,000 albums), then published by its
owners and analyzed as autovacuum keeps a real one. Each route is answered by the real app, and the table rows
Postgres read for it are counted (`scanned_rows`, tests/py/bounded_interactions.py): every read of the browse
repository's connections runs once more under EXPLAIN ANALYZE in a savepoint rolled back, with the planner's own
plan. The connections are counted at the repository seam, as the route contracts in
`test_library_route_bounded_contracts.py` count them.

The registered contracts run at each entry's own cardinalities (tests/ci/bounded-interactions.json); the focused
H1-H6 and H17 contracts at 60 and 400 albums.
"""
from __future__ import annotations

import contextlib
import json
from pathlib import Path

import psycopg
import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.bounded_interactions import CountingConnection, OperationCounts, largest_reads, measure_scale_pair
from tests.py.filesystem_operation_counting import count_filesystem_and_media
from tests.py.test_isolated_postgres_live import (
    _clone_first_album_rows,
    _dedicated_database_urls_or_skip,
    _finish_live_reconciliation,
    _finish_live_startup,
)

SMALL, PRODUCTION = 20, 400
ALBUMS_PER_ARTIST = 4
ROOT_ID = "scan-rows-main"
# The template album's artist; five digits, so the clones name up to 100,000 artists.
FIRST_ARTIST, FIRST_ALBUM = "Artist 00000", "Album 00000"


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
        patch.setattr(browse, "_pooled_connection", counted_pool)
        patch.setattr(browse, "_connect", counted_connect)
        with count_filesystem_and_media(patch, counts):
            yield counts


def _entry(music_dir: Path, relative: str, *, artist: str, album: str, title: str,
           track_number: int = 1) -> dict[str, object]:
    path = music_dir / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"media fixture")
    return {"path": str(path), "mtime": path.stat().st_mtime, "size": path.stat().st_size, "album": album,
            "album_artist": artist, "artist": artist, "title": title, "track_number": track_number, "disc_number": 1,
            "duration_seconds": 180, "year": 2001, "edition": "", "album_rating": 0, "library_root_id": ROOT_ID,
            "library_root_category": "main_library", "exception_type": None}


def _store_loose_copies(setup_url: str, copies: int) -> None:
    """`copies` more rows in the Loose Tracks store, set-based copies of its stored row, as
    test_live_loose_track_read_drains_fifty_waiting_marks_by_key_at_any_store_size seeds 20,000."""
    base = 9_000_000_000
    with isolatedPostgres._connect(setup_url) as connection:
        inserted = connection.execute("""
            insert into library.non_album_track_rows
              (library_id, track_id, track, scope_keys, list_key, tally, updated_at)
            select seed.library_id, %(base)s + n, jsonb_build_object('files', jsonb_build_array(
                (seed.track -> 'files' -> 0) || jsonb_build_object(
                  'track_id', %(base)s + n, 'track_file_id', %(base)s + n,
                  'private_path', (seed.track -> 'files' -> 0 ->> 'private_path') || '.stored-' || n,
                  '_order', jsonb_build_array('zz stored', 'Stored ' || lpad(n::text, 6, '0'), '', %(base)s + n)))),
              array[]::text[],
              -- Listed after the real rows in their own section, keyed as the store's writer keys them (0361).
              '0' || chr(1) || 'non-album rarity' || chr(1) || chr(1) || 'zz stored' || chr(1) || '1' || chr(1)
                || 'stored ' || lpad(n::text, 6, '0'),
              jsonb_build_array(jsonb_build_object(
                'root_id', (seed.track -> 'files' -> 0 ->> 'root_id')::bigint, 'library_category', 'main_library',
                'exception_type', 'Non-album rarity', 'collection_name', '', 'duration_seconds', 0)),
              now()
            from (select library_id, track from library.non_album_track_rows order by track_id limit 1) seed,
              generate_series(1, %(copies)s) n
        """, {"base": base, "copies": copies}).rowcount
    assert inserted == copies


@pytest.fixture
def published_library(monkeypatch, tmp_path):
    """`publish(albums, ...)` resets the database and publishes a library of that many albums of
    `tracks_per_album` tracks by `artists` artists (four albums each by default), with `stored_loose` rows in the
    Loose Tracks store; returns the app."""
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

    def publish(albums: int, *, tracks_per_album: int = 1, artists: int | None = None, stored_loose: int = 1,
                extra_entries=None, track_file: str = "{track:02d}.flac"):
        artists = artists or max(1, albums // ALBUMS_PER_ARTIST)
        isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)
        monkeypatch.setenv("ALBUM_HAVEN_APP_DATABASE_URL", runtime_url)
        monkeypatch.setattr(app_config.Config, "ALBUM_HAVEN_APP_DATABASE_URL", runtime_url)
        app = create_test_asgi_app(tmp_path / f"app-{albums}-{tracks_per_album}-{artists}-{stored_loose}", monkeypatch)
        config = app.state.config
        config["ALBUM_HAVEN_APP_DATABASE_URL"] = runtime_url
        music_dir = Path(config["MUSIC_DIR"])
        PostgresLibraryRootSettingsStore(config).save_settings({
            "main_library_roots": [{"id": ROOT_ID, "path": str(music_dir), "layout_mode": "artist"}],
            "hoarding_library_roots": [], "new_arrivals_roots": []})
        # The template album and one loose track go through a scan's save and startup publishes them.
        entries = [
            _entry(music_dir, f"{FIRST_ARTIST}/{FIRST_ALBUM}/{track_file.format(track=track)}", artist=FIRST_ARTIST,
                   album=FIRST_ALBUM, title=f"Song {track}", track_number=track)
            for track in range(1, tracks_per_album + 1)
        ]
        entries.append(_entry(music_dir, f"{FIRST_ARTIST}/Loose/Demo.flac", artist=FIRST_ARTIST, album="",
                              title="Demo"))
        # Albums a test names itself, saved by the same scan (`extra_entries(music_dir)`).
        entries.extend(extra_entries(music_dir) if extra_entries else ())
        PostgresScanCacheAdapter(config, connect=isolatedPostgres._connect).save_snapshot(
            {entry["path"]: entry for entry in entries}, "scanned-rows", 1.0, observed_library_root_ids={ROOT_ID})
        _finish_live_startup(config)
        if albums > 1:
            # The others are its rows, cloned in one statement per table; their inserts journal them, and their
            # owners publish them as after a scan.
            with isolatedPostgres._connect(setup_url) as connection:
                _clone_first_album_rows(connection, albums, artists=artists, artist_digits=5)
            _finish_live_reconciliation(config)
        repository = browse.PostgresLibraryBrowseRepository(config, connect=isolatedPostgres._connect)
        loose_track_store.prepare(repository._inventory_repository, repository._owned_connection_context)
        if stored_loose > 1:
            _store_loose_copies(setup_url, stored_loose - 1)
        isolatedPostgres.settle_maintenance(setup_url)
        app.state.published = {"setup_url": setup_url, "runtime_url": runtime_url, "albums": albums,
                               "artists": artists, "first_album_key": _first_album_key(runtime_url),
                               "first_album_ids": _first_album_ids(runtime_url)}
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


def _first_album_ids(runtime_url: str) -> str:
    """The same number of albums in the smallest library and the largest, as one covers request names them."""
    with isolatedPostgres._connect(runtime_url) as connection:
        rows = connection.execute("select id from library.local_albums order by id limit %s", (SMALL,)).fetchall()
    return ",".join(str(row["id"] if isinstance(row, dict) else row[0]) for row in rows)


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
    assert albums[0]["name"] == FIRST_ALBUM
    assert view["album_count"] == app.state.published["albums"]


def _counts_check(app, body):
    payload = _json(body)
    assert payload["album_count"] == app.state.published["albums"]
    assert payload["artist_count"] == app.state.published["artists"]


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
# The six previewed artists' album probe reads a few rows more or fewer between the sizes as its plan changes
# (PREVIEW_SLACK): 5 on PostgreSQL 17, bounded by those six artists, never by the library.
PREVIEW_SLACK = 5
TREE_GROWTH = (PRODUCTION - FULL_PAGE_SMALL) // ALBUMS_PER_ARTIST + PREVIEW_SLACK
# The sidebar tier, fresh or from a stale header, reads 9 rows fewer at the small size once its seed is vacuumed
# (index-only scans skip heap fetches) and the same at the large one, so it grows by 99 (approved).
SIDEBAR_TREE_GROWTH = 99
_TREE_GROWTHS = {"view-data sidebar tier": SIDEBAR_TREE_GROWTH, "sidebar tier, stale header": SIDEBAR_TREE_GROWTH}


def _measure_focused(published_library, monkeypatch, shapes, *, tree=()):
    """`shapes`: {name: (path, query, status, check)}; measures each at both sizes and holds it to PAGE_SCANNED_ROWS
    with no growth, except one membership row per artist for the names in `tree`, which answer the artist tree."""
    def measured(app):
        return {name: measure(monkeypatch, app, path, query, status=status, check=check)
                for name, (path, query, status, check) in shapes.items()}

    run = _scale_pair(published_library, monkeypatch, measured, sizes=(FULL_PAGE_SMALL, PRODUCTION))
    for name in shapes:
        budgets = {"scanned_rows": PAGE_SCANNED_ROWS}
        growth = ("scanned_rows", _TREE_GROWTHS.get(name, TREE_GROWTH) if name in tree else 0)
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
    """H2, H4, H5, H6: before the gallery is published, a route answers pending (pages render their pending shell,
    the albums page its first artists through their index, 0379, FTC-GALLERY-STARTUP-008P); while it is a generation
    behind, the last published header answers. None reads the library."""
    def pending_shell(app, body):
        assert b"Album 00000" not in body

    def first_artists(app, body):
        assert b"Album 00000" in body and b"Artist 00005" in body and b"Artist 00006" not in body

    def measured(app):
        results = {}
        _stale_gallery(app)
        results["sidebar tier, stale header"] = measure(
            monkeypatch, app, "/view-data", {"surface": "albums", "payload_tier": "sidebar"}, check=_counts_check)
        results["home counts, stale header"] = measure(
            monkeypatch, app, "/home-data", {"omit_sidebar": "1"}, check=_counts_check)
        _unpublished_gallery(app)
        results["root page, first start"] = measure(monkeypatch, app, "/", check=first_artists)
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
    for name in (*tree, "root page, first start", "home page, pending", "news page, pending", "view-data page, pending",
                 "sidebar tier, pending", "home counts, pending", "view-data page, no projection state"):
        budgets = {"scanned_rows": PAGE_SCANNED_ROWS}
        growth = ("scanned_rows", _TREE_GROWTHS.get(name, TREE_GROWTH) if name in tree else 0)
        measure_scale_pair(interaction_id=name, small=FULL_PAGE_SMALL, large=PRODUCTION, run=run(name),
                           budgets=budgets, growth=growth, registry=_focused(name, budgets, growth, FULL_PAGE_SMALL))


def test_live_rules_read_an_album_artist_rule_by_key(published_library, monkeypatch):
    """H17: an album-artist Ignore rule is explained from its own artist's aliases, read by key, never from the
    whole relation view."""

    def measured(app):
        music_dir = Path(app.state.config["MUSIC_DIR"])
        path = music_dir / FIRST_ARTIST / FIRST_ALBUM / "01.flac"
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
    "py:routes/api_read_asgi_routes.py#album_details": (
        "/album-details", lambda _size, published: {"album_key": published["first_album_key"]}),
    "py:routes/api_read_asgi_routes.py#album_covers": (
        "/album-covers", lambda _size, published: {"ids": published["first_album_ids"]}),
    "py:routes/api_wave_a_asgi_routes.py#utility_rules": ("/utilities/rules", {}),
    # A window from the middle of the tree (0374): its rank is walked over the counted blocks.
    "py:routes/api_read_asgi_routes.py#library_artist_tree": (
        "/library/artist-tree", lambda size, _published: {"start": str(size // 2), "size": "200"}),
}

# What each entry's cardinalities count, and the library that holds that many of it (the rest at its small size).
UNITS = {
    "py:routes/api_read_asgi_routes.py#view_data": "tracks",
    "py:routes/web_asgi.py#bootstrap_data": "tracks",
    "py:routes/web_asgi.py#index": "tracks",
    "py:routes/web_asgi.py#albums_page": "tracks",
    "py:routes/web_asgi.py#loose_tracks_page": "tracks",
    "py:routes/web_asgi.py#news_center": "tracks",
    "py:routes/api_read_asgi_routes.py#home_data": "tracks",
    "py:routes/api_read_asgi_routes.py#library_loose_tracks": "stored loose tracks",
    "py:routes/api_read_asgi_routes.py#album_details": "artists",
    "py:routes/api_read_asgi_routes.py#album_covers": "artists",
    "py:routes/api_wave_a_asgi_routes.py#utility_rules": "albums",
    "py:routes/api_read_asgi_routes.py#library_artist_tree": "artists",
}


def _library_of(unit: str, count: int) -> dict[str, int]:
    """`publish` arguments for a library holding `count` of `unit`."""
    if unit == "tracks":
        # Albums of 16 tracks, as a production library's average; 4 where the count does not divide by 16.
        tracks_per_album = 16 if count % 16 == 0 else 4
        assert count % tracks_per_album == 0, count
        return {"albums": count // tracks_per_album, "tracks_per_album": tracks_per_album}
    if unit == "artists":
        return {"albums": count, "artists": count}
    if unit == "stored loose tracks":
        return {"albums": SMALL, "stored_loose": count}
    assert unit == "albums", unit
    return {"albums": count}


def _registered_groups() -> dict[tuple[str, int, int], list[str]]:
    """The entries measured on one pair of libraries: same unit and cardinalities."""
    from tests.py.bounded_interactions import _checked_in_entries

    groups: dict[tuple[str, int, int], list[str]] = {}
    for interaction_id in ROUTES:
        cardinalities = _checked_in_entries()[interaction_id]["cardinalities"]
        key = (UNITS[interaction_id], cardinalities["small"], cardinalities["production"])
        groups.setdefault(key, []).append(interaction_id)
    return groups


@pytest.mark.parametrize("group", sorted(_registered_groups()), ids=lambda group: f"{group[0]}-{group[2]}")
def test_live_library_routes_read_a_bounded_number_of_table_rows(published_library, monkeypatch, group,
                                                                        record_property):
    """BI-20: each route reads no more table rows than its registered scanned_rows budget, and they grow no more
    than its registered growth, at the entry's own cardinalities on a real migrated database. Real-Postgres
    contracts hold scanned_rows only; each route's other budgets are its fake-backed tests'. The measured rows are
    recorded as properties of the test in the run's JUnit XML, so a passing run shows them too."""
    from tests.py.bounded_interactions import _checked_in_entries

    unit, small, production = group
    interaction_ids = _registered_groups()[group]
    results: dict[int, dict[str, OperationCounts]] = {}
    for size in (small, production):
        app = published_library(**_library_of(unit, size))
        results[size] = {}
        for interaction_id in interaction_ids:
            path, query = ROUTES[interaction_id]
            if callable(query):
                query = query(size, app.state.published)
            counts = measure(monkeypatch, app, path, query)
            print(f"{interaction_id} at {size} {unit}: scanned_rows={counts.scanned_rows} "
                  f"unmeasured_reads={counts.unmeasured_reads} sql_statements={counts.sql_statements}; "
                  f"largest reads: {largest_reads(counts)}")
            record_property(f"scanned_rows {interaction_id} at {size} {unit}", counts.scanned_rows)
            results[size][interaction_id] = OperationCounts(
                scanned_rows=counts.scanned_rows, unmeasured_reads=counts.unmeasured_reads)
            results[size][interaction_id].scanned_by_statement = getattr(counts, "scanned_by_statement", [])

    failures = []
    for interaction_id in interaction_ids:
        entry = _checked_in_entries()[interaction_id]
        try:
            measure_scale_pair(
                interaction_id=interaction_id, small=small, large=production,
                run=lambda size, interaction_id=interaction_id: results[size][interaction_id],
                budgets=entry["budgets"], growth=(entry["growth"]["metric"], entry["growth"]["largeMinusSmallMax"]),
            )
        except AssertionError as error:
            failures.append(str(error))
    assert not failures, "\n".join(failures)


# ---- Artist tree windows (0374) ---------------------------------------------------------------------------------

def test_live_artist_tree_windows_are_the_trees_rows_in_gallery_order(published_library):
    """A window from a rank and the window around an artist are the tree's own artists in gallery order, with the
    whole tree's count; the root page and the root sidebar carry its first window, never the whole tree."""
    artists = 300
    app = published_library(albums=artists, artists=artists)
    names = [f"Artist {number:05d}" for number in range(artists)]

    def window(query, status=200):
        return _json(_request(app, "/library/artist-tree", query, status=status)[1])

    first = window({"start": "0"})
    assert first["artist_count"] == artists
    assert (first["start"], [row["artist"] for row in first["artists"]]) == (0, names[:200])
    later = window({"start": "150", "size": "200"})
    assert (later["start"], [row["artist"] for row in later["artists"]]) == (150, names[150:])
    around = window({"artist": "Artist 00250", "before": "100", "size": "20"})
    assert (around["artist_rank"], around["start"]) == (250, 150)
    assert [row["artist"] for row in around["artists"]] == names[150:170]
    assert all(row["count"] == 1 for row in around["artists"])
    absent = window({"artist": "Nobody At All"})
    assert (absent["artist_found"], absent["artist_rank"], absent["artists"]) == (False, None, [])
    assert around["artist_found"] is True
    assert window({"start": "-1"}, status=400)["ok"] is False
    assert window({"size": "many"}, status=400)["ok"] is False

    page = _json(_request(app, "/view-data", {"surface": "albums", "gallery_page_size": "50"})[1])
    assert (page["artist_count"], page["artists_sidebar_start"]) == (artists, 0)
    assert [row["artist"] for row in page["artists_sidebar"]] == names[:100]
    selected = _json(_request(app, "/view-data", {"surface": "albums", "artist": "Artist 00250",
                                                   "root_sidebar": "1"})[1])
    assert selected["artist_count"] == artists
    assert selected["artists_sidebar_start"] == 170, "the window around the selection, from 80 rows above it"
    assert "Artist 00250" in [row["artist"] for row in selected["artists_sidebar"]]


def test_live_an_artist_missing_from_the_tree_is_said_so_never_answered_with_its_first_window(published_library):
    """A window asked around an artist the published tree does not list answers that it does not, with no rows
    and the tree revision it read, never the first window: the page keeps the rows it holds and asks once more
    only when /status reports another tree revision. An artist an edit has not published yet answers with the
    tree behind; one the library does not have answers with the tree current."""
    app = published_library(albums=300, artists=300)

    def window(query):
        return _json(_request(app, "/library/artist-tree", query)[1])

    missing = window({"artist": "Nobody At All", "before": "100", "size": "200"})
    assert (missing["artist_found"], missing["artist_rank"], missing["artists"]) == (False, None, [])
    assert missing["tree_behind"] is False
    assert missing["artist_count"] == 300
    current_revision = missing["artist_tree_revision"]
    assert current_revision and not current_revision.endswith("-behind")

    # An edit moves the generation past the published headers before its publication (the tree is behind).
    with isolatedPostgres._connect(app.state.published["setup_url"]) as connection:
        connection.execute("update library.gallery_projection_state set generation = generation + 1")
    unpublished = window({"artist": "Artist Not Yet Published", "before": "100", "size": "200"})
    assert (unpublished["artist_found"], unpublished["artists"]) == (False, [])
    assert unpublished["tree_behind"] is True
    assert unpublished["artist_tree_revision"].endswith("-behind")
    assert unpublished["artist_tree_revision"] != current_revision
    found = window({"artist": "Artist 00250", "before": "100", "size": "20"})
    assert (found["artist_found"], found["artist_rank"], found["start"]) == (True, 250, 150)


# The window around a name (the exact search's early selection, FTC-SEARCH-NAV-003A): the name's own lookup, its
# rank over the counted blocks and one window of 200. Each of the two tree reads is capped by the tree's shape
# (under about 1,000 rows at any size, test_gallery_artist_tree_postgres.py's TREE_READ_BUDGET); the request
# as a whole is held to that one cap. The name is found by key: a row or two at any size.
ARTIST_TREE_BY_NAME_BUDGET = {"scanned_rows": 1100, "sql_statements": 8}
ARTIST_NAME_LOOKUP_ROWS = 2
ARTIST_TREE_ID = "py:routes/api_read_asgi_routes.py#library_artist_tree"


def _artist_name_lookups(counts: OperationCounts) -> list[tuple[int, str]]:
    """(rows read, plan) of each read that finds an artist of the tree by its name (gallery_artist_tree's
    _ARTIST_BY_NAME_SQL); a statement's label and its plan are recorded together, in order."""
    labels = getattr(counts, "scanned_by_statement", ())
    plans = getattr(counts, "plan_by_statement", ())
    return [(rows, plan) for (rows, plan), (_rows, label) in zip(plans, labels)
            if label.startswith("select artist_id from library.gallery_membership_artists")]


def test_live_artist_tree_window_around_a_name_finds_it_by_key_at_any_size(published_library, monkeypatch,
                                                                             record_property):
    """`/library/artist-tree?artist=<name>&before=100&size=200`, as an exact search outside the held window asks
    it: the name is found through its index (gallery_membership_artist_name_idx, 0374), never by reading the
    scope's artists in order until it turns up, and the request reads a bounded number of rows and statements at
    20 and at 20,000 artists. A name in another letter case is not this artist: answered so, as cheaply. The
    measured rows and statements are recorded as a property of the test in the run's JUnit XML."""
    from tests.py.bounded_interactions import _checked_in_entries

    cardinalities = _checked_in_entries()[ARTIST_TREE_ID]["cardinalities"]
    small, production = cardinalities["small"], cardinalities["production"]
    results: dict[str, dict[int, OperationCounts]] = {"found": {}, "other letter case": {}}
    measured: list[dict[str, object]] = []
    for size in (small, production):
        app = published_library(albums=size, artists=size)
        rank = size // 2
        name = f"Artist {rank:05d}"

        def found(_app, body, rank=rank, name=name):
            payload = _json(body)
            assert (payload["artist_found"], payload["artist_rank"]) == (True, rank)
            assert payload["start"] == max(rank - 100, 0)
            assert name in [row["artist"] for row in payload["artists"]]
            assert len(payload["artists"]) == min(200, size - payload["start"])

        def not_found(_app, body):
            payload = _json(body)
            assert (payload["artist_found"], payload["artist_rank"], payload["artists"]) == (False, None, [])

        for case, artist, check in (("found", name, found), ("other letter case", name.upper(), not_found)):
            counts = measure(monkeypatch, app, "/library/artist-tree",
                             {"artist": artist, "before": "100", "size": "200"}, check=check)
            lookups = _artist_name_lookups(counts)
            print(f"artist tree around a name, {case}, at {size} artists: scanned_rows={counts.scanned_rows} "
                  f"sql_statements={counts.sql_statements} unmeasured_reads={counts.unmeasured_reads}; "
                  f"name lookups: {lookups}; largest reads: {largest_reads(counts)}")
            assert lookups, "the read that finds the artist by its name was not counted"
            for rows, plan in lookups:
                # At twenty artists the table (every scope's rows, 80 measured) fits one page, which Postgres
                # reads whole: the request's own budget holds that size. The index is the large size's proof.
                if size == production:
                    assert rows <= ARTIST_NAME_LOOKUP_ROWS, (case, size, rows, plan)
                    assert "using gallery_membership_artist_name_idx" in plan, (case, size, plan)
            results[case][size] = counts
            measured.append({"case": case, "artists": size, "scanned_rows": counts.scanned_rows,
                             "sql_statements": counts.sql_statements,
                             "name_lookup_rows": [rows for rows, _plan in lookups]})
    record_property("artist_tree_around_a_name", json.dumps(measured))

    for case, by_size in results.items():
        interaction_id = f"artist tree around a name, {case}"
        measure_scale_pair(
            interaction_id=interaction_id, small=small, large=production,
            run=lambda size, by_size=by_size: by_size[size],
            budgets=ARTIST_TREE_BY_NAME_BUDGET, growth=("scanned_rows", ARTIST_TREE_BY_NAME_BUDGET["scanned_rows"]),
            registry={"interactions": [{
                "id": interaction_id, "cardinalities": {"small": small, "production": production},
                "budgets": ARTIST_TREE_BY_NAME_BUDGET,
                "growth": {"metric": "scanned_rows",
                           "largeMinusSmallMax": ARTIST_TREE_BY_NAME_BUDGET["scanned_rows"]}}]})


def test_live_two_spellings_of_one_artist_are_one_tree_row_found_only_as_it_is_spelled(published_library):
    """What the tree does with an artist tagged in two letter cases: its albums share one row (an artist is
    identified by its name with case removed), named in one of the spellings. The window around a name matches
    that row's spelling exactly; the other spelling is answered as not in the tree. The exact search's early
    selection relies on neither: it checks every returned row and selects only a single match."""
    spellings = ("Twin Spelling", "TWIN SPELLING")

    def twins(music_dir):
        # Folders that differ by more than case: a case-insensitive filesystem would merge them.
        return [_entry(music_dir, f"Twin {number}/Album {number}/01.flac", artist=artist,
                       album=f"Twin Album {number}", title="Song")
                for number, artist in enumerate(spellings, start=1)]

    app = published_library(1, extra_entries=twins)

    def window(query):
        return _json(_request(app, "/library/artist-tree", query)[1])

    rows = [row for row in window({"start": "0"})["artists"] if row["artist"].casefold() == spellings[0].casefold()]
    assert len(rows) == 1, rows
    assert rows[0]["count"] == 2, "both spellings' albums are the one row's"
    listed = rows[0]["artist"]
    assert listed in spellings
    other = next(spelling for spelling in spellings if spelling != listed)
    assert window({"artist": listed, "before": "100", "size": "200"})["artist_found"] is True
    unlisted = window({"artist": other, "before": "100", "size": "200"})
    assert (unlisted["artist_found"], unlisted["artists"]) == (False, [])


# ---- Library-wide Loose Tracks pages (0361) ---------------------------------------------------------------------

# A store large enough that the first page leaves a later one (loose_track_store.PAGE_SIZE is 100).
LOOSE_PAGED_SMALL = 260
LOOSE_ID = "py:routes/api_read_asgi_routes.py#library_loose_tracks"


def test_live_library_wide_loose_tracks_on_view_data_read_one_keyset_page_at_any_store_size(
        published_library, monkeypatch):
    """Review 2026-12-11: the root page's loose tracks (`include_non_album`) and an artist page's library-wide list
    (`include_library_wide_non_album`) are the 0361 first keyset page, as /library/loose-tracks reads it: the table
    rows they read do not grow with the stored loose tracks (a whole-store read sorted every stored row)."""
    from music_app.services.loose_track_store import PAGE_SIZE
    from tests.py.bounded_interactions import _checked_in_entries

    production = _checked_in_entries()[LOOSE_ID]["cardinalities"]["production"]
    shapes = {
        "root page with loose tracks": (
            {"surface": "albums", "gallery_page_size": "50", "include_non_album": "1"}, "non_album_tracks"),
        "artist page with library-wide loose tracks": (
            {"surface": "albums", "artist": FIRST_ARTIST, "include_non_album": "1",
             "include_library_wide_non_album": "1"}, "library_non_album_tracks"),
    }

    def measured(app):
        results = {}
        for name, (query, key) in shapes.items():
            def check(_app, body, key=key):
                tracks = _json(body)[key]
                assert 0 < len(tracks) <= PAGE_SIZE, (key, len(tracks))
            results[name] = measure(monkeypatch, app, "/view-data", query, check=check)
        return results

    results = {size: measured(published_library(SMALL, stored_loose=size)) for size in (LOOSE_PAGED_SMALL, production)}
    for size, named in results.items():
        for name, counts in named.items():
            print(f"{name} at {size} stored loose tracks: scanned_rows={counts.scanned_rows}")
    for name in shapes:
        budgets = {"scanned_rows": PAGE_SCANNED_ROWS}
        growth = ("scanned_rows", 0)
        registry = _focused(name, budgets, growth, LOOSE_PAGED_SMALL)
        registry["interactions"][0]["cardinalities"]["production"] = production
        measure_scale_pair(
            interaction_id=name, small=LOOSE_PAGED_SMALL, large=production, budgets=budgets, growth=growth,
            registry=registry, run=lambda size, name=name: OperationCounts(
                scanned_rows=results[size][name].scanned_rows, unmeasured_reads=results[size][name].unmeasured_reads),
        )


# ---- Playlists and Album Tops (0753) ----------------------------------------------------------------------------

# Both libraries fill two pages of a list that holds all of them (saved_lists.PAGE_SIZE, SAVED_LIST_PAGE), with more
# artists than a page names. The large one is past the size where the planner rightly reads a small table whole.
LISTS_SMALL, LISTS_LARGE = 1000, 20000
# A page of 200 entries: each entry with its song, file, album, artists and card, and the reader's own overlays.
LIST_PAGE_SCANNED_ROWS = 3000
# Planner choice between two indexes of one small table; never a row per entry of the list.
LIST_GROWTH = 20


def test_live_whole_library_lists_open_by_the_page_at_any_library_size(published_library, monkeypatch):
    """Owner, 2026-12-27: a playlist or an Album Top of the whole library opens by its page, says its stored count
    without reading its albums, and importing a small file reads that file's songs. None of them reads the rest."""
    from music_app.services import saved_lists
    from tests.py.asgi_testing import run_asgi_request
    from tests.py.live_route_scans import counting_postgres
    from tests.py.test_playlist_files import fpl

    def lists_of_everything(app, albums):
        with isolatedPostgres._connect(app.state.published["runtime_url"]) as connection:
            library = connection.execute("select id from library.libraries where name = 'Local Library'").fetchone()["id"]
            songs = [row["id"] for row in connection.execute(
                "select id from library.local_tracks where library_id = %s and album_id is not null order by id desc",
                (library,))]
            saved = {}
            for kind in saved_lists.KINDS:
                saved[kind] = saved_lists.create_list(connection, 1, library, kind, "Everything")
                assert saved_lists.add_songs(connection, saved[kind], songs) >= albums
            connection.commit()
        isolatedPostgres.settle_maintenance(app.state.published["setup_url"])
        return {kind: row["ref"] for kind, row in saved.items()}

    def measured(albums):
        # Every album's file has its own name, as most files of a real library do.
        app = published_library(albums, track_file=f"{FIRST_ALBUM} {{track:02d}}.flac")
        refs = lists_of_everything(app, albums)
        results = {}

        def ask(name, method, path, **request):
            for counts in (OperationCounts(), OperationCounts()):  # the first settles process-wide setup
                with counting_postgres(monkeypatch, counts):
                    status, _headers, body = run_asgi_request(app, method, path, **request)
                assert status == 200, (name, status, body[:500])
            results[name] = counts
            print(f"{name} at {albums} albums: scanned_rows={counts.scanned_rows} "
                  f"sql_statements={counts.sql_statements}; largest reads: {largest_reads(counts)}")
            return _json(body.splitlines()[-1])  # a file being read answers in lines, the last one whole

        songs = f"/playlists/{refs[saved_lists.PLAYLIST]}/songs"
        first = ask("playlist, first page", "GET", songs)
        assert (len(first["library_non_album_tracks"]), first["list"]["count"] >= albums) == (200, True)
        later = ask("playlist, later page", "GET", songs, query={"after": str(first["after"])})
        assert later["library_non_album_tracks"]
        # Back to the playing song: the page that reaches it, the song named as its row names it.
        reached = ask("playlist, page of a song", "GET", songs,
                      query={"after": "0", "through": later["library_non_album_tracks"][0]["track_id"]})
        assert len(reached["library_non_album_tracks"]) == 400

        # A row names its file by reference; the page sends that back, and the song it means is added once.
        made = run_asgi_request(app, "POST", "/playlists", json_body={"title": "Sent"})
        sent = first["library_non_album_tracks"][4:1:-1]
        assert all(isinstance(row["track_id"], str) and isinstance(row["song_id"], int) for row in sent)
        fresh = f"/playlists/{_json(made[2])['list']['ref']}"
        again = ask("songs sent to a playlist", "POST", f"{fresh}/items",
                    json_body={"track_ids": [row["track_id"] for row in sent]})
        assert (again["changed"], again["list"]["count"]) == (0, 3)
        status, _headers, body = run_asgi_request(app, "GET", f"{fresh}/songs")
        assert [row["song_id"] for row in _json(body)["library_non_album_tracks"]] == [row["song_id"] for row in sent]
        status, _headers, body = run_asgi_request(app, "DELETE", f"{fresh}/items", json_body={"track_ids": [sent[1]["song_id"]]})
        assert (status, _json(body)["changed"], _json(body)["list"]["count"]) == (200, 1, 2)

        top = {"surface": "albums", "album_top": refs[saved_lists.ALBUM_TOP]}
        first = ask("Album Top, first page", "GET", "/view-data", query=top)
        assert (len(first["artist_groups"][0]["albums"]), first["album_count"]) == (200, albums)
        later = ask("Album Top, later page", "GET", "/view-data", query={
            **top, "gallery_cursor": first["gallery_page"]["next_cursor"],
            "gallery_revision": first["gallery_page"]["revision"]})
        assert later["artist_groups"][0]["albums"] and later["album_count"] == albums

        status, _headers, body = run_asgi_request(app, "PATCH", f"/album-tops/{refs[saved_lists.ALBUM_TOP]}",
                                                  json_body={"order": "artist", "group_artists": True})
        assert status == 200, body
        grouped = ask("Album Top, under its artists", "GET", "/view-data", query=top)
        groups = grouped["artist_groups"]
        assert sum(len(group["albums"]) for group in groups) == 200 and len(groups) > 1
        assert all(album["album_artist"] == group["artist"] for group in groups for album in group["albums"])

        ask("the lists of the side panel", "GET", "/album-tops")
        file = fpl((f"file://X:\\Old\\{FIRST_ARTIST}\\{FIRST_ALBUM}\\{FIRST_ALBUM} 01.flac", [], 0),
                   ("file://X:\\gone.flac", [("ARTIST", ["Artist 00001"]), ("TITLE", ["Song 1"])], 0))
        read = ask("import of a small file", "POST", "/utilities/imports/local-playlists/analyze",
                   query={"filename": "Small.fpl"}, body=file, stays_connected=True)
        assert read["preview"]["songs"] >= 1
        for kind in ("playlist", "album_top"):
            shown = ask(f"what a small file holds, as {kind}", "GET", "/utilities/imports/local-playlists/entries",
                        query={"ref": read["preview"]["ref"], "kind": kind})
            assert shown["entries"]
        return results

    results = {albums: measured(albums) for albums in (LISTS_SMALL, LISTS_LARGE)}
    failures = []
    for name in results[LISTS_SMALL]:
        budgets, growth = {"scanned_rows": LIST_PAGE_SCANNED_ROWS}, ("scanned_rows", LIST_GROWTH)
        registry = _focused(name, budgets, growth, LISTS_SMALL)
        registry["interactions"][0]["cardinalities"]["production"] = LISTS_LARGE
        try:
            measure_scale_pair(interaction_id=name, small=LISTS_SMALL, large=LISTS_LARGE, budgets=budgets,
                               growth=growth, registry=registry, run=lambda albums, name=name: results[albums][name],
                               small_reads_by_key=True)
        except AssertionError as error:
            failures.append(str(error))
    assert not failures, "\n".join(failures)


# ---- A MusicBrainz series' gallery (0943) -----------------------------------------------------------------------

# Both series fill two pages of 200 albums (series_tree_projection.PAGE_SIZE).
SERIES_SMALL, SERIES_LARGE = 400, 1600
# A page of 200 albums: each with its place, its stored card, its artist and the reader's own overlays.
SERIES_PAGE_SCANNED_ROWS = 4000
# Planner choice between two indexes of one small table; never a row per album of the series.
SERIES_GROWTH = 20
WHOLE_SERIES = "00000000-0000-4000-8000-00000000a002"


def _series_of_every_album(app) -> None:
    """Every album of the published library in one series, each by a release group of its own."""
    from datetime import datetime, timezone

    from music_app.services import series_tree_projection

    with isolatedPostgres._connect(app.state.published["setup_url"]) as connection:
        params = {"series": WHOLE_SERIES, "library": connection.execute(
            "select id from library.libraries where name = 'Local Library'").fetchone()["id"]}
        connection.execute("insert into integration.musicbrainz_series (mbid, name, series_type, refreshed_at)"
                           " values (%(series)s, 'Every Album', 'Release group series', now())", params)
        connection.execute(
            "insert into integration.musicbrainz_release_groups (mbid, title, first_release_date, refreshed_at)"
            " select md5(album_key)::uuid, title, (1970 + id %% 40)::text, now()"
            " from library.local_albums where library_id = %(library)s", params)
        connection.execute(
            "insert into integration.musicbrainz_release_group_series (release_group_mbid, series_mbid, ordering_key)"
            " select md5(album_key)::uuid, %(series)s, id from library.local_albums where library_id = %(library)s", params)
        connection.execute(
            "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
            " decision_source, matcher_version, observed_at) select library_id, album_key, 'release_group',"
            " md5(album_key)::uuid, 'automatic', 2, now() from library.local_albums where library_id = %(library)s",
            params)
    with isolatedPostgres._connect(app.state.published["runtime_url"]) as connection:
        while series_tree_projection.backfill_batch(connection, observed_at=datetime.now(timezone.utc)) is not None:
            pass
        while series_tree_projection.drain(connection):
            pass
    isolatedPostgres.settle_maintenance(app.state.published["setup_url"])


def test_live_a_series_opens_by_the_page_at_any_size(published_library, monkeypatch):
    """A page of a series reads its albums' stored cards, by the published gallery's own scope: no song and no file,
    and the count without its albums."""
    from music_app.services import library_browse_postgres as browse

    def no_songs():
        raise AssertionError("an album of the page was built from its songs")

    def measured(app):
        _series_of_every_album(app)
        monkeypatch.setattr(browse, "_series_page_rows_sql", no_songs)
        view = {"surface": "albums", "series": WHOLE_SERIES}
        shown = {}

        def check(_app, body):
            shown.update(_json(body))
            assert len(shown["artist_groups"][0]["albums"]) == 200
            assert shown["album_count"] == app.state.published["albums"]
            assert all(album["track_count_preview"] == 1 for album in shown["artist_groups"][0]["albums"])

        results = {"series, first page": measure(monkeypatch, app, "/view-data", view, check=check)}
        cursor = shown["gallery_page"]["next_cursor"]
        results["series, later page"] = measure(
            monkeypatch, app, "/view-data", {**view, "gallery_cursor": cursor}, check=check)
        for name, counts in results.items():
            print(f"{name} at {app.state.published['albums']} albums: scanned_rows={counts.scanned_rows} "
                  f"sql_statements={counts.sql_statements}; largest reads: {largest_reads(counts)}")
        return results

    results = {size: measured(published_library(size)) for size in (SERIES_SMALL, SERIES_LARGE)}
    for name in results[SERIES_SMALL]:
        budgets, growth = {"scanned_rows": SERIES_PAGE_SCANNED_ROWS}, ("scanned_rows", SERIES_GROWTH)
        registry = _focused(name, budgets, growth, SERIES_SMALL)
        registry["interactions"][0]["cardinalities"]["production"] = SERIES_LARGE
        measure_scale_pair(interaction_id=name, small=SERIES_SMALL, large=SERIES_LARGE, budgets=budgets, growth=growth,
                           registry=registry, run=lambda size, name=name: results[size][name])
