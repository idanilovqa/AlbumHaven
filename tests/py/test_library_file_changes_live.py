"""A file change of the app's own is published in its step's transaction (library_file_changes), on real
isolated PostgreSQL: right after the commit, with no scan, watcher pass, journal drain or separation pass, the
track plays its new file under the same id, keeps what is stored for it, its loop follows the song, the old file
row is gone, and the album is published (its journal consumed). A second scan of the same files changes nothing.
"""
from __future__ import annotations

from tests.e2e.support import isolatedPostgres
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
                              select %s, library_id, track_key, 9 from library.local_tracks where id = %s""",
                           (account, before["id"]))
        # A loop on the old file, from 40 s to past the song's end in its new file of 201 s.
        connection.execute("""insert into app.saved_loops (account_id, library_id, track_id, loop_key,
                                source_private_path, start_seconds, end_seconds)
                              select %s, library_id, id, 'wire-loop', %s, 40, 300
                              from library.local_tracks where id = %s""",
                           (account, image[0]["path"], before["id"]))
        connection.commit()
    library_id, result = _apply(fixture, FileChange(
        action="Split", album_id=before["album_id"], files=(song,), tracks=((before["id"], song["path"], 30.0),),
        gone=(image[0]["path"],), message="Halcyon Wire: song 1 has its own file."))
    assert (result["tracks"], result["files"], result["gone"], result["loops_clipped"]) == (1, 1, 1, 1)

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
        logged = [row["payload"]["event_type"] for row in connection.execute(
            "select payload from ops.log_history_events where library_id = %s order by revision",
            (library_id,)).fetchall()]
    assert rating == 9
    assert (loop["source_private_path"], float(loop["start_seconds"]), float(loop["end_seconds"])) == (
        song["path"], 10.0, 201.0), "rebased by the song's start, clipped at its end"
    assert journal == 0, "published in the step's own transaction"
    assert logged[-2:] == ["file_change", "loop_clipped"]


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
