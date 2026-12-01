"""Gallery requests defer unavailable persisted views without scanning inventory."""
from types import SimpleNamespace

import pytest

from music_app.services import gallery_projection_postgres as gallery
from music_app.services import library_browse_postgres as browse
from tests.py.test_library_browse_postgres import _EmptyAlbumRatingsService


@pytest.mark.parametrize("params", [{"gallery_page_size": "8"}, {"gallery_page_size": "50", "category": "hoard"}])
def test_pending_gallery_queues_exact_scope_without_membership_work(monkeypatch, params):
    calls, queued = [], []

    class Connection:
        def execute(self, sql, _params=None):
            assert sql.startswith("SET TRANSACTION")
            calls.append("snapshot")

        def rollback(self):
            calls.append("rollback")

        def close(self):
            calls.append("close")

    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "owned-gallery-pending"}
    repository = browse.PostgresLibraryBrowseRepository(
        config, connect=lambda _: Connection(), album_ratings_service=_EmptyAlbumRatingsService())
    monkeypatch.setattr(gallery, "gallery_projection_context", lambda _: {"library_id": 1, "generation": 2})
    monkeypatch.setattr(gallery, "load_gallery_projection_page", lambda *_a, **_k: None)
    monkeypatch.setattr(gallery, "_schedule_gallery_projection_refresh",
                        lambda current, **kwargs: queued.append((current, kwargs)))
    monkeypatch.setattr(repository, "_load_relation_alias_maps",
                        lambda **_: pytest.fail("pending request expanded aliases"))
    monkeypatch.setattr(repository._inventory_repository, "load_support_state",
                        lambda **_: pytest.fail("pending request read support inventory"))
    with pytest.raises(browse.GalleryProjectionPending):
        repository.build_root_startup_preview_payload(query_params=params)
    assert calls == ["snapshot", "rollback", "close"]
    if "category" not in params:
        # 6.5 (option 1): a common scope is built by startup, scans, the watcher and tag saves, never a request.
        assert queued == [], "a request never schedules a common scope"
        return
    # A custom scope has no other owner: its first build is queued for that scope alone.
    assert len(queued) == 1
    assert queued[0][0] is config
    assert queued[0][1]["view_state"] == browse._root_sidebar_view_state(params)


def test_stale_gallery_serves_immediately_and_leaves_its_refresh_to_the_owners(monkeypatch):
    calls, queued = [], []
    params = {"gallery_page_size": "8"}

    class Cursor:
        def __init__(self, rows=None):
            self.rows = list(rows or [])

        def fetchone(self):
            return self.rows[0] if self.rows else None

        def fetchall(self):
            return list(self.rows)

    class Connection:
        def execute(self, sql, _params=None):
            calls.append(sql)
            if sql.startswith("SET TRANSACTION"):
                return Cursor()
            if sql == browse._relation_alias_maps_sql():
                return Cursor([{"alias_to_canonical": {}, "canonical_to_aliases": {}}])
            raise AssertionError(sql)

        def rollback(self):
            calls.append("rollback")

        def close(self):
            calls.append("close")

    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "owned-stale-gallery"}
    repository = browse.PostgresLibraryBrowseRepository(
        config,
        connect=lambda _: Connection(),
        album_ratings_service=_EmptyAlbumRatingsService(),
    )
    monkeypatch.setattr(
        gallery,
        "gallery_projection_context",
        lambda _: {"library_id": 1, "generation": 3},
    )

    def load_stale(_connection, _state, _params, **kwargs):
        assert kwargs["allow_stale"] is True
        metadata = browse._root_gallery_page_metadata(
            "stale-revision", 0, 8, 0, 0,
        )
        metadata.update(
            projection_stale=True,
            source_generation=2,
        )
        return [], [], 0, metadata

    monkeypatch.setattr(gallery, "load_gallery_projection_page", load_stale)
    monkeypatch.setattr(
        gallery,
        "_schedule_gallery_projection_refresh",
        lambda current, **kwargs: queued.append((current, kwargs)),
    )
    monkeypatch.setattr(
        repository._inventory_repository,
        "load_support_state",
        lambda **_: {
            "ignored_version_keys": [],
            "manual_version_links": {},
        },
    )
    monkeypatch.setattr(repository, "_load_non_album_entries", lambda **_: [])

    payload = repository.build_root_startup_preview_payload(query_params=params)

    assert payload["album_count"] == 0
    assert payload["gallery_page"]["projection_stale"] is True, "the last published page, with the stale note"
    # 6.5 (option 1): a stale published scope is refreshed by its owners (scan, watcher, tag save).
    assert queued == []
    assert browse._root_gallery_membership_sql() not in calls


