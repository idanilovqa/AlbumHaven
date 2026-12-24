"""The passes that hold one connection for minutes lease it from their own small pool, never a request's.

A lease held throughout keeps the start-up warm-up of its pool waiting its full limit, and the passes after it
cold. The Loose Tracks build and the relation journal's replay are such holders.
"""

from __future__ import annotations

from contextlib import contextmanager

import pytest
from psycopg_pool import PoolTimeout

from music_app.services import loose_track_store
from music_app.services import postgres_connections as pools

# The workload of the held passes' pool.
HELD_PASS_WORKLOAD = "maintenance"
_URL = "postgresql://held-pass-leases.invalid/album_haven"
_CONFIG = {"ALBUM_HAVEN_APP_DATABASE_URL": _URL}


class _Row(dict):
    def __missing__(self, key):
        return 0


class _Cursor:
    def __init__(self, row):
        self._row = row
        self.rowcount = 0

    def fetchone(self):
        return self._row

    def fetchall(self):
        return []


class _Connection:
    autocommit = False

    def __init__(self, record):
        self._record = record

    def execute(self, query, *_args, **_kwargs):
        text = str(query)
        self._record["statements"].append(text)
        if "pg_try_advisory_xact_lock" in text:
            return _Cursor({"held": False})  # another process builds: the build ends after its lock statement
        return _Cursor(_Row())

    def commit(self):
        pass

    def rollback(self):
        pass


class _Leases(list):
    unserved: frozenset = frozenset()


@pytest.fixture
def leases(monkeypatch):
    """Every pool lease taken, in order: its workload and the statements run on it."""
    taken = _Leases()

    @contextmanager
    def pooled_connection(database_url, *, workload="default", **options):
        if workload in taken.unserved:
            raise PoolTimeout("couldn't get a connection after 30.00 sec")
        lease = {"workload": workload, "statements": [], "purpose": None, "options": options}
        taken.append(lease)
        yield _Connection(lease)

    monkeypatch.setattr(pools, "pooled_connection", pooled_connection)
    return taken


def test_the_loose_tracks_build_holds_its_lock_on_a_held_pass_lease_and_reads_on_request_leases(leases):
    wait = loose_track_store.LooseTrackStoreOwner(dict(_CONFIG)).prepare_now()

    assert wait == loose_track_store._BUSY_RECHECK_SECONDS
    holding = [lease for lease in leases if any("pg_try_advisory_xact_lock" in text for text in lease["statements"])]
    assert [lease["workload"] for lease in holding] == [HELD_PASS_WORKLOAD]
    # Only the build's holder: its state read stays where it was.
    assert [lease["workload"] for lease in leases if lease not in holding] == ["default"]



def test_a_build_whose_lease_is_not_served_waits_for_its_retry_as_any_failed_preparation_does(leases):
    leases.unserved = frozenset({HELD_PASS_WORKLOAD})

    wait = loose_track_store.LooseTrackStoreOwner(dict(_CONFIG)).run_once()

    assert wait == loose_track_store.FAILED_BUILD_RETRY_SECONDS == 300
