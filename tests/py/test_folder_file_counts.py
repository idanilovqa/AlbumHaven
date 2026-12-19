"""Stored audio and other file counts per library folder (migration 0362), as the Delete dialog of a duplicate
copy reads them: written from the watcher's own events, a scan's discovery walk and the one-time backfill."""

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

    def changes(self):
        params = self.params[-1]
        return {
            (folder, Path(path).name): (audio, other)
            for path, folder, audio, other in zip(
                params["change_paths"], params["change_folders"], params["change_audio"], params["change_other"])
        }


def _request(**values):
    return SimpleNamespace(**{"root_id": "main", "paths": (), "deleted_paths": (), "deleted_subtrees": (),
                              "preserved_subtrees": (), "moves": (), "file_count_changes": (), **values})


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


def test_a_watcher_pass_changes_its_folder_count_when_a_cover_is_added_or_removed(tmp_path, monkeypatch):
    """Owner 2026-12-08: the count must follow the watcher, from its own events: a cover-only change (no track
    changes, so no inventory work) adds or removes one other file of its folder, and lists no folder."""
    from tests.py.bounded_interactions import OperationCounts
    from tests.py.filesystem_operation_counting import count_filesystem_and_media

    root, album = _album(tmp_path)
    writes = _Writes()
    reconciler = _reconciler(root, writes)
    cover = album / "cover.jpg"
    cover.write_bytes(b"cover")

    counts = OperationCounts()
    with count_filesystem_and_media(monkeypatch, counts):
        reconciler.reconcile(_request(paths=(cover,), file_count_changes=((cover, 1),)))
    assert writes.last() == ({}, [])
    assert writes.changes() == {(str(album), "cover.jpg"): (0, 1)}
    assert counts.filesystem_enumerations == 0

    cover.unlink()
    # Windows reports a deleted file as a possible folder too.
    counts = OperationCounts()
    with count_filesystem_and_media(monkeypatch, counts):
        reconciler.reconcile(_request(deleted_paths=(cover,), deleted_subtrees=(cover,),
                                      file_count_changes=((cover, -1),)))
    assert writes.last() == ({}, [str(cover)])
    assert writes.changes() == {(str(album), "cover.jpg"): (0, -1)}
    assert counts.filesystem_enumerations == 0


def test_a_moved_file_leaves_one_folder_and_joins_another_without_any_listing(tmp_path, monkeypatch):
    """The counts add no listing to the pass: it lists exactly what the same pass without them lists."""
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler
    from tests.py.bounded_interactions import OperationCounts
    from tests.py.filesystem_operation_counting import count_filesystem_and_media
    from tests.py.test_targeted_library_reconciliation import RecordingRepository

    def move(base: Path, writes: _Writes | None) -> tuple[Path, Path, int]:
        root, album = _album(base)
        other = root / "Broadcast" / "Haha Sound"
        other.mkdir()
        (album / "01.flac").rename(other / "01.flac")
        reconciler = _reconciler(root, writes) if writes is not None else TargetedLibraryReconciler(
            _CONFIG, repository=RecordingRepository(),
            root_definitions=[{"id": "main", "path": root, "category": "main_library_roots"}],
            stable_sample_interval=0,
        )
        counts = OperationCounts()
        with count_filesystem_and_media(monkeypatch, counts):
            reconciler.reconcile(_request(
                moves=(SimpleNamespace(source=album / "01.flac", destination=other / "01.flac",
                                       source_root_id="main", destination_root_id="main", is_directory=False),),
                file_count_changes=((album / "01.flac", -1), (other / "01.flac", 1)),
            ))
        return album, other, counts.filesystem_enumerations

    writes = _Writes()
    album, other, listed = move(tmp_path / "counted", writes)
    assert writes.last() == ({}, [])
    assert writes.changes() == {(str(album), "01.flac"): (-1, 0), (str(other), "01.flac"): (1, 0)}
    assert listed == move(tmp_path / "uncounted", None)[2]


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
    # Only the walk the pass makes of the new folder anyway; its parent is not listed.
    assert counted == {str(scans): (0, 1), str(scans / "Inlay"): (0, 1)}
    assert scopes == [str(scans)]

    for path in (scans / "Inlay" / "inlay.jpg", scans / "back.jpg"):
        path.unlink()
    (scans / "Inlay").rmdir()
    scans.rmdir()
    reconciler.reconcile(_request(deleted_subtrees=(scans,)))
    assert writes.last() == ({}, [str(scans)])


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
    assert counted == {str(destination): (2, 1)}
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


