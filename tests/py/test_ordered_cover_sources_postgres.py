"""Saved cover selections' sources, read by key in real Postgres (migration 0381, owner option C, 2026-12-15).

The row trigger keeps library.ordered_cover_sources in step with each album's saved selection; the background
pass records each source's file identity; the cover replace/delete owner check reads only the albums whose
sources match the touched file by path or identity, plus any source not yet identified, at any library size.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from uuid import uuid4

import pytest

from music_app.services import ordered_cover_sources as sources
from music_app.services import storage_devices
from tests.e2e.support import isolatedPostgres
from tests.py.bounded_interactions import OperationCounts, _count_scanned_rows
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)


@pytest.fixture(autouse=True)
def _persistent_test_volume(monkeypatch, tmp_path):
    probe = tmp_path / "probe"
    probe.write_bytes(b"x")
    if probe.stat().st_ino == 0:
        pytest.skip("The test filesystem reports no file index.")
    monkeypatch.setattr(storage_devices, "volume_supports_file_ids", lambda path, device: True)


def _albums(fixture, count: int) -> list[int]:
    fixture.seed(*[fixture.entry(f"Artist {index:04d}/Album {index:04d}/01.flac", artist=f"Artist {index:04d}",
                                 album=f"Album {index:04d}") for index in range(count)])
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return [row["id"] for row in connection.execute("select id from library.local_albums order by id")]


def _image(folder: Path, name: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(name.encode())
    return path


def _select(connection, album_id: int, *paths, primary=None) -> None:
    items = [{"selection_id": str(uuid4()), "kind": "local", "path": str(path)} for path in paths]
    connection.execute(
        "update library.local_albums set cover_path = %s, metadata = coalesce(metadata, '{}'::jsonb)"
        " || jsonb_build_object('selected_covers', %s::jsonb, 'selected_covers_revision', 1) where id = %s",
        (str(primary if primary is not None else paths[0]) if paths or primary else None, json.dumps(items), album_id),
    )


def _rows(fixture, album_id: int) -> dict[str, tuple[object, bool]]:
    """Each source path: its recorded file object id, and whether it still waits for the pass."""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return {row["source_path"]: (row["file_object_id"], row["waiting"]) for row in connection.execute(
            "select sources.source_path, sources.file_object_id, waits.album_id is not null as waiting"
            " from library.ordered_cover_sources sources left join library.ordered_cover_source_waits waits"
            " using (album_id, source_path) where sources.album_id = %s", (album_id,))}


def _record_all(fixture) -> None:
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        while sources.record_batch(connection, limit=50):
            pass


def _owners(fixture, *paths) -> set[int]:
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        return {row["album_id"] for row in sources.load_source_owners(connection, [Path(path) for path in paths])}


def test_live_the_trigger_keeps_each_albums_sources_and_their_recorded_identity(watcher_repair_inventory, tmp_path):
    fixture = watcher_repair_inventory
    album_id = _albums(fixture, 1)[0]
    front, back, other = (_image(tmp_path / "art", name) for name in ("front.jpg", "back.jpg", "other.jpg"))
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        _select(connection, album_id, front, back)
    assert _rows(fixture, album_id) == {str(front): (None, True), str(back): (None, True)}
    _record_all(fixture)
    recorded = _rows(fixture, album_id)
    assert all(object_id and not waiting for object_id, waiting in recorded.values()), recorded

    # A changed selection drops the removed source, keeps the kept one's identity and waits on the new one.
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        _select(connection, album_id, front, other)
    changed = _rows(fixture, album_id)
    assert changed == {str(front): recorded[str(front)], str(other): (None, True)}

    # An unrelated metadata change leaves the rows alone; dropping the selection drops them.
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("update library.local_albums set metadata = metadata || '{\"note\": 1}' where id = %s",
                            (album_id,))
        assert _rows(fixture, album_id) == changed
        connection.execute("update library.local_albums set metadata = metadata - 'selected_covers'"
                           " - 'selected_covers_revision' where id = %s", (album_id,))
    assert _rows(fixture, album_id) == {}


def test_live_the_owner_read_finds_path_link_unidentified_and_unplaceable_sources(watcher_repair_inventory, tmp_path):
    fixture = watcher_repair_inventory
    by_path, by_hard_link, by_symlink, unrelated, waiting, unplaceable = _albums(fixture, 6)
    art = tmp_path / "art"
    shared, linked_target, symlink_target, own = (
        _image(art, name) for name in ("shared.jpg", "linked.jpg", "target.jpg", "own.jpg"))
    hard_link = art / "hard-link.jpg"
    os.link(linked_target, hard_link)
    symlink = art / "symlink.jpg"
    try:
        symlink.symlink_to(symlink_target)
    except OSError:
        symlink = None
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        _select(connection, by_path, shared)
        _select(connection, by_hard_link, hard_link)
        if symlink is not None:
            _select(connection, by_symlink, symlink)
        _select(connection, unrelated, own)
    _record_all(fixture)

    assert _owners(fixture, shared) == {by_path}
    assert _owners(fixture, linked_target) == {by_hard_link}, "a hard link is the same file"
    if symlink is not None:
        assert _owners(fixture, symlink_target) == {by_symlink}, "a symbolic link reaches the same file"
    assert _owners(fixture, art / "nobody.jpg") == set()

    # Not yet identified, or a source the app cannot place: read on every check until the exact check decides.
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        _select(connection, waiting, _image(art, "new.jpg"))
        _select(connection, unplaceable, "covers/relative.jpg", primary=str(_image(art, "primary.jpg")))
    assert _rows(fixture, unplaceable).keys() == {"", str(art / "primary.jpg")}
    assert _owners(fixture, art / "nobody.jpg") == {waiting, unplaceable}
    _record_all(fixture)
    assert _owners(fixture, art / "nobody.jpg") == {unplaceable}


def test_live_the_owner_read_reads_the_same_rows_at_any_library_size(watcher_repair_inventory, tmp_path):
    fixture = watcher_repair_inventory
    art = tmp_path / "art"
    target = _image(art, "target.jpg")
    scanned: dict[int, int] = {}
    album_ids: list[int] = []
    for count in (20, 400):
        album_ids = _albums(fixture, count)
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            for index, album_id in enumerate(album_ids):
                # Every album has a saved selection; one of them uses the target.
                _select(connection, album_id, target if index == 0 else _image(art, f"cover-{index:04d}.jpg"))
            connection.execute("analyze library.ordered_cover_sources")
        _record_all(fixture)
        with isolatedPostgres._connect(fixture.runtime_url) as connection:
            counts = OperationCounts()
            identity = storage_devices.file_identity(target, os.stat(target))
            _count_scanned_rows(connection, counts, sources._OWNERS_SQL, {
                "paths": [str(target)], "volume_ids": [identity[0]], "object_ids": [str(identity[1])]})
        scanned[count] = counts.scanned_rows
        assert _owners(fixture, target) == {album_ids[0]}
    # No growth: on a tiny table the planner may scan it whole, so the small size can read more.
    assert scanned[400] <= scanned[20], scanned


def test_live_a_later_wake_records_only_the_waiting_sources_at_production_library_size(
    watcher_repair_inventory, tmp_path, monkeypatch,
):
    """The owner's contract: after the first pass (a one-time backfill, with progress), a wake stats only the
    sources added since and reads them by key, however many albums have a saved selection."""
    from tests.py.bounded_interactions import CountingConnection, measure_scale_pair
    from tests.py.filesystem_operation_counting import count_filesystem_and_media

    fixture = watcher_repair_inventory
    art = tmp_path / "art"
    changed = 3

    def run(album_count: int) -> OperationCounts:
        album_ids = _albums(fixture, album_count)
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            for index, album_id in enumerate(album_ids):
                _select(connection, album_id, _image(art, f"cover-{index:04d}.jpg"))
        _record_all(fixture)
        with isolatedPostgres._connect(fixture.setup_url) as connection:
            for index, album_id in enumerate(album_ids[:changed]):
                _select(connection, album_id, _image(art, f"new-{album_count}-{index}.jpg"))
            connection.execute("analyze library.ordered_cover_sources")
        progress: list[dict[str, object]] = []
        owner = sources.OrderedCoverSourceIdentityOwner({}, progress=progress.append)
        counts = OperationCounts()
        with isolatedPostgres._connect(fixture.runtime_url) as raw:
            with count_filesystem_and_media(monkeypatch, counts):
                owner.run_pass(CountingConnection(raw, counts, scan_rows=True))
            assert sources.backlog(raw) == 0
        assert progress[0] == sources.progress_fields(0, changed) and progress[-1] == sources.progress_fields()
        print(f"cover source wake at {album_count} albums: scanned_rows={counts.scanned_rows} "
              f"sql_statements={counts.sql_statements} stat_calls={counts.stat_calls}")
        return counts

    measure_scale_pair(
        interaction_id="py:services/ordered_cover_sources.py#OrderedCoverSourceIdentityOwner._run",
        small=20,
        large=1_000,
        run=run,
        budgets={"stat_calls": changed, "open_calls": 0, "sql_statements": 4, "scanned_rows": 29},
        growth=("scanned_rows", 0),
    )
