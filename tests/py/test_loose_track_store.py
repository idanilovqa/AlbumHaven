"""Case 64: the Loose Tracks store's start-up owner builds without any read, retries a failed build on its own
timer, and touches no database while the store is ready."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from music_app.services import loose_track_store


class _Repository:
    def __init__(self, reads):
        self._inventory_repository = object()
        self._reads = reads

    def _owned_connection_context(self):
        raise AssertionError("only prepare() touches the database, and it is stubbed here")

    def build_library_loose_tracks_payload(self, **_kwargs):
        self._reads.append(True)


def _owner(monkeypatch, outcomes, reads, repositories):
    """An owner whose prepare() returns (or raises) each outcome in turn, and whose stop event records waits."""
    prepared, waits = [], []
    outcomes = iter(outcomes)

    def prepare(inventory, _connect):
        prepared.append(inventory)
        outcome = next(outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def repository():
        repositories.append(True)
        return _Repository(reads)

    monkeypatch.setattr(loose_track_store, "prepare", prepare)
    owner = loose_track_store.LooseTrackStoreOwner({}, repository_factory=repository)
    # wait() returns False: the timer ran out and the owner was not stopped.
    owner._stop = SimpleNamespace(wait=lambda seconds=None: waits.append(seconds) or False, set=lambda: None)
    return owner, prepared, waits


def test_a_fresh_store_is_prepared_at_start_without_any_read(monkeypatch):
    reads, repositories = [], []
    owner, prepared, _waits = _owner(monkeypatch, [None], reads, repositories)

    owner._run()

    assert len(prepared) == 1, "start-up preparation runs once, in the background owner"
    assert reads == [], "no read is needed for the store to become ready"


def test_a_ready_store_makes_no_database_call_while_idle(monkeypatch):
    """With the store ready, the owner keeps no timer that opens a connection: an idle hour makes 0 calls."""
    reads, repositories = [], []
    owner, prepared, waits = _owner(monkeypatch, [None], reads, repositories)

    owner._run()

    assert len(prepared) == 1 and len(repositories) == 1, "only the start-up pass touches the database"
    assert all(wait is None for wait in waits), "with nothing failed the owner only waits on its stop event"


def test_a_failed_build_is_retried_after_its_backoff_with_no_read(monkeypatch):
    reads, repositories = [], []
    owner, prepared, waits = _owner(monkeypatch, [RuntimeError("build failed"), None], reads, repositories)

    owner._run()

    assert waits[0] == loose_track_store.FAILED_BUILD_RETRY_SECONDS, "the retry time comes from its own prepare()"
    assert len(prepared) == 2, "the build is retried once its backoff has passed"
    assert reads == []


def test_a_failed_build_from_before_a_restart_is_retried_at_its_stored_time(monkeypatch):
    """prepare() returns how long a failed, not yet due build still waits; the owner waits exactly that."""
    reads, repositories = [], []
    owner, prepared, waits = _owner(monkeypatch, [120.0, None], reads, repositories)

    owner._run()

    assert waits[0] == 120.0 and len(prepared) == 2
    assert reads == []


def test_a_store_batch_refuses_to_load_candidates_without_its_callers_connection():
    """The loader leases its own connection when none is given: a store batch must never reach that."""
    import pytest

    loaded = []
    inventory = SimpleNamespace(load_non_album_candidates=lambda **options: loaded.append(options) or [])

    with pytest.raises(TypeError, match="connection"):
        loose_track_store._load_candidates(inventory, None, [1])
    assert loaded == [], "no candidates load without the caller's connection"


def test_a_second_preparation_in_the_process_returns_at_once_without_any_database_call():
    """The queued drain shares one prewarm worker with rules and duplicate identities: it never waits for a build."""
    def connect():
        raise AssertionError("a busy preparation opens no connection")

    assert loose_track_store._PREPARE_LOCK.acquire(blocking=False)
    try:
        assert loose_track_store.prepare(object(), connect) == loose_track_store._BUSY_RECHECK_SECONDS
    finally:
        loose_track_store._PREPARE_LOCK.release()


def test_a_build_another_process_holds_is_not_taken_for_an_interrupted_one(monkeypatch):
    statements = []

    class _Owner:
        def execute(self, statement, *_args):
            statements.append(statement)
            return SimpleNamespace(fetchone=lambda: {"held": False})

    class _Connect:
        def __enter__(self):
            return _Owner()

        def __exit__(self, *_exc):
            return False

    monkeypatch.setattr(loose_track_store, "_build_rows", lambda *_args, **_kwargs: pytest.fail("built twice"))

    assert loose_track_store.build(object(), _Connect) is None
    assert statements == [loose_track_store._BUILD_LOCK_SQL]


def test_a_drain_never_runs_beside_a_build_whose_sweep_could_delete_its_rows():
    """PR #159 review M12: a drain (from any instance) claims marks only while it holds the build key shared, so
    a running build's `updated_at < build_started` sweep can never remove rows that drain wrote."""
    from types import SimpleNamespace

    from music_app.services import loose_track_store

    statements = []

    class Connection:
        def execute(self, sql, params=None):
            statements.append(" ".join(sql.split()))
            return SimpleNamespace(fetchall=lambda: [])  # a build holds the key: no mark is claimed

    inventory = SimpleNamespace()
    assert loose_track_store.drain(inventory, Connection()) == 0
    assert len(statements) == 1, "nothing is loaded or written while the build holds the key"
    assert ("pg_try_advisory_xact_lock_shared(hashtextextended('album-haven.loose-track-store.build', 0))"
            in statements[0])
    assert "pg_try_advisory_xact_lock(hashtextextended('album-haven.loose-track-store.build', 0))" in (
        loose_track_store._BUILD_LOCK_SQL)


