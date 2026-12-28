"""A root change's journal replay that loses a race with another writer still indexes the added root
(FTC-LIBROOTS-024; owner, 2026-12-07: "hand the conflict to the journal drain and let the per-folder passes
continue").

The hosted E2E's race was a gallery request that republished its scope's membership while the root-change
worker replayed the save's journal. A gallery request no longer rebuilds a scope that has a header (backlog
2026-12-09): it catches the header up by key, and the database refuses to move an empty catch-up while albums
are journaled, so the replay publishes the added root itself. A writer that still moves a header between the
replay's read of the baseline and its membership patch gets the patch refused: the replay leaves the journal
to the drain, the folder passes publish the added root, and the drain publishes the rest.
"""
from __future__ import annotations

import threading
from types import SimpleNamespace

from tests.py.test_isolated_postgres_live import (  # noqa: F401 (live fixture)
    _live_quick_scan,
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


def _headers(fixture):
    return {row["scope_key"]: row["source_generation"] for row in _rows(
        fixture, "select scope_key, source_generation from library.gallery_membership_headers")}


def _add_a_root_while_racing(fixture, race):
    """Add a root whose replay meets ``race`` right before its first membership patch; the replay's warnings
    and the passes the root change ran."""
    from music_app.services.gallery_projection_postgres import drain_journaled_relations
    from music_app.services.root_change_reconciliation import reconcile_root_changes, replay_root_change_journal
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    _loose_library(fixture, 3, loose=0)  # a started library with published relations and gallery headers
    entry, root = _add_root_album(fixture, "Raced")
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
            fixture.config, logger=logger, connect=lambda url: _RaceBeforePatch(isolatedPostgres._connect(url), race)),
        drain_journal=lambda: drain_journaled_relations(fixture.config, connect=isolatedPostgres._connect),
    )
    return warnings, passes


def _assert_the_added_root_is_published(fixture, passes):
    # The passes went on: the added root's folder, then the root itself.
    assert passes == [False, True]
    # The added root's album is indexed and published into the gallery, and the journal is empty.
    assert _rows(fixture, "select count(*) as n from library.local_albums where title=%s",
                 ("Album Raced",))[0]["n"] == 1
    assert _rows(fixture, "select count(*) as n from library.gallery_membership_entries where payload->>'album_title'=%s",
                 ("Album Raced",))[0]["n"] >= 1, "the added root's album never reached the gallery"
    assert _rows(fixture, "select count(*) as n from library.local_relation_dirty_albums")[0]["n"] == 0
    generation = _rows(fixture, "select generation from library.gallery_projection_state")[0]["generation"]
    behind = [scope for scope, source in _headers(fixture).items() if source != generation]
    assert behind == [], f"gallery headers left behind the current generation: {behind}"


def test_live_a_gallery_request_during_the_replay_leaves_the_headers_to_it(watcher_repair_inventory):
    """The hosted E2E's racer: a gallery request during the replay. Its headers lag the root save, which the
    change log does not hold (the albums are journaled), so it catches nothing up and moves no header; the
    replay patches them itself."""
    from music_app.services.gallery_projection_postgres import ensure_gallery_projection_ready

    fixture = watcher_repair_inventory
    seen = {}

    def a_gallery_request():
        def connect(url):
            connection = isolatedPostgres._connect(url)
            connection.execute("set lock_timeout = '5s'")  # a lock wait fails the test instead of hanging it
            return connection

        seen["before"] = _headers(fixture)
        seen["result"] = ensure_gallery_projection_ready(fixture.config, connect=connect)
        seen["after"] = _headers(fixture)

    warnings, passes = _add_a_root_while_racing(fixture, a_gallery_request)

    assert seen["result"] == {"built": 0}, seen["result"]
    assert seen["after"] == seen["before"], "a gallery request moved a header past albums still journaled"
    assert warnings == [], f"the replay was refused: {warnings}"
    _assert_the_added_root_is_published(fixture, passes)


def test_live_a_replay_conflict_leaves_the_journal_to_the_drain_and_the_added_root_is_indexed(
        watcher_repair_inventory):
    """A writer outside the inventory lock moves one header to the current generation between the replay's
    baseline read and its patch, as a reseeding gallery request did: the patch is refused, the journal is left
    to the drain, and the drain publishes the added root's album into that header too."""
    fixture = watcher_repair_inventory
    moved = []

    def a_writer_moves_a_header():
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            connection.execute("set lock_timeout = '5s'")  # a lock wait fails the test instead of hanging it
            moved.extend(row["scope_key"] for row in connection.execute("""update library.gallery_membership_headers h
                set source_generation = s.generation from library.gallery_projection_state s
                where h.library_id = s.library_id and h.scope_key = (
                    select scope_key from library.gallery_membership_headers
                    order by album_count desc, scope_key limit 1)  -- a scope that shows every album
                returning h.scope_key""").fetchall())
            connection.commit()

    warnings, passes = _add_a_root_while_racing(fixture, a_writer_moves_a_header)

    # The race happened: the replay's patch was refused and its journal left to the drain.
    assert any("Gallery membership baseline changed" in warning or "Library sources changed" in warning
               for warning in warnings), warnings
    _assert_the_added_root_is_published(fixture, passes)
    assert _rows(fixture, """select count(*) as n from library.gallery_membership_entries
                             where scope_key=%s and payload->>'album_title'=%s""",
                 (moved[0], "Album Raced"))[0]["n"] >= 1, "the moved header never received the added root's album"


def test_live_a_folder_saved_while_a_quick_scan_publishes_leaves_the_scan_completed(
        watcher_repair_inventory, monkeypatch):
    """The user saves a new library folder in Settings while a quick scan publishes its last albums. The save does
    not wait for the scan's lock and raises the gallery's generation, so the scan's patch is refused. The scan
    leaves the journal to its owner's drain, as the root change above does, and still ends as completed."""
    from music_app.services import scan_cache_persistence

    fixture = watcher_repair_inventory
    kept = fixture.entry("Owner/Kept/01.flac", album="Kept")
    renamed = fixture.entry("Owner/Renamed/01.flac", album="Old Name")
    fixture.seed(kept, renamed)
    previous = {entry["path"]: entry for entry in (kept, renamed)}
    scanned = {**previous, renamed["path"]: {**renamed, "album": "New Name"}}
    seen = {}

    def the_user_saves_a_folder():
        save = threading.Thread(target=_add_root_album, args=(fixture, "Raced"))
        save.start()
        save.join(timeout=10)
        seen["save"], seen["during_the_replay"] = save, not save.is_alive()

    replay_connect = scan_cache_persistence._replay_connect
    monkeypatch.setattr(scan_cache_persistence, "_replay_connect",
                        lambda url: _RaceBeforePatch(replay_connect(url), None if seen else the_user_saves_a_folder))
    try:
        _live_quick_scan(fixture, previous, scanned, [renamed["path"]])
    finally:
        if "save" in seen:
            seen["save"].join(timeout=30)

    assert seen, "the scan's replay patched nothing: the race never ran"
    assert seen["during_the_replay"], "the save waited for the replay: it cannot cause the refusal"
    assert _rows(fixture, "select count(*) as n from library.gallery_membership_entries where payload->>'album_title'=%s",
                 ("New Name",))[0]["n"] >= 1, "the scan's album never reached the gallery"