def _backfill_contract_run(tmp_path, monkeypatch, album_count: int, *, via_job: bool):
    """One backfill of ``album_count`` albums (two library folders each, plus the root), counted; through the
    worker's job when ``via_job``."""
    from music_app.services import folder_file_counts
    from tests.py.bounded_interactions import OperationCounts
    from tests.py.filesystem_operation_counting import count_filesystem_and_media

    root = tmp_path / f"Music-{album_count}-{'job' if via_job else 'thread'}"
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
    store = Store(config, connect=writes)
    with count_filesystem_and_media(monkeypatch, counts):
        if via_job:
            with monkeypatch.context() as patched:
                patched.setattr(folder_file_counts, "FolderFileCountStore", lambda _config: store)
                patched.setattr(FolderFileCountBackfill, "_configured_roots", lambda self: [root])
                context = _JobContext(config)
                folder_file_counts.run_backfill_job(context)
            assert context.reports[-1]["roots_done"] == 1
        else:
            assert FolderFileCountBackfill(config, store=store, roots=lambda: [root]).run() is True
    counted, scopes = writes.last()
    assert len(counted) == 2 * album_count + 1 and scopes == [str(root)]
    assert counted[str(root / "Artist 00000" / "Album")] == (1, 1)
    assert counts.filesystem_enumerations == 2 * album_count + 1
    return counts


def test_backfill_contract_lists_each_folder_once_and_writes_once_per_root_at_production_library_size(
    tmp_path, monkeypatch,
):
    """The one-time backfill is a whole-library walk by design (owner rule 2026-11-19: only a one-time backfill
    with visible progress may read the whole library). It lists each folder exactly once, stats and opens no
    file, and writes each root's counts in one statement: two library folders per album, plus the root."""
    from tests.py.bounded_interactions import measure_scale_pair

    measure_scale_pair(
        interaction_id="py:services/folder_file_counts.py#FolderFileCountBackfill.run",
        small=20,
        large=1_000,
        run=lambda album_count: _backfill_contract_run(tmp_path, monkeypatch, album_count, via_job=False),
        budgets={"filesystem_enumerations": 2_001, "stat_calls": 0, "open_calls": 0, "sql_statements": 3},
        growth=("sql_statements", 0),
    )


def test_backfill_job_contract_walks_as_the_thread_does_at_production_library_size(tmp_path, monkeypatch):
    """Worker mode: the scan lane's job is the same one-time walk, with the same budgets, its progress on the job
    row instead of this process's memory."""
    from tests.py.bounded_interactions import measure_scale_pair

    measure_scale_pair(
        interaction_id="py:services/folder_file_counts.py#run_backfill_job",
        small=20,
        large=1_000,
        run=lambda album_count: _backfill_contract_run(tmp_path, monkeypatch, album_count, via_job=True),
        budgets={"filesystem_enumerations": 2_001, "stat_calls": 0, "open_calls": 0, "sql_statements": 3},
        growth=("sql_statements", 0),
    )

# Worker mode (background-work design, slice 2): the walk is a job of the worker's scan lane.

class _JobContext:
    def __init__(self, config, *, stop_after_reports=None):
        import logging

        self.config = config
        self.logger = logging.getLogger("folder-count-job-test")
        self.reports: list[dict[str, object]] = []
        self._stop_after_reports = stop_after_reports

    def progress(self, **fields):
        self.reports.append(dict(fields))

    def stop_requested(self):
        return self._stop_after_reports is not None and len(self.reports) >= self._stop_after_reports


