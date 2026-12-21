"""A release Discogs found, looked up on MusicBrainz (0446), on real isolated PostgreSQL: the album matcher gets
the Discogs release with its kept answer, keeps one answer per Discogs release, and an album Discogs found a
release for since its decision is compared again, once."""
from __future__ import annotations

from datetime import timedelta

import pytest

from music_app.services.musicbrainz_discogs_fallback_postgres import upsert_discogs_release
from music_app.services.musicbrainz_release_identity import MusicBrainzAlbumReleaseProcessor
from music_app.services.musicbrainz_release_identity_postgres import JOB_KIND
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_artist_migration_postgres import leave_setup_database_migrated  # noqa: F401
from tests.py.test_musicbrainz_release_identity_postgres import NOW, FakeResolverClient, _outcome, _seed

pytestmark = pytest.mark.usefixtures("leave_setup_database_migrated")

DISCOGS_ID = 4401
LINKED = "00000000-0000-4000-8000-00000000a001"


def _process(monkeypatch, repository, at, seen, links=None):
    from music_app.services import musicbrainz_release_identity as module

    def outcome(context):
        for album in context["albums"]:
            seen[album["title"]] = album.get("discogs_release")
        return {**_outcome(context), "discogs_links": links or {}}

    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: outcome(context))
    return MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(),
                                            now=lambda: at).process_next(worker_id="w")


def _queued(setup_url):
    with isolatedPostgres._connect(setup_url) as connection:
        rows = connection.execute("select local_artist_id from ops.metadata_enrichment_jobs"
                                  " where job_kind = %s and state = 'queued'", (JOB_KIND,)).fetchall()
    return [row["local_artist_id"] for row in rows]


def test_an_album_discogs_found_a_release_for_is_compared_again_once_with_the_kept_answer(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
    _process(monkeypatch, repository, NOW, {})
    assert repository.enqueue(reason="test", observed_at=NOW + timedelta(minutes=5), local_artist_id=ids["amber"]) == 0

    # Discogs then finds a release for Harbor Field, which MusicBrainz left unresolved.
    found_at = NOW + timedelta(hours=1)
    with isolatedPostgres._connect(setup_url) as connection:
        upsert_discogs_release(connection, {
            "discogs_release_id": DISCOGS_ID, "discogs_title": "Harbor Field",
            "artists": [{"id": 9, "name": "Amberline", "anv": None, "join": ""}],
            "tracks": [{"position": "1", "disc": 1, "title": "Song 1", "length": 200000},
                       {"position": "2", "disc": 1, "title": "Song 2", "length": 200000}]}, found_at)
        connection.execute(
            "insert into library.local_album_discogs_lookups (library_id, album_key, state, discogs_release_id,"
            " reason, searched_signature, observed_at)"
            " select library_id, 'rel-harbor', 'found', %s, 'musicbrainz_unresolved', 'sig', %s"
            " from library.local_albums where album_key = 'rel-harbor'", (DISCOGS_ID, found_at))
    assert repository.enqueue(reason="discogs_release_found", observed_at=found_at,
                              local_artist_id=ids["amber"]) == 1
    assert _queued(setup_url) == [ids["amber"]]

    seen = {}
    answer = {"state": "found", "release_mbid": LINKED, "how": "url_relation"}
    _process(monkeypatch, repository, found_at + timedelta(minutes=1), seen, links={DISCOGS_ID: answer})
    assert seen["Harbor Field"] == {"id": DISCOGS_ID, "title": "Harbor Field", "artists": ["Amberline"], "link": None,
                                    "tracks": [{"position": "1", "disc": 1, "title": "Song 1", "length": 200000},
                                               {"position": "2", "disc": 1, "title": "Song 2", "length": 200000}]}
    assert seen["Amber Cedar"] is None
    with isolatedPostgres._connect(setup_url) as connection:
        stored = connection.execute("select discogs_release_id, state, release_mbid::text, how, checked_at"
                                    " from integration.discogs_release_musicbrainz_releases").fetchall()
    assert [tuple(row.values()) for row in stored] == [
        (DISCOGS_ID, "found", LINKED, "url_relation", found_at + timedelta(minutes=1))]
    # Compared since Discogs answered: not due again.
    assert repository.enqueue(reason="test", observed_at=found_at + timedelta(minutes=5),
                              local_artist_id=ids["amber"]) == 0

    # The kept answer reaches the next comparison within 30 days, and is asked again after.
    seen.clear()
    repository.enqueue(reason="test", observed_at=found_at, local_artist_id=ids["amber"], force=True)
    _process(monkeypatch, repository, found_at + timedelta(days=29), seen)
    assert seen["Harbor Field"]["link"] == answer
    seen.clear()
    repository.enqueue(reason="test", observed_at=found_at, local_artist_id=ids["amber"], force=True)
    _process(monkeypatch, repository, found_at + timedelta(days=31), seen)
    assert seen["Harbor Field"]["link"] is None


def test_a_not_found_answer_is_kept_and_a_decided_release_is_never_queued_for_its_discogs_find(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
    _process(monkeypatch, repository, NOW, {})
    found_at = NOW + timedelta(hours=1)
    with isolatedPostgres._connect(setup_url) as connection:
        upsert_discogs_release(connection, {"discogs_release_id": DISCOGS_ID, "discogs_title": "Amber Cedar",
                                            "artists": [], "tracks": []}, found_at)
        # Amber Cedar has its release: a Discogs find never queues it.
        connection.execute(
            "insert into library.local_album_discogs_lookups (library_id, album_key, state, discogs_release_id,"
            " reason, searched_signature, observed_at)"
            " select library_id, 'rel-cedar', 'found', %s, 'credit_disagrees', 'sig', %s"
            " from library.local_albums where album_key = 'rel-cedar'", (DISCOGS_ID, found_at))
    assert repository.enqueue(reason="test", observed_at=found_at + timedelta(minutes=5),
                              local_artist_id=ids["amber"]) == 0

    repository.enqueue(reason="test", observed_at=found_at, local_artist_id=ids["amber"], force=True)
    seen = {}
    none = {"state": "not_found", "release_mbid": None, "how": None}
    _process(monkeypatch, repository, found_at, seen, links={DISCOGS_ID: none})
    with isolatedPostgres._connect(setup_url) as connection:
        stored = connection.execute("select state, release_mbid, how"
                                    " from integration.discogs_release_musicbrainz_releases").fetchall()
    assert [tuple(row.values()) for row in stored] == [("not_found", None, None)]
    repository.enqueue(reason="test", observed_at=found_at, local_artist_id=ids["amber"], force=True)
    _process(monkeypatch, repository, found_at + timedelta(days=1), seen)
    assert seen["Amber Cedar"]["link"] == none