def test_custom_gallery_scope_is_prepared_without_common_scope_work(monkeypatch):
    from contextlib import contextmanager

    scopes = []
    state = browse._root_sidebar_view_state({"category": "hoard"})

    class Connection:
        def execute(self, _sql, _params=None):
            return SimpleNamespace(fetchall=lambda: [])

    class Repository:
        def __init__(self, *_a, **_k):
            pass

        def _load_relation_alias_maps(self, **_kwargs):
            return {"alias_to_canonical": {}, "canonical_to_aliases": {}}

        def _load_missing_album_rows(self, **_kwargs):
            return []

        @contextmanager
        def _connect_to_database(self):
            yield Connection()

    monkeypatch.setattr(browse, "PostgresLibraryBrowseRepository", Repository)
    monkeypatch.setattr(gallery, "gallery_projection_context", lambda _: {"library_id": 1, "generation": 2})
    monkeypatch.setattr(gallery, "_ready_header", lambda *_: None)
    monkeypatch.setattr(gallery, "publish_gallery_projection",
                        lambda _config, _context, current, _snapshot, **_kwargs: scopes.append(current) or True)
    assert gallery.ensure_gallery_projection_ready(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "owned-custom-gallery"}, view_state=state) == {"built": 1}
    assert scopes == [state]


@pytest.mark.parametrize("custom", [False, True])
def test_scope_refresh_coalesces_and_releases_failed_owner(monkeypatch, custom):
    from concurrent.futures import Future
    from music_app.services import cache

    submitted = []
    prepared = []

    class Executor:
        def submit(self, action):
            future = Future()
            submitted.append((action, future))
            return future

    monkeypatch.setattr(cache, "_CACHE_WRITE_EXECUTOR", Executor())
    monkeypatch.setattr(gallery, "_PENDING", {})
    monkeypatch.setattr(gallery, "ensure_gallery_projection_ready",
                        lambda _config, **kwargs: prepared.append(kwargs) or {"built": 1})
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "owned-scoped-refresh"}
    state = browse._root_sidebar_view_state({"category": "hoard"} if custom else {})
    expected = {**state, "visible_library_categories": list(state["visible_library_categories"])}
    first = gallery._schedule_gallery_projection_refresh(config, view_state=state)
    assert len(submitted) == 1
    first.set_exception(RuntimeError("owned recovery failure"))
    assert len(submitted) == 1, "nothing was queued behind the failed run, so nothing reruns"
    assert not gallery._PENDING

    retry = gallery._schedule_gallery_projection_refresh(config, view_state=state)
    assert gallery._schedule_gallery_projection_refresh(config, view_state=state) is None
    state["visible_library_categories"].append("changed-after-queue")
    action, future = submitted[1]
    assert retry is future
    future.set_result(action())
    # The coalesced trailing refresh runs after the first (PR #159 review H4: whether or not that one failed).
    action, future = submitted[2]
    future.set_result(action())
    assert prepared == [{"connect": None, **({"view_state": expected} if custom else {})}] * 2
    assert not gallery._PENDING


# 6.5 (option 1, #65): opening the gallery never starts a whole-scope rebuild. Common scopes are built by
# startup and refreshed by scans, the watcher and tag saves; a request serves the last published page (with
# the stale note) or the existing Pending state.

