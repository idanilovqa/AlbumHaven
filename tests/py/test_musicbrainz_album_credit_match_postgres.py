"""An artist matched from its albums' release credits, on real isolated PostgreSQL (Delivery 2).

Each test owns an isolated database reset to the prepared baseline.
"""
from __future__ import annotations

import json

import pytest

from music_app.services.musicbrainz_enrichment import MusicBrainzArtistEnrichmentProcessor
from music_app.services.musicbrainz_enrichment_postgres import MusicBrainzEnrichmentPostgresRepository
from music_app.services.musicbrainz_enrichment_worker import MusicBrainzEnrichmentChain
from music_app.services.musicbrainz_release_identity import MusicBrainzAlbumReleaseProcessor
from music_app.services.musicbrainz_release_identity_postgres import JOB_KIND
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_release_identity_postgres import NOW, _seed

CREDITED = "00000000-0000-4000-8000-0000000000d1"
FEATURED = "00000000-0000-4000-8000-0000000000d2"


def _decide(connection, album_key, credits, number):
    """The album matched to a release credited to ``credits``: (MBID, name) pairs, in credit order."""
    group, release = f"00000000-0000-4000-8000-0000000e{number:04d}", f"00000000-0000-4000-8000-0000000f{number:04d}"
    connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                       " values (%s, 'Group', %s)", (group, NOW))
    connection.execute(
        "insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, artist_credit, refreshed_at)"
        " values (%s, %s, 'Release', %s::jsonb, %s)",
        (release, group, json.dumps([{"artist_mbid": mbid, "name": name, "artist_name": name,
                                      "join_phrase": " feat. " if index < len(credits) - 1 else ""}
                                     for index, (mbid, name) in enumerate(credits)]), NOW))
    connection.execute(
        "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
        " release_mbid, decision_source, matcher_version, observed_at)"
        " select library_id, album_key, 'release', %s, %s, 'automatic', 1, %s from library.local_albums"
        " where album_key = %s", (group, release, NOW, album_key))


def _set_match(connection, local_artist_id, state, source):
    connection.execute(
        "insert into library.local_artist_musicbrainz_matches (library_id, local_artist_id, state, decision_source,"
        " confidence, evidence_summary, matcher_version, first_observed_at, last_observed_at, created_at, updated_at)"
        " select library_id, id, %s, %s, 0, 'none', 5, %s, %s, %s, %s from library.local_artists where id = %s",
        (state, source, NOW, NOW, NOW, NOW, local_artist_id))


class Client:
    # A name with the local "Amberline" inside it: related, but not the same name (to confirm).
    def __init__(self, canonical_name="Amberline Ensemble"):
        self.lookups, self.canonical_name = [], canonical_name

    def lookup_artist(self, mbid):
        self.lookups.append(mbid)
        return {"classification": "matched", "artist": {"mbid": mbid, "canonical_name": self.canonical_name,
                                                        "artist_type": "Group", "country_code": "DE"}}


class AlbumJob:
    """The album stage's finished job for one artist; queueing goes to the real repository."""

    def __init__(self, repository, local_artist_id):
        self._real = MusicBrainzAlbumReleaseProcessor(repository=repository, client=None, now=lambda: NOW)
        self._local_artist_id = local_artist_id

    def process_next(self, *, worker_id, min_priority=None):
        return {"processed": True, "state": "succeeded", "local_artist_id": self._local_artist_id}

    def queue_artist(self, local_artist_id):
        self._real.queue_artist(local_artist_id)


