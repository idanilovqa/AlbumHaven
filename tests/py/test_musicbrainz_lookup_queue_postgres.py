"""The library owner's manual MusicBrainz lookups on real isolated PostgreSQL (Delivery 2, S5).

Each test owns a freshly migrated isolated database. Nothing calls MusicBrainz: the album
resolver is replaced by a recorded outcome, and artist jobs are finished in the database.
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from music_app.services.musicbrainz_enrichment_worker import MusicBrainzEnrichmentChain
from music_app.services.musicbrainz_lookup_queue_postgres import (
    ARTIST_NOT_FOUND_LABEL,
    MANUAL_LOOKUP_PRIORITY,
    NO_FILES_LABEL,
    ONLY_LOOSE_TRACKS_LABEL,
    RELEASE_NOT_FOUND_LABEL,
    MusicBrainzLookupQueuePostgresRepository,
    start_album_lookup,
)
from music_app.services.musicbrainz_release_identity import MusicBrainzAlbumReleaseProcessor
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_release_identity_postgres import (
    AMBER,
    NOW,
    RELEASE,
    FakeResolverClient,
    _outcome,
    _seed,
)


def _lookups(monkeypatch):
    setup_url, releases, ids, albums = _seed(monkeypatch)
    lookups = MusicBrainzLookupQueuePostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))
    return setup_url, lookups, releases, ids


def _jobs(setup_url):
    with isolatedPostgres._connect(setup_url) as connection:
        return connection.execute(
            "select id, local_artist_id, job_kind, state, priority, next_attempt_at"
            " from ops.metadata_enrichment_jobs order by id").fetchall()


def _finish_jobs(setup_url, state="succeeded"):
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "update ops.metadata_enrichment_jobs set state = %s, completed_at = now()"
            " where state in ('queued', 'retry_wait')", (state,))


def _finish_job(setup_url, job_id):
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update ops.metadata_enrichment_jobs set state = 'succeeded', lease_owner = null,"
                           " lease_expires_at = null, completed_at = now() where id = %s", (job_id,))


def test_every_lookup_starts_at_once_in_its_own_batch_also_for_a_matched_artist(monkeypatch):
    setup_url, lookups, _releases, ids = _lookups(monkeypatch)

    # Amberline already has its match.
    artist = lookups.request(target_kind="artist", local_artist_id=ids["amber"], actor_account_id=None, observed_at=NOW)
    album = lookups.request(target_kind="album", album_key="rel-harbor", actor_account_id=None,
                            observed_at=NOW + timedelta(minutes=1))

    assert artist["state"] == album["state"] == "running" and artist["batch_id"] != album["batch_id"]
    jobs = _jobs(setup_url)
    assert [(row["local_artist_id"], row["job_kind"], row["state"], row["priority"]) for row in jobs] == [
        (ids["amber"], "musicbrainz_artist_enrichment", "queued", MANUAL_LOOKUP_PRIORITY),
        (ids["amber"], "musicbrainz_album_releases", "queued", MANUAL_LOOKUP_PRIORITY)]
    # One after another, in the order they were asked for.
    assert [row["next_attempt_at"] for row in jobs] == [NOW, NOW + timedelta(minutes=1)]
    assert [(row["total"], row["finished_at"]) for row in lookups.list_lookups()["batches"]] == [(1, None)] * 2
    assert lookups.request(target_kind="album", album_key="nope", actor_account_id=None, observed_at=NOW) is None


def test_asking_again_while_a_lookup_runs_is_one_job_and_one_card(monkeypatch):
    setup_url, lookups, _releases, ids = _lookups(monkeypatch)
    for target in ({"target_kind": "album", "album_key": "rel-cedar"},
                   {"target_kind": "artist", "local_artist_id": ids["other"]}):
        first = lookups.request(**target, actor_account_id=None, observed_at=NOW)
        assert lookups.request(**target, actor_account_id=None, observed_at=NOW + timedelta(minutes=5)) == first
    assert len(_jobs(setup_url)) == 2 and len(lookups.list_lookups()["batches"]) == 2


def test_a_lookup_raises_an_automatic_job_already_waiting(monkeypatch):
    setup_url, lookups, releases, ids = _lookups(monkeypatch)
    releases.enqueue(reason="periodic_scan", observed_at=NOW + timedelta(days=1), local_artist_id=ids["amber"], force=True)
    assert [row["priority"] for row in _jobs(setup_url)] == [0]

    lookups.request(target_kind="album", album_key="rel-cedar", actor_account_id=None, observed_at=NOW)

    (job,) = _jobs(setup_url)
    assert (job["priority"], job["next_attempt_at"]) == (MANUAL_LOOKUP_PRIORITY, NOW)


def test_a_lookup_asked_for_while_its_artist_is_compared_gets_a_job_of_its_own_after_it(monkeypatch):
    """The running job read the artist's albums before the lookup was asked for: its end is not the answer."""
    setup_url, lookups, releases, ids = _lookups(monkeypatch)
    releases.enqueue(reason="periodic_scan", observed_at=NOW, local_artist_id=ids["amber"], force=True)
    running = releases.claim_due_job(worker_id="w", now=NOW, lease_duration=timedelta(minutes=5))

    asked = lookups.request(target_kind="album", album_key="rel-cedar", actor_account_id=None, observed_at=NOW)
    assert asked["state"] == "running" and len(lookups.list_lookups()["batches"]) == 1, "its card shows at once"
    lookups.advance(observed_at=NOW)
    assert [row["id"] for row in _jobs(setup_url)] == [running["id"]]

    _finish_job(setup_url, running["id"])
    lookups.advance(observed_at=NOW + timedelta(minutes=1))
    assert lookups.get_batch(batch_id=asked["batch_id"])["finished_at"] is None
    (_first, own) = _jobs(setup_url)
    assert (own["state"], own["priority"]) == ("queued", MANUAL_LOOKUP_PRIORITY)

    _finish_job(setup_url, own["id"])
    lookups.advance(observed_at=NOW + timedelta(minutes=2))
    assert lookups.get_batch(batch_id=asked["batch_id"])["finished_at"] == NOW + timedelta(minutes=2)