class _SnapshotConnection:
    def execute(self, sql, _params=None):
        rows = []
        if sql == browse._relation_alias_maps_sql():
            rows = [{"alias_to_canonical": {}, "canonical_to_aliases": {}}]
        else:
            assert sql.startswith("SET TRANSACTION"), sql
        return SimpleNamespace(fetchone=lambda: rows[0] if rows else None, fetchall=lambda: list(rows))

    def rollback(self):
        pass

    def close(self):
        pass


def _pending_repository(monkeypatch, config, *, generation=2):
    context = {"library_id": 1, "generation": generation}
    repository = browse.PostgresLibraryBrowseRepository(
        config, connect=lambda _: _SnapshotConnection(), album_ratings_service=_EmptyAlbumRatingsService())
    monkeypatch.setattr(gallery, "gallery_projection_context", lambda _: context)
    monkeypatch.setattr(gallery, "load_gallery_projection_page", lambda *_a, **_k: None)
    monkeypatch.setattr(gallery, "load_gallery_projection_sidebar", lambda *_a, **_k: None)
    return repository, context


def test_requests_after_a_failed_common_refresh_schedule_and_publish_nothing(monkeypatch):
    """(a) N requests after a failed common refresh schedule nothing; (b) retried requests publish nothing new."""
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "owned-failed-common-refresh"}
    repository, _context = _pending_repository(monkeypatch, config)
    monkeypatch.setattr(gallery, "_schedule_gallery_projection_refresh",
                        lambda *_a, **_k: pytest.fail("a request scheduled a common scope refresh"))
    monkeypatch.setattr(gallery, "publish_gallery_projection",
                        lambda *_a, **_k: pytest.fail("a request published a common scope"))
    monkeypatch.setattr(gallery, "queue_gallery_projection_snapshot",
                        lambda *_a, **_k: pytest.fail("a request published a live-computed scope"))
    for _request in range(5):
        for params in ({"gallery_page_size": "8"}, {"gallery_page_size": "50", "gallery_scope": "new_arrivals"}):
            with pytest.raises(browse.GalleryProjectionPending):
                repository.build_root_startup_preview_payload(query_params=params)
        with pytest.raises(browse.GalleryProjectionPending):
            repository.build_projected_root_sidebar_payload()


def test_the_next_source_change_recovers_a_common_scope_once(monkeypatch):
    """(c) Guard, not a red (passes before and after 6.5 option 1): after a failed refresh, the next committed
    watcher change schedules exactly one refresh. Option 1 keeps this owner path unchanged; it pins it."""
    from music_app.services import state as state_service

    scheduled = []
    monkeypatch.setattr(state_service, "queue_journaled_relation_drain", lambda config: scheduled.append(config))
    monkeypatch.setattr(state_service, "refresh_postgres_utility_projections_after_edit", lambda *_a, **_k: None)
    monkeypatch.setattr(state_service, "library_browse_postgres_is_effective", lambda _config: False)
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "owned-recovering-common-scope"}
    state_service.invalidate_targeted_library_projections(
        {}, config, revision=7, affected_album_keys=("artist::album",), track_paths=("/music/a.flac",),
    )
    assert scheduled == [config]


class _RunningExecutor:
    """Runs each submitted action at once, as the write executor's thread would, into a completed future."""

    def __init__(self):
        self.submitted = 0

    def submit(self, action):
        from concurrent.futures import Future

        self.submitted += 1
        future = Future()
        try:
            future.set_result(action())
        except Exception as error:
            future.set_exception(error)
        return future


