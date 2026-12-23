"""The one-time regroup backfill on real isolated PostgreSQL: the dry run lists the album that would split and
writes nothing; --apply stores the split by the folder rule, commits its resume point batch by batch, marks
itself ready, and queues matching for the changed album's artist only.

The library's relation index is not built in this fixture, so the publication is recorded here: the scoped
publication itself is proven by the relation projection's own real-Postgres tests."""
from __future__ import annotations

from music_app.services import album_regroup_backfill as backfill
from music_app.services.album_separation_postgres import refresh_album_separation_parts
from tests.e2e.support import isolatedPostgres
from tests.py.test_album_separation_postgres import _family, library  # noqa: F401 - fixture


def _artist_with_matching(connection, library_id, token, name):
    """An artist the release matcher compares (an automatic credited-only match): its job can be queued."""
    artist_id = connection.execute("""insert into library.local_artists (library_id,artist_key,name)
        values(%s,%s,%s) returning id""", (library_id, f"{token}-{name}", name)).fetchone()["id"]
    connection.execute("""insert into library.local_artist_musicbrainz_matches
        (library_id,local_artist_id,state,decision_source,evidence_summary) values(%s,%s,'not_found','automatic','x')""",
        (library_id, artist_id))
    return artist_id


def _jobs(connection, library_id, artist_ids):
    return sorted((row["local_artist_id"], row["reason"]) for row in connection.execute(
        """select local_artist_id, reason from ops.metadata_enrichment_jobs
           where library_id = %s and local_artist_id = any(%s) and job_kind = 'musicbrainz_album_releases'
             and state = 'queued'""", (library_id, artist_ids)).fetchall())


def test_the_dry_run_then_apply_split_resume_mark_ready_and_queue_only_the_changed_albums_artist(library):  # noqa: F811
    setup_url, library_id, _root_id, albums = library
    solenium = albums["Solenium"]
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.one_time_grouping_passes where library_id = %s and pass = 'regroup'", (library_id,))
        changed_artist = connection.execute("select artist_id from library.local_albums where id = %s",
                                            (solenium["id"],)).fetchone()["artist_id"]
        connection.execute("""insert into library.local_artist_musicbrainz_matches
            (library_id,local_artist_id,state,decision_source,evidence_summary)
            values(%s,%s,'not_found','automatic','x')""", (library_id, changed_artist))
        unchanged_artist = _artist_with_matching(connection, library_id, solenium["album_key"], "Corvane")
        connection.commit()

        lines = []
        planned = backfill.dry_run(connection, report=lines.append, batch_albums=50, config={})
        ours = [plan for plan in planned["changed"] if plan["album_key"] in {album["album_key"] for album in albums.values()}]
        assert [(plan["album_id"], [part["folders"] for part in plan["parts"]]) for plan in ours] == [
            (solenium["id"], [["Solenium (Polish)"], ["Solenium (Tampa)"]])]
        assert len(_family(connection, library_id, solenium["album_key"])) == 1, "the dry run moved nothing"
        assert connection.execute("select count(*) as n from library.one_time_grouping_passes where library_id = %s",
                                  (library_id,)).fetchone()["n"] == 0, "the dry run writes no state"

        published, batches = [], []

        def publish(_connection, **values):
            published.append(values)

        def stop_after_two(_connection, library_id, ids, _config):
            batches.append(ids)
            if len(batches) == 3:
                raise KeyboardInterrupt  # The run is stopped: the third batch rolls back.
            return refresh_album_separation_parts(_connection, library_id, ids, _config)

        try:
            backfill.apply(connection, {}, report=lambda _line: None, batch_albums=50, refresh=stop_after_two,
                           publish=publish)
        except KeyboardInterrupt:
            connection.rollback()
        state = connection.execute("select * from library.one_time_grouping_passes where library_id = %s and pass = 'regroup'",
                                   (library_id,)).fetchone()
        assert state["status"] == "building" and state["resume_after"] == batches[1][-1], "resume point committed"

        resumed = []
        backfill.apply(connection, {}, report=lambda _line: None, batch_albums=50, publish=publish,
                       refresh=lambda c, lib, ids, config: resumed.append(ids) or refresh_album_separation_parts(c, lib, ids, config))
        assert resumed[0][0] > batches[1][-1], "the stopped run resumes after its last committed batch"
        state = connection.execute("select * from library.one_time_grouping_passes where library_id = %s and pass = 'regroup'",
                                   (library_id,)).fetchone()
        assert (state["status"], state["version"], state["done"]) == ("ready", backfill.VERSION, state["total"])

        family = _family(connection, library_id, solenium["album_key"])
        assert sorted(family.values()) == [9, 10], "the album split by the folder rule"
        assert [set(values["album_keys"]) for values in published if solenium["album_key"] in values["album_keys"]] == [
            set(family)], "the changed albums are published once"
        # One job, for the changed album's artist only: the split's own move queues it (0464, "album_separated"),
        # so the backfill's queue adds none.
        assert _jobs(connection, library_id, [changed_artist, unchanged_artist]) == [(changed_artist, "album_separated")]

        lines = []
        backfill.apply(connection, {}, report=lines.append)
        assert lines == ["The regroup backfill already finished; nothing to do."]
        connection.execute("delete from library.one_time_grouping_passes where library_id = %s and pass = 'regroup'", (library_id,))
        connection.commit()
