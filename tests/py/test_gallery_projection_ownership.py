"""Ownership and publication ordering for background gallery preparation."""
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event

import pytest

from music_app.services import gallery_projection_postgres as gallery
from music_app.services import library_browse_postgres as browse


pytestmark = pytest.mark.usefixtures("whole_alias_maps_bridge")


def test_concurrent_gallery_preparations_share_one_source_read(monkeypatch):
    entered, waiting, release = (Event() for _ in range(3))
    reads = []

    class Repository:
        def __init__(self, *_args, **_kwargs):
            pass

        def _load_keyed_alias_maps(self, query="", *, connection):
            reads.append(True)
            entered.set()
            assert release.wait(3)
            return {}

        @contextmanager
        def _connect_to_database(self):
            yield type("Connection", (), {"execute": lambda *_: None})()

    monkeypatch.setattr(browse, "PostgresLibraryBrowseRepository", Repository)
    monkeypatch.setattr(gallery, "gallery_projection_context", lambda _: None)
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "owned-concurrent-gallery"}

    class ObservedFuture(Future):
        def result(self, *args, **kwargs):
            waiting.set()
            return super().result(*args, **kwargs)

    monkeypatch.setattr(gallery, "Future", ObservedFuture)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(gallery.ensure_gallery_projection_ready, config)
        try:
            assert entered.wait(2)
            second = pool.submit(gallery.ensure_gallery_projection_ready, config)
            assert waiting.wait(2)
        finally:
            release.set()
        assert first.result(timeout=2) == second.result(timeout=2) == {"built": 0}
    assert reads == [True]


def test_gallery_preparation_checks_cancellation_before_source_reads(monkeypatch):
    cancelled = Event()
    cancelled.set()
    monkeypatch.setattr(browse, "PostgresLibraryBrowseRepository",
                        lambda *_a, **_k: pytest.fail("cancelled preparation read sources"))
    with pytest.raises(InterruptedError):
        gallery.ensure_gallery_projection_ready(
            {"ALBUM_HAVEN_APP_DATABASE_URL": "owned-cancelled-gallery"}, cancel_requested=cancelled)


@pytest.mark.parametrize("publish_default", [False, True])
def test_gallery_publishes_default_before_preparing_second_scope(monkeypatch, publish_default):
    """Startup builds every Sources scope (6e6b25199), each from its own snapshot and generation: a scope is
    prepared only after the scope before it published, the default first, whether or not it published. A refused
    publication (a commit moved the generation, FTC-OPS-016) is prepared once more, at the new generation."""
    events = []

    def label(state):
        return state["gallery_scope"] + ":" + ",".join(state["visible_library_categories"])

    labels = [label(browse._root_sidebar_view_state(params)) for params in gallery.common_gallery_scope_params()]
    # The default, the New Arrivals page and each one- and two-source combination.
    assert len(set(labels)) == len(labels) == 8

    class Connection:
        def execute(self, sql, params=None):
            if params is not None:
                events.append("membership")
            return type("Cursor", (), {"fetchall": lambda _: []})()

    class Repository:
        def __init__(self, *_args, **_kwargs):
            pass

        def _load_relation_alias_maps(self, **_kwargs):
            return {"alias_to_canonical": {}, "canonical_to_aliases": {}}

        def _load_keyed_alias_maps(self, query="", *, connection):
            return {"alias_to_canonical": {}, "canonical_to_aliases": {}}

        def _load_missing_album_rows(self, **_kwargs):
            return []

        @contextmanager
        def _connect_to_database(self):
            events.append("snapshot-open")
            yield Connection()
            events.append("snapshot-closed")

    prepare = browse._prepare_root_gallery_snapshot

    def prepare_scope(rows, missing, aliases, state, **options):
        # The background builder steps aside for requests between rows (FTC-TAGS-032P), holding no connection.
        assert options == {"cooperative": True}
        assert events[-1] == "snapshot-closed"
        events.append("prepare-" + label(state))
        return prepare(rows, missing, aliases, state, **options)

    def publish(_config, context, state, snapshot, **_kwargs):
        position = labels.index(label(state))
        rechecked = "publish-" + labels[position] in events
        # Each scope publishes at the generation its own snapshot read; a refused one again at the newest.
        assert context == {"library_id": 1, "generation": 3 + (len(labels) if rechecked else position)}
        assert events[-1] == "prepare-" + labels[position]
        events.append("publish-" + labels[position])
        return publish_default if position == 0 else True

    monkeypatch.setattr(browse, "PostgresLibraryBrowseRepository", Repository)
    monkeypatch.setattr(browse, "_prepare_root_gallery_snapshot", prepare_scope)
    # The readiness check reads the generation first; then each scope reads its own.
    generations = iter([3, *range(3, 3 + len(labels)), *(() if publish_default else (3 + len(labels),))])
    monkeypatch.setattr(gallery, "gallery_projection_context",
                        lambda _: {"library_id": 1, "generation": next(generations)})
    monkeypatch.setattr(gallery, "_ready_header", lambda *_: None)
    monkeypatch.setattr(gallery, "publish_gallery_projection", publish)
    assert gallery.ensure_gallery_projection_ready(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "owned-publish-order"}) == {"built": len(labels) - 1 + int(publish_default)}
    assert labels[0] == label(browse._root_sidebar_view_state({}))
    assert [event for event in events if event.startswith(("prepare-", "publish-"))] == [
        f"{step}-{scope}" for scope in labels + ([] if publish_default else labels[:1]) for step in ("prepare", "publish")]
    assert next(generations, None) is None, "every scope read its own generation"