def test_a_failed_custom_first_build_is_not_queued_again_at_the_same_generation(monkeypatch):
    """(d) A paged request queues a never-built custom scope's first build once; after it fails, more requests
    at the same source generation queue nothing, including one that arrives the moment the build's
    single-flight slot is released; a source change allows one more."""
    from music_app.services import cache

    executor = _RunningExecutor()
    monkeypatch.setattr(cache, "_CACHE_WRITE_EXECUTOR", executor)
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "owned-custom-first-build"}
    repository, context = _pending_repository(monkeypatch, config)
    params = {"gallery_page_size": "8", "category": "hoard"}
    monkeypatch.setattr(gallery, "ensure_gallery_projection_ready",
                        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("custom scope build failed")))

    def request():
        with pytest.raises(browse.GalleryProjectionPending):
            repository.build_root_startup_preview_payload(query_params=params)

    import threading

    gap = {"armed": True, "released": False}

    class ReleasingPending(dict):
        """Notes the moment the failed build's single-flight slot is popped."""

        def pop(self, key, *default):
            value = super().pop(key, *default)
            if gap["armed"]:
                gap["armed"], gap["released"] = False, True
            return value

    class GapLock:
        """A request lands right after that slot's lock is released, before any later completion callback."""

        def __init__(self):
            self._lock = threading.Lock()

        def __enter__(self):
            self._lock.acquire()
            return self

        def __exit__(self, *_exc):
            self._lock.release()
            if gap["released"]:
                gap["released"] = False
                request()
            return False

    monkeypatch.setattr(gallery, "_PENDING", ReleasingPending())
    monkeypatch.setattr(gallery, "_PENDING_LOCK", GapLock())
    monkeypatch.setattr(gallery, "_first_build_ready", lambda *_a, **_k: True)  # the build itself fails
    request()
    assert executor.submitted == 1, "the failure is recorded before the slot is released"
    for _request in range(5):
        request()
    assert executor.submitted == 1, "a failed first build is not queued again at the same generation"
    context["generation"] = 3
    request()
    assert executor.submitted == 2, "a source change allows one more first build"


def test_concurrent_custom_first_builds_submit_one_action_and_no_trailing_rebuild(monkeypatch):
    """Two requests for the same never-built custom scope at once queue exactly one build, and nothing runs
    after it."""
    import threading
    from concurrent.futures import Future
    from music_app.services import cache

    submitted = []

    class Executor:
        def submit(self, action):
            future = Future()
            submitted.append(future)
            return future

    monkeypatch.setattr(cache, "_CACHE_WRITE_EXECUTOR", Executor())
    monkeypatch.setattr(gallery, "_PENDING", {})
    barrier = threading.Barrier(2, timeout=5)
    schedule = gallery._schedule_gallery_projection_refresh

    def together(*args, **kwargs):
        barrier.wait()  # both requests have passed any check before either queues
        return schedule(*args, **kwargs)

    monkeypatch.setattr(gallery, "_schedule_gallery_projection_refresh", together)
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "owned-concurrent-first-build"}
    state = browse._root_sidebar_view_state({"category": "hoard"})
    threads = [threading.Thread(target=gallery.queue_gallery_scope_first_build,
                                kwargs={"config": config, "view_state": state, "generation": 2})
               for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert len(submitted) == 1
    submitted[0].set_result({"built": 1})
    assert len(submitted) == 1, "no trailing second build after the first one"


def test_a_custom_first_build_never_falls_into_a_whole_library_rebuild(monkeypatch):
    """With incremental membership, a first build while a full rebuild is journaled (the album -1 row) leaves
    that to its owner: no gallery build, and the scope deferred, not failed, at this generation."""
    from music_app.services import cache

    monkeypatch.setattr(cache, "_CACHE_WRITE_EXECUTOR", _RunningExecutor())
    monkeypatch.setattr(gallery, "_PENDING", {})
    monkeypatch.setattr(gallery, "_DEFERRED_FIRST_BUILDS", {})
    monkeypatch.setattr(gallery, "ensure_gallery_projection_ready",
                        lambda *_a, **_k: pytest.fail("a first build ran the whole-library gallery rebuild"))
    monkeypatch.setattr(gallery, "_ensure_gallery_projection_ready",
                        lambda *_a, **_k: pytest.fail("a first build ran a gallery build"))
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "owned-first-build-rebuild-required"}
    state = browse._root_sidebar_view_state({"category": "hoard"})
    gallery.queue_gallery_scope_first_build(config, connect=_ReadOnlyDatabase(dirty=True, statements=[]),
                                            view_state=state, generation=2, incremental_membership=True)
    key = (config["ALBUM_HAVEN_APP_DATABASE_URL"], gallery.gallery_projection_scope_key(state))
    assert key not in gallery._FAILED_FIRST_BUILDS, "the owner's rebuild moves the generation; no failure here"
    assert gallery._DEFERRED_FIRST_BUILDS.get(key) == 2


