"""A file step's handoff (0468, library_file_changes) on real isolated PostgreSQL. While a step runs, a scan
leaves the files it hands off alone: no new track for a written file, nothing for a replaced one. A scan that
finds every file of a proven step applies it whole, as the step's recovery would, once: the tracks keep their
ids. Until the originals are in the Recycle Bin, a scan does not add them back."""
from __future__ import annotations

from pathlib import Path

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)

STEP = 4101


def _album(fixture, extension):
    entries = []
    for number in range(1, 3):
        entry = fixture.entry(f"Orrin Vale/Glasswork/{number:02}.{extension}", album="Glasswork")
        entry.update(title=f"Glass song {number}", track_number=number, duration_seconds=190 + number)
        entries.append(entry)
    return entries


def _scan(fixture, *entries):
    # A full scan, then the reconcile that follows it, as at startup: a scan that changed the inventory leaves
    # its relations pending until then, and the next scan waits for that.
    fixture.seed(*entries)


def _tracks(connection):
    return [(row["id"], row["track_key"].rsplit("/", 1)[-1].rsplit("\\", 1)[-1]) for row in connection.execute(
        "select id, track_key from library.local_tracks where lower(title) like 'glass song%%' order by id")]


def _handoffs(connection):
    return sorted((row["kind"], row["path"].rsplit(".", 1)[-1]) for row in connection.execute(
        "select kind, path from library.track_file_handoffs"))


def _hand_off(fixture, flac, opus, *, proven):
    from music_app.services import library_file_changes as changes

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        library_id = connection.execute("select id from library.libraries order by id limit 1").fetchone()["id"]
        ids = {row["track_key"]: row["id"] for row in connection.execute(
            "select id, track_key from library.local_tracks where track_key = any(%s)",
            ([entry["path"] for entry in flac],))}
        album_id = connection.execute("select album_id from library.local_tracks where id = %s",
                                      (ids[flac[0]["path"]],)).fetchone()["album_id"]
        changes.hand_off(connection, library_id, STEP, album_id,
                         [(ids[old["path"]], new["path"], 0.0, old["path"]) for old, new in zip(flac, opus)])
        if proven:
            changes.prove_handoff(connection, library_id, STEP)
        connection.commit()
    return library_id, album_id


def test_live_a_scan_leaves_a_running_step_s_files_alone_until_the_step_is_proven(watcher_repair_inventory):
    fixture = watcher_repair_inventory
    flac, opus = _album(fixture, "flac"), _album(fixture, "opus")
    fixture.seed(*flac)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        before = _tracks(connection)
    _hand_off(fixture, flac, opus, proven=False)
    _scan(fixture, *flac, *opus)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _tracks(connection) == before, "no track for a written file of a step not proven"
        assert _handoffs(connection) == [("new", "opus"), ("new", "opus")]


def test_live_a_scan_that_finds_every_file_of_a_proven_step_applies_it_whole_once(watcher_repair_inventory):
    from music_app.services import library_file_changes as changes

    fixture = watcher_repair_inventory
    flac, opus = _album(fixture, "flac"), _album(fixture, "opus")
    fixture.seed(*flac)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        ids = [track_id for track_id, _name in _tracks(connection)]
    library_id, _album_id = _hand_off(fixture, flac, opus, proven=True)

    # One file of the step is not there yet: nothing is applied, both are left alone.
    _scan(fixture, *flac, opus[0])
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert [name for _id, name in _tracks(connection)] == ["01.flac", "02.flac"]

    # All there: applied whole, the same tracks on their new files.
    _scan(fixture, *flac, *opus)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _tracks(connection) == [(ids[0], "01.opus"), (ids[1], "02.opus")]
        assert _handoffs(connection) == [("original", "flac"), ("original", "flac")]
        assert changes.apply_handed_off(connection, library_id, STEP, {}) is None, "never applied twice"

    # The originals still on disk are not added back until they are in the Recycle Bin.
    _scan(fixture, *flac, *opus)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert [name for _id, name in _tracks(connection)] == ["01.opus", "02.opus"]
        changes.release_originals(connection, library_id, STEP)
        connection.commit()
        assert _handoffs(connection) == []
    _scan(fixture, *opus)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _tracks(connection) == [(ids[0], "01.opus"), (ids[1], "02.opus")], "the next scan changes nothing"


