"""One album whose decision the database refuses, on real isolated PostgreSQL: the artist's other albums are stored, its
job names the rule and the sweep leaves it alone. Names invented."""
from __future__ import annotations

from datetime import timedelta

import pytest

from music_app.services.musicbrainz_release_identity import MusicBrainzAlbumReleaseProcessor
from tests.e2e.support import isolatedPostgres
from tests.py.bounded_interactions import CountingConnection, OperationCounts
from tests.py.test_musicbrainz_release_identity_postgres import NOW, RELEASE, FakeResolverClient, _outcome, _seed

RULE = "local_album_musicbrainz_releases_track_order_check"
WAITING = ("unresolved", None, "budget_exhausted", ["asked_first"])


@pytest.fixture
def worker(monkeypatch):
    setup_url, repository, ids, albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module

    refuse = []

    def outcome(context):
        found = _outcome(context)
        for album in found["albums"]:
            if album["local_title"] in refuse:  # A cause no table rule allows beside an unclear pairing.
                album["edition"] = {"match_quality": "ambiguous", "track_order_differs": True,
                                    "track_order_cause": "alphabetical_order"}
        return found

    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: outcome(context))
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)

    def rows(sql, *params):
        with isolatedPostgres._connect(setup_url) as connection:
            return connection.execute(sql, params).fetchall()

    def run():
        repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
        result = processor.process_next(worker_id="w")
        (job,) = rows("select state, provider_classification, last_error from ops.metadata_enrichment_jobs"
                      " where local_artist_id = %s and job_kind = 'musicbrainz_album_releases'"
                      " order by id desc limit 1", ids["amber"])
        return result["state"], tuple(job.values())

    def decided():
        return {row["album_key"]: tuple(row.values())[1:] for row in rows(
            "select album_key, state, release_mbid::text, diagnostic, signals"
            " from library.local_album_musicbrainz_releases")}

    def due():
        """The jobs of the artist a sweep 15 minutes later queues."""
        repository.enqueue(reason="album_release_sweep", observed_at=NOW + timedelta(minutes=15))
        return rows("select id from ops.metadata_enrichment_jobs where local_artist_id = %s and state = 'queued'"
                    " and job_kind = 'musicbrainz_album_releases'", ids["amber"])

    return type("Worker", (), dict(refuse=refuse, run=staticmethod(run), decided=staticmethod(decided),
                                   due=staticmethod(due), albums=albums, repository=repository))


def test_a_refused_album_is_left_out_named_by_its_rule_and_not_asked_again_by_the_sweep(worker):
    worker.refuse.append("Amber Cedar")

    state, job = worker.run()

    assert state == "succeeded"
    assert job == ("succeeded", "data_refused", f"album {worker.albums['cedar']}: CheckViolation: {RULE}")
    assert worker.decided() == {"rel-cedar": WAITING, "rel-harbor": ("unresolved", None, "tracks_differ", [])}
    assert worker.due() == []


def test_a_refused_album_keeps_the_release_it_was_matched_to_and_takes_the_next_one_stored(worker):
    assert worker.run() == ("succeeded", ("succeeded", "complete", None))
    before = worker.decided()["rel-cedar"]
    assert before[:2] == ("release", RELEASE)
    worker.refuse.append("Amber Cedar")

    for _again in range(2):
        assert worker.run()[1][1] == "data_refused"
        assert worker.decided()["rel-cedar"] == (*before[:3], [*before[3], "asked_first"])
    assert worker.due() == []

    worker.refuse.clear()
    assert worker.run() == ("succeeded", ("succeeded", "complete", None))
    assert worker.decided()["rel-cedar"] == before


def test_albums_nobody_refuses_are_stored_by_the_same_statements_as_one_record(worker, monkeypatch):
    counts, connect = OperationCounts(), worker.repository._connect
    monkeypatch.setattr(worker.repository, "_connect", lambda url: CountingConnection(connect(url), counts))
    spent = {}
    record = worker.repository.record

    def counted(**options):
        before = counts.sql_statements
        stored = record(**options)
        spent["record"] = spent.get("record", 0) + counts.sql_statements - before
        return stored

    monkeypatch.setattr(worker.repository, "record", counted)
    monkeypatch.setattr(worker.repository, "refusal", lambda **_options: pytest.fail("a trial without a refusal"))
    finish = worker.repository.finish
    monkeypatch.setattr(worker.repository, "finish", lambda **options: (
        spent.setdefault("until finish", counts.sql_statements), finish(**options))[1])
    load = worker.repository.load_context
    monkeypatch.setattr(worker.repository, "load_context", lambda **options: (
        load(**options), spent.setdefault("after load", counts.sql_statements))[0])

    assert worker.run()[1][1] == "complete"
    assert spent["until finish"] - spent["after load"] == spent["record"] > 0, "one record is all that is run"
