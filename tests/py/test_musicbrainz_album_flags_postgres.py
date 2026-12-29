"""The automatic album "MBID: Album not found" flag on real isolated PostgreSQL (D2, S5).

Raised when a release lookup ends unresolved with no_title_match, cleared when the album
later resolves; the library owner's own flags and decisions are never touched. Recorded outcomes
only: nothing calls MusicBrainz.
"""
from __future__ import annotations

from datetime import timedelta

from music_app.services.musicbrainz_enrichment_postgres import MusicBrainzEnrichmentPostgresRepository
from music_app.services.musicbrainz_release_identity import MusicBrainzAlbumReleaseProcessor
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_release_identity_postgres import (
    GROUP,
    NOW,
    RELEASE,
    FakeResolverClient,
    _outcome,
    _seed,
)


def _flags(setup_url):
    with isolatedPostgres._connect(setup_url) as connection:
        return sorted((row["album_key"], row["source"], row["reason"]) for row in connection.execute(
            "select album_key, source, reason from library.musicbrainz_contribution_flags"
            " where target_kind = 'album'").fetchall())


def _run(monkeypatch, repository, ids, outcome, at=NOW):
    from music_app.services import musicbrainz_release_identity as module
    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: outcome(context))
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: at)
    for artist in ("amber", "other"):
        repository.enqueue(reason="test", observed_at=at, local_artist_id=ids[artist], force=True)
    while processor.process_next(worker_id="w").get("processed"):
        pass


def _resolved(context):
    """Elsewhere is found on a later lookup."""
    result = _outcome(context)
    for album in result["albums"]:
        if album["local_title"] == "Elsewhere":
            album.update(state="release", release_group_mbid=GROUP, release_mbid=RELEASE, diagnostic=None,
                         signals=["track_list"])
    return result


def test_only_a_no_title_match_raises_the_flag_and_the_owner_sees_that_album(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)

    _run(monkeypatch, repository, ids, _outcome)

    # Amber Cedar resolved and Harbor Field's tracks differ: neither is "missing from MusicBrainz". A release
    # titled like Harbor Field with other tracks is never matched, and flags "Edition missing on MusicBrainz".
    assert _flags(setup_url) == [("rel-else", "automatic", "missing_from_musicbrainz"),
                                 ("rel-harbor", "automatic", "musicbrainz_no_matching_edition")]
    # Only an album with a file is listed: one whose files are gone is "Files missing" alone.
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into library.local_track_files (track_id, private_path)"
            " select tracks.id, '/fixture/' || tracks.track_key || '.flac' from library.local_tracks tracks"
            " where tracks.track_key like 'rel-else-%'")
    enrichment = MusicBrainzEnrichmentPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))
    (row,) = enrichment.list_album_attention()
    assert (row["album_key"], row["album_title"], row["artist_name"]) == ("rel-else", "Elsewhere", "Other")
    assert enrichment.list_album_attention(album_key="rel-cedar") == []


def test_the_flag_clears_when_the_album_resolves_and_owner_flags_stay(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    _run(monkeypatch, repository, ids, _outcome)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into library.musicbrainz_contribution_flags (library_id, target_kind, album_key, source, reason)"
            " select library_id, 'album', album_key, 'manual', 'owner_marked' from library.local_albums"
            " where album_key = 'rel-else'")

    _run(monkeypatch, repository, ids, _resolved, at=NOW + timedelta(days=1))

    assert _flags(setup_url) == [("rel-else", "manual", "owner_marked"), ("rel-harbor", "automatic", "musicbrainz_no_matching_edition")]


def test_an_owner_decided_album_never_gets_the_automatic_flag(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, diagnostic,"
            " decision_source, matcher_version, observed_at, created_at, updated_at)"
            " select library_id, album_key, 'unresolved', 'title_only', 'manual', 1, %s, %s, %s"
            " from library.local_albums"
            " where album_key = 'rel-else'", (NOW, NOW, NOW))

    _run(monkeypatch, repository, ids, _outcome)

    # The owner's own decision raises no automatic flag; Harbor Field's is its own.
    assert [flag for flag in _flags(setup_url) if flag[0] == "rel-else"] == []


def _with_malformed(result):
    """Harbor Field's release lists a heading as a track."""
    for album in result["albums"]:
        if album["local_title"] == "Harbor Field":
            album.update(diagnostic="musicbrainz_tracklist_malformed")
    return result


def _malformed(context):
    return _with_malformed(_outcome(context))


