"""Stored file identity in real Postgres, step 1 (design 2026-12-08, migration 0358).

The scan and watcher write the identity their metadata read found, keep a stored identity when a row is
written from the index without one, and the one-time backfill stats the rest in primary-key batches with a
bounded statement count per batch, skipping files changed on disk, until its completion marker.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from music_app.services import file_identity_backfill as backfill
from music_app.services import storage_devices
from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)


@pytest.fixture(autouse=True)
def _persistent_test_volume(monkeypatch, tmp_path):
    probe = tmp_path / "probe"
    probe.write_bytes(b"x")
    if probe.stat().st_ino == 0:
        pytest.skip("The test filesystem reports no file index.")
    monkeypatch.setattr(storage_devices, "volume_supports_file_ids", lambda path, device: True)


def _stored(fixture):
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        rows = connection.execute(
            """select private_path, file_volume_id, file_object_id, file_identity_checked_at
               from library.local_track_files order by private_path"""
        ).fetchall()
    return {
        Path(row["private_path"]).name: (
            (int(row["file_volume_id"]), int(row["file_object_id"])) if row["file_object_id"] is not None else None,
            row["file_identity_checked_at"],
        )
        for row in rows
    }


def _identity(path) -> tuple[int, int]:
    return storage_devices.file_identity(path, os.stat(path))


def _read_entry(fixture, relative):
    entry = fixture.entry(relative)
    identity = _identity(entry["path"])
    return {**entry, "file_volume_id": identity[0], "file_object_id": identity[1]}


def test_live_the_scan_stores_the_identity_its_read_found_and_keeps_it_on_index_rewrites(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    read = _read_entry(fixture, "Owner/Identity Album/01 Read.flac")
    unread = fixture.entry("Owner/Identity Album/02 Unread.flac")
    fixture.seed(read, unread)

    stored = _stored(fixture)
    assert stored["01 Read.flac"][0] == _identity(read["path"])
    assert stored["01 Read.flac"][1] is not None
    assert stored["02 Unread.flac"] == (None, None)

    # A full scan of the unchanged file hydrates its entry from the index: no identity, nothing cleared.
    fixture.adapter.save_snapshot(
        {read["path"]: {key: value for key, value in read.items() if not key.startswith("file_")},
         unread["path"]: unread},
        "watcher-repair", 1.0, observed_library_root_ids={root["id"] for root in fixture.roots},
    )
    assert _stored(fixture)["01 Read.flac"][0] == _identity(read["path"])


def test_live_a_changed_identity_is_written_even_when_nothing_else_changed(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    read = _read_entry(fixture, "Owner/Identity Album/01 Read.flac")
    fixture.seed(read)
    replaced = {**read, "file_object_id": read["file_object_id"] + 1}
    fixture.adapter.save_snapshot(
        {read["path"]: replaced}, "watcher-repair", 1.0,
        observed_library_root_ids={root["id"] for root in fixture.roots},
    )
    assert _stored(fixture)["01 Read.flac"][0] == (read["file_volume_id"], read["file_object_id"] + 1)


class _CountingConnection:
    def __init__(self, connection):
        self._connection = connection
        self.statements = 0

    def execute(self, *args, **kwargs):
        self.statements += 1
        return self._connection.execute(*args, **kwargs)

    def commit(self):
        return self._connection.commit()

    def rollback(self):
        return self._connection.rollback()


@pytest.mark.parametrize("cardinality", [3, backfill.BATCH_SIZE])
def test_live_the_backfill_stores_each_identity_with_bounded_statements_per_batch(
    watcher_repair_inventory, cardinality,
):
    fixture = watcher_repair_inventory
    entries = [fixture.entry(f"Owner/Backfill Album/{index:04d}.flac") for index in range(cardinality)]
    fixture.seed(*entries)
    changed = Path(entries[0]["path"])
    changed.write_bytes(b"changed on disk since it was indexed")
    os.utime(changed, (os.stat(changed).st_atime, os.stat(changed).st_mtime + 5))
    gone = Path(entries[1]["path"])
    gone.unlink()

    with isolatedPostgres._connect(fixture.runtime_url) as raw:
        connection = _CountingConnection(raw)
        library_id = backfill.library_id(raw)
        state = backfill.start(raw, library_id)
        assert state["total"] == cardinality
        assert backfill.progress_fields(state) == {
            "file_identity_backfill_in_progress": True,
            "file_identity_backfill_checked": 0,
            "file_identity_backfill_total": cardinality,
        }
        assert backfill.run_batch(connection, library_id, state) is False
        # One read, one write and one cursor update per batch, whatever its size.
        assert connection.statements == 3
        state = backfill.read_state(raw, library_id)
        assert (state["checked"], state["identified"]) == (cardinality, cardinality - 2)
        assert backfill.run_batch(raw, library_id, state) is True
        assert backfill.read_state(raw, library_id)["status"] == "completed"
        assert backfill.start(raw, library_id) is None, "a completed pass never runs again"

    stored = _stored(fixture)
    assert stored[changed.name] == (None, None), "a file changed on disk waits for the watcher's re-read"
    assert stored[gone.name] == (None, None)
    for entry in entries[2:]:
        name = Path(entry["path"]).name
        assert stored[name][0] == _identity(entry["path"])
        assert stored[name][1] is not None


def test_live_the_backfill_leaves_files_on_volumes_without_file_ids_unknown(watcher_repair_inventory, monkeypatch):
    fixture = watcher_repair_inventory
    entry = fixture.entry("Owner/Removable Album/01.flac")
    fixture.seed(entry)
    monkeypatch.setattr(storage_devices, "volume_supports_file_ids", lambda path, device: False)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        library_id = backfill.library_id(connection)
        state = backfill.start(connection, library_id)
        assert backfill.run_batch(connection, library_id, state) is False
        state = backfill.read_state(connection, library_id)
        assert (state["checked"], state["identified"]) == (1, 0)
        assert backfill.run_batch(connection, library_id, state) is True
    assert _stored(fixture)["01.flac"] == (None, None)


def test_live_the_backfill_never_overwrites_an_identity_the_scan_wrote_meanwhile(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    entry = fixture.entry("Owner/Race Album/01.flac")
    fixture.seed(entry)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        library_id = backfill.library_id(connection)
        state = backfill.start(connection, library_id)

        def scan_wrote_first(row):
            fixture.seed({**entry, "file_volume_id": 11, "file_object_id": 22}, startup_baseline=False)
            return (33, 44)

        assert backfill.run_batch(connection, library_id, state, check=scan_wrote_first) is False
    assert _stored(fixture)["01.flac"][0] == (11, 22)
