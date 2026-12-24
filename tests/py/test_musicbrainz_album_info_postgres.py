"""MusicBrainz Info on real isolated PostgreSQL: read, save, repeat, stale and clear for one album."""
from __future__ import annotations

from datetime import timedelta

import pytest

from music_app.services.musicbrainz_album_info import verify_reference
from music_app.services.musicbrainz_album_info_postgres import MusicBrainzAlbumInfoPostgresRepository
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_album_info import GROUP, LOCAL, RELEASE, BAND, Client, _group, _release
from tests.py.test_musicbrainz_artist_migration_postgres import _dedicated_database_urls_or_skip
from tests.py.test_musicbrainz_problem_lifecycle_postgres import NOW, _seed_present_artist

ARTIST = {"mbid": BAND, "canonical_name": "Harbourline", "artist_type": "Group", "disambiguation": "Swedish trio"}


@pytest.fixture
def album(monkeypatch):
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    library_id, artist_id = _seed_present_artist(setup_url, runtime_url, "info")
    with isolatedPostgres._connect(setup_url) as connection:
        album_id = connection.execute(
            "select id from library.local_albums where album_key = 'info-album'").fetchone()["id"]
        connection.execute("update library.local_albums set title = 'Harbour Lights' where id = %s", (album_id,))
        connection.execute("delete from library.local_tracks where album_id = %s", (album_id,))
        for track in LOCAL:
            connection.execute(
                "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
                " track_number, duration_seconds, metadata) values (%s, %s, %s, %s, %s, %s, %s, %s, '{}'::jsonb)",
                (library_id, album_id, artist_id, f"info-{track['track_number']}", track["title"],
                 track["disc_number"], track["track_number"], track["duration_seconds"]))
        account = connection.execute(
            "select account_id from app.bootstrap_owners where owner_key = 'local-bootstrap-owner'").fetchone()["account_id"]
    repository = MusicBrainzAlbumInfoPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url}, connect=lambda _url: isolatedPostgres._connect(runtime_url))

    def rows(sql):
        with isolatedPostgres._connect(setup_url) as connection:
            return connection.execute(sql).fetchall()

    def save(verified, *, revision=None, at=NOW, actor=None):
        info = repository.read(album_key="info-album", actor_account_id=account)
        return repository.save(album_key="info-album", actor_account_id=actor or account,
                               revision=revision or info["revision"], verified=verified, artist=ARTIST,
                               observed_at=at, request_ref="test")

    return {"repository": repository, "account": account, "rows": rows, "save": save}


def _verified(client=None, reference=RELEASE):
    context = {"title": "Harbour Lights", "year": None, "tracks": LOCAL}
    return verify_reference(reference, client=client or Client(groups={GROUP: _group()}, releases={RELEASE: _release()}),
                            album=context)


def test_opening_reads_the_album_and_writes_nothing(album):
    info = album["repository"].read(album_key="info-album", actor_account_id=album["account"])

    assert info["album"]["title"] == "Harbour Lights"
    assert (info["identity"], info["release"], info["suggestions"]) == (None, None, [])
    assert album["repository"].read(album_key="info-album", actor_account_id=987654) is None
    assert album["rows"]("select 1 from app.security_audit_events where reason_code like 'musicbrainz_album_info%'") == []


def test_the_discogs_release_a_per_album_lookup_found_is_shown_and_the_artist_fallbacks_comes_first(album):
    read = lambda: album["repository"].read(album_key="info-album", actor_account_id=album["account"])
    before = read()
    assert before["discogs_release"] is None

    album["rows"]("insert into integration.discogs_releases (id, title, release_year, refreshed_at)"
                  " values (7301, 'Harbour Lights', '2004', now()), (7302, 'Harbour Lights (Reissue)', '2011', now())"
                  " returning id")
    album["rows"]("insert into library.local_album_discogs_lookups (library_id, album_key, state, discogs_release_id,"
                  " searched_signature, observed_at) select library_id, album_key, 'found', 7301, 'signature', now()"
                  " from library.local_albums where album_key = 'info-album' returning album_key")
    looked_up = read()
    assert looked_up["discogs_release"] == {"id": 7301, "title": "Harbour Lights", "year": "2004"}
    assert looked_up["revision"] != before["revision"]

    album["rows"]("insert into library.local_album_discogs_releases (library_id, album_key, discogs_release_id,"
                  " observed_at) select library_id, album_key, 7302, now() from library.local_albums"
                  " where album_key = 'info-album' returning album_key")
    assert read()["discogs_release"]["id"] == 7302