def _run(setup_url, release_repository, local_artist_id, client=None):
    client = client or Client()
    artists = MusicBrainzArtistEnrichmentProcessor(
        repository=MusicBrainzEnrichmentPostgresRepository(
            {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url)),
        client=client, resolve_artist=lambda *a, **k: {}, now=lambda: NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from ops.metadata_enrichment_jobs")
    MusicBrainzEnrichmentChain(artists, AlbumJob(release_repository, local_artist_id)).process_next(worker_id="w")
    with isolatedPostgres._connect(setup_url) as connection:
        match = connection.execute(
            "select state, decision_source, artist_mbid::text, album_evidence from library.local_artist_musicbrainz_matches"
            " where local_artist_id = %s", (local_artist_id,)).fetchone()
        queued = connection.execute(
            "select count(*) as n from ops.metadata_enrichment_jobs where local_artist_id = %s and job_kind = %s"
            " and state = 'queued'", (local_artist_id, JOB_KIND)).fetchone()["n"]
    return client, match, queued


def test_a_never_checked_artist_whose_albums_credit_one_artist_is_matched_and_compared_again(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _decide(connection, "rel-none", [(CREDITED, "Nobody")], 1)

    client, match, queued = _run(setup_url, repository, ids["unmatched"], Client("Nobody Else"))

    assert client.lookups == [CREDITED]
    assert (match["state"], match["decision_source"], match["artist_mbid"]) == ("matched", "automatic", CREDITED)
    assert [(item["local_title"], item["release_mbid"]) for item in match["album_evidence"]] == [
        ("Nothing", "00000000-0000-4000-8000-0000000f0001")]
    assert queued == 1


@pytest.mark.parametrize("flag", ["artist_differs", "file_names"])
def test_an_album_matched_to_another_artists_release_is_no_evidence_of_the_artist(monkeypatch, flag):
    """Every song and length matched a release credited to another artist, or the album was read
    through file names: neither says who the local artist is."""
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        _decide(connection, "rel-none", [(CREDITED, "Somebody Else")], 1)
        connection.execute("update library.local_album_musicbrainz_releases set signals = array['track_list',"
                           " 'track_count', 'durations', %s] where album_key = 'rel-none'", (flag,))

    client, match, queued = _run(setup_url, repository, ids["unmatched"])

    assert client.lookups == [] and match is None and queued == 0


def test_a_not_found_artist_with_two_agreeing_albums_is_matched(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.local_artist_musicbrainz_matches where local_artist_id = %s",
                           (ids["amber"],))
        _set_match(connection, ids["amber"], "not_found", "automatic")
        _decide(connection, "rel-cedar", [(CREDITED, "Amberline")], 1)
        _decide(connection, "rel-harbor", [(CREDITED, "Amberline")], 2)

    _client, match, queued = _run(setup_url, repository, ids["amber"])

    assert (match["state"], match["artist_mbid"]) == ("matched", CREDITED)
    assert len(match["album_evidence"]) == 2 and queued == 1


def test_an_artist_credited_with_a_guest_on_one_album_is_matched_by_the_name_every_album_credits(monkeypatch):
    """The guest is credited beside the artist; every album credits the artist under the local name itself."""
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.local_artist_musicbrainz_matches where local_artist_id = %s",
                           (ids["amber"],))
        _set_match(connection, ids["amber"], "manual_review", "automatic")
        _decide(connection, "rel-cedar", [(CREDITED, "Amberline")], 1)
        _decide(connection, "rel-harbor", [(CREDITED, "Amberline"), (FEATURED, "Guest")], 2)

    client, match, _queued = _run(setup_url, repository, ids["amber"])

    assert client.lookups == [CREDITED]
    assert (match["state"], match["artist_mbid"]) == ("matched", CREDITED)
    assert len(match["album_evidence"]) == 2


# Two artists of the local name, on different albums or credited together on each, name neither.
@pytest.mark.parametrize("credits", [
    [[(CREDITED, "Amberline")], [(FEATURED, "Amberline")]],
    [[(CREDITED, "Amberline"), (FEATURED, "Amberline")], [(CREDITED, "Amberline"), (FEATURED, "Amberline")]],
], ids=["albums disagree", "two of the name on every album"])
def test_disagreeing_or_featured_credits_leave_the_artist_unchecked(monkeypatch, credits):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.local_artist_musicbrainz_matches where local_artist_id = %s",
                           (ids["amber"],))
        _set_match(connection, ids["amber"], "manual_review", "automatic")
        _decide(connection, "rel-cedar", credits[0], 1)
        _decide(connection, "rel-harbor", credits[1], 2)

    client, match, queued = _run(setup_url, repository, ids["amber"])

    assert client.lookups == [] and queued == 0
    assert (match["state"], match["artist_mbid"]) == ("manual_review", None)


