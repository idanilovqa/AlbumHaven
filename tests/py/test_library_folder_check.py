"""The background folder check that replaces the watcher catch-up's forced full scan (owner, 2026-12-09).

The real check runs over real folders. Only its Postgres row and the stored track files are an
in-memory stand-in (``StoredLibrary``) that answers the repository's calls and counts them as the
statements they are (one statement per call, as ``LibraryFolderCheckRepository`` runs them).
"""

from __future__ import annotations

import logging
import os
import shutil
import time
from dataclasses import replace
from pathlib import Path

import pytest

from music_app.services.library_folder_check import (
    MISSING,
    WALK,
    FolderCheckState,
    LibraryFolderCheck,
)
from tests.py.bounded_interactions import OperationCounts, measure_scale_pair
from tests.py.filesystem_operation_counting import count_filesystem_and_media

LOGGER = logging.getLogger("test-folder-check")
_WORKER_ID = "py:services/library_folder_check.py#LibraryFolderCheck._run"


def _folder_key(path: str) -> str:
    """physical_album_folder_sql for a Windows path: lower-cased, slashes, parent folder."""
    return os.path.dirname(os.path.normpath(path)).replace("\\", "/").lower()


class StoredLibrary:
    """The folder check row and the stored track files of each root."""

    def __init__(self):
        self.state = FolderCheckState()
        self.files: dict[str, dict[str, tuple[int, float]]] = {}
        self.statements = 0
        self.rows_returned = 0
        self.folders_looked_up: list[str] = []

    def seed(self, root_id: str, root: Path) -> None:
        stored = self.files.setdefault(root_id, {})
        for folder, _dirs, names in os.walk(root):
            for name in names:
                if name.endswith(".mp3"):
                    path = os.path.join(folder, name)
                    stat = os.stat(path)
                    stored[path] = (stat.st_size, stat.st_mtime)

    def _statement(self, rows: int = 0) -> None:
        self.statements += 1
        self.rows_returned += rows

    def load(self) -> FolderCheckState:
        self._statement(1)
        return self.state

    def request(self, root_ids) -> None:
        self._statement()
        self.state = replace(self.state, requested_root_ids=self.state.requested_root_ids | frozenset(root_ids))

    def begin(self, state: FolderCheckState) -> None:
        self._statement()
        self.state = replace(state, requested_root_ids=self.state.requested_root_ids - set(state.running_root_ids))

    def save_progress(self, state: FolderCheckState) -> None:
        self._statement()
        self.state = replace(state, requested_root_ids=self.state.requested_root_ids)

    def finish(self) -> None:
        self._statement()
        self.state = FolderCheckState(requested_root_ids=self.state.requested_root_ids)

    def count_stored_folders(self, root_ids) -> int:
        self._statement(1)
        return len({_folder_key(path) for root_id in root_ids for path in self.files.get(root_id, {})})

    def stored_files(self, root_id, folders):
        wanted = {_folder_key(os.path.join(folder, "x")): folder for folder in folders}
        self.folders_looked_up.extend(folders)
        stored: dict[str, dict[str, tuple[int, float]]] = {}
        for path, signature in self.files.get(root_id, {}).items():
            folder = wanted.get(_folder_key(path))
            if folder is not None:
                stored.setdefault(folder, {})[path] = signature
        self._statement(sum(len(rows) for rows in stored.values()))
        return stored

    def stored_folders_after(self, root_id, after, limit):
        folders = sorted({(_folder_key(path), os.path.dirname(path)) for path in self.files.get(root_id, {})})
        page = [item for item in folders if after is None or item[0] > after][:limit]
        self._statement(len(page))
        return page