def _candidate(path, *, artist="Artist", title="Title", year=None, exception=None, collection=None, album="",
               root_id=1, category="main_library", duration=180.0):
    return {
        "private_path": path, "root_id": root_id, "raw_file_artist": artist, "raw_file_album_artist": artist,
        "raw_file_album": album, "raw_file_title": title, "duration_seconds": duration,
        "library_root_category": category,
        "file_entry": {"year": year, "exception_type": exception, "custom_collection_name": collection},
    }


def test_list_keys_order_listed_files_by_section_then_artist_year_and_title():
    """Paging (owner, 2026-12-08): a track's list key places it as the page shows it: sections first (Non-album
    rarity, Interviews, other exceptions and each custom collection by name, then none), then artist, year (none
    last) and title, case folded. A file the list never shows has no key and counts nothing."""
    files = {
        "other": _candidate("/m/a.flac", artist="aardvark"),
        "rarity late": _candidate("/m/b.flac", artist="Zed", exception="Non-album rarity", year=1999),
        "rarity early": _candidate("/m/c.flac", artist="zed", exception="non album rarity", year=1990),
        "rarity no year": _candidate("/m/d.flac", artist="Zed", exception="Non-album rarity"),
        "interview": _candidate("/m/e.flac", artist="Aa", exception="Interview"),
        "collection b": _candidate("/m/f.flac", exception="Custom Collection", collection="Beta"),
        "collection a": _candidate("/m/g.flac", exception="Custom Collection", collection="alpha"),
    }
    keys = {name: loose_track_store._list_fields([file])[0] for name, file in files.items()}
    assert sorted(keys, key=keys.get) == [
        "rarity early", "rarity late", "rarity no year", "interview", "collection a", "collection b", "other",
    ]
    album_track = _candidate("/m/h.flac", album="A Real Album")
    assert loose_track_store._list_fields([album_track]) == (None, [])
    assert "_list_key" not in album_track


def test_a_tracks_key_is_its_first_listed_file_and_its_tally_counts_each_listed_file():
    late = _candidate("/m/2.flac", title="Zulu", root_id=2, category="hoard", duration=60.0)
    early = _candidate("/m/1.flac", title="Alpha", exception="Custom Collection", collection="Mix")
    hidden = _candidate("/m/3.flac", album="A Real Album")
    key, tally = loose_track_store._list_fields([late, early, hidden])

    assert key == early["_list_key"] < late["_list_key"]
    assert tally == [
        {"root_id": 2, "library_category": "hoard", "exception_type": "", "collection_name": "",
         "duration_seconds": 60.0},
        {"root_id": 1, "library_category": "main_library", "exception_type": "Custom Collection",
         "collection_name": "Mix", "duration_seconds": 180.0},
    ]


def test_a_page_cursor_round_trips_and_a_foreign_one_reads_from_the_start():
    cursor = loose_track_store.encode_cursor(("0\x01non-album rarity\x01\x01zed", 42))
    assert loose_track_store.decode_cursor(cursor) == ("0\x01non-album rarity\x01\x01zed", 42)
    for foreign in ("", None, "not-base64!", loose_track_store.encode_cursor(("key", 1))[:-4], "WzEsMl0="):
        assert loose_track_store.decode_cursor(foreign) is None
