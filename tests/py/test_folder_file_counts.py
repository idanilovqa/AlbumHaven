"""Stored audio and other file counts per library folder (migration 0361), as the Delete dialog of a duplicate
copy reads them: written by the watcher's passes, a scan's discovery walk and the one-time backfill."""

from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from music_app.services.folder_file_counts import (
    FolderFileCountBackfill,
    FolderFileCountStore,
    at_or_below_sql,
    folder_key_sql,
)

_CONFIG = {"SUPPORTED_EXTENSIONS": {".flac"}, "IMAGE_EXTENSIONS": {".jpg"}}


class _Writes:
    """The store's one write statement per pass, by parameters."""

    def __init__(self):
        self.params: list[dict[str, object]] = []

    def __call__(self, _url):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def execute(self, query, params):
        assert "insert into library.local_folder_file_counts" in query
        self.params.append(params)
        return SimpleNamespace(fetchall=lambda: [], fetchone=lambda: None)

    def last(self):
        params = self.params[-1]
        return (
            {path: counts for path, counts in zip(params["paths"], zip(params["audio"], params["other"]))},
            list(params["scopes"]),
        )


def _request(**values):
    return SimpleNamespace(**{"root_id": "main", "paths": (), "deleted_paths": (), "deleted_subtrees": (),
                              "preserved_subtrees": (), "moves": (), **values})


def _album(tmp_path: Path) -> tuple[Path, Path]:
    root = tmp_path / "Music"
    album = root / "Broadcast" / "Tender Buttons"
    album.mkdir(parents=True)
    for name in ("01.flac", "02.flac", "Tender Buttons.cue"):
        (album / name).write_bytes(b"x")
    return root, album


def _reconciler(root: Path, writes: _Writes):
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler
    from tests.py.test_targeted_library_reconciliation import RecordingRepository

    config = {**_CONFIG, "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"}
    return TargetedLibraryReconciler(
        config, repository=RecordingRepository(),
        root_definitions=[{"id": "main", "path": root, "category": "main_library_roots"}],
        stable_sample_interval=0, folder_file_counts=FolderFileCountStore(config, connect=writes),
    )


def test_a_watcher_pass_records_its_folder_when_a_cover_is_added_or_removed(tmp_path, monkeypatch):
    """Owner 2026-12-08: the count must follow the watcher. A cover-only change (no track changes, so no
    inventory work) still lists its folder once and stores what it holds."""
    from tests.py.bounded_interactions import OperationCounts
    from tests.py.filesystem_operation_counting import count_filesystem_and_media

    root, album = _album(tmp_path)
    writes = _Writes()
    reconciler = _reconciler(root, writes)
    cover = album / "cover.jpg"
    cover.write_bytes(b"cover")

    counts = OperationCounts()
    with count_filesystem_and_media(monkeypatch, counts):
        reconciler.reconcile(_request(paths=(cover,)))
    assert writes.last() == ({str(album): (2, 2)}, [])
    assert counts.filesystem_enumerations == 1

    cover.unlink()
    # Windows reports a deleted file as a possible folder too.
    reconciler.reconcile(_request(deleted_paths=(cover,), deleted_subtrees=(cover,)))
    assert writes.last() == ({str(album): (2, 1)}, [str(cover)])


def test_a_folder_that_appears_is_walked_and_one_that_goes_is_replaced_by_nothing(tmp_path):
    root, album = _album(tmp_path)
    writes = _Writes()
    reconciler = _reconciler(root, writes)
    scans = album / "Scans"
    scans.mkdir()
    (scans / "back.jpg").write_bytes(b"x")
    (scans / "Inlay").mkdir()
    (scans / "Inlay" / "inlay.jpg").write_bytes(b"x")

    reconciler.reconcile(_request(paths=(scans,)))
    counted, scopes = writes.last()
    assert counted == {str(album): (2, 1), str(scans): (0, 1), str(scans / "Inlay"): (0, 1)}
    assert scopes == [str(scans)]

    for path in (scans / "Inlay" / "inlay.jpg", scans / "back.jpg"):
        path.unlink()
    (scans / "Inlay").rmdir()
    scans.rmdir()
    reconciler.reconcile(_request(deleted_subtrees=(scans,)))
    assert writes.last() == ({str(album): (2, 1)}, [str(scans)])


def test_a_moved_folder_leaves_its_source_and_is_walked_at_its_destination(tmp_path):
    root, album = _album(tmp_path)
    writes = _Writes()
    reconciler = _reconciler(root, writes)
    destination = root / "Broadcast" / "Tender Buttons (2003)"
    album.rename(destination)

    reconciler.reconcile(_request(moves=(SimpleNamespace(
        source=album, destination=destination, source_root_id="main", destination_root_id="main", is_directory=True,
    ),)))

    counted, scopes = writes.last()
    assert counted == {str(root / "Broadcast"): (0, 0), str(destination): (2, 1)}
    assert scopes == [str(album), str(destination)]