def test_albums_of_one_song_each_never_match_an_artist(monkeypatch):
    """One song (one title, one length) proves no artist, however many such albums."""
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.local_artist_musicbrainz_matches where local_artist_id = %s",
                           (ids["amber"],))
        _set_match(connection, ids["amber"], "manual_review", "automatic")
        _decide(connection, "rel-cedar", [(CREDITED, "Amberline")], 1)
        _decide(connection, "rel-harbor", [(CREDITED, "Amberline")], 2)
        # A second copy of the one song, under another case, is still one song.
        connection.execute("update library.local_tracks set title = 'SONG 1' where artist_id = %s and track_number = 2",
                           (ids["amber"],))

    client, match, queued = _run(setup_url, repository, ids["amber"], Client("Amberline"))

    assert client.lookups == [] and queued == 0
    assert (match["state"], match["artist_mbid"]) == ("manual_review", None)


def test_an_owners_manual_decision_is_never_replaced(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.local_artist_musicbrainz_matches where local_artist_id = %s",
                           (ids["amber"],))
        _set_match(connection, ids["amber"], "not_found", "manual")
        _decide(connection, "rel-cedar", [(CREDITED, "Amberline")], 1)

    client, match, queued = _run(setup_url, repository, ids["amber"])

    assert client.lookups == [] and queued == 0
    assert (match["state"], match["decision_source"], match["artist_mbid"]) == ("not_found", "manual", None)


def _enrichment(setup_url):
    return MusicBrainzEnrichmentPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))


def _promoted(monkeypatch, client=None):
    """Amberline, left to review with candidates, matched from its two albums' credits."""
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.local_artist_musicbrainz_matches where local_artist_id = %s",
                           (ids["amber"],))
        _set_match(connection, ids["amber"], "manual_review", "automatic")
        connection.execute(
            "update library.local_artist_musicbrainz_matches set evidence_summary = 'Name only' where local_artist_id = %s",
            (ids["amber"],))
        _decide(connection, "rel-cedar", [(CREDITED, "Amberline")], 1)
        _decide(connection, "rel-harbor", [(CREDITED, "Amberline")], 2)
    repository_d1 = _enrichment(setup_url)
    _run(setup_url, repository, ids["amber"], client)
    return setup_url, ids["amber"], repository_d1


def _state(setup_url, local_artist_id):
    with isolatedPostgres._connect(setup_url) as connection:
        match = connection.execute(
            "select state, decision_source, artist_mbid::text, evidence_summary from library.local_artist_musicbrainz_matches"
            " where local_artist_id = %s", (local_artist_id,)).fetchone()
        problems = [row["reason_code"] for row in connection.execute(
            "select reason_code from library.metadata_enrichment_problems where local_artist_id = %s"
            " and lifecycle_state = 'active'", (local_artist_id,))]
        credit = connection.execute(
            "select status from library.local_artist_musicbrainz_album_credit_matches where local_artist_id = %s",
            (local_artist_id,)).fetchone()
    return match, problems, credit and credit["status"]


def _owner(setup_url):
    with isolatedPostgres._connect(setup_url) as connection:
        return connection.execute(
            "select account_id from app.bootstrap_owners where owner_key = 'local-bootstrap-owner'").fetchone()["account_id"]


def _recheck(repository, local_artist_id):
    """Delivery 1 checks the artist again and finds only its old name-only evidence."""
    repository.record_automatic_outcome(
        local_artist_id=local_artist_id, state="manual_review", artist=None, confidence=0, observed_at=NOW,
        evidence_summary="Name only")


def test_a_promoted_artist_stays_to_confirm_in_problematic_files_and_in_the_batch_list(monkeypatch):
    setup_url, artist_id, repository = _promoted(monkeypatch)

    match, problems, credit = _state(setup_url, artist_id)
    assert (match["state"], match["decision_source"], match["artist_mbid"]) == ("matched", "automatic", CREDITED)
    assert problems == ["musicbrainz_manual_review_required"] and credit == "unconfirmed"
    [listed] = [row for row in repository.list_artist_attention() if row["local_artist_id"] == artist_id]
    assert listed["unresolved_reason"] == "MBID: Unconfirmed match"
    [row] = repository.list_album_credit_matches()
    assert (row["local_artist_id"], row["artist_mbid"], len(row["album_evidence"])) == (artist_id, CREDITED, 2)


