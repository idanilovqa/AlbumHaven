"""Which files a pass of the reconciler reserves, for how long, and what it does about a change while it read.

A catch-up of a whole root reserved every file before it read any: a tag save there waited until it had ended.
"""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from music_app.services import foreground_requests, library_indexing
from music_app.services.file_lock_keys import path_lock_key
from music_app.services.metadata import FILE_METADATA_SCHEMA_VERSION
from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler


def reserving_to_read() -> bool:
    """Whether the reservation being asked for is the one a pass opens files under, not the one it publishes under."""
    frame = sys._getframe(1)
    while frame is not None and frame.f_code.co_name != "read_folder":
        frame = frame.f_back
    return frame is not None


class Library:
    """Files with the tags a reader finds in them, their stored entries, and a pass over the root."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.titles: dict[str, str] = {}
        self.stored: dict[str, dict[str, object]] = {}
        self.sheets: dict[str, str] = {}
        self.cue_sources: list[object] = []
        self.published: list[dict[str, object]] = []
        self.reserved: list[set[str]] = []
        self.read_under: list[set[str]] = []
        self.held = False
        self.reading = False
        self.while_reading = self.before_reserving = self.under_the_lock = lambda: None
        self.revision = 0
        self.reconciler = TargetedLibraryReconciler(
            {"SUPPORTED_EXTENSIONS": {".flac"}, "IMAGE_EXTENSIONS": set()}, repository=self,
            root_definitions=[{"id": "main", "path": root}], metadata_reader=self.read,
            reservation_acquirer=self.reserve, wait=lambda _seconds: None)

    def add(self, relative: str) -> str:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"media")
        self.titles[str(path)] = path.stem
        return str(path)

    def tags(self, path) -> dict[str, object]:
        found = Path(path).stat()
        folder = Path(path).parent
        return {"path": str(path), "album": folder.name, "album_artist": "Owner", "artist": "Owner",
                "title": self.titles[str(path)], "mtime": found.st_mtime, "size": found.st_size,
                "metadata_schema_version": FILE_METADATA_SCHEMA_VERSION, "release_date": None, "compilation_tag": None,
                "embedded_cue": self.sheets.get(str(path)), "duration_seconds": 20}

    def change(self, path: str, title: str) -> None:
        self.titles[path] = title
        Path(path).write_bytes(Path(path).read_bytes() + b"+")

    def save(self, path: str, title: str) -> None:
        """A finished tag save: the file and its stored entry."""
        assert not self.held, "a save cannot change a file this pass holds"
        self.change(path, title)
        self.stored[path] = {**self.stored[path], **self.tags(path)}

    def read(self, path):
        assert self.held, "Windows renames no folder while a file in it is open"
        entry = self.tags(path)
        self.while_reading()
        return entry

    def reserve(self, keys):
        """The reservation of one album folder while its files are opened, or the one to publish under."""
        self.reading = reserving_to_read()
        if self.reading:
            self.read_under.append(keys)
        else:
            self.before_reserving()
            self.reserved.append(keys)
        self.held = True

        def release():
            self.held = False

        return SimpleNamespace(release=release)

    # The repository.
    def load_file_entries(self, paths):
        return {path: dict(self.stored[path]) for path in paths if path in self.stored}

    def load_folder_entries(self, paths, **_gone):
        return self.load_file_entries(paths), False

    def load_cover_mutation_revision(self):
        return self.revision

    def load_subtree_files_to_mark_missing(self, _subtrees, present):
        return tuple(sorted(self.stored.keys() - present))

    def reconcile_cue_sources(self, *, candidates, **_options):
        self.cue_sources = list(candidates)

    def load_targeted_subtree_track_paths(self, _subtrees):
        return tuple(sorted(self.stored))

    def persist_targeted_inventory_mutation(self, *, active_file_entries, deleted_paths=(), rebase_under_lock=None, **options):
        assert self.held
        self.under_the_lock()
        entries = active_file_entries
        if rebase_under_lock is not None:
            entries = rebase_under_lock(self.load_file_entries(active_file_entries))
        gone = [path for path in deleted_paths if options.get("still_deleted", lambda _path: True)(path)]
        self.stored.update(entries)
        for path in gone:
            self.stored.pop(path, None)
        self.published.append({"entries": set(entries), "gone": set(gone), **options})
        return {"inventory_mutation_revision": 1}

    def catch_up(self, **options):
        return self.reconciler.reconcile(
            SimpleNamespace(root_id="main", paths=(self.root,), deleted_paths=(), deleted_subtrees=(self.root,), moves=()),
            reuse_unchanged_entries=True, publish_only_changes=True, **options)

    def watch(self, *paths, **options):
        return self.reconciler.reconcile(
            SimpleNamespace(root_id="main", paths=tuple(map(Path, paths)), deleted_paths=(), deleted_subtrees=(), moves=()),
            **options)


@pytest.fixture
def library(tmp_path):
    library = Library(tmp_path / "Music")
    for album in ("One", "Two", "Three"):
        for track in ("01", "02"):
            library.add(f"Owner/{album}/{track}.flac")
    library.catch_up()
    library.published.clear()
    library.reserved.clear()
    library.read_under.clear()
    return library


def _keys(*paths):
    return {path_lock_key(path) for path in paths}


def _album(library, name):
    return sorted(path for path in library.titles if Path(path).parent.name == name)


def test_a_catch_up_with_nothing_to_publish_reserves_nothing(library):
    assert library.catch_up().health == "healthy"
    assert (library.reserved, library.read_under, library.published) == ([], [], [])


@pytest.mark.parametrize("albums", [3, 60])
def test_a_catch_up_reserves_only_the_album_folder_that_changed(library, albums):
    for number in range(albums):
        library.add(f"Owner/More {number:02d}/01.flac")
    library.catch_up()
    library.reserved.clear()
    first, second = _album(library, "One")
    library.change(first, "Changed Outside")

    library.catch_up()

    assert library.reserved == [_keys(first, second)]
    assert library.published[-1]["entries"] == {first}


def test_a_catch_up_reads_the_disc_folders_of_a_changed_album_as_one(library):
    discs = [library.add(f"Owner/Discs/Disc {number}/01.flac") for number in (1, 2)]
    library.catch_up()
    library.reserved.clear()
    library.change(discs[0], "Changed Outside")

    library.catch_up()

    assert library.reserved == [_keys(*discs)]


def test_a_deleted_file_reserves_the_rest_of_its_album(library):
    first, second = _album(library, "One")
    Path(first).unlink()

    library.catch_up()

    assert library.reserved == [_keys(first, second)]
    assert library.published[-1]["gone"] == {first}


def test_a_file_is_opened_only_under_a_reservation_of_its_own_album_folder(library):
    for album in ("One", "Two"):
        library.change(_album(library, album)[0], "Changed Outside")
    held = []
    library.while_reading = lambda: held.append(library.read_under[-1])

    library.catch_up()

    assert held == library.read_under == [_keys(*_album(library, album)) for album in ("One", "Two")]


@pytest.mark.parametrize("when", ["while_reading", "before_reserving"])
def test_a_save_beside_the_reading_is_never_overwritten(library, when):
    """While another album is read, or after the last one."""
    changed, other = _album(library, "One")
    library.change(changed, "Changed Outside")
    library.change(other, "Changed Outside Too")
    library.change(_album(library, "Two")[0], "Changed Outside")

    def save():
        if when == "before_reserving" or library.read_under[-1] == _keys(*_album(library, "Two")):
            setattr(library, when, lambda: None)
            library.held, held = False, library.held
            library.save(changed, "Saved By The User")
            library.held = held

    setattr(library, when, save)

    library.catch_up()

    assert library.stored[changed]["title"] == "Saved By The User"
    assert library.stored[other]["title"] == "Changed Outside Too"
    assert library.published[-1]["entries"] == {other, _album(library, "Two")[0]}


def test_a_save_of_an_album_nobody_else_changed_stands_and_waits_for_nothing(library):
    changed, untouched = _album(library, "One")[0], _album(library, "Two")[0]
    library.change(changed, "Changed Outside")
    library.before_reserving = lambda: library.save(untouched, "Saved By The User")

    library.catch_up()

    assert not library.reserved[0] & _keys(untouched)
    assert library.stored[untouched]["title"] == "Saved By The User"
    assert library.published[-1]["entries"] == {changed}


def test_a_file_changed_between_the_reading_and_the_reservation_is_published_as_it_is_now(library):
    path = _album(library, "One")[0]
    library.change(path, "First")
    library.before_reserving = lambda: library.change(path, "Second")

    library.catch_up()

    assert library.stored[path]["title"] == "Second"


@pytest.mark.parametrize("folders", [3, 40])
def test_a_catch_up_reserves_each_changed_folder_once_to_read_it_and_all_of_them_once_to_publish(library, folders):
    paths = [library.add(f"Owner/More {number:02d}/{track}.flac") for number in range(folders) for track in ("01", "02")]
    library.catch_up()
    library.reserved.clear()
    library.read_under.clear()
    for path in paths:
        library.change(path, "Changed Outside")

    library.catch_up()

    assert len(library.read_under) == folders
    assert library.reserved == [_keys(*paths)]


def test_a_cover_is_opened_only_under_a_reservation_of_its_album_folder(library, monkeypatch):
    library.reconciler._config["IMAGE_EXTENSIONS"] = {".png"}
    first, second = _album(library, "One")
    Path(first).with_name("cover.png").write_bytes(b"picture")
    opened = []
    monkeypatch.setattr(library_indexing, "image_dimensions",
                        lambda *_args, **_options: opened.append((library.held, library.read_under[-1:])) or (600, 600))

    library.catch_up()

    assert opened == [(True, [_keys(first, second)])]
    assert library.stored[first]["local_cover_width"] == 600


def test_the_sheet_a_save_wrote_into_a_file_beside_the_reading_is_the_one_that_is_kept(library):
    """A CUE program is worked out from every file that holds a sheet, also from those the pass does not reserve."""
    sheet = 'TITLE "One"\nFILE "01.flac" WAVE\n  TRACK 01 AUDIO\n    TITLE "{}"\n    INDEX 01 00:00:00\n'
    image, changed = _album(library, "One")[0], _album(library, "Two")[0]
    library.sheets[image] = sheet.format("Before")
    library.change(image, "Image")
    library.catch_up()
    assert b"Before" in library.cue_sources[0].source_bytes
    library.change(changed, "Changed Outside")

    def save():
        library.sheets[image] = sheet.format("Saved By The User")
        library.save(image, "Image")

    library.before_reserving = save
    library.catch_up()

    assert library.reserved[-1] == _keys(*_album(library, "Two"))
    [source] = library.cue_sources
    assert b"Saved By The User" in source.source_bytes


def test_a_file_deleted_between_the_reading_and_the_reservation_is_gone(library):
    path, other = _album(library, "One")
    library.change(path, "Changed Outside")
    library.before_reserving = lambda: Path(path).unlink()

    assert library.catch_up().health == "healthy"

    assert path not in library.stored and other in library.stored


def test_a_watcher_event_of_one_album_reserves_it_once_to_read_and_publish(library):
    """Each reservation is a queue entry and connections of its own, and an event has only this one album."""
    first, second = _album(library, "One")
    library.change(first, "Changed Outside")
    load, looks = library.load_file_entries, []
    library.load_file_entries = lambda paths: looks.append((library.held, set(paths))) or load(paths)
    library.under_the_lock = lambda: looks.append("publishing")

    assert library.watch(first).health == "healthy"

    assert (library.read_under, library.reserved) == ([], [_keys(first, second)])
    assert looks[:2] == [(True, {first, second}), "publishing"], "nothing can have changed since the first look"
    assert library.stored[first]["title"] == "Changed Outside" and not library.held


def test_a_watcher_event_of_two_albums_opens_files_only_under_their_own_albums_reservation(library):
    paths = [path for album in ("One", "Two") for path in _album(library, album)]
    for path in paths:
        library.change(path, "Changed Outside")

    library.watch(paths[0], paths[2])

    assert library.read_under == [_keys(*paths[:2]), _keys(*paths[2:])]
    assert library.reserved == [_keys(*paths)]


def test_a_watched_file_that_vanishes_before_the_reservation_is_no_complete_change_by_paths(library):
    """The gallery patches itself by the paths of a complete one, and such a patch would keep the removed track."""
    path, other = _album(library, "One")
    library.change(path, "Changed Outside")
    library.before_reserving = lambda: Path(path).unlink()

    result = library.watch(path)

    assert library.published[-1]["gone"] == {path}
    assert (result.active_track_paths, result.paths_complete) == ((other,), False)


def test_a_file_that_cannot_be_read_at_first_is_read_when_it_is_reserved(library):
    path, changed = _album(library, "One")[0], _album(library, "Two")[0]
    library.change(path, "Written Just Now")
    library.change(changed, "Changed Outside")
    read = library.reconciler._metadata_reader

    def busy(read_path):
        if str(read_path) == path and library.reading:
            raise PermissionError("in use")
        return read(read_path)

    library.reconciler._metadata_reader = busy

    library.catch_up()

    assert library.stored[path]["title"] == "Written Just Now"
    assert library.published[-1]["entries"] == {path, changed}


def test_an_album_with_a_file_that_stays_unreadable_is_left_out_and_the_root_stays_due(library):
    unreadable, changed = _album(library, "One")[0], _album(library, "Two")[0]
    before = dict(library.stored)
    for path in (unreadable, changed):
        library.change(path, "Changed Outside")
    read, tries = library.reconciler._metadata_reader, []

    def busy(path):
        if str(path) == unreadable:
            tries.append(path)
            raise PermissionError("in use")
        return read(path)

    library.reconciler._metadata_reader = busy

    assert library.catch_up().health == "stable_write_unavailable"

    assert library.published[-1]["entries"] == {changed}
    assert (library.published[-1]["gone"], library.stored[unreadable]) == (set(), before[unreadable])
    assert len(tries) == 2 and not library.held


@pytest.mark.parametrize("found", ["while it is listed", "while it is read"])
def test_the_old_name_of_a_file_stays_while_its_new_name_cannot_be_read(library, found):
    """Published as missing alone, the song was gone from the library until a later pass could read the new file."""
    old, beside = _album(library, "One")
    new, changed = str(Path(old).with_name("01 New Name.flac")), _album(library, "Two")[0]
    before = dict(library.stored)
    Path(old).rename(new)
    library.titles[new] = "01"
    library.change(changed, "Changed Outside")
    read, stat_path = library.reconciler._metadata_reader, library.reconciler._stat_path

    def busy(path):
        if str(path) == new:
            raise PermissionError("in use")
        return read(path)

    def growing(path):
        if str(path) == new:
            library.change(new, "01")
        return stat_path(path)

    if found == "while it is listed":
        library.reconciler._stat_path = growing
    else:
        library.reconciler._metadata_reader = busy

    assert library.catch_up().health == "stable_write_unavailable"
    assert library.published[-1]["entries"] == {changed}
    assert {path: library.stored.get(path) for path in (old, beside)} == {path: before[path] for path in (old, beside)}

    library.reconciler._stat_path, library.reconciler._metadata_reader = stat_path, read
    assert library.catch_up().health == "healthy"
    assert old not in library.stored and library.stored[new]["title"] == "01"


def test_a_catch_up_with_only_a_left_out_album_publishes_nothing_and_the_root_stays_due(library):
    path = _album(library, "One")[0]
    library.change(path, "Changed Outside")
    library.reconciler._metadata_reader = lambda _path: (_ for _ in ()).throw(PermissionError("in use"))

    assert library.catch_up().health == "stable_write_unavailable"
    assert library.published == []


@pytest.mark.parametrize("place", ["loose in the root", "a root named like a disc", "two discs", "behind a junction"])
def test_a_folder_is_reserved_whole_wherever_it_lies(tmp_path, place):
    library = Library(tmp_path / ("Disc 1" if place == "a root named like a disc" else "Music"))
    if place == "behind a junction":
        if sys.platform != "win32":
            pytest.skip("junctions are a Windows feature")
        import _winapi

        (tmp_path / "Other Drive").mkdir()
        library.root.mkdir()
        _winapi.CreateJunction(str(tmp_path / "Other Drive"), str(library.root / "Linked"))
    first, second = {
        "loose in the root": ("01.flac", "02.flac"),
        "a root named like a disc": ("01.flac", "02.flac"),
        "two discs": ("Owner/Album/CD 1/01.flac", "Owner/Album/CD 2/01.flac"),
        "behind a junction": ("Linked/Album/01.flac", "Linked/Album/02.flac"),
    }[place]
    first, second = library.add(first), library.add(second)
    library.catch_up()
    library.reserved.clear()
    library.read_under.clear()
    library.change(first, "Changed Outside")

    library.catch_up()

    assert library.read_under == library.reserved == [_keys(first, second)]
    library.reserved.clear()
    Path(first).unlink()

    library.catch_up()

    assert library.reserved == [_keys(first, second)]


@pytest.mark.parametrize("starts", ["before the listing", "after the reading"])
def test_an_album_a_download_is_still_written_to_is_left_out_and_the_root_stays_due(library, starts):
    """The pass gave up for such a file, so nothing of the root was published while a download ran."""
    growing, changed = _album(library, "One")[0], _album(library, "Two")[0]
    before = dict(library.stored)
    library.change(changed, "Changed Outside")
    stat_path, looks = library.reconciler._stat_path, []

    def stat_of(path):
        if str(path) == growing and (starts == "before the listing" or library.held and not library.reading):
            looks.append(path)
            library.change(growing, "Being Written")
        return stat_path(path)

    library.reconciler._stat_path = stat_of
    if starts == "after the reading":
        library.change(growing, "Being Written")

    assert library.catch_up().health == "stable_write_unavailable"

    assert library.published[-1]["entries"] == {changed}
    assert (library.published[-1]["gone"], library.stored[growing]) == (set(), before[growing])
    assert len(looks) <= 5, "looked at a fixed number of times, then left for the next pass"
    library.reconciler._stat_path = stat_path
    assert library.catch_up().health == "healthy"
    assert library.stored[growing]["title"] == "Being Written"


def test_a_newer_reading_a_full_scan_stored_meanwhile_stays(library):
    path = _album(library, "One")[0]
    library.change(path, "Changed Outside")

    def scan():
        library.stored[path] = {**library.stored[path], "title": "Read Later", "mtime": Path(path).stat().st_mtime + 60}

    library.under_the_lock = scan
    library.catch_up()

    assert library.stored[path]["title"] == "Read Later"


def test_a_file_put_back_from_an_older_copy_is_published(library):
    path = _album(library, "One")[0]
    library.change(path, "From The Copy")
    os.utime(path, (1_000_000_000, 1_000_000_000))

    library.catch_up()

    assert library.stored[path]["title"] == "From The Copy"


def test_a_file_moved_away_before_the_publication_is_not_published_at_its_old_place(library):
    path = _album(library, "One")[0]
    library.change(path, "Changed Outside")

    def move():
        library.stored.pop(path)
        Path(path).rename(Path(path).with_name("moved.flac"))

    library.under_the_lock = move
    library.catch_up()

    assert path not in library.stored


def test_the_publication_is_told_the_cover_revision_from_before_the_reading(library):
    library.revision = 7
    library.change(_album(library, "One")[0], "Changed Outside")
    library.while_reading = lambda: setattr(library, "revision", 8)

    library.catch_up()

    assert library.published[-1]["expected_cover_mutation_revision"] == 7


def test_the_watcher_event_of_a_save_publishes_nothing_more(library):
    path = _album(library, "One")[0]
    entry = library.stored[path]
    library.change(path, "Saved By The User")
    # The save has written the file and publishes it before it releases: this pass waits for that.
    library.before_reserving = lambda: library.stored.update({path: {**entry, **library.tags(path)}})

    result = library.watch(path, reuse_unchanged_entries=True, publish_unchanged=False)

    assert result.health == "unchanged"
    assert library.reserved and library.published == [] and not library.held


@pytest.mark.parametrize("ends", ["stopped", "scan"])
def test_a_pass_that_ends_while_it_waits_for_its_files_gives_them_back(library, ends):
    library.change(_album(library, "One")[0], "Changed Outside")
    scanning = threading.Event()
    library.before_reserving = library.reconciler.stop if ends == "stopped" else scanning.set

    result = library.catch_up(interrupted=scanning.is_set)

    assert result.health == ("cancelled" if ends == "stopped" else "deferred")
    assert library.reserved and not library.held and library.published == []


def test_nothing_steps_aside_for_the_request_that_waits_for_the_reserved_files(library):
    """It paused for each request in flight, so also for the save that waited for it, and both took minutes."""
    library.change(_album(library, "One")[0], "Changed Outside")
    waited = []
    library.under_the_lock = lambda: waited.append(foreground_requests.step_aside(0.2))
    pass_ended = threading.Thread(target=library.catch_up)
    with foreground_requests.foreground_request():
        pass_ended.start()
        pass_ended.join(10)
    assert waited == [0.0]


def test_a_read_only_file_is_cleared_under_a_reservation_of_its_album(library):
    first, second = _album(library, "Two")
    prepared = []
    library.reconciler._prepare_stable_file = lambda path, _signature, _cancelled: (
        prepared.append((str(path), library.held)), Path(path).chmod(0o666))
    Path(first).chmod(0o444)

    library.catch_up()

    assert prepared == [(first, True)]
    assert library.reserved == [_keys(first, second)]
    assert library.published == []
    library.reserved.clear()
    library.catch_up()
    assert library.reserved == []
