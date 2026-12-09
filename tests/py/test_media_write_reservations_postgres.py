"""Media-write reservations in real Postgres, step 3 (design 2026-12-08, migration 0359).

An uncontended reservation is one statement that also adds the stored identity keys; overlapping reservations
are granted in submission order while disjoint ones pass; a holder that dies, in this process or another, blocks
no one; and the advisory locks serialize two grants even when they raced.
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from music_app.services import media_write_reservations as reservations
from music_app.services import storage_devices
from music_app.services.file_lock_keys import path_lock_key
from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)


@pytest.fixture(autouse=True)
def _persistent_test_volume(monkeypatch):
    monkeypatch.setattr(storage_devices, "volume_supports_file_ids", lambda path, device: True)


@pytest.fixture
def queue(watcher_repair_inventory):
    return watcher_repair_inventory, reservations.MediaWriteReservations(watcher_repair_inventory.runtime_url)


def _rows(fixture):
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        return connection.execute(
            "select ticket, resource_keys, granted_at is not null as granted from library.media_write_reservations"
            " order by ticket"
        ).fetchall()


def _advisory_locks(fixture) -> int:
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        return connection.execute(
            "select count(*) as held from pg_locks where locktype = 'advisory' and granted"
        ).fetchone()["held"]


def _count_statements(monkeypatch):
    executed: list[str] = []
    real_session = reservations.session_connection

    class Counting:
        def __init__(self, lease):
            object.__setattr__(self, "_lease", lease)

        def __getattr__(self, name):
            return getattr(self._lease, name)

        def __setattr__(self, name, value):
            setattr(self._lease, name, value)

        def __enter__(self):
            self._lease.__enter__()
            return self

        def __exit__(self, *exc):
            return self._lease.__exit__(*exc)

        def execute(self, sql, params=None):
            executed.append(" ".join(sql.split())[:40])
            return self._lease.execute(sql, params)

    monkeypatch.setattr(reservations, "session_connection", lambda url: Counting(real_session(url)))
    return executed


def _identified_entries(fixture, count):
    entries = [fixture.entry(f"Owner/Locked Album/{index:03d}.flac") for index in range(count)]
    for entry in entries:
        stat = os.stat(entry["path"])
        entry["file_volume_id"], entry["file_object_id"] = storage_devices.file_identity(entry["path"], stat)
    fixture.seed(*entries)
    return entries


@pytest.mark.parametrize("cardinality", [2, 500])
def test_live_an_uncontended_reservation_is_one_statement_with_the_stored_identity_keys(
    queue, monkeypatch, cardinality,
):
    fixture, media_writes = queue
    entries = _identified_entries(fixture, cardinality)
    executed = _count_statements(monkeypatch)
    keys = {"album:owner::locked album", *(path_lock_key(entry["path"]) for entry in entries)}

    held = media_writes.acquire(keys)
    try:
        assert len(executed) == 1
        identity_keys = {f"file:{entry['file_volume_id']}:{entry['file_object_id']}" for entry in entries}
        assert held.resource_keys == keys | identity_keys
        assert _advisory_locks(fixture) == len(held.resource_keys)
        assert held.stored_identity(entries[0]["path"]) == (entries[0]["file_volume_id"], entries[0]["file_object_id"])
    finally:
        held.release()
    assert len(executed) == 1, "release closes the session lease; it runs no statement"
    assert _advisory_locks(fixture) == 0


def test_live_two_indexed_paths_of_one_file_wait_for_each_other(queue):
    fixture, media_writes = queue
    target = fixture.entry("Owner/Target Album/song.flac")
    alias = dict(fixture.entry("Owner/Alias Album/song.flac"))
    stat = os.stat(target["path"])
    identity = storage_devices.file_identity(target["path"], stat)
    target["file_volume_id"], target["file_object_id"] = identity
    fixture.seed(target, alias)
    # A double row indexed before the scan prevented aliases (a new scan withholds it): set its identity directly.
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        connection.execute(
            "update library.local_track_files set file_volume_id = %s, file_object_id = %s where private_path = %s",
            (*identity, alias["path"]),
        )
        connection.commit()

    held = media_writes.acquire({path_lock_key(target["path"])})
    cancel = threading.Event()
    result: list[object] = []
    waiter = threading.Thread(target=lambda: result.append(
        media_writes.acquire({path_lock_key(alias["path"])}, cancel_event=cancel)))
    waiter.start()
    time.sleep(0.5)
    assert result == [], "the alias shares the file's identity key"
    cancel.set()
    waiter.join(5)
    held.release()
    assert result == [None]
    assert [row["granted"] for row in _rows(fixture)] in ([], [True]), "the cancelled waiter withdrew its row"


def test_live_overlapping_reservations_keep_submission_order_and_disjoint_ones_pass(queue):
    fixture, media_writes = queue
    first = media_writes.acquire({"album:a"})
    order: list[str] = []
    grants: dict[str, object] = {}

    def wait(name, keys):
        grants[name] = media_writes.acquire(keys)
        order.append(name)

    second = threading.Thread(target=wait, args=("second", {"album:a", "album:b"}))
    second.start()
    time.sleep(0.3)
    third = threading.Thread(target=wait, args=("third", {"album:b"}))
    third.start()
    time.sleep(0.3)
    disjoint = media_writes.acquire({"album:c"})
    assert order == [], "the third waits behind the earlier overlapping second, not only behind holders"
    disjoint.release()

    first.release()
    second.join(5)
    assert order == ["second"]
    time.sleep(0.3)
    assert order == ["second"]
    grants["second"].release()
    third.join(5)
    assert order == ["second", "third"]
    grants["third"].release()


def test_live_a_holder_whose_connection_ended_blocks_no_one(queue):
    fixture, media_writes = queue
    crashed = media_writes.acquire({"album:crash"})
    # The process died without releasing: its session connection ends, the row stays behind.
    crashed._lease.__exit__(None, None, None)
    assert len(_rows(fixture)) == 1

    started = time.monotonic()
    held = media_writes.acquire({"album:crash"})
    assert time.monotonic() - started < 5
    held.release()
    assert all(row["granted"] for row in _rows(fixture)), "the dead holder's row was pruned or is the live one"


_OTHER_PROCESS = """
import sys, time
from music_app.services.media_write_reservations import MediaWriteReservations
held = MediaWriteReservations(sys.argv[1]).acquire({"album:shared"})
print("held", flush=True)
time.sleep(float(sys.argv[2]))
held.release()
"""


def test_live_a_reservation_held_by_another_process_holds_here_until_it_releases(queue):
    fixture, media_writes = queue
    other = subprocess.Popen(
        [sys.executable, "-c", _OTHER_PROCESS, fixture.runtime_url, "1.5"],
        stdout=subprocess.PIPE, text=True, cwd=str(Path(__file__).resolve().parents[2]),
    )
    try:
        assert other.stdout.readline().strip() == "held"
        started = time.monotonic()
        held = media_writes.acquire({"album:shared", "album:mine"})
        waited = time.monotonic() - started
        held.release()
        assert waited >= 0.5, "the other process's reservation held this one"
    finally:
        other.wait(15)
    assert other.returncode == 0


def test_live_raced_grants_still_never_hold_one_key_together(queue):
    fixture, media_writes = queue
    holders = 0
    most = 0
    guard = threading.Lock()

    def write():
        nonlocal holders, most
        held = media_writes.acquire({"album:race"})
        with guard:
            holders += 1
            most = max(most, holders)
        time.sleep(0.05)
        with guard:
            holders -= 1
        held.release()

    threads = [threading.Thread(target=write) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)
    assert most == 1


def test_live_a_cancelled_async_waiter_withdraws_and_keeps_the_queue_in_order(queue):
    fixture, media_writes = queue
    blocker = media_writes.acquire({"album:shared"})

    async def scenario():
        first = asyncio.create_task(media_writes.acquire_async({"album:shared", "album:first"}))
        second = asyncio.create_task(media_writes.acquire_async({"album:shared", "album:second"}))
        for _attempt in range(200):
            if len(_rows(fixture)) == 3:
                break
            await asyncio.sleep(0.01)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert len(_rows(fixture)) == 2, "the cancelled waiter withdrew its row"
        await asyncio.to_thread(blocker.release)
        granted = await asyncio.wait_for(second, timeout=5)
        granted.release()

    asyncio.run(scenario())