def test_live_the_step_s_own_apply_takes_its_handoff_over(watcher_repair_inventory):
    from music_app.services.library_file_changes import FileChange, apply_file_change
    from music_app.services.relation_projection_postgres import inventory_publication_advisory_lock_sql

    fixture = watcher_repair_inventory
    flac, opus = _album(fixture, "flac"), _album(fixture, "opus")
    fixture.seed(*flac)
    library_id, album_id = _hand_off(fixture, flac, opus, proven=True)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        ids = [track_id for track_id, _name in _tracks(connection)]
        connection.execute(inventory_publication_advisory_lock_sql())
        apply_file_change(connection, library_id, FileChange(
            action="Converted", album_id=album_id, step_id=STEP, files=tuple(opus),
            tracks=tuple((track_id, entry["path"], 0.0) for track_id, entry in zip(ids, opus)),
            gone=tuple(entry["path"] for entry in flac)), config=fixture.config)
        connection.commit()
        assert _handoffs(connection) == [("original", "flac"), ("original", "flac")]
        assert _tracks(connection) == [(ids[0], "01.opus"), (ids[1], "02.opus")]


def test_live_a_scan_whose_step_was_proven_between_its_reads_builds_from_the_handoff_under_the_lock(
        watcher_repair_inventory, monkeypatch):
    from music_app.services import library_file_changes as changes

    fixture = watcher_repair_inventory
    flac, opus = _album(fixture, "flac"), _album(fixture, "opus")
    fixture.seed(*flac)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        ids = [track_id for track_id, _name in _tracks(connection)]
    library_id, _album_id = _hand_off(fixture, flac, opus, proven=False)
    first_read = changes.handed_off
    reads = []

    def step_proven_after_the_first_read(connection, entries, **options):
        handed = first_read(connection, entries, **options)
        reads.append(handed)
        if len(reads) == 1:
            # The step finishes writing while the scan builds its rows, before the scan takes the lock.
            with isolatedPostgres._connect(fixture.runtime_url) as step:
                changes.prove_handoff(step, library_id, STEP)
                step.commit()
        return handed

    monkeypatch.setattr(changes, "handed_off", step_proven_after_the_first_read)
    _scan(fixture, *flac, *opus)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert len(reads) >= 2 and not reads[1].same(reads[0])
        assert _tracks(connection) == [(ids[0], "01.opus"), (ids[1], "02.opus")], (
            "applied under the lock from the second read, the originals not written back")


def test_live_a_scan_whose_step_applied_itself_between_its_reads_is_superseded(
        watcher_repair_inventory, monkeypatch):
    from music_app.services import library_file_changes as changes
    from music_app.services.relation_projection_postgres import inventory_publication_advisory_lock_sql
    from music_app.services.scan_cache_persistence import ScanCacheInventorySuperseded

    fixture = watcher_repair_inventory
    flac, opus = _album(fixture, "flac"), _album(fixture, "opus")
    fixture.seed(*flac)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        ids = [track_id for track_id, _name in _tracks(connection)]
    library_id, album_id = _hand_off(fixture, flac, opus, proven=False)
    first_read = changes.handed_off
    reads = []

    def step_applies_after_the_first_read(connection, entries, **options):
        handed = first_read(connection, entries, **options)
        reads.append(handed)
        if len(reads) == 1:
            with isolatedPostgres._connect(fixture.runtime_url) as step:
                step.execute(inventory_publication_advisory_lock_sql())
                changes.apply_file_change(step, library_id, changes.FileChange(
                    action="Converted", album_id=album_id, step_id=STEP, files=tuple(opus),
                    tracks=tuple((track_id, entry["path"], 0.0) for track_id, entry in zip(ids, opus)),
                    gone=tuple(entry["path"] for entry in flac)), config=fixture.config)
                step.commit()
        return handed

    monkeypatch.setattr(changes, "handed_off", step_applies_after_the_first_read)
    # The step's apply moved the inventory revision: the scan writes nothing and its caller merges (scan_state).
    try:
        fixture.adapter.save_snapshot({entry["path"]: entry for entry in (*flac, *opus)}, "watcher-repair", 2.0,
                                      observed_library_root_ids={root["id"] for root in fixture.roots})
    except ScanCacheInventorySuperseded:
        pass
    else:
        raise AssertionError("a scan prepared before the step applied is superseded")
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _tracks(connection) == [(ids[0], "01.opus"), (ids[1], "02.opus")], "the step's files kept"
        assert connection.execute("select count(*) as count from library.local_track_files"
                                  " where private_path = any(%s)",
                                  ([entry["path"] for entry in opus],)).fetchone()["count"] == 2


