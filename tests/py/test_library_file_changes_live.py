"""A file change of the app's own is published in its step's transaction (library_file_changes), on real
isolated PostgreSQL: right after the commit, with no scan, watcher pass, journal drain or separation pass, the
track plays its new file under the same id, keeps what is stored for it, its loop follows the song, the old file
row is gone, and the album is published (its journal consumed). A second scan of the same files changes nothing.
"""
from __future__ import annotations

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import album_identity_lineage_inventory  # noqa: F401 (live fixture)
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)


def _album(fixture, folder, count):
    entries = []
    for number in range(1, count + 1):
        entry = fixture.entry(f"Tessaly Drift/{folder}/{number:02}.flac", album="Halcyon Wire")
        entry.update(title=f"Wire song {number}", track_number=number, duration_seconds=200 + number)
        entries.append(entry)
    return entries


def _track(connection, path):
    return connection.execute(
        """select tracks.id, tracks.track_key, tracks.album_id from library.local_tracks tracks
           join library.local_track_files files on files.track_id = tracks.id
           where files.private_path = %s""", (path,)).fetchone()


_FILE_ROW_SQL = """select xmin::text as version, track_id, library_root_id, relative_path, file_size_bytes,
                          modified_at, file_volume_id, file_object_id, metadata
                   from library.local_track_files where private_path = %s"""


def _apply(fixture, change):
    from music_app.services.library_file_changes import apply_file_change
    from music_app.services.relation_projection_postgres import inventory_publication_advisory_lock_sql

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        library_id = connection.execute("select id from library.libraries order by id limit 1").fetchone()["id"]
        connection.execute(inventory_publication_advisory_lock_sql())
        result = apply_file_change(connection, library_id, change, config=fixture.config)
        connection.commit()
    return library_id, result


def test_live_a_song_given_its_own_file_keeps_its_track_rating_and_loop_and_is_published_at_once(
        watcher_repair_inventory):
    from music_app.services.library_file_changes import FileChange

    fixture = watcher_repair_inventory
    image = _album(fixture, "Halcyon Wire", 2)
    fixture.seed(*image)
    song = fixture.entry("Tessaly Drift/Halcyon Wire/01 - Wire song 1.flac", album="Halcyon Wire")
    song.update(title="Wire song 1", track_number=1, duration_seconds=201)
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        before = _track(connection, image[0]["path"])
        account = connection.execute("select id from app.accounts order by id limit 1").fetchone()["id"]
        connection.execute("""insert into app.track_preferences (account_id, library_id, track_key, rating)
                              select %s, library_id, track_key, 5 from library.local_tracks where id = %s""",
                           (account, before["id"]))
        # A loop on the old file, from 40 s to past the song's end in its new file of 201 s.
        connection.execute("""insert into app.saved_loops (account_id, library_id, track_id, loop_key,
                                source_private_path, start_seconds, end_seconds)
                              select %s, library_id, id, 'wire-loop', %s, 40, 300
                              from library.local_tracks where id = %s""",
                           (account, image[0]["path"], before["id"]))
        # A loop wholly after the song in the old file (the song is 30 s to 231 s there).
        connection.execute("""insert into app.saved_loops (account_id, library_id, track_id, loop_key,
                                source_private_path, start_seconds, end_seconds)
                              select %s, library_id, id, 'wire-late-loop', %s, 300, 320
                              from library.local_tracks where id = %s""",
                           (account, image[0]["path"], before["id"]))
        connection.commit()
    library_id, result = _apply(fixture, FileChange(
        action="Split", album_id=before["album_id"], files=(song,), tracks=((before["id"], song["path"], 30.0),),
        gone=(image[0]["path"],), message="Halcyon Wire: song 1 has its own file."))
    assert (result["tracks"], result["files"], result["gone"], result["loops_clipped"], result["loops_outside"]) == (
        1, 1, 1, 1, 1)

    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        after = _track(connection, song["path"])
        assert after["id"] == before["id"] and after["track_key"] == song["path"], "the same track, re-keyed"
        assert _track(connection, image[0]["path"]) is None, "the old file row is gone"
        entry = connection.execute(
            "select metadata #>> '{scan_cache,file_entry,path}' as path from library.local_track_files"
            " where private_path = %s", (song["path"],)).fetchone()["path"]
        assert entry == song["path"], "its scan entry is stored, so a scan finds nothing to change"
        rating = connection.execute("select rating from app.track_preferences where track_key = %s",
                                    (song["path"],)).fetchone()["rating"]
        loop = connection.execute("select source_private_path, start_seconds, end_seconds from app.saved_loops"
                                  " where loop_key = 'wire-loop'").fetchone()
        journal = connection.execute("select count(*) as count from library.local_relation_dirty_albums"
                                     " where album_id = %s", (before["album_id"],)).fetchone()["count"]
        late = connection.execute("select source_private_path, start_seconds, end_seconds, metadata"
                                  " from app.saved_loops where loop_key = 'wire-late-loop'").fetchone()
        named = connection.execute(
            "select track_id from library.local_track_file_moves where old_path_key = library.local_path_key(%s)",
            (image[0]["path"],)).fetchone()
        written = connection.execute(_FILE_ROW_SQL, (song["path"],)).fetchone()
        logged = [row["payload"]["event_type"] for row in connection.execute(
            "select payload from ops.log_history_events where library_id = %s order by revision",
            (library_id,)).fetchall()]
    assert rating == 5
    assert (loop["source_private_path"], float(loop["start_seconds"]), float(loop["end_seconds"])) == (
        song["path"], 10.0, 201.0), "rebased by the song's start, clipped at its end"
    assert late["source_private_path"] is None, "kept, but no longer naming a file that is gone"
    assert (float(late["start_seconds"]), float(late["end_seconds"])) == (300.0, 320.0)
    assert late["metadata"]["outside_song"]["song_start_seconds"] == 30.0
    assert named is not None and named["track_id"] == before["id"], "the old path names the song that starts it"
    assert journal == 0, "published in the step's own transaction"
    assert logged[-3:] == ["file_change", "loop_clipped", "loop_outside_song"]

    # The next scan of the same files changes nothing: the row the change wrote is the one a scan writes.
    fixture.adapter.save_snapshot({entry["path"]: entry for entry in (song, *image[1:])}, "watcher-repair", 2.0,
                                  observed_library_root_ids={root["id"] for root in fixture.roots})
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        rescanned = connection.execute(_FILE_ROW_SQL, (song["path"],)).fetchone()
    assert rescanned["version"] == written["version"], f"the scan rewrote the row: {written} -> {rescanned}"