def test_saving_a_release_decides_that_album_manually_with_who_and_when(album):
    assert album["save"](_verified()) == "saved"

    (release,) = album["rows"](
        "select state, release_group_mbid::text, release_mbid::text, decision_source, decided_by_account_id,"
        " match_quality from library.local_album_musicbrainz_releases")
    assert (release["state"], release["release_group_mbid"], release["release_mbid"]) == ("release", GROUP, RELEASE)
    assert (release["decision_source"], release["decided_by_account_id"]) == ("manual", album["account"])
    assert release["match_quality"] == "order_exact"
    (identity,) = album["rows"]("select artist_mbid::text, decision_source, decided_at"
                                " from library.local_album_artist_identities")
    assert (identity["artist_mbid"], identity["decision_source"], identity["decided_at"]) == (BAND, "manual", NOW)
    (credit,) = album["rows"]("select artist_credit from integration.musicbrainz_release_groups")
    assert credit["artist_credit"][0]["artist_mbid"] == BAND
    info = album["repository"].read(album_key="info-album", actor_account_id=album["account"])
    assert info["identity"]["name"] == "Harbourline" and info["release"]["decision_source"] == "manual"


def test_a_repeat_writes_nothing_and_a_stale_revision_is_refused(album):
    stale = album["repository"].read(album_key="info-album", actor_account_id=album["account"])["revision"]
    assert album["save"](_verified()) == "saved"
    assert album["save"](_verified(), revision=stale, at=NOW + timedelta(hours=1)) == "unchanged"
    assert len(album["rows"]("select 1 from app.security_audit_events"
                             " where reason_code = 'musicbrainz_album_info_saved'")) == 1

    group_only = Client(groups={GROUP: _group()}, editions={GROUP: []})
    assert album["save"](_verified(group_only, GROUP), revision=stale) == "changed"
    (release,) = album["rows"]("select state from library.local_album_musicbrainz_releases")
    assert release["state"] == "release", "nothing written on a stale revision"


def test_a_different_tracklist_saves_as_a_pairing_nobody_trusts(album):
    client = Client(groups={GROUP: _group()}, releases={RELEASE: _release(titles=["Elsewhere", "Nowhere"])})
    assert album["save"](_verified(client)) == "saved"
    (release,) = album["rows"]("select match_quality, track_order_differs from library.local_album_musicbrainz_releases")
    assert (release["match_quality"], release["track_order_differs"]) == ("ambiguous", True)


def test_clear_unlinks_the_album_and_a_second_clear_changes_nothing(album):
    assert album["save"](_verified()) == "saved"
    assert album["save"](None, at=NOW + timedelta(hours=1)) == "saved"

    assert album["rows"]("select 1 from library.local_album_musicbrainz_releases") == []
    assert album["rows"]("select 1 from library.local_album_artist_identities") == []
    assert len(album["rows"]("select 1 from library.local_album_release_unlinks")) == 1
    assert album["save"](None, at=NOW + timedelta(hours=2)) == "unchanged"

    assert album["save"](_verified(), at=NOW + timedelta(hours=3)) == "saved"
    assert album["rows"]("select 1 from library.local_album_release_unlinks") == [], "a later save ends unlinked"


def test_an_unknown_actor_writes_nothing(album):
    assert album["save"](_verified(), actor=987654, revision="x") == "not_found"
    assert album["rows"]("select 1 from library.local_album_musicbrainz_releases") == []
