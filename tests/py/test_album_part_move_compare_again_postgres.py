"""A join or split that meets its artist's matching job already leased: the job may have read the album's tracks
before the move, so the album is compared again once that job ends (0464, compare_again)."""

from __future__ import annotations

import os
import threading
from uuid import uuid4

import pytest

from tests.e2e.support import isolatedPostgres

JOB_KIND = "musicbrainz_album_releases"


@pytest.fixture
def family():
    if not os.environ.get(isolatedPostgres.SETUP_DATABASE_ENV):
        pytest.skip("Dedicated isolated Postgres URLs not configured.")
    setup_url, runtime_url = isolatedPostgres.resolve_isolated_database_urls()
    isolatedPostgres.prepare_isolated_database(setup_url, runtime_url)
    token = "compare-again-" + uuid4().hex
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("""select libraries.id from app.bootstrap_owners owners
            join library.libraries libraries on libraries.owner_account_id=owners.account_id
            where owners.owner_key='local-bootstrap-owner' and libraries.name='Local Library'
              and libraries.library_kind='local'""").fetchone()["id"]
        artist_id = connection.execute("""insert into library.local_artists (library_id,artist_key,name)
            values(%s,%s,%s) returning id""", (library_id, token, "Corvane")).fetchone()["id"]
        base_key = f"{token}::album"
        tracks = []
        for key in (base_key, f"{base_key}::part::a1", f"{base_key}::part::b2"):
            album_id = connection.execute("""insert into library.local_albums (library_id,artist_id,album_key,title)
                values(%s,%s,%s,'Lowland Hours') returning id""", (library_id, artist_id, key)).fetchone()["id"]
            tracks.append(connection.execute("""insert into library.local_tracks
                (library_id,album_id,artist_id,track_key,title,disc_number,track_number)
                values(%s,%s,%s,%s,'Song',1,1) returning id""",
                (library_id, album_id, artist_id, f"{key}-1")).fetchone()["id"])
        connection.commit()
    return {"setup_url": setup_url, "library_id": library_id, "artist_id": artist_id, "base_key": base_key,
            "tracks": tracks}


def _lease(connection, family):
    return connection.execute("""insert into ops.metadata_enrichment_jobs (library_id, local_artist_id,
        target_kind, job_kind, reason, state, next_attempt_at, lease_owner, lease_expires_at, created_at, updated_at)
        values (%s, %s, 'artist', %s, 'test', 'leased', now(), 'worker-1', now() + interval '5 minutes', now(), now())
        returning id""", (family["library_id"], family["artist_id"], JOB_KIND)).fetchone()["id"]


def _join(connection, family, track_index):
    """The part's track joins the base album, as the separation pass's move does (0429's function)."""
    connection.execute("select library.move_album_part_tracks(%s, %s::bigint[], %s::text[])",
                       (family["library_id"], [family["tracks"][track_index]], [family["base_key"]])).fetchall()


def _end(connection, job_id, state):
    connection.execute("""update ops.metadata_enrichment_jobs set state = %s, lease_owner = null,
        lease_expires_at = null, completed_at = case when %s = 'retry_wait' then null else now() end,
        updated_at = now() where id = %s and state = 'leased'""", (state, state, job_id))


def _jobs(connection, family):
    return [(row["state"], row["compare_again"]) for row in connection.execute(
        """select state, compare_again from ops.metadata_enrichment_jobs
        where library_id = %s and local_artist_id = %s and job_kind = %s order by id""",
        (family["library_id"], family["artist_id"], JOB_KIND)).fetchall()]


def test_a_join_while_the_artists_job_is_leased_is_compared_again_once_that_job_ends(family):
    with isolatedPostgres._connect(family["setup_url"]) as connection:
        job_id = _lease(connection, family)
        _join(connection, family, 1)
        assert _jobs(connection, family) == [("leased", True)]
        _end(connection, job_id, "succeeded")
        assert _jobs(connection, family) == [("succeeded", False), ("queued", False)]


def test_a_job_that_retries_reads_the_album_again_so_no_second_job_is_queued(family):
    with isolatedPostgres._connect(family["setup_url"]) as connection:
        job_id = _lease(connection, family)
        _join(connection, family, 1)
        _end(connection, job_id, "retry_wait")
        assert _jobs(connection, family) == [("retry_wait", False)]


def test_two_joins_during_one_lease_queue_one_new_job(family):
    with isolatedPostgres._connect(family["setup_url"]) as connection:
        job_id = _lease(connection, family)
        _join(connection, family, 1)
        _join(connection, family, 2)
        _end(connection, job_id, "succeeded")
        assert _jobs(connection, family) == [("succeeded", False), ("queued", False)]


def test_a_new_lease_of_a_flagged_job_clears_the_flag(family):
    with isolatedPostgres._connect(family["setup_url"]) as connection:
        job_id = _lease(connection, family)
        _join(connection, family, 1)
        # The lease expired and another worker claimed the job: it reads the album's tracks afresh.
        connection.execute("""update ops.metadata_enrichment_jobs set lease_owner = 'worker-2',
            lease_expires_at = now() + interval '10 minutes' where id = %s""", (job_id,))
        assert _jobs(connection, family) == [("leased", False)]


def test_an_ordinary_completion_runs_no_trigger_function(family):
    """The worker's completion stays one statement: both triggers are off unless the ended job was flagged."""
    with isolatedPostgres._connect(family["setup_url"]) as connection:
        definitions = [row["definition"] for row in connection.execute(
            """select pg_get_triggerdef(oid) as definition from pg_trigger
            where tgrelid = 'ops.metadata_enrichment_jobs'::regclass and tgname like 'metadata_enrichment_jobs_compare_again%%'"""
        ).fetchall()]
        assert len(definitions) == 2
        assert all(" WHEN " in definition and "old.compare_again" in definition.split(" WHEN ", 1)[1]
                   for definition in definitions), definitions
        job_id = _lease(connection, family)
        _end(connection, job_id, "succeeded")
        assert _jobs(connection, family) == [("succeeded", False)]


@pytest.mark.parametrize("first", ["completion", "join"])
def test_a_completion_and_a_join_at_the_same_moment_leave_exactly_one_job_to_compare_the_album(family, first):
    setup_url = family["setup_url"]
    with isolatedPostgres._connect(setup_url) as connection:
        job_id = _lease(connection, family)
        connection.commit()
    with isolatedPostgres._connect(setup_url) as holder, isolatedPostgres._connect(setup_url) as other:
        errors = []

        def second():
            try:
                if first == "completion":
                    _join(other, family, 1)  # waits on the job row the completion holds
                else:
                    _end(other, job_id, "succeeded")  # waits on the row the join's flag holds
                other.commit()
            except Exception as error:  # noqa: BLE001 - reported below
                errors.append(error)

        if first == "completion":
            _end(holder, job_id, "succeeded")
        else:
            _join(holder, family, 1)
        thread = threading.Thread(target=second)
        thread.start()
        thread.join(1.0)
        assert thread.is_alive(), "the second writer waits on the job row"
        holder.commit()
        thread.join(30)
        assert not thread.is_alive() and errors == []
    with isolatedPostgres._connect(setup_url) as connection:
        assert _jobs(connection, family) == [("succeeded", False), ("queued", False)]