def test_an_album_changed_while_its_lookup_runs_is_looked_up_again_under_the_same_card(monkeypatch):
    setup_url, lookups, releases, _ids = _lookups(monkeypatch)
    asked = lookups.request(target_kind="album", album_key="rel-cedar", actor_account_id=None, observed_at=NOW)
    running = releases.claim_due_job(worker_id="w", now=NOW, lease_duration=timedelta(minutes=5))

    with isolatedPostgres._connect(setup_url) as connection:
        start_album_lookup(connection, album_key="rel-cedar", actor_account_id=None, observed_at=NOW + timedelta(minutes=1))
    _finish_job(setup_url, running["id"])
    lookups.advance(observed_at=NOW + timedelta(minutes=2))

    (batch,) = lookups.list_lookups()["batches"]
    assert (batch["batch_id"], batch["finished_at"]) == (asked["batch_id"], None)
    assert [row["state"] for row in _jobs(setup_url)] == ["succeeded", "queued"]


def test_lookups_an_earlier_version_left_waiting_run_once_in_one_batch(monkeypatch):
    setup_url, lookups, _releases, ids = _lookups(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into ops.musicbrainz_lookup_requests (library_id, target_kind, local_artist_id, album_key, mode,"
            " state, requested_at) select library_id, 'album', artist_id, album_key, 'queue', 'queued', %s"
            " from library.local_albums where album_key in ('rel-cedar', 'rel-harbor')", (NOW,))
        connection.execute(
            "insert into ops.musicbrainz_lookup_requests (library_id, target_kind, local_artist_id, mode, state,"
            " requested_at) select library_id, 'artist', id, 'queue', 'queued', %s from library.local_artists"
            " where id = %s", (NOW, ids["unmatched"]))

    lookups.advance(observed_at=NOW)

    (batch,) = lookups.list_lookups()["batches"]
    assert (batch["total"], batch["albums"], batch["artists"], batch["finished_at"]) == (3, 2, 1, None)
    assert {row["priority"] for row in _jobs(setup_url)} == {MANUAL_LOOKUP_PRIORITY} and len(_jobs(setup_url)) == 2
    _finish_jobs(setup_url)
    lookups.advance(observed_at=NOW + timedelta(minutes=1))
    lookups.advance(observed_at=NOW + timedelta(minutes=2))
    (batch,) = lookups.list_lookups()["batches"]
    assert batch["finished_at"] == NOW + timedelta(minutes=1) and len(_jobs(setup_url)) == 2


def test_a_lookup_never_replaces_a_match_the_user_chose(monkeypatch):
    setup_url, lookups, releases, _ids = _lookups(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: _outcome(context))
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, diagnostic,"
            " decision_source, matcher_version, observed_at) select library_id, album_key, 'unresolved', 'title_only',"
            " 'manual', 1, %s from library.local_albums where album_key = 'rel-cedar'", (NOW,))
    lookups.request(target_kind="album", album_key="rel-cedar", actor_account_id=None, observed_at=NOW)

    albums = MusicBrainzAlbumReleaseProcessor(repository=releases, client=FakeResolverClient(), now=lambda: NOW)
    assert albums.process_next(worker_id="w", min_priority=MANUAL_LOOKUP_PRIORITY)["state"] == "succeeded"

    with isolatedPostgres._connect(setup_url) as connection:
        kept = connection.execute("select state, decision_source, release_mbid from library.local_album_musicbrainz_releases"
                                  " where album_key = 'rel-cedar'").fetchone()
    assert (kept["state"], kept["decision_source"], kept["release_mbid"]) == ("unresolved", "manual", None)


