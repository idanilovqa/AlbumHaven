"""The watcher host's own entrypoints do work per event or per root, never per library album (BI-07).

`LibraryWatchHost.reconcile_paths` is what each watcher request and Album Details "Re-scan" run: the cover
inventory is told the event's paths (deciding whether the request moves tracks lists the event folder once),
and the targeted reconciler reads only the event album.
`recover_library_watch_after_manual_scan` hands the configured roots back to the reconciler and the watcher
after a manual scan, without walking them. Both are measured with the real reconciler and watcher at 20 and
1,000 albums on disk.
"""
from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace

from tests.py.bounded_interactions import OperationCounts, measure_scale_pair
from tests.py.filesystem_operation_counting import count_filesystem_and_media
from tests.py.test_targeted_library_reconciliation import RecordingRepository, _FolderCountWrites, _request

RECONCILE_PATHS = "py:services/library_watch_host.py#LibraryWatchHost.reconcile_paths"
MANUAL_SCAN_RECOVERY = "py:services/library_watch_host.py#recover_library_watch_after_manual_scan"


def _library(root: Path, album_count: int) -> Path:
    for index in range(album_count):
        sibling = root / f"Artist {index:04d}" / "Album"
        sibling.mkdir(parents=True)
        (sibling / "01.flac").write_bytes(b"sibling")
    album = root / "Broadcast" / "Tender Buttons"
    album.mkdir(parents=True)
    (album / "01.flac").write_bytes(b"one")
    (album / "02.flac").write_bytes(b"two")
    return album


def _healthy_watch():
    return SimpleNamespace(
        root_allows_destructive_reconciliation=lambda _root_id: True,
        record_problem=lambda _problem: None,
    )


def test_a_watcher_request_reads_only_its_album_however_large_the_library(tmp_path, monkeypatch):
    from music_app.services import metadata
    from music_app.services.folder_file_counts import FolderFileCountStore
    from music_app.services.library_watch_host import LibraryWatchHost
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    def run(album_count: int) -> OperationCounts:
        root = tmp_path / f"Music-{album_count}"
        album = _library(root, album_count)
        requested = album / "01.flac"
        config = {"SUPPORTED_EXTENSIONS": {".flac"}, "IMAGE_EXTENSIONS": {".jpg"},
                  "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"}
        invalidated: list[tuple[list[object], dict[str, object]]] = []
        host = LibraryWatchHost(
            SimpleNamespace(config=config, logger=logging.getLogger("test"), library_state={},
                            library_watch_health_service=_healthy_watch()),
            after_commit=None,
            invalidate_cover_paths=lambda paths, **context: invalidated.append((list(paths), context)),
        )
        repository = RecordingRepository()
        counts = OperationCounts()
        with count_filesystem_and_media(monkeypatch, counts, media_modules=(metadata,)):
            host.targeted_reconciler = TargetedLibraryReconciler(
                config,
                repository=repository,
                root_definitions=[{"id": "main", "path": root, "category": "main_library_roots"}],
                stable_sample_interval=0,
                folder_file_counts=FolderFileCountStore(config, connect=_FolderCountWrites(counts)),
            )
            host.reconcile_paths(_request(paths=(requested,), file_count_changes=((requested, 1),)))
        assert set(repository.calls[0]["active_file_entries"]) == {str(requested), str(album / "02.flac")}
        # The cover inventory hears of the event's own path only.
        assert [paths for paths, _context in invalidated] == [[requested]]
        return counts

    small, production = measure_scale_pair(
        interaction_id=RECONCILE_PATHS,
        small=20,
        large=1_000,
        run=run,
        budgets={"filesystem_enumerations": 2, "stat_calls": 36, "open_calls": 5, "media_parses": 2,
                 "sql_statements": 1},
        growth=("stat_calls", 0),
    )
    assert small == production


def test_recovery_after_a_manual_scan_hands_the_roots_back_without_walking_them(tmp_path, monkeypatch):
    from music_app.services.library_watch import LibraryWatchService, WatchdogLibraryEventSource
    from music_app.services.library_watch_host import recover_library_watch_after_manual_scan
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    def run(album_count: int) -> OperationCounts:
        root = tmp_path / f"Music-{album_count}"
        _library(root, album_count)
        roots = [{"id": "main", "path": str(root), "category": "main_library_roots"}]
        counts = OperationCounts()
        cleared: list[dict[str, object]] = []

        def clear_after_scan(**scan):
            counts.count("sql_statements")
            cleared.append(scan)
            return 1

        health = SimpleNamespace(clear_after_scan=clear_after_scan, record_problem=lambda _problem: None)
        source = WatchdogLibraryEventSource([])
        watcher = LibraryWatchService(source, lambda _event: None)
        with count_filesystem_and_media(monkeypatch, counts):
            reconciler = TargetedLibraryReconciler(
                {"SUPPORTED_EXTENSIONS": {".flac"}}, repository=RecordingRepository(), root_definitions=roots,
            )
            assert recover_library_watch_after_manual_scan(
                health_service=health, targeted_reconciler=reconciler, watch_service=watcher,
                root_definitions=roots, scan_mode="manual_full_rescan", scan_started_at=None,
                observed_root_ids={"main"},
            ) == 1
        assert source._roots == tuple(roots)
        assert cleared == [{"scan_mode": "manual_full_rescan", "scan_started_at": None, "observed_root_ids": {"main"}}]
        return counts

    small, production = measure_scale_pair(
        interaction_id=MANUAL_SCAN_RECOVERY,
        small=20,
        large=1_000,
        run=run,
        budgets={"filesystem_enumerations": 0, "stat_calls": 0, "open_calls": 0, "sql_statements": 1},
        growth=("stat_calls", 0),
    )
    assert small == production
