"""Owner, 2027-01-02: a folder inside the library paths can be left out ("add exclude at the bottom of
library Paths"). Nothing that lists library folders reads it, and saving the list changes that folder only."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from music_app.services.folders_left_out import FoldersLeftOut


def _settings(root: Path, *left_out: Path, hoard: Path | None = None) -> dict[str, object]:
    return {
        "main_library_roots": [{"id": "main", "path": str(root), "layout_mode": "artist"}],
        "hoarding_library_roots": [{"id": "hoard", "path": str(hoard)}] if hoard else [],
        "new_arrivals_roots": [],
        "folders_left_out": [{"path": str(folder)} for folder in left_out],
    }


def _track(folder: Path, name: str = "01.flac") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    track = folder / name
    track.write_bytes(b"media")
    return track


def test_a_left_out_folder_covers_itself_and_everything_inside_but_no_neighbour(tmp_path):
    left_out = FoldersLeftOut([tmp_path / "Music" / "Training data"])

    assert left_out.covers(tmp_path / "Music" / "Training data")
    assert left_out.covers(tmp_path / "Music" / "Training data" / "Set 1" / "01.flac")
    assert not left_out.covers(tmp_path / "Music" / "Training data 2" / "01.flac")
    assert not left_out.covers(tmp_path / "Music")
    assert not FoldersLeftOut().covers(tmp_path / "Music")


def test_saved_settings_keep_the_folders_left_out_and_hand_each_to_the_root_it_is_in(tmp_path):
    from music_app.services.library_roots import read_persisted_library_root_settings, roots_with_category

    root, hoard = tmp_path / "Music", tmp_path / "Hoard"
    settings = read_persisted_library_root_settings(
        _settings(root, root / "!1" / "Training data", hoard / "Samples", hoard=hoard))

    assert [entry["path"] for entry in settings["folders_left_out"]] == [
        str(root / "!1" / "Training data"), str(hoard / "Samples")]
    by_id = {definition["id"]: definition for definition in roots_with_category(settings)}
    assert by_id["main"]["left_out"] == [str(root / "!1" / "Training data")]
    assert by_id["hoard"]["left_out"] == [str(hoard / "Samples")]


def test_settings_without_a_left_out_folder_keep_their_form_and_their_scan_identity(tmp_path):
    from music_app.services.library_roots import (
        library_root_settings_identity, read_persisted_library_root_settings, roots_with_category,
    )

    root = tmp_path / "Music"
    plain = read_persisted_library_root_settings(_settings(root))
    with_folder = read_persisted_library_root_settings(_settings(root, root / "Training data"))

    assert "folders_left_out" not in plain
    assert "left_out" not in roots_with_category(plain)[0]
    # Leaving a folder out re-reads no file of the folders that stay: the stored scan stays valid.
    assert library_root_settings_identity(with_folder) == library_root_settings_identity(plain)


@pytest.mark.parametrize("folder, message", [
    ("outside", "must be a folder inside one of the library paths"),
    ("root", "must be a folder inside one of the library paths"),
    ("twice", "is left out twice"),
])
def test_a_left_out_folder_must_be_one_folder_inside_a_library_path(tmp_path, folder, message):
    from music_app.services.library_roots import read_persisted_library_root_settings

    root = tmp_path / "Music"
    folders = {
        "outside": [tmp_path / "Elsewhere"],
        "root": [root],
        "twice": [root / "Training data", root / "Training data"],
    }[folder]

    with pytest.raises(ValueError, match=message):
        read_persisted_library_root_settings(_settings(root, *folders))


def test_the_full_scan_never_lists_a_left_out_folder(tmp_path):
    from music_app.services.library_indexing import _iter_scandir_entries

    root = tmp_path / "Music"
    kept = _track(root / "Artist" / "Album")
    _track(root / "Training data" / "Set 1")
    listed: list[Path] = []

    entries = list(_iter_scandir_entries(
        root, on_directory=listed.append, left_out=FoldersLeftOut([root / "Training data"])))

    assert [Path(entry.path) for entry in entries] == [kept]
    assert root / "Training data" not in listed and root / "Training data" / "Set 1" not in listed


class _Repository:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def persist_targeted_inventory_mutation(self, **kwargs):
        self.calls.append(kwargs)
        return {"inventory_mutation_revision": 1, "affected_album_keys": [], "new_track_paths": []}

    def reconcile_cue_sources(self, **kwargs):
        pass

    def load_file_entries(self, _paths):
        return {}


def _reconciler(root: Path, repository: _Repository, *left_out: Path):
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    return TargetedLibraryReconciler(
        {"SUPPORTED_EXTENSIONS": {".flac"}},
        repository=repository,
        root_definitions=[{"id": "main", "path": root, "category": "main_library_roots",
                           **({"left_out": [str(folder) for folder in left_out]} if left_out else {})}],
        metadata_reader=lambda path: {"path": str(path), "album": "Album", "album_artist": "Artist",
                                      "artist": "Artist", "title": path.stem, "mtime": 1.0, "size": 5},
    )


def _request(root_id="main", *, paths=(), deleted_subtrees=()):
    return SimpleNamespace(root_id=root_id, paths=paths, deleted_paths=(), deleted_subtrees=deleted_subtrees,
                           preserved_subtrees=(), moves=(), file_count_changes=())


def test_the_pass_over_a_folder_just_left_out_reads_nothing_there_and_removes_its_stored_files(tmp_path):
    root = tmp_path / "Music"
    folder = root / "Training data"
    _track(folder / "Set 1")
    repository = _Repository()

    # The pass a save makes over the folder: what is there now, and its stored files that are not.
    result = _reconciler(root, repository, folder).reconcile(
        _request(paths=(folder,), deleted_subtrees=(folder,)), require_stable_writes=False)

    assert result.health == "healthy"
    assert repository.calls[0]["active_file_entries"] == {}
    assert repository.calls[0]["deleted_subtrees"] == (str(folder),)


def test_a_watcher_pass_of_the_whole_root_reads_the_other_folders_only(tmp_path):
    root = tmp_path / "Music"
    kept = _track(root / "Artist" / "Album")
    _track(root / "Training data" / "Set 1")
    repository = _Repository()

    _reconciler(root, repository, root / "Training data").reconcile(
        _request(paths=(root,)), require_stable_writes=False)

    assert list(repository.calls[0]["active_file_entries"]) == [str(kept)]


def test_a_file_event_inside_a_left_out_folder_publishes_nothing(tmp_path):
    root = tmp_path / "Music"
    track = _track(root / "Training data" / "Set 1")
    repository = _Repository()

    result = _reconciler(root, repository, root / "Training data").reconcile(
        _request(paths=(track,)), require_stable_writes=False)

    assert result.health == "healthy"
    assert repository.calls == []


def test_the_pass_over_a_folder_taken_back_in_reads_its_files(tmp_path):
    root = tmp_path / "Music"
    folder = root / "Training data"
    track = _track(folder / "Set 1")
    repository = _Repository()

    _reconciler(root, repository).reconcile(
        _request(paths=(folder,), deleted_subtrees=(folder,)), require_stable_writes=False)

    assert list(repository.calls[0]["active_file_entries"]) == [str(track)]


def test_watcher_events_inside_a_left_out_folder_are_outside_the_library(tmp_path):
    from music_app.services.library_watch import LibraryEventKind, normalize_library_event

    root = tmp_path / "Music"
    roots = [{"id": "main", "path": str(root), "left_out": [str(root / "Training data")]}]
    inside = root / "Training data" / "Set 1" / "01.flac"
    kept = root / "Artist" / "Album" / "01.flac"

    assert normalize_library_event(LibraryEventKind.MODIFIED, inside, roots=roots) is None
    # A move into the folder takes the file out of the library; a move out of it brings a new file.
    assert normalize_library_event(LibraryEventKind.MOVED, kept, destination=inside, roots=roots).kind is LibraryEventKind.DELETED
    moved_out = normalize_library_event(LibraryEventKind.MOVED, inside, destination=kept, roots=roots)
    assert (moved_out.kind, moved_out.path) == (LibraryEventKind.CREATED, kept)


def test_the_folder_check_never_lists_a_left_out_folder(tmp_path):
    from music_app.services.library_folder_check import _album_folders_after

    root = tmp_path / "Music"
    _track(root / "Artist" / "Album")
    _track(root / "Training data" / "Set 1")

    folders = list(_album_folders_after(root, None, frozenset({".flac"}), FoldersLeftOut([root / "Training data"])))

    assert [folder.path for folder in folders] == [root / "Artist" / "Album"]


def test_an_added_root_is_indexed_without_its_left_out_folder(tmp_path):
    from music_app.services.root_change_reconciliation import reconcile_root_changes

    root = tmp_path / "Music"
    (root / "Artist").mkdir(parents=True)
    (root / "Training data").mkdir()
    passes: list[tuple[str, Path, bool]] = []

    reconcile_root_changes(
        [{"id": "main", "path": str(root), "left_out": [str(root / "Training data")]}], [],
        reconcile_target=lambda root_id, target, whole_root=False: passes.append((root_id, target, whole_root)),
        reconcile_unreachable_root=lambda _root_id: pytest.fail("the root is readable"),
        folder_is_readable=lambda _path: True, stop_requested=lambda: False,
        replay_journal=lambda: None, drain_journal=lambda: None,
    )

    assert passes == [("main", root / "Artist", False), ("main", root, True)]


def _save(previous, submitted, reconciled):
    from music_app.services.library_roots import read_persisted_library_root_settings
    from music_app.services.library_settings import save_library_settings_and_start_refresh

    watched: list[list[dict[str, object]]] = []
    result = save_library_settings_and_start_refresh(
        {}, submitted, library_state={},
        start_background_refresh=lambda **_kwargs: pytest.fail("a folder left out starts no scan"),
        build_status_payload=lambda: {},
        save_root_settings=lambda _config, payload: read_persisted_library_root_settings(payload),
        load_root_settings=lambda _config: read_persisted_library_root_settings(previous),
        replace_watch_roots=watched.append,
        reconcile_root_changes=lambda added, removed: reconciled.append((added, removed)) or True,
    )
    return result, watched


def test_saving_a_folder_left_out_reconciles_that_folder_alone(tmp_path):
    root = tmp_path / "Music"
    folder = root / "!1" / "Training data"
    reconciled: list = []

    result, watched = _save(_settings(root), _settings(root, folder), reconciled)

    assert result["roots_reconciling"] is True
    assert result["settings"]["folders_left_out"] == [{"id": "folder-left-out-1", "path": str(folder)}]
    # The watcher reads the root without the folder before the pass over it runs.
    assert watched[0][0]["left_out"] == [str(folder)]
    assert reconciled == [([{"id": "main", "path": str(folder), "category": "main_library_roots",
                             "changed_folder": True}], [])]


def test_taking_a_folder_back_in_reconciles_that_folder_alone_and_an_unchanged_save_nothing(tmp_path):
    root = tmp_path / "Music"
    folder = root / "Training data"
    reconciled: list = []

    _save(_settings(root, folder), _settings(root), reconciled)
    assert [entry["path"] for entry in reconciled[0][0]] == [str(folder)]

    reconciled.clear()
    result, _watched = _save(_settings(root, folder), _settings(root, folder), reconciled)
    assert reconciled == [] and "roots_reconciling" not in result


def test_a_save_from_a_page_without_the_list_keeps_the_folders_left_out(tmp_path):
    root = tmp_path / "Music"
    folder = root / "Training data"
    older_page = {key: value for key, value in _settings(root).items() if key != "folders_left_out"}
    reconciled: list = []

    result, _watched = _save(_settings(root, folder), older_page, reconciled)

    assert [entry["path"] for entry in result["settings"]["folders_left_out"]] == [str(folder)]
    assert reconciled == []


def test_a_changed_folder_gets_one_pass_that_also_removes_what_is_gone(tmp_path):
    from music_app.services.root_change_reconciliation import reconcile_root_changes

    folder = tmp_path / "Music" / "Training data"
    passes: list[tuple[str, Path, bool]] = []

    reconciled = reconcile_root_changes(
        [{"id": "main", "path": str(folder), "changed_folder": True}], [],
        reconcile_target=lambda root_id, target, whole_root=False: passes.append((root_id, target, whole_root)),
        reconcile_unreachable_root=lambda _root_id: pytest.fail("a folder of a root that stays marks no root unreachable"),
        folder_is_readable=lambda _path: pytest.fail("the folder need not be readable to leave the library"),
        stop_requested=lambda: False, replay_journal=lambda: None, drain_journal=lambda: None,
    )

    assert (reconciled, passes) == (1, [("main", folder, True)])