def test_live_another_step_cannot_take_over_a_handed_off_path(watcher_repair_inventory):
    from music_app.services import library_file_changes as changes

    fixture = watcher_repair_inventory
    flac, opus = _album(fixture, "flac"), _album(fixture, "opus")
    fixture.seed(*flac)
    library_id, album_id = _hand_off(fixture, flac, opus, proven=False)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        track_id = _tracks(connection)[0][0]
        try:
            changes.hand_off(connection, library_id, STEP + 1, album_id,
                             [(track_id, opus[0]["path"], 0.0, flac[0]["path"])])
        except changes.FileChangeConflict:
            connection.rollback()
        else:
            raise AssertionError("a path another step handed off is refused")
        # The same step may hand its own path off again.
        changes.hand_off(connection, library_id, STEP, album_id, [(track_id, opus[0]["path"], 0.0, flac[0]["path"])])
        connection.commit()
        assert {row["step_id"] for row in connection.execute("select step_id from library.track_file_handoffs")} == {
            STEP}


def test_live_a_failed_step_s_release_lets_scans_read_its_paths_again(watcher_repair_inventory):
    from music_app.services import library_file_changes as changes

    fixture = watcher_repair_inventory
    flac, opus = _album(fixture, "flac"), _album(fixture, "opus")
    fixture.seed(*flac)
    library_id, _album_id = _hand_off(fixture, flac, opus, proven=False)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        changes.release_step(connection, library_id, STEP)
        connection.commit()
        assert _handoffs(connection) == []
    # One written file the failed step left: the next scan reads it as any file.
    _scan(fixture, *flac, opus[0])
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert sorted(name for _id, name in _tracks(connection)) == ["01.flac", "01.opus", "02.flac"]


def test_live_a_scan_that_listed_the_disk_before_a_whole_step_saves_the_step_s_files_not_its_originals(
        watcher_repair_inventory):
    import time

    from music_app.services import library_file_changes as changes
    from music_app.services.relation_projection_postgres import inventory_publication_advisory_lock_sql
    from music_app.services.scan_cache_persistence import ScanCacheInventorySuperseded
    from music_app.services.scan_state import _merge_newer_published_inventory

    fixture = watcher_repair_inventory
    flac, opus = _album(fixture, "flac"), _album(fixture, "opus")
    fixture.seed(*flac)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        ids = [track_id for track_id, _name in _tracks(connection)]
    # The scan starts and lists the disk: the originals, none of the step's files.
    started_at, revision = time.time() - 1, fixture.adapter.load_inventory_mutation_revision()
    listed = {entry["path"]: entry for entry in flac}

    # A whole step runs meanwhile: handed off, written, applied, originals recycled and released.
    library_id, album_id = _hand_off(fixture, flac, opus, proven=True)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        connection.execute(inventory_publication_advisory_lock_sql())
        changes.apply_file_change(connection, library_id, changes.FileChange(
            action="Converted", album_id=album_id, step_id=STEP, files=tuple(opus),
            tracks=tuple((track_id, entry["path"], 0.0) for track_id, entry in zip(ids, opus)),
            gone=tuple(entry["path"] for entry in flac)), config=fixture.config)
        connection.commit()
        for entry in flac:
            Path(entry["path"]).unlink()
        changes.release_originals(connection, library_id, STEP)
        connection.commit()

    options = dict(observed_library_root_ids={root["id"] for root in fixture.roots})
    try:
        fixture.adapter.save_snapshot(listed, "watcher-repair", 2.0, expected_inventory_mutation_revision=revision,
                                      **options)
    except ScanCacheInventorySuperseded:
        pass
    else:
        raise AssertionError("the step superseded the scan's listing")
    # The full scan's retry: the rows published since it started, the originals gone from library and disk.
    state = {"file_cache": dict(listed)}
    revision = _merge_newer_published_inventory(fixture.adapter, state, since=started_at, separate_release_keys=set())
    assert sorted(state["file_cache"]) == sorted(entry["path"] for entry in opus)
    fixture.adapter.save_snapshot(state["file_cache"], "watcher-repair", 2.0,
                                  expected_inventory_mutation_revision=revision, **options)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _tracks(connection) == [(ids[0], "01.opus"), (ids[1], "02.opus")]
        assert _handoffs(connection) == []


