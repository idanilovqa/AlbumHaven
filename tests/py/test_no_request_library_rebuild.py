"""A request never starts a whole-library rebuild (owner rule: lists and quick loads read the persisted,
incrementally kept store; only start-up preparation, a one-time backfill with visible progress or an
owner-started rebuild may compute the whole library).

Each test drives the request-side code and fails if it reaches the whole-library work: the loose-track
loader run over the whole library, the Loose Tracks store build, or the whole-library gallery refresh.
"""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace

import threading

import pytest

from music_app.services import library_browse_postgres as browse
from music_app.services import loose_track_store

STORED = [{"track_id": 7, "track_file_id": 70, "private_path": "Loose/one.flac", "track_title": "One"}]


def _refuse_whole_library_loader(**options):
    raise AssertionError(f"a request ran the loose-track loader over the whole library: {sorted(options)}")


@pytest.fixture
def repository(monkeypatch):
    repository = browse.PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://no-rebuild"})
    connection = object()

    @contextmanager
    def lease():
        yield connection

    monkeypatch.setattr(repository, "_browse_connection_context", lease)
    monkeypatch.setattr(repository._inventory_repository, "load_non_album_candidates", _refuse_whole_library_loader)
    monkeypatch.setattr(repository, "_load_relation_alias_maps", lambda **_: {
        "alias_to_canonical": {}, "canonical_to_aliases": {},
    })
    monkeypatch.setattr(repository, "_load_keyed_alias_maps", lambda _query="", **_: {
        "alias_to_canonical": {}, "canonical_to_aliases": {},
    })
    monkeypatch.setattr(browse, "_non_album_entries_from_inventory_candidates", lambda rows, **_: list(rows))
    monkeypatch.setattr(repository, "queue_utility_projection_prewarm", lambda kind: None)
    monkeypatch.setattr(loose_track_store, "marked_track_ids", lambda _connection, **_: [])
    monkeypatch.setattr(loose_track_store, "read_candidates", lambda _connection, **_: list(STORED))
    monkeypatch.setattr(loose_track_store, "read_scoped_candidates", lambda _connection, _keys, **_: list(STORED))
    repository.test_connection = connection
    return repository


def _store(monkeypatch, *, ready: bool):
    state = {"status": "ready" if ready else "building", "builder_version": loose_track_store.BUILDER_VERSION}
    monkeypatch.setattr(loose_track_store, "load_state", lambda _connection: state)


@pytest.mark.parametrize("connection_given", [True, False])
@pytest.mark.parametrize("include_library_wide", [False, True])
def test_library_wide_loose_tracks_read_the_store(repository, monkeypatch, connection_given, include_library_wide):
    """The root gallery's first page, the album browse payload and a library-wide search read the store."""
    _store(monkeypatch, ready=True)

    entries = repository._load_non_album_entries(
        view_state={}, alias_to_canonical={}, canonical_to_aliases={},
        visible_artist_names=["Artist"] if include_library_wide else (),
        include_library_wide=include_library_wide,
        connection=repository.test_connection if connection_given else None,
    )

    assert entries == STORED


@pytest.mark.parametrize("visible_artist_names", [(), ("Artist",)])
def test_loose_tracks_while_the_store_prepares_are_empty_never_computed(repository, monkeypatch, visible_artist_names):
    """Without a ready store a request shows no loose tracks; the store's owner prepares them."""
    _store(monkeypatch, ready=False)

    assert repository._load_non_album_entries(
        view_state={}, alias_to_canonical={}, canonical_to_aliases={},
        visible_artist_names=visible_artist_names, connection=repository.test_connection,
    ) == []


def test_loose_group_album_details_read_the_store(repository, monkeypatch):
    _store(monkeypatch, ready=True)
    monkeypatch.setattr(browse, "build_non_album_album_groups", lambda entries: [
        {"albums": [{"key": "non-album::Loose", "tracks": entries}]},
    ])
    import music_app.services.album_details as album_details

    monkeypatch.setattr(album_details, "_attach_album_detail_track_rows", lambda album, **_: album)

    detail = repository.build_non_album_detail_payload("non-album::Loose")

    assert detail["tracks"] == STORED


def test_loose_group_album_details_while_the_store_prepares_are_absent(repository, monkeypatch):
    _store(monkeypatch, ready=False)

    assert repository.build_non_album_detail_payload("non-album::Loose") is None


@pytest.mark.parametrize("state", [
    None,
    {"status": "ready", "builder_version": loose_track_store.BUILDER_VERSION - 1},
    {"status": "building", "builder_version": loose_track_store.BUILDER_VERSION},
    {"status": "failed", "builder_version": loose_track_store.BUILDER_VERSION, "retry_after": None},
])
def test_a_request_queued_loose_track_drain_never_builds_the_store(monkeypatch, state):
    """A read that finds waiting marks queues the background drain; that drain never builds the store, which
    only the start-up owner (LooseTrackStoreOwner) does."""
    monkeypatch.setattr(loose_track_store, "load_state", lambda _connection: state)
    monkeypatch.setattr(loose_track_store, "build", lambda *_args, **_kwargs: pytest.fail("a request built the store"))
    monkeypatch.setattr(loose_track_store, "drain", lambda *_args, **_kwargs: 0)
    repository = browse.PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://no-rebuild"})

    @contextmanager
    def owned():
        yield SimpleNamespace(commit=lambda: None)

    monkeypatch.setattr(repository, "_owned_connection_context", owned)
    cache_key = repository._utility_projection_cache_key("loose-tracks")

    repository._run_utility_projection_prewarm("loose-tracks", cache_key, 0)


def test_a_request_queued_drain_drains_a_ready_store(monkeypatch):
    drained = iter([3, 0])
    calls = []
    # A start-up owner thread another test left preparing would hold the process-wide lock, and the drain
    # rightly steps aside for it; this test owns its own.
    monkeypatch.setattr(loose_track_store, "_PREPARE_LOCK", threading.Lock())
    monkeypatch.setattr(loose_track_store, "load_state", lambda _connection: {
        "status": "ready", "builder_version": loose_track_store.BUILDER_VERSION,
    })
    monkeypatch.setattr(loose_track_store, "drain", lambda *_args, **_kwargs: calls.append(1) or next(drained))
    repository = browse.PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://no-rebuild"})

    @contextmanager
    def owned():
        yield SimpleNamespace(commit=lambda: None)

    monkeypatch.setattr(repository, "_owned_connection_context", owned)

    repository._run_utility_projection_prewarm("loose-tracks", repository._utility_projection_cache_key("loose-tracks"), 0)

    assert len(calls) == 2


def test_the_default_gallerys_card_read_evaluates_no_marked_album(monkeypatch):
    """The paged root gallery reads stored duplicate results only: a marked album is the background pass's,
    never evaluated (and written) on the gallery read, which only hands the marks over."""
    from music_app.services import problematic_index

    repository = SimpleNamespace(_database_url="postgresql://no-rebuild-cards")
    monkeypatch.setattr(problematic_index, "_available", lambda _repository: True)
    monkeypatch.setattr(problematic_index, "_DUPLICATES_READY", {repository._database_url})
    monkeypatch.setattr(problematic_index, "refresh", lambda *_a, **_k: pytest.fail("a gallery read evaluated marks"))
    monkeypatch.setattr(problematic_index, "_queue_waiting_marks", lambda *_a: pytest.fail("checked marks twice"))

    assert problematic_index.duplicate_results_readable(repository, evaluate=False) is True
