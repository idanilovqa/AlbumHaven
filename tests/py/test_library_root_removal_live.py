"""FTC-LIBROOTS-026: removing a library root hides its albums on every surface; adding it back restores them.

Removing a root deactivates its row (library.library_roots.is_active). Its files stay, so the removal is undone
by adding the root back with no rescan. The removal is an explicit user action, so it journals each album under
that root (keyed by the root), and each surface drains those albums only: no whole-library rebuild.
"""
from __future__ import annotations

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)
from tests.py.test_problematic_albums import (
    _indexed_problematic_items, _no_whole_library_pass, _ready_problematic_index,
)

KEPT = "Kept Root Album"
REMOVED = "Removed Root Album"
REMOVED_ARTIST = "Removed Root Owner"
# Already "Album not found" (its file deleted) before its root is removed.
MISSING = "Missing Root Album"
MISSING_ARTIST = "Missing Root Owner"


@pytest.fixture
def two_root_library(watcher_repair_inventory, monkeypatch):
    from music_app.services import problematic_index

    fixture = watcher_repair_inventory
    kept = fixture.entry("Kept Owner/Kept/01.flac", artist="Kept Owner", album=KEPT)
    kept["album_artist"] = "Kept Owner"
    # With no covers, Problematic Files lists both albums.
    removed = [fixture.entry(f"{REMOVED_ARTIST}/Removed/0{n}.flac", root=1, artist=REMOVED_ARTIST, album=REMOVED)
               for n in (1, 2)]
    for entry in removed:
        entry["album_artist"] = REMOVED_ARTIST
        entry["year"] = None
    missing = fixture.entry(f"{MISSING_ARTIST}/Missing/01.flac", root=1, artist=MISSING_ARTIST, album=MISSING)
    missing["album_artist"] = MISSING_ARTIST
    fixture.seed(kept, *removed, missing)
    fixture.database_url = fixture.config["ALBUM_HAVEN_APP_DATABASE_URL"]
    _ready_problematic_index(fixture.database_url)
    problematic_index.wait_for_background_work()
    # Marks stay where the test reads them; the drain below is the production one.
    monkeypatch.setattr(problematic_index, "queue_maintenance", lambda _repository: None)
    _delete_on_disk(fixture, missing["path"])
    return fixture


def _delete_on_disk(fixture, path):
    """What the watcher writes and runs after a file under the hoard root is deleted."""
    from music_app.services.state import invalidate_targeted_library_projections

    fixture.adapter.persist_targeted_inventory_mutation(
        root_id="repair-hoard", active_file_entries={}, deleted_paths=(path,))
    invalidate_targeted_library_projections(
        {}, fixture.config, revision=0, affected_album_keys=(), track_paths=(path,))
    _drain(fixture, require_update=False)


def _rows(fixture, sql, params=()):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        cursor = connection.execute(sql, params)
        return cursor.fetchall() if cursor.description is not None else []


def _save_roots(fixture, *, with_hoard):
    from music_app.services.library_roots_postgres import PostgresLibraryRootSettingsStore

    main, hoard = fixture.roots
    PostgresLibraryRootSettingsStore(fixture.config).save_settings({
        "main_library_roots": [main], "hoarding_library_roots": [hoard] if with_hoard else [],
        "new_arrivals_roots": [],
    })


def _surfaces(fixture):
    """What each surface serves: gallery albums, album search, the Artist Tree and Problematic Files."""
    from music_app.services import gallery_projection_postgres as gallery
    from music_app.services import library_browse_postgres as browse

    repository = browse.PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        served = gallery.load_gallery_projection_page(connection, browse._root_sidebar_view_state({}), {})
    assert served is not None, "The published gallery serves the page."
    sidebar = repository.build_root_sidebar_payload()

    def search(query):
        payload = repository.build_search_payload(query_params={"q": query, "surface": "albums"})
        return sorted(item["name"] for group in payload["artist_groups"] for item in group["albums"])

    return {
        "gallery": sorted(item["album_title"] for item in served[0]),
        "search": search(REMOVED) + search(REMOVED_ARTIST) + search(MISSING) + search(KEPT),
        "missing": sorted(row["album_title"] for row in repository._load_missing_album_rows()),
        "tree": sorted(item["artist"] for item in sidebar["artists_sidebar"]),
        "problematic": sorted(item["name"] for item in _indexed_problematic_items(fixture.database_url, limit=50)),
    }


def _journaled(fixture):
    return {table: [row["album_id"] for row in _rows(fixture, f"select album_id from library.{table} order by 1")]
            for table in ("local_relation_dirty_albums", "problematic_index_dirty_albums")}


def _drain(fixture, *, require_update=True):
    """The keyed drains production queues for a journaled save: relations with gallery membership, then the
    Problematic Files index's marks."""
    from music_app.services import library_browse_postgres as browse
    from music_app.services import problematic_index
    from music_app.services.scoped_relation_projection import ensure_pending_relation_projection_ready

    result = ensure_pending_relation_projection_ready(fixture.config)
    assert (result.get("updated") or not require_update) and not result.get("gallery_rebuild_required"), result
    assert problematic_index.refresh(browse.PostgresLibraryBrowseRepository({
        "ALBUM_HAVEN_APP_DATABASE_URL": fixture.database_url, problematic_index.ENABLED_KEY: "1"}))
    assert _journaled(fixture) == {"local_relation_dirty_albums": [], "problematic_index_dirty_albums": []}


def test_live_removing_a_root_hides_its_albums_everywhere_and_adding_it_back_restores_them(
    two_root_library, monkeypatch,
):
    from music_app.services import gallery_projection_postgres as gallery

    fixture = two_root_library
    root_albums = [row["id"] for row in _rows(
        fixture, "select id from library.local_albums where title = any(%s) order by id", ([REMOVED, MISSING],))]
    before = _surfaces(fixture)
    assert before["gallery"] == [KEPT, MISSING, REMOVED]
    assert before["search"] == [REMOVED, REMOVED, MISSING, KEPT]
    assert before["missing"] == [MISSING]
    assert {REMOVED_ARTIST, MISSING_ARTIST} <= set(before["tree"])
    assert before["problematic"] == [KEPT, MISSING, REMOVED]

    # Only the removed root's album is journaled and drained: no whole-library gallery, relation or
    # Problematic Files pass.
    _no_whole_library_pass(monkeypatch)
    monkeypatch.setattr(gallery, "_ensure_gallery_projection_ready",
                        lambda *_args, **_kwargs: pytest.fail("the whole gallery must not be rebuilt"))
    _save_roots(fixture, with_hoard=True)
    assert _journaled(fixture) == {"local_relation_dirty_albums": [], "problematic_index_dirty_albums": []}, (
        "A save that keeps every root journals nothing.")
    _save_roots(fixture, with_hoard=False)
    assert _journaled(fixture) == {
        "local_relation_dirty_albums": root_albums, "problematic_index_dirty_albums": root_albums}
    _drain(fixture)
    removed = _surfaces(fixture)
    assert removed["gallery"] == [KEPT]
    assert removed["search"] == [KEPT]
    assert removed["missing"] == []
    assert REMOVED_ARTIST not in removed["tree"] and MISSING_ARTIST not in removed["tree"]
    assert "Kept Owner" in removed["tree"]
    assert removed["problematic"] == [KEPT]

    _save_roots(fixture, with_hoard=True)
    assert _journaled(fixture) == {
        "local_relation_dirty_albums": root_albums, "problematic_index_dirty_albums": root_albums}
    _drain(fixture)
    assert _surfaces(fixture) == before
