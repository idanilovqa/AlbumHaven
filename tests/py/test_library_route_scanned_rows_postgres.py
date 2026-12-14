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
from tests.py.bounded_interactions import CountingConnection, OperationCounts, measure_scale_pair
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
            insert into library.non_album_track_rows (library_id, track_id, track, updated_at)
            select seed.library_id, %(base)s + n, jsonb_build_object('files', jsonb_build_array(
                (seed.track -> 'files' -> 0) || jsonb_build_object(
                  'track_id', %(base)s + n, 'track_file_id', %(base)s + n,
                  'private_path', (seed.track -> 'files' -> 0 ->> 'private_path') || '.stored-' || n,
                  '_order', jsonb_build_array('zz stored', 'Stored ' || lpad(n::text, 6, '0'), '', %(base)s + n),
                  '_list', (seed.track -> 'files' -> 0 -> '_list')
                    || jsonb_build_object('sort_title', 'stored ' || lpad(n::text, 6, '0'))))),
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

    def publish(albums: int, *, tracks_per_album: int = 1, artists: int | None = None, stored_loose: int = 1):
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
            _entry(music_dir, f"{FIRST_ARTIST}/{FIRST_ALBUM}/{track:02d}.flac", artist=FIRST_ARTIST,
                   album=FIRST_ALBUM, title=f"Song {track}", track_number=track)
            for track in range(1, tracks_per_album + 1)
        ]
        entries.append(_entry(music_dir, f"{FIRST_ARTIST}/Loose/Demo.flac", artist=FIRST_ARTIST, album="",
                              title="Demo"))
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
        # Fresh statistics, as autovacuum keeps them for a real library, so the planner reads it as production would.
        with psycopg.connect(setup_url, autocommit=True) as connection:
            connection.execute("analyze")
        app.state.published = {"setup_url": setup_url, "runtime_url": runtime_url, "albums": albums,
                               "artists": artists, "first_album_key": _first_album_key(runtime_url)}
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
        growth = ("scanned_rows", TREE_GROWTH if name in tree else 0)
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
    "py:routes/api_read_asgi_routes.py#album_details": ("/album-details", None),
    "py:routes/api_wave_a_asgi_routes.py#utility_rules": ("/utilities/rules", {}),
    # A window from the middle of the tree (0374): its rank is walked over the counted blocks.
    "py:routes/api_read_asgi_routes.py#library_artist_tree": (
        "/library/artist-tree", lambda size: {"start": str(size // 2), "size": "200"}),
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
def test_live_library_routes_read_a_bounded_number_of_table_rows(published_library, monkeypatch, group):
    """BI-20: each route reads no more table rows than its registered scanned_rows budget, and they grow no more
    than its registered growth, at the entry's own cardinalities on a real migrated database. Real-Postgres
    contracts hold scanned_rows only (owner, 2026-12-10); each route's other budgets are its fake-backed tests'."""
    from tests.py.bounded_interactions import _checked_in_entries

    unit, small, production = group
    interaction_ids = _registered_groups()[group]
    results: dict[int, dict[str, OperationCounts]] = {}
    for size in (small, production):
        app = published_library(**_library_of(unit, size))
        results[size] = {}
        for interaction_id in interaction_ids:
            path, query = ROUTES[interaction_id]
            if query is None:
                query = {"album_key": app.state.published["first_album_key"]}
            elif callable(query):
                query = query(size)
            counts = measure(monkeypatch, app, path, query)
            print(f"{interaction_id} at {size} {unit}: scanned_rows={counts.scanned_rows} "
                  f"unmeasured_reads={counts.unmeasured_reads} sql_statements={counts.sql_statements}")
            results[size][interaction_id] = OperationCounts(
                scanned_rows=counts.scanned_rows, unmeasured_reads=counts.unmeasured_reads)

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
    assert (absent["artist_rank"], absent["start"]) == (None, 0)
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


# ---- Loose Tracks pages (0373) ----------------------------------------------------------------------------------

# A store large enough that the first page leaves a later one (LIST_PAGE_SIZE is 50).
LOOSE_PAGED_SMALL = 130
LOOSE_ID = "py:routes/api_read_asgi_routes.py#library_loose_tracks"


def _loose_page(app, query: dict[str, object] | None = None, *, status: int = 200):
    _headers, body = _request(app, "/library/loose-tracks", query, status=status)
    return _json(body)


def _move_copies_to_interviews(app, every: int) -> None:
    """Every `every`th stored copy is marked an interview, as an exception edit would store it; 0373's triggers move
    its listed row and both sections' counts."""
    with psycopg.connect(app.state.published["setup_url"]) as connection:
        connection.execute("""
            update library.non_album_track_rows
            set track = jsonb_set(jsonb_set(track, '{files,0,_list,section_rank}', '1'),
                                  '{files,0,_list,section_type}', '"Interview"')
            where track_id >= 9000000000 and track_id %% %s = 0""", (every,))


def _stored_paths(app) -> set[str]:
    with psycopg.connect(app.state.published["setup_url"]) as connection:
        return {row[0] for row in connection.execute(
            """select files.value ->> 'private_path' from library.non_album_track_rows
               cross join lateral jsonb_array_elements(track -> 'files') as files(value)""").fetchall()}


def test_live_loose_tracks_pages_reach_every_stored_file_once_in_page_order(published_library):
    """0373: the first page names every section with its count; each section's pages then reach every stored file
    exactly once, in the page's order, so the whole list stays reachable. A position the server did not hand out
    is refused."""
    app = published_library(SMALL, stored_loose=LOOSE_PAGED_SMALL)
    _move_copies_to_interviews(app, 4)
    first = _loose_page(app)
    sections = first["library_non_album_sections"]

    assert [section["exception_type"] for section in sections] == ["Interview", ""]
    assert first["library_non_album_track_total"] == LOOSE_PAGED_SMALL == sum(
        section["file_count"] for section in sections)
    assert len(first["library_non_album_tracks"]) == 50
    seen: dict[str, list[str]] = {}
    for track in first["library_non_album_tracks"]:
        seen.setdefault(track["loose_section"], []).append(track["path"])
    interviews, other = sections
    assert interviews["next"] is None, "the interviews all fit on the first page"
    assert other["next"], "the first page ends inside Other"
    pages = 0
    for section in sections:
        after = section["next"]
        while after is not None:
            page = _loose_page(app, {"section": section["section"], **({"after": after} if after else {})})
            assert 0 < len(page["library_non_album_tracks"]) <= 50
            assert {track["loose_section"] for track in page["library_non_album_tracks"]} == {section["section"]}
            seen[section["section"]].extend(track["path"] for track in page["library_non_album_tracks"])
            after = page["library_non_album_section_next"]
            pages += 1
    assert pages == 2

    for section in sections:
        paths = seen[section["section"]]
        assert len(paths) == len(set(paths)) == section["file_count"]
    # Within a section, the page's sort key: the copies' titles, numbered in order.
    numbers = [int(path.rsplit(".stored-", 1)[1]) for path in seen[interviews["section"]]]
    assert numbers == sorted(numbers) == list(range(4, LOOSE_PAGED_SMALL, 4))
    # Every stored file once. The fixture's own media file is answered by its public token, not its private path:
    # compare the stored copies by path and the rest by count.
    listed = {path for paths in seen.values() for path in paths}
    stored = _stored_paths(app)
    copies = {path for path in stored if ".stored-" in path}
    assert copies <= listed and len(listed) == len(stored)

    _loose_page(app, {"section": "not-a-section"}, status=400)
    _loose_page(app, {"after": other["next"]}, status=400)
    _loose_page(app, {"section": other["section"], "q": "demo"}, status=400)


def test_live_a_later_loose_tracks_page_reads_the_same_rows_at_any_store_size(published_library, monkeypatch):
    """0373: a later page of a section is one keyset range per active root and category, so the table rows it reads
    do not grow with the stored loose tracks (the first page is the registered library_loose_tracks contract)."""
    from tests.py.bounded_interactions import _checked_in_entries

    entry = _checked_in_entries()[LOOSE_ID]
    production = entry["cardinalities"]["production"]
    name = "later loose page"

    def measured(app):
        first = _loose_page(app)
        [section] = [section for section in first["library_non_album_sections"] if section["next"]]
        return measure(monkeypatch, app, "/library/loose-tracks", {"section": section["section"],
                                                                    "after": section["next"]})

    results = {size: measured(published_library(SMALL, stored_loose=size)) for size in (LOOSE_PAGED_SMALL, production)}
    for size, counts in results.items():
        print(f"{name} at {size} stored loose tracks: scanned_rows={counts.scanned_rows}")
    budgets = {"scanned_rows": entry["budgets"]["scanned_rows"]}
    growth = ("scanned_rows", 0)
    registry = _focused(name, budgets, growth, LOOSE_PAGED_SMALL)
    registry["interactions"][0]["cardinalities"]["production"] = production
    measure_scale_pair(
        interaction_id=name, small=LOOSE_PAGED_SMALL, large=production, budgets=budgets, growth=growth,
        registry=registry, run=lambda size: OperationCounts(
            scanned_rows=results[size].scanned_rows, unmeasured_reads=results[size].unmeasured_reads),
    )


def test_live_library_wide_loose_tracks_on_view_data_read_one_keyset_page_at_any_store_size(
        published_library, monkeypatch):
    """Review 2026-12-11: the root page's loose tracks (`include_non_album`) and an artist page's library-wide list
    (`include_library_wide_non_album`) are the 0373 first keyset page, as /library/loose-tracks reads it: the table
    rows they read do not grow with the stored loose tracks (a whole-store read sorted every stored row)."""
    from music_app.services.loose_track_store import LIST_PAGE_SIZE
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
                assert 0 < len(tracks) <= LIST_PAGE_SIZE, (key, len(tracks))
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