class _ReadOnlyDatabase:
    """The first build's read-only check: relations initialized at the current builder version, ``dirty``
    journaled albums or none, and no membership header for the custom scope yet. Records every statement."""

    def __init__(self, *, dirty, statements, initialized=True):
        self.dirty, self.statements, self.initialized = dirty, statements, initialized

    def __call__(self, _url):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def execute(self, sql, params=None):
        from music_app.services.relation_projection_postgres import RELATION_PROJECTION_BUILDER_VERSION

        self.statements.append(" ".join(str(sql).split()))
        if "local_relation_projection_state" in sql:
            row = {"library_id": 1, "gallery_generation": 2, "normalized_builder_version":
                   RELATION_PROJECTION_BUILDER_VERSION if self.initialized else "older-builder"}
        elif "local_relation_dirty_albums" in sql:
            row = {"present": 1} if self.dirty else None
        else:
            row = None
        return SimpleNamespace(fetchone=lambda: row, fetchall=lambda: [row] if row else [])


@pytest.fixture
def first_builds(monkeypatch):
    """A custom scope's first builds, run at once; the relation owners and every gallery build are watched."""
    from music_app.services import cache, scoped_relation_projection

    executor = _RunningExecutor()
    builds, statements = [], []
    monkeypatch.setattr(cache, "_CACHE_WRITE_EXECUTOR", executor)
    monkeypatch.setattr(gallery, "_PENDING", {})
    monkeypatch.setattr(gallery, "_FAILED_FIRST_BUILDS", {})
    monkeypatch.setattr(gallery, "_DEFERRED_FIRST_BUILDS", {})
    monkeypatch.setattr(scoped_relation_projection, "ensure_pending_relation_projection_ready",
                        lambda *_a, **_k: pytest.fail("a first build drained the relation journal"))
    monkeypatch.setattr(scoped_relation_projection, "publish_affected_relation_projection",
                        lambda *_a, **_k: pytest.fail("a first build published affected relations"))
    monkeypatch.setattr(gallery, "ensure_gallery_projection_ready",
                        lambda *_a, **_k: pytest.fail("a first build ran the whole-library gallery rebuild"))
    monkeypatch.setattr(gallery, "_ensure_gallery_projection_ready",
                        lambda *_a, **options: builds.append(options["view_state"]) or {"built": 1})
    monkeypatch.setattr(gallery, "gallery_projection_context", lambda _connection: {"library_id": 1, "generation": 2})
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "owned-first-build-dirty"}
    state = browse._root_sidebar_view_state({"category": "hoard"})

    def request(database, generation):
        return gallery.queue_gallery_scope_first_build(
            config, connect=database, view_state=state, generation=generation, incremental_membership=True)

    return SimpleNamespace(executor=executor, builds=builds, statements=statements, config=config, state=state,
                           request=request)


def test_a_first_build_with_journaled_changes_defers_without_draining_or_locking(first_builds):
    """Fix 3 (i): a custom scope's first build while relation changes are journaled is a read-only check: it
    neither drains the journal (ensure_pending_relation_projection_ready) nor publishes affected relations,
    takes no advisory lock, writes nothing (the journaled rows stay for their owner) and builds nothing."""
    first_builds.request(_ReadOnlyDatabase(dirty=True, statements=first_builds.statements), 2)

    assert first_builds.executor.submitted == 1
    assert first_builds.builds == [], "deferred while relation changes wait for their owner"
    assert first_builds.statements, "the check reads the relation state"
    assert not [sql for sql in first_builds.statements if "advisory" in sql.lower()], first_builds.statements
    assert all(sql.lower().startswith(("select", "with")) for sql in first_builds.statements), (
        f"the check only reads; the journaled rows stay: {first_builds.statements}"
    )