@pytest.mark.parametrize("batch", [False, True], ids=["Keep in Problematic Files", "batch Keep"])
def test_keep_makes_the_match_the_owners_and_it_stays_gone_after_a_recheck(monkeypatch, batch):
    setup_url, artist_id, repository = _promoted(monkeypatch)
    owner = _owner(setup_url)
    if batch:
        assert repository.keep_album_credit_matches(
            local_artist_ids=[artist_id], actor_account_id=owner, observed_at=NOW, request_ref="test") == [artist_id]
    else:
        assert repository.assign_manual_match(
            local_artist_id=artist_id, actor_account_id=owner, artist={"mbid": CREDITED, "canonical_name": "Credited Artist"},
            confidence=1, evidence_summary="Owner kept the currently assigned MusicBrainz artist.", observed_at=NOW,
            request_ref="test")
    _recheck(repository, artist_id)

    match, problems, credit = _state(setup_url, artist_id)
    assert (match["state"], match["decision_source"], match["artist_mbid"]) == ("matched", "manual", CREDITED)
    assert problems == [] and credit == "kept"
    assert repository.list_album_credit_matches() == []


def test_undo_restores_the_earlier_match_and_the_same_match_is_not_made_again(monkeypatch):
    setup_url, artist_id, repository = _promoted(monkeypatch)

    assert repository.undo_album_credit_matches(local_artist_ids=[artist_id], observed_at=NOW) == [artist_id]

    match, problems, credit = _state(setup_url, artist_id)
    assert (match["state"], match["decision_source"], match["artist_mbid"], match["evidence_summary"]) == (
        "manual_review", "automatic", None, "Name only")
    assert problems == ["musicbrainz_manual_review_required"] and credit == "undone"
    assert repository.list_album_credit_matches() == []

    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from ops.metadata_enrichment_jobs")
    client = Client()
    artists = MusicBrainzArtistEnrichmentProcessor(repository=repository, client=client,
                                                   resolve_artist=lambda *a, **k: {}, now=lambda: NOW)
    assert artists.match_from_album_credits(local_artist_id=artist_id) is False
    assert client.lookups == [] and _state(setup_url, artist_id)[0]["state"] == "manual_review"


def test_undo_leaves_a_match_changed_since_alone(monkeypatch):
    setup_url, artist_id, repository = _promoted(monkeypatch)
    repository.assign_manual_match(
        local_artist_id=artist_id, actor_account_id=_owner(setup_url),
        artist={"mbid": FEATURED, "canonical_name": "Another"}, confidence=1, evidence_summary="Owner chose another.",
        observed_at=NOW, request_ref="test")

    assert repository.undo_album_credit_matches(local_artist_ids=[artist_id], observed_at=NOW) == []
    assert repository.list_album_credit_matches() == []
    match, problems, credit = _state(setup_url, artist_id)
    assert (match["decision_source"], match["artist_mbid"], credit) == ("manual", FEATURED, "undone")


def test_an_artist_credited_under_its_own_name_is_matched_without_review(monkeypatch):
    """The matcher's own match, with nothing left to confirm; its album-credit
    row stays for Undo history."""
    setup_url, artist_id, repository = _promoted(monkeypatch, Client("Amberline"))

    match, problems, credit = _state(setup_url, artist_id)
    assert (match["state"], match["decision_source"], match["artist_mbid"]) == ("matched", "automatic", CREDITED)
    assert match["evidence_summary"].endswith("credits this artist, under this name.")
    assert problems == [] and credit == "auto"
    assert repository.list_album_credit_matches() == []
    # Nothing to review: not listed, though its albums wait to be compared again (the queued album job).
    listed = lambda: [row for row in repository.list_artist_attention() if row["local_artist_id"] == artist_id]
    assert listed() == []
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from ops.metadata_enrichment_jobs where local_artist_id = %s", (artist_id,))
    assert listed() == []


