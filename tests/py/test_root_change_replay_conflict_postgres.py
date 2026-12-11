"""A root change's journal replay that loses a race with another writer still indexes the added root
(FTC-LIBROOTS-024; owner, 2026-12-07: "hand the conflict to the journal drain and let the per-folder passes
continue").

While the root-change worker replays the save's journal, a gallery request republishes its scope's membership
on its own connection, which takes no inventory lock. The header moves between the replay's read of the
baseline and its membership patch, so the patch is refused, as it was in the hosted E2E. The replay leaves the
journal to the drain, the folder passes publish the added root, and the drain publishes the rest.
"""
from __future__ import annotations

from types import SimpleNamespace

from tests.py.test_isolated_postgres_live import (  # noqa: F401 (live fixture)
    _loose_library,
    isolatedPostgres,
    watcher_repair_inventory,
)
from tests.py.test_root_change_bounded_contracts import _add_root_album

PATCH_STATEMENT = "library.patch_gallery_membership("


class _RaceBeforePatch:
    """The replay's connection: right before its first membership patch, another writer commits."""

    def __init__(self, connection, race):
        self._connection = connection
        self._race = race

    def execute(self, query, *args, **kwargs):
        if self._race is not None and PATCH_STATEMENT in str(query):
            race, self._race = self._race, None
            race()
        return self._connection.execute(query, *args, **kwargs)

    def __enter__(self):
        self._connection.__enter__()
        return self

    def __exit__(self, *exc):
        return self._connection.__exit__(*exc)

    def __getattr__(self, name):
        return getattr(self._connection, name)


def _rows(fixture, sql, params=()):
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return connection.execute(sql, params).fetchall()


def test_live_a_replay_conflict_leaves_the_journal_to_the_drain_and_the_added_root_is_indexed(
        watcher_repair_inventory):
    from music_app.services.gallery_projection_postgres import drain_journaled_relations, ensure_gallery_projection_ready
    from music_app.services.root_change_reconciliation import reconcile_root_changes, replay_root_change_journal
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    fixture = watcher_repair_inventory
    _loose_library(fixture, 3, loose=0)  # a started library with published relations and gallery headers
    entry, root = _add_root_album(fixture, "Raced")

    def a_gallery_request_reseeds_its_header():
        # A gallery request republishes its scope's membership on its own connection (no inventory lock),
        # at the generation the root save left: the replay's baseline header moves under it.
        def connect(url):
            connection = isolatedPostgres._connect(url)
            connection.execute("set lock_timeout = '5s'")  # a lock wait fails the test instead of hanging it
            return connection

        ensure_gallery_projection_ready(fixture.config, connect=connect)

    warnings, passes = [], []
    logger = SimpleNamespace(warning=lambda message, *args: warnings.append(message % args))
    adapter = PostgresScanCacheAdapter(fixture.config, connect=isolatedPostgres._connect)
    reconciler = TargetedLibraryReconciler(
        fixture.config, repository=adapter, root_definitions=fixture.roots,
        metadata_reader=lambda path: dict(entry), wait=lambda _seconds: None,
    )

    def reconcile_target(root_id, target, *, whole_root=False):
        passes.append(whole_root)
        result = reconciler.reconcile(
            SimpleNamespace(root_id=root_id, paths=(target,), deleted_paths=(),
                            deleted_subtrees=(target,) if whole_root else (), moves=()),
            publication_guard=None, reuse_unchanged_entries=True, require_stable_writes=False,
        )
        assert result.health == "healthy", result

    reconcile_root_changes(
        [{"id": root["id"], "path": root["path"]}], [],
        reconcile_target=reconcile_target, reconcile_unreachable_root=lambda _root_id: None,
        folder_is_readable=lambda path: path.is_dir(), stop_requested=lambda: False,
        replay_journal=lambda: replay_root_change_journal(
            fixture.config, logger=logger,
            connect=lambda url: _RaceBeforePatch(isolatedPostgres._connect(url), a_gallery_request_reseeds_its_header)),
        drain_journal=lambda: drain_journaled_relations(fixture.config, connect=isolatedPostgres._connect),
    )

    # The race happened: the replay's patch was refused and its journal left to the drain.
    assert any("Gallery membership baseline changed" in warning or "Library sources changed" in warning
               for warning in warnings), warnings
    # The passes went on: the added root's folder, then the root itself.
    assert passes == [False, True]
    # The added root's album is indexed and published into the gallery, and the drain emptied the journal.
    assert _rows(fixture, "select count(*) as n from library.local_albums where title=%s",
                 ("Album Raced",))[0]["n"] == 1
    assert _rows(fixture, "select count(*) as n from library.gallery_membership_entries where payload->>'album_title'=%s",
                 ("Album Raced",))[0]["n"] >= 1, "the added root's album never reached the gallery"
    assert _rows(fixture, "select count(*) as n from library.local_relation_dirty_albums")[0]["n"] == 0
    generation = _rows(fixture, "select generation from library.gallery_projection_state")[0]["generation"]
    behind = _rows(fixture, "select scope_key from library.gallery_membership_headers where source_generation<>%s",
                   (generation,))
    assert behind == [], f"gallery headers left behind the current generation: {behind}"
