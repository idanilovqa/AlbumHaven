"""Migration 0952 on real isolated PostgreSQL: one row and one job for each folder of songs without artist and album
tags, found by key when a file changes and once for the folders that exist already."""
from __future__ import annotations

import json
from pathlib import Path
from time import perf_counter

from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_release_identity_postgres import _seed

MIGRATION = Path(__file__).parents[2] / "migrations" / "postgres" / "0952_match_untagged_folders_with_musicbrainz.sql"
UNTAGGED, NO_ALBUM = "Missing artist and album", "Missing album"
# The backfill alone: the migration's last statement.
_BACKFILL = "do $$" + MIGRATION.read_text(encoding="utf-8").rsplit("do $$", 1)[1]


def _root(connection):
    return connection.execute(
        "insert into library.library_roots (library_id, root_path, root_kind, is_active)"
        " select id, '/fixtures/untagged', 'main', true from library.libraries limit 1"
        " returning id, library_id").fetchone()


def _add_files(connection, root, folder, count, label, **entry):
    metadata = json.dumps({"scan_cache": {"file_entry": {"local_album_membership_problem": label, **entry}}})
    connection.execute(
        "with added as (insert into library.local_tracks (library_id, track_key, title, metadata)"
        "   select %(library)s, %(folder)s || '/' || n, 'song ' || n, '{}'::jsonb from generate_series(1, %(count)s) n"
        "   returning id, track_key)"
        " insert into library.local_track_files (track_id, library_root_id, private_path, scan_cache_stale, metadata)"
        " select id, %(root)s, '/fixtures/untagged/' || track_key || '.flac', false, %(metadata)s::jsonb from added",
        {"library": root["library_id"], "root": root["id"], "folder": folder, "count": count, "metadata": metadata})


def _folders(connection):
    return [(row["folder"], row["parent_folder"], row["state"], row["jobs"]) for row in connection.execute(
        "select folder, parent_folder, state, (select count(*) from ops.metadata_enrichment_jobs jobs"
        "        where jobs.untagged_folder_id = matches.id and jobs.state = 'queued'"
        "          and jobs.job_kind = 'musicbrainz_untagged_folder') as jobs"
        " from library.untagged_folder_matches matches order by folder").fetchall()]


def test_a_changed_untagged_file_queues_its_album_folder_once(monkeypatch):
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        root = _root(connection)
        _add_files(connection, root, "Works/Quiet Opera/CD1", 3, UNTAGGED)
        _add_files(connection, root, "Works/Quiet Opera/CD2", 2, UNTAGGED)
        _add_files(connection, root, "Works/Amberline - Harbour (2026)", 4, UNTAGGED)
        _add_files(connection, root, "CD1", 1, UNTAGGED)
        _add_files(connection, root, "Songs", 5, NO_ALBUM)

        base = "/fixtures/untagged"
        assert _folders(connection) == [
            (f"{base}/CD1", base, "waiting", 1),
            (f"{base}/Works/Amberline - Harbour (2026)", f"{base}/Works", "waiting", 1),
            (f"{base}/Works/Quiet Opera", f"{base}/Works", "waiting", 1),
        ], "a disc folder counts as its parent, but never as the library root; a song with an artist queues nothing"


def test_a_file_that_gets_its_own_tags_or_leaves_queues_its_folder_again(monkeypatch):
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)

    def asked_again(statement):
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute("update ops.metadata_enrichment_jobs set state = 'succeeded' where untagged_folder_id is"
                               " not null")
            connection.execute(statement)
            return [jobs for *_folder, jobs in _folders(connection)] == [1]

    with isolatedPostgres._connect(setup_url) as connection:
        _add_files(connection, _root(connection), "Harbour", 3, UNTAGGED)
    entry, one = "'{scan_cache,file_entry,%s}'", " where private_path = '/fixtures/untagged/Harbour/%d.flac'"
    put = "update library.local_track_files set metadata = jsonb_set(metadata, " + entry + ", '%s')" + one

    assert not asked_again("update library.local_track_files set last_seen_at = now()"), "nothing changed"
    assert asked_again(put % ("local_album_membership_problem", '"%s"' % NO_ALBUM, 1)), "it got an artist tag"
    assert not asked_again(put % ("title", '"Own title"', 1)), "no longer a song of the folder's match"
    assert asked_again("update library.local_track_files set metadata = metadata || '{\"scan_cache\": {\"file_entry\":"
                       " {\"album_from_folder\": 1}}}'::jsonb" + one % 2), "it took the folder's album"
    assert asked_again(put % ("title", '"Own title"', 2)), "a song that took its album from the folder"
    assert asked_again("delete from library.local_track_files" + one % 3)


def test_a_decision_passes_the_folders_still_to_be_compared(monkeypatch):
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _add_files(connection, _root(connection), "Harbour", 3, UNTAGGED)

        def asked_with(priority):
            connection.execute("select library.ask_untagged_folder(id, 'asked', %s)"
                               " from library.untagged_folder_matches", (priority,))
            return [row["priority"] for row in connection.execute(
                "select priority from ops.metadata_enrichment_jobs where untagged_folder_id is not null").fetchall()]

        assert asked_with(100) == [100], "the job that waited already goes first"
        assert asked_with(0) == [100], "and stays first"


