"""Each membership entry carries its album's eligible track count and duration (root-gallery-v7), which page cards
and the sidebar preview read instead of the album's tracks and files. A track added, removed, made ineligible or
re-timed reaches the rollup through the journal its write marks: the watcher's, a full scan's and a save's."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import (  # noqa: F401 (live fixture)
    _finish_live_reconciliation, watcher_repair_inventory,
)

ALBUM = "Rollup Album"


def _rollups(fixture):
    """The common scope's {album title: (track_count, total_duration_seconds)}, read from its entries."""
    from music_app.services import library_browse_postgres as browse
    from music_app.services.gallery_projection_postgres import gallery_projection_scope_key

    scope = gallery_projection_scope_key(browse._root_sidebar_view_state({}))
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        rows = connection.execute("""
            select payload->>'album_title' as title, (payload->>'track_count')::integer as tracks,
              (payload->>'total_duration_seconds')::integer as seconds
            from library.gallery_membership_entries where scope_key = %s and not (payload ? 'missing_album_key')
        """, (scope,)).fetchall()
    return {row["title"]: (row["tracks"], row["seconds"]) for row in rows}


def _card(fixture, title):
    """The album's card on the root gallery's first page, as the route serves it: (track count, duration)."""
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository
    from music_app.services.utils import format_duration

    payload = PostgresLibraryBrowseRepository(fixture.config, connect=isolatedPostgres._connect) \
        .build_root_startup_preview_payload(query_params={"gallery_page_size": "50"})
    cards = [album for group in payload["artist_groups"] for album in group["albums"] if album.get("name") == title]
    assert cards, f"{title!r} is not on the page"
    shown = {seconds: format_duration(seconds) for seconds in (60, 120, 180, 360)}
    return cards[0]["track_count_preview"], next(
        (seconds for seconds, text in shown.items() if text == cards[0]["total_duration_display"]), None)


def _watch(fixture, monkeypatch, *, changed=(), deleted=()):
    """A watcher event for these files, reconciled and published as the watcher's owners run it."""
    from music_app.services import state
    from music_app.services.targeted_library_reconciliation import TargetedLibraryReconciler

    by_path = {Path(entry["path"]): entry for entry in changed}
    # The reconciler re-reads the album's other files too: they read as they were saved.
    current = {Path(entry["path"]): entry for entry in fixture.tracks} | by_path
    for path in deleted:
        Path(path).unlink()
    result = TargetedLibraryReconciler(
        fixture.config, repository=fixture.adapter, root_definitions=fixture.roots,
        metadata_reader=lambda path: {**current[Path(path)], "path": str(path)}, wait=lambda _seconds: None,
    ).reconcile(SimpleNamespace(root_id="repair-main", paths=tuple(by_path), deleted_paths=tuple(map(Path, deleted)),
                                deleted_subtrees=(), moves=()))
    scheduled = []
    original = state.queue_journaled_relation_drain
    monkeypatch.setattr(state, "queue_journaled_relation_drain",
                        lambda config: scheduled.append(original(config, connect=isolatedPostgres._connect)))
    state.invalidate_targeted_library_projections({}, fixture.config, revision=result.revision,
                                                  affected_album_keys=result.affected_album_keys)
    for future in scheduled:
        future.result(timeout=30)
    monkeypatch.undo()


def _scan(fixture, entries):
    """A full scan of the library as it now is, then the publication production queues after it."""
    fixture.adapter.save_snapshot({entry["path"]: entry for entry in entries}, "rollup-scan", 2.0,
                                  observed_library_root_ids={root["id"] for root in fixture.roots})
    _finish_live_reconciliation(fixture.config)


def _retimed(entry, seconds):
    Path(entry["path"]).write_bytes(b"media fixture, re-encoded")
    stat = Path(entry["path"]).stat()
    return {**entry, "duration_seconds": seconds, "mtime": stat.st_mtime, "size": stat.st_size}


@pytest.fixture
def album(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    fixture.tracks = [fixture.entry(f"Owner/{ALBUM}/{number:02}.flac", album=ALBUM) for number in (1, 2)]
    fixture.seed(*fixture.tracks)
    _finish_live_reconciliation(fixture.config)
    assert _rollups(fixture)[ALBUM] == (2, 120)
    return fixture


@pytest.mark.parametrize("owner", ["watcher", "scan"])
def test_live_an_added_track_counts_in_its_albums_rollup(album, monkeypatch, owner):
    added = album.entry(f"Owner/{ALBUM}/03.flac", album=ALBUM)
    if owner == "watcher":
        _watch(album, monkeypatch, changed=[added])
    else:
        _scan(album, [*album.tracks, added])
    assert _rollups(album)[ALBUM] == (3, 180)
    assert _card(album, ALBUM) == (3, 180)


@pytest.mark.parametrize("owner", ["watcher", "scan"])
def test_live_a_removed_track_leaves_its_albums_rollup(album, monkeypatch, owner):
    if owner == "watcher":
        _watch(album, monkeypatch, deleted=[album.tracks[1]["path"]])
    else:
        Path(album.tracks[1]["path"]).unlink()
        _scan(album, album.tracks[:1])
    assert _rollups(album)[ALBUM] == (1, 60)
    assert _card(album, ALBUM) == (1, 60)


@pytest.mark.parametrize("owner", ["watcher", "scan"])
def test_live_a_track_made_ineligible_leaves_its_albums_rollup(album, monkeypatch, owner):
    interview = {**album.tracks[1], "exception_type": "interview"}
    if owner == "watcher":
        _watch(album, monkeypatch, changed=[interview])
    else:
        _scan(album, [album.tracks[0], interview])
    assert _rollups(album)[ALBUM] == (1, 60)
    assert _card(album, ALBUM) == (1, 60)


@pytest.mark.parametrize("owner", ["watcher", "scan"])
def test_live_a_retimed_track_changes_its_albums_duration(album, monkeypatch, owner):
    retimed = _retimed(album.tracks[1], 300)
    if owner == "watcher":
        _watch(album, monkeypatch, changed=[retimed])
    else:
        _scan(album, [album.tracks[0], retimed])
    assert _rollups(album)[ALBUM] == (2, 360)
    assert _card(album, ALBUM) == (2, 360)


def test_live_a_save_carries_its_tracks_rollup_to_the_album_it_moves_them_to(album):
    """A structural Edit Tags save moves the album's tracks to a new title: the new album's entry counts them."""
    from tests.py.test_edits_always_save_postgres import _rename

    from tests.py.test_gallery_membership_catch_up_postgres import _settle

    _rename(album, "Renamed Rollup Album")
    _settle(album)  # the journaled drain the save queued
    rollups = _rollups(album)
    assert ALBUM not in rollups
    assert rollups["Renamed Rollup Album"] == (2, 120)
    assert _card(album, "Renamed Rollup Album") == (2, 120)