def test_first_build_retries_at_the_deferred_generation_queue_nothing(first_builds):
    """Fix 3 (ii): the deferral is remembered at its generation, so the page's 1 s retries queue nothing."""
    database = _ReadOnlyDatabase(dirty=True, statements=first_builds.statements)
    first_builds.request(database, 2)
    for _retry in range(20):
        first_builds.request(database, 2)

    assert first_builds.executor.submitted == 1, "retries at the same generation are no-ops"
    assert first_builds.builds == []


def test_after_the_owner_moves_the_generation_one_request_builds_the_scope_once(first_builds):
    """Fix 3 (iii): once the owner's drain has moved the generation (no journaled rows left), one request
    builds the custom scope, once."""
    first_builds.request(_ReadOnlyDatabase(dirty=True, statements=first_builds.statements), 2)
    first_builds.request(_ReadOnlyDatabase(dirty=False, statements=first_builds.statements), 3)

    assert first_builds.executor.submitted == 2
    assert first_builds.builds == [first_builds.state], "one request builds the scope once"


def test_an_owner_drain_releases_a_deferred_first_build_even_at_the_same_generation(first_builds, monkeypatch):
    """A drain that published the journaled changes ends the deferral, whether or not it moved the generation,
    so a custom scope is never left waiting for an unrelated later write."""
    from music_app.services import scoped_relation_projection

    first_builds.request(_ReadOnlyDatabase(dirty=True, statements=first_builds.statements), 2)
    monkeypatch.setattr(scoped_relation_projection, "ensure_pending_relation_projection_ready",
                        lambda *_a, **_k: {"initialized": True, "updated": True})
    gallery.queue_journaled_relation_drain(first_builds.config)
    first_builds.request(_ReadOnlyDatabase(dirty=False, statements=first_builds.statements), 2)

    assert first_builds.builds == [first_builds.state]


def test_a_non_incremental_custom_first_build_builds_its_scope_with_no_check(first_builds, monkeypatch):
    """6.5: without incremental membership there is no relation journal to wait on. The first build runs
    ensure_gallery_projection_ready once, for the requested scope alone, with no read-only check, and nothing is
    recorded as failed or deferred (before, the check raised and the filtered view stayed "being prepared")."""
    built = []
    monkeypatch.setattr(gallery, "ensure_gallery_projection_ready",
                        lambda _config, **options: built.append(options) or {"built": 1})
    database = _ReadOnlyDatabase(dirty=False, statements=first_builds.statements, initialized=False)

    gallery.queue_gallery_scope_first_build(first_builds.config, connect=database, view_state=first_builds.state,
                                            generation=2, incremental_membership=False)
    key = (first_builds.config["ALBUM_HAVEN_APP_DATABASE_URL"], gallery.gallery_projection_scope_key(first_builds.state))

    assert [options.get("view_state") for options in built] == [first_builds.state], "one build, of that scope"
    assert first_builds.statements == [], "no readiness check on a non-incremental database"
    assert key not in gallery._FAILED_FIRST_BUILDS and key not in gallery._DEFERRED_FIRST_BUILDS


def test_a_first_build_before_relations_are_initialized_still_fails_at_its_generation(first_builds):
    """6.5: the read-only check keeps the raise when startup has not initialized relations, so the failure is
    recorded at its generation (and retried only when it moves)."""
    first_builds.request(_ReadOnlyDatabase(dirty=False, statements=first_builds.statements, initialized=False), 2)
    key = (first_builds.config["ALBUM_HAVEN_APP_DATABASE_URL"], gallery.gallery_projection_scope_key(first_builds.state))

    assert gallery._FAILED_FIRST_BUILDS.get(key) == 2
    assert first_builds.builds == []


