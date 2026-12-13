"""The background folder check against a real migrated database (migration 0366, index 0088).

The scan cache's stored sizes and times must match what the walk lists on disk, so an unchanged
library re-reads nothing; only a changed, added or missing folder reaches the reconciliation, and
a check interrupted by a restart resumes from the row it saved.
"""
from __future__ import annotations

import logging
import os
import shutil
import time
from pathlib import Path

from music_app.services.library_folder_check import MISSING, WALK, FolderCheckState, LibraryFolderCheck
from music_app.services.library_folder_check_postgres import LibraryFolderCheckRepository
from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

LOGGER = logging.getLogger(__name__)
ROOT = "repair-main"


def _albums(fixture, count: int) -> list[Path]:
    entries = [
        fixture.entry(f"Artist {index % 3}/Album {index:03d}/01 - Song.flac",
                      artist=f"Artist {index % 3}", album=f"Album {index:03d}")
        for index in range(count)
    ]
    fixture.seed(*entries)
    return [Path(entry["path"]).parent for entry in entries]


def _check(fixture, reconciled: list[dict], *, batch_size: int = 2) -> LibraryFolderCheck:
    def reconcile(root_id, *, paths, deleted_paths, deleted_subtrees):
        assert root_id == ROOT
        reconciled.append({"paths": paths, "deleted_paths": deleted_paths, "deleted_subtrees": deleted_subtrees})

    return LibraryFolderCheck(
        repository=LibraryFolderCheckRepository(fixture.config, connect=isolatedPostgres._connect),
        roots_provider=lambda: fixture.roots,
        reconcile=reconcile,
        supported_extensions={".flac"},
        progress={},
        logger=LOGGER,
        batch_size=batch_size,
    )


def _run_to_end(check: LibraryFolderCheck) -> int:
    batches = 0
    while check.run_batch():
        batches += 1
        assert batches < 100
    return batches


def test_live_folder_check_row_merges_requests_and_keeps_its_checkpoint(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    repository = LibraryFolderCheckRepository(fixture.config, connect=isolatedPostgres._connect)
    assert repository.load() == FolderCheckState()

    repository.request(["repair-main"])
    repository.request(["repair-hoard", "repair-main"])
    assert repository.load().requested_root_ids == frozenset({"repair-main", "repair-hoard"})

    repository.begin(FolderCheckState(running_root_ids=("repair-main",), root_id="repair-main", phase=WALK, total=8))
    repository.save_progress(FolderCheckState(
        running_root_ids=("repair-main",), root_id="repair-main", phase=MISSING, cursor="c:/music/a", processed=5,
        total=8,
    ))
    assert repository.load() == FolderCheckState(
        requested_root_ids=frozenset({"repair-hoard"}), running_root_ids=("repair-main",), root_id="repair-main",
        phase=MISSING, cursor="c:/music/a", processed=5, total=8,
    )

    repository.finish()
    state = repository.load()
    assert (state.running_root_ids, state.phase, state.cursor) == ((), "", None)
    assert state.requested_root_ids == frozenset({"repair-hoard"})
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        assert connection.execute("select count(*) as rows from library.library_folder_checks").fetchone()["rows"] == 1


def test_live_folder_check_reads_stored_folders_by_key(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    albums = _albums(fixture, 5)
    repository = LibraryFolderCheckRepository(fixture.config, connect=isolatedPostgres._connect)

    assert repository.count_stored_folders([ROOT]) == 5
    stored = repository.stored_files(ROOT, [str(album) for album in albums[:2]])
    assert set(stored) == {str(album) for album in albums[:2]}
    for album in albums[:2]:
        song = album / "01 - Song.flac"
        assert stored[str(album)] == {str(song): (song.stat().st_size, song.stat().st_mtime)}

    first = repository.stored_folders_after(ROOT, None, 3)
    rest = repository.stored_folders_after(ROOT, first[-1][0], 3)
    assert [folder for _key, folder in first + rest] == sorted(
        (str(album) for album in albums), key=lambda folder: [os.path.normcase(part) for part in Path(folder).parts],
    )
    assert repository.stored_folders_after(ROOT, rest[-1][0], 3) == []


def test_live_folder_check_rereads_only_changed_folders_and_resumes_after_a_restart(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    albums = _albums(fixture, 6)
    reconciled: list[dict] = []

    # An unchanged library: the stored sizes and times match the disk; nothing is re-read.
    check = _check(fixture, reconciled)
    check.request(frozenset({ROOT}))
    _run_to_end(check)
    assert reconciled == []

    changed = albums[1] / "01 - Song.flac"
    changed.write_bytes(b"retagged media fixture")
    later = time.time() + 120
    os.utime(changed, (later, later))
    shutil.rmtree(albums[4])
    added = Path(fixture.roots[0]["path"]) / "Artist 9" / "New Album" / "01 - New.flac"
    added.parent.mkdir(parents=True)
    added.write_bytes(b"new media")

    check = _check(fixture, reconciled)
    check.request(frozenset({ROOT}))
    assert check.run_batch() and check.run_batch()
    saved = LibraryFolderCheckRepository(fixture.config, connect=isolatedPostgres._connect).load()
    assert (saved.phase, saved.processed) == (WALK, 4)

    # A restart: a new worker resumes from the saved cursor, not from the first folder.
    resumed = _check(fixture, reconciled)
    _run_to_end(resumed)

    assert {path for call in reconciled for path in call["paths"]} == {changed, added}
    assert {path for call in reconciled for path in call["deleted_paths"]} == set()
    assert {path for call in reconciled for path in call["deleted_subtrees"]} == {albums[4]}
    assert LibraryFolderCheckRepository(fixture.config, connect=isolatedPostgres._connect).load().running_root_ids == ()