def test_a_scan_records_every_folder_it_lists_without_listing_any_again(tmp_path, monkeypatch):
    from music_app.services.library_indexing import _discover_music_files_with_stats
    from tests.py.bounded_interactions import OperationCounts
    from tests.py.filesystem_operation_counting import count_filesystem_and_media

    root, album = _album(tmp_path)
    (album / "cover.jpg").write_bytes(b"x")
    (root / "Empty").mkdir()

    def discover(readings):
        counts = OperationCounts()
        with count_filesystem_and_media(monkeypatch, counts):
            _discover_music_files_with_stats(
                {}, roots=[root], supported_extensions={".flac"}, expected_scan_generation=None,
                folder_readings=readings,
            )
        return counts

    readings: dict[str, object] = {}
    assert discover(readings).filesystem_enumerations == discover(None).filesystem_enumerations
    reading = readings[str(root)]
    assert {path: value[:2] for path, value in reading.counts.items()} == {
        str(root): (0, 0), str(root / "Broadcast"): (0, 0), str(album): (2, 2), str(root / "Empty"): (0, 0),
    }
    assert list(reading.replaced) == [str(root)]


def test_the_backfill_walks_each_root_not_yet_walked_and_reports_its_progress(tmp_path):
    from music_app.services import folder_file_counts

    root, album = _album(tmp_path)
    other_root = tmp_path / "Hoard"
    other_root.mkdir()
    writes = _Writes()
    seen_progress = []

    class Store(FolderFileCountStore):
        def backfill_state(self, roots):
            seen_progress.append(folder_file_counts.backfill_progress(config))
            done = {str(other_root)} | {params["completed_root"] for params in writes.params}
            return None if set(roots) <= done else {root: root in done for root in roots}

    config = {**_CONFIG, "ALBUM_HAVEN_APP_DATABASE_URL": f"postgresql://backfill-{uuid4().hex}"}
    backfill = FolderFileCountBackfill(config, store=Store(config, connect=writes),
                                       roots=lambda: [root, other_root])

    assert backfill.run() is True

    assert len(writes.params) == 1
    assert writes.params[0]["completed_root"] == str(root)
    assert sorted(writes.params[0]["all_roots"]) == sorted([str(root), str(other_root)])
    counted, scopes = writes.last()
    assert counted[str(album)] == (2, 1) and scopes == [str(root)]
    # Progress shows while it runs (roots done, folders counted), and is gone once it finished.
    assert seen_progress[0] is None
    assert seen_progress[-1] == {"roots_done": 2, "roots_total": 2, "folders_counted": 3}
    assert folder_file_counts.backfill_progress(config) is None
    assert backfill.run() is True and len(writes.params) == 1


def test_backfill_contract_lists_each_folder_once_and_writes_once_per_root_at_production_library_size(
    tmp_path, monkeypatch,
):
    """The one-time backfill is a whole-library walk by design (owner rule 2026-11-19: only a one-time backfill
    with visible progress may read the whole library). It lists each folder exactly once, stats and opens no
    file, and writes each root's counts in one statement: two library folders per album, plus the root."""
    from tests.py.bounded_interactions import OperationCounts, measure_scale_pair
    from tests.py.filesystem_operation_counting import count_filesystem_and_media

    def run(album_count: int) -> OperationCounts:
        root = tmp_path / f"Music-{album_count}"
        for index in range(album_count):
            album = root / f"Artist {index:05d}" / "Album"
            album.mkdir(parents=True)
            for name in ("01.flac", "cover.jpg"):
                (album / name).write_bytes(b"x")
        counts = OperationCounts()
        writes = _Writes()
        states = iter([{str(root): False}, None])

        class Store(FolderFileCountStore):
            def backfill_state(self, _roots):
                counts.count("sql_statements")
                return next(states)

        original_execute = writes.execute

        def execute(query, params):
            counts.count("sql_statements")
            return original_execute(query, params)

        writes.execute = execute
        config = {**_CONFIG, "ALBUM_HAVEN_APP_DATABASE_URL": f"postgresql://contract-{uuid4().hex}"}
        backfill = FolderFileCountBackfill(config, store=Store(config, connect=writes), roots=lambda: [root])
        with count_filesystem_and_media(monkeypatch, counts):
            assert backfill.run() is True
        counted, scopes = writes.last()
        assert len(counted) == 2 * album_count + 1 and scopes == [str(root)]
        assert counted[str(root / "Artist 00000" / "Album")] == (1, 1)
        assert counts.filesystem_enumerations == 2 * album_count + 1
        return counts

    measure_scale_pair(
        interaction_id="py:services/folder_file_counts.py#FolderFileCountBackfill.run",
        small=20,
        large=1_000,
        run=run,
        budgets={"filesystem_enumerations": 2_001, "stat_calls": 0, "open_calls": 0, "sql_statements": 3},
        growth=("sql_statements", 0),
    )


