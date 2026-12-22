"""Save and index after a root change does work per changed root, never per library album (BI-07, BI-08).

Owner, 2026-12-01: "Yes, only changed folders". The root-change worker (LibraryWatchHost._run_root_changes, in the
watcher host) and its orchestrator (root_change_reconciliation.reconcile_root_changes) reconcile an added root
folder by folder through the watcher's targeted publication. The contract adds the same one-album root to a
library of two sizes and counts every SQL statement and reconcile pass: both stay flat.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from tests.py.bounded_interactions import CountingConnection, OperationCounts, _checked_in_entries, measure_scale_pair
from tests.py.test_isolated_postgres_live import (  # noqa: F401 (live fixture)
    _loose_library,
    isolatedPostgres,
    watcher_repair_inventory,
)

WORKER = "py:services/library_watch_host.py#LibraryWatchHost._run_root_changes"
ORCHESTRATOR = "py:services/root_change_reconciliation.py#reconcile_root_changes"


def _add_root_album(fixture, label):
    """A new Hoard root holding one album, saved as Settings saves it."""
    from music_app.services.library_roots_postgres import PostgresLibraryRootSettingsStore

    root = {"id": f"added-{label}", "path": str(Path(fixture.roots[1]["path"]).parent / f"Added {label}"),
            "category": "hoarding_library_roots"}
    fixture.roots.append(root)
    PostgresLibraryRootSettingsStore(fixture.config).save_settings({
        "main_library_roots": [fixture.roots[0]],
        "hoarding_library_roots": [r for r in fixture.roots if r["category"] == "hoarding_library_roots"],
        "new_arrivals_roots": []})
    path = Path(root["path"]) / f"Album {label}" / "01.flac"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"media fixture")
    entry = {"path": str(path), "mtime": path.stat().st_mtime, "size": path.stat().st_size, "album": f"Album {label}",
             "album_artist": f"Added {label}", "artist": f"Added {label}", "title": "01", "track_number": 1,
             "disc_number": 1, "duration_seconds": 60, "year": 2026, "edition": "", "album_rating": 0,
             "library_root_id": root["id"], "library_root_category": "hoard", "exception_type": None}
    return entry, root


def _run_root_change(fixture, entries, root, counts):
    root_path = Path(root["path"])
    from music_app.services.root_change_reconciliation import reconcile_root_changes
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter
    from music_app.services.scoped_relation_projection import ensure_pending_relation_projection_ready
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    def connect(url):
        return CountingConnection(isolatedPostgres._connect(url), counts)

    adapter = PostgresScanCacheAdapter(fixture.config, connect=connect)
    reconciler = TargetedLibraryReconciler(
        fixture.config, repository=adapter, root_definitions=fixture.roots,
        metadata_reader=lambda path: dict(entries[str(path)]), wait=lambda _seconds: None,
    )
    passes = []

    def reconcile_target(root_id, target, *, whole_root=False):
        passes.append(whole_root)
        result = reconciler.reconcile(
            SimpleNamespace(root_id=root_id, paths=(Path(target),),
                            deleted_paths=(), deleted_subtrees=(Path(target),) if whole_root else (), moves=()),
            publication_guard=None, reuse_unchanged_entries=True, require_stable_writes=False,
        )
        assert result.health == "healthy", result

    reconcile_root_changes(
        [{"id": root["id"], "path": str(root_path)}], [],
        reconcile_target=reconcile_target, reconcile_unreachable_root=lambda _root_id: None,
        folder_is_readable=lambda path: Path(path).is_dir(), stop_requested=lambda: False,
        # As the worker does: the save's journal is replayed by key first, counted with the passes, so no pass
        # defers to a background drain whose timing would decide the next pass's work.
        replay_journal=lambda: ensure_pending_relation_projection_ready(fixture.config, connect=connect, keyed_only=True),
        drain_journal=lambda: None,
    )
    return passes


# Library size -> what one root change costs there. The worker and its orchestrator run the same passes, so both
# contracts check one measurement a size, taken by the first test that needs it: only counts outlive that test.
_MEASURED: dict[int, OperationCounts] = {}


def _measure_root_change(fixture, albums) -> OperationCounts:
    label = str(albums)
    _loose_library(fixture, albums, loose=0)
    entry, root = _add_root_album(fixture, label)
    counts = OperationCounts()
    passes = _run_root_change(fixture, {entry["path"]: entry}, root, counts)
    # One folder pass for the root's one folder, then one whole-root pass: none for the library.
    assert passes == [False, True]
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        published = connection.execute(
            "select count(*) as albums from library.local_albums where title=%s", (f"Album {label}",)).fetchone()
        journaled = connection.execute("select count(*) as albums from library.local_relation_dirty_albums").fetchone()
    assert published["albums"] == 1, "the added root's album was published"
    # Every pass published its own relations: none deferred to a background drain, whose timing would
    # otherwise decide how much work the next pass does.
    assert journaled["albums"] == 0, "a pass deferred its relation publication to the journal"
    measured = OperationCounts()
    measured.sql_statements = counts.sql_statements
    print(f"{albums} library albums: {counts.sql_statements} statements, {len(passes)} passes")
    return measured


def _measure(fixture, interaction_id):
    def run(albums):
        if albums not in _MEASURED:
            _MEASURED[albums] = _measure_root_change(fixture, albums)
        return _MEASURED[albums]

    entry = _checked_in_entries()[interaction_id]
    measure_scale_pair(
        interaction_id=interaction_id,
        small=entry["cardinalities"]["small"],
        large=entry["cardinalities"]["production"],
        run=run,
        budgets=entry["budgets"],
        growth=(entry["growth"]["metric"], entry["growth"]["largeMinusSmallMax"]),
    )


def test_the_root_change_worker_publishes_an_added_root_with_flat_statements(watcher_repair_inventory):
    _measure(watcher_repair_inventory, WORKER)


def test_the_root_change_orchestrator_reconciles_only_the_added_roots_folders(watcher_repair_inventory):
    _measure(watcher_repair_inventory, ORCHESTRATOR)
