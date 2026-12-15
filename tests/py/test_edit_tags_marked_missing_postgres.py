"""Live: the Edit Tags save reads a selected file's last-known row after a watcher marked it missing
(2026-12-08, FTC-TAGS-044 race). Real migrated inventory; the active reads are unchanged."""
from __future__ import annotations

from pathlib import Path

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import (  # noqa: F401 (live fixture)
    watcher_repair_inventory,
)

ALBUM = "Marked Missing Album"


def _mark_missing(fixture, path):
    """As the watcher's pass leaves a file it saw deleted: the row stays, marked stale."""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("""update library.local_track_files
                              set metadata = jsonb_set(metadata, '{scan_cache,stale}', 'true'::jsonb)
                              where private_path = %s""", (path,))


def test_live_a_file_marked_missing_is_read_by_its_last_known_row_only_when_asked(watcher_repair_inventory):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    fixture = watcher_repair_inventory
    tracks = [fixture.entry(f"Owner/{ALBUM}/{number:02}.flac", album=ALBUM) for number in (1, 2, 3)]
    fixture.seed(*tracks)
    kept, cut = tracks[0]["path"], tracks[1]["path"]
    Path(cut).unlink()
    _mark_missing(fixture, cut)
    repository = PostgresLibraryBrowseRepository(fixture.config)

    active = repository.build_track_file_entries_by_paths({kept, cut})
    last_known = repository.build_track_file_entries_by_paths({kept, cut}, missing=True)

    assert set(active) == {kept}, "A file marked missing joined the active selection."
    assert set(last_known) == {cut}, "The missing read returned an active file or lost the missing one."
    assert last_known[cut]["path"] == cut and last_known[cut]["album"] == ALBUM


def test_live_the_save_keeps_a_cut_file_for_the_writer_and_refuses_none(watcher_repair_inventory, monkeypatch):
    from music_app.routes import api_wave_a_asgi_routes as routes
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    fixture = watcher_repair_inventory
    tracks = [fixture.entry(f"Owner/{ALBUM}/{number:02}.flac", album=ALBUM) for number in (1, 2)]
    fixture.seed(*tracks)
    cut = tracks[1]["path"]
    Path(cut).unlink()
    _mark_missing(fixture, cut)
    monkeypatch.setattr(routes, "_marked_missing_sleep", lambda _seconds: None)

    entries = routes._edit_tags_entries_for_marked_missing(
        PostgresLibraryBrowseRepository(fixture.config), {cut}, wait_seconds=0.0, writes_media=True,
    )

    assert set(entries) == {cut}