# Real PostgreSQL: the stored counts after the watcher adds and removes a cover, read as the Delete dialog reads them.

def _isolated_urls():
    from tests.e2e.support import isolatedPostgres

    if not os.environ.get(isolatedPostgres.SETUP_DATABASE_ENV) or not os.environ.get(isolatedPostgres.RUNTIME_DATABASE_ENV):
        pytest.skip("Dedicated isolated Postgres URLs are required.")
    setup_url, runtime_url = isolatedPostgres.resolve_isolated_database_urls()
    isolatedPostgres.prepare_isolated_database(setup_url, runtime_url)
    return isolatedPostgres, setup_url, runtime_url


def test_postgres_counts_follow_the_watcher_and_the_dialog_reads_them(tmp_path):
    isolated, setup_url, runtime_url = _isolated_urls()
    from music_app.services.duplicate_copy_preview import _LISTED_COPY_FILES_SQL
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler
    from tests.py.test_targeted_library_reconciliation import RecordingRepository

    root = tmp_path / f"Music-{uuid4().hex}"
    album = root / "Broadcast" / "Tender Buttons"
    (album / "CD1").mkdir(parents=True)
    for name in ("CD1/01.flac", "CD1/02.flac", "Tender Buttons.cue"):
        (album / name).write_bytes(b"x")
    config = {**_CONFIG, "ALBUM_HAVEN_APP_DATABASE_URL": runtime_url}
    store = FolderFileCountStore(config, connect=isolated._connect)
    reconciler = TargetedLibraryReconciler(
        config, repository=RecordingRepository(),
        root_definitions=[{"id": "main", "path": root, "category": "main_library_roots"}],
        stable_sample_interval=0, folder_file_counts=store,
    )
    totals_sql = f"""
        select coalesce(bool_or(counts.folder_key = folder.key), false) as counted,
               coalesce(sum(counts.audio_file_count), 0)::integer as audio,
               coalesce(sum(counts.other_file_count), 0)::integer as other
        from (select {folder_key_sql("%(folder)s::text")} as key) folder
        left join library.local_folder_file_counts counts on {at_or_below_sql("counts.folder_key", "folder.key")}
    """

    def totals():
        with isolated._connect(setup_url) as connection:
            row = connection.execute(totals_sql, {"folder": str(album)}).fetchone()
        return row["counted"], row["audio"], row["other"]

    try:
        assert totals() == (False, 0, 0)
        reconciler.reconcile(_request(paths=(root / "Broadcast",)))  # the album folder appeared
        assert totals() == (True, 2, 1)
        (album / "cover.jpg").write_bytes(b"cover")
        reconciler.reconcile(_request(paths=(album / "cover.jpg",)))
        assert totals() == (True, 2, 2)
        (album / "cover.jpg").unlink()
        reconciler.reconcile(_request(deleted_paths=(album / "cover.jpg",), deleted_subtrees=(album / "cover.jpg",)))
        assert totals() == (True, 2, 1)
        # An older reading never replaces a newer one.
        stale = FolderFileCountStore(config, connect=isolated._connect)
        from music_app.services.folder_file_counts import FolderReading

        stale.write(FolderReading(counts={str(album): (0, 9, datetime(2000, 1, 1, tzinfo=timezone.utc))}))
        assert totals() == (True, 2, 1)
        # The dialog's keyed statement runs (no stored listing names this key).
        with isolated._connect(setup_url) as connection:
            library_id = connection.execute(
                "select library_id from library.local_folder_file_counts limit 1").fetchone()["library_id"]
            assert connection.execute(_LISTED_COPY_FILES_SQL, {
                "library_id": library_id, "album_keys": [f"absent::{uuid4().hex}"],
            }).fetchall() == []
        # A deleted album folder leaves no counts behind.
        reconciler.reconcile(_request(deleted_subtrees=(album,)))
        assert totals() == (False, 0, 0)
    finally:
        with isolated._connect(setup_url) as connection:
            connection.execute(
                f"delete from library.local_folder_file_counts where {at_or_below_sql('folder_key', folder_key_sql('%(root)s::text'))}"
                f" or folder_key = {folder_key_sql('%(parent)s::text')}",
                {"root": str(root), "parent": str(root.parent)},
            )
