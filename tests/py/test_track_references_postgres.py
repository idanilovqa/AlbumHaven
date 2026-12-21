"""Opaque track references against an explicitly isolated, migrated Postgres library."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import psycopg
import pytest

from music_app.services.cover_references import REFERENCE_PATTERN
from music_app.services.track_references import TrackReferenceStore
from tests.e2e.support import isolatedPostgres
from tests.py.test_cover_references_postgres import connect
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (fixture)
from tests.py.test_playback_native_postgres import playback_inventory  # noqa: F401 (fixture)

BACKFILL = Path(__file__).resolve().parents[2] / "migrations" / "postgres" / "0204_backfill_track_references.sql"


def store_for(fixture, **config):
    return TrackReferenceStore({**fixture.config, **config}, connect=connect)


def library_id(fixture) -> int:
    return fixture.actor.current_library_id


def named_rows(fixture, paths) -> int:
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        return connection.execute(
            "select count(*) as count from library.track_references where private_path = any(%s)", (list(paths),)
        ).fetchone()["count"]


def test_only_track_files_of_the_library_are_named_once_and_survive_a_restart(playback_inventory):
    fixture = playback_inventory
    tracks = list(fixture.paths)
    folder = str(Path(tracks[0]).parent)
    not_scanned = str(Path(tracks[0]).parent / "not-scanned.flac")

    first = store_for(fixture).references_for(library_id(fixture), [*tracks, folder, not_scanned])

    assert set(first) == set(tracks)
    assert all(REFERENCE_PATTERN.fullmatch(reference) for reference in first.values())
    assert len(set(first.values())) == len(tracks)
    restarted = store_for(fixture)
    assert restarted.references_for(library_id(fixture), tracks) == first
    assert restarted.paths_for(library_id(fixture), first.values()) == {reference: path for path, reference in first.items()}
    assert named_rows(fixture, [*tracks, folder, not_scanned]) == len(tracks)
    assert restarted.is_track_file(library_id(fixture), tracks[0])
    assert not store_for(fixture).is_track_file(library_id(fixture), folder)


def test_references_do_not_cross_libraries_and_malformed_ones_never_reach_the_database(playback_inventory):
    fixture = playback_inventory
    track = fixture.paths[0]
    reference = store_for(fixture).references_for(library_id(fixture), [track])[track]
    other_library = library_id(fixture) + 100_000

    assert store_for(fixture).references_for(other_library, [track]) == {}
    assert store_for(fixture).paths_for(other_library, [reference]) == {}
    assert not store_for(fixture).is_track_file(other_library, track)

    def refuse(*_args, **_kwargs):
        raise AssertionError("a malformed reference must not open a connection")

    guarded = TrackReferenceStore(fixture.config, connect=refuse)
    assert guarded.paths_for(library_id(fixture), ["", "short", "../../etc/passwd/0000000", reference + "x", None]) == {}


def test_one_response_costs_one_connection_and_a_named_or_missing_path_costs_none(playback_inventory):
    fixture = playback_inventory
    leases = []

    def counting(url, **kwargs):
        leases.append(kwargs.get("workload"))
        return connect(url)

    store = TrackReferenceStore(fixture.config, connect=counting)
    folder = str(Path(fixture.paths[0]).parent)
    store.references_for(library_id(fixture), [*fixture.paths, folder])
    store.references_for(library_id(fixture), [*fixture.paths, folder])
    assert store.is_track_file(library_id(fixture), fixture.paths[0])

    assert leases == ["track-references"]


def test_two_processes_naming_one_track_at_once_get_one_reference(playback_inventory):
    fixture = playback_inventory
    track = fixture.paths[1]
    barrier = Barrier(2)

    def name():
        store = store_for(fixture)
        barrier.wait()
        return store.references_for(library_id(fixture), [track])[track]

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(lambda _index: name(), range(2))

    assert first == second
    assert named_rows(fixture, [track]) == 1


def test_a_browse_only_instance_never_mints(playback_inventory):
    fixture = playback_inventory
    track = fixture.paths[1]

    assert store_for(fixture, SHARED_LIBRARY_BROWSE_ONLY=True).references_for(library_id(fixture), [track]) == {}
    assert named_rows(fixture, [track]) == 0


def test_the_runtime_role_may_name_but_never_rewrite_or_drop_a_reference(playback_inventory):
    fixture = playback_inventory
    track = fixture.paths[0]
    store_for(fixture).references_for(library_id(fixture), [track])

    for statement in (
        "update library.track_references set private_path = 'elsewhere' where private_path = %s",
        "delete from library.track_references where private_path = %s",
    ):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with isolatedPostgres._connect(fixture.config["ALBUM_HAVEN_APP_DATABASE_URL"]) as connection:
                connection.execute(statement, (track,))


def test_the_backfill_names_every_track_file_once_and_writes_nothing_else(playback_inventory):
    fixture = playback_inventory
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        before = connection.execute(
            "select f.id, f.private_path, f.metadata, t.id as track_id from library.local_track_files f "
            "join library.local_tracks t on t.id = f.track_id order by f.id"
        ).fetchall()
        for _run in range(2):
            connection.execute(BACKFILL.read_text(encoding="utf-8"))
        after = connection.execute(
            "select f.id, f.private_path, f.metadata, t.id as track_id from library.local_track_files f "
            "join library.local_tracks t on t.id = f.track_id order by f.id"
        ).fetchall()
        named = connection.execute(
            "select count(*) as count, count(distinct private_path) as paths from library.track_references"
        ).fetchone()

    assert after == before
    assert named["count"] == named["paths"] == len({row["private_path"] for row in before})


def test_a_moved_files_old_path_plays_the_file_its_track_has_now_until_its_row_expires(playback_inventory):
    fixture = playback_inventory
    track_path = list(fixture.paths)[0]
    old_path = str(Path(track_path).parent / "Shared" / "05 - Lantern.flac")
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        track_id = connection.execute(
            "select track_id from library.local_track_files where private_path = %s", (track_path,)).fetchone()["track_id"]
        connection.execute(
            "insert into library.local_track_file_moves (library_id, old_path_key, track_id, moved_at, expires_at)"
            " values (%s, library.local_path_key(%s), %s, now(), now() + interval '30 days')",
            (library_id(fixture), old_path, track_id))
    store = store_for(fixture)

    assert store.moved_path(library_id(fixture), old_path) == track_path
    assert store.moved_path(library_id(fixture), old_path.upper()) == track_path, "found by its path key"
    assert store.moved_path(library_id(fixture) + 1, old_path) is None, "never another library's"
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute("update library.local_track_file_moves set expires_at = now() - interval '1 second'")
    assert store.moved_path(library_id(fixture), old_path) is None, "an expired row names nothing"