def test_in_worker_mode_web_queues_the_backfill_for_the_worker_and_walks_nothing(tmp_path, monkeypatch):
    from music_app import worker

    queued = []
    monkeypatch.setattr(worker, "enqueue", lambda config, kind, **options: queued.append((kind, options)) or 1)
    config = {**_CONFIG, "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused", "ALBUM_HAVEN_BACKGROUND_MODE": "worker",
              "ALBUM_HAVEN_FOLDER_FILE_COUNT_BACKFILL_ENABLED": "1"}
    walked = []
    backfill = FolderFileCountBackfill(config, store=FolderFileCountStore(config, connect=_Writes()),
                                       roots=lambda: walked.append(True) or [])

    backfill.start()

    assert queued == [("library.folder-file-counts", {"dedupe_key": "local"})]
    assert walked == [] and backfill._thread is None


def test_the_backfill_job_reports_its_progress_on_the_job_row_and_completes_the_walk(tmp_path, monkeypatch):
    from music_app.services import folder_file_counts

    root, album = _album(tmp_path)
    writes = _Writes()

    class Store(FolderFileCountStore):
        def backfill_state(self, roots):
            done = {params["completed_root"] for params in writes.params}
            return None if set(roots) <= done else {root: root in done for root in roots}

    config = {**_CONFIG, "ALBUM_HAVEN_APP_DATABASE_URL": f"postgresql://job-{uuid4().hex}"}
    monkeypatch.setattr(folder_file_counts, "FolderFileCountStore", lambda config: Store(config, connect=writes))
    monkeypatch.setattr(FolderFileCountBackfill, "_configured_roots", lambda self: [root])
    context = _JobContext(config)

    folder_file_counts.run_backfill_job(context)

    assert [params["completed_root"] for params in writes.params] == [str(root)]
    assert context.reports[0] == {"roots_done": 0, "roots_total": 1, "folders_counted": 0}
    assert context.reports[-1] == {"roots_done": 1, "roots_total": 1, "folders_counted": 3}


def test_a_stopped_backfill_job_writes_nothing_and_resumes_later(tmp_path, monkeypatch):
    from music_app.services import folder_file_counts
    from music_app.worker.runner import JobStopped

    root, _album_folder = _album(tmp_path)
    writes = _Writes()

    class Store(FolderFileCountStore):
        def backfill_state(self, roots):
            return {root: False for root in roots}

    config = {**_CONFIG, "ALBUM_HAVEN_APP_DATABASE_URL": f"postgresql://job-{uuid4().hex}"}
    monkeypatch.setattr(folder_file_counts, "FolderFileCountStore", lambda config: Store(config, connect=writes))
    monkeypatch.setattr(FolderFileCountBackfill, "_configured_roots", lambda self: [root])

    with pytest.raises(JobStopped):
        folder_file_counts.run_backfill_job(_JobContext(config, stop_after_reports=1))

    assert writes.params == []