@pytest.mark.parametrize("queue_projection_refresh", [True, False])
@pytest.mark.parametrize("stale_relations", [True, False], ids=["stale-relations", "bounded-gallery"])
def test_a_live_computed_page_never_publishes_or_schedules_while_relations_are_stale_or_bounded(
    monkeypatch, queue_projection_refresh, stale_relations,
):
    """6.5 option 1, red at 9ef34a73d: a shared browse-only request with no published page computes it live.
    While the relations are stale or the gallery is bounded, it neither schedules the common-scope refresh
    (before, with queue_projection_refresh) nor publishes its live snapshot (before, without it: a snapshot of
    stale relations published as the scope's page)."""
    from tests.py.test_library_browse_postgres import _browse_album_row

    rows = [_browse_album_row(artist="Live Artist", album_id=1, album_key="live-album", title="Live Album")]

    class Connection:
        def execute(self, sql, params=None):
            if sql in (browse._root_gallery_membership_sql(), browse._root_gallery_page_rows_sql()):
                result = rows
            else:
                assert sql.startswith("SET TRANSACTION")
                result = []
            return SimpleNamespace(fetchall=lambda: result)

        def rollback(self):
            pass

        def close(self):
            pass

    repository = browse.PostgresLibraryBrowseRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "owned-live-stale", "SHARED_LIBRARY_BROWSE_ONLY": True},
        connect=lambda _: Connection(), album_ratings_service=_EmptyAlbumRatingsService(),
    )
    monkeypatch.setattr(gallery, "gallery_projection_context", lambda _: {"library_id": 1, "generation": 2})
    monkeypatch.setattr(gallery, "load_gallery_projection_page", lambda *_a, **_k: None)
    monkeypatch.setattr(gallery, "_schedule_gallery_projection_refresh",
                        lambda *_a, **_k: pytest.fail("a request scheduled the common-scope refresh"))
    monkeypatch.setattr(gallery, "queue_gallery_projection_snapshot",
                        lambda *_a, **_k: pytest.fail("a request published a live snapshot while stale or bounded"))
    monkeypatch.setattr(repository, "_load_relation_alias_maps", lambda **_: {
        "alias_to_canonical": {}, "canonical_to_aliases": {},
        **({"projection_stale_reason": "relations_stale"} if stale_relations else {}),
    })
    monkeypatch.setattr(repository, "_load_missing_album_rows", lambda **_: [])
    monkeypatch.setattr(repository, "_load_non_album_entries", lambda **_: [])
    monkeypatch.setattr(repository._inventory_repository, "load_support_state",
                        lambda **_: {"ignored_version_keys": [], "manual_version_links": {}})
    monkeypatch.setattr(browse, "_queue_display_cover_variants_for_groups", lambda *_: None)

    payload = repository.build_root_startup_preview_payload(
        query_params={"gallery_page_size": "8"}, bounded_gallery_only=not stale_relations,
        queue_projection_refresh=queue_projection_refresh,
    )

    assert payload["album_count"] == 1, "the live-computed page is still served"


def test_a_request_with_a_published_common_scope_never_publishes_a_live_snapshot(monkeypatch):
    """Guard (passes before and after 6.5 option 1): a request served from a published common scope never takes
    main's live-compute publication (queue_gallery_projection_snapshot) and schedules nothing. The red for the
    live-snapshot change is the stale-or-bounded test above."""
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "owned-published-common-scope"}
    repository, _context = _pending_repository(monkeypatch, config)

    def published(_connection, _state, _params, **_kwargs):
        metadata = browse._root_gallery_page_metadata("published-revision", 0, 8, 0, 0)
        return [], [], 0, metadata

    monkeypatch.setattr(gallery, "load_gallery_projection_page", published)
    monkeypatch.setattr(gallery, "_schedule_gallery_projection_refresh",
                        lambda *_a, **_k: pytest.fail("a published scope scheduled a refresh"))
    monkeypatch.setattr(gallery, "queue_gallery_projection_snapshot",
                        lambda *_a, **_k: pytest.fail("a published scope took the live-compute branch"))
    monkeypatch.setattr(repository._inventory_repository, "load_support_state",
                        lambda **_: {"ignored_version_keys": [], "manual_version_links": {}})
    monkeypatch.setattr(repository, "_load_non_album_entries", lambda **_: [])
    payload = repository.build_root_startup_preview_payload(query_params={"gallery_page_size": "8"})
    assert "projection_stale" not in payload["gallery_page"]


# PR #159 review H2: a write's journal drain replays by key only. A replay that needs the legacy-contract proof
# is handed to the reconciliation owner (its one-time, parkable backfill), never redone on every drain.

