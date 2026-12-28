"""A save that writes a song while a scan reads it keeps its tags (FTC-TAGS-061).

A scan's reading loses to a save by the file's time: the save's is later. So a reading must carry the time the file
had before its tags were read. Taken afterwards, old tags carried the time of the save that had just replaced them,
the scan put them back, and no later scan read the file again: its size and time matched the stored ones.

Deterministic: the save's file writes run inside the reader, and the publications run in the order each case names.
Made-up media and a throwaway database only.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401

OLD, NEW = "Harbor Room", "Harbor Room Renamed"
SAME_LENGTH = "Harbor View"
SAVED_AFTER_SECONDS = 10


def _album_in(path: Path) -> str:
    return path.read_bytes().decode()


def _write_album(path: Path, album: str, *, later_seconds: int = SAVED_AFTER_SECONDS) -> None:
    before = path.stat()
    path.write_bytes(album.encode())
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + later_seconds * 1_000_000_000))


class Reader:
    """`read_tags` for files that hold their album name alone; `before` and `after` run around a file's read."""

    def __init__(self):
        self.before, self.after, self.read = {}, {}, []

    def __call__(self, path):
        path = Path(path)
        self.read.append(path.name)
        self.before.pop(path.name, lambda: None)()
        tags = {"album": [_album_in(path)], "albumartist": ["Owner"], "artist": ["Owner"],
                "title": [path.stem], "tracknumber": [path.stem], "duration_seconds": 60}
        self.after.pop(path.name, lambda: None)()
        return tags


@pytest.fixture
def reader(monkeypatch):
    from music_app.services import metadata

    reader = Reader()
    monkeypatch.setattr(metadata, "read_tags", reader)
    return reader


def test_a_reading_carries_the_time_the_file_had_before_its_tags_were_read(tmp_path, reader):
    from music_app.services.metadata import read_metadata_for_file

    song = tmp_path / "01.flac"
    song.write_bytes(OLD.encode())
    before = song.stat()
    reader.after["01.flac"] = lambda: _write_album(song, NEW)

    entry = read_metadata_for_file(song)

    assert entry["album"] == OLD
    assert song.stat().st_mtime > before.st_mtime, "The song was not written during the read."
    assert (entry["mtime"], entry["size"]) == (before.st_mtime, before.st_size), (
        "Old tags carry the time or size of the write that replaced them.")


def _stored_albums(fixture):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        rows = connection.execute("""
            select files.private_path, albums.title, files.metadata #>> '{scan_cache,file_entry,album}' as entry_album
            from library.local_track_files files
            join library.local_tracks tracks on tracks.id = files.track_id
            join library.local_albums albums on albums.id = tracks.album_id
            where files.scan_cache_stale is false""").fetchall()
    return {Path(row["private_path"]).name: (row["title"], row["entry_album"]) for row in rows}


class Library:
    def __init__(self, fixture, reader):
        from music_app.services.metadata import read_metadata_for_file

        self.fixture, self.reader = fixture, reader
        self.root = fixture.roots[0]
        self.songs = [Path(fixture.entry(f"Owner/Harbor/{number:02}.flac")["path"]) for number in (1, 2, 3)]
        for song in self.songs:
            song.write_bytes(OLD.encode())
        self.stored = {
            str(song): {**read_metadata_for_file(song), "library_root_id": self.root["id"],
                        "library_root_category": "main_library"}
            for song in self.songs
        }
        fixture.seed(*self.stored.values())
        assert set(_stored_albums(fixture).values()) == {(OLD, OLD)}
        reader.read.clear()

    def write(self, *numbers):
        for number in numbers:
            _write_album(self.songs[number - 1], NEW)

    def write_in_the_same_tick(self):
        """A drive that keeps times to the second or two gives two writes one time; padding keeps the size."""
        for song in self.songs:
            before = song.stat()
            _write_album(song, SAME_LENGTH, later_seconds=0)
            assert (song.stat().st_mtime_ns, song.stat().st_size) == (before.st_mtime_ns, before.st_size)

    def commit_save(self, album=NEW):
        """The save's own publication, after its files are written."""
        from music_app.services.edit_state import update_cache_entry_after_repairs

        updated = {path: update_cache_entry_after_repairs(Path(path), entry, {"album": album})
                   for path, entry in self.stored.items()}
        self.fixture.adapter.persist_structural_tag_edit(
            changed_paths=set(updated), previous_file_entries=self.stored, updated_file_entries=updated,
            changed_field_names={"album"})

    def walk(self, *, existing=None):
        """A scan's walk (a Full Rescan without `existing`): the entries it read and the batches it reports."""
        from music_app.services.library_indexing import scan_library_file_cache

        batches = []

        def report(root_id, folders, _complete, changed):
            entries = {path: entry for folder in folders.values() if changed.intersection(folder)
                       for path, entry in folder.items()}
            if entries:
                batches.append((root_id, entries))

        scanned, _last_scan = scan_library_file_cache(
            {"file_cache": existing or self.stored}, roots=[Path(self.root["path"])], supported_extensions={".flac"},
            image_extensions=set(), exception_overrides={}, use_existing_cache=existing is not None,
            root_definitions=[self.root], on_entries_ready=report)
        return scanned, batches

    def publish(self, batches):
        from music_app.services.scan_state import publish_scan_folders

        for root_id, entries in batches:
            publish_scan_folders(self.fixture.adapter.persist_targeted_inventory_mutation, root_id, entries,
                                 int(self.fixture.adapter.load_cover_mutation_revision()), at_start=self.stored)

    def finish(self, scanned):
        """The scan's final publication once a save superseded it, as refresh_library_state repeats it."""
        from music_app.services.scan_state import _merge_newer_published_inventory

        state = {"file_cache": scanned}
        revision = _merge_newer_published_inventory(
            self.fixture.adapter, state, since=0.0, separate_release_keys=set(), at_start=self.stored)
        self.fixture.adapter.save_snapshot(
            state["file_cache"], "watcher-repair", time.time(), observed_library_root_ids={self.root["id"]},
            expected_inventory_mutation_revision=revision)