def test_live_a_proven_step_waits_while_its_original_is_playing(watcher_repair_inventory):
    from datetime import datetime, timedelta, timezone

    from music_app.services import library_file_changes as changes
    from music_app.services.playback_references import PlaybackReferenceService

    fixture = watcher_repair_inventory
    keyed = {**fixture.config, "hmac": {"secret": "s" * 32, "key_version": 1}}
    flac, opus = _album(fixture, "flac"), _album(fixture, "opus")
    fixture.seed(*flac)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        ids = [track_id for track_id, _name in _tracks(connection)]
        playing = connection.execute("select id from library.local_track_files where private_path = %s",
                                     (flac[1]["path"],)).fetchone()["id"]
    library_id, _album_id = _hand_off(fixture, flac, opus, proven=True)
    reference = PlaybackReferenceService(keyed)._reference(
        library_id, playing, datetime.now(timezone.utc) + timedelta(hours=1))
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        account = connection.execute("select id from app.accounts order by id limit 1").fetchone()["id"]
        connection.execute("""insert into app.playback_claims (account_id, library_id, client_id, client_surface,
                                token_digest, expires_at, track)
                              values (%s, %s, gen_random_uuid(), 'private_web', %s, now() + interval '30 seconds',
                                      jsonb_build_object('playbackRef', %s::text))""",
                           (account, library_id, b"d" * 32, reference))
        connection.commit()
        assert changes.originals_playing(connection, library_id, [entry["path"] for entry in flac], config=keyed) == {
            flac[1]["path"]}
        assert changes.originals_playing(connection, library_id, [flac[0]["path"]], config=keyed) == set()

    fixture.adapter._config = keyed  # The scan's config carries the playback key, as the app's does.
    _scan(fixture, *flac, *opus)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert [name for _id, name in _tracks(connection)] == ["01.flac", "02.flac"], (
            "it waits for the song: no track for the new files, the originals kept")
        assert connection.execute("select count(*) as count from library.local_track_files where private_path = any(%s)"
                                  " and scan_cache_stale is false", ([entry["path"] for entry in flac],)
                                  ).fetchone()["count"] == 2, "the originals are not marked missing"
        assert _handoffs(connection) == [("new", "opus"), ("new", "opus")]
        # The song stopped: the claim's lease ran out.
        connection.execute("update app.playback_claims set expires_at = now() - interval '1 second'")
        connection.commit()
    _scan(fixture, *flac, *opus)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _tracks(connection) == [(ids[0], "01.opus"), (ids[1], "02.opus")]


def _apply_step(fixture, flac, opus, ids, library_id, album_id):
    from music_app.services import library_file_changes as changes

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        try:
            result = changes.apply_file_change(connection, library_id, changes.FileChange(
                action="Converted", album_id=album_id, step_id=STEP, files=tuple(opus),
                tracks=tuple((track_id, entry["path"], 0.0) for track_id, entry in zip(ids, opus)),
                gone=tuple(entry["path"] for entry in flac)), config=fixture.config)
        except BaseException:
            connection.rollback()
            raise
        connection.commit()
    return result


def test_live_a_crash_inside_the_apply_leaves_the_handoff_as_it_was(watcher_repair_inventory, monkeypatch):
    fixture = watcher_repair_inventory
    flac, opus = _album(fixture, "flac"), _album(fixture, "opus")
    fixture.seed(*flac)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        before = _tracks(connection)
    library_id, album_id = _hand_off(fixture, flac, opus, proven=True)

    def crash(*_args, **_options):
        raise RuntimeError("the process stopped")

    monkeypatch.setattr("music_app.services.musicbrainz_file_steps.record_moved_paths", crash)
    try:
        _apply_step(fixture, flac, opus, [track_id for track_id, _name in before], library_id, album_id)
    except RuntimeError:
        pass
    else:
        raise AssertionError("the crash reaches the step")
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _tracks(connection) == before, "nothing of the apply committed"
        assert _handoffs(connection) == [("new", "opus"), ("new", "opus")], "its recovery or a scan applies it"
        assert connection.execute("select bool_and(proven) as proven from library.track_file_handoffs"
                                  ).fetchone()["proven"] is True


def test_live_an_apply_whose_relation_publication_is_deferred_still_takes_its_handoff_over(
        watcher_repair_inventory, monkeypatch):
    fixture = watcher_repair_inventory
    flac, opus = _album(fixture, "flac"), _album(fixture, "opus")
    fixture.seed(*flac)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        ids = [track_id for track_id, _name in _tracks(connection)]
    library_id, album_id = _hand_off(fixture, flac, opus, proven=True)

    def unready(*_args, **_options):
        raise RuntimeError("the relation baseline is not ready")

    drains = []
    monkeypatch.setattr("music_app.services.scoped_relation_projection.publish_affected_relation_projection", unready)
    monkeypatch.setattr("music_app.services.gallery_projection_postgres.queue_journaled_relation_drain", drains.append)
    result = _apply_step(fixture, flac, opus, ids, library_id, album_id)
    assert result["publication"] == {"relation_publication_deferred": True} and len(drains) == 1
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _tracks(connection) == [(ids[0], "01.opus"), (ids[1], "02.opus")]
        assert _handoffs(connection) == [("original", "flac"), ("original", "flac")]
        assert connection.execute("select count(*) as count from library.local_relation_dirty_albums"
                                  " where album_id = %s", (album_id,)).fetchone()["count"] >= 1, (
            "its album waits in the journal for the drain")