def test_an_album_lookup_runs_before_the_artist_backlog_and_settles_with_its_release(monkeypatch):
    setup_url, lookups, releases, ids = _lookups(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: _outcome(context))
    albums = MusicBrainzAlbumReleaseProcessor(repository=releases, client=FakeResolverClient(), now=lambda: NOW)

    class Backlog:
        def process_next(self, *, worker_id):
            raise AssertionError("the manual album lookup must run first")

        def match_from_album_credits(self, *, local_artist_id):
            return False

    chain = MusicBrainzEnrichmentChain(Backlog(), albums, lookups=lookups, now=lambda: NOW)
    cedar = lookups.request(target_kind="album", album_key="rel-cedar", actor_account_id=None,
                          observed_at=NOW)
    harbor = lookups.request(target_kind="album", album_key="rel-harbor", actor_account_id=None,
                           observed_at=NOW)

    assert chain.process_next(worker_id="w")["state"] == "succeeded"
    lookups.advance(observed_at=NOW)

    (found,) = lookups.get_batch(batch_id=cedar["batch_id"])["items"]
    assert (found["outcome"], found["result_mbid"], found["result_entity"], found["problem_label"]) == (
        "matched", RELEASE, "release", None)
    (missing,) = lookups.get_batch(batch_id=harbor["batch_id"])["items"]
    assert (missing["outcome"], missing["result_mbid"], missing["problem_label"]) == (
        "not_matched", None, RELEASE_NOT_FOUND_LABEL)
    batches = {row["batch_id"]: row for row in lookups.list_lookups()["batches"]}
    assert batches[cedar["batch_id"]]["finished_at"] == NOW
    assert (batches[cedar["batch_id"]]["single_title"], batches[cedar["batch_id"]]["single_outcome"]) == (
        "Amber Cedar", "matched")


