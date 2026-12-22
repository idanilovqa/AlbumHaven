"""The album separation pass (0464) on real isolated PostgreSQL: the triggers queue what changed, the pass drains
it batch by batch and never feeds itself, a change committed meanwhile is kept, a family still being matched is
not read again until its job ends, parts whose ratings differ stay apart, and a join holds without new matching.

The fixture builds no relation index, so the publication is recorded here: the scoped publication itself is
proven by the relation projection's own real-Postgres tests."""
from __future__ import annotations

from datetime import datetime, timezone

from music_app.services import album_separation_drain as separation
from tests.e2e.support import isolatedPostgres
from tests.py.test_album_separation_postgres import _family, library  # noqa: F401 - fixture
from tests.py.test_album_separation_release_order_postgres import MATCHING_ON, _job, _jobs, _musicbrainz_release

OFF = {"MUSICBRAINZ_ENRICHMENT_ENABLED": False}


def _due(connection, library_id, *, waiting=False):
    return {row["album_id"] for row in connection.execute(
        "select album_id from library.album_separation_due where library_id = %s and waiting = %s",
        (library_id, waiting)).fetchall()}


def _drain(connection, config=OFF, published=None):
    """Every batch until none is due; the publications it asked for."""
    published = [] if published is None else published
    while separation.drain_batch(connection, config, limit=50,
                                 publish=lambda _c, **values: published.append(values)) is not None:
        pass
    return published


def _album_ids(connection, library_id, base_key):
    return {row["id"] for row in connection.execute(
        "select id from library.local_albums where library_id = %s and split_part(album_key, '::part::', 1) = %s",
        (library_id, base_key)).fetchall()}


def test_the_pass_empties_the_queue_never_feeds_itself_and_a_second_pass_reads_nothing(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    with isolatedPostgres._connect(setup_url) as connection:
        assert solenium["id"] in _due(connection, library_id), "the fixture's tracks queued their albums"
        published = _drain(connection)
        assert sorted(_family(connection, library_id, solenium["album_key"]).values()) == [9, 10]
        assert [values["reason"] for values in published] == [separation.REASON]
        assert _due(connection, library_id) == set(), "the split's own moves are cleared with its batch"
        assert separation.drain_batch(connection, OFF) is None


def test_a_change_committed_while_a_batch_runs_stays_queued(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    other = albums["Other 000"]
    with isolatedPostgres._connect(setup_url) as connection, isolatedPostgres._connect(setup_url) as writer:
        from music_app.services.album_separation_postgres import refresh_album_separation_parts

        def refresh_then_another_writer(*arguments):
            changed = refresh_album_separation_parts(*arguments)
            # Another writer's change to that album, as its trigger queues it.
            writer.execute("select library.queue_album_separation(array[%s]::bigint[], array[%s]::bigint[])",
                           (library_id, other["id"]))
            writer.commit()
            return changed

        while separation.drain_batch(connection, OFF, limit=500, refresh=refresh_then_another_writer,
                                     publish=lambda _c, **_values: None) is not None:
            if other["id"] in _due(connection, library_id):
                break
        assert other["id"] in _due(connection, library_id), "the other writer's change is not lost"


def test_a_family_being_matched_waits_out_of_the_queue_until_its_job_ends(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    with isolatedPostgres._connect(setup_url) as connection:
        _job(connection, library_id, solenium["id"], "queued")
        connection.commit()
        _drain(connection, MATCHING_ON)
        assert len(_family(connection, library_id, solenium["album_key"])) == 1, "not split while matched"
        assert solenium["id"] in _due(connection, library_id, waiting=True)
        assert separation.drain_batch(connection, MATCHING_ON) is None, "a waiting family is not read again"
        # The job ends without a result: nothing else changes, and the family is due and decided at once.
        connection.execute("""update ops.metadata_enrichment_jobs set state = 'exhausted'
            where library_id = %s and job_kind = 'musicbrainz_album_releases'""", (library_id,))
        connection.commit()
        assert solenium["id"] in _due(connection, library_id)
        _drain(connection, MATCHING_ON)
        assert sorted(_family(connection, library_id, solenium["album_key"]).values()) == [9, 10]


def _account(connection):
    row = connection.execute("select id from app.accounts order by id limit 1").fetchone()
    if row is None:
        row = connection.execute("insert into app.accounts (display_name) values ('Separation Test') returning id"
                                 ).fetchone()
    return row["id"]


def _rate(connection, library_id, album_key, rating):
    connection.execute("""insert into app.album_ratings (account_id, library_id, album_key, rating, provenance)
        values (%s, %s, %s, %s, 'user')
        on conflict (account_id, library_id, album_key) do update set rating = excluded.rating""",
                       (_account(connection), library_id, album_key, rating))


def test_parts_rated_differently_stay_apart_and_are_read_again_only_when_a_rating_changes(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    with isolatedPostgres._connect(setup_url) as connection:
        _drain(connection)
        family = _family(connection, library_id, solenium["album_key"])
        (part_key,) = set(family) - {solenium["album_key"]}
        _rate(connection, library_id, solenium["album_key"], 6)
        _rate(connection, library_id, part_key, 9)
        _musicbrainz_release(connection, library_id, family)  # one release now covers both parts
        connection.commit()
        _drain(connection)
        assert _family(connection, library_id, solenium["album_key"]) == family, "they stay two albums"
        assert separation.drain_batch(connection, OFF) is None, "and are not read again"
        _rate(connection, library_id, part_key, 6)  # equal ratings: the release joins them
        connection.commit()
        assert _due(connection, library_id) >= _album_ids(connection, library_id, solenium["album_key"])
        _drain(connection)
        assert _family(connection, library_id, solenium["album_key"]) == {solenium["album_key"]: 19}
        ratings = connection.execute("select album_key, rating from app.album_ratings where library_id = %s",
                                     (library_id,)).fetchall()
        assert [(row["album_key"], row["rating"]) for row in ratings] == [(solenium["album_key"], 6)]


def test_a_joined_familys_rematch_that_pairs_one_folder_changes_nothing_and_starts_no_job(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    with isolatedPostgres._connect(setup_url) as connection:
        _drain(connection)
        family = _family(connection, library_id, solenium["album_key"])
        release = _musicbrainz_release(connection, library_id, family)
        connection.commit()
        _drain(connection)
        assert _family(connection, library_id, solenium["album_key"]) == {solenium["album_key"]: 19}
        joined = connection.execute("select source, release from library.album_separation_joins"
                                    " where library_id = %s and album_key = %s",
                                    (library_id, solenium["album_key"])).fetchone()
        assert (joined["source"], joined["release"]) == ("musicbrainz", str(release))
        # The rematch of the whole album pairs only the base folder's tracks, and its job ends.
        connection.execute("""update library.local_album_musicbrainz_releases
            set track_pairing = (select jsonb_agg(pair) from jsonb_array_elements(track_pairing) pair
                                 where (pair ->> 'track_number')::int <= 4), observed_at = %s
            where library_id = %s and album_key = %s""",
                           (datetime.now(timezone.utc), library_id, solenium["album_key"]))
        connection.execute("""update ops.metadata_enrichment_jobs set state = 'needs_review'
            where library_id = %s and state in ('queued', 'leased', 'retry_wait')""", (library_id,))
        connection.commit()
        jobs = _jobs(connection, library_id)
        for _ in range(2):
            _drain(connection, MATCHING_ON)
            assert _family(connection, library_id, solenium["album_key"]) == {solenium["album_key"]: 19}
        assert _jobs(connection, library_id) == jobs, "no matching started again"
