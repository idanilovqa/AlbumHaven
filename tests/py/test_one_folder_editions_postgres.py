"""SMALL-11 / COV-005 in real Postgres (owner D1-D3, 2026-12-05; migration 0354).

A publication splits two editions of one folder into year-keyed releases and keeps a mistagged single album as
one; the one-time repair re-publishes an album an earlier publication merged, through the watcher's targeted
reconciliation, and the unresolved album gives way to the year-keyed releases.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)


def _active_keys(fixture, title):
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        rows = connection.execute(
            """select distinct albums.album_key from library.local_albums albums
               join library.local_tracks tracks on tracks.album_id = albums.id
               where albums.title = %(title)s order by albums.album_key""",
            {"title": title},
        ).fetchall()
    return [row["album_key"] for row in rows]


def _editions(fixture, album="Shared Editions"):
    entries = []
    for year in (2003, 2013):
        for number in (1, 2):
            entry = fixture.entry(f"Owner/{album}/{year}-{number:02d}.flac", album=album)
            entry.update(year=year, track_number=number)
            entries.append(entry)
    return entries


def test_live_a_publication_splits_one_folder_editions_and_keeps_a_mistagged_album_whole(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    mistagged = []
    for number, year in ((1, 2001), (2, 2002), (3, 2001)):
        entry = fixture.entry(f"Owner/Mistagged/{number:02d}.flac", album="Mistagged")
        entry.update(year=year, track_number=number)
        mistagged.append(entry)
    fixture.seed(*_editions(fixture), *mistagged)
    assert _active_keys(fixture, "Shared Editions") == ["owner::shared editions::year::2003", "owner::shared editions::year::2013"]
    assert _active_keys(fixture, "Mistagged") == ["owner::mistagged::year::unresolved"]


def test_live_the_repair_separates_an_album_an_earlier_publication_merged(watcher_repair_inventory, monkeypatch):
    from music_app.services import library, one_folder_edition_repair as repair, scan_cache_persistence
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    fixture = watcher_repair_inventory
    entries = _editions(fixture)
    by_path = {entry["path"]: entry for entry in entries}
    # As published before the fix: the editions became one unresolved-year album.
    with monkeypatch.context() as before_fix:
        before_fix.setattr(library, "one_folder_edition_years", lambda _entries: None)
        before_fix.setattr(scan_cache_persistence, "one_folder_edition_years", lambda _entries: None)
        fixture.seed(*entries)
    assert _active_keys(fixture, "Shared Editions") == ["owner::shared editions::year::unresolved"]

    def reconcile(request):
        return TargetedLibraryReconciler(
            fixture.config, repository=fixture.adapter, root_definitions=fixture.roots,
            metadata_reader=lambda path: dict(by_path[str(path)]), wait=lambda _seconds: None,
        ).reconcile(SimpleNamespace(root_id=request.root_id, paths=tuple(Path(path) for path in request.paths),
                                    deleted_paths=(), deleted_subtrees=(), moves=()))

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        library_id = repair.library_id(connection)
        state = repair.start(connection, library_id)
        assert state["total"] == 1
        assert repair.run_batch(connection, library_id, state, reconcile=reconcile) is False
        state = repair.read_state(connection, library_id)
        assert (state["checked"], state["separated"]) == (1, 1)
        assert repair.run_batch(connection, library_id, state, reconcile=reconcile) is True
        assert repair.read_state(connection, library_id)["status"] == "completed"
    assert _active_keys(fixture, "Shared Editions") == ["owner::shared editions::year::2003", "owner::shared editions::year::2013"]