def test_a_deleted_library_root_takes_its_folders_and_their_jobs(monkeypatch):
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        root = _root(connection)
        _add_files(connection, root, "Harbour", 3, UNTAGGED)
        assert [jobs for *_folder, jobs in _folders(connection)] == [1]
        connection.execute("delete from library.local_tracks tracks using library.local_track_files files"
                           " where files.track_id = tracks.id and files.library_root_id = %s", (root["id"],))
        connection.execute("delete from library.library_roots where id = %s", (root["id"],))
        left = connection.execute(
            "select (select count(*) from library.untagged_folder_matches) as folders, (select count(*) from"
            " ops.metadata_enrichment_jobs where target_kind = 'untagged_folder') as jobs").fetchone()
        assert (left["folders"], left["jobs"]) == (0, 0)


def test_a_save_and_a_rescan_of_tagged_files_ask_the_folders_nothing(monkeypatch, record_property):
    """14 albums' files, and a whole library's, each with a scan entry as long as a real one. The times with and without
    the triggers are recorded, not judged: a shared runner's times are no measure of a few microseconds."""
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    folders, songs = 1000, 12
    with isolatedPostgres._connect(setup_url) as connection:
        root = _root(connection)
        for number in range(folders):
            _add_files(connection, root, f"Albums/{number}", songs, None, lyrics="".join(
                f"line {line} of song {number} " for line in range(120)))
    update = ("update library.local_track_files set metadata = jsonb_set(metadata, '{scan_cache,file_entry,title}',"
              " to_jsonb(%s::text)) where library_root_id = %s and id in (select id from library.local_track_files"
              " where library_root_id = %s order by id limit %s)")
    for name, count in (("save", 14 * songs), ("rescan", folders * songs)):
        for triggers in ("disable", "enable", "disable", "enable"):
            with isolatedPostgres._connect(setup_url) as connection:
                for trigger in ("untagged_folder_inserted", "untagged_folder_updated", "untagged_folder_deleted",
                                "album_from_names_updated"):
                    connection.execute(f"alter table library.local_track_files {triggers} trigger"
                                       f" local_track_files_{trigger}")
                started = perf_counter()
                updated = connection.execute(update, (f"{name} {triggers}", root["id"], root["id"], count))
                assert updated.rowcount == count
                record_property(f"{name}_{count}_files_{triggers}d_ms", round((perf_counter() - started) * 1000))
                read = connection.execute(
                    "select coalesce(sum(coalesce(seq_scan, 0) + coalesce(idx_scan, 0)), 0)::integer as scans"
                    " from pg_stat_xact_user_tables where relname = 'untagged_folder_matches'").fetchone()["scans"]
                assert read == 0 and not _folders(connection)


def test_the_migration_on_a_large_jobs_table(monkeypatch, record_property):
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into ops.metadata_enrichment_jobs (library_id, local_artist_id, target_kind, job_kind, reason,"
            " state, priority, next_attempt_at, created_at, updated_at) select artists.library_id, artists.id, 'artist',"
            " 'musicbrainz_artist', 'test', 'succeeded', 0, now(), now(), now()"
            " from (select id, library_id from library.local_artists order by id limit 1) artists,"
            " generate_series(1, 66000)")
        connection.commit()
        started = perf_counter()
        connection.execute(MIGRATION.read_text(encoding="utf-8"))
        record_property("migration_66000_jobs_ms", round((perf_counter() - started) * 1000))
        connection.rollback()


def test_the_folders_that_exist_are_queued_without_reading_other_songs(monkeypatch):
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    folders, others = 20, 5000
    with isolatedPostgres._connect(setup_url) as connection:
        root = _root(connection)
        for number in range(folders):
            _add_files(connection, root, f"Untagged {number}", 10, UNTAGGED)
        for number in range(10):
            _add_files(connection, root, f"Albums {number}", others // 10, None)
        connection.execute("delete from library.untagged_folder_matches")
    # On tables never analyzed, as a restored copy may be.
    with isolatedPostgres._connect(setup_url) as connection, connection.transaction():
        connection.execute(_BACKFILL)
        read = connection.execute(
            "select sum(coalesce(seq_tup_read, 0) + coalesce(idx_tup_fetch, 0))::integer as rows"
            " from pg_stat_xact_user_tables where relname in ('local_track_files', 'local_tracks', 'local_albums')"
        ).fetchone()["rows"]
        assert [jobs for *_folder, jobs in _folders(connection)] == [1] * folders
        assert [dict(row) for row in connection.execute(
            "select distinct priority, reason from ops.metadata_enrichment_jobs"
            " where untagged_folder_id is not null").fetchall()] == [
            {"priority": -10, "reason": "untagged_folder_backfill"}]
    assert read <= folders * 2, f"{read} songs read for {folders} folders"