def test_a_malformed_musicbrainz_tracklist_flags_the_album_and_asks_discogs_until_it_resolves(monkeypatch):
    from music_app.services.musicbrainz_album_discogs_lookup_postgres import AlbumDiscogsLookupPostgresRepository

    setup_url, repository, ids, _albums = _seed(monkeypatch)
    _run(monkeypatch, repository, ids, _malformed)

    assert _flags(setup_url) == [("rel-else", "automatic", "missing_from_musicbrainz"),
                                 ("rel-harbor", "automatic", "musicbrainz_tracklist_malformed")]
    lookups = AlbumDiscogsLookupPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))
    lookups.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"])
    job = lookups.claim_due_job(worker_id="w", now=NOW, lease_duration=timedelta(minutes=10))
    asked = {album["album_key"]: album["reason"] for album in lookups.load_albums(
        job_id=job["id"], worker_id="w", limit=20, observed_at=NOW)}
    assert asked.get("rel-harbor") == "musicbrainz_tracklist_malformed"

    # Elsewhere resolves; Harbor Field's release still lists a heading as a track.
    _run(monkeypatch, repository, ids, lambda context: _with_malformed(_resolved(context)), at=NOW + timedelta(days=1))
    assert ("rel-harbor", "automatic", "musicbrainz_tracklist_malformed") in _flags(setup_url), \
        "its flag stays until the album resolves"


def test_an_album_holds_one_automatic_flag_per_reason_and_only_the_matchers_own_reasons_clear(monkeypatch):
    # Another writer's automatic flag (here under a reason the matcher never raises) sits beside
    # the matcher's own, and stays when the album resolves.
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into library.musicbrainz_contribution_flags (library_id, target_kind, album_key, source, reason)"
            " select library_id, 'album', album_key, 'automatic', 'owner_marked' from library.local_albums"
            " where album_key = 'rel-else'")

    _run(monkeypatch, repository, ids, _outcome)
    assert _flags(setup_url) == [("rel-else", "automatic", "missing_from_musicbrainz"),
                                 ("rel-else", "automatic", "owner_marked"), ("rel-harbor", "automatic", "musicbrainz_no_matching_edition")]

    _run(monkeypatch, repository, ids, _resolved, at=NOW + timedelta(days=1))
    assert _flags(setup_url) == [("rel-else", "automatic", "owner_marked"), ("rel-harbor", "automatic", "musicbrainz_no_matching_edition")]


def _best_fit(context):
    """Elsewhere's files lack some of its release's tracks and hold others: the best fit, marked."""
    result = _resolved(context)
    for album in result["albums"]:
        if album["local_title"] == "Elsewhere":
            album["edition"] = {"match_quality": "ambiguous", "track_pairing": [], "track_order_differs": True,
                                "unpaired_release_positions": [{"release_disc": 1, "release_position": 2}],
                                "track_order_cause": None, "no_matching_edition": True}
    return result


def test_a_release_no_edition_of_which_matches_is_kept_marked_and_flagged_until_one_does(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    _run(monkeypatch, repository, ids, _best_fit)
    assert ("rel-else", "automatic", "musicbrainz_no_matching_edition") in _flags(setup_url)
    with isolatedPostgres._connect(setup_url) as connection:
        stored = connection.execute(
            "select state, release_mbid::text, no_matching_edition from library.local_album_musicbrainz_releases"
            " where album_key = 'rel-else'").fetchone()
    assert (stored["state"], stored["release_mbid"], stored["no_matching_edition"]) == ("release", RELEASE, True)

    _run(monkeypatch, repository, ids, _resolved, at=NOW + timedelta(days=1))
    assert ("rel-else", "automatic", "musicbrainz_no_matching_edition") not in _flags(setup_url)


def _unmatched(context):
    """Elsewhere no longer matches any release, for no flagged reason: a title alone agrees."""
    result = _outcome(context)
    for album in result["albums"]:
        if album["local_title"] == "Elsewhere":
            album.update(state="unresolved", release_group_mbid=None, release_mbid=None, diagnostic="title_only")
    return result


def test_a_no_matching_edition_flag_clears_when_the_album_loses_its_release(monkeypatch):
    # The flag describes a kept release: an album left with none drops it, though still unresolved.
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    _run(monkeypatch, repository, ids, _best_fit)
    assert ("rel-else", "automatic", "musicbrainz_no_matching_edition") in _flags(setup_url)

    _run(monkeypatch, repository, ids, _unmatched, at=NOW + timedelta(days=1))
    assert [flag for flag in _flags(setup_url) if flag[0] == "rel-else"] == []