def test_a_journal_drain_replays_by_key_and_hands_a_legacy_proof_to_the_reconciliation_owner(monkeypatch):
    from music_app.services import cache, relation_reconciliation, scoped_relation_projection
    from music_app.services.relation_projection_postgres import RelationReconciliationRequired

    calls, handed = [], []

    def drain(_config, **options):
        calls.append(options)
        raise RelationReconciliationRequired("Journaled changes need the compatibility backfill.")

    monkeypatch.setattr(cache, "_CACHE_WRITE_EXECUTOR", _RunningExecutor())
    monkeypatch.setattr(gallery, "_PENDING", {})
    monkeypatch.setattr(scoped_relation_projection, "ensure_pending_relation_projection_ready", drain)
    monkeypatch.setattr(relation_reconciliation, "request_relation_reconciliation", handed.append)
    monkeypatch.setattr(gallery, "ensure_gallery_projection_ready",
                        lambda *_a, **_k: pytest.fail("a drain needing the legacy proof rebuilt the gallery"))
    monkeypatch.setattr("music_app.services.tag_edit_catch_up.retry_waiting_catch_ups", lambda: None)
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "owned-keyed-drain"}

    future = gallery.queue_journaled_relation_drain(config)

    assert [options.get("keyed_only") for options in calls] == [True]
    assert handed == [config], "the legacy-contract replay belongs to the reconciliation owner"
    assert future.result()["reconciliation_requested"] is True
    assert not gallery._PENDING


# PR #159 review H4: the journal drain and the full refresh are separate single-flight slots, and a queued
# follow-up runs even when the run before it failed.

def _deferred_executor(monkeypatch):
    from concurrent.futures import Future
    from music_app.services import cache

    submitted = []

    class Executor:
        def submit(self, action):
            future = Future()
            submitted.append((action, future))
            return future

    monkeypatch.setattr(cache, "_CACHE_WRITE_EXECUTOR", Executor())
    monkeypatch.setattr(gallery, "_PENDING", {})
    monkeypatch.setattr("music_app.services.tag_edit_catch_up.retry_waiting_catch_ups", lambda: None)
    return submitted


def test_a_full_refresh_never_replaces_a_queued_journal_drain(monkeypatch):
    from music_app.services import scoped_relation_projection

    submitted = _deferred_executor(monkeypatch)
    ran = []
    monkeypatch.setattr(scoped_relation_projection, "ensure_pending_relation_projection_ready",
                        lambda *_a, **_k: ran.append("drain") or {"initialized": True, "updated": False})
    monkeypatch.setattr(gallery, "ensure_gallery_projection_ready",
                        lambda *_a, **_k: ran.append("full") or {"built": 0})
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "owned-separate-slots"}

    assert gallery.queue_journaled_relation_drain(config) is not None
    assert gallery.schedule_full_gallery_projection_refresh(config) is not None, "its own slot, not the drain's"
    assert gallery.queue_journaled_relation_drain(config) is None  # a trailing drain behind the running one
    assert gallery.schedule_full_gallery_projection_refresh(config) is None  # a trailing full refresh
    while submitted:
        action, future = submitted.pop(0)
        future.set_result(action())

    assert sorted(ran) == ["drain", "drain", "full", "full"]
    assert not gallery._PENDING


def test_a_failed_drain_still_runs_the_drain_queued_behind_it(monkeypatch):
    from music_app.services import scoped_relation_projection

    submitted = _deferred_executor(monkeypatch)
    ran = []
    monkeypatch.setattr(scoped_relation_projection, "ensure_pending_relation_projection_ready",
                        lambda *_a, **_k: ran.append("drain") or {"initialized": True, "updated": False})
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "owned-failed-then-follow-up"}

    gallery.queue_journaled_relation_drain(config)
    assert gallery.queue_journaled_relation_drain(config) is None
    _action, failed = submitted.pop(0)
    failed.set_exception(RuntimeError("drain failed"))
    assert len(submitted) == 1, "the write queued behind the failed drain is still drained"
    action, future = submitted.pop(0)
    future.set_result(action())

    assert ran == ["drain"]
    assert not gallery._PENDING