def test_the_owner_choosing_another_artist_undoes_a_same_name_match_for_good(monkeypatch):
    setup_url, artist_id, repository = _promoted(monkeypatch, Client("Amberline"))
    repository.assign_manual_match(
        local_artist_id=artist_id, actor_account_id=_owner(setup_url),
        artist={"mbid": FEATURED, "canonical_name": "Another"}, confidence=1, evidence_summary="Owner chose another.",
        observed_at=NOW, request_ref="test")

    match, _problems, credit = _state(setup_url, artist_id)
    assert (match["decision_source"], match["artist_mbid"], credit) == ("manual", FEATURED, "undone")


def _migrate_0397(setup_url):
    from pathlib import Path
    sql = (Path(__file__).resolve().parents[2] / "migrations" / "postgres"
           / "0397_settle_same_name_musicbrainz_album_credit_matches.sql").read_text(encoding="utf-8")
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(sql)
        return [(row["local_artist_id"], row["reason"]) for row in connection.execute(
            "select local_artist_id, reason from ops.metadata_enrichment_jobs where job_kind = %s and state = 'queued'"
            " order by local_artist_id", (JOB_KIND,))]


def test_0397_compares_again_only_artists_with_a_match_still_to_confirm_and_then_settles_a_same_named_one(monkeypatch):
    setup_url, artist_id, repository = _promoted(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from ops.metadata_enrichment_jobs")

    assert _migrate_0397(setup_url) == [(artist_id, "album_credit_same_name")]
    assert _migrate_0397(setup_url) == [(artist_id, "album_credit_same_name")]
    assert _state(setup_url, artist_id)[2] == "unconfirmed"

    # Its albums compared again: the credited artist now carries the local name.
    client = Client("Amberline")
    artists = MusicBrainzArtistEnrichmentProcessor(repository=repository, client=client,
                                                   resolve_artist=lambda *a, **k: {}, now=lambda: NOW)
    assert artists.match_from_album_credits(local_artist_id=artist_id) is False

    match, problems, credit = _state(setup_url, artist_id)
    assert client.lookups == [CREDITED] and credit == "auto" and problems == []
    assert (match["state"], match["decision_source"], match["artist_mbid"]) == ("matched", "automatic", CREDITED)
    assert match["evidence_summary"].endswith("under this name.")
    assert repository.list_album_credit_matches() == []


def test_an_unconfirmed_match_under_another_name_stays_to_confirm(monkeypatch):
    setup_url, artist_id, repository = _promoted(monkeypatch)
    artists = MusicBrainzArtistEnrichmentProcessor(repository=repository, client=Client(),
                                                   resolve_artist=lambda *a, **k: {}, now=lambda: NOW)

    assert artists.match_from_album_credits(local_artist_id=artist_id) is False
    match, problems, credit = _state(setup_url, artist_id)
    assert credit == "unconfirmed" and problems == ["musicbrainz_manual_review_required"]
    assert [row["local_artist_id"] for row in repository.list_album_credit_matches()] == [artist_id]


def _collaboration(monkeypatch, credits=None):
    """"Nobody" renamed to a duo, left to review, its album matched to a release crediting each part."""
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    artist_id = ids["unmatched"]
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_artists set name = 'Ada North & Ben South' where id = %s", (artist_id,))
        _set_match(connection, artist_id, "manual_review", "automatic")
        _decide(connection, "rel-none", credits or [(CREDITED, "Ada North"), (FEATURED, "Ben South")], 1)
    return setup_url, repository, artist_id


def _collaboration_state(setup_url, local_artist_id):
    match, problems, _credit = _state(setup_url, local_artist_id)
    with isolatedPostgres._connect(setup_url) as connection:
        row = connection.execute(
            "select status, credit from library.local_artist_musicbrainz_collaborations where local_artist_id = %s",
            (local_artist_id,)).fetchone()
    return match, problems, row and (row["status"], [part["artist_mbid"] for part in row["credit"]])


def test_a_collaboration_its_album_credits_part_by_part_is_settled_without_review(monkeypatch):
    setup_url, repository, artist_id = _collaboration(monkeypatch)

    client, _match, queued = _run(setup_url, repository, artist_id)

    match, problems, stored = _collaboration_state(setup_url, artist_id)
    assert client.lookups == [] and queued == 0
    assert (match["state"], match["decision_source"], match["artist_mbid"]) == ("collaboration", "automatic", None)
    assert problems == [] and stored == ("auto", [CREDITED, FEATURED])
    assert _enrichment(setup_url).list_album_credit_matches() == []
    # Its albums are still compared as a credited collaboration's.
    AlbumJob(repository, artist_id).queue_artist(artist_id)
    with isolatedPostgres._connect(setup_url) as connection:
        assert connection.execute("select count(*) as n from ops.metadata_enrichment_jobs where local_artist_id = %s"
                                  " and job_kind = %s", (artist_id, JOB_KIND)).fetchone()["n"] == 1


def test_a_collaboration_whose_credit_lacks_a_part_stays_to_review(monkeypatch):
    setup_url, repository, artist_id = _collaboration(monkeypatch, [(CREDITED, "Ada North"), (FEATURED, "Cy West")])

    _run(setup_url, repository, artist_id)

    match, _problems, stored = _collaboration_state(setup_url, artist_id)
    assert match["state"] == "manual_review" and stored is None


def test_a_settled_collaboration_survives_a_recheck_and_gives_way_to_the_owner(monkeypatch):
    setup_url, repository, artist_id = _collaboration(monkeypatch)
    _run(setup_url, repository, artist_id)
    enrichment = _enrichment(setup_url)

    _recheck(enrichment, artist_id)
    assert _collaboration_state(setup_url, artist_id)[0]["state"] == "collaboration"

    assert enrichment.assign_manual_match(
        local_artist_id=artist_id, actor_account_id=_owner(setup_url),
        artist={"mbid": CREDITED, "canonical_name": "Ada North"}, confidence=1,
        evidence_summary="Owner chose one artist.", observed_at=NOW, request_ref="test")
    _run(setup_url, repository, artist_id)

    match, problems, _stored = _collaboration_state(setup_url, artist_id)
    assert (match["state"], match["decision_source"], match["artist_mbid"]) == ("matched", "manual", CREDITED)
    assert problems == []


def test_undo_restores_the_collaborations_earlier_match_and_it_is_not_settled_again(monkeypatch):
    setup_url, repository, artist_id = _collaboration(monkeypatch)
    _run(setup_url, repository, artist_id)
    enrichment = _enrichment(setup_url)

    assert enrichment.undo_collaborations(local_artist_ids=[artist_id], observed_at=NOW) == [artist_id]
    assert enrichment.undo_collaborations(local_artist_ids=[artist_id], observed_at=NOW) == []
    _run(setup_url, repository, artist_id)

    match, problems, stored = _collaboration_state(setup_url, artist_id)
    assert (match["state"], match["evidence_summary"]) == ("manual_review", "none")
    assert problems == ["musicbrainz_manual_review_required"] and stored[0] == "undone"


def _migrate_0399(setup_url):
    from pathlib import Path
    sql = (Path(__file__).resolve().parents[2] / "migrations" / "postgres"
           / "0399_store_musicbrainz_collaborations.sql").read_text(encoding="utf-8")
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(sql)
        return [(row["local_artist_id"], row["reason"]) for row in connection.execute(
            "select local_artist_id, reason from ops.metadata_enrichment_jobs where job_kind = %s and state = 'queued'"
            " order by local_artist_id", (JOB_KIND,))]


def test_0399_compares_again_only_open_collaborations_with_a_matched_album(monkeypatch):
    setup_url, repository, artist_id = _collaboration(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from ops.metadata_enrichment_jobs")
        # A matched artist, even one named as a duo, is never queued.
        connection.execute("update library.local_artists set name = 'Amber & Line' where name = 'Amberline'")
        _decide(connection, "rel-cedar", [(CREDITED, "Amber")], 2)

    assert _migrate_0399(setup_url) == [(artist_id, "musicbrainz_collaboration")]
    assert _migrate_0399(setup_url) == [(artist_id, "musicbrainz_collaboration")]