def test_live_a_converted_file_s_old_path_names_its_track(watcher_repair_inventory):
    from music_app.services.library_file_changes import FileChange

    fixture = watcher_repair_inventory
    files = _album(fixture, "Halcyon Wire", 2)
    fixture.seed(*files)
    converted = {**files[1], "path": files[1]["path"].replace(".flac", ".opus")}
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        before = _track(connection, files[1]["path"])
    _apply(fixture, FileChange(action="Converted", album_id=before["album_id"], files=(converted,),
                               tracks=((before["id"], converted["path"], 0.0),), gone=(files[1]["path"],)))
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        assert _track(connection, converted["path"])["id"] == before["id"]
        assert connection.execute(
            "select track_id from library.local_track_file_moves where old_path_key = library.local_path_key(%s)",
            (files[1]["path"],)).fetchone()["track_id"] == before["id"]


def test_live_a_reference_to_a_replaced_file_row_plays_on_from_its_track_s_new_file(watcher_repair_inventory):
    """A song paused past its claim, queued or preloaded keeps a reference to the file row the step replaced."""
    from music_app.services.library_file_changes import FileChange
    from music_app.services.playback_references import PlaybackContractError, PlaybackReferenceService

    fixture = watcher_repair_inventory
    files = _album(fixture, "Halcyon Wire", 2)
    fixture.seed(*files)
    converted = {**files[1], "path": files[1]["path"].replace(".flac", ".opus")}
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        before = _track(connection, files[1]["path"])
        old_file = connection.execute("select id from library.local_track_files where private_path = %s",
                                      (files[1]["path"],)).fetchone()["id"]
    library_id, _result = _apply(fixture, FileChange(
        action="Converted", album_id=before["album_id"], files=(converted,),
        tracks=((before["id"], converted["path"], 0.0),), gone=(files[1]["path"],)))
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        followed = PlaybackReferenceService._file_row(connection, library_id, file_id=old_file)
        assert followed["private_path"] == converted["path"], "the replaced row's id names its track"
        assert PlaybackReferenceService._file_row(connection, library_id, track_id=before["id"])[
            "private_path"] == converted["path"], "a split segment's track plays from its own file"
        try:
            PlaybackReferenceService._file_row(connection, library_id, file_id=old_file + 100000)
        except PlaybackContractError as error:
            assert error.status_code == 404
        else:
            raise AssertionError("a row nothing replaced is still not found")
        connection.execute("update library.local_track_file_moves set expires_at = now() - interval '1 second'")
        try:
            PlaybackReferenceService._file_row(connection, library_id, file_id=old_file)
        except PlaybackContractError:
            pass
        else:
            raise AssertionError("an expired move names nothing")
        connection.rollback()