def test_cancelling_waiter_does_not_cancel_preparation_owner(monkeypatch):
    entered, release, waiting, cancelled = (Event() for _ in range(4))
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "owned-gallery-waiter"}
    calls = []

    def prepare(*_args, **_kwargs):
        calls.append(True)
        entered.set()
        assert release.wait(3)
        return {"built": 2}

    monkeypatch.setattr(gallery, "_ensure_gallery_projection_ready", prepare)
    with ThreadPoolExecutor(max_workers=2) as pool:
        owner = pool.submit(gallery.ensure_gallery_projection_ready, config)
        try:
            assert entered.wait(2)
            shared = gallery._PREPARATIONS[config["ALBUM_HAVEN_APP_DATABASE_URL"]]
            original_result = shared.result

            def wait_for_result(*args, **kwargs):
                waiting.set()
                return original_result(*args, **kwargs)

            monkeypatch.setattr(shared, "result", wait_for_result)
            waiter = pool.submit(gallery.ensure_gallery_projection_ready, config, cancel_requested=cancelled)
            assert waiting.wait(2)
            cancelled.set()
            with pytest.raises(InterruptedError):
                waiter.result(timeout=2)
            assert not owner.done()
        finally:
            release.set()
        assert owner.result(timeout=2) == {"built": 2}
    assert calls == [True]
    assert config["ALBUM_HAVEN_APP_DATABASE_URL"] not in gallery._PREPARATIONS


def test_failed_gallery_owner_releases_preparation_for_retry(monkeypatch):
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "owned-gallery-retry"}
    calls = []

    def prepare(*_args, **_kwargs):
        calls.append(True)
        if len(calls) == 1:
            raise RuntimeError("owned publication failure")
        return {"built": 2}

    monkeypatch.setattr(gallery, "_ensure_gallery_projection_ready", prepare)
    with pytest.raises(RuntimeError, match="owned publication failure"):
        gallery.ensure_gallery_projection_ready(config)
    assert config["ALBUM_HAVEN_APP_DATABASE_URL"] not in gallery._PREPARATIONS
    assert gallery.ensure_gallery_projection_ready(config) == {"built": 2}
    assert calls == [True, True]


def test_gallery_preparation_does_not_block_another_database(monkeypatch):
    entered, release = Event(), Event()
    first = {"ALBUM_HAVEN_APP_DATABASE_URL": "owned-gallery-first"}
    second = {"ALBUM_HAVEN_APP_DATABASE_URL": "owned-gallery-second"}

    def prepare(config, **_kwargs):
        if config is first:
            entered.set()
            assert release.wait(3)
        return {"built": 1}

    monkeypatch.setattr(gallery, "_ensure_gallery_projection_ready", prepare)
    with ThreadPoolExecutor(max_workers=2) as pool:
        owner = pool.submit(gallery.ensure_gallery_projection_ready, first)
        try:
            assert entered.wait(2)
            assert pool.submit(gallery.ensure_gallery_projection_ready, second).result(timeout=2) == {"built": 1}
            assert not owner.done()
        finally:
            release.set()
        assert owner.result(timeout=2) == {"built": 1}


def test_every_preparation_catches_lagging_scopes_up_by_key_and_builds_only_scopes_without_a_header(monkeypatch):
    """A header left a generation behind (a save before start-up's check, FTC-TAGS-032P, owner 12-07; a scan's
    snapshot save, owner 12-09) catches up with the albums the change log names, or in the background catch-up,
    whichever preparation finds it: start-up's or the refresh a snapshot save queues. Only a scope without a
    header is built whole, and only it reads the whole alias map."""
    states = [browse._root_sidebar_view_state(params) for params in gallery.common_gallery_scope_params()]
    never_built = gallery.gallery_projection_scope_key(states[-1])
    prepared, caught_up, whole_alias_reads = [], [], []

    class Connection:
        def execute(self, *_args):
            return type("Cursor", (), {"fetchall": lambda _: []})()

    class Repository:
        def __init__(self, *_args, **_kwargs):
            pass

        def _load_relation_alias_maps(self, **_kwargs):
            whole_alias_reads.append(True)
            return {"alias_to_canonical": {}, "canonical_to_aliases": {}}

        def _load_keyed_alias_maps(self, query="", *, connection):
            return {"alias_to_canonical": {}, "canonical_to_aliases": {}}

        def _load_missing_album_rows(self, **_kwargs):
            return []

        @contextmanager
        def _connect_to_database(self):
            yield Connection()

    def prepare_scope(rows, missing, aliases, state, **_options):
        prepared.append(gallery.gallery_projection_scope_key(state))
        return {"revision": "r", "ordered": []}

    def stale_header(_connection, _context, state, *, allow_stale=False, include_sidebar=True):
        assert allow_stale and not include_sidebar
        return None if gallery.gallery_projection_scope_key(state) == never_built else {"source_generation": 4}

    def catch_up(config, connect):
        caught_up.append(True)
        return {"caught_up": ["scope"] * (len(states) - 1), "queued": [], "refused": []}

    monkeypatch.setattr(browse, "PostgresLibraryBrowseRepository", Repository)
    monkeypatch.setattr(browse, "_prepare_root_gallery_snapshot", prepare_scope)
    monkeypatch.setattr(gallery, "gallery_projection_context",
                        lambda _: {"library_id": 1, "generation": 5, "incremental_membership": True})
    monkeypatch.setattr(gallery, "_ready_header", lambda *_a, **_k: None)
    monkeypatch.setattr(gallery, "_membership_header", stale_header)
    monkeypatch.setattr(gallery, "_catch_up_headers_by_key", catch_up)
    monkeypatch.setattr(gallery, "publish_gallery_projection", lambda *_a, **_k: True)
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": "owned-keyed-preparation"}
    assert gallery.ensure_gallery_projection_ready(config) == {"built": len(states)}
    assert prepared == [never_built] and caught_up == [True] and whole_alias_reads == [True]
