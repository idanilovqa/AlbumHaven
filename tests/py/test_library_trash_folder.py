"""The app's trash folder in a library root is never library content: no walker lists it, no watcher event in it counts."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from music_app.services.library_trash import TRASH_FOLDER, in_trash


@pytest.fixture
def root(tmp_path):
    music = tmp_path / "Music"
    (music / "Album").mkdir(parents=True)
    (music / "Album" / "01.flac").write_bytes(b"a")
    trashed = music / TRASH_FOLDER / "2026-12-19" / "Album"
    trashed.mkdir(parents=True)
    (trashed / "02.flac").write_bytes(b"b")
    return music


def test_a_path_is_in_the_trash_by_any_folder_of_it(root):
    assert in_trash(root / TRASH_FOLDER / "2026-12-19" / "Album" / "02.flac")
    assert in_trash(root / TRASH_FOLDER.upper())
    assert not in_trash(root / "Album" / "01.flac") and not in_trash(root / ".album-haven-trashy" / "x.flac")


def test_the_scan_never_lists_the_trash(root):
    from music_app.services.library_indexing import _iter_scandir_entries

    assert [Path(entry.path).name for entry in _iter_scandir_entries(root)] == ["01.flac"]


def test_folder_counts_never_read_the_trash(root):
    from music_app.services.folder_file_counts import read_folder

    assert read_folder(root, {".flac"}) == (0, 0, [root / "Album"])


def test_the_folder_check_never_reports_the_trash(root):
    from music_app.services.library_folder_check import _album_folders_after

    assert [folder.path for folder in _album_folders_after(root, None, frozenset({".flac"}))] == [root / "Album"]


def test_a_targeted_reconcile_never_lists_the_trash(root):
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    reconciler = TargetedLibraryReconciler({"SUPPORTED_EXTENSIONS": {".flac"}}, repository=SimpleNamespace(),
                                           root_definitions=[{"id": "main", "path": str(root)}])
    assert reconciler._supported_media_descendants(root) == (root / "Album" / "01.flac",)


def test_the_change_journal_catch_up_drops_folders_in_the_trash(root):
    from music_app.services.library_change_catch_up import _folders_by_root

    changed = {root / "Album", root / TRASH_FOLDER, root / TRASH_FOLDER / "2026-12-19" / "Album"}
    assert _folders_by_root(changed, [("main", root)]) == {"main": {root / "Album"}}


def _published(root, event_type, source, destination=None):
    from music_app.services.library_watch import publish_watchdog_event

    events = []
    publish_watchdog_event(
        SimpleNamespace(event_type=event_type, src_path=str(source), dest_path=str(destination) if destination else None,
                        is_directory=False),
        roots=[{"id": "main", "path": str(root)}], publish=events.append, clock=lambda: 1.0)
    return [(event.kind.value, event.path.name) for event in events]


def test_the_watcher_ignores_changes_inside_the_trash(root):
    trashed = root / TRASH_FOLDER / "2026-12-19" / "Album" / "02.flac"
    assert _published(root, "created", trashed) == []
    assert _published(root, "deleted", trashed) == []
    assert _published(root, "moved", trashed, trashed.with_name("03.flac")) == []


def test_a_file_moved_into_the_trash_leaves_the_library_and_one_moved_out_enters_it(root):
    trashed = root / TRASH_FOLDER / "2026-12-19" / "Album" / "01.flac"
    assert _published(root, "moved", root / "Album" / "01.flac", trashed) == [("deleted", "01.flac")]
    assert _published(root, "moved", trashed, root / "Album" / "01.flac") == [("created", "01.flac")]