_READS = """select coalesce(sum(seq_tup_read + coalesce(idx_tup_fetch, 0)), 0)::bigint as read
            from pg_stat_xact_user_tables"""
_SEED_1000_ALBUMS = r"""
    with albums as (
      insert into library.local_albums (library_id, album_key, title)
      select %(library)s, 'rows album ' || n, 'Rows Album ' || n from generate_series(1, 1000) n
      returning id),
    tracks as (
      insert into library.local_tracks (library_id, album_id, track_key, title, duration_seconds)
      select %(library)s, albums.id, 'C:\Rows' || albums.id || '' || n || '.flac', 'Song ' || n, 200
      from albums cross join generate_series(1, 10) n returning id, track_key),
    files as (
      insert into library.local_track_files (track_id, private_path)
      select id, track_key from tracks returning track_id, private_path)
    insert into app.saved_loops (library_id, track_id, loop_key, source_private_path, start_seconds, end_seconds)
    select %(library)s, track_id, 'rows-' || track_id, private_path, 10, 20 from files
"""


def test_live_the_change_s_lookups_read_by_key_at_1000_albums_with_and_without_statistics(
        album_identity_lineage_inventory, capsys):
    from music_app.services import library_file_changes as changes

    fixture = album_identity_lineage_inventory
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(_SEED_1000_ALBUMS, {"library": fixture.library_id})
        connection.commit()
        track = connection.execute("select id, track_key from library.local_tracks where track_key like 'C:%%'"
                                   " order by id limit 1").fetchone()
        keyed = {"library_id": fixture.library_id, "track_ids": [track["id"]],
                 "paths": [track["track_key"].replace(".flac", ".opus")], "offsets": [0.0],
                 "gone": [track["track_key"]]}
        measured = {}
        for label in ("without statistics", "with statistics"):
            if label == "with statistics":
                connection.execute("analyze library.local_tracks, library.local_track_files, app.saved_loops")
                connection.commit()
            for name in ("_CONFLICTS_SQL", "_REKEY_SQL", "_GONE_TRACKS_SQL", "_REBASE_LOOPS_SQL"):
                before = connection.execute(_READS).fetchone()["read"]
                connection.execute(getattr(changes, name), keyed)
                measured[(label, name)] = connection.execute(_READS).fetchone()["read"] - before
            connection.rollback()
    with capsys.disabled():
        print("\napply_file_change rows read at 1,000 albums (10,000 tracks): " + "; ".join(
            f"{label} {name.strip('_').removesuffix('_SQL').lower()} {count}"
            for (label, name), count in measured.items()))
    assert max(measured.values()) <= 20, measured


def test_live_a_relocated_file_is_published_in_its_step_and_keeps_its_file_row(watcher_repair_inventory):
    from music_app.services.musicbrainz_file_steps import finish_relocations, record_step

    fixture = watcher_repair_inventory
    files = _album(fixture, "Loose", 1)
    fixture.seed(*files)
    target = fixture.entry("Tessaly Drift/Halcyon Wire/01.flac", album="Halcyon Wire")["path"]
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        from music_app.services.relation_projection_postgres import inventory_publication_advisory_lock_sql

        before = _track(connection, files[0]["path"])
        file_id = connection.execute("select id from library.local_track_files where private_path = %s",
                                     (files[0]["path"],)).fetchone()["id"]
        library_id = connection.execute("select id from library.libraries order by id limit 1").fetchone()["id"]
        move = {"source": files[0]["path"], "target": target, "temp": target + ".part",
                "relative_path": "Tessaly Drift/Halcyon Wire/01.flac", "root_id": "repair-main",
                "track_id": before["id"]}
        step = record_step(connection, library_id=library_id, album_key="halcyon wire", kind="relocate",
                           moves=[move], request_id=None)
        connection.commit()
        connection.execute(inventory_publication_advisory_lock_sql())
        finish_relocations(connection, step, [move], library_id=library_id, config=fixture.config)
        connection.commit()
        after = _track(connection, target)
        kept_file = connection.execute("select id from library.local_track_files where private_path = %s",
                                       (target,)).fetchone()["id"]
        journal = connection.execute("select count(*) as count from library.local_relation_dirty_albums"
                                     " where album_id = %s", (before["album_id"],)).fetchone()["count"]
        moved_path = connection.execute(
            "select track_id from library.local_track_file_moves where old_path_key = library.local_path_key(%s)",
            (files[0]["path"],)).fetchone()["track_id"]
    assert after["id"] == before["id"] and kept_file == file_id, "the same track and file row"
    assert journal == 0, "published in the step's own transaction"
    assert moved_path == before["id"], "the old path still names its track"