class Library:
    def __init__(self, base: Path, albums: int, *, artists: int | None = None):
        self.root = base / "Music"
        artists = artists or max(1, albums // 10)
        self.albums: list[Path] = []
        for index in range(albums):
            album = self.root / f"Artist {index % artists:05d}" / f"Album {index:05d}"
            album.mkdir(parents=True)
            (album / "01 - Song.mp3").write_bytes(b"audio")
            self.albums.append(album)
        self.stored = StoredLibrary()
        self.stored.seed("main", self.root)
        self.reconciled: list[dict[str, frozenset[Path]]] = []
        self.progress: dict[str, object] = {}

    def check(self, *, batch_size: int = 2) -> LibraryFolderCheck:
        def reconcile(root_id, *, paths, deleted_paths, deleted_subtrees):
            assert root_id == "main"
            self.reconciled.append(
                {"paths": paths, "deleted_paths": deleted_paths, "deleted_subtrees": deleted_subtrees}
            )

        return LibraryFolderCheck(
            repository=self.stored,
            roots_provider=lambda: [{"id": "main", "path": str(self.root)}],
            reconcile=reconcile,
            supported_extensions={".mp3"},
            progress=self.progress,
            logger=LOGGER,
            batch_size=batch_size,
        )


def _run_to_end(check: LibraryFolderCheck, limit: int = 10_000) -> int:
    batches = 0
    while check.run_batch():
        batches += 1
        assert batches < limit
    return batches


def _touch(path: Path) -> None:
    path.write_bytes(b"retagged audio")
    later = time.time() + 120
    os.utime(path, (later, later))


def test_the_check_rereads_only_the_folders_that_changed(tmp_path):
    library = Library(tmp_path, albums=8)
    changed, emptied, removed = library.albums[1], library.albums[4], library.albums[6]
    _touch(changed / "01 - Song.mp3")
    (emptied / "02 - Added.mp3").write_bytes(b"new")
    (emptied / "01 - Song.mp3").unlink()
    shutil.rmtree(removed)
    added = library.root / "New Artist" / "New Album"
    added.mkdir(parents=True)
    (added / "01 - New.mp3").write_bytes(b"audio")
    (library.albums[0] / "cover.jpg").write_bytes(b"not media")
    library.stored.request(["main"])

    _run_to_end(library.check())

    assert library.reconciled == [
        # Walk batches of two folders each: only batches with a difference reconcile.
        {"paths": frozenset({changed / "01 - Song.mp3"}), "deleted_paths": frozenset(), "deleted_subtrees": frozenset()},
        {"paths": frozenset({emptied / "02 - Added.mp3"}), "deleted_paths": frozenset({emptied / "01 - Song.mp3"}),
         "deleted_subtrees": frozenset()},
        {"paths": frozenset({added / "01 - New.mp3"}), "deleted_paths": frozenset(), "deleted_subtrees": frozenset()},
        # Missing phase: the folder gone from disk.
        {"paths": frozenset(), "deleted_paths": frozenset(), "deleted_subtrees": frozenset({removed})},
    ]
    assert library.stored.state == FolderCheckState(requested_root_ids=frozenset())
    assert library.progress["folder_check_in_progress"] is False


def test_an_unchanged_library_reconciles_nothing(tmp_path):
    library = Library(tmp_path, albums=6)
    library.stored.request(["main"])

    _run_to_end(library.check())

    assert library.reconciled == []


def test_a_restart_resumes_from_the_checkpoint(tmp_path):
    library = Library(tmp_path, albums=9)
    library.stored.request(["main"])
    first = library.check(batch_size=3)

    assert first.run_batch() and first.run_batch()
    checkpoint = library.stored.state
    assert (checkpoint.phase, checkpoint.processed) == (WALK, 6)
    assert library.progress == {
        "folder_check_in_progress": True, "folder_check_phase": WALK,
        "folder_check_processed": 6, "folder_check_total": 18,
    }
    looked_up_before = list(library.stored.folders_looked_up)
    _touch(library.albums[0] / "01 - Song.mp3")  # behind the checkpoint: the next check finds it
    _touch(library.albums[8] / "01 - Song.mp3")

    # A new process: a new check over the same stored row.
    _run_to_end(library.check(batch_size=3))

    looked_up_after = library.stored.folders_looked_up[len(looked_up_before):]
    assert looked_up_after == [str(album) for album in library.albums[6:]]
    assert set(looked_up_before) == {str(album) for album in library.albums[:6]}
    assert library.reconciled == [
        {"paths": frozenset({library.albums[8] / "01 - Song.mp3"}), "deleted_paths": frozenset(),
         "deleted_subtrees": frozenset()},
    ]


def test_a_request_during_a_check_checks_those_roots_again_afterwards(tmp_path):
    library = Library(tmp_path, albums=4)
    library.stored.request(["main"])
    check = library.check()

    assert check.run_batch()
    library.stored.request(["main"])  # the journal fell back again while the check ran
    _touch(library.albums[0] / "01 - Song.mp3")  # behind the running check's cursor
    _run_to_end(check)

    assert library.reconciled == [
        {"paths": frozenset({library.albums[0] / "01 - Song.mp3"}), "deleted_paths": frozenset(),
         "deleted_subtrees": frozenset()},
    ]


def test_an_unreadable_root_is_skipped_never_reported_deleted(tmp_path):
    library = Library(tmp_path, albums=3)
    library.stored.request(["main"])
    library.root.rename(tmp_path / "unplugged")

    _run_to_end(library.check())

    assert library.reconciled == []


def test_status_reports_the_check_progress_the_worker_shows(tmp_path):
    from music_app.routes.api_read_asgi_routes import _build_status_payload_from_state

    library = Library(tmp_path, albums=4)
    library.stored.request(["main"])
    check = library.check()
    assert check.run_batch()

    payload = _build_status_payload_from_state(library.progress)

    assert {key: payload[key] for key in payload if key.startswith("folder_check")} == {
        "folder_check_in_progress": True, "folder_check_processed": 2, "folder_check_total": 8,
    }


def test_disc_folders_follow_key_order(tmp_path):
    library = Library(tmp_path, albums=1)
    album = library.albums[0]
    (album / "CD2").mkdir()
    (album / "CD2" / "01.mp3").write_bytes(b"audio")
    library.stored.seed("main", library.root)
    library.stored.request(["main"])
    check = library.check(batch_size=1)

    _run_to_end(check)

    assert library.stored.folders_looked_up == [str(album), str(album / "CD2")]
    assert library.reconciled == []


_LIBRARIES: dict[int, Library] = {}


def _production_library(base_factory, albums: int) -> Library:
    """Built once per size for the session: 15,000 album folders take a while to create."""
    if albums not in _LIBRARIES:
        _LIBRARIES[albums] = Library(base_factory.mktemp(f"library-{albums}"), albums=albums,
                                     artists=max(1, albums // 15))
    return _LIBRARIES[albums]


@pytest.mark.parametrize("phase", [WALK, MISSING])
def test_folder_check_batch_contract_does_the_same_work_at_production_library_size(
    tmp_path_factory, monkeypatch, phase,
):
    """One batch, resumed by a fresh process from a checkpoint in the middle of the library, lists
    and looks up only its own folders: the same statements, listings and reconciliations at 20
    and at 15,000 album folders, and never a full scan."""
    from music_app.services import state as state_service

    def no_full_scan(*_args, **_kwargs):
        raise AssertionError("the folder check started a full library scan")

    monkeypatch.setattr(state_service, "start_background_refresh_for_state", no_full_scan)

    def run(albums: int) -> OperationCounts:
        library = _production_library(tmp_path_factory, albums)
        ordered = sorted(library.albums, key=lambda path: str(path).casefold())
        changed = ordered[albums // 2]
        original = (changed / "01 - Song.mp3").read_bytes()
        _touch(changed / "01 - Song.mp3")
        if phase == WALK:
            cursor = os.path.normcase(os.path.relpath(ordered[albums // 2 - 1], library.root))
        else:
            cursor = _folder_key(str(ordered[albums // 2 - 1] / "x"))
            shutil.move(str(changed), str(changed) + " (moved away)")
        library.stored.state = FolderCheckState(
            running_root_ids=("main",), root_id="main", phase=phase,
            cursor=cursor, processed=albums // 2, total=2 * albums,
        )
        library.stored.statements = library.stored.rows_returned = 0
        library.reconciled.clear()
        check = library.check(batch_size=50)

        def save_and_stop(saved):
            # The worker's real loop, stopped once its first batch is saved.
            StoredLibrary.save_progress(library.stored, saved)
            check._stop.set()
            check._wake.set()

        library.stored.save_progress = save_and_stop
        counts = OperationCounts()
        try:
            with count_filesystem_and_media(monkeypatch, counts):
                check._run()
        finally:
            del library.stored.save_progress
            if phase == MISSING:
                shutil.move(str(changed) + " (moved away)", str(changed))
            (changed / "01 - Song.mp3").write_bytes(original)
            library.stored.seed("main", library.root)
        counts.sql_statements = library.stored.statements
        counts.returned_rows = library.stored.rows_returned
        counts.builder_calls = len(library.reconciled)
        expected = (
            {"paths": frozenset({changed / "01 - Song.mp3"}), "deleted_paths": frozenset(),
             "deleted_subtrees": frozenset()}
            if phase == WALK else
            {"paths": frozenset(), "deleted_paths": frozenset(), "deleted_subtrees": frozenset({changed})}
        )
        assert library.reconciled == [expected]
        assert library.stored.state.processed == albums // 2 + 50
        return counts

    measure_scale_pair(
        interaction_id=_WORKER_ID,
        small=120,
        large=15_000,
        run=run,
        budgets=_BATCH_BUDGETS,
        growth=("filesystem_enumerations", 0),
    )


# One batch of 50 folders in either phase: three statements (the row, the batch's stored files or
# folders, the saved checkpoint), one reconciliation, one listing per folder on the way.
_BATCH_BUDGETS = {
    "sql_statements": 3, "returned_rows": 51, "builder_calls": 1, "filesystem_enumerations": 57,
    "stat_calls": 51, "open_calls": 0, "media_parses": 0,
}