def test_artist_lookups_settle_with_the_accepted_mbid_or_the_problematic_files_label(monkeypatch):
    setup_url, lookups, _releases, ids = _lookups(monkeypatch)
    matched = lookups.request(target_kind="artist", local_artist_id=ids["amber"],
                              actor_account_id=None, observed_at=NOW)
    missing = lookups.request(target_kind="artist", local_artist_id=ids["unmatched"],
                              actor_account_id=None, observed_at=NOW)

    lookups.advance(observed_at=NOW)
    assert lookups.get_batch(batch_id=matched["batch_id"])["items"][0]["state"] == "running"
    assert lookups.dismiss_batch(batch_id=matched["batch_id"], observed_at=NOW) is False

    _finish_jobs(setup_url)
    lookups.advance(observed_at=NOW + timedelta(minutes=1))

    (amber,) = lookups.get_batch(batch_id=matched["batch_id"])["items"]
    assert (amber["outcome"], amber["result_mbid"], amber["result_entity"]) == ("matched", AMBER, "artist")
    (nobody,) = lookups.get_batch(batch_id=missing["batch_id"])["items"]
    assert (nobody["outcome"], nobody["problem_label"]) == ("not_matched", ARTIST_NOT_FOUND_LABEL)
    assert lookups.dismiss_batch(batch_id=matched["batch_id"], observed_at=NOW) is True
    assert [row["batch_id"] for row in lookups.list_lookups()["batches"]] == [missing["batch_id"]]
    # A finished lookup can be asked for again.
    assert lookups.request(target_kind="artist", local_artist_id=ids["amber"],
                           actor_account_id=None, observed_at=NOW)["state"] == "running"


def test_the_album_menu_learns_whether_the_album_and_its_artist_have_an_mbid(monkeypatch):
    _setup_url, lookups, _releases, _ids = _lookups(monkeypatch)

    amber = lookups.target_status(album_key="rel-cedar")
    nobody = lookups.target_status(album_key="rel-none")

    assert (amber["artist_name"], amber["artist_has_mbid"], amber["album_has_mbid"]) == ("Amberline", True, False)
    assert (nobody["artist_has_mbid"], nobody["album_has_mbid"]) == (False, False)
    assert lookups.target_status(album_key="nope") is None


@pytest.mark.parametrize("kwargs", [
    {"target_kind": "album", "local_artist_id": 1},
    {"target_kind": "artist"},
    {"target_kind": "artist", "local_artist_id": 1, "album_key": "k"},
    {"target_kind": "release", "album_key": "k"},
])
def test_invalid_requests_never_reach_the_database(kwargs):
    lookups = MusicBrainzLookupQueuePostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"},
        connect=lambda _url: (_ for _ in ()).throw(AssertionError("no database")))
    with pytest.raises(ValueError):
        lookups.request(actor_account_id=None, observed_at=NOW, **kwargs)


@pytest.mark.parametrize(("entry", "label"), [
    ({"stale": True}, NO_FILES_LABEL),
    ({"stale": False, "file_entry": {"local_album_membership_problem": "Missing album"}}, ONLY_LOOSE_TRACKS_LABEL),
    ({"stale": False}, RELEASE_NOT_FOUND_LABEL)])
def test_an_album_that_is_never_compared_says_why_instead_of_blaming_musicbrainz(monkeypatch, entry, label):
    from psycopg.types.json import Jsonb

    setup_url, lookups, _releases, _ids = _lookups(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        album = connection.execute(
            "select id, library_id from library.local_albums where album_key = 'rel-harbor'").fetchone()
        root = connection.execute(
            "insert into library.library_roots (library_id, root_path, root_kind, is_active)"
            " values (%s, '/lookup-root', 'main_library', true) returning id", (album["library_id"],)).fetchone()["id"]
        connection.execute(
            "insert into library.local_track_files (track_id, library_root_id, private_path, metadata)"
            " select id, %s, '/lookup-root/' || id || '.flac', %s from library.local_tracks where album_id = %s",
            (root, Jsonb({"scan_cache": entry}), album["id"]))
    asked = lookups.request(target_kind="album", mode="search", album_key="rel-harbor", actor_account_id=None,
                            observed_at=NOW)
    _finish_jobs(setup_url)
    lookups.advance(observed_at=NOW)

    (item,) = lookups.get_batch(batch_id=asked["batch_id"])["items"]
    assert (item["outcome"], item["problem_label"]) == ("not_matched", label)