def test_live_a_begun_file_change_publishes_without_beginning_again(watcher_repair_inventory):
    from music_app.services.library_file_changes import (
        FileChange, apply_file_change, begin_file_change, begin_file_change_sql)

    fixture = watcher_repair_inventory
    files = _album(fixture, "Loose", 1)
    fixture.seed(*files)
    target = fixture.entry("Tessaly Drift/Quiet Lantern/01.flac", album="Quiet Lantern")["path"]

    class Counting:
        def __init__(self, connection):
            self.connection, self.begins = connection, 0

        def execute(self, sql, *args, **kwargs):
            self.begins += str(sql) == begin_file_change_sql()
            return self.connection.execute(sql, *args, **kwargs)

        def __getattr__(self, name):
            return getattr(self.connection, name)

    revision = fixture.adapter.load_inventory_mutation_revision()
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        before = _track(connection, files[0]["path"])
        library_id = connection.execute("select id from library.libraries order by id limit 1").fetchone()["id"]
        assert begin_file_change(connection, library_id) == revision + 1
        counting = Counting(connection)
        apply_file_change(counting, library_id, FileChange(action="Moved", moves=(
            {"old_path": files[0]["path"], "new_path": target, "relative_path": "Tessaly Drift/Quiet Lantern/01.flac"},
        )), config=fixture.config, begun=True)
        connection.commit()
        after = _track(connection, target)
    assert counting.begins == 0
    assert after["id"] == before["id"], "published as without begun"
    assert fixture.adapter.load_inventory_mutation_revision() == revision + 1, "the revision moved once"


def test_live_begin_file_change_locks_the_inventory_then_the_relations_then_moves_the_revision(
        watcher_repair_inventory):
    import threading

    from music_app.services.library_file_changes import begin_file_change
    from music_app.services.relation_projection_postgres import (
        inventory_publication_advisory_lock_sql, relation_projection_advisory_lock_sql)

    fixture = watcher_repair_inventory
    fixture.seed(*_album(fixture, "Loose", 1))
    with isolatedPostgres._connect(fixture.runtime_url) as probe:
        library_id = probe.execute("select id from library.libraries order by id limit 1").fetchone()["id"]

    def waiting_begin(held_sql, other_lock_sql, *, other_free):
        """Hold one lock elsewhere, start begin_file_change, and look at what it holds while it waits."""
        with isolatedPostgres._connect(fixture.runtime_url) as holder, \
                isolatedPostgres._connect(fixture.runtime_url) as begin, \
                isolatedPostgres._connect(fixture.runtime_url) as probe:
            holder.execute(held_sql)
            pid = begin.execute("select pg_backend_pid() as pid").fetchone()["pid"]
            worker = threading.Thread(target=lambda: (begin_file_change(begin, library_id), begin.rollback()))
            worker.start()
            for _attempt in range(200):
                if probe.execute("select wait_event_type from pg_stat_activity where pid = %s",
                                 (pid,)).fetchone()["wait_event_type"] == "Lock":
                    break
                threading.Event().wait(0.05)
            else:
                raise AssertionError("begin_file_change never waited")
            free = probe.execute(other_lock_sql).fetchone()["free"]
            row = probe.execute("select id from library.libraries where id = %s for update skip locked",
                                (library_id,)).fetchone()
            probe.rollback()
            holder.rollback()
            worker.join(10)
            assert not worker.is_alive()
            assert free is other_free
            assert row is not None, "the library row is not updated before both locks are held"

    inventory, relation = inventory_publication_advisory_lock_sql(), relation_projection_advisory_lock_sql()
    try_relation = ("select pg_try_advisory_xact_lock(hashtextextended('album-haven:local-relation-projection', 0))"
                    " as free")
    try_inventory = "select pg_try_advisory_xact_lock(hashtext('album-haven:local-inventory-publication')) as free"
    # Waiting for the inventory lock: it holds neither the relation lock nor the library row yet.
    waiting_begin(inventory, try_relation, other_free=True)
    # Waiting for the relation lock: it already holds the inventory lock, and not the library row.
    waiting_begin(relation, try_inventory, other_free=False)
