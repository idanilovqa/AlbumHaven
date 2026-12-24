"""The passes that hold one connection for minutes lease it from their own small pool, never a request's.

A lease held throughout keeps the start-up warm-up of its pool waiting its full limit, and the passes after it
cold. The Loose Tracks build and the relation journal's replay are such holders.
"""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from psycopg_pool import PoolTimeout

from music_app.services import cache
from music_app.services import gallery_projection_postgres as gallery
from music_app.services import loose_track_store
from music_app.services import postgres_connections as pools
from music_app.services import scan_cache_persistence as persistence
from music_app.services import scoped_relation_projection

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


@pytest.fixture
def replay(monkeypatch, leases):
    """The journal replay as its one long lease, and the connector the gallery catch-up was started with."""
    seen = SimpleNamespace(catch_up_connectors=[])

    def ensure_pending(config, *, connect=None, **_options):
        with connect(config["ALBUM_HAVEN_APP_DATABASE_URL"]) as connection:
            connection._record["purpose"] = "replay"
        return {"initialized": True, "updated": False}

    monkeypatch.setattr(scoped_relation_projection, "ensure_pending_relation_projection_ready", ensure_pending)
    monkeypatch.setattr(
        gallery, "start_queued_gallery_catch_up",
        lambda config, connect=None: seen.catch_up_connectors.append(connect),
    )
    monkeypatch.setattr(gallery, "_queue", lambda config, key, action, **_options: action())
    monkeypatch.setattr("music_app.services.tag_edit_catch_up.retry_waiting_catch_ups", lambda: None)
    return seen


def _workloads(leases, purpose):
    return [lease["workload"] for lease in leases if lease["purpose"] == purpose]


def test_a_quick_scans_end_replays_the_journal_on_a_held_pass_lease(leases, replay):
    """The replay runs after the scan's publication committed and its lease was returned. If it raises, for any
    reason, the scan is recorded as failed and its CUE reconcile, gallery refresh and cover refresh are skipped;
    the published files and the journal stay, and a later drain publishes those albums. Hence its lease waits
    far longer than any holder is known to hold, so a lease wait is never that reason."""
    adapter = persistence.PostgresScanCacheAdapter(dict(_CONFIG))

    adapter.finish_quick_scan(
        missing_paths=set(), root_identity="roots", last_scan=1.0, observed_library_root_ids=set(),
        unreachable_scope={}, publication_commit_guard=lambda commit: commit(),
    )

    assert _workloads(leases, "replay") == [HELD_PASS_WORKLOAD]
    assert [lease["options"] for lease in leases if lease["purpose"] == "replay"] == [
        {"checkout_timeout_seconds": persistence.REPLAY_LEASE_WAIT_SECONDS},
    ]
    assert persistence.REPLAY_LEASE_WAIT_SECONDS >= 4 * 398  # four times the longest replay measured
    # The publication before it and the artist count after it stay on the adapter's own leases.
    assert set(_workloads(leases, None)) == {"default"}
    assert replay.catch_up_connectors == [adapter._connect]


def test_a_saves_queued_drain_replays_the_journal_on_a_held_pass_lease(leases, replay, monkeypatch):
    adapter = persistence.PostgresScanCacheAdapter(dict(_CONFIG))
    monkeypatch.setattr(adapter, "_persist_structural_tag_edit_transaction", lambda **_options: {})

    adapter.persist_structural_tag_edit(
        changed_paths=(), previous_file_entries={}, updated_file_entries={}, changed_field_names=(),
    )

    assert _workloads(leases, "replay") == [HELD_PASS_WORKLOAD]
    assert replay.catch_up_connectors == [adapter._connect]


def test_the_drain_after_deferred_missing_marks_replays_the_journal_on_a_held_pass_lease(leases, replay):
    adapter = persistence.PostgresScanCacheAdapter(dict(_CONFIG))

    adapter._after_deferred_missing_marks(None)(SimpleNamespace(track_paths=()))

    assert _workloads(leases, "replay") == [HELD_PASS_WORKLOAD]
    assert replay.catch_up_connectors == [adapter._connect]


def test_an_injected_connector_is_the_replays_connector_as_it_is(leases, replay, monkeypatch):
    opened = []

    @contextmanager
    def injected(database_url):
        lease = {"workload": "injected", "statements": [], "purpose": None, "options": {}}
        opened.append(lease)
        yield _Connection(lease)

    adapter = persistence.PostgresScanCacheAdapter(dict(_CONFIG), connect=injected)
    monkeypatch.setattr(adapter, "_persist_structural_tag_edit_transaction", lambda **_options: {})

    adapter.persist_structural_tag_edit(
        changed_paths=(), previous_file_entries={}, updated_file_entries={}, changed_field_names=(),
    )

    assert _workloads(opened, "replay") == ["injected"]
    assert leases == []
    assert replay.catch_up_connectors == [injected]


def test_a_cache_updates_queued_drain_replays_the_journal_on_a_held_pass_lease(leases, replay, monkeypatch):
    adapter = persistence.PostgresScanCacheAdapter(dict(_CONFIG))
    monkeypatch.setattr(adapter, "persist_targeted_inventory_mutation", lambda **_options: {})
    monkeypatch.setattr(cache, "_select_runtime_scan_cache_adapter", lambda config: adapter)
    monkeypatch.setattr(cache, "_publication_root_id", lambda config, file_cache: "root")
    monkeypatch.setattr(adapter, "load_file_entries", lambda paths: {})
    monkeypatch.setattr(cache, "_rebase_non_cover_cache_entry_changes", lambda **options: options["latest_file_cache"])
    update = SimpleNamespace(
        changed_entries={"/library/album/track.flac": {}}, before_commit=None, baseline_file_cache=None,
    )

    cache._persist_cache_updates(dict(_CONFIG), [update])

    assert _workloads(leases, "replay") == [HELD_PASS_WORKLOAD]
    assert replay.catch_up_connectors == [adapter._connect]
