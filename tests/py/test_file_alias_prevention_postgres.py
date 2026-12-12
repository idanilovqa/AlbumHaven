"""One file is never indexed twice, step 4 (design 2026-12-08, section 6; migration 0360).

A new file whose identity a row under another path already holds (a hard link, a path the scan cannot tell is a
link) gets no second row: the existing row stays and the alias is recorded. A file that moved is no alias, and a
path that already had its row keeps it: existing rows are reported, never withdrawn.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from music_app.services import storage_devices
from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)


@pytest.fixture(autouse=True)
def _persistent_test_volume(monkeypatch):
    monkeypatch.setattr(storage_devices, "volume_supports_file_ids", lambda path, device: True)


def _with_identity(entry):
    volume, obj = storage_devices.file_identity(entry["path"], os.stat(entry["path"]))
    return {**entry, "file_volume_id": volume, "file_object_id": obj}


def _hard_link(fixture, entry, relative, **overrides):
    alias = fixture.entry(relative, **overrides)
    Path(alias["path"]).unlink()
    os.link(entry["path"], alias["path"])
    return _with_identity({**alias, "mtime": os.stat(alias["path"]).st_mtime, "size": os.stat(alias["path"]).st_size})


def _paths(fixture):
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        indexed = {row["private_path"] for row in connection.execute(
            "select private_path from library.local_track_files").fetchall()}
        prevented = {row["alias_path"]: row["kept"] for row in connection.execute(
            """select aliases.alias_path, files.private_path as kept from library.prevented_file_aliases aliases
               join library.local_track_files files on files.id = aliases.track_file_id""").fetchall()}
    return indexed, prevented


def _publish(fixture, *entries):
    fixture.adapter.save_snapshot(
        {entry["path"]: entry for entry in entries}, "watcher-repair", 1.0,
        observed_library_root_ids={root["id"] for root in fixture.roots},
    )


def test_live_a_new_path_of_an_indexed_file_gets_no_second_row_and_is_recorded(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    original = _with_identity(fixture.entry("Owner/Kept Album/song.flac", album="Kept Album"))
    fixture.seed(original)
    alias = _hard_link(fixture, original, "Owner/Linked Album/song.flac", album="Linked Album")

    _publish(fixture, original, alias)

    indexed, prevented = _paths(fixture)
    assert alias["path"] not in indexed and original["path"] in indexed
    assert prevented == {alias["path"]: original["path"]}


def test_live_two_new_paths_of_one_file_in_one_scan_index_it_once(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    first = _with_identity(fixture.entry("Owner/A Album/song.flac", album="A Album"))
    second = _hard_link(fixture, first, "Owner/B Album/song.flac", album="B Album")
    fixture.seed()

    _publish(fixture, first, second)

    indexed, prevented = _paths(fixture)
    assert first["path"] in indexed and second["path"] not in indexed
    assert prevented == {second["path"]: first["path"]}


def test_live_a_moved_file_is_indexed_at_its_new_path(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    before = _with_identity(fixture.entry("Owner/Old Album/song.flac", album="Old Album"))
    fixture.seed(before)
    moved_path = Path(before["path"]).parent.parent / "New Album" / "song.flac"
    moved_path.parent.mkdir(parents=True)
    os.replace(before["path"], moved_path)
    after = _with_identity({**before, "path": str(moved_path), "album": "New Album"})

    _publish(fixture, after)

    indexed, prevented = _paths(fixture)
    assert str(moved_path) in indexed
    assert prevented == {}


def test_live_rows_indexed_twice_before_this_change_stay(watcher_repair_inventory, monkeypatch):
    from music_app.services import scan_cache_persistence

    fixture = watcher_repair_inventory
    original = _with_identity(fixture.entry("Owner/Kept Album/song.flac", album="Kept Album"))
    alias = _hard_link(fixture, original, "Owner/Linked Album/song.flac", album="Linked Album")
    # As indexed before prevention existed: both rows.
    monkeypatch.setattr(scan_cache_persistence, "_withhold_file_aliases", lambda *_a, **_k: [])
    fixture.seed(original, alias)
    monkeypatch.undo()
    monkeypatch.setattr(storage_devices, "volume_supports_file_ids", lambda path, device: True)

    _publish(fixture, original, {**alias, "title": "Retagged"})

    indexed, prevented = _paths(fixture)
    assert {original["path"], alias["path"]} <= indexed, "an existing row is reported, never withdrawn"
    assert prevented == {}


def test_live_a_full_scan_that_no_longer_finds_an_alias_clears_its_record(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    original = _with_identity(fixture.entry("Owner/Kept Album/song.flac", album="Kept Album"))
    fixture.seed(original)
    alias = _hard_link(fixture, original, "Owner/Linked Album/song.flac", album="Linked Album")
    _publish(fixture, original, alias)
    Path(alias["path"]).unlink()

    _publish(fixture, original)

    assert _paths(fixture)[1] == {}


def test_live_a_file_reached_through_a_junction_onto_indexed_files_is_withheld(watcher_repair_inventory):
    """Owner 2026-12-08: the scan keeps following junctions (FTC-LIBROOTS-021); one onto files already indexed
    adds no second row and is reported."""
    from tests.py.test_library_root_identity_overlap import _link

    fixture = watcher_repair_inventory
    original = _with_identity(fixture.entry("Owner/Kept Album/song.flac", album="Kept Album"))
    fixture.seed(original)
    linked_folder = _link(Path(original["path"]).parent.parent / "Linked Album", Path(original["path"]).parent)
    through_link = _with_identity({**original, "path": str(linked_folder / "song.flac"), "album": "Linked Album"})

    _publish(fixture, original, through_link)

    indexed, prevented = _paths(fixture)
    assert through_link["path"] not in indexed and original["path"] in indexed
    assert prevented == {through_link["path"]: original["path"]}