def test_in_worker_mode_web_reads_the_backfill_progress_from_the_live_job(monkeypatch):
    from music_app import worker
    from music_app.services import folder_file_counts

    asked = []

    class Jobs:
        def __init__(self, live):
            self._live = live

        def live_job(self, kind):
            asked.append(kind)
            return self._live

    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused", "ALBUM_HAVEN_BACKGROUND_MODE": "worker"}
    live = {"id": 7, "state": "running", "progress": {"roots_done": 1, "roots_total": 3, "folders_counted": 40}}
    monkeypatch.setattr(worker, "job_store", lambda config: Jobs(live))
    assert folder_file_counts.backfill_progress(config) == {"roots_done": 1, "roots_total": 3, "folders_counted": 40}
    monkeypatch.setattr(worker, "job_store", lambda config: Jobs({"id": 7, "state": "queued", "progress": {}}))
    assert folder_file_counts.backfill_progress(config) is None
    monkeypatch.setattr(worker, "job_store", lambda config: Jobs(None))
    assert folder_file_counts.backfill_progress(config) is None
    assert asked == ["library.folder-file-counts"] * 3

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

    def folder_counts(folder: Path):
        with isolated._connect(setup_url) as connection:
            row = connection.execute(
                f"select audio_file_count, other_file_count from library.local_folder_file_counts"
                f" where folder_key = {folder_key_sql('%(folder)s::text')}", {"folder": str(folder)}).fetchone()
        return None if row is None else (row["audio_file_count"], row["other_file_count"])

    try:
        assert totals() == (False, 0, 0)
        reconciler.reconcile(_request(paths=(root / "Broadcast",)))  # the album folder appeared
        assert totals() == (True, 2, 1)
        cover = album / "cover.jpg"
        cover.write_bytes(b"cover")
        reconciler.reconcile(_request(paths=(cover,), file_count_changes=((cover, 1),)))
        assert totals() == (True, 2, 2)
        cover.unlink()
        reconciler.reconcile(_request(deleted_paths=(cover,), deleted_subtrees=(cover,),
                                      file_count_changes=((cover, -1),)))
        assert totals() == (True, 2, 1)
        # A file moved from the disc folder up into the album folder: -1 there, +1 here.
        (album / "CD1" / "02.flac").rename(album / "02.flac")
        reconciler.reconcile(_request(
            moves=(SimpleNamespace(source=album / "CD1" / "02.flac", destination=album / "02.flac",
                                   source_root_id="main", destination_root_id="main", is_directory=False),),
            file_count_changes=((album / "CD1" / "02.flac", -1), (album / "02.flac", 1)),
        ))
        assert totals() == (True, 2, 1)
        assert folder_counts(album) == (1, 1) and folder_counts(album / "CD1") == (1, 0)
        # Windows reports a deleted folder as a deleted file: its rows go, its parent's count stays.
        (album / "CD1" / "01.flac").unlink()
        (album / "CD1").rmdir()
        reconciler.reconcile(_request(deleted_paths=(album / "CD1",), deleted_subtrees=(album / "CD1",),
                                      file_count_changes=((album / "CD1", -1),)))
        assert totals() == (True, 1, 1)
        assert folder_counts(album / "CD1") is None
        # A folder first seen through a file event is counted only under a root the backfill counted.
        loose = root / "Loose"
        loose.mkdir()
        (loose / "a.flac").write_bytes(b"x")
        reconciler.reconcile(_request(paths=(loose / "a.flac",), file_count_changes=((loose / "a.flac", 1),)))
        assert folder_counts(loose) is None
        # An older reading never replaces a newer one.
        stale = FolderFileCountStore(config, connect=isolated._connect)
        from music_app.services.folder_file_counts import FolderReading

        stale.write(FolderReading(counts={str(album): (0, 9, datetime(2000, 1, 1, tzinfo=timezone.utc))}))
        assert totals() == (True, 1, 1)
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
        # Once the backfill counted the root, a folder first seen through a file event gets its row.
        with isolated._connect(setup_url) as connection:
            connection.execute(
                "insert into library.local_folder_file_count_backfills (library_id, completed_root_keys)"
                f" values (%(library_id)s, array[{folder_key_sql('%(root)s::text')}])"
                " on conflict (library_id) do update set completed_root_keys ="
                " library.local_folder_file_count_backfills.completed_root_keys || excluded.completed_root_keys",
                {"library_id": library_id, "root": str(root)})
        (loose / "b.jpg").write_bytes(b"x")
        reconciler.reconcile(_request(paths=(loose / "b.jpg",), file_count_changes=((loose / "b.jpg", 1),)))
        assert folder_counts(loose) == (0, 1)
    finally:
        with isolated._connect(setup_url) as connection:
            connection.execute(
                f"delete from library.local_folder_file_counts where {at_or_below_sql('folder_key', folder_key_sql('%(root)s::text'))}"
                f" or folder_key = {folder_key_sql('%(parent)s::text')}",
                {"root": str(root), "parent": str(root.parent)},
            )
            connection.execute(
                "update library.local_folder_file_count_backfills set completed_root_keys ="
                f" array_remove(completed_root_keys, {folder_key_sql('%(root)s::text')})", {"root": str(root)})
