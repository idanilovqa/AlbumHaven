from __future__ import annotations

import os
import threading
import time
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from music_app.services import deferred_missing_marks
from music_app.services.relation_projection_postgres import inventory_publication_advisory_lock_sql
from tests.e2e.support import isolatedPostgres

FILES = 60


@pytest.fixture
def missing_library():
    if not os.environ.get(isolatedPostgres.SETUP_DATABASE_ENV):
        pytest.skip("Dedicated isolated Postgres URLs not configured.")
    setup_url, runtime_url = isolatedPostgres.resolve_isolated_database_urls()
    isolatedPostgres.prepare_isolated_database(setup_url, runtime_url)
    token = "deferred-missing-" + uuid4().hex
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("""select libraries.id from app.bootstrap_owners owners
            join library.libraries libraries on libraries.owner_account_id=owners.account_id
            where owners.owner_key='local-bootstrap-owner' and libraries.name='Local Library'
              and libraries.library_kind='local'""").fetchone()["id"]
        root_id = connection.execute("""insert into library.library_roots
            (library_id,root_path,root_kind,is_active) values(%s,%s,'main_library',true) returning id""",
            (library_id, "/" + token)).fetchone()["id"]
        artist_id = connection.execute("""insert into library.local_artists (library_id,artist_key,name)
            values(%s,%s,%s) returning id""", (library_id, token, token)).fetchone()["id"]
        album_id = connection.execute("""insert into library.local_albums (library_id,artist_id,album_key,title,metadata)
            values(%s,%s,%s,'Gone','{}') returning id""", (library_id, artist_id, token)).fetchone()["id"]
        rows = []
        for index in range(FILES):
            track_id = connection.execute("""insert into library.local_tracks (library_id,album_id,artist_id,track_key,title)
                values(%s,%s,%s,%s,'Track') returning id""", (library_id, album_id, artist_id, f"{token}::{index}")).fetchone()["id"]
            rows.append(connection.execute("""insert into library.local_track_files
                (track_id,library_root_id,private_path,metadata,last_seen_at)
                values(%s,%s,%s,%s, now() - interval '1 day') returning id, private_path""",
                (track_id, root_id, f"/{token}/{index:03d}.flac", Jsonb({"scan_cache": {"stale": False}}))).fetchone())
        published_at = connection.execute("select now() as at").fetchone()["at"]
    job = deferred_missing_marks.MissingMarkJob(
        candidates=tuple({"id": row["id"], "private_path": row["private_path"], "root_id": "", "root_path": "/" + token}
                         for row in rows),
        unreachable_root_ids=(), unreachable_paths=(), published_at=published_at,
    )
    try:
        yield setup_url, token, job
    finally:
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute("delete from library.local_track_files where private_path like %s", (f"/{token}/%",))
            connection.execute("delete from library.local_tracks where track_key like %s", (f"{token}::%",))
            connection.execute("delete from library.local_albums where album_key=%s", (token,))
            connection.execute("delete from library.local_artists where artist_key=%s", (token,))
            connection.execute("delete from library.library_roots where id=%s", (root_id,))


def _stale_paths(setup_url, token):
    with isolatedPostgres._connect(setup_url) as connection:
        return {row["private_path"] for row in connection.execute(
            "select private_path from library.local_track_files where private_path like %s and scan_cache_stale",
            (f"/{token}/%",)).fetchall()}


def test_deferred_marks_skip_a_file_seen_again_after_the_scan(missing_library, monkeypatch):
    setup_url, token, job = missing_library
    monkeypatch.setattr(deferred_missing_marks, "BATCH_FILES", 25)
    seen_again = job.candidates[7]["private_path"]
    with isolatedPostgres._connect(setup_url) as connection:  # a watcher publication after the scan
        connection.execute("update library.local_track_files set last_seen_at=now() where private_path=%s", (seen_again,))

    done = deferred_missing_marks.run(job, connect=lambda: isolatedPostgres._connect(setup_url), stop=lambda: False)

    assert done == {"batches": 3, "files": FILES, "stopped": 0}
    assert _stale_paths(setup_url, token) == {row["private_path"] for row in job.candidates} - {seen_again}


def test_a_save_during_the_marks_waits_at_most_one_batch(missing_library, monkeypatch):
    setup_url, token, job = missing_library
    monkeypatch.setattr(deferred_missing_marks, "BATCH_FILES", 10)
    from music_app.services import scan_cache_persistence

    batch_seconds = 0.4
    in_batch = threading.Event()

    def slow_batch(connection, batch, marked_job):
        scan_cache_persistence.mark_deferred_missing_batch(connection, batch, marked_job)
        in_batch.set()
        time.sleep(batch_seconds)  # a batch holding the inventory lock

    marks = threading.Thread(target=deferred_missing_marks.run, args=(job,), kwargs={
        "connect": lambda: isolatedPostgres._connect(setup_url), "mark_batch": slow_batch, "stop": lambda: False})
    marks.start()
    assert in_batch.wait(10)
    started = time.monotonic()
    with isolatedPostgres._connect(setup_url) as connection:  # a save takes the same lock
        connection.execute(inventory_publication_advisory_lock_sql())
    waited = time.monotonic() - started
    marks.join(30)

    assert waited < batch_seconds * 2  # one batch, never the whole job
    assert len(_stale_paths(setup_url, token)) == FILES


def test_shutdown_leaves_the_remaining_files_for_the_next_scan(missing_library, monkeypatch):
    setup_url, token, job = missing_library
    monkeypatch.setattr(deferred_missing_marks, "BATCH_FILES", 20)
    from music_app.services.scan_cache_persistence import mark_deferred_missing_batch

    batches = []

    def counted_batch(connection, batch, marked_job):
        batches.append(batch)
        mark_deferred_missing_batch(connection, batch, marked_job)

    done = deferred_missing_marks.run(job, connect=lambda: isolatedPostgres._connect(setup_url),
                                      stop=lambda: len(batches) == 1, mark_batch=counted_batch)

    assert done["stopped"] == 1 and done["batches"] == 1
    assert len(_stale_paths(setup_url, token)) == 20


def test_marks_that_changed_the_library_advance_its_revision_once_and_are_announced(missing_library, monkeypatch):
    setup_url, token, job = missing_library
    monkeypatch.setattr(deferred_missing_marks, "BATCH_FILES", 25)
    from music_app.services import gallery_projection_postgres
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    drains = []
    monkeypatch.setattr(gallery_projection_postgres, "queue_journaled_relation_drain",
                        lambda *_args, **_kwargs: drains.append(True))
    adapter = PostgresScanCacheAdapter({"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=isolatedPostgres._connect)
    before = adapter.load_inventory_mutation_revision()
    announced = []

    def mark_all():
        deferred_missing_marks.run(job, connect=lambda: isolatedPostgres._connect(setup_url), stop=lambda: False,
                                   after_batches=adapter._after_deferred_missing_marks(
                                       lambda revision, marks: announced.append((revision, marks))))

    mark_all()  # three batches mark the album's files: one revision, one announcement after them
    assert announced == [(before + 1, deferred_missing_marks.MissingMarks(
        (token,), tuple(row["private_path"] for row in job.candidates)))]
    assert adapter.load_inventory_mutation_revision() == before + 1
    assert drains == []  # the announcement's owner queues the drain

    mark_all()  # already missing: nothing changes, so nothing is announced and only the drain runs
    assert len(announced) == 1 and drains == [True]
    assert adapter.load_inventory_mutation_revision() == before + 1