@pytest.fixture
def library(watcher_repair_inventory, reader):  # noqa: F811
    return Library(watcher_repair_inventory, reader)


def _assert_renamed(library, when, album=NEW):
    assert _stored_albums(library.fixture) == {f"{number:02}.flac": (album, album) for number in (1, 2, 3)}, when


def test_live_a_save_keeps_the_song_it_wrote_while_a_full_rescan_read_it(library):
    # The rescan has read songs 1 and 2 and holds the tags of song 3 when the save writes all three.
    library.reader.after["03.flac"] = lambda: library.write(1, 2, 3)
    scanned, batches = library.walk()
    assert library.reader.read == ["01.flac", "02.flac", "03.flac"] and batches
    library.commit_save()

    library.publish(batches)
    _assert_renamed(library, "after the rescan published the folder")
    library.finish(scanned)
    _assert_renamed(library, "after the rescan's final publication")


def test_live_a_save_commits_whole_after_a_rescan_published_half_of_its_files(library):
    # Songs 1 and 2 are written before the rescan reads them, song 3 while it is read; the rescan publishes first.
    library.reader.before["01.flac"] = lambda: library.write(1, 2)
    library.reader.after["03.flac"] = lambda: library.write(3)
    scanned, batches = library.walk()
    library.publish(batches)

    library.commit_save()
    _assert_renamed(library, "after the save")
    library.finish(scanned)
    _assert_renamed(library, "after the rescan's final publication")


def test_live_a_quick_scan_reads_a_song_again_that_was_written_while_a_scan_read_it(library):
    # Another program writes the song: no save of the app follows, so only the next scan can bring its new album.
    library.reader.after["03.flac"] = lambda: library.write(3)
    scanned, batches = library.walk()
    library.publish(batches)
    library.finish(scanned)
    library.reader.read.clear()

    _scanned, batches = library.walk(existing=library.fixture.adapter.load_file_entries(set(library.stored)))
    library.publish(batches)

    assert library.reader.read == ["03.flac"], "The quick scan took the old tags for the file's."
    assert _stored_albums(library.fixture)["03.flac"] == (NEW, NEW)


def test_live_a_save_keeps_its_songs_when_the_file_time_and_size_did_not_change(library):
    # The rescan has read all three songs; the save's writes leave each file's time and size as they were.
    library.reader.after["03.flac"] = library.write_in_the_same_tick
    scanned, batches = library.walk()
    assert {entry["album"] for entry in scanned.values()} == {OLD}
    library.commit_save(SAME_LENGTH)

    library.publish(batches)
    _assert_renamed(library, "after the rescan published the folder", SAME_LENGTH)
    library.finish(scanned)
    _assert_renamed(library, "after the rescan's final publication", SAME_LENGTH)


def test_live_a_full_rescan_repairs_a_record_that_missed_a_save(library):
    # What the fault left behind: the file holds the new name, the record the old one with the file's time and size.
    library.write_in_the_same_tick()
    assert set(_stored_albums(library.fixture).values()) == {(OLD, OLD)}

    _scanned, quick = library.walk(existing=library.stored)
    assert quick == [] and library.reader.read == [], "a quick scan does not look at these files"

    scanned, batches = library.walk()
    library.publish(batches)
    library.finish(scanned)
    _assert_renamed(library, "after the Full Rescan", SAME_LENGTH)
